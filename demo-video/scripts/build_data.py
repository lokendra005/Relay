"""Build src/data.json for the Remotion edit from the real capture: scene timing (narration), footage pieces mapped
from recorded milestone times, and every figure shown on screen, read from the sanitized evidence of the run."""
import json, shutil
from pathlib import Path
R = Path(__file__).resolve().parents[1]
m = json.loads((R / "recordings/markers.json").read_text())
T = {e["name"]: e["t"] for e in m["events"]}
ev = json.loads((R / "recordings/evidence/events.json").read_text())
calls = json.loads((R / "recordings/evidence/mcp_calls.json").read_text())
out = json.loads((R / "recordings/evidence/outcome.json").read_text())
narr = {l["scene"]: l for l in json.loads((R / "narration/timed.json").read_text())}
k = lambda kind: [e["payload"] for e in ev if e["kind"] == kind]
ver = k("VERIFICATION_COMPLETED")[0]["counts"]
miss = [d for d in k("DISCREPANCY_DETECTED") if d["status"] == "MISSING"]
rp = [p for p in k("replay") if p.get("new_versions") is not None][-1]
sim = k("REPLAY_COMPLETED")[0]
facts = {
    "case_id": m["case_id"], "mode": "Reproducible scenario · deterministic workers · real MCP calls",
    "tool_calls": len(calls), "failed_calls": sum(1 for c in calls if c["status"] != "OK"),
    "decisions": len(k("DECISION_RECORDED")), "suppressed": len(k("ACTION_SUPPRESSED")),
    "sessions": len(k("AGENT_STARTED")),
    "expected_suppliers": ver["distinct_expected"], "registered_suppliers": ver["distinct_present"],
    "missing_name": (miss[0]["legal_name"] or "").replace(" (fictional)", "") if miss else None,
    "missing_vendor": miss[0]["expected_vendor"] if miss else None,
    "balance_after_run": out["financial"]["available_before"], "balance_after_recovery": out["financial"]["available_after"],
    "opening": out["financial"]["opening"], "replayed_decisions": sim["replayed"], "changed_decisions": sim["changed"],
    "sim_writes": sim["destination_writes"], "replay_writes": rp["additional_effects"], "replay_versions": rp["new_versions"],
    "duplicates": out["duplicates"],
    "obligations_verified": sum(1 for r in out["register_obligations"] if r["present"]),
    "obligations": len(out["register_obligations"]), "exceptions": len(out["exceptions"]),
    "untouched": [u["target"].split(":")[-1] for u in out["untouched"]],
}
# footage pieces: (recording from, recording to, composition seconds). Static stretches play slower.
P = lambda a, b, d=None: {"from": round(a, 3), "to": round(b, 3), "dur": round(d if d else b - a, 3)}
S = {
    "company": [P(T["ready"], T["run_click"], 8.6), P(T["run_click"], T["run_click"] + 3.4)],
    "work": [P(T["run_click"] + 3.4, T["phase:finished"], 20.0)],
    "false": [P(T["phase:finished"], T["phase:discrepancy"] + 0.4), P(T["phase:discrepancy"] + 0.4, T["find_cause_click"])],
    "cause": [P(T["find_cause_click"], T["trace_ready"] + 2.4), P(T["trace_ready"] + 2.4, T["travel_click"])],
    "travel": [P(T["travel_click"], T["simulate_click"]), P(T["simulate_click"], T["confirm_click"]), P(T["confirm_click"], T["approve_click"])],
    "recover": [P(T["approve_click"], T["execute_click"]), P(T["execute_click"], T["phase:recovered"] + 0.6), P(T["phase:recovered"] + 0.6, T["replay_click"])],
    "proof": [P(T["replay_click"], T["end"])],
}
scenes = []
for name in ["hook", "company", "work", "false", "cause", "travel", "recover", "proof", "close"]:
    n = narr[name]
    pieces = S.get(name, [])
    if pieces:   # stretch the last piece so footage exactly fills the scene
        fixed = sum(p["dur"] for p in pieces[:-1])
        pieces[-1]["dur"] = round(n["dur"] - fixed, 3)
        assert pieces[-1]["dur"] > 0.5, (name, pieces)
    scenes.append({"name": name, "start": n["start"], "dur": n["dur"], "text": n["text"], "audio": n["audio"], "pieces": pieces})


def rec2comp(t):
    for s in scenes:
        acc = s["start"]
        for p in s["pieces"]:
            if p["from"] <= t <= p["to"]:
                return round(acc + (t - p["from"]) * p["dur"] / (p["to"] - p["from"]), 3)
            acc += p["dur"]
    return None


marks = {e["name"]: {"t": rec2comp(e["t"]), "box": e.get("box")} for e in m["events"]}
data = {"fps": 30, "width": 1920, "height": 1080, "duration": scenes[-1]["start"] + scenes[-1]["dur"], "facts": facts,
        "scenes": scenes, "marks": marks}
(R / "src").mkdir(exist_ok=True)
(R / "src/data.json").write_text(json.dumps(data, indent=1))
pub = R / "public"; (pub / "stills").mkdir(parents=True, exist_ok=True)
shutil.copy(R / "recordings/studio.mp4", pub / "studio.mp4")
for f in (R / "recordings/stills").glob("*.png"):
    shutil.copy(f, pub / "stills" / f.name)
print(json.dumps(facts, indent=1))
print({k: v["t"] for k, v in marks.items()})
