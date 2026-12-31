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
    columns = ('Invoice', 'Source', 'Expected ID', 'ERP', 'Finding')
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
        values = (f'<b>{escape(item["id"])}</b><br>{item["change"]}', evidence[0],
                  escape(item["expected"] or "—"), evidence[1], reason)
        rows.append('<tr>' + ''.join(f'<td data-label="{col}">{value}</td>'
                                    for col, value in zip(columns, values)) + '</tr>')
    action = ("Correct the open exceptions upstream and check a fresh ERP export." if issues else
              "Confirm the cutoff, completeness of both exports and finance approval of the map.")
    if reviewed:
        action = f'Review recorded by {escape(reviewed)} · {report["signed"]}'
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>KaryaTrail · Invoice checks · Run {report["revision"]}</title>
<style>
body{{margin:0 auto;padding:0 4% 3%;max-width:1000px;color:#101628;background:#f5f7fc;
font:15px/1.5 system-ui;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}}
header{{display:flex;align-items:center;flex-wrap:wrap;gap:5px 20px;padding:16px 20px;
background:#101628;color:#f5f7fc;font-size:13px;border-top:4px solid #71efc1}}
header b{{font-size:20px;letter-spacing:-.05em}} header span{{color:#71efc1;margin-right:auto}}
h1{{font-size:clamp(26px,4vw,38px);letter-spacing:-.04em;margin:20px 0 14px}}
h2{{font-size:19px;letter-spacing:-.025em;margin:28px 0 10px;break-after:avoid}}
section,table{{background:white;border:1px solid #d8dfed}}
section{{border-left:4px solid #a9acff;padding:14px 18px;break-inside:avoid}}
strong{{color:{"#a23819" if issues else "#10644f"}}}
table{{border-collapse:collapse;width:100%;table-layout:fixed;text-align:left;font-size:14px}}
td,th{{border-bottom:1px solid #d8dfed;padding:12px;vertical-align:top}} tr,p{{break-inside:avoid}}
th{{background:#e7ebf6}}code,footer{{font-size:12px;color:#475875}}
footer{{margin-top:26px;border-top:1px solid #cad4e4;padding-top:14px}}
@media screen and (max-width:700px){{
 thead{{position:absolute;clip-path:inset(100%);width:1px;height:1px;overflow:hidden}}
 table,tbody,tr,td{{display:block}}table{{box-sizing:border-box}}
 tr{{padding:8px 0}}tr+tr{{border-top:2px solid #cad4e4}}
 td{{border:0;padding:5px 12px}}td[data-label]{{padding-left:112px}}
 td[data-label]::before{{content:attr(data-label);float:left;margin-left:-100px;font-weight:600;color:#475875}}
}}
@media print{{
 body{{margin:0;padding:0;font-size:10pt;background:white}}
 header,header span{{background:white;color:#101628}}header{{padding:10px 0;border-color:#101628}}
 table{{font-size:8pt}}td,th{{padding:6px}}
}}
</style><header><b>KaryaTrail</b><span>Invoice checks</span>Run {report["revision"]} · {report["created"]}</header>
<h1>{escape(report["company"])}</h1><section><strong>{status}</strong> &nbsp; · &nbsp;
{issues:,} open invoice IDs &nbsp; · &nbsp; {balances} supplier balances matched<br>{control}<br>{action}</section>
<h2>Exceptions and changes</h2>
<table><thead><tr>{''.join(f'<th scope="col">{col}</th>' for col in columns)}</tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="5">All supplied invoices match.</td></tr>'}</tbody></table>
<h2>Evidence · SHA-256</h2>{files}
<footer>Review {report["id"]} · Applies only to these files and the column choices in evidence.json.
Checks cover invoice ID, supplier, outstanding amount, currency and due date. Verify this is the latest run.
Reviewer names are local records. This report never authorizes payment.</footer></html>"""
