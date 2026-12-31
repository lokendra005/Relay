"""Exercise local services and public GitHub with a temporary run journal."""
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from cutover.app import create_app
from . import register


def check():
    example = Path(__file__).parents[1] / "examples/suppliers.csv"
    if register.read() != register.parse(example.read_text()):
        raise RuntimeError("Use a separate test profile with the example register. Never replace live authority.")
    with TemporaryDirectory() as directory, TestClient(create_app(directory), base_url="http://localhost") as client:
        import secrets
        code = (Path(directory) / "owner-setup.txt").read_text().strip()
        client.post("/api/account/join", json=dict(code=code, email="test@example.org", name="Test",
                                                  password=secrets.token_urlsafe(24))).raise_for_status()
        client.headers["X-Workspace"] = "personal"

        def post(path, payload):
            r = client.post("/api/work/" + path, json=payload)
            r.raise_for_status()
            return r.json()

        def run(payload):
            import time

            key = post("jobs", payload)["id"]
            for _ in range(180):
                job = client.get("/api/work/jobs/" + key).raise_for_status().json()
                if job["status"] not in ("queued", "running"):
                    print(job["channel"], job["status"], len(job["steps"]), "events")
                    if job["status"] != "review":
                        raise RuntimeError("No reviewable outcome. Inspect integration health and model output.")
                    return job["outcome"]
                time.sleep(1)
            raise TimeoutError("Agent run timed out.")

        goal = dict(brief="Summarize the total in INR and flag any credit.",
                    context="item,total\nSale,30.10\nCredit,-2.10")
        roster = post("plan", goal)
        general = run(dict(channel="general", **goal, **roster, total_column="total"))
        if general["calculation"]["sum"] != "28.00":
            raise RuntimeError("Arithmetic mismatch.")

        sales = run(dict(channel="sales", accounts=["supabase"],
                         brief="We build Relay to help teams check work delegated to AI agents."))
        if sales["drafts"][0]["profile"]["handle"] != "supabase":
            raise RuntimeError("Prospect mismatch.")

        quotes = [dict(vendor=code, name=name, amount=price, lead_days=days) for code, name, price, days in (
            ("V01", "Aster Tools", 4500000, 6), ("V02", "Aster Services", 3800000, 4),
            ("V03", "Harbor Supply", 4125000, 12))]
        purchase = run(dict(channel="procurement", brief="Buy 15 tool kits.", budget=5000000,
                            required_days=7, quotes=quotes))
        if purchase["winner"]["vendor"] != "V01":
            raise RuntimeError("Supplier mismatch.")


if __name__ == "__main__":
    check()
