/* Relay Agent Studio. Every state change here is driven by a persisted runtime event (journal `events`), received
   over Server-Sent Events or loaded for playback. Presentation pacing is separate from execution time: the real
   event timestamp is always shown in the corner clock. No business outcome is computed in this file. */
"use strict";
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const rupees = (p) => { if (p == null) return "—"; let s = String(Math.round(p / 100)); if (s.length > 3) { let h = s.slice(0, -3), t = s.slice(-3), g = []; while (h.length > 2) { g.unshift(h.slice(-2)); h = h.slice(0, -2); } if (h) g.unshift(h); s = g.concat(t).join(","); } return "₹" + s; };
  const sleepRaw = (ms) => new Promise((r) => setTimeout(r, ms));
  const COL = { atlas: "#e8ecf2", scout: "#a78bfa", forge: "#60a5fa", ledger: "#fbbf24", relay: "#34d399" };
  const ROLE_AGENT = { sourcing: "scout", purchasing: "forge", finance: "ledger", SOURCING_AGENT: "scout", PROCUREMENT_AGENT: "forge", FINANCE_AGENT: "ledger", ORCHESTRATOR: "atlas" };
  const NAME = { atlas: "Atlas", scout: "Scout", forge: "Forge", ledger: "Ledger" };
  const SYS = { search_company: "intel", read_supplier_mapping: "registry", find_existing_supplier: "registry", ensure_supplier: "registry",
    get_supplier_details: "registry", get_purchase_eligibility: "procurement", create_purchase_order: "procurement", get_purchase_order: "procurement",
    simulate_internal_notification: "procurement", get_available_budget: "ledger", reserve_budget: "ledger", get_reservation: "ledger", get_financial_summary: "ledger" };
  const params = new URLSearchParams(location.search);
  const S = { cid: null, queue: [], seen: new Set(), lastSeq: 0, paused: false, speed: Number(params.get("speed") || 1), es: null, live: false,
    sys: null, counts: null, discrepancies: [], verification: null, sim: null, diff: null, rec: null, out: null, replay: null, calls: {}, status: null,
    sessions: {}, applyingRecovery: false };
  if (params.get("present")) document.body.classList.add("present");
  if (params.get("record")) document.body.classList.add("recording", "present");
  const phase = (p) => { document.body.dataset.phase = p; };
  const wait = async (ms) => { let left = ms; while (left > 0) { await sleepRaw(Math.min(40, left)); if (!S.paused) left -= 40 * S.speed; } };

  async function api(method, path, body) {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.message || r.statusText); e.code = d.code; throw e; }
    return d;
  }
  const cp = (p) => `/cases/${encodeURIComponent(S.cid)}${p}`;
  let toastT;
  function note(msg, bad) { const v = $("#verifyText"); if (!v) return; v.innerHTML = msg; $("#verifyStrip").classList.toggle("alarm", !!bad); }

  // ------------------------------------------------------------------ reset + render
  function resetFloor() {
    S.sys = { intel: [], suppliers: {}, orders: {}, holds: {}, notices: {}, reviews: {}, avail: null, opening: null, ghosts: {} };
    S.counts = { calls: 0, failed: 0, decisions: 0 };
    S.discrepancies = []; S.verification = null; S.sim = null; S.diff = null; S.rec = null; S.out = null; S.replay = null; S.sessions = {};
    for (const a of ["scout", "forge", "ledger"]) {
      $(`#st-${a}`).textContent = "IDLE"; $(`#st-${a}`).className = "st"; $(`#op-${a}`).textContent = "—";
      $(`#ev-${a}`).textContent = "—"; $(`#rs-${a}`).textContent = "—"; $(`#h-${a}`).innerHTML = "";
      $(`#ag-${a}`).classList.remove("active", "busy");
    }
    $("#atlasNow").textContent = "Waiting for an instruction"; $("#atlasPlan").innerHTML = ""; $("#ag-atlas").classList.remove("active", "busy");
    $("#mcpSessions").innerHTML = ""; $("#mcpTicker").textContent = "No tool calls yet";
    $("#outcomeCard").hidden = true; $("#v-floor").classList.remove("done"); $("#verifyActions").innerHTML = ""; $("#verifyStrip").className = "verify";
    note("Observing independently. Verification compares the approved register with the destination, not with agent claims.");
    $("#insCalls").innerHTML = ""; $("#insTools").innerHTML = "";
    renderCounts(); renderSystems(); phase("idle");
  }
  function renderCounts() { $("#cCalls").textContent = S.counts.calls; $("#cFailed").textContent = S.counts.failed; $("#cDecisions").textContent = S.counts.decisions; }
  function renderSystems(hit) {
    const y = S.sys;
    $("#intelBody").innerHTML = y.intel.length ? y.intel.slice(-3).map((q) => `<div class="rec"><span>${esc(q.query)}</span><span><span class="src ${q.live ? "live" : ""}">${q.live ? "LIVE" : "SIMULATED · FICTIONAL"}</span> ${q.n} match${q.n === 1 ? "" : "es"}</span></div>`).join("") : `<p class="dim">No lookups yet</p>`;
    const sups = Object.values(y.suppliers), ghosts = Object.values(y.ghosts);
    $("#regCount").textContent = `${sups.length} supplier${sups.length === 1 ? "" : "s"}`;
    $("#regBody").innerHTML = sups.map((s) => `<div class="rec ${s.cls || ""}"><span>${esc(s.supplier_id)} · ${esc(s.vendor_id)}</span><span class="badge">${esc(s.note || "REGISTERED")}</span></div>`).join("") +
      ghosts.map((g) => `<div class="rec ghost" data-testid="ghost-supplier"><span>${esc(g.name)} · ${esc(g.vendor)}</span><span>expected · never registered</span></div>`).join("") || `<p class="dim">Empty</p>`;
    const pos = Object.values(y.orders);
    $("#poCount").textContent = `${pos.length} order${pos.length === 1 ? "" : "s"}`;
    $("#poBody").innerHTML = pos.map((o) => `<div class="rec ${o.cls || ""}"><span>${esc(o.po_id)} · ${esc(o.vendor_id || "")} · ${rupees(o.amount_paise)}</span><span class="badge">${esc(o.status)}</span></div>`).join("") +
      Object.values(y.notices).map((n) => `<div class="rec ${n.cls || ""}"><span>notice ${esc(n.notice_id)} · internal</span><span class="badge">${esc(n.status)}</span></div>`).join("") || `<p class="dim">No orders</p>`;
    $("#holdBody").innerHTML = Object.values(y.holds).map((h) => `<div class="rec ${h.cls || ""}"><span>hold ${esc(h.hold_id)} · ${esc(h.po_id || "")} · ${rupees(h.amount_paise)}</span><span class="badge">${esc(h.status)}</span></div>`).join("");
    if (y.avail != null && !S.balAnim) $("#balance").textContent = rupees(y.avail);
    if (hit) { const el = $(`#sys-${hit}`); el.classList.add("hit"); setTimeout(() => el.classList.remove("hit"), 900); }
  }
  async function animateBalance(to) {
    const el = $("#balance"), from = S.sys.avail ?? to, steps = 30;
    S.balAnim = true;
    for (let i = 1; i <= steps; i++) { el.textContent = rupees(from + (to - from) * (i / steps)); await wait(32); }
    S.balAnim = false; S.sys.avail = to; el.textContent = rupees(to);
    el.classList.toggle("restored", S.sys.opening != null && to === S.sys.opening && from !== to);
  }

  // ------------------------------------------------------------------ packets
  function center(el, side) {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: side === "top" ? r.top : side === "bottom" ? r.bottom : r.top + r.height / 2 };
  }
  function trail(points, color) {
    const svg = $("#packets"), ns = "http://www.w3.org/2000/svg";
    const p = document.createElementNS(ns, "polyline");
    p.setAttribute("points", points.map((q) => `${q.x},${q.y}`).join(" "));
    p.setAttribute("fill", "none"); p.setAttribute("stroke", color); p.setAttribute("stroke-width", "2"); p.setAttribute("stroke-dasharray", "5 5"); p.setAttribute("opacity", ".55");
    svg.appendChild(p);
    setTimeout(() => p.remove(), 1600 / S.speed);
  }
  async function packet(points, label, color, cls = "") {
    if (!points.every((q) => Number.isFinite(q.x))) return;
    const d = document.createElement("div");
    d.className = `pk ${cls}`; d.style.setProperty("--k", color); d.textContent = label;
    document.body.appendChild(d);
    trail(points, color);
    const dur = (cls.includes("hand") ? 1150 : 880) / S.speed;
    const a = d.animate(points.map((q, i) => ({ left: `${q.x}px`, top: `${q.y}px`, offset: i / (points.length - 1), opacity: i === 0 ? 0 : 1 })),
      { duration: dur, easing: "cubic-bezier(.45,.05,.3,1)", fill: "forwards" });
    while (a.playState !== "finished") { if (S.paused) a.pause(); else if (a.playState === "paused") a.play(); await sleepRaw(30); }
    d.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 250, fill: "forwards" });
    setTimeout(() => d.remove(), 300);
  }
  function viaMcp(fromEl, toEl) {
    const m = $("#mcpLayer").getBoundingClientRect(), my = m.top + m.height / 2;
    const a = center(fromEl, "bottom"), b = center(toEl, "top");
    return [a, { x: a.x, y: my }, { x: b.x, y: my }, b];
  }
  const sysEl = (k) => $(`#sys-${k}`);
  const agEl = (a) => $(`#ag-${a}`);

  // ------------------------------------------------------------------ event application
  const shortTool = (t, args) => {
    const a = args || {};
    const v = a.supplier_alias || a.company_name || a.po_id || a.hold_id || a.notice_id || a.payment_terms || "";
    return `${t}(${v ? esc(v) : ""})`;
  };
  function hist(agent, html, write) {
    const ol = $(`#h-${agent}`); if (!ol) return;
    const li = document.createElement("li"); if (write) li.className = "w"; li.innerHTML = html; ol.prepend(li);
    while (ol.children.length > 5) ol.lastChild.remove();
  }
  function evText(list) {
    return (list || []).map((e) => {
      if (e.node.startsWith("dec:")) { const r = (S.decReq || {})[e.node.slice(4)]; return `${r ? r + " decision" : "parent decision"} (handed over)`; }
      if (e.node.startsWith("obs:budget")) return `ledger read @ dest rev ${e.version}`;
      if (e.node.startsWith("external:")) return "public company evidence";
      return `${e.node.replace(/^fact:/, "")} v${e.version}`;
    }).join(" · ");
  }
  function clock(e) {
    $("#clock").textContent = `${e.id} · seq ${e.seq} · executed ${new Date(e.at * 1000).toLocaleTimeString([], { hour12: false })}.${String(Math.floor((e.at % 1) * 1000)).padStart(3, "0")} · playback ${S.speed}×${S.paused ? " · paused" : ""}`;
  }
  function plan(req, cls, label) {
    let c = $(`#atlasPlan [data-r="${req}"]`);
    if (!c) { c = document.createElement("span"); c.className = "task"; c.dataset.r = req; $("#atlasPlan").appendChild(c); }
    if (label) c.textContent = label; c.className = `task ${cls}`;
  }

  async function apply(e) {
    const p = e.payload || {}, ag = p.agent_id;
    clock(e);
    switch (e.kind) {
      case "RUN_STARTED":
        resetFloor(); phase("running");
        $("#instruction").value = p.instruction || $("#instruction").value;
        setMode(p.mode);
        S.sys.opening = p.opening_paise; S.sys.avail = p.available_paise; renderSystems();
        $("#ag-atlas").classList.add("active", "busy"); $("#atlasNow").textContent = "Instruction received · reading assigned approved requests over MCP";
        return wait(700);
      case "AGENT_STARTED":
        S.sessions[ag] = p;
        addSession(ag, p.role);
        if (ag !== "atlas" && agEl(ag)) { $(`#st-${ag}`).textContent = `SESSION · ${p.request_id}`; $(`#st-${ag}`).className = "st"; }
        return wait(120);
      case "MCP_SESSION_CONNECTED":
        $(`.sess[data-a="${ag}"]`)?.classList.remove("off");
        tick(`<b>session</b> <em>${esc(NAME[ag] || ag)}</em> connected · ${esc(p.role)}`); pulse();
        return wait(160);
      case "TOOLS_DISCOVERED":
        tick(`<b>tools/list</b> → ${p.tools.length} tools for <em>${esc(p.role)}</em>`);
        if (S.inspectorOpen) renderInspectorTools(p);
        S.lastTools = p;
        return wait(220);
      case "AGENT_HANDOFF": {
        const from = agEl(p.from), to = agEl(p.to);
        if (p.kind === "delegation") { plan(p.request_id, "go", `${p.request_id} → ${NAME[p.to]}`); $("#atlasNow").textContent = `Delegating ${p.request_id} to ${NAME[p.to]}: ${p.reference}`; }
        if (p.kind === "result") plan(p.request_id, "done", `${p.request_id} ✓ ${NAME[p.from]}`);
        if (from && to) {
          const a = center(from), b = center(to);
          const lift = Math.min(a.y, b.y) - (p.kind === "reference" ? 40 : 10);
          const label = p.kind === "delegation" ? `${p.request_id} · ${NAME[p.to]}` : p.reference;
          await packet([a, { x: (a.x + b.x) / 2, y: lift }, b], label, COL[p.from] || COL.atlas, "hand");
        }
        return wait(p.kind === "result" ? 80 : 200);
      }
      case "TOOL_REQUESTED": {
        if (!agEl(ag) || ag === "atlas") { tick(`<b>tools/call</b> ${esc(p.tool)} · <em>${esc(NAME[ag] || ag)}</em>`); return wait(150); }
        $(`#ag-${ag}`).classList.add("active", "busy"); $(`#st-${ag}`).textContent = "WORKING"; $(`#st-${ag}`).className = "st busy";
        $(`#op-${ag}`).innerHTML = shortTool(p.tool, p.arguments);
        if (p.tool === "search_company") S.lastQuery = (p.arguments || {}).company_name || (p.arguments || {}).domain;
        tick(`<b>tools/call</b> <em>${esc(p.tool)}</em> · ${esc(NAME[ag])} · ${esc(p.role)}`);
        const target = sysEl(SYS[p.tool] || "registry");
        await packet(viaMcp(agEl(ag), target), p.tool, COL[ag]);
        return;
      }
      case "TOOL_AUTHORIZED": tick(`<b>authorized</b> ${esc(p.tool)} · ${esc(p.allowed_by)}`); pulse(); return wait(90);
      case "TOOL_FAILED":
        S.counts.failed++; renderCounts();
        if (agEl(ag)) { $(`#rs-${ag}`).innerHTML = `<span style="color:var(--bad)">${esc(p.error?.code)}</span>`; hist(ag, `<b>${esc(p.tool)}</b> ✗ ${esc(p.error?.code)}`); }
        tick(`<b style="color:var(--bad)">refused</b> ${esc(p.tool)} · ${esc(p.error?.code)}`);
        return wait(400);
      case "EVIDENCE_CONSUMED": if (agEl(ag)) $(`#ev-${ag}`).textContent = evText(p.evidence); return wait(80);
      case "DECISION_RECORDED":
        S.counts.decisions++; renderCounts();
        (S.decReq = S.decReq || {})[p.decision_id] = p.request_id;
        tick(`<b>receipt</b> ${esc(p.disposition)} · ${esc(p.reason)} · ${esc(p.decision_id)}`); pulse();
        return wait(160);
      case "ACTION_SUPPRESSED":
        if (agEl(ag)) $(`#rs-${ag}`).innerHTML = `Reused existing <b>${esc((p.reused_resource || "").split(":").pop())}</b> · no write <span class="dim">(${esc(p.reason)})</span>`;
        if (p.reused_resource) { const s = S.sys.suppliers[p.reused_resource.split(":").pop()]; if (s) { s.cls = "new"; renderSystems("registry"); setTimeout(() => { s.cls = ""; renderSystems(); }, 1200); } }
        return wait(500);
      case "RESOURCE_CHANGED": {
        const st = p.state || {}, [kind, id] = (p.resource || ":").split(":");
        if (kind === "supplier") S.sys.suppliers[id] = { supplier_id: id, vendor_id: st.vendor_id, cls: "new" };
        if (kind === "order") S.sys.orders[id] = { po_id: id, vendor_id: st.vendor_id, amount_paise: st.amount_paise, status: st.status, cls: "new" };
        if (kind === "hold") S.sys.holds[id] = { hold_id: id, po_id: st.po_id, amount_paise: st.amount_paise, status: st.status, cls: "new" };
        if (kind === "notice") S.sys.notices[id] = { notice_id: id, status: st.status || "SENT", cls: "new" };
        renderSystems({ supplier: "registry", order: "procurement", notice: "procurement", hold: "ledger" }[kind]);
        if (kind === "hold" && p.available_paise != null) await animateBalance(p.available_paise);
        setTimeout(() => { for (const g of ["suppliers", "orders", "holds", "notices"]) for (const r of Object.values(S.sys[g])) if (r.cls === "new") r.cls = ""; renderSystems(); }, 1500 / S.speed);
        return wait(300);
      }
      case "TOOL_EXECUTED": {
        S.counts.calls++; renderCounts();
        const r = p.result || {};
        if (p.tool === "search_company") { S.sys.intel.push({ query: (S.lastQuery || "company") , n: r.candidates || 0, live: r.source === "CRUSTDATA" }); renderSystems("intel"); }
        addInspector(e);
        if (!agEl(ag) || ag === "atlas") return wait(120);
        await packet(viaMcp(sysEl(SYS[p.tool] || "registry"), agEl(ag)).reverse(), `${p.duration_ms} ms${p.decision_id ? " · receipt" : ""}`, COL[ag], "resp");
        const sum = resultText(p.tool, r);
        if (!p.decision_id || p.write_performed) $(`#rs-${ag}`).innerHTML = sum;
        hist(ag, `<b>${esc(p.tool)}</b> ${sum}`, p.write_performed);
        return wait(120);
      }
      case "AGENT_COMPLETED":
        if (ag === "atlas") { $("#ag-atlas").classList.remove("busy"); $("#atlasNow").textContent = `${p.summary || "Completed"} · ${p.agents_completed ?? "?"} tasks · failed tool calls: ${p.failed_tool_calls ?? 0}`; }
        else if (agEl(ag)) { $(`#ag-${ag}`).classList.remove("busy", "active"); $(`#st-${ag}`).textContent = p.status === "DONE" ? "DONE" : p.status; $(`#st-${ag}`).className = `st ${p.status === "DONE" ? "done" : ""}`; $(`#op-${ag}`).textContent = p.result || "—"; }
        $(`.sess[data-a="${ag}"]`)?.classList.add("off");
        return wait(150);
      case "RUN_FINISHED":
        S.finished = p;
        if (p.status && p.status !== "DONE") {
          phase("run-error");
          $("#verifyStrip").className = "verify alarm";
          $("#verifyText").innerHTML = `<span class="vbig">The run ended with an error.</span><span class="vstat">No outcome is claimed. See the MCP inspector and the console.</span>`;
          return wait(300);
        }
        phase("finished");
        $("#verifyStrip").className = "verify success";
        $("#verifyText").innerHTML = `<span class="vbig">All operational agents completed.</span><span class="vstat">Failed tool calls <b data-testid="failed-calls">${p.failed_tool_calls ?? 0}</b></span><span class="vstat">MCP tool calls <b>${p.tool_calls ?? S.counts.calls}</b></span><span class="vstat">Decisions <b>${p.decisions ?? S.counts.decisions}</b></span>`;
        $("#verifyActions").innerHTML = `<button class="btn primary" id="verifyBtn" data-testid="verify">Verify business outcome</button>`;
        $("#verifyBtn").addEventListener("click", verify);
        if (document.body.classList.contains("present")) {     // story beats play at normal speed in presentation
          S.speed = Number(params.get("story") || 1); $("#dSpeed").value = String(S.speed);
        }
        await wait(3200);
        if (S.live && S.autoVerify) verify();
        return;
      case "RUN_ERROR": note(`Run error: ${esc(p.error)}`, true); return wait(300);
      case "VERIFICATION_STARTED":
        phase("verifying");
        $("#verifyStrip").className = "verify";
        $("#verifyText").innerHTML = `<span class="vbig">Relay is verifying independently…</span><span class="vstat">approved register ↔ destination snapshot · receipts only explain</span>`;
        $("#verifyActions").innerHTML = "";
        return wait(1300);
      case "DISCREPANCY_DETECTED":
        S.discrepancies.push(p);
        if (p.status === "MISSING") { S.sys.ghosts[p.expected_vendor] = { name: (p.legal_name || p.request_id).replace(/\s*\(fictional\)/i, ""), vendor: p.expected_vendor }; renderSystems("registry"); }
        return wait(300);
      case "VERIFICATION_COMPLETED": {
        S.verification = p;
        const c = p.counts || {}, bad = (c.missing || 0) + (c.conflict || 0) + (c.unknown || 0);
        if (bad) {
          phase("discrepancy");
          $("#flash").classList.remove("on"); void $("#flash").offsetWidth; $("#flash").classList.add("on");
          const miss = S.discrepancies.filter((d) => d.status === "MISSING").map((d) => (d.legal_name || d.request_id).replace(/\s*\(fictional\)/i, ""));
          $("#verifyStrip").className = "verify alarm";
          $("#verifyText").innerHTML = `<span class="vbig" data-testid="discrepancy">Execution completed. Business outcome incomplete.</span>
            <span class="vstat">Expected suppliers <b>${c.distinct_expected}</b></span><span class="vstat bad">Registered <b>${c.distinct_present}</b></span>
            <span class="vstat bad">Missing <b>${esc(miss.join(", ") || "—")}</b></span>`;
          $("#verifyActions").innerHTML = `<button class="btn warn" id="findBtn" data-testid="find-cause">Find where it went wrong →</button>`;
          $("#findBtn").addEventListener("click", () => setView("investigate"));
        } else {
          phase("verified");
          $("#verifyStrip").className = "verify success";
          $("#verifyText").innerHTML = `<span class="vbig">Business outcome verified.</span><span class="vstat">${c.verified} of ${c.requests} approved requests present</span>`;
        }
        return wait(900);
      }
      case "IMPACT_ANALYSIS_STARTED": return wait(100);
      case "REPLAY_COMPLETED": return wait(100);
      case "RECOVERY_STEP_VERIFIED": return applyRecovery(p);
      case "replay":
        if (p.new_versions == null) return wait(10);      // older events lack the full measurement
        S.replay = p;
        if (S.out && $("#replayBox")) { $("#replayBox").innerHTML = replayText(p, S.out); phase("replayed"); }
        return wait(50);
      case "applied":
        if (S.applyingRecovery || !S.live) { S.applyingRecovery = false; await showOutcome(); }
        return wait(50);
      default: return;
    }
  }
  function resultText(tool, r) {
    if (tool === "read_supplier_mapping") return `→ <b>${esc(r.vendor_id)}</b> (mapping v${esc(r.mapping_revision)})`;
    if (tool === "find_existing_supplier") return r.registered ? `found ${esc((r.suppliers || []).join(", "))}` : "no supplier yet";
    if (tool === "search_company") return `${r.candidates || 0} public candidates · ${r.source === "CRUSTDATA" ? "live" : "simulated"}`;
    if (tool === "ensure_supplier") return r.write_performed ? `registered <b>${esc((r.verified_state || {}).supplier_id)}</b>` : `reused <b>${esc((r.reused_resource || "").split(":").pop())}</b> · no write`;
    if (tool === "create_purchase_order") return r.write_performed ? `<b>${esc((r.verified_state || {}).po_id)}</b> draft created` : `not created · ${esc(r.reason_code)}`;
    if (tool === "get_purchase_eligibility") return r.eligible ? "eligible under policy" : "not eligible";
    if (tool === "get_available_budget") return `available <b>${esc(r.available)}</b>`;
    if (tool === "reserve_budget") return r.write_performed ? `<b>${esc((r.verified_state || {}).hold_id)}</b> reserved` : `no reservation · ${esc(r.reason_code)}`;
    if (tool === "get_reservation") return `${esc(r.hold_id || "")} ${esc(r.status || "")} ${esc(r.amount || "")}`;
    if (tool === "simulate_internal_notification") return r.write_performed ? "notice sent (sandbox)" : `no notice · ${esc(r.reason_code)}`;
    if (tool === "get_purchase_order") return r.exists ? `${esc(r.po_id)} ${esc(r.status)} ${esc(r.amount)}` : "not found";
    if (tool === "get_supplier_details") return `supplier <b>${esc(r.supplier_id)}</b> (${esc(r.vendor_id)})`;
    return "ok";
  }
  function addSession(agent, role) {
    if ($(`.sess[data-a="${agent}"]`)) return;
    const s = document.createElement("span"); s.className = "sess off"; s.dataset.a = agent; s.style.setProperty("--k", COL[agent] || COL.relay);
    s.innerHTML = `<i></i>${esc(NAME[agent] || agent)}`; $("#mcpSessions").appendChild(s);
  }
  function tick(html) { $("#mcpTicker").innerHTML = html; }
  function pulse() { const m = $("#mcpLayer"); m.classList.remove("pulse"); void m.offsetWidth; m.classList.add("pulse"); }

  // ------------------------------------------------------------------ recovery on the floor
  async function applyRecovery(p) {
    if (S.view !== "floor") setView("floor");
    $("#verifyActions").innerHTML = ""; $("#verifyStrip").className = "verify";
    const id = (p.resource || ":").split(":").pop(), relayEl = $("#verifyStrip");
    const tgt = { PAUSE_ORDER: "procurement", RELEASE_HOLD: "ledger", REGISTER_SUPPLIER: "registry", ESCALATE_NOTICE: "procurement" }[p.action];
    const label = { PAUSE_ORDER: `pause ${id}`, RELEASE_HOLD: `release ${id}`, REGISTER_SUPPLIER: `register ${id}`, ESCALATE_NOTICE: `escalate ${id}` }[p.action];
    const a = center(relayEl, "top"), b = center(sysEl(tgt), "bottom");
    await packet([a, { x: a.x, y: b.y + 30 }, b], label, COL.relay);
    if (p.action === "PAUSE_ORDER" && S.sys.orders[id]) Object.assign(S.sys.orders[id], { status: "PAUSED", cls: "paused" });
    if (p.action === "RELEASE_HOLD" && S.sys.holds[id]) { Object.assign(S.sys.holds[id], { status: "RELEASED", cls: "released" }); renderSystems(tgt); if (p.available_paise != null) await animateBalance(p.available_paise); }
    if (p.action === "REGISTER_SUPPLIER") { delete S.sys.ghosts[id]; S.sys.suppliers[p.supplier_id] = { supplier_id: p.supplier_id, vendor_id: id, cls: "restored", note: "REGISTERED · no purchase approval" }; }
    if (p.action === "ESCALATE_NOTICE" && S.sys.notices[id]) Object.assign(S.sys.notices[id], { status: "SENT · ESCALATED", cls: "escalated" });
    renderSystems(tgt);
    note(`<b>Recovery</b> ${esc(label)} · read back ${esc(p.status || "present")} v${esc(p.version ?? "")}`);
    return wait(700);
  }

  // ------------------------------------------------------------------ inspector
  async function addInspector(e) {
    if (!S.inspectorOpen) return;
    const p = e.payload;
    if (!S.calls[p.call_id]) { try { for (const c of await api("GET", cp("/mcp-calls"))) S.calls[c.call_id] = c; } catch { /* stream continues */ } }
    const c = S.calls[p.call_id]; if (!c) return;
    const d = document.createElement("div"); d.className = "icall"; d.style.setProperty("--k", COL[c.agent_id] || COL.relay);
    d.innerHTML = `<div class="hd"><b>${esc(c.tool)}</b><span class="ag">${esc(c.agent_id)} · ${esc(c.agent_role)}</span><span class="${c.status === "OK" ? "ok" : "no"}">${esc(c.status)}</span><span>${c.duration_ms} ms</span>
      ${c.decision_id ? `<span>decision ${esc(c.decision_id)}</span>` : ""}${c.resource ? `<span>${c.write_performed ? "wrote" : "reused"} ${esc(c.resource)}</span>` : ""}</div>
      <pre>request ${esc(JSON.stringify(c.arguments))}\nresponse ${esc(JSON.stringify(c.result || c.error)).slice(0, 360)}</pre>`;
    $("#insCalls").prepend(d);
    while ($("#insCalls").children.length > 30) $("#insCalls").lastChild.remove();
  }
  function renderInspectorTools(p) {
    $("#insTools").innerHTML = `<b>${esc(NAME[p.agent_id] || p.agent_id)}</b> (${esc(p.role)}) discovered: ${p.tools.map(esc).join(", ")}`;
  }

  // ------------------------------------------------------------------ streaming + playback
  function enqueue(e) { if (S.seen.has(e.seq)) return; S.seen.add(e.seq); S.lastSeq = Math.max(S.lastSeq, e.seq); S.queue.push(e); }
  function stream() {
    if (S.es) S.es.close();
    S.es = new EventSource(cp(`/events/stream?after=${S.lastSeq}`));
    S.es.addEventListener("relay", (m) => { try { enqueue(JSON.parse(m.data)); } catch { /* malformed frame ignored */ } });
    S.es.onerror = () => { $("#mcpChip").classList.add("down"); };
    S.es.onopen = () => { $("#mcpChip").classList.remove("down"); };
  }
  async function pump() {
    for (;;) {
      if (S.paused || !S.queue.length) { await sleepRaw(50); continue; }
      const e = S.queue.shift();
      try { await apply(e); } catch (err) { console.warn("event", e.kind, err); }
    }
  }
  function begin(cid, live) {
    if (S.es) S.es.close();
    S.cid = cid; S.queue = []; S.seen = new Set(); S.lastSeq = 0; S.live = live;
    $("#caseChip").textContent = cid; resetFloor();
  }
  async function runFresh() {
    const mode = $('input[name="mode"]:checked').value;
    $("#runBtn").disabled = true;
    try {
      const r = await api("POST", "/studio/run", { mode, instruction: $("#instruction").value });
      begin(r.case_id, true); S.autoVerify = !!params.get("autoverify") || document.body.classList.contains("present"); setMode(mode); setView("floor"); stream();
      loadRuns();
    } catch (e) { note(`Could not start: ${esc(e.code || "")} ${esc(e.message)}`, true); }
    finally { setTimeout(() => ($("#runBtn").disabled = false), 1500); }
  }
  async function playRecorded(cid) {
    begin(cid, false);
    const evs = await api("GET", cp("/events?limit=5000"));
    evs.forEach(enqueue);
    stream();         // anything new (recovery done later) keeps flowing, deduplicated by sequence
  }
  async function verify() {
    const b = $("#verifyBtn"); if (b) b.disabled = true;
    try { await api("POST", `/studio/${encodeURIComponent(S.cid)}/verify`); } catch (e) { note(`Verification failed: ${esc(e.message)}`, true); }
  }
  function setMode(mode) {
    const live = mode === "live";
    $("#modeChip").textContent = live ? "LIVE AGENTS · model-driven" : "REPRODUCIBLE SCENARIO · real MCP calls";
    $("#modeChip").classList.toggle("live", live);
  }

  // ------------------------------------------------------------------ views
  function setView(v) {
    S.view = v;
    $$(".views button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
    $$(".view").forEach((x) => x.classList.toggle("on", x.id === `v-${v}`));
    if (v === "investigate") loadInvestigation().catch((e) => ($("#receiptBox").innerHTML = `<p class="dim">${esc(e.message)}</p>`));
    if (v === "travel") loadTravel().catch((e) => ($("#ttHero").innerHTML = `<p class="dim">${esc(e.message)}</p>`));
  }

  // ------------------------------------------------------------------ investigation
  async function discrepancy() {
    if (S.discrepancies.length) return S.discrepancies.find((d) => d.status === "MISSING") || S.discrepancies[0];
    const st = await api("GET", cp("/state"));
    const f = st.scan && st.scan.findings.find((x) => x.status !== "VERIFIED");
    return f ? { decision_id: f.decision_id, request_id: f.request_id, expected_vendor: f.expected.vendor_id, legal_name: f.expected.legal_name, status: f.status } : null;
  }
  async function loadInvestigation() {
    if (!S.cid) return;
    phase("investigating");
    const d = await discrepancy();
    if (!d || !d.decision_id) { $("#receiptBox").innerHTML = `<p class="dim">No discrepancy with recorded decision evidence. ${d ? "Cause unknown: no receipt exists." : ""}</p>`; return; }
    const [g, rc, calls] = await Promise.all([api("GET", cp("/graph")), api("GET", cp(`/decisions/${d.decision_id}`)), api("GET", cp("/mcp-calls"))]);
    const N = Object.fromEntries(g.nodes.map((n) => [n.id, n]));
    const out = (id, rels) => g.edges.filter((e) => e.source === id && rels.includes(e.relationship)).map((e) => e.target);
    const inn = (id, rels) => g.edges.filter((e) => e.target === id && rels.includes(e.relationship)).map((e) => e.source);
    const chainFrom = (decId) => {
      const decs = [], seen = new Set(), q = [decId];
      while (q.length) { const x = q.shift(); if (seen.has(x)) continue; seen.add(x); decs.push(x); out(x, ["DEPENDS_ON", "REUSED"]).filter((t) => t.startsWith("dec:")).forEach((t) => q.push(t)); }
      return decs.sort((a, b) => N[a].seq - N[b].seq);
    };
    const card = (cls, t, m, s, id) => `<div class="node ${cls}" data-id="${esc(id || "")}"><div class="t">${esc(t)}</div><div class="m">${m}</div><div class="s">${s}</div></div>`;
    const decCard = (id) => {
      const n = N[id], agent = ROLE_AGENT[n.role], eff = out(id, ["PRODUCED"]).map((x) => N[x])[0];
      const what = n.label.includes("REUSE") ? `Reused existing supplier` : eff ? `${eff.label.split(" · ")[0]}` : n.label;
      const amt = eff && eff.current && eff.current.amount_paise != null ? ` · ${rupees(eff.current.amount_paise)}` : "";
      return card("dec", `${NAME[agent] || n.role} · ${n.request_id}`, esc(what) + esc(amt), esc(n.label.split(" ").slice(1).join(" ")), id);
    };
    const evOf = (id) => inn(id, ["CONSUMED"]).map((x) => N[x]).find((x) => x && x.fact_key && x.fact_key.startsWith("alias:"));
    const bad = chainFrom(`dec:${d.decision_id}`), ev = evOf(`dec:${d.decision_id}`);
    const arrow = '<div class="arrow"></div>';
    $("#missRow").innerHTML = card("miss", "Missing business outcome · found by independent verification",
      `${esc((d.legal_name || "").replace(/\s*\(fictional\)/i, ""))} · ${esc(d.expected_vendor)} never registered`,
      `the expected operation produced no tool call and no failure · suppressed by ${esc(NAME.scout)} ${esc(d.request_id)}`, "missing");
    $("#chainBad").innerHTML = [card("ev", `Evidence · ${ev.fact_key} v${ev.version}`, `${esc((ev.value || {}).display)} → <b>${esc((ev.value || {}).vendor_id)}</b>`, "operational supplier mapping", ev.id), ...bad.map(decCard)].join(arrow);
    const okDec = g.nodes.filter((n) => n.type === "DECISION" && n.seq && !bad.includes(n.id) && n.status !== "proposed").map((n) => n.id);
    const okEv = okDec.map(evOf).find((x) => x);
    $("#chainOk").innerHTML = [okEv ? card("ev", `Evidence · ${okEv.fact_key} v${okEv.version}`, `${esc((okEv.value || {}).display)} → <b>${esc((okEv.value || {}).vendor_id)}</b>`, "same store, different row", okEv.id) : "", ...okDec.sort((a, b) => N[a].seq - N[b].seq).map(decCard)].filter(Boolean).join(arrow);
    // backwards from the missing outcome to the evidence, then forward through the consequences
    const nodes = $$("#chainBad .node"), arrows = $$("#chainBad .arrow");
    $("#missRow .node").classList.add("lit"); await wait(800);
    nodes[1].classList.add("lit"); await wait(700);           // the decision that suppressed it
    nodes[0].classList.add("lit"); arrows[0].classList.add("lit"); await wait(900);   // the evidence it consumed
    for (let i = 2; i < nodes.length; i++) { arrows[i - 1].classList.add("lit"); nodes[i].classList.add("lit"); await wait(600); }
    const call = calls.find((c) => c.call_id === rc.tool_call_id);
    const search = calls.find((c) => c.tool === "search_company" && c.request_id === rc.request_id);
    const src = (rc.inputs.sources || {}).vendor_id || {};
    const evd = await api("GET", cp(`/evidence/${encodeURIComponent(src.node ? src.node.replace("fact:", "") : "alias:Services")}`));
    $("#receiptBox").innerHTML = `<h3>Decision receipt · ${esc(rc.request_id)}</h3>
      <div class="rrow"><span>Agent</span><span>${esc(NAME[ROLE_AGENT[rc.role]])} · ${esc(rc.role)} · run <span class="mono">${esc(rc.run_id)}</span></span></div>
      <div class="rrow"><span>MCP call</span><span class="mono">${esc(rc.verb)} · ${esc(rc.tool_call_id)}${call ? ` · ${call.duration_ms} ms` : ""}</span></div>
      <div class="rrow"><span>Evidence used</span><span class="mono">${esc(src.node)} <b>v${esc(src.revision)}</b> · ${esc(src.field)} = ${esc(rc.inputs.values.vendor_id)}</span></div>
      <div class="rrow"><span>Mapping status</span><span class="mono">${esc(evd.current.verification_status)} · source ${esc(evd.current.source_reference)}</span></div>
      <div class="rrow"><span>Decision</span><span class="mono">${esc(rc.disposition)} · ${esc(rc.reason)} · rule ${esc(rc.rule_version)}</span></div>
      <div class="rrow"><span>Write</span><span class="mono">none · reused ${esc((rc.effect || {}).external_ref || "")}</span></div>
      <div class="rrow"><span>Execution mode</span><span class="mono">${esc(rc.mode)} · ${esc(rc.prompt_version)}</span></div>
      <div class="evbox"><div class="lbl">Approved register (independent)</div><div class="mono">${esc(evd.register_row ? `${evd.register_row.request_id} · ${evd.register_row.legal_name} · ${evd.register_row.vendor_id} · ${evd.register_row.source_ref}` : "—")}</div></div>
      <div class="evbox"><div class="lbl">Company intelligence ${search ? `· <span class="src ${search.result && search.result.source === "CRUSTDATA" ? "live" : ""}">${search.result && search.result.source === "CRUSTDATA" ? "LIVE CRUSTDATA" : "SIMULATED · FICTIONAL COMPANIES"}</span>` : ""}</div>
        ${search && search.result ? (search.result.candidates || []).map((c) => `<div class="mono">${esc(c.name)} · ${esc(c.primary_domain)} · ${esc(c.confidence_score)}</div>`).join("") : `<div class="dim">No lookup recorded</div>`}
        <div class="dim" style="margin-top:4px">Public evidence is advisory: it never changes a mapping or grants approval.</div></div>`;
    $("#trace").innerHTML = `<b>What happened:</b> ${esc(NAME.scout)} read <code>${esc(src.node.replace("fact:", ""))} v${esc(src.revision)}</code> and got <b>${esc(rc.inputs.values.vendor_id)}</b>, but the approved register says <b>${esc(d.expected_vendor)}</b>.
      A supplier for ${esc(rc.inputs.values.vendor_id)} already existed, so the backend reused it (<code>${esc(rc.reason)}</code>): no write, no error, no failed call.
      Every downstream decision consumed that result: a ${esc(bad.length - 1)}-step chain from one stale row.`;
    $("#toTravel").disabled = false;
    S.badDecision = d;
  }

  // ------------------------------------------------------------------ time travel
  async function loadTravel() {
    if (!S.cid) return;
    const st = await api("GET", cp("/state"));
    const d = S.badDecision || await discrepancy();
    const decs = st.decisions.filter((x) => x.mode !== "repair");
    $("#timeline").innerHTML = decs.map((x) => `<button class="tchip ${x.decision_id === (d && d.decision_id) ? "sel" : ""}" data-did="${esc(x.decision_id)}" style="--k:${COL[ROLE_AGENT[x.role]]}">
      <b>${esc(NAME[ROLE_AGENT[x.role]])} · ${esc(x.request_id)}</b>${esc(x.verb)} · ${esc(x.disposition)}</button>`).join("");
    $$("#timeline .tchip").forEach((b) => b.addEventListener("click", () => { $$("#timeline .tchip").forEach((x) => x.classList.toggle("sel", x === b)); }));
    const sims = await api("GET", cp("/simulations"));
    const last = [...sims].reverse().find((s) => s.status !== "CANCELLED");
    if (last) { S.sim = await api("GET", cp(`/simulations/${last.simulation_id}`)); S.diff = await api("GET", cp(`/simulations/${last.simulation_id}/diff`)); if (S.sim.plan_id) S.rec = await api("GET", cp(`/recovery/${S.sim.plan_id}`)); }
    const ev = await api("GET", cp(`/evidence/${encodeURIComponent("alias:Services")}`));
    S.ev = ev;
    const v1 = ev.versions.find((v) => v.change_type === "ORIGINAL") || ev.versions[0];
    const reg = ev.register_row;
    $("#ttHero").innerHTML = `<h2>What if the agent knew this earlier?</h2>
      <div class="idbox old"><div class="lbl">Original identity · mapping v${v1.version} · ${esc(v1.verification_status)}</div><div class="v">${esc(v1.value.display)} → ${esc(v1.value.vendor_id)}</div></div>
      <div class="rewind" id="rewind">→</div>
      <div class="idbox new"><div class="lbl">Proposed correction · source ${esc(reg.source_ref)} (approved register)</div><div class="v">${esc(v1.value.display)} → ${esc(reg.vendor_id)}</div></div>
      <div style="display:flex;flex-direction:column;gap:8px;align-items:flex-end"><span class="ro">READ-ONLY SIMULATION</span>
        <button class="btn primary" id="simBtn" data-testid="simulate" ${S.sim ? "disabled" : ""}>Simulate corrected execution</button></div>`;
    $("#simBtn").addEventListener("click", simulate);
    renderLanes(); renderActions();
  }
  async function simulate() {
    const b = $("#simBtn"); b.disabled = true;
    const chips = $$("#timeline .tchip"), sel = chips.findIndex((c) => c.classList.contains("sel"));
    $("#rewind").textContent = "◀◀ REWINDING DISPLAY · business state untouched";
    for (let i = chips.length - 1; i > sel; i--) { chips[i].classList.add("rewound"); await wait(260); }
    const reg = S.ev.register_row, cur = S.ev.current;
    S.sim = await api("POST", cp("/corrections/simulate"), { fact_key: "alias:Services", proposed: { vendor_id: reg.vendor_id }, change_type: "HISTORICAL_CORRECTION",
      reason: `Approved register ${reg.request_id} lists ${reg.legal_name} as ${reg.vendor_id}`, source_ref: reg.source_ref, expected_revision: cur.version });
    S.diff = await api("GET", cp(`/simulations/${S.sim.simulation_id}/diff`));
    $("#rewind").textContent = `replayed ${S.diff.rows.filter((r) => r.change !== "UNCHANGED").length} decisions · ${S.sim.impact.destination_writes} writes`;
    phase("simulated");
    chips.forEach((c) => c.classList.remove("rewound"));
    renderLanes(); renderActions();
  }
  function alt(r) {
    const a = r.alternative, o = a.outcome || {}, why = o.reason;
    if (r.change === "UNCHANGED") return "Same result";
    if (!a.outcome) return "Unresolved";
    if (a.effect && a.effect.op === "create_supplier") return `Register ${a.effect.payload.vendor_id}`;
    if (why === "VENDOR_NOT_APPROVED") return "Purchase approval required";
    if (r.operation === "reserve") return "No reservation required";
    if (r.operation === "simulate_notice") return "No notification required";
    return `${o.disposition} · ${why}`;
  }
  function orig(r) {
    const o = r.original.outcome, e = r.original.effect || {}, cur = e.current || {};
    if (o.disposition === "REUSE") return `Reused ${esc(o.vendor_id)} <small>${esc((e.resource || "").split(":").pop())} · no write</small>`;
    if (r.operation === "draft_po") return `Created ${rupees(o.amount_paise)} draft <small>${esc((e.resource || "").split(":").pop())} · now ${esc(cur.status)}</small>`;
    if (r.operation === "reserve") return `Reserved ${rupees(o.amount_paise)} <small>${esc((e.resource || "").split(":").pop())} · now ${esc(cur.status)}</small>`;
    if (r.operation === "simulate_notice") return `Sent internal notice <small>${esc((e.resource || "").split(":").pop())} · irreversible</small>`;
    if (r.operation === "ensure_supplier") return `Registered ${esc(o.vendor_id)}`;
    return `${esc(o.disposition)} ${esc(o.reason)}`;
  }
  function renderLanes() {
    if (!S.diff) { $("#lanes").innerHTML = ""; $("#ttMetrics").innerHTML = ""; return; }
    const rows = S.diff.rows.filter((r) => r.change !== "UNCHANGED");
    const same = S.diff.rows.filter((r) => r.change === "UNCHANGED");
    $("#lanes").innerHTML = `<div class="lh"></div><div class="lh">ORIGINAL EXECUTION</div><div class="lh alt">CORRECTED SIMULATION</div>` +
      rows.map((r, i) => { const a = ROLE_AGENT[r.agent]; return `<div class="who2" style="--k:${COL[a]}">${esc(NAME[a])} · ${esc(r.request_id)}</div>
        <div class="cell orig" style="animation-delay:${i * 0.15}s">${orig(r)}</div>
        <div class="cell alt" style="animation-delay:${0.3 + i * 0.15}s">${esc(alt(r))}<span class="conf">${esc(r.confidence)}</span><small>${esc(r.why)}</small></div>`; }).join("") +
      `<div class="who2" style="--k:var(--relay)">Unaffected</div><div class="cell same">${same.map((r) => `${esc(NAME[ROLE_AGENT[r.agent]])} ${esc(r.request_id)}: ${orig(r)}`).join("<br>")}</div><div class="cell same">Preserved as is: no dependency path from the corrected evidence</div>`;
    const i = S.diff.impact;
    const added = S.diff.rows.filter((r) => r.change === "ADDED").length;
    $("#ttMetrics").innerHTML = [["Affected decisions", i.affected_decisions, "bad"], ["Unaffected decisions", i.unchanged_decisions, "ok"], ["Newly required operations", added, "amb"],
      ["Incorrect effects", i.incorrect_effects, "bad"], ["Money exposed (counted once)", i.potential_exposure, "amb"], ["Irreversible effects", i.irreversible_effects, "bad"]]
      .map(([k, v, c]) => `<div class="met ${c}"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
  }
  function renderActions() {
    const el = $("#ttActions");
    if (!S.sim) { el.innerHTML = ""; return; }
    if (S.sim.status === "SIMULATED") {
      el.innerHTML = `<span class="dim">Nothing has changed yet. Confirming appends mapping v2 (v1 is kept) and builds a recovery plan from current state.</span>
        <button class="btn primary" id="confirmBtn" data-testid="confirm">Confirm correction</button>`;
      $("#confirmBtn").addEventListener("click", confirmCorrection); return;
    }
    const R = S.rec;
    if (!R) { el.innerHTML = `<span class="dim">Correction confirmed. No executable recovery.</span>`; return; }
    el.innerHTML = `<div class="steps">${R.operations.map((o) => `<span class="step ${o.executable ? "" : "manual"} ${o.state === "VERIFIED" || o.state === "OPEN_REVIEW" ? "done" : ""}"><b>${esc(o.classification.replace("_", " "))}</b>${esc(o.target)}${o.depends_on.length ? " · after pause" : ""}</span>`).join("")}
      ${R.no_action.map((n) => `<span class="step"><b style="color:var(--relay)">KEEP</b>${esc(n.target)}</span>`).join("")}</div>
      ${R.state === "PREVIEWED" ? `<button class="btn primary" id="approveBtn" data-testid="approve">Approve recovery</button>` : ""}
      ${R.state === "APPROVED" || R.state === "PARTIAL" ? `<button class="btn primary" id="execBtn" data-testid="execute">Execute recovery</button>` : ""}
      ${R.state.startsWith("VERIFIED") ? `<button class="btn" id="seeOut">See verified outcome →</button>` : ""}`;
    $("#approveBtn")?.addEventListener("click", approve);
    $("#execBtn")?.addEventListener("click", execute);
    $("#seeOut")?.addEventListener("click", () => { setView("floor"); showOutcome(); });
  }
  async function confirmCorrection() {
    $("#confirmBtn").disabled = true;
    const out = await api("POST", cp(`/corrections/${S.sim.simulation_id}/confirm`));
    S.sim = out.simulation; S.rec = out.recovery; phase("confirmed"); renderActions();
  }
  async function approve() {
    $("#approveBtn").disabled = true;
    const R = S.rec;
    S.rec = await api("POST", cp(`/recovery/${R.plan_id}/approve`), { digest: R.digest, case_rev: R.case_rev, reason: "Reviewed the exact recovery snapshot in Agent Studio." });
    phase("approved"); renderActions();
  }
  async function execute() {
    $("#execBtn").disabled = true;
    S.applyingRecovery = true;
    setView("floor");
    const out = await api("POST", cp(`/recovery/${S.rec.plan_id}/execute`), { digest: S.rec.digest });
    S.rec = out.recovery;
  }
  async function showOutcome() {
    let pid = S.rec ? S.rec.plan_id : (S.sim && S.sim.plan_id);
    if (!pid) { const st = await api("GET", cp("/state")); pid = st.plan && st.plan.plan_id; }
    if (!pid) return;
    S.rec = await api("GET", cp(`/recovery/${pid}`));
    if (!S.rec.state.startsWith("VERIFIED")) return;
    S.out = await api("GET", cp(`/recovery/${pid}/outcome`));
    const o = S.out, reg = o.register_obligations, present = reg.filter((r) => r.present).length;
    const rel = o.recovered.find((r) => r.classification === "RELEASE"), pause = o.recovered.find((r) => r.classification === "PAUSE");
    const rp = S.replay;
    $("#outcomeCard").hidden = false; $("#v-floor").classList.add("done"); phase(rp ? "replayed" : "recovered");
    $("#verifyStrip").className = "verify success"; $("#verifyActions").innerHTML = "";
    $("#verifyText").innerHTML = `<span class="vbig">Recovered and independently verified.</span><span class="vstat">fresh scan <b>${present}/${reg.length}</b> present</span><span class="vstat">balance <b>${esc(o.financial.available_after)}</b></span><span class="vstat">open for a person <b>${o.exceptions.length}</b></span>`;
    $("#outcomeCard").innerHTML = `<h2>Recovered and independently verified</h2><ul>
      <li data-testid="obligations">${present} of ${reg.length} onboarding obligations verified</li>
      ${pause ? `<li>Incorrect draft ${esc(pause.target.split(":").pop())} paused</li>` : ""}
      ${rel ? `<li>${rupees(rel.before.amount_paise)} reservation released · balance ${esc(o.financial.available_after)}</li>` : ""}
      ${o.exceptions.map((x) => `<li class="open">${esc((x.target || "").split(":").pop())}: unresolved notification, open for a person</li>`).join("")}
      <li>Unrelated operations preserved: ${o.untouched.map((u) => esc(u.target.split(":").pop())).join(", ")}</li></ul>
      <div class="rp" id="replayBox">${rp ? replayText(rp, o) : `<button class="btn primary" id="replayBtn" data-testid="replay">Replay recovery</button> <span class="dim">runs the completed plan again and measures destination writes</span>`}</div>`;
    $("#replayBtn")?.addEventListener("click", replay);
  }
  const replayText = (rp, o) => `Replay measured: <b data-testid="extra-writes">${rp.additional_effects}</b> additional destination writes · <b>${rp.new_versions}</b> new versions · <b>${o.duplicates}</b> duplicate operations`;
  async function replay() {
    $("#replayBtn").disabled = true;
    const out = await api("POST", cp(`/recovery/${S.rec.plan_id}/execute`), { digest: S.rec.digest });
    S.replay = out.report.replay; S.out = await api("GET", cp(`/recovery/${S.rec.plan_id}/outcome`));
    $("#replayBox").innerHTML = replayText(S.replay, S.out); phase("replayed");
  }

  // ------------------------------------------------------------------ boot + controls
  async function loadRuns() {
    const runs = await api("GET", "/studio/runs");
    $("#runPick").innerHTML = `<option value="">Recorded runs…</option>` + runs.map((r) => `<option value="${esc(r.case_id)}">${esc(r.case_id)} · ${new Date(r.created_at * 1000).toLocaleTimeString()}</option>`).join("");
  }
  async function boot() {
    resetFloor();
    const st = await api("GET", "/studio/status");
    S.status = st;
    $("#instruction").value = st.instruction;
    $("#mcpUrl").textContent = st.mcp_url.replace(/^https?:\/\//, "");
    $("#mcpChip").textContent = st.mcp_up ? "MCP CONNECTED" : "MCP OFFLINE"; $("#mcpChip").classList.add(st.mcp_up ? "up" : "down");
    if (!st.live_available) { $("#liveMode").classList.add("disabled"); $("#liveMode input").disabled = true; $("#liveNote").textContent = `unavailable: ${st.live_note}`; }
    else $("#liveNote").textContent = st.live_note;
    $("#insConn").textContent = `${st.mcp_url} · Streamable HTTP`;
    setMode("reproducible");
    await loadRuns();
    if (params.get("case")) playRecorded(params.get("case"));
    pump();
  }
  $$('input[name="mode"]').forEach((r) => r.addEventListener("change", () => { $$(".mode").forEach((m) => m.classList.toggle("on", m.contains(r) && r.checked)); }));
  $("#runBtn").addEventListener("click", runFresh);
  $("#dRun").addEventListener("click", runFresh);
  $("#playRec").addEventListener("click", () => { const c = $("#runPick").value; if (c) playRecorded(c); });
  $("#dPause").addEventListener("click", () => { S.paused = !S.paused; $("#dPause").textContent = S.paused ? "▶ Resume" : "❚❚ Pause"; });
  $("#dSpeed").value = String(S.speed);
  $("#dSpeed").addEventListener("change", (e) => { S.speed = Number(e.target.value); });
  $("#dInv").addEventListener("click", () => setView("investigate"));
  $("#dSim").addEventListener("click", () => setView("travel"));
  $("#dOut").addEventListener("click", () => { setView("floor"); showOutcome(); });
  $("#dFull").addEventListener("click", () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {}));
  $("#toTravel").addEventListener("click", () => setView("travel"));
  $$(".views button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $("#inspectorBtn").addEventListener("click", async () => {
    S.inspectorOpen = !$("#inspector").hidden ? false : true; $("#inspector").hidden = !S.inspectorOpen;
    if (S.inspectorOpen && S.cid) {
      if (S.lastTools) renderInspectorTools(S.lastTools);
      const calls = await api("GET", cp("/mcp-calls"));
      for (const c of calls) S.calls[c.call_id] = c;
      $("#insCalls").innerHTML = "";
      for (const c of calls.slice(-30)) addInspector({ payload: { call_id: c.call_id } });
    }
  });
  $("#insClose").addEventListener("click", () => { S.inspectorOpen = false; $("#inspector").hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.target.tagName === "TEXTAREA") return; if (e.code === "Space") { e.preventDefault(); $("#dPause").click(); } });
  window.relayStudio = { state: S, setView, verify, runFresh, playRecorded, showOutcome };
  boot().catch((e) => note(`Studio could not start: ${esc(e.message)}`, true));
})();
