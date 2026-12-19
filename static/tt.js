/* Relay · Time Travel. Every value on these screens comes from the backend: simulation, replay rows,
   recorded dependency edges, recovery plan and independent readbacks. Nothing here computes an outcome. */
"use strict";
(() => {
  const T = { ev: [], sel: null, detail: null, inv: null, sim: null, graph: null, diff: null, rec: null, out: null,
              gf: "all", df: "", node: null, intents: false, form: null, replay: null, q: "", animate: false };
  const cp = (p) => casePath(p);
  // busy() restores every button's disabled state when it finishes, so re-render after it returns.
  const act = async (btn, fn) => { const r = await busy(btn, fn); render(); return r; };
  const ek = (k) => encodeURIComponent(k);
  const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—");
  const short = (s, n = 10) => (s ? String(s).slice(0, n) : "—");
  const fmtVal = (v) => {
    if (v == null) return "—";
    if (typeof v !== "object") return esc(v);
    return Object.entries(v).filter(([k, x]) => !["logo"].includes(k) && x !== undefined)
      .map(([k, x]) => `<span class="tt-kv"><i>${esc(k)}</i>${esc(Array.isArray(x) ? x.join(", ") || "[]" : typeof x === "object" && x ? JSON.stringify(x) : x)}</span>`).join(" ");
  };
  const evName = (x) => (/^dec_/.test(x.evidence) ? `${label(x.evidence)} output` : x.evidence);
  const evVal = (v) => (v && typeof v === "object" ? (v.supplier_id ? `supplier ${v.supplier_id} (applied effect)` : JSON.stringify(v)) : JSON.stringify(v));
  const nm = (x) => (x.startsWith("dec:") ? label(x.slice(4)) : x.replace(/^fact:/, ""));
  const tone = { VERIFIED: "teal", APPROVED: "teal", CONFIRMED: "blue", UNVERIFIED: "amber", DISPUTED: "red" };
  const assessTone = { VALID: "teal", UNCHANGED_AFTER_REPLAY: "teal", RECOVERED: "teal", INVALIDATED: "red",
                       REQUIRES_REVIEW: "amber", INSUFFICIENT_EVIDENCE: "amber", POTENTIALLY_AFFECTED: "amber", SUPERSEDED: "neutral" };
  const classTone = { DETERMINISTIC: "teal", POLICY_DERIVED: "blue", MODEL_ESTIMATE: "amber", UNRESOLVED: "red" };
  const opTone = { PAUSE: "blue", RELEASE: "blue", CREATE_MISSING: "blue", MANUAL_REVIEW: "amber", NO_ACTION: "neutral", UNSUPPORTED: "red" };
  const stepTone = { VERIFIED: "teal", OPEN_REVIEW: "amber", PENDING: "neutral", DISPATCHED: "blue", UNKNOWN: "red", BLOCKED: "red" };

  // ---------------------------------------------------------------- loading
  async function load(full = true) {
    if (!S.caseId) return;
    T.ev = await api("GET", cp(`/evidence${T.q ? "?q=" + encodeURIComponent(T.q) : ""}`));
    if (full && !T.sim) {
      const sims = await api("GET", cp("/simulations"));
      const last = [...sims].reverse().find((s) => s.status !== "CANCELLED");
      if (last) await loadSim(last.simulation_id, false);
    }
    if (T.sel) { try { T.detail = await api("GET", cp(`/evidence/${ek(T.sel)}`)); } catch { T.detail = null; } }
    render();
  }
  async function loadSim(sid, anim = true) {
    T.sim = await api("GET", cp(`/simulations/${sid}`));
    [T.graph, T.diff] = await Promise.all([api("GET", cp(`/simulations/${sid}/graph`)), api("GET", cp(`/simulations/${sid}/diff`))]);
    T.rec = T.sim.plan_id ? await api("GET", cp(`/recovery/${T.sim.plan_id}`)) : null;
    T.out = T.rec && T.rec.state.startsWith("VERIFIED") ? await api("GET", cp(`/recovery/${T.rec.plan_id}/outcome`)) : null;
    if (!T.sel) T.sel = T.sim.fact_key;
    T.animate = anim;
  }
  async function reloadSim(anim = false) { if (T.sim) await loadSim(T.sim.simulation_id, anim); await load(false); }
  function reset() { Object.assign(T, { ev: [], sel: null, detail: null, inv: null, sim: null, graph: null, diff: null, rec: null, out: null, node: null, form: null, replay: null }); }

  // ---------------------------------------------------------------- render
  function render() {
    renderSteps(); renderEv(); renderSide(); renderSim(); renderImpact(); renderGraph(); renderDrawer(); renderDiff(); renderRec(); renderOut();
  }
  function renderSteps() {
    const done = { A: !!T.sel, B: !!T.sim, C: !!T.sim, D: !!T.sim, E: !!(T.rec && T.rec.state.startsWith("VERIFIED")), F: !!T.out };
    const now = !T.sel ? "A" : !T.sim ? "B" : T.sim.status === "SIMULATED" ? "C" : !T.out ? "E" : "F";
    $$("#ttSteps a").forEach((a) => { a.classList.toggle("done", done[a.dataset.s]); a.classList.toggle("now", a.dataset.s === now); });
  }

  // A — evidence explorer
  function renderEv() {
    const body = $("#ttEvBody");
    if (!S.state || !S.state.has_run) { body.innerHTML = `<tr><td colspan="7" class="empty">Run the agent on <b>Check</b> first, so there are decisions that consumed evidence.</td></tr>`; return; }
    body.innerHTML = T.ev.map((e) => `<tr class="clickable ${T.sel === e.id ? "sel" : ""}" data-id="${esc(e.id)}" tabindex="0">
        <td><b>${esc(e.name)}</b><div class="muted mono">${esc(e.id)} · ${esc(e.fact_type)}</div></td>
        <td>${fmtVal(e.simulatable ? e.current_value : { vendor_id: e.current_value.vendor_id, domain: e.current_value.domain })}</td>
        <td class="mono">${esc(e.source)}<div class="muted">${e.last_updated ? "updated " + when(e.last_updated) : "frozen register"}</div></td>
        <td class="mono">v${esc(e.version)}${e.versions > 1 ? ` <span class="muted">(${e.versions})</span>` : ""}</td>
        <td>${e.dependent_decisions ? `<b>${e.dependent_decisions}</b> <span class="muted">${esc(e.consuming_agents.join(", "))}</span>` : `<span class="muted">${esc(e.consuming_agents.join(", ") || "—")}</span>`}</td>
        <td>${badge(e.verification_status, tone[e.verification_status] || "neutral")}</td>
        <td><button class="btn small" data-inv="${esc(e.id)}">Investigate</button></td></tr>`).join("") ||
      `<tr><td colspan="7" class="empty">No evidence matches.</td></tr>`;
    $$("#ttEvBody tr.clickable").forEach((tr) => {
      const open = () => pick(tr.dataset.id);
      tr.addEventListener("click", (e) => { if (!e.target.closest("button")) open(); });
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
    });
    $$("#ttEvBody [data-inv]").forEach((b) => b.addEventListener("click", () => pick(b.dataset.inv, true)));
  }
  async function pick(id, focusInv = false) {
    T.sel = id; T.inv = null;
    T.detail = await api("GET", cp(`/evidence/${ek(id)}`));
    render();
    if (focusInv) { const n = $("#ttInvName"); n && n.focus({ preventScroll: false }); }
  }
  function renderSide() {
    const el = $("#ttSide"), d = T.detail;
    if (!d) { el.innerHTML = `<p class="muted">Select an evidence record to see its versions, the agents that consumed it, and outside evidence.</p>`; return; }
    if (d.read_only) {
      const r = d.register_row;
      el.innerHTML = `<h3>${esc(d.name)}</h3><p class="muted">Approved register · read-only. Relay compares the destination against this, and never edits it.</p>
        <div class="tt-block">${fmtVal({ vendor_id: r.vendor_id, legal_name: r.legal_name, domain: r.domain, terms: r.terms })}</div>
        <div class="muted mono">${esc(r.source_ref)} · ${esc(r.register_revision)}</div>`;
      return;
    }
    const cur = d.current, reg = d.register_row;
    const disagree = reg && cur.value.vendor_id && reg.vendor_id !== cur.value.vendor_id;
    el.innerHTML = `
      <h3>${esc(d.name)}</h3>
      <div class="tt-block"><div class="tt-lbl">Current value · v${cur.version}</div>${fmtVal(cur.value)}
        <div class="muted mono">source ${esc(cur.source_reference)} · ${esc(cur.change_type)}</div></div>
      ${disagree ? `<div class="tt-warn">The approved register <b>${esc(reg.request_id)}</b> says <b>${esc(reg.vendor_id)}</b> (${esc(reg.legal_name)}). This mapping says <b>${esc(cur.value.vendor_id)}</b>.</div>` : ""}
      <div class="tt-lbl">Version history</div>
      <ol class="tt-versions">${d.versions.map((v) => `<li class="${v.is_head ? "head" : ""}"><b>v${v.version}</b> ${fmtVal(v.value)}
        <div class="muted">${esc(v.change_type)} · ${esc(v.verification_status)} · recorded ${when(v.recorded_at)}
        ${v.effective_from ? ` · effective from ${when(v.effective_from)}` : " · effective always"}${v.effective_until ? ` until ${when(v.effective_until)}` : ""}
        ${v.supersedes_version ? ` · supersedes v${v.supersedes_version}` : ""}</div></li>`).join("")}</ol>
      <div class="tt-lbl">Consumed by · ${d.dependencies.length} recorded edge${d.dependencies.length === 1 ? "" : "s"}</div>
      <table class="feed tt-mini"><tbody>${d.dependencies.map((c) => `<tr><td>${esc(label(c.decision_id))}</td><td>${esc(c.role)} · ${esc(c.verb)}</td>
        <td class="mono">v${c.version} · ${esc(c.field)}</td><td>${badge(c.confidence === "VERIFIED_DEPENDENCY" ? "verified" : "possible", c.confidence === "VERIFIED_DEPENDENCY" ? "teal" : "amber")}</td></tr>`).join("") ||
        `<tr><td class="muted">No decision consumed this evidence.</td></tr>`}</tbody></table>
      <div class="tt-lbl">Outside evidence · Crustdata Company Identify</div>
      <div class="tt-inv">
        <input id="ttInvName" placeholder="Company name" value="${esc(reg ? reg.legal_name.replace(/\s*\(fictional\)/i, "") : "")}" aria-label="Company name">
        <input id="ttInvDomain" placeholder="Domain" aria-label="Company domain">
        <input id="ttInvId" placeholder="Crustdata ID" aria-label="Crustdata company ID">
        <label class="toggle" title="Off: labelled simulated evidence. On: real public lookup from the server (needs CRUSTDATA_API_KEY)."><input type="checkbox" id="ttInvLive"> live</label>
        <button class="btn small" id="ttInvBtn">Look up</button>
      </div>
      <div id="ttInvOut">${invHtml()}</div>
      <div class="tt-side-cta"><button class="btn primary" id="ttSimStart">Simulate correction →</button></div>`;
    $("#ttInvBtn").addEventListener("click", (e) => investigate(e.currentTarget));
    $("#ttSimStart").addEventListener("click", () => startForm());
  }
  function invHtml() {
    const r = T.inv;
    if (!r) {
      const past = (T.detail && T.detail.external) || [];
      return past.length ? `<p class="muted">${past.length} earlier lookup${past.length > 1 ? "s" : ""} recorded as external evidence (latest: ${esc(past[0].source)} ${esc(past[0].status)}).</p>` : "";
    }
    const L = r.lookup, live = L.source === "CRUSTDATA";
    const top = (L.candidates || [])[0];
    return `<div class="tt-src ${live ? "live" : "sim"}">${live ? "LIVE PUBLIC DATA" : "SIMULATED · FICTIONAL"} · ${esc(L.status)}${L.error ? " · " + esc(L.error) : ""}${L.cached ? " · cached" : ""}</div>
      <div class="tt-four">
        <div><div class="tt-lbl">Internal mapping</div>${fmtVal(r.internal_identity && { vendor_id: r.internal_identity.vendor_id, display: r.internal_identity.display })}</div>
        <div><div class="tt-lbl">Agent resolved</div>${r.agent_resolved ? fmtVal({ vendor_id: r.agent_resolved.vendor_id, supplier: r.agent_resolved.supplier_id, did: r.agent_resolved.disposition }) : "—"}</div>
        <div><div class="tt-lbl">Approved register</div>${r.register_identity ? fmtVal({ vendor_id: r.register_identity.vendor_id, domain: r.register_identity.domain }) : "—"}</div>
        <div><div class="tt-lbl">Public candidates</div>${(L.candidates || []).slice(0, 3).map((c) => `<div class="mono">${esc(c.name)} · ${esc(c.primary_domain)} · ${c.confidence_score != null ? Number(c.confidence_score).toFixed(2) : "—"}</div>`).join("") || "none"}</div>
      </div>
      ${r.flags.map((f) => `<div class="tt-warn"><b>${esc(f.kind.replaceAll("_", " ").toLowerCase())}</b> · ${esc(f.detail)}</div>`).join("")}
      <p class="muted">${esc(r.note)}</p>${top ? "" : ""}`;
  }
  async function investigate(btn) {
    await act(btn, async () => {
      T.inv = await api("POST", cp("/evidence/investigate"), { fact_key: T.sel, name: $("#ttInvName").value || null,
        domain: $("#ttInvDomain").value || null, company_id: $("#ttInvId").value || null, live: $("#ttInvLive").checked });
      $("#ttInvOut").innerHTML = invHtml();
      toast(`Recorded as external evidence (${T.inv.lookup.source}, ${T.inv.lookup.status}). Internal mapping unchanged.`, "info");
    });
  }

  // B — simulator
  function startForm() {
    const d = T.detail; if (!d || d.read_only) return;
    const cur = d.current, reg = d.register_row;
    const proposed = { ...cur.value };
    let reason = "", source = "";
    if (reg && reg.vendor_id !== cur.value.vendor_id) {
      proposed.vendor_id = reg.vendor_id;
      reason = `Approved register ${reg.request_id} lists ${reg.legal_name} as ${reg.vendor_id}; the worker table maps ${d.id.split(":")[1]} to ${cur.value.vendor_id}.`;
      source = reg.source_ref;
    }
    T.form = { key: d.id, base: cur, proposed, change_type: "HISTORICAL_CORRECTION", effective_from: "", reason, source };
    renderSim();
    document.getElementById("ttB").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function renderSim() {
    const el = $("#ttSimBody");
    $("#ttRo").style.visibility = T.form || T.sim ? "visible" : "hidden";
    if (T.form) {
      const f = T.form, fields = Object.keys(f.base.value).filter((k) => k !== "logo");
      el.innerHTML = `<div class="tt-compare">
          <div class="tt-col old"><div class="tt-lbl">Original evidence · ${esc(f.key)} v${f.base.version}</div>
            ${fields.map((k) => `<div class="tt-line del"><i>${esc(k)}</i><span>${esc(Array.isArray(f.base.value[k]) ? f.base.value[k].join(", ") : f.base.value[k])}</span></div>`).join("")}
            <div class="muted mono">source ${esc(f.base.source_reference)} · ${esc(f.base.change_type)} · ${esc(f.base.verification_status)}</div></div>
          <div class="tt-arrow">→</div>
          <div class="tt-col new"><div class="tt-lbl">Proposed corrected evidence</div>
            ${fields.map((k) => `<label class="tt-line add"><i>${esc(k)}</i><input data-field="${esc(k)}" data-arr="${Array.isArray(f.base.value[k]) ? 1 : ""}" value="${esc(Array.isArray(f.proposed[k]) ? f.proposed[k].join(", ") : f.proposed[k])}"></label>`).join("")}
            <div class="tt-types" role="radiogroup" aria-label="Correction type">
              ${[["HISTORICAL_CORRECTION", "Historical correction", "It was always wrong: re-check every past decision."],
                 ["NEW_INFORMATION", "New information", "True from a date on: past decisions before it stay valid."],
                 ["POLICY_CHANGE", "Policy change", "A rule changed from a date on: not retroactive."]].map(([v, t, s]) =>
                `<label class="tt-type ${f.change_type === v ? "on" : ""}"><input type="radio" name="ttType" value="${v}" ${f.change_type === v ? "checked" : ""}><b>${t}</b><span>${s}</span></label>`).join("")}
            </div>
            <div class="two"><label>Effective from <input type="date" id="ttEff" value="${esc(f.effective_from)}" ${f.change_type === "HISTORICAL_CORRECTION" ? "disabled" : ""}></label>
              <label>Evidence source <input id="ttSrc" value="${esc(f.source)}" placeholder="e.g. R1:G2"></label></div>
            <label>Reason <textarea id="ttReason" rows="2">${esc(f.reason)}</textarea></label>
          </div></div>
        <div class="tt-cta"><span class="muted">Simulation is read-only: the registry and the purchasing system are not touched.</span>
          <button class="btn ghost" id="ttFormCancel">Close</button><button class="btn primary" id="ttSimulate">Simulate impact</button></div>`;
      $$("#ttSimBody [data-field]").forEach((i) => i.addEventListener("input", () => {
        f.proposed[i.dataset.field] = i.dataset.arr ? i.value.split(",").map((x) => x.trim()).filter(Boolean) : i.value; }));
      $$('#ttSimBody input[name="ttType"]').forEach((r) => r.addEventListener("change", () => { f.change_type = r.value; renderSim(); }));
      $("#ttEff").addEventListener("input", (e) => (f.effective_from = e.target.value));
      $("#ttSrc").addEventListener("input", (e) => (f.source = e.target.value));
      $("#ttReason").addEventListener("input", (e) => (f.reason = e.target.value));
      $("#ttFormCancel").addEventListener("click", () => { T.form = null; renderSim(); });
      $("#ttSimulate").addEventListener("click", (e) => simulate(e.currentTarget));
      return;
    }
    if (T.sim) {
      const s = T.sim, i = s.impact;
      el.innerHTML = `<div class="tt-compare compact">
          <div class="tt-col old"><div class="tt-lbl">Original · ${esc(s.fact_key)} v${s.base_revision}</div>${Object.entries(i.previous_value).map(([k, v]) => `<div class="tt-line del"><i>${esc(k)}</i><span>${esc(Array.isArray(v) ? v.join(", ") : v)}</span></div>`).join("")}</div>
          <div class="tt-arrow">→</div>
          <div class="tt-col new"><div class="tt-lbl">Proposed · ${esc(s.change_type.replaceAll("_", " ").toLowerCase())}</div>${Object.entries(i.proposed_value).map(([k, v]) => `<div class="tt-line add"><i>${esc(k)}</i><span>${esc(Array.isArray(v) ? v.join(", ") : v)}</span></div>`).join("")}
            <div class="muted mono">source ${esc(s.source_ref)}${s.effective_from ? " · effective " + when(s.effective_from) : " · retroactive"}</div></div></div>
        <div class="tt-cta"><span class="muted">${s.status === "SIMULATED" ? `Simulated in ${i.compute_ms} ms · <b>${i.destination_writes}</b> destination writes · ${i.traversed_edges} edges traversed from ${i.reachable} reachable decisions` : `Simulation ${esc(s.status.toLowerCase())}`}</span>
          ${s.status === "SIMULATED" ? `<button class="btn ghost" id="ttCancelSim">Cancel simulation</button>` : ""}
          <button class="btn" id="ttNewSim">New simulation</button></div>`;
      $("#ttCancelSim") && $("#ttCancelSim").addEventListener("click", (e) => cancelSim(e.currentTarget));
      $("#ttNewSim").addEventListener("click", () => { if (T.detail && !T.detail.read_only) startForm(); else document.getElementById("ttA").scrollIntoView({ behavior: "smooth" }); });
      return;
    }
    el.innerHTML = `<p class="muted">Pick an evidence record above and choose <b>Simulate correction</b>.</p>`;
  }
  async function simulate(btn) {
    const f = T.form;
    await act(btn, async () => {
      const sim = await api("POST", cp("/corrections/simulate"), { fact_key: f.key, proposed: f.proposed, change_type: f.change_type,
        effective_from: f.change_type === "HISTORICAL_CORRECTION" ? null : (f.effective_from || null), reason: f.reason,
        source_ref: f.source, expected_revision: f.base.version });
      T.form = null; T.node = null;
      await loadSim(sim.simulation_id, true);
      render();
      toast(`Read-only simulation: ${sim.impact.affected_decisions} of ${sim.impact.decisions_examined} decisions change. Nothing was applied.`, "ok");
      document.getElementById("ttC").scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  async function cancelSim(btn) {
    await act(btn, async () => { await api("POST", cp(`/corrections/${T.sim.simulation_id}/cancel`)); T.sim = null; T.graph = null; T.diff = null; T.rec = null; T.out = null; render(); toast("Simulation cancelled. Nothing changed.", "info"); });
  }

  // C — impact
  function renderImpact() {
    const el = $("#ttImpactTiles"), det = $("#ttImpactDetail");
    if (!T.sim) { el.innerHTML = ""; det.innerHTML = ""; return; }
    const i = T.sim.impact;
    el.innerHTML = [
      tile("Decisions examined", i.decisions_examined, `${i.reachable} reachable · ${i.traversed_edges} edges`),
      tile("Affected", i.affected_decisions, `${i.direct} direct · ${i.indirect} indirect`, i.affected_decisions ? "red" : "teal"),
      tile("Unaffected", i.unchanged_decisions, i.not_applicable ? `${i.not_applicable} not yet in effect` : "no path or same result", "teal"),
      tile("Missing actions", i.missing_actions, "never happened, should have", i.missing_actions ? "amber" : ""),
      tile("Incorrect effects", i.incorrect_effects, `${i.reversible_operations} reversible · ${i.irreversible_effects} irreversible`, i.incorrect_effects ? "red" : ""),
      tile("Reserved exposure", esc(i.potential_exposure), `reserved ${esc(i.reserved)} · counted once`, i.potential_exposure_paise ? "amber" : ""),
      tile("Uncertain", i.uncertain, "model-dependent or untracked", i.uncertain ? "amber" : ""),
      tile("Destination writes", i.destination_writes, `simulated in ${i.compute_ms} ms`, "teal"),
    ].join("");
    det.innerHTML = `<div class="tt-impact-grid">
      <div><div class="tt-lbl">Fact</div><div class="mono">${esc(i.fact)} · ${esc(i.fact_type)}</div>
        ${Object.keys(i.previous_value).map((k) => `<div class="tt-line del"><i>${esc(k)}</i><span>${esc(i.previous_value[k])}</span></div><div class="tt-line add"><i>${esc(k)}</i><span>${esc(i.proposed_value[k])}</span></div>`).join("")}
        <div class="muted mono">evidence source ${esc(i.source)}</div></div>
      <div><div class="tt-lbl">Agents affected</div>${i.agents_affected.map((a) => badge(a, "red")).join(" ") || "none"}
        <div class="tt-lbl" style="margin-top:10px">Money</div>
        <div class="tt-money"><span>Reserved</span><b>${esc(i.reserved)}</b><span>Committed</span><b>${esc(i.committed)}</b><span>Transferred</span><b>${esc(i.transferred)}</b><span>Potential exposure</span><b>${esc(i.potential_exposure)}</b></div>
        <div class="muted">${esc(i.exposure_note)}</div></div></div>`;
  }

  function nodeCol(n) {
    return { EVIDENCE: 0, AGENT_RUN: 1, INTENT: 1, DECISION: 2, EXTERNAL_EFFECT: 3, MISSING_ACTION: 3, BUSINESS_OBLIGATION: 4, RECOVERY_ACTION: 4 }[n.type];
  }
  function renderGraph() {
    const box = $("#ttGraph");
    $("#ttLegend").innerHTML = T.graph ? `<span class="tlg ok">unaffected / verified</span><span class="tlg review">requires review / uncertain</span><span class="tlg invalid">invalidated / incorrect effect</span><span class="tlg proposed">proposed alternative</span><span class="tlg corrected">corrected evidence</span><span class="tlg dash">possible influence · proposed edge</span>` : "";
    if (!T.graph) { box.innerHTML = `<p class="muted">Simulate a correction to see the recorded dependency edges light up.</p>`; return; }
    const nodes = T.graph.nodes.filter((n) => T.intents || n.type !== "INTENT");
    const ids = new Set(nodes.map((n) => n.id));
    const edges = T.graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
    const W = 1220, NW = 196, NH = 40, colX = [52, 288, 524, 780, 1016], gap = 50;
    // rows: decisions by seq; everything else aligned to its neighbours, then de-overlapped per column
    const pos = {};
    const decs = nodes.filter((n) => n.type === "DECISION").sort((a, b) => a.seq - b.seq);
    decs.forEach((n, i) => (pos[n.id] = { x: colX[2], y: 34 + i * gap }));
    const nbrY = (id) => { const ys = edges.filter((e) => e.source === id || e.target === id).map((e) => pos[e.source === id ? e.target : e.source]).filter(Boolean).map((p) => p.y);
      return ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : null; };
    for (let pass = 0; pass < 3; pass++) for (const n of nodes) if (n.type !== "DECISION") { const y = nbrY(n.id); if (y != null) pos[n.id] = { x: colX[nodeCol(n)], y }; }
    for (const n of nodes) if (!pos[n.id]) pos[n.id] = { x: colX[nodeCol(n)], y: 34 };
    for (let c = 0; c < 5; c++) {
      const col = nodes.filter((n) => nodeCol(n) === c && n.type !== "DECISION").sort((a, b) => pos[a.id].y - pos[b.id].y);
      let last = -Infinity;
      for (const n of col) { pos[n.id].y = Math.max(pos[n.id].y, last + NH + 8); last = pos[n.id].y; }
    }
    const H = Math.max(...Object.values(pos).map((p) => p.y)) + NH + 20;
    const affected = (n) => n.impact_depth != null || ["invalid", "review", "proposed", "corrected"].includes(n.status);
    const shown = (n) => T.gf === "all" || (T.gf === "affected" && affected(n)) || (T.gf === "unaffected" && !affected(n)) || (T.gf === "uncertain" && n.status === "review");
    const D = (n) => (T.animate && n.impact_depth != null ? `style="animation-delay:${n.impact_depth * 0.38}s"` : "");
    const heads = ["Evidence", "Agents", "Decisions", "Effects · missing actions", "Obligations · recovery"];
    const path = (e) => {
      const a = pos[e.source], b = pos[e.target];
      if (a.x === b.x) { const x = a.x - 2, y1 = a.y + NH / 2, y2 = b.y + NH / 2; return `M${x},${y1} C${x - 40},${y1} ${x - 40},${y2} ${x},${y2}`; }
      const fwd = b.x > a.x, x1 = fwd ? a.x + NW : a.x, x2 = fwd ? b.x : b.x + NW, y1 = a.y + NH / 2, y2 = b.y + NH / 2, mx = (x1 + x2) / 2;
      return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
    };
    const lit = (e) => { const s = T.graph.nodes.find((n) => n.id === e.source), t = T.graph.nodes.find((n) => n.id === e.target);
      return s && t && s.impact_depth != null && t.impact_depth != null; };
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Dependency graph of evidence, agents, decisions and effects">
      <defs><marker id="ttArr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8z" fill="#9a9488"/></marker>
        <marker id="ttArrHot" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8z" fill="#b3372b"/></marker></defs>
      ${heads.map((h, i) => `<text x="${colX[i]}" y="16" class="tt-colhead">${h}</text>`).join("")}
      ${edges.map((e) => { const s = T.graph.nodes.find((n) => n.id === e.source), t = T.graph.nodes.find((n) => n.id === e.target), on = lit(e);
        return `<path d="${path(e)}" class="tt-edge ${on ? "hot" : ""} ${e.proposed || e.confidence !== "VERIFIED_DEPENDENCY" ? "dash" : ""} ${shown(s) && shown(t) ? "" : "dim"} ${on && T.animate ? "anim" : ""}" ${on && T.animate ? `style="animation-delay:${(s.impact_depth || 0) * 0.38}s"` : ""} marker-end="url(#${on ? "ttArrHot" : "ttArr"})"><title>${esc(e.relationship)} · ${esc(e.confidence)}${e.field ? " · " + esc(e.field) : ""}${e.evidence_version != null ? " · v" + esc(e.evidence_version) : ""} — ${esc(e.provenance)}</title></path>`; }).join("")}
      ${nodes.map((n) => { const p = pos[n.id];
        return `<g class="tt-node s-${n.status} t-${n.type} ${shown(n) ? "" : "dim"} ${T.node === n.id ? "sel" : ""} ${T.animate && n.impact_depth != null ? "pulse" : ""}" ${D(n)} data-node="${esc(n.id)}" tabindex="0" role="button" aria-label="${esc(n.type)} ${esc(n.label)}">
          <rect x="${p.x}" y="${p.y}" width="${NW}" height="${NH}" rx="8"/>
          <text x="${p.x + 10}" y="${p.y + 16}" class="tt-ntype">${esc(n.type.replace("_", " "))}</text>
          <text x="${p.x + 10}" y="${p.y + 31}" class="tt-nlabel">${esc(n.label.length > 28 ? n.label.slice(0, 27) + "…" : n.label)}</text></g>`; }).join("")}
    </svg>`;
    $$("#ttGraph .tt-node").forEach((g) => {
      const open = () => { T.node = g.dataset.node; T.animate = false; renderGraph(); renderDrawer(); };
      g.addEventListener("click", open); g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
    T.animate = false;
  }
  function renderDrawer() {
    const el = $("#ttDrawer");
    const n = T.graph && T.graph.nodes.find((x) => x.id === T.node);
    if (!n) { el.innerHTML = `<p class="muted">Click any node. Decisions show the evidence version they consumed, the original and recomputed outcome, and why it changed.</p>`; return; }
    const r = n.replay;
    let body = "";
    if (n.type === "DECISION" && r) {
      body = `<div class="tt-lbl">Agent</div><div>${esc(r.agent.role)} agent · <span class="mono">${esc(short(r.agent.run_id, 14))}</span> · ${esc(r.agent.mode)}</div>
        <div class="tt-lbl">Original decision</div><div>${badge(r.original.outcome.disposition, "neutral")} ${esc(r.recorded_reason)}</div>
        <div class="tt-lbl">Evidence consumed</div>${r.original_evidence.map((x) => `<div class="mono">${esc(evName(x))}${/^dec_/.test(x.evidence) ? "" : " v" + esc(x.version)} · ${esc(x.field)} = ${esc(evVal(x.value))}</div>`).join("") || "<div class='muted'>parent decisions only</div>"}
        ${r.corrected_evidence.length ? `<div class="tt-lbl">Corrected evidence</div>${r.corrected_evidence.map((x) => `<div class="mono tt-addtxt">${esc(x.evidence)} (proposed) · ${esc(x.field)} = ${esc(JSON.stringify(x.value))}</div>`).join("")}` : ""}
        <div class="tt-lbl">Dependency path (${esc(r.dependency.toLowerCase().replaceAll("_", " "))})</div>
        <div class="mono tt-path">${r.witness.map((w) => `${esc(nm(w.from))}${w.from.startsWith("fact:") ? " v" + w.from_revision : ""} → ${esc(nm(w.to))} <span class="muted">(${esc(w.field)})</span>`).join("<br>")}</div>
        <div class="tt-lbl">Original → recomputed</div>
        <div class="tt-line del"><i>was</i><span>${esc(r.original.outcome.disposition)} · ${esc(r.recorded_reason)} · effect ${esc(r.original.outcome.effect)}</span></div>
        <div class="tt-line add"><i>would be</i><span>${r.alternative.outcome ? `${esc(r.alternative.outcome.disposition)} · ${esc(r.recomputed_reason)} · effect ${esc(r.alternative.outcome.effect)}` : esc(r.recomputed_reason)}</span></div>
        <div class="tt-lbl">Why it changed</div><div>${r.changed_fields.length ? `fields ${r.changed_fields.map((f) => `<code>${esc(f)}</code>`).join(" ")} differ under the recorded rule <code>${esc(r.rule_version)}</code>` : "same result under the recorded rule"}</div>
        <div class="tt-lbl">Downstream</div><div>${r.downstream.map((d) => esc(label(d))).join(", ") || "none"}</div>
        <div class="tt-lbl">Replay</div><div>${badge(r.replay_confidence, classTone[r.replay_confidence])} ${badge(r.assessment, assessTone[r.assessment])} ${badge(r.recovery_eligibility.replaceAll("_", " "), r.recovery_eligibility === "ELIGIBLE" ? "blue" : r.recovery_eligibility === "MANUAL_REVIEW" ? "amber" : "neutral")}</div>
        ${r.reversibility_note ? `<div class="muted">${esc(r.reversibility_note)}</div>` : ""}`;
    } else if (n.type === "DECISION") {
      body = `<div>${badge(n.not_applicable ? "VALID · not yet in effect" : "VALID", "teal")}</div><p class="muted">${n.not_applicable ? "The corrected evidence was not in effect when this decision ran." : "No recorded dependency path from the corrected evidence. Preserved as is."}</p>
        <div class="tt-lbl">Recorded status</div><div class="mono">${esc(n.decision_status)}</div>`;
    } else {
      const extra = n.value ? fmtVal(n.value) : n.current ? fmtVal({ status: n.current.status, version: n.current.version, amount: n.current.amount_paise != null ? rupees(n.current.amount_paise) : undefined }) :
        n.operation ? fmtVal(n.operation.payload) : n.detail ? fmtVal(n.detail) : n.state ? `<span class="mono">${esc(n.state)}</span>` : "";
      body = `<div>${extra}</div>`;
    }
    const ins = T.graph.edges.filter((e) => e.target === n.id).length, outs = T.graph.edges.filter((e) => e.source === n.id).length;
    el.innerHTML = `<div class="tt-dtype">${esc(n.type.replaceAll("_", " "))}</div><h3>${esc(n.label)}</h3>${body}
      <div class="muted" style="margin-top:10px">${ins} incoming · ${outs} outgoing recorded edges</div>`;
  }

  // D — execution diff
  function renderDiff() {
    const el = $("#ttDiff"), sum = $("#ttDiffSummary");
    $("#ttToRecovery").disabled = !T.sim;
    if (!T.diff) { el.innerHTML = `<p class="muted">The diff appears after a simulation.</p>`; sum.innerHTML = ""; return; }
    sum.innerHTML = T.diff.summary.map((s) => `<span>${esc(s)}</span>`).join("");
    const rows = T.diff.rows.filter((r) => !T.df || r.tags.includes(T.df));
    const sign = { ADDED: "+", REMOVED: "−", MODIFIED: "~", UNCHANGED: "=", UNCERTAIN: "?" };
    const effTxt = (e) => (e ? `${esc(e.op)} <span class="mono">${esc(e.resource || e.key)}</span>${e.current ? ` · now ${esc(e.current.status || "present")}` : ""}${e.own === false ? " <span class='muted'>(reused, not produced)</span>" : ""}` : "<span class='muted'>no write</span>");
    el.innerHTML = `<div class="tt-diffhead"><span></span><span>Original execution</span><span>Recomputed with corrected evidence</span></div>` + (rows.map((r) => `
      <div class="tt-drow c-${r.change}">
        <div class="tt-dmeta"><b class="tt-sign">${sign[r.change] || "·"}</b><div><b>${esc(r.request_id)}</b> · ${esc(r.agent)}<div class="muted mono">${esc(r.operation)}</div></div></div>
        <div class="tt-dcell left">${badge(r.original.outcome.disposition, "neutral")} <span class="mono">${esc(r.original.outcome.reason)}</span>
          <div>${effTxt(r.original.effect)}</div>
          ${r.input_evidence.filter((x) => x.version !== "proposed").map((x) => `<div class="muted mono">${esc(evName(x))}${/^dec_/.test(x.evidence) ? "" : " v" + esc(x.version)} · ${esc(x.field)} = ${esc(evVal(x.value))}</div>`).join("")}</div>
        <div class="tt-dcell right">${r.alternative.outcome ? `${badge(r.alternative.outcome.disposition, r.change === "UNCHANGED" ? "neutral" : "blue")} <span class="mono">${esc(r.alternative.outcome.reason)}</span>` : badge("unresolved", "amber")}
          <div>${r.alternative.effect ? `${esc(r.alternative.effect.op)} <span class="mono">${esc(r.alternative.effect.key)}</span>` : "<span class='muted'>no write</span>"}</div>
          ${r.input_evidence.filter((x) => x.version === "proposed").map((x) => `<div class="mono tt-addtxt">${esc(x.evidence)} (proposed) · ${esc(x.field)} = ${esc(JSON.stringify(x.value))}</div>`).join("")}
          <div class="tt-dfoot">${r.changed_fields.map((f) => `<code>${esc(f)}</code>`).join(" ")}
            ${r.financial ? `<span class="tt-money-chip">${esc(r.financial.kind)} ${esc(rupees(r.financial.amount_paise))}</span>` : ""}
            ${r.change !== "UNCHANGED" ? badge(r.confidence, classTone[r.confidence]) : `<span class="muted">${esc(r.why)}</span>`}
            ${r.reversibility === "IRREVERSIBLE" ? badge("irreversible", "amber") : ""}</div></div>
      </div>`).join("") || `<p class="muted">No rows match this filter.</p>`);
  }

  // E — recovery
  function renderRec() {
    const el = $("#ttRecovery"), st = $("#ttPlanState");
    st.innerHTML = T.rec ? badge(T.rec.state, T.rec.state.startsWith("VERIFIED") ? "teal" : T.rec.state === "STALE" ? "red" : "blue") : "";
    if (!T.sim) { el.innerHTML = `<p class="muted">Confirm a simulated correction to generate a recovery plan from the current state.</p>`; return; }
    const s = T.sim, i = s.impact;
    if (s.status === "SIMULATED") {
      const n = T.sim.assessments.filter((a) => ["INVALIDATED", "REQUIRES_REVIEW", "INSUFFICIENT_EVIDENCE"].includes(a.assessment)).length;
      el.innerHTML = `<div class="tt-confirm">
          <div><h3>Confirm evidence correction</h3>
          <p>Confirming appends <b>${esc(s.fact_key)} v${s.base_revision + 1}</b> and keeps <b>v${s.base_revision}</b> exactly as it was.
          ${n ? `It marks <b>${n}</b> decision${n > 1 ? "s" : ""} stale so no new work can consume them, then builds a recovery plan from the current state of the purchasing system.` : "No past decision is affected, so no recovery plan is needed."}
          Nothing in the purchasing system changes until you approve and execute that plan.</p>
          ${s.change_type === "DISPUTED_EVIDENCE" ? `<p class="tt-warn">Disputed evidence cannot be confirmed.</p>` : ""}</div>
          <div class="tt-confirm-actions"><button class="btn primary" id="ttConfirm" ${s.change_type === "DISPUTED_EVIDENCE" ? "disabled" : ""}>Confirm correction</button>
            <button class="btn ghost" id="ttCancel2">Cancel simulation</button></div></div>`;
      $("#ttConfirm").addEventListener("click", (e) => confirmSim(e.currentTarget));
      $("#ttCancel2").addEventListener("click", (e) => cancelSim(e.currentTarget));
      return;
    }
    if (s.status === "CANCELLED") { el.innerHTML = `<p class="muted">This simulation was cancelled. Nothing changed.</p>`; return; }
    if (!T.rec) { el.innerHTML = `<p class="muted">Correction confirmed (version ${s.base_revision + 1}). ${i.affected_decisions ? "No executable recovery: every affected decision needs human review." : "No past decision needed recovery."}</p>`; return; }
    const idx = (o) => T.rec.operations.findIndex((x) => x.operation_id === o.operation_id);
    const R = T.rec, label2 = (id) => { const o = R.operations.find((x) => x.operation_id === id); return o ? `${o.classification} ${o.target}` : id; };
    const card = (o, k) => `<div class="tt-op ${o.executable ? "" : "manual"}">
        <div class="tt-op-h"><span class="tt-op-n">${k + 1}</span>${badge(o.classification.replace("_", " "), opTone[o.classification])}<b class="mono">${esc(o.target)}</b>
          <span class="tt-risk r-${o.risk}">${esc(o.risk)} risk</span><span class="tt-op-state">${badge(o.state.replace("_", " "), stepTone[o.state] || "neutral")}</span></div>
        <div class="tt-op-why">${esc(o.why)}</div>
        <div class="tt-op-grid">
          <div><div class="tt-lbl">Before</div>${fmtVal(o.before && { status: o.before.status, version: o.before.version, amount: o.before.amount_paise != null ? rupees(o.before.amount_paise) : undefined, vendor: o.before.vendor_id }) || "absent"}</div>
          <div><div class="tt-lbl">Desired</div>${fmtVal(Object.fromEntries(Object.entries(o.desired_state).filter(([k]) => k !== "goal_id")))}</div>
          <div><div class="tt-lbl">Preconditions</div>${fmtVal(o.required_state)}</div>
          <div><div class="tt-lbl">Depends on</div>${o.depends_on.map((d) => esc(label2(d))).join(", ") || "—"}${o.required_by.length ? `<div class="muted">required by ${o.required_by.map((d) => esc(label2(d))).join(", ")}</div>` : ""}</div>
        </div>
        <div class="tt-op-foot muted mono">permission ${esc(o.required_permission)} · verify: ${esc(o.verification)} · key ${esc(short(o.idempotency_key.split("|").pop(), 14))}</div>
      </div>`;
    const canApprove = R.state === "PREVIEWED", canExec = ["APPROVED", "PARTIAL"].includes(R.state), stale = R.state === "STALE";
    el.innerHTML = `
      <div class="tt-digest"><span class="tt-lbl">Plan snapshot digest</span><code>${esc(short(R.digest, 24))}…</code><span class="muted">${esc(R.approval_scope)}</span></div>
      ${R.policy_notes.map((n) => `<div class="tt-warn">${esc(n)}</div>`).join("")}
      <div class="tt-lbl">Executable recovery · dependency order</div>${R.executable.map((o) => card(o, idx(o))).join("") || "<p class='muted'>none</p>"}
      <div class="tt-lbl">Needs a person</div>${R.manual_review.map((o) => card(o, idx(o))).join("") || "<p class='muted'>none</p>"}
      ${R.unsupported.length ? `<div class="tt-lbl">Not supported automatically</div>${R.unsupported.map((u) => `<div class="tt-warn">${esc(label(u.decision_id))}: ${esc(u.why)}${u.current ? ` (now ${esc(u.current.status)} v${esc(u.current.version)})` : ""}</div>`).join("")}` : ""}
      <div class="tt-lbl">Left untouched (no action)</div><div class="tt-untouched">${R.no_action.map((c) => `<span class="mono">${esc(c.target)} v${esc(c.version)}</span>`).join("")}</div>
      <div class="tt-approve">
        <textarea id="ttApproveReason" rows="2" aria-label="Approval reason">Reviewed the exact recovery snapshot: ${R.operations.map((o) => `${o.classification.toLowerCase().replace("_", " ")} ${o.target}`).join(", ")}. Unaffected records untouched.</textarea>
        <div class="tt-approve-btns">
          <button class="btn primary" id="ttApprove" ${canApprove ? "" : "disabled"}>Approve recovery plan</button>
          <button class="btn ghost" id="ttReject" ${canApprove ? "" : "disabled"}>Reject</button>
          <button class="btn primary" id="ttExecute" ${canExec ? "" : "disabled"}>${R.state === "PARTIAL" ? "Retry (reconciles first)" : "Execute approved recovery"}</button>
          <button class="btn" id="ttRefresh" ${stale ? "" : "disabled"}>Refresh stale plan</button>
        </div>
      </div>
      <details class="tt-break" ${["PREVIEWED", "APPROVED"].includes(R.state) ? "" : "hidden"}><summary>Break it on purpose</summary>
        <p class="muted">Labelled simulation controls. They change the sandbox the way another system would, so you can watch Relay refuse a stale plan or recover a lost reply.</p>
        <button class="btn small" id="ttBreakIssue">Outside edit: issue the draft order</button>
        <button class="btn small" id="ttBreakAck">Drop the next release acknowledgement</button></details>`;
    $("#ttApprove").addEventListener("click", (e) => approve(e.currentTarget, "approve"));
    $("#ttReject").addEventListener("click", (e) => approve(e.currentTarget, "reject"));
    $("#ttExecute").addEventListener("click", (e) => execute(e.currentTarget));
    $("#ttRefresh").addEventListener("click", (e) => refreshPlan(e.currentTarget));
    const pauseOp = R.operations.find((o) => o.classification === "PAUSE");
    $("#ttBreakIssue").disabled = !pauseOp;
    $("#ttBreakIssue").addEventListener("click", (e) => act(e.currentTarget, async () => {
      await api("POST", cp("/sandbox/external-edit"), { resource: pauseOp.target, status: "ISSUED" });
      toast(`${pauseOp.target} was issued outside Relay. Executing now will refuse with STALE_PLAN.`, "info");
    }));
    $("#ttBreakAck").addEventListener("click", (e) => act(e.currentTarget, async () => {
      await api("POST", cp("/sandbox/faults"), { lose_ack_on: "RELEASE_HOLD" });
      toast("The next release will commit, but its reply will be lost. Relay must read back before retrying.", "info");
    }));
  }
  async function confirmSim(btn) {
    await act(btn, async () => {
      const out = await api("POST", cp(`/corrections/${T.sim.simulation_id}/confirm`));
      await reloadSim(); render(); await refresh();
      toast(`${out.simulation.fact_key} v${out.new_version} recorded; v${out.preserved_version} preserved. ${out.stale_decisions.length} decisions stale.${out.blocker ? " " + out.blocker.message : ""}`, "ok");
      document.getElementById("ttE").scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  async function approve(btn, decision) {
    await act(btn, async () => {
      const R = T.rec;
      try { await api("POST", cp(`/recovery/${R.plan_id}/approve`), { digest: R.digest, case_rev: R.case_rev, reason: $("#ttApproveReason").value, decision }); }
      finally { await reloadSim(); render(); await refresh(); }
      toast(decision === "approve" ? "Approved. The approval is bound to this exact snapshot digest." : "Plan rejected. Nothing changed.", "ok");
    });
  }
  async function execute(btn) {
    await act(btn, async () => {
      const R = T.rec;
      let out;
      try { out = await api("POST", cp(`/recovery/${R.plan_id}/execute`), { digest: R.digest }); }
      finally { await reloadSim(); render(); await refresh(); }
      const rec = out.recovery;
      if (rec.state.startsWith("VERIFIED")) { toast(`Recovery verified independently: ${out.report.verified_steps} steps read back, ${out.report.escalations_open} open for a person.`, "ok"); document.getElementById("ttF").scrollIntoView({ behavior: "smooth", block: "start" }); }
      else toast(`Recovery is ${rec.state}. Completed steps are kept; uncertain ones are read back before any retry.`, "err");
    });
  }
  async function refreshPlan(btn) {
    await act(btn, async () => { const fresh = await api("POST", cp(`/recovery/${T.rec.plan_id}/refresh`)); await reloadSim(); render(); await refresh();
      toast(`New plan from current state: ${fresh.operations.length} operations, ${fresh.unsupported.length} not supported automatically.`, "info"); });
  }

  // F — verified outcome
  function renderOut() {
    const el = $("#ttOutcome");
    const R = T.rec, done = R && R.state.startsWith("VERIFIED");
    $("#ttVerify").disabled = !done; $("#ttReplay").disabled = !done; $("#ttReport").disabled = !(R && R.incident_id);
    if (!T.out) { el.innerHTML = `<p class="muted">After recovery, Relay reads the purchasing system again, independently, and shows what is now true.</p>`; return; }
    const o = T.out, f = o.financial, rp = T.replay;
    const present = o.register_obligations.filter((r) => r.present).length;
    el.innerHTML = `<div class="tiles">
        ${tile("Approved suppliers present", `${present} of ${o.register_obligations.length}`, "fresh independent read", present === o.register_obligations.length ? "teal" : "amber")}
        ${tile("Recovered", o.recovered.length, "steps read back from the destination", "teal")}
        ${tile("Left untouched", o.untouched.length, "unaffected records, same version", "teal")}
        ${tile("Open exceptions", o.exceptions.length, "kept for a person", o.exceptions.length ? "amber" : "teal")}
        ${tile("Available budget", esc(f.available_after), `was ${esc(f.available_before)} · opening ${esc(f.opening)}`, "teal")}
        ${tile("Recovery time", o.duration_s != null ? `${o.duration_s}s` : "—", "approval to verified")}
        ${rp ? tile("Replay", `+${rp.additional_effects}`, `writes · ${rp.new_versions} new versions · ${o.duplicates} duplicates`, rp.additional_effects === 0 && o.duplicates === 0 ? "teal" : "red") : ""}
      </div>
      <table class="feed tt-ob"><thead><tr><th>Request</th><th>Original obligation</th><th>Corrected obligation</th><th>Verified now</th></tr></thead><tbody>
        ${o.original_obligations.map((x, i) => { const c = o.corrected_obligations[i]; const reg = o.register_obligations.find((r) => r.request_id === x.request_id);
          return `<tr class="${c.changed ? "chg" : ""}"><td><b>${esc(x.request_id)}</b> <span class="muted">${esc(x.task)}</span></td><td>${esc(x.expects)}</td><td>${c.changed ? `<b>${esc(c.expects)}</b>` : esc(c.expects)}</td>
            <td>${reg ? (reg.present ? badge(`${reg.vendor_id} present`, "teal") : badge(`${reg.vendor_id} missing`, "amber")) : verifiedFor(x)}</td></tr>`; }).join("")}
      </tbody></table>
      <div class="tt-impact-grid">
        <div><div class="tt-lbl">Recovered</div>${o.recovered.map((r) => `<div>${badge(r.classification.replace("_", " "), "teal")} <span class="mono">${esc(r.target)}</span> <span class="muted">${esc(r.verification)}</span></div>`).join("") || "—"}
          <div class="tt-lbl">Untouched</div>${o.untouched.map((u) => `<span class="mono tt-pill">${esc(u.target)} v${esc(u.version)}</span>`).join(" ")}</div>
        <div><div class="tt-lbl">Remaining exceptions</div>${o.exceptions.map((x) => `<div class="tt-warn">${esc(x.target || label(x.decision_id))}: ${esc(x.why)}</div>`).join("") || "none"}
          <div class="tt-lbl">Independent verification evidence</div>
          <div class="mono">${(o.report && o.report.checks || []).map((c) => `${c.ok ? "✓" : "✗"} ${esc(c.resource || c.control)}${c.readback ? " · " + esc(c.readback.status || "present") + " v" + esc(c.readback.version) : c.version != null ? " · v" + esc(c.version) : ""}`).join("<br>")}</div>
          ${o.report ? `<div class="muted">scan ${esc(short(o.report.after_scan_id, 14))} · ${o.report.after_scan_counts ? `${o.report.after_scan_counts.verified}/${o.report.after_scan_counts.requests} verified` : ""}</div>` : ""}</div></div>
      ${rp ? `<div class="callout teal"><strong>Replayed.</strong> ${rp.additional_effects} additional destination writes · ${rp.new_versions} new record versions · ${o.duplicates} duplicated operations · postconditions ${rp.postconditions_still_hold ? "still hold" : "do not hold"} (read back from the destination).</div>` : ""}`;
  }
  function verifiedFor(x) {
    const st = T.out.actual_state, id = x.expects.split(" ").pop();
    const all = [...st.orders.map((r) => ["order", r.po_id, r]), ...st.holds.map((r) => ["hold", r.hold_id, r]), ...st.notices.map((r) => ["notice", r.notice_id, r])];
    const hit = all.find(([, k]) => k === id);
    return hit ? badge(`${hit[1]} ${hit[2].status}`, hit[2].status === "DRAFT" || hit[2].status === "RELEASED" || hit[2].status === "PAUSED" ? "teal" : "amber") : "—";
  }
  async function verifyAgain(btn) {
    await act(btn, async () => { const v = await api("POST", cp(`/recovery/${T.rec.plan_id}/verify`)); T.out = v; renderOut(); await refresh();
      toast(`Fresh independent scan: ${v.fresh_scan.counts.verified}/${v.fresh_scan.counts.requests} verified · postconditions ${v.postconditions_ok ? "hold" : "FAIL"}.`, v.postconditions_ok ? "ok" : "err"); });
  }
  async function replayRecovery(btn) {
    await act(btn, async () => {
      const out = await api("POST", cp(`/recovery/${T.rec.plan_id}/execute`), { digest: T.rec.digest });
      T.replay = out.report.replay; T.out = await api("GET", cp(`/recovery/${T.rec.plan_id}/outcome`)); renderOut(); await refresh();
      toast(`Replay: ${T.replay.additional_effects} additional writes, ${T.replay.new_versions} new versions.`, T.replay.additional_effects === 0 ? "ok" : "err");
    });
  }
  async function report(btn) {
    await act(btn, async () => {
      const rep = await api("GET", cp(`/incidents/${T.rec.incident_id}/report`));
      const text = JSON.stringify(rep, null, 2);
      if (window.relayReady) { try { await navigator.clipboard.writeText(text); toast("Sanitized incident report copied.", "ok"); } catch { toast("Copy was refused by the browser.", "err"); } return; }
      const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
      a.download = `relay-incident-${T.rec.incident_id}.json`; a.click(); toast("Sanitized incident report downloaded.", "ok");
    });
  }

  // ---------------------------------------------------------------- wiring
  $("#ttSearch").addEventListener("input", (e) => { T.q = e.target.value; clearTimeout(T._qt); T._qt = setTimeout(() => load(false), 200); });
  $$("#ttGraphFilter .pill").forEach((p) => p.addEventListener("click", () => { T.gf = p.dataset.f; $$("#ttGraphFilter .pill").forEach((x) => x.classList.toggle("on", x === p)); renderGraph(); }));
  $("#ttShowIntents").addEventListener("change", (e) => { T.intents = e.target.checked; renderGraph(); });
  $$("#ttDiffFilter .pill").forEach((p) => p.addEventListener("click", () => { T.df = p.dataset.f; $$("#ttDiffFilter .pill").forEach((x) => x.classList.toggle("on", x === p)); renderDiff(); }));
  $("#ttToRecovery").addEventListener("click", () => document.getElementById("ttE").scrollIntoView({ behavior: "smooth", block: "start" }));
  $("#ttVerify").addEventListener("click", (e) => verifyAgain(e.currentTarget));
  $("#ttReplay").addEventListener("click", (e) => replayRecovery(e.currentTarget));
  $("#ttReport").addEventListener("click", (e) => report(e.currentTarget));
  $$("#ttSteps a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); document.querySelector(a.getAttribute("href")).scrollIntoView({ behavior: "smooth", block: "start" }); }));
  const baseGo = window.go;
  window.go = (tab) => {
    baseGo(tab);
    document.body.classList.toggle("tt-on", tab === "travel");
    if (tab === "travel") load().catch((e) => toast(e.message, "err"));
  };
  const onCase = () => { reset(); if (document.body.classList.contains("tt-on")) setTimeout(() => load().catch(() => {}), 300); };
  $("#casePick").addEventListener("change", onCase);
  $("#newCase").addEventListener("click", onCase);
  window.relayTT = { load, state: T };
})();
