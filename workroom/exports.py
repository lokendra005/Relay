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
