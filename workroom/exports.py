"""Portable deliverables generated from saved records. No delivery transport."""
import json

from fastapi import Response


def download(name, content, mime):
    return Response(content, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def evidence(job):
    return download(f"relay-{job['id']}.json", json.dumps(job, ensure_ascii=False, indent=2),
                    "application/json")
