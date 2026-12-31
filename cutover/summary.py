"""Standalone client handoff. Works offline or via the browser's Print to PDF."""
from html import escape


def printable(report):
    issues = report["issues"]
    items = report["items"]
    reviewed = report["reviewer"]
    status = "HOLD" if issues else "Reviewed" if reviewed else "Checks passed · Awaiting review"
    if report["revision"] < report["latest"] and report["id"] != "sample":
        status = "Historical · " + status
    if report["id"] == "sample":
        status = "Example data · " + status
    count = report["files"][0].get("expected_count")
    control = f"Finance control matched {count:,} distinct source IDs." if count else "No independent count provided."
    files = "".join(
        f'<p><b>{label} · {escape(file["name"])}</b> · {file["count"]:,} rows'
        f'<br><code>{file["sha256"]}</code></p>'
        for label, file in zip(("Source", "Approved map", "ERP"), report["files"]))
    matched = sum(b["expected"] == b["actual"] for b in report["balances"])
    balances = f'{matched:,} of {len(report["balances"]):,}' if report["balances"] else "Unknown"
    rows = []
    for item in items:
        if not (item["reasons"] or item["change"]):
            continue
        evidence = []
        for side in ("source", "target"):
            evidence.append("<br>".join(
                f'{escape(r["supplier_id"])} · {r["currency"]} {r["outstanding"]}'
                f'<br>Due {r["due_date"]} · Line {r["line"]}' for r in item[side]) or "—")
        reason = ", ".join(item["reasons"]) or "Resolved"
        for change in item.get("changes", []):
            reason += "<br>" + escape(change)
        if "pair" in item:
            reason += "<br>Paired with " + escape(item["pair"])
        rows.append(f'<tr><td><b>{escape(item["id"])}</b><br>{item["change"]}</td>'
                    f'<td>{evidence[0]}</td><td>{escape(item["expected"] or "—")}</td>'
                    f'<td>{evidence[1]}</td><td>{reason}</td></tr>')
    action = ("Correct the open exceptions upstream and check a fresh ERP export." if issues else
              "Confirm the cutoff, completeness of both exports and finance approval of the map.")
    if reviewed:
        action = f'Review recorded by {escape(reviewed)} · {report["signed"]}'
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Relay · Payables review · Run {report["revision"]}</title>
<style>
body{{margin:4% auto;padding:0 4%;max-width:1000px;color:#183932;font:15px/1.5 system-ui;overflow-wrap:anywhere}}
header{{border-top:6px solid;padding-top:20px}} h1{{font-size:32px;letter-spacing:-1px;margin:16px 0}}
h2{{font-size:18px;margin:30px 0 10px;break-after:avoid}}
strong{{color:{"#9f3819" if issues else "#11604a"}}}
section{{border-block:1px solid #a4b9ad;padding:14px 0}}
table{{border-collapse:collapse;width:100%;table-layout:fixed;text-align:left;font-size:13px}}
td,th{{border-bottom:1px solid #dce5dd;padding:9px 6px;vertical-align:top}} tr,p{{break-inside:avoid}}
code,footer{{font-size:12px;color:#475b53}}footer{{margin-top:26px}}
@media print{{body{{margin:0;padding:0;font-size:10pt}}table{{font-size:8pt}}}}
</style><header><b>Relay / Open payables</b> &nbsp; · &nbsp; Run {report["revision"]} &nbsp; · &nbsp; {report["created"]}</header>
<h1>{escape(report["company"])}</h1><section><strong>{status}</strong> &nbsp; · &nbsp;
{issues:,} open invoice IDs &nbsp; · &nbsp; {balances} supplier balances matched<br>{control}<br>{action}</section>
<h2>Exceptions and changes</h2>
<table><thead><tr><th>Invoice</th><th>Source</th><th>Expected ID</th><th>ERP</th><th>Finding</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="5">All supplied invoices match.</td></tr>'}</tbody></table>
<h2>Evidence · SHA-256</h2>{files}
<footer>Review {report["id"]} · Applies only to these files and the column choices in evidence.json.
Checks cover invoice ID, supplier, outstanding amount, currency and due date. Verify this is the latest run.
Reviewer names are local records. This report never authorizes payment.</footer></html>"""
