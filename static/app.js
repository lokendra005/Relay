/* Relay v2 console. Every number is computed from the API; nothing here invents an outcome. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const rupees = (p) => {
  if (p == null) return "—";
  let s = String(Math.floor(p / 100));
  if (s.length > 3) {
    let head = s.slice(0, -3), tail = s.slice(-3), g = [];
    while (head.length > 2) { g.unshift(head.slice(-2)); head = head.slice(0, -2); }
    if (head) g.unshift(head);
    s = g.concat(tail).join(",");
  }
  return "₹" + s;
};

const S = { caseId: null, state: null, sel: null, finding: null, findingId: null, status: "", lookup: null, replays: [], lastError: null };

// ------------------------------------------------------------------ API
async function api(method, path, body) {
  if (window.relayReady) {                      // hosted build: the same Python engine, running in Pyodide
    const py = await window.relayReady;
    const out = JSON.parse(py(method, path, body ? JSON.stringify(body) : ""));
    if (out.status >= 400) { const e = new Error(out.body.message); e.status = out.status; e.code = out.body.code; e.detail = out.body.detail || {}; throw e; }
    return out.body;
  }
  const res = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { const e = new Error(data.message || res.statusText); e.status = res.status; e.code = data.code; e.detail = data.detail || {}; throw e; }
  return data;
}
const casePath = (p) => `/cases/${encodeURIComponent(S.caseId)}${p}`;

async function busy(btn, fn) {
  const all = $$("button");
  all.forEach((b) => (b.dataset.was = b.disabled ? "1" : "", b.disabled = true));
  btn && btn.classList.add("busy");
  try { return await fn(); }
  catch (e) { toast(`${e.code ? e.code + ": " : ""}${e.message}`, "err"); S.lastError = e; return undefined; }
  finally { btn && btn.classList.remove("busy"); all.forEach((b) => (b.disabled = b.dataset.was === "1")); renderButtons(); }
}

let toastTimer;
function toast(msg, kind = "info") {
  const t = $("#toast"); t.textContent = msg; t.className = `toast show ${kind}`;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("show"), 5200);
}

// ------------------------------------------------------------------ helpers
const label = (id) => (S.state && S.state.labels[id]) || id;
const decById = (id) => S.state.decisions.find((d) => d.decision_id === id);
function badge(text, tone = "neutral") { return `<span class="badge b-${tone}">${esc(text)}</span>`; }
function destRow(ref) {
  if (!ref) return null;
  const [kind, id] = ref.split(":");
  const d = S.state.destination;
  const t = { supplier: ["suppliers", "supplier_id"], order: ["orders", "po_id"], hold: ["holds", "hold_id"], notice: ["notices", "notice_id"] }[kind];
  return t ? d[t[0]].find((r) => r[t[1]] === id) : null;
}
function nodeName(node, rev) {
  if (node.startsWith("dec:")) return label(node.slice(4));
  if (node.startsWith("fact:")) return `${node.slice(5).replace(/^alias:/, "").replace(/^policy:/, "")}@${rev}`;
  if (node.startsWith("obs:")) return `budget@w${rev}`;
  if (node.startsWith("step:")) return "repair step";
  return node;
}
function decisionTitle(d) {
  const o = d.outcome || {};
  const ref = d.effect && d.effect.ref ? d.effect.ref.split(":")[1] : null;
  switch (d.verb) {
    case "ensure_supplier":
      if (d.disposition === "REUSE") return `Reused ${o.supplier_id || "supplier"}`;
      if (d.mode === "repair") return `Registered ${ref || o.supplier_id} for ${o.vendor_id}`;
      return d.disposition === "EXECUTE" ? `Created ${ref || "supplier"} for ${o.vendor_id}` : `Supplier ${d.disposition.toLowerCase()}`;
    case "draft_po": return d.disposition === "EXECUTE" ? `Draft ${o.po_id}` : `Draft ${o.po_id || ""} ${d.disposition.toLowerCase()}`;
    case "reserve": return d.disposition === "EXECUTE" ? `Hold ${o.hold_id}` : `Hold ${d.disposition.toLowerCase()}`;
    case "simulate_notice": return d.disposition === "EXECUTE" ? `Notice ${o.notice_id} sent` : `Notice ${d.disposition.toLowerCase()}`;
    default: return `${d.disposition} — ${d.reason}`;
  }
}
function evidenceText(d) {
  if (d.disposition === "REUSE") return `<span class="mono">No second write</span> · reuses ${esc(d.outcome.supplier_id)}`;
  if (!d.effect) return `<span class="muted">No write · ${esc(d.reason)}</span>`;
  const row = destRow(d.effect.ref);
  if (!row) return `<span class="mono">${esc(d.effect.ref || "—")}</span> ${badge(d.effect.state, d.effect.state === "UNKNOWN" ? "red" : "neutral")}`;
  if (d.verb === "ensure_supplier") return `<span class="mono">${esc(row.supplier_id)} · ${esc(row.vendor_id)} · ${esc(row.terms)}</span>`;
  if (d.verb === "draft_po") return `<span class="mono">${esc(row.vendor_id)} / ${esc(row.status)}</span> · ${rupees(row.amount_paise)}`;
  if (d.verb === "reserve") return `${rupees(row.amount_paise)} <span class="mono">${esc(row.status.toLowerCase())}</span>`;
  if (d.verb === "simulate_notice") return `<span class="mono">${esc(row.notice_id)} / ${esc(row.status)}</span>`;
  return esc(d.effect.ref);
}
function statusBadge(d) {
  switch (d.status) {
    case "STALE": return badge("stale", "amber");
    case "SUPERSEDED": return badge("superseded", "neutral");
    case "REMEDIATED": return badge("remediated", "teal");
    case "ESCALATED": return badge("human review", "amber");
  }
  if (d.disposition === "REUSE") return badge("reused", "blue");
  if (d.effect && d.effect.state === "APPLIED") return badge("verified", "teal");
  if (d.effect && d.effect.state === "UNKNOWN") return badge("unknown", "red");
  return badge(d.disposition.toLowerCase(), d.disposition === "DENY" ? "red" : "neutral");
}
const REASONS = {
  NEW_SUPPLIER: "No applied supplier existed for this vendor, so the dispatcher created one and read it back.",
  SAME_VENDOR_SAME_TERMS: "Onboarding was skipped: an applied supplier already existed for the same vendor and terms, so this goal reused it. The goal is still recorded as its own obligation, with a hard edge to the decision that owns the effect.",
  DRAFT_WITHIN_POLICY: "The supplier decision was eligible and policy P1 approves this vendor, so a draft order was written and read back.",
  FUNDS_AVAILABLE: "The draft was verified DRAFT at the destination and the observed budget covered it, so a hold was reserved.",
  NOTIFY_DRAFT: "A simulated internal notice was recorded against the draft. It is SENT and cannot be unsent.",
  REPAIR_REGISTER: "Created by a reviewed repair step from the corrected mapping. It replaces the superseded reuse decision for the same goal.",
  VENDOR_NOT_APPROVED: "Policy does not approve this vendor for purchasing.",
  NO_ELIGIBLE_DRAFT: "No eligible draft order exists.",
};

function drawGraph(plan) {
  const st = S.state;
  const affected = new Set(plan ? plan.correction.affected.nodes : []);
  const controls = new Set(plan ? plan.controls.map((c) => c.decision_id) : []);
  const corrected = plan ? `fact:${plan.correction.fact_key}` : null;
  const nodes = new Map();
  const depth = new Map();
  const decs = [...st.decisions].sort((a, b) => a.seq - b.seq);
  const key = (src, rev) => (src.startsWith("dec:") ? src : `${src}@${rev}`);
  st.edges.forEach((e) => { if (!e.src.startsWith("dec:")) { const k = key(e.src, e.src_revision); if (!nodes.has(k)) { nodes.set(k, { id: k, kind: e.src.startsWith("fact:") ? "fact" : e.src.startsWith("step:") ? "step" : "obs", name: nodeName(e.src, e.src_revision), src: e.src, rev: e.src_revision }); depth.set(k, 0); } } });
  decs.forEach((d) => {
    const k = `dec:${d.decision_id}`;
    const ins = st.edges.filter((e) => e.dst === k);
    let dp = 1;
    ins.forEach((e) => { const sk = key(e.src, e.src_revision); dp = Math.max(dp, (depth.get(sk) ?? 0) + 1); });
    depth.set(k, dp);
    nodes.set(k, { id: k, kind: "dec", d, name: d.label });
  });
  // place obs/step nodes one column before their consumer
  st.edges.forEach((e) => { const sk = key(e.src, e.src_revision); const n = nodes.get(sk); if (n && (n.kind === "obs" || n.kind === "step")) depth.set(sk, Math.max(0, depth.get(e.dst) - 1)); });
  const cols = new Map();
  [...nodes.values()].forEach((n) => { const c = depth.get(n.id); if (!cols.has(c)) cols.set(c, []); cols.get(c).push(n); });
  const W = 168, H = 48, GX = 64, GY = 18, ROW = H + GY;
  const firstUse = (n) => Math.min(...st.edges.filter((e) => key(e.src, e.src_revision) === n.id).map((e) => (decById(e.dst.slice(4)) || { seq: 1e9 }).seq), 1e9);
  const yc = new Map();   // centre y in row units
  [...cols.keys()].sort((a, b) => a - b).forEach((c) => {
    const arr = cols.get(c);
    arr.forEach((n) => {
      const parents = st.edges.filter((e) => e.dst === n.id).map((e) => yc.get(key(e.src, e.src_revision))).filter((v) => v != null);
      n.want = parents.length ? parents.reduce((a, b) => a + b, 0) / parents.length : null;
    });
    const fixed = arr.filter((n) => n.want == null).sort((a, b) => firstUse(a) - firstUse(b));
    fixed.forEach((n, i) => (n.want = i));
    arr.sort((a, b) => a.want - b.want || (a.kind === "dec" && b.kind === "dec" ? a.d.seq - b.d.seq : 0));
    let last = -Infinity;
    arr.forEach((n) => { const y = Math.max(n.want, last + 1); yc.set(n.id, y); last = y; });
  });
  const minY = Math.min(...yc.values()), maxY = Math.max(...yc.values());
  const width = cols.size * (W + GX) + 20, height = (maxY - minY + 1) * ROW + 20;
  const pos = new Map();
  [...cols.entries()].forEach(([c, arr]) => arr.forEach((n) => pos.set(n.id, { x: 10 + c * (W + GX), y: 10 + (yc.get(n.id) - minY) * ROW })));
  const hot = (e) => affected.has(e.dst.slice(4)) && ((e.src.startsWith("dec:") && affected.has(e.src.slice(4))) || (e.src === corrected && plan && e.src_revision === plan.correction.from_revision));
  let svg = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="Dependency graph">`;
  svg += `<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="#9aa0a8"/></marker><marker id="ahh" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="#b86e00"/></marker><marker id="aht" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="#0b7a6f"/></marker></defs>`;
  st.edges.forEach((e) => {
    const a = pos.get(key(e.src, e.src_revision)), b = pos.get(e.dst);
    if (!a || !b) return;
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x - 2, y2 = b.y + H / 2, mx = (x1 + x2) / 2;
    const repairEdge = e.src.startsWith("step:") || (decById(e.dst.slice(4)) || {}).mode === "repair";
    const cls = repairEdge ? "repair" : e.kind === "possible" ? "possible" : hot(e) ? "hard hot" : "hard";
    svg += `<path class="gedge ${cls}" d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}" marker-end="url(#${cls.includes("hot") ? "ahh" : cls === "repair" ? "aht" : "ah"})"><title>${esc(nodeName(e.src, e.src_revision))} → ${esc(label(e.dst.slice(4)))} · ${esc(e.field_path)} (${e.kind})</title></path>`;
  });
  nodes.forEach((n) => {
    const p = pos.get(n.id);
    let fill = "#fff", stroke = "#4a4f57", sub = "";
    if (n.kind === "fact") { fill = "#e3ecf8"; stroke = "#2c5fa8"; const f = st.facts.find((x) => `fact:${x.fact_key}` === n.src && x.revision === n.rev); sub = f ? (f.value.vendor_id ? `→ ${f.value.vendor_id}${f.superseded ? " · superseded" : ""}` : (f.value.approved_vendors ? `approves ${f.value.approved_vendors.join(",")}` : "")) : ""; if (n.src === corrected && plan && n.rev === plan.correction.from_revision) { fill = "#fdf0d9"; stroke = "#b86e00"; } }
    else if (n.kind === "obs") { fill = "#f4f1ea"; stroke = "#9aa0a8"; sub = "observed budget"; }
    else if (n.kind === "step") { fill = "#dcf2ee"; stroke = "#0b7a6f"; sub = "verified repair"; }
    else {
      const d = n.d; sub = controls.has(d.decision_id) ? `${d.role} · control` : `${d.role} · ${d.disposition}`;
      if (affected.has(d.decision_id)) { fill = "#fdf0d9"; stroke = "#b86e00"; }
      if (d.mode === "repair") { fill = "#dcf2ee"; stroke = "#0b7a6f"; }
      if (controls.has(d.decision_id)) { stroke = "#17191c"; }
    }
    const title = n.kind === "dec" ? `${n.name} · ${decisionTitle(n.d)}` : n.name;
    svg += `<g class="gnode" data-node="${esc(n.id)}" transform="translate(${p.x},${p.y})"><rect width="${W}" height="${H}" rx="8" fill="${fill}" stroke="${stroke}" ${n.kind === "dec" && controls.has(n.d.decision_id) ? 'stroke-dasharray="0"' : ""}/>
      <text x="10" y="19">${esc(title.length > 24 ? title.slice(0, 23) + "…" : title)}</text><text class="small" x="10" y="36">${esc(sub)}</text></g>`;
  });
  svg += "</svg>";
  $("#graph").innerHTML = svg;
  $$("#graph .gnode").forEach((g) => g.addEventListener("click", () => nodeInfo(g.dataset.node)));
}
function nodeInfo(id) {
  const st = S.state, box = $("#nodeInfo");
  if (id.startsWith("dec:")) {
    const d = decById(id.slice(4));
    const ins = st.edges.filter((e) => e.dst === id).map((e) => `${nodeName(e.src, e.src_revision)} → <b>${esc(e.field_path)}</b> (${e.kind})`).join("; ");
    box.innerHTML = `<b>${esc(d.label)}</b> · ${esc(d.verb)} · rule <span class="mono">${esc(d.verb)}.v1</span> · ${esc(d.disposition)} ${esc(d.reason)} · status ${esc(d.status)}<br>Consumed: ${ins || "nothing"}`;
  } else {
    const [src, rev] = id.split("@");
    const f = st.facts.find((x) => `fact:${x.fact_key}` === src && String(x.revision) === rev);
    box.innerHTML = f ? `<b>${esc(f.fact_key)}@${f.revision}</b> ${f.superseded ? badge("superseded", "neutral") : badge("head", "teal")} <span class="mono">${esc(JSON.stringify(f.value))}</span> · source ${esc(f.source_ref)} · reviewer ${esc(f.reviewer)}` : esc(id);
  }
}


// ------------------------------------------------------------------ boot
async function boot() {
  try { const h = await api("GET", "/health"); $("#health").textContent = h.ok ? "API healthy" : "API unhealthy"; }
  catch { $("#health").textContent = "API unreachable"; }
  const cases = await api("GET", "/cases");
  if (!cases.length) { const c = await api("POST", "/cases", { scenario: "aster" }); S.caseId = c.case_id; }
  else S.caseId = cases[0].case_id;
  await loadCases(); await refresh();
}
async function loadCases() {
  const cases = await api("GET", "/cases");
  $("#casePick").innerHTML = cases.map((c) => `<option value="${esc(c.case_id)}" ${c.case_id === S.caseId ? "selected" : ""}>${esc(c.case_id)}</option>`).join("");
}
async function refresh() {
  S.state = await api("GET", casePath("/state"));
  const sc = S.state.scan;
  if (sc) {
    const pick = sc.findings.find((f) => f.finding_id === S.findingId) ||
      sc.findings.find((f) => S.finding && f.request_id === S.finding.finding.request_id) ||
      sc.findings.find((f) => f.status !== "VERIFIED") || null;
    S.findingId = pick ? pick.finding_id : null;
    if (S.findingId) { try { S.finding = await api("GET", casePath(`/findings/${S.findingId}`)); } catch { S.finding = null; } }
    else S.finding = null;
  } else { S.finding = null; S.findingId = null; }
  renderAll();
}
function renderAll() { renderHeader(); renderBatch(); renderHero(); renderDetail(); renderImpact(); renderVerify(); renderButtons(); renderGuide(); }
const time = (t) => (t ? new Date(t * 1000).toLocaleTimeString() : "—");
function tile(k, v, s, tone = "") { return `<div class="tile ${tone}"><div class="k">${esc(k)}</div><div class="v">${v}</div><div class="s">${s}</div></div>`; }
const stTone = (s) => ({ VERIFIED: "teal", MISSING: "amber", CONFLICT: "red", UNKNOWN: "red" }[s] || "neutral");

function renderHeader() {
  const st = S.state;
  $("#chipMode").textContent = st.mode === "model" ? "LIVE MODEL + SCRIPTED" : "SCRIPTED";
  if ($("#bannerReg")) $("#bannerReg").textContent = st.register_revision;
  const sc = st.scan, chip = $("#chipScan");
  if (!sc) { chip.textContent = "NO SCAN"; chip.className = "chip"; }
  else if (!sc.complete) { chip.textContent = `SCAN INCOMPLETE ${time(sc.ended_at)}`; chip.className = "chip red"; }
  else { chip.textContent = `SCAN ${time(sc.ended_at)}`; chip.className = sc.counts.verified === sc.counts.requests ? "chip teal" : "chip amber"; }
  const inc = st.incidents[st.incidents.length - 1], ic = $("#chipIncident");
  if (!inc) { ic.textContent = "NO INCIDENT"; ic.className = "chip"; }
  else if (inc.status === "OPEN") { ic.textContent = "INCIDENT OPEN"; ic.className = "chip amber"; }
  else if (inc.status === "REVIEW_OPEN") { ic.textContent = "REPAIRED · REVIEW OPEN"; ic.className = "chip amber"; }
  else { ic.textContent = "RESOLVED"; ic.className = "chip teal"; }
  const plan = st.plan;
  $$(".tab").forEach((t) => t.classList.remove("done"));
  if (sc) $('[data-tab="batch"]').classList.add("done");
  if (st.corrections.length) $('[data-tab="detail"]').classList.add("done");
  if (plan && ["APPROVED", "APPLYING", "PARTIAL", "VERIFIED", "VERIFIED_WITH_REVIEW"].includes(plan.state)) $('[data-tab="impact"]').classList.add("done");
  if (plan && plan.state.startsWith("VERIFIED")) $('[data-tab="verify"]').classList.add("done");
}

// ------------------------------------------------------------------ plain-language guide
function g2Finding() { const sc = S.state.scan; return sc ? sc.findings.find((f) => f.status !== "VERIFIED") : null; }
function guideState() {
  const st = S.state, sc = st.scan, plan = st.plan, f = g2Finding();
  if (!st.has_run && !sc) return { n: 1, t: `<b>${st.register.length} suppliers are approved.</b> An AI agent will now onboard them into the purchasing system.`, sub: "Run it and see what it reports.", label: "Run the agent", act: () => doRun($("#runBtn")) };
  if (sc && !sc.complete) return { n: 1, cls: "warn", t: "<b>The purchasing system couldn't be read completely.</b> Every status is unknown, so repair is blocked.", sub: "Relay never treats a failed read as an empty list.", label: "Check again", act: () => doScan($("#scanBtn")) };
  if (plan && ["STALE", "PARTIAL"].includes(plan.state)) return { n: 4, cls: "warn", t: `<b>Stopped safely: ${plan.state === "STALE" ? "something changed outside Relay after approval" : "a step could not be proven"}.</b> Nothing was overwritten.`, sub: "Check again, then preview a fresh fix.", label: plan.state === "PARTIAL" ? "Reconcile" : "Check again", act: () => (plan.state === "PARTIAL" ? doReconcile($("#reconcileBtn")) : doScan($("#scanBtn"))) };
  if (plan && plan.state.startsWith("VERIFIED")) {
    if (S.replays.length) return { n: 4, cls: "done", t: "<b>Done.</b> Running the same fix again changed nothing. The sent notice is still waiting for a person.", sub: "Every number here was read from the purchasing system.", label: "Start a new case", act: () => $("#newCase").click() };
    return { n: 4, cls: "done", t: `<b>Fixed. A fresh check now finds ${sc.counts.verified} of ${sc.counts.requests} suppliers.</b> One notice was already sent, so it goes to a person.`, sub: "Prove the fix is safe to repeat.", label: "Run the fix again", act: () => { go("verify"); doReplay($("#replayBtn")); } };
  }
  if (plan && plan.state === "APPROVED") return { n: 4, t: "<b>Approved.</b> Apply it: pause the draft order, release its budget hold, then add the missing supplier.", sub: "Each change is checked against the purchasing system before and after.", label: "Apply the fix", act: () => doApply($("#applyBtn")) };
  if (plan && plan.state === "PREVIEWED") return { n: 3, t: `<b>${plan.rows.length} records used the wrong value.</b> ${plan.steps.filter((s) => s.action !== "ESCALATE_NOTICE").length} can be fixed safely. One notice was already sent and goes to a person. Nothing has changed yet.`, sub: "Approve this exact plan.", label: "Approve the fix", act: () => { go("impact"); doApprove(null, "approve"); } };
  if (plan && plan.state === "REJECTED") return { n: 3, cls: "warn", t: "<b>You rejected the fix.</b> The incident stays open and nothing was changed.", sub: "", label: "Preview again", act: () => doPreview($("#previewBtn"), true) };
  if (st.corrections.length) return { n: 3, t: "<b>The agent's lookup is fixed.</b> But records it already created still use the old value.", sub: "See exactly what would change.", label: "Preview the fix", act: () => doPreview($("#previewBtn"), true) };
  if (f && f.repairable) {
    const onDetail = $("#view-detail").classList.contains("active");
    return onDetail
      ? { n: 2, t: `<b>The approved list says ${esc(f.expected.vendor_id)}. The agent's own table said ${esc(((f.explanation || {}).consumed_alias || {}).vendor_id || "?")}.</b> Point the agent's table at the approved value.`, sub: "Your reason is recorded. The approved list is never edited.", label: "Confirm the correct value", act: () => $("#correctForm").requestSubmit() }
      : { n: 2, cls: "warn", t: `<b>The agent reported success, with no errors. But ${esc((f.expected.legal_name || f.request_id).replace(" (fictional)", ""))} is missing.</b>`, sub: "Find out why.", label: "Investigate", act: () => openFinding(f.finding_id) };
  }
  if (f) return { n: 2, cls: "warn", t: `<b>${esc((f.expected.legal_name || f.request_id).replace(" (fictional)", ""))}: ${esc(f.status.toLowerCase())}.</b> There is no agent record that explains it, so it goes to a person.`, sub: "Relay never guesses a cause.", label: "Investigate", act: () => openFinding(f.finding_id) };
  return { n: 2, cls: "done", t: "<b>Every approved supplier is present.</b>", sub: "", label: "Check again", act: () => doScan($("#scanBtn")) };
}
function renderGuide() {
  const g = guideState(), el = $("#guide");
  el.className = `guide ${g.cls || ""}`;
  const names = ["Check", "Investigate", "Review the fix", "Prove it"];
  const dots = names.map((nm, i) => `<span class="gdot ${i + 1 < g.n || g.cls === "done" ? "past" : i + 1 === g.n ? "now" : ""}" title="${nm}"></span>`).join("");
  const key = g.n + g.label;
  el.innerHTML = `<span class="gstep">Step ${g.n} of 4 · ${names[g.n - 1]}</span><span class="gdots" aria-hidden="true">${dots}</span><div class="gtext">${g.t}${g.sub ? `<span class="sub">${g.sub}</span>` : ""}</div><button class="btn primary" id="guideBtn">${esc(g.label)} →</button>`;
  $("#guideBtn").addEventListener("click", g.act);
  if (S.guideKey !== key) {                        // a new step: draw the eye, and let Enter advance
    S.guideKey = key; el.classList.add("pulse"); setTimeout(() => el.classList.remove("pulse"), 900);
    if (!document.activeElement || document.activeElement === document.body || document.activeElement.id === "guideBtn" || document.activeElement.closest(".guide"))
      $("#guideBtn").focus({ preventScroll: true });
  }
}
function renderHero() {
  const st = S.state, sc = st.scan;
  const intro = $("#intro");
  if (intro) intro.hidden = !!(st.has_run || sc);
  const fby = {}; (sc ? sc.findings : []).forEach((f) => (fby[f.request_id] = f));
  const rows = st.register.slice(0, 6);
  const left = rows.map((r) => `<div class="hrow idle"><span class="ic">✓</span><span class="nm">${esc(r.legal_name.replace(" (fictional)", ""))}</span><span class="id">${esc(r.vendor_id)} · ${esc(r.terms)}</span></div>`).join("");
  const right = rows.map((r) => {
    const f = fby[r.request_id];
    if (!f) return `<div class="hrow idle"><span class="ic">?</span><span class="nm">${esc(r.legal_name.replace(" (fictional)", ""))}</span><span class="id">not checked yet</span></div>`;
    if (f.status === "VERIFIED") return `<div class="hrow ok"><span class="ic">✓</span><span class="nm">${esc(r.legal_name.replace(" (fictional)", ""))}</span><span class="id">found · supplier ${esc(f.observed[0].supplier_id)}</span></div>`;
    if (f.status === "MISSING") return `<div class="hrow miss"><span class="ic">✗</span><span class="nm">${esc(r.legal_name.replace(" (fictional)", ""))}</span><span class="id">missing · no ${esc(r.vendor_id)} supplier</span></div>`;
    return `<div class="hrow unk"><span class="ic">!</span><span class="nm">${esc(r.legal_name.replace(" (fictional)", ""))}</span><span class="id">${esc(f.status.toLowerCase())} · ${esc(f.reason)}</span></div>`;
  }).join("");
  const more = st.register.length > 6 ? `<div class="muted">+ ${st.register.length - 6} more in the table below</div>` : "";
  const sig = JSON.stringify(Object.values(fby).map((f) => f.status));
  const changed = S.heroSig !== undefined && S.heroSig !== sig; S.heroSig = sig;
  $("#hero").classList.toggle("flash", changed); if (changed) setTimeout(() => $("#hero").classList.remove("flash"), 1400);
  $("#hero").innerHTML = `<div class="col"><h3>Approved (register ${esc(st.register_revision)})</h3>${left}${more}</div>
    <div class="mid"><div><span>⇄</span>compared<br>independently</div></div>
    <div class="col"><h3>Actually in the purchasing system</h3>${right}${more}</div>`;
}

// ------------------------------------------------------------------ BATCH
function renderBatch() {
  const st = S.state, sc = st.scan, bar = $("#scanBar");
  if (!sc) {
    bar.className = "scanbar"; bar.innerHTML = `Batch <b>${esc(st.batch_id)}</b> · register <b>${esc(st.register_revision)}</b> · ${st.register.length} approved requests imported · <span class="muted">no scan yet. Run workers to begin.</span>`;
    $("#batchTiles").innerHTML = tile("Approved requests", st.register.length, `register ${esc(st.register_revision)}`) + tile("Verified requests", "—", "no scan yet") + tile("Missing suppliers", "—", "no scan yet");
  } else {
    const c = sc.counts;
    bar.className = sc.complete ? "scanbar" : "scanbar bad";
    bar.innerHTML = sc.complete
      ? `${badge("complete read", "teal")} Batch <b>${esc(sc.batch_id)}</b> · register <b>${esc(sc.register_revision)}</b> · scan <span class="mono">${esc(sc.scan_id)}</span> · ${esc(sc.trigger.replace("_", " "))} · ${time(sc.ended_at)} · destination rev <b>${esc(sc.dest_revision)}</b>`
      : `${badge("incomplete read", "red")} <b>${esc(sc.error || "destination read failed")}</b>. Every request is UNKNOWN and repair is disabled. Last good scan: ${time(st.last_good_scan_at)}.`;
    $("#batchTiles").innerHTML =
      tile("Approved", c.requests, `suppliers in ${esc(sc.batch_id)}`) +
      tile("Present", sc.complete ? c.verified : "—", sc.complete ? "found in purchasing" : "unknown", sc.complete && c.verified === c.requests ? "teal" : "") +
      tile("Missing", sc.complete ? c.missing : "—", "agent said done, but not there", c.missing ? "amber" : "") +
      tile("Conflict · unknown", `${c.conflict} · ${c.unknown}`, "routed to review", c.conflict + c.unknown ? "red" : "") +
      tile("Distinct vendors", `${c.distinct_present ?? "—"} / ${c.distinct_expected}`, `present / expected · ${c.unrelated_rows ?? "—"} unrelated rows`);
  }
  const rows = sc ? sc.findings.filter((f) => !S.status || f.status === S.status) : [];
  $("#findingsMeta").textContent = sc ? `· ${sc.findings.length} requests` : "";
  $("#findingsBody").innerHTML = !sc ? `<tr><td colspan="5" class="empty">No scan yet.</td></tr>` : !rows.length ? `<tr><td colspan="5" class="empty">No findings with this status.</td></tr>` :
    rows.slice(0, 120).map((f) => {
      const o = f.observed || [];
      const dest = f.status === "VERIFIED" ? `<span class="mono">${esc(o[0].supplier_id)}</span> · verified v${esc(o[0].version)}` :
        f.status === "MISSING" ? `<b>Missing</b> <span class="muted">no supplier for ${esc(f.expected.vendor_id)}</span>` :
        f.status === "UNKNOWN" ? `<span class="muted">${esc(f.reason)}</span>` : `${o.map((x) => `${esc(x.supplier_id)} ${esc(x.terms)}`).join(", ") || "—"} <span class="muted">${esc(f.reason)}</span>`;
      const ex = f.explanation || {};
      const cause = f.cause_status === "UNKNOWN" ? `${badge("cause unknown", "red")} <span class="muted">manual review</span>` : `<span class="muted">${esc(ex.summary || "")}</span>`;
      return `<tr class="clickable finding ${S.findingId === f.finding_id ? "sel" : ""}" tabindex="0" data-fid="${esc(f.finding_id)}">
        <td><b>${esc(f.request_id)}</b> · ${esc(f.expected.alias || "")}</td>
        <td class="mono">${esc(f.expected.vendor_id || "?")} / ${esc(f.expected.terms)}</td>
        <td>${dest}</td><td>${cause}</td><td>${badge(f.status.toLowerCase(), stTone(f.status))}</td></tr>`;
    }).join("") + (rows.length > 120 ? `<tr><td colspan="5" class="muted">… ${rows.length - 120} more</td></tr>` : "");
  $$("#findingsBody tr.finding").forEach((tr) => {
    const open = () => openFinding(tr.dataset.fid);
    tr.addEventListener("click", open);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  });
  const sc2 = st.scorecard, ic = st.instrumented_calls;
  $("#runLine").innerHTML = st.has_run
    ? `<span>Worker run finished</span><span><b>${sc2.attempted_decisions}</b> decisions</span><span><b>${sc2.suppressed_requests}</b> reused supplier${sc2.suppressed_requests === 1 ? "" : "s"}</span><span><b>${sc2.write_failures}</b> failed calls</span><span class="muted">instrumented: ${ic.reads} reads · ${ic.proposals} proposals · ${ic.destination_writes} destination writes</span>`
    : `<span class="muted">Workers have not run in this case.</span>`;
  renderFeed(); renderDest();
}

function renderFeed() {
  const st = S.state, body = $("#feedBody");
  const rows = st.decisions.slice(0, 40);
  body.innerHTML = rows.length ? rows.map((d) => `
      <tr class="clickable ${S.sel === d.decision_id ? "sel" : ""}" data-id="${esc(d.decision_id)}">
        <td><span class="lbl">${esc(d.label)}</span></td><td class="role">${esc(d.role)}</td>
        <td><div class="dec-title">${esc(decisionTitle(d))}</div><div class="dec-sub">${esc(d.verb)} · ${esc(d.reason)}</div></td>
        <td><div class="mono">${esc(d.request_id)}</div><div class="dec-sub">${esc(d.alias || "")}</div></td>
        <td>${evidenceText(d)}</td><td>${statusBadge(d)}</td></tr>`).join("") + (st.decisions.length > 40 ? `<tr><td colspan="6" class="muted">… ${st.decisions.length - 40} more receipts</td></tr>` : "")
    : `<tr><td colspan="6" class="empty">No receipts yet.</td></tr>`;
  $$("#feedBody tr.clickable").forEach((tr) => tr.addEventListener("click", () => {
    const d = decById(tr.dataset.id);
    const f = S.state.scan && S.state.scan.findings.find((x) => x.request_id === d.request_id);
    if (f) openFinding(f.finding_id); else { S.sel = d.decision_id; renderFeed(); toast(`${d.label}: ${d.reason}. Not an approved supplier request, so it has no finding.`, "info"); }
  }));
}

function renderDest() {
  const d = S.state.destination;
  const col = (title, items, fn) => `<div class="dcol"><h4>${title} · ${items.length}</h4>${items.length ? items.slice(0, 8).map(fn).join("") + (items.length > 8 ? `<div class="dnone">+${items.length - 8} more</div>` : "") : `<div class="dnone">none</div>`}</div>`;
  const tone = (s) => ({ DRAFT: "neutral", PAUSED: "amber", ACTIVE: "blue", RELEASED: "teal", SENT: "amber", OPEN: "amber", ISSUED: "red" }[s] || "neutral");
  $("#destGrid").innerHTML =
    col("Suppliers", d.suppliers, (r) => `<div class="dcard"><div class="id">${esc(r.supplier_id)}</div><div class="meta">${esc(r.vendor_id)} · ${esc(r.terms)} · v${r.version}</div><div class="meta">${r.purchase_approved ? "purchase approved" : "no purchase approval"}</div></div>`) +
    col("Purchase orders", d.orders, (r) => `<div class="dcard"><div class="id">${esc(r.po_id)} ${badge(r.status, tone(r.status))}</div><div class="meta">${esc(r.vendor_id)} · ${rupees(r.amount_paise)} · v${r.version}</div></div>`) +
    col("Budget holds", d.holds, (r) => `<div class="dcard"><div class="id">${esc(r.hold_id)} ${badge(r.status, tone(r.status))}</div><div class="meta">${esc(r.po_id)} · ${rupees(r.amount_paise)} · v${r.version}</div></div>`) +
    col("Notices", d.notices, (r) => `<div class="dcard"><div class="id">${esc(r.notice_id)} ${badge(r.status, tone(r.status))}</div><div class="meta">ref ${esc(r.ref_po)} · simulated · v${r.version}</div></div>`) +
    col("Review tasks", d.review_tasks, (r) => `<div class="dcard"><div class="id">${esc(r.task_id)} ${badge(r.status, tone(r.status))}</div><div class="meta">notice ${esc(r.notice_id)}</div></div>`);
  $("#destMeta").textContent = `destination rev ${d.revision} · ${d.applied_keys} keys · available ${rupees(d.available_paise)} of ${rupees(d.opening_paise)}`;
}

async function openFinding(fid) {
  S.findingId = fid;
  S.finding = await api("GET", casePath(`/findings/${fid}`));
  S.sel = S.finding.finding.decision_id;
  renderAll(); go("detail");
  setTimeout(() => { const r = $("#fReason"); if (r && !r.closest("form").querySelector("button[type=submit]").disabled) r.focus({ preventScroll: true }); }, 50);
}

// ------------------------------------------------------------------ DETAIL
function renderDetail() {
  const st = S.state, F = S.finding;
  if (!F) {
    $("#detailCrumb").textContent = "Select a request on the Check tab";
    $("#detailTitle").textContent = st.scan ? "Every request verified" : "Decision detail";
    $("#detailTiles").innerHTML = ""; $("#detailEvidence").innerHTML = `<tr><td colspan="3" class="empty">No open finding.</td></tr>`;
    $("#detailWhy").innerHTML = ""; $("#receiptBox").innerHTML = ""; $("#correctResult").innerHTML = ""; $("#proposedNote").innerHTML = "";
    renderLookup(); return;
  }
  const f = F.finding, row = F.register_row || {}, rc = F.receipt, ca = F.consumed_alias, ex = f.explanation || {};
  const noWrite = rc && rc.disposition === "REUSE";
  $("#detailCrumb").textContent = `Decision detail · ${f.request_id} · ${noWrite ? "no write" : (rc ? rc.disposition.toLowerCase() : "no receipt")} · scan ${f.scan_id}${F.is_current ? "" : " (outdated)"}`;
  $("#detailTitle").textContent = `${f.request_id} · ${row.legal_name || row.alias} — ${f.status.toLowerCase()}`;
  const aliasFact = ca ? st.facts.find((x) => x.fact_key === ca.fact && x.revision === ca.revision) : null;
  $("#detailTiles").innerHTML =
    tile(`Approved (${row.register_revision || ""})`, esc(row.vendor_id || "?"), `${esc(row.terms)} · ${esc(row.source_ref)}`, "teal") +
    tile("Agent's lookup", ca ? esc(ca.vendor_id) : "—", ca ? `${esc(ca.fact.replace("alias:", ""))}@${ca.revision}` : "no receipt", ca && ca.vendor_id !== row.vendor_id ? "amber" : "") +
    tile("What the agent did", rc ? esc(decisionTitle(decById(rc.decision_id) || { verb: rc.verb, disposition: rc.disposition, outcome: rc.outcome, mode: rc.mode })) : "None", rc ? `${esc(rc.reason)}` : "cause unknown → manual review", rc ? "" : "red") +
    tile("Result", esc(f.status), esc(f.reason), stTone(f.status));
  const dep = rc && rc.inbound_edges.find((e) => e.src.startsWith("dec:"));
  $("#detailEvidence").innerHTML = `
    <tr><td>${esc(row.legal_name)}</td><td class="mono">${esc(row.vendor_id)} / ${esc(row.terms)}</td><td>Approved register ${esc(row.register_revision)} ${badge("reviewer-owned", "teal")}</td></tr>
    ${ca ? `<tr><td>${esc(ca.fact.replace("alias:", ""))}@${ca.revision}</td><td class="mono">${esc(ca.vendor_id)} / ${esc(rc.args.terms || "")}</td><td>Worker mapping ${aliasFact && aliasFact.superseded ? badge("superseded", "neutral") : badge("worker-owned", "amber")}</td></tr>` : ""}
    ${rc ? `<tr><td>${esc(label(rc.decision_id))}${dep ? ` consumed ${esc(nodeName(dep.src, dep.src_revision))}` : ""}</td><td>${noWrite ? `No supplier created · reused ${esc(rc.outcome.supplier_id)}` : esc(rc.reason)}</td><td>Decision receipt</td></tr>` : `<tr><td colspan="2"><b>Cause unknown</b> — no agent receipt for this request.</td><td>${badge("manual review", "red")}</td></tr>`}
    <tr><td>Destination</td><td class="mono">${(f.observed || []).map((o) => `${esc(o.supplier_id)} ${esc(o.vendor_id)} v${o.version}`).join(", ") || `no row for ${esc(f.expected.vendor_id)}`}</td><td>Independent read · rev ${esc((st.scans.find((s) => s.scan_id === f.scan_id) || {}).dest_revision)}</td></tr>`;
  const consumedV = ca ? ca.vendor_id : null, nm = (row.legal_name || "").replace(" (fictional)", "");
  const corDone = st.corrections.some((c) => c.finding_id === f.finding_id);
  $("#detailPlain").innerHTML = f.status === "VERIFIED" ? `<span class="plainwhy ok" style="display:block">${esc(nm)} was approved and is present in the purchasing system.</span>`
    : !rc ? `<span class="plainwhy" style="display:block">${esc(nm)} is missing, and no agent record exists for it: the agent never touched it. Relay won't guess a cause, so this goes to a person.</span>`
    : `<span class="plainwhy" style="display:block">${esc(nm)} was approved as <b>${esc(row.vendor_id)}</b>. The agent looked up “${esc(row.alias)}” in its own outdated table and got <b>${esc(consumedV)}</b>, a supplier that already existed. So it skipped creating one, and no error was raised.${corDone ? ` <br><b>Lookup now fixed.</b> The purchasing system still lacks ${esc(row.vendor_id)} until the fix is applied.` : ""}</span>`;
  $("#detailWhy").className = `why ${f.status === "VERIFIED" ? "" : "amber"}`;
  $("#detailWhy").innerHTML = `<b class="mono">${esc(f.cause_status)}</b> — ${esc(ex.summary || "")}`;
  $("#receiptBox").innerHTML = rc ? `<dl class="kv">
      <dt>Request · goal</dt><dd>${esc(rc.request_id)} · ${esc(rc.goal_id)} · ${esc(rc.goal_status)}</dd>
      <dt>Run · attempt</dt><dd>${esc(rc.run_id)} · ${esc(rc.attempt_id)}</dd>
      <dt>Tool</dt><dd>${esc(rc.verb)} ${esc(JSON.stringify(rc.args))} · ${esc(rc.mode)} · ${esc(rc.prompt_version)}</dd>
      <dt>Rule · policy</dt><dd>${esc(rc.rule_version)} · ${esc(rc.policy_version || "—")}</dd>
      <dt>Decision</dt><dd>${esc(rc.disposition)} · ${esc(rc.reason)} · ${esc(rc.status)}</dd>
      <dt>Inputs</dt><dd>${rc.inbound_edges.map((e) => `${esc(nodeName(e.src, e.src_revision))} → ${esc(e.field_path)} (${esc(e.kind)})`).join("<br>")}</dd>
      <dt>Effect</dt><dd>${rc.effect ? `${esc(rc.effect.op)} ${esc(rc.effect.external_ref)} v${esc(rc.effect.observed_version)} · owned by ${esc(label(rc.effect.decision_id))}` : "none"}</dd>
    </dl>` : `<div class="muted">No receipt. Relay will not invent a cause or an edge for this request.</div>`;
  // correction form
  const cor = st.corrections.find((c) => c.finding_id === f.finding_id) || null;
  $("#fAlias").value = ca ? ca.fact.replace("alias:", "") : "";
  $("#fRev").value = ca ? (st.heads[ca.fact] ?? ca.revision) : "";
  $("#fOld").value = ca ? ca.vendor_id : "";
  $("#fNew").value = row.vendor_id || "";
  $("#fRef").value = row.source_ref || "";
  $("#proposedNote").innerHTML = cor
    ? `${badge("confirmed", "teal")} ${esc(cor.fact_key.replace("alias:", ""))}@${cor.to_revision} is now the worker head. Rev ${cor.from_revision} is preserved. R1 is unchanged.`
    : !f.repairable ? `${badge("manual review", "red")} ${f.status === "VERIFIED" ? "Nothing to correct." : "This finding has no explained cause or comes from an incomplete read, so no automatic repair is offered."}`
    : `${badge("proposed", "amber")} Appends ${esc($("#fAlias").value)}@${Number($("#fRev").value) + 1} to the worker table. The destination is not touched.`;
  const anyCor = st.corrections.length ? st.corrections[st.corrections.length - 1] : null;
  if (anyCor && anyCor.finding_id === f.finding_id) {
    const aff = anyCor.affected;
    $("#correctResult").innerHTML = `<div class="affected-list"><h3>Stale now — ${aff.nodes.length} decisions</h3>
      ${aff.nodes.map((id) => { const d = decById(id); return `<div class="it">${badge(d ? d.status.toLowerCase() : "?", d && d.status === "STALE" ? "amber" : "neutral")}<span class="lbl">${esc(label(id))}</span> ${esc(d ? decisionTitle(d) : id)}</div>`; }).join("")}
      <div class="muted" style="margin:8px 0">The destination still lacks ${esc(row.vendor_id)}. ${esc(f.request_id)} stays ${esc(f.status.toLowerCase())} until the final independent read.</div>
      <button class="btn primary" id="toPreview">Preview impact →</button></div>`;
    $("#toPreview").addEventListener("click", (e) => doPreview(e.currentTarget, true));
  } else $("#correctResult").innerHTML = "";
  renderLookup();
}
function renderLookup() {
  const lk = S.lookup, box = $("#lookupResult");
  if (!lk) { box.innerHTML = `<div class="muted">One click per lookup, and nothing runs on refresh. The fixture is labelled simulated. Live calls need <code>CRUSTDATA_API_KEY</code> on the server and are capped at two. A lookup never edits R1, the alias table or the sandbox.</div>`; return; }
  const cmp = lk.comparison || {};
  box.innerHTML = `<div class="muted" style="margin-bottom:8px">${badge(lk.source, lk.source === "SIMULATED" ? "neutral" : "blue")} ${badge(lk.status, lk.status === "OK" ? "teal" : lk.status === "EMPTY" ? "neutral" : "red")} ${lk.cached ? badge("cached", "neutral") : ""} ${esc(lk.label || lk.error || "")} · ${time(lk.at)} ${lk.usage && lk.usage.credits != null ? `· credits ${esc(lk.usage.credits)}` : ""}</div>
    ${lk.status === "EMPTY" ? `<div class="muted">No candidates.</div>` : ""}
    <div class="cands">${(lk.candidates || []).map((c) => `<div class="cand"><div class="n">${esc(c.name ?? "—")}</div><div class="d">${esc(c.primary_domain ?? "—")} · id ${esc(c.company_id ?? "—")} · ${esc(c.matched_on ?? "")} ${esc(c.match_type ?? "")}</div>
      <div class="conf"><span style="width:${Math.round((c.confidence_score || 0) * 100)}%"></span></div><div class="d">score ${esc(c.confidence_score ?? "—")}</div></div>`).join("")}</div>
    ${cmp.advisory ? `<div class="muted" style="margin-top:8px">Top candidate vs register domain: <b>${esc(cmp.advisory)}</b>${cmp.opens_review ? " — invites review only" : ""}. A matching name alone cannot resolve a legal identity.</div>` : ""}`;
}
async function doLookup(btn) {
  const [kind, val] = $("#lookupId").value.split(/:(.+)/);
  await busy(btn, async () => {
    S.lookup = await api("POST", casePath("/identify"), { [kind]: val, simulated: !$("#lookupLive").checked });
    renderLookup();
  });
}
async function doCorrect(e) {
  e.preventDefault();
  const F = S.finding; if (!F) return;
  const body = { finding_id: F.finding.finding_id, alias: $("#fAlias").value, expected_alias_rev: Number($("#fRev").value),
                 new_vendor: $("#fNew").value, evidence_ref: $("#fRef").value, reason: $("#fReason").value };
  await busy($("#correctBtn"), async () => {
    try {
      const cor = await api("POST", casePath("/correct"), body);
      await refresh();
      toast(`${cor.fact_key.replace("alias:", "")}@${cor.from_revision} → @${cor.to_revision}. ${cor.affected.nodes.length} decisions are stale. Case rev ${cor.case_rev}.`, "ok");
    } catch (err) {
      await refresh();
      toast(`${err.code}: ${err.message}`, "err");
    }
  });
}

// ------------------------------------------------------------------ IMPACT
function renderImpact() {
  const st = S.state, plan = st.plan;
  if (!plan) {
    $("#impactTiles").innerHTML = tile("Affected", "—", "confirm a correction, then preview") + tile("Unchanged", "—", "controls") + tile("Open review", "—", "irreversible effects") + tile("Destination writes", "0", "in preview");
    $("#targetRows").innerHTML = `<div class="empty muted" style="padding:20px">No preview yet.</div>`; $("#noticeRow").innerHTML = "";
    $("#controlBody").innerHTML = ""; $("#digestBox").innerHTML = ""; $("#planState").textContent = ""; $("#blockerBox").innerHTML = "";
    if (st.edges.length && st.edges.length < 80) drawGraph(null); else $("#graph").innerHTML = `<div class="muted" style="padding:20px;text-align:center">${st.edges.length ? "Graph hidden for large batches." : "No recorded edges yet."}</div>`;
    return;
  }
  const ctlLabels = plan.controls.map((c) => label(c.decision_id)).join(" and ");
  const notice = plan.steps.find((s) => s.action === "ESCALATE_NOTICE");
  $("#impactTiles").innerHTML =
    tile("Records affected", `${plan.rows.length} decisions`, `reachable from ${esc(plan.correction.fact_key.replace("alias:", ""))}@${plan.correction.from_revision}`, "amber") +
    tile("Left alone", esc(ctlLabels || "—"), "Tools supplier and its order", "") +
    tile("Needs a person", notice ? `${esc(notice.resource.split(":")[1])} sent` : "none", "cannot be unsent", notice ? "amber" : "") +
    tile("Changed so far", `${plan.destination_writes}`, "the preview writes nothing", "teal");
  const proposed = { PAUSE_ORDER: "Pause the draft order", RELEASE_HOLD: "Release its budget hold", REGISTER_SUPPLIER: "Add the missing supplier" };
  const witness = plan.correction.affected.witness;
  const pathOf = (did) => { const p = witness[did] || []; return p.length ? [nodeName(p[0].from, p[0].from_revision), ...p.map((x) => nodeName(x.to, 0))].join(" → ") : "—"; };
  const stBadge = (s) => s.state === "PENDING" ? badge("pending", "neutral") : badge(s.state.replace("_", " ").toLowerCase(), s.state === "VERIFIED" ? "teal" : s.state === "OPEN_REVIEW" ? "amber" : "red");
  $("#targetRows").innerHTML = plan.steps.filter((s) => s.action !== "ESCALATE_NOTICE").map((s) => {
    const b = s.desired.before || {};
    const target = s.action === "REGISTER_SUPPLIER" ? `${esc(st.labels[s.decision_id] ? "" : "")}${esc(decRequest(s.decision_id))} / ${esc(label(s.decision_id))}` : `${esc(s.resource.split(":")[1])} / ${esc(label(s.decision_id))}`;
    const observed = s.action === "REGISTER_SUPPLIER" ? `Missing ${esc(s.desired.vendor_id)}` : `${esc((b.status || "").toLowerCase())} · ${rupees(b.amount_paise)} · v${esc(b.version)}`;
    const pre = Object.entries(s.preconditions).filter(([k]) => k !== "depends_on").map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ");
    return `<details class="trow"><summary><b>${target}</b><span>${observed}</span><span>${esc(proposed[s.action])}</span><span>${stBadge(s)}</span></summary>
      <div class="body">path: ${esc(pathOf(s.decision_id))}<br>resource: ${esc(s.resource)} · expected v${esc(s.expected_version)}<br>precondition: ${esc(pre)}${s.preconditions.depends_on && s.preconditions.depends_on.length ? " · after pause verified" : ""}<br>why: ${esc(s.desired.why || "")}</div></details>`;
  }).join("") + (plan.unresolved || []).map((u) => `<div class="trow"><summary><b>${esc(label(u.decision_id))}</b><span>${esc(u.problems.join(", "))}</span><span>Manual review</span><span>${badge("blocked", "red")}</span></summary></div>`).join("");
  $("#noticeRow").innerHTML = notice ? `<details class="trow notice" open><summary><b>${esc(notice.resource.split(":")[1])} / ${esc(label(notice.decision_id))}</b><span>sent · v${esc(notice.expected_version)}</span><span>Escalate to a human</span><span>${stBadge(notice)}</span></summary>
      <div class="body">path: ${esc(pathOf(notice.decision_id))}<br>A simulated notice was already sent. Relay creates one local review task and never claims the notice disappeared.</div></details>` : `<div class="muted">None.</div>`;
  $("#controlBody").innerHTML = plan.controls.map((c) => `<tr><td><span class="lbl">${esc(label(c.decision_id))}</span> <span class="role">${esc(c.role)} · ${esc(c.verb)}</span></td><td class="mono">${esc(c.resource || "—")}</td><td class="mono">v${esc(c.version ?? "—")}</td><td>${badge("unchanged", "neutral")} <span class="muted">${c.verb === "draft_po" ? "shares V01 but never consumed Services" : esc(c.why)}</span></td></tr>`).join("");
  const tone = { PREVIEWED: "neutral", APPROVED: "blue", REJECTED: "red", STALE: "red", PARTIAL: "red", VERIFIED: "teal", VERIFIED_WITH_REVIEW: "teal", APPLYING: "blue" }[plan.state] || "neutral";
  $("#planState").innerHTML = badge(plan.state.replaceAll("_", " "), tone);
  const snap = plan.snapshot;
  $("#digestBox").innerHTML = `<b>Snapshot digest</b><code>${esc(plan.digest)}</code>
    <span class="muted">Covers case ${esc(snap.case_id)} rev ${esc(snap.revision)}, scan ${esc(snap.scan_id)}, register ${esc(snap.register_revision)}, ${Object.keys(snap.heads).length} fact heads, policy, ${plan.steps.length} steps, witness paths, resource versions, before-images and desired states.</span>
    ${plan.approved_by ? `<div style="margin-top:6px">${badge(plan.state === "REJECTED" ? "rejected" : "approved", plan.state === "REJECTED" ? "red" : "blue")} by ${esc(plan.approved_by)}: “${esc(plan.approval_reason)}”</div>` : ""}`;
  const bl = (plan.blockers || []);
  $("#blockerBox").innerHTML = (bl.length ? `<div class="blockers"><b>Blockers:</b> ${bl.map((b) => esc(b.problems ? `${label(b.decision_id)} ${b.problems.join(",")}` : b.issue)).join("; ")}</div>` : "") +
    (["STALE", "PARTIAL"].includes(plan.state) ? `<div class="blockers"><b>${esc(plan.state)}</b> — ${plan.state === "STALE" ? "the destination changed after approval. Apply is disabled. Check again and preview fresh." : "stopped at the last verified step. See Verification."}</div>` : "");
  if (st.edges.length < 80) drawGraph(plan); else $("#graph").innerHTML = "";
}
function decRequest(did) { const d = decById(did); return d ? d.request_id : "?"; }

async function doPreview(btn, jump) {
  const cor = S.state.corrections[S.state.corrections.length - 1];
  if (!cor) return toast("Confirm a correction first.", "err");
  await busy(btn, async () => {
    try {
      await api("POST", casePath("/preview"), { correction_id: cor.correction_id, scan_id: S.state.scan.scan_id });
      await refresh(); if (jump) go("impact"); toast("Preview ready. Zero destination writes.", "ok");
    } catch (err) { await refresh(); toast(`${err.code}: ${err.message}`, "err"); }
  });
}
async function doApprove(e, decision = "approve") {
  if (e) e.preventDefault();
  const plan = S.state.plan;
  await busy(decision === "approve" ? $("#approveBtn") : $("#rejectBtn"), async () => {
    try {
      await api("POST", casePath(`/plans/${plan.plan_id}/approve`), { digest: plan.digest, case_rev: plan.case_rev, reason: $("#aReason").value, decision });
      await refresh();
      toast(decision === "approve" ? "Snapshot approved. Apply is a separate step." : "Rejected. Incident stays open and the destination is untouched.", decision === "approve" ? "ok" : "info");
    } catch (err) { await refresh(); toast(`${err.code}: ${(err.detail.reasons || []).join("; ") || err.message}`, "err"); }
  });
}
async function doApply(btn) {
  const plan = S.state.plan;
  await busy(btn, async () => {
    try {
      const res = await api("POST", casePath(`/plans/${plan.plan_id}/apply`), { digest: plan.digest });
      await refresh(); go("verify");
      const r = res.report;
      toast(res.plan.state.startsWith("VERIFIED") ? `${r.verified_steps} steps verified · fresh scan ${r.after_scan_counts.verified}/${r.after_scan_counts.requests} · ${r.available}` : `Stopped: ${res.plan.state}. ${r.blocker || ""}`, res.plan.state.startsWith("VERIFIED") ? "ok" : "err");
    } catch (err) { await refresh(); toast(`${err.code}: ${(err.detail.reasons || []).join("; ") || err.message}`, "err"); }
  });
}
async function simEdit(btn, body, msg) { await busy(btn, async () => { await api("POST", casePath("/sandbox/external-edit"), body); await refresh(); toast(msg, "info"); }); }

// ------------------------------------------------------------------ VERIFY
function renderVerify() {
  const st = S.state, plan = st.plan, sc = st.scan, sc2 = st.scorecard;
  const rep = plan && plan.report;
  const repair = plan ? plan.steps.filter((s) => s.action !== "ESCALATE_NOTICE") : [];
  const ver = repair.filter((s) => s.state === "VERIFIED").length;
  const last = S.replays[S.replays.length - 1];
  $("#verifyTiles").innerHTML =
    tile("Suppliers present", sc && sc.complete ? `${sc.counts.verified} of ${sc.counts.requests}` : "—", sc ? `latest scan · ${time(sc.ended_at)}` : "no scan", sc && sc.complete && sc.counts.verified === sc.counts.requests ? "teal" : "amber") +
    tile("Fix steps proven", plan ? `${ver} of ${repair.length}` : "—", "each read back", plan && ver === repair.length && ver ? "teal" : "") +
    tile("Available budget", sc2.available, `of ${rupees(st.destination.opening_paise)} opening`, plan && plan.state.startsWith("VERIFIED") ? "teal" : "") +
    tile("Run again", last ? `+${last.new_destination_keys} keys` : "—", last ? `+${last.new_versions} versions · nothing changed` : "not run again yet", last && last.new_destination_keys === 0 && last.new_versions === 0 ? "teal" : "");
  const notice = plan && plan.steps.find((s) => s.action === "ESCALATE_NOTICE");
  const cal = $("#noticeCallout");
  if (notice && notice.state === "OPEN_REVIEW") {
    const v = notice.verification || {};
    cal.hidden = false; cal.className = "callout";
    cal.innerHTML = `<strong>${esc(notice.resource.split(":")[1])} is still SENT.</strong> Review task <span class="mono">${esc((v.review_task || {}).task_id || "")}</span> is open for a human. No replacement order is allowed until there is a separate purchasing approval.`;
  } else if (plan && ["STALE", "PARTIAL"].includes(plan.state)) {
    const bad = plan.steps.filter((s) => ["UNKNOWN", "BLOCKED"].includes(s.state));
    const lastOk = [...plan.steps].reverse().find((s) => s.state === "VERIFIED");
    cal.hidden = false; cal.className = "callout";
    cal.innerHTML = `<strong>${esc(plan.state)} — incident open.</strong> ${lastOk ? `Last verified step: ${esc(lastOk.action)} ${esc(lastOk.resource)}. ` : ""}${bad.map((s) => `${esc(s.action)} ${esc(s.resource)} is ${esc(s.state)}${s.verification && s.verification.why ? ` (${esc(s.verification.why)})` : ""}`).join("; ") || "A destination change was detected before any repair."} ${bad.some((s) => s.state === "UNKNOWN") ? "Use <b>Reconcile</b>. Never a blind resend." : ""} ${rep && rep.blocker ? esc(rep.blocker) : ""}`;
  } else cal.hidden = true;
  // proof table
  if (plan) {
    const snap = plan.snapshot, d = st.destination;
    const before = Object.fromEntries(snap.steps.map((s) => [s.action, s.before]));
    const ctl = Object.fromEntries((snap.controls || []).map((c) => [c.resource, c.version]));
    const supNow = d.suppliers.map((x) => `${x.supplier_id} ${x.vendor_id}`).join(", ");
    const p7 = before.PAUSE_ORDER, h7 = before.RELEASE_HOLD;
    const p7now = p7 && d.orders.find((o) => o.po_id === p7.po_id), h7now = h7 && d.holds.find((h) => h.hold_id === h7.hold_id);
    const ctlRows = (snap.controls || []).map((c) => { const [k, id] = c.resource.split(":"); const now = (k === "order" ? d.orders.find((o) => o.po_id === id) : d.suppliers.find((s) => s.supplier_id === id)) || {}; return { c, now }; });
    const n7 = notice && d.notices.find((n) => `notice:${n.notice_id}` === notice.resource);
    const ok = (b) => badge(b ? "verified" : "pending", b ? "teal" : "neutral");
    const rows = [
      ["Supplier records", `${(before.REGISTER_SUPPLIER ? "" : "")}${esc(d.suppliers.filter((x) => x.vendor_id !== (snap.steps.find((s) => s.action === "REGISTER_SUPPLIER") || { desired: {} }).desired.vendor_id).map((x) => x.supplier_id).join(", ") || "—")} only`, esc(supNow), ok(repair.some((s) => s.action === "REGISTER_SUPPLIER" && s.state === "VERIFIED"))],
      p7 ? [`${esc(p7.po_id)} / ${esc(h7 ? h7.hold_id : "")}`, `${esc(p7.status.toLowerCase())} v${p7.version} / ${h7 ? `${esc(h7.status.toLowerCase())} ${rupees(h7.amount_paise)} v${h7.version}` : "—"}`, `${esc((p7now || {}).status || "?").toLowerCase()} v${esc((p7now || {}).version)} / ${h7now ? `${esc(h7now.status.toLowerCase())} v${h7now.version}` : "—"}`, ok(p7now && p7now.status === "PAUSED" && h7now && h7now.status === "RELEASED")] : null,
      ...ctlRows.map(({ c, now }) => [esc(c.resource), `v${c.version}`, `${esc((now.status || "").toLowerCase())} v${esc(now.version)}`, badge(now.version === c.version ? "unchanged" : "changed", now.version === c.version ? "teal" : "red")]),
      n7 ? [esc(n7.notice_id), "sent", `${esc(n7.status.toLowerCase())} · review ${esc(d.review_tasks.length ? d.review_tasks[0].task_id + " open" : "not yet")}`, badge(d.review_tasks.length ? "human review" : "pending", "amber")] : null,
    ].filter(Boolean);
    $("#proofBody").innerHTML = rows.map((r) => `<tr><td>${r[0]}</td><td class="mono">${r[1]}</td><td class="mono">${r[2]}</td><td>${r[3]}</td></tr>`).join("");
    $("#scanPair").textContent = rep && rep.after_scan_id ? `before ${rep.before_scan_id} → after ${rep.after_scan_id}` : `before ${snap.scan_id}`;
  } else { $("#proofBody").innerHTML = `<tr><td colspan="4" class="empty">No plan yet.</td></tr>`; $("#scanPair").textContent = ""; }
  $("#recBody").innerHTML = !plan || plan.steps.every((s) => s.state === "PENDING") ? `<tr><td colspan="5" class="empty">${plan ? `Plan ${esc(plan.state.toLowerCase())}.` : "No plan yet."}</td></tr>` :
    plan.steps.map((s) => {
      const v = s.verification || {}, rb = v.readback || {};
      const read = s.action === "RELEASE_HOLD" ? `${esc(rb.status || "—")} · ${rupees(rb.amount_paise)} · v${esc(rb.version ?? "—")}` :
        s.action === "REGISTER_SUPPLIER" ? `${esc(rb.supplier_id || "—")} ${esc(rb.vendor_id || "")} · ${rb.purchase_approved ? "approved" : "no purchase approval"}${v.preserved ? ` · ${esc(v.preserved.supplier_id)} kept v${esc(v.preserved.version)}` : ""}` :
        s.action === "ESCALATE_NOTICE" ? `${esc(rb.status || "—")} · task ${esc((v.review_task || {}).task_id || "—")}` : `${esc(rb.status || "—")} · v${esc(rb.version ?? "—")}`;
      const tone = { VERIFIED: "teal", OPEN_REVIEW: "amber", UNKNOWN: "red", BLOCKED: "red", DISPATCHED: "blue", PENDING: "neutral" }[s.state];
      return `<tr><td class="mono">${esc(s.action)}</td><td class="mono">${esc(s.resource)}</td><td class="mono">v${esc(s.expected_version)}</td><td class="mono">${read}</td><td>${badge(s.state.replace("_", " ").toLowerCase(), tone)}${v.reconciled ? ' <span class="muted">from receipt</span>' : ""}</td></tr>`;
    }).join("");
  $("#replayLog").innerHTML = S.replays.length ? S.replays.map((r, i) => `<div class="ln">#${i + 1} ${time(r.at)} · keys +${r.new_destination_keys} · versions rev ${r.destination_revision_before} → ${r.destination_revision_after} · postconditions ${r.postconditions_still_hold ? "hold" : "FAILED"}</div>`).join("") : "Replay the completed plan. Relay counts destination keys and versions before and after.";
  $("#scorecard").innerHTML = [
    ["Attempted decisions", sc2.attempted_decisions], ["Destination writes", sc2.actual_writes], ["Reused (no write)", sc2.suppressed_requests],
    ["Requests verified (latest scan)", sc ? `${sc.counts.verified}/${sc.counts.requests}` : "—"], ["Scans run", st.scans.length],
    ["Verified postconditions", sc2.verified_postconditions], ["Open reviews / unresolved", sc2.unresolved_effects],
    ["Correction → preview", sc2.correction_to_preview_ms != null ? `${Math.round(sc2.correction_to_preview_ms)} ms` : "—"],
  ].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
}
async function doReplay(btn) {
  const plan = S.state.plan;
  await busy(btn, async () => {
    const res = await api("POST", casePath(`/plans/${plan.plan_id}/apply`), { digest: plan.digest });
    if (res.report.replay) { S.replays.push(res.report.replay); toast(`Replay returned the recorded report. New keys ${res.report.replay.new_destination_keys}, new versions ${res.report.replay.new_versions}.`, "ok"); }
    await refresh();
  });
}
async function doReconcile(btn) {
  const plan = S.state.plan;
  await busy(btn, async () => {
    if (plan && plan.state === "PARTIAL") {
      try { const res = await api("POST", casePath(`/plans/${plan.plan_id}/apply`), { digest: plan.digest }); await refresh(); toast(`Reconciled from destination receipts. Plan ${res.plan.state}.`, "ok"); }
      catch (err) { await refresh(); toast(`${err.code}: ${err.message}`, "err"); }
    } else { const r = await api("POST", casePath("/reconcile")); await refresh(); toast(`Checked ${r.effects.length} pending effects.`, "info"); }
  });
}
async function doExport(btn) {
  await busy(btn, async () => {
    const rep = await api("GET", casePath("/report"));
    const text = JSON.stringify(rep, null, 2);
    if (window.relayReady) {                    // hosted page: downloads are blocked, so copy instead
      try { await navigator.clipboard.writeText(text); toast(`Sanitized report copied (${text.length.toLocaleString()} characters).`, "ok"); }
      catch { toast("Copy was refused by the browser. Run locally to download the report.", "err"); }
      return;
    }
    const blob = new Blob([text], { type: "application/json" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `relay-v2-report-${S.caseId}.json`; a.click();
    toast("Sanitized report exported.", "ok");
  });
}

// ------------------------------------------------------------------ batch actions
async function doRun(btn) {
  await busy(btn, async () => {
    const res = await api("POST", casePath("/run"), { mode: "scripted", request_key: `run-${S.caseId}` });
    S.findingId = null; await refresh();
    const c = S.state.scan.counts;
    toast(`${res.decisions.length} decisions · scan ${c.verified}/${c.requests} verified, ${c.missing} missing`, c.missing ? "info" : "ok");
  });
}
async function doScan(btn) {
  await busy(btn, async () => {
    const sc = await api("POST", casePath("/scan"), { batch_id: S.state.batch_id });
    S.findingId = null; await refresh();
    toast(sc.complete ? `Fresh scan: ${sc.counts.verified}/${sc.counts.requests} verified, ${sc.counts.missing} missing` : `Scan incomplete: ${sc.error}`, sc.complete ? "ok" : "err");
  });
}
async function setFault(btn, kind) {
  await busy(btn, async () => { await api("POST", casePath("/sandbox/faults"), { read_fault: kind || null }); toast(kind ? `Next destination reads will be ${kind === "timeout" ? "timed out" : "partial"}. Check again.` : "Read fault cleared.", "info"); });
}

// ------------------------------------------------------------------ buttons, tabs
function renderButtons() {
  const st = S.state; if (!st) return;
  const plan = st.plan, sc = st.scan, F = S.finding;
  const isAster = st.case.scenario === "W1";
  $("#runBtn").disabled = st.has_run;
  $("#runBtn").textContent = st.has_run ? "Agent finished" : "Run the agent";
  $("#scanBtn").disabled = false;
  const corForF = F && st.corrections.find((c) => c.finding_id === F.finding.finding_id);
  $("#correctBtn").disabled = !F || !F.finding.repairable || !F.is_current || !!corForF || !(sc && sc.complete);
  $("#previewBtn").disabled = !st.corrections.length || !(sc && sc.complete) || (plan && plan.state.startsWith("VERIFIED"));
  $("#approveBtn").disabled = !plan || plan.state !== "PREVIEWED";
  $("#rejectBtn").disabled = !plan || plan.state !== "PREVIEWED";
  $("#applyBtn").disabled = !plan || !["APPROVED", "PARTIAL"].includes(plan.state);
  $("#applyBtn").textContent = plan && plan.state === "PARTIAL" ? "Retry apply (reconciles first)" : "Apply after approval";
  $("#replayBtn").disabled = !plan || !plan.state.startsWith("VERIFIED");
  $("#reconcileBtn").disabled = !st.has_run;
  $("#exportBtn").disabled = !st.has_run;
  ["#simIssue", "#simHold", "#simLoseAck"].forEach((id) => ($(id).disabled = !plan || plan.state.startsWith("VERIFIED") || !isAster));
}
function go(tab) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tab));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${tab}`));
  if (S.state) renderGuide();
  window.scrollTo({ top: 0 });
}
window.go = go;

$$(".tab").forEach((t) => t.addEventListener("click", () => go(t.dataset.tab)));
$$("#statusFilter .pill").forEach((p) => p.addEventListener("click", () => { S.status = p.dataset.st; $$("#statusFilter .pill").forEach((x) => x.classList.toggle("on", x === p)); renderBatch(); }));
$("#runBtn").addEventListener("click", (e) => doRun(e.currentTarget));
$("#scanBtn").addEventListener("click", (e) => doScan(e.currentTarget));
$$("[data-fault]").forEach((b) => b.addEventListener("click", (e) => setFault(e.currentTarget, b.dataset.fault)));
$("#lookupBtn").addEventListener("click", (e) => doLookup(e.currentTarget));
$("#correctForm").addEventListener("submit", doCorrect);
$("#previewBtn").addEventListener("click", (e) => doPreview(e.currentTarget, false));
$("#approveForm").addEventListener("submit", (e) => doApprove(e, "approve"));
$("#rejectBtn").addEventListener("click", () => doApprove(null, "reject"));
$("#applyBtn").addEventListener("click", (e) => doApply(e.currentTarget));
$("#simIssue").addEventListener("click", (e) => { const s = S.state.plan.steps.find((x) => x.action === "PAUSE_ORDER"); simEdit(e.currentTarget, { resource: s.resource, status: "ISSUED" }, `${s.resource} ISSUED outside Relay. Apply will refuse with STALE_PLAN.`); });
$("#simHold").addEventListener("click", (e) => { const s = S.state.plan.steps.find((x) => x.action === "RELEASE_HOLD"); simEdit(e.currentTarget, { resource: s.resource, amount_paise: 4600000 }, `${s.resource} amount changed outside Relay.`); });
$("#simLoseAck").addEventListener("click", (e) => busy(e.currentTarget, async () => { await api("POST", casePath("/sandbox/faults"), { lose_ack_on: "RELEASE_HOLD" }); toast("The next release acknowledgement will be dropped after commit.", "info"); }));
$("#replayBtn").addEventListener("click", (e) => doReplay(e.currentTarget));
$("#reconcileBtn").addEventListener("click", (e) => doReconcile(e.currentTarget));
$("#exportBtn").addEventListener("click", (e) => doExport(e.currentTarget));
$("#casePick").addEventListener("change", async (e) => { S.caseId = e.target.value; S.sel = null; S.replays = []; S.lookup = null; S.findingId = null; await refresh(); go("batch"); });
$("#newCase").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const c = await api("POST", "/cases", { scenario: $("#newScenario").value });
  S.caseId = c.case_id; S.sel = null; S.replays = []; S.lookup = null; S.findingId = null; S.heroSig = undefined;
  await loadCases(); await refresh(); go("batch"); toast(`Fresh case ${c.case_id} · batch ${c.batch_id} · register ${c.register_revision}. Older histories are kept.`, "ok");
}));

boot();
