"""Portable deliverables generated from saved records. No delivery transport."""
import json

from fastapi import Response


def download(name, content, mime):
    return Response(content, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def evidence(job):
    return download(f"relay-{job['id']}.json", json.dumps(job, ensure_ascii=False, indent=2),
                    "application/json")


def campaign(job):
    import csv
    import io

    def safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    buffer = io.StringIO(newline="")
    rows = csv.writer(buffer)
    rows.writerow(["account", "github", "source", "research", "draft", "reviewed_by", "status"])
    for item in job["outcome"]["drafts"]:
        p = item["profile"]
        rows.writerow(map(safe, [p["name"], p["handle"], p["source"], item["research"],
                                 item["draft"], job["decision"]["reviewer"], "Unsent"]))
    return download("relay-prospects.csv", buffer.getvalue().encode("utf-8-sig"), "text/csv")


def email_drafts(job):
    import io
    from email.message import EmailMessage
    from email.policy import SMTP
    from zipfile import ZipFile

    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        for item in job["outcome"]["drafts"]:
            handle = item["profile"]["handle"]
            message = EmailMessage(policy=SMTP)
            message["X-Unsent"] = "1"
            message["Subject"] = f"A question for the {handle} team"
            message.set_content(item["draft"])
            archive.writestr(handle + ".eml", message.as_bytes())
    return download("relay-drafts.zip", buf.getvalue(), "application/zip")


def purchase(job, required=()):
    q = job["outcome"]["winner"]
    body = dict(reference=job["id"], description=job["brief"], supplier=q["vendor"],
                supplier_name=q["name"], total_paise=q["amount"], currency="INR",
                lead_days=q["lead_days"], decision=job["decision"], status="draft")
    if required:
        body["required_text"] = required
    return download("purchase-request.json", json.dumps(body, ensure_ascii=False, indent=2), "application/json")


def deliverable(job):
    return download(f"relay-{job['id']}.txt", job["outcome"]["summary"], "text/plain")
