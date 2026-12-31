import csv
import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

from workspace_login import login
import pytest
from fastapi.testclient import TestClient

from contracts import Invalid
from cutover.app import WEB, create_app, sample
from cutover.checks import LEDGER, parse


def export(name):
    return {"name": name, "text": (WEB / "examples" / name).read_text()}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
        login(c, tmp_path)
        yield c


@pytest.fixture
def payload():
    return dict(company="Test Ltd", source=export("source.csv"),
                approved=export("approved.csv"), target=export("import.csv"))


def start(client, payload):
    response = client.post("/api/reviews", json=payload)
    assert response.status_code == 200, response.text
    return "/api/reviews/" + response.json()["id"]


def test_equal_balance_swap_and_regression():
    first, retry, final = map(sample, (1, 2, 3))
    assert [(b["expected"], b["actual"]) for b in first["balances"]] == [
        ("60000.00", "60000.00"), ("40000.00", "40000.00")]
    assert first["issues"] == 2 and first["items"][0]["pair"] == "INV-1043"
    assert first["items"][0]["mapping"][0]["line"] == 2
    assert [row["change"] for row in retry["items"]] == ["Resolved", "Resolved", "New issue"]
    assert retry["items"][2]["reasons"] == ["Due date"]
    assert retry["items"][2]["changes"] == ["due date 2027-01-28 → 2027-02-28"]
    assert retry["previous_export"]["sha256"] == first["files"][2]["sha256"]
    assert final["issues"] == 0


@pytest.mark.parametrize("value", ["1.234", "1e3", "-1", "0", "NaN", "", "10,000", "  "])
def test_bad_money(value):
    with pytest.raises(Invalid, match="line 2"):
        parse("x", ",".join(LEDGER) + f"\n1,a,{value},USD,2026-01-01", LEDGER, {})


@pytest.mark.parametrize("extra", [
    [f"column{i}" for i in range(146)], ["x" * 121], ['"two\nlines"'], ["invoice_id"], [" "],
])
def test_header_limits_apply_to_preview_upload_and_recheck(client, payload, extra):
    header = ",".join([*LEDGER, *extra])
    file = dict(name="ledger.csv", text=header + "\n001,V01,1,USD,2027-01-01" + "," * len(extra))
    assert client.post("/api/columns", json=file | {"text": header}).status_code == 422
    assert client.post("/api/reviews", json=payload | {"target": file}).status_code == 422
    assert client.get("/api/reviews").json() == []
    key = start(client, payload)
    assert client.post(key + "/recheck", json=dict(revision=1, target=file)).status_code == 422
    assert client.get(key + "/1").json()["latest"] == 1


def test_csv_limit_counts_utf8_bytes_including_unselected_columns():
    extra = ["x" * 120] + [f"memo{i}" for i in range(144)]
    header = ",".join([*LEDGER, *extra]) + "\n"
    line = "001,V01,1,USD,2027-01-01" + "," * len(extra)
    text = header + (line + "漢" * 32_000 + "\n") * 43 + line
    text += "a" * (4_194_304 - len(text.encode()))
    assert parse("x", text, LEDGER, {})["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    with pytest.raises(Invalid, match="4 MiB"):
        parse("x", text + "a", LEDGER, {})


def test_mapped_columns_exact_money_and_evidence(client, payload):
    text = "\ufeff" + ",".join(LEDGER).replace("invoice_id", "Bill #")
    text += "\r\n001,Aster Tools,99999999999999.99,USD,2026-01-01\r\n1,Aster Tools,0.02,USD,2026-01-01"
    columns = {"invoice_id": "Bill #"}
    payload["source"].update(text=text, columns=columns)
    payload["target"].update(text=text.replace("Aster Tools", "V01"), columns=columns)
    report = client.get(start(client, payload) + "/1").json()
    assert report["files"][0]["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert report["issues"] == 0 and len(report["items"]) == 2
    assert report["balances"][0]["actual"] == "100000000000000.01"


def test_unknowns_duplicates_and_extra(client, payload):
    payload["approved"]["text"] = "legacy_supplier,erp_supplier\nAster Tools,V01\nAster Tools,V01"
    payload["target"]["text"] = payload["target"]["text"].replace("1042", "1043") + "X,B,50,USD,2026-01-01\n"
    key = start(client, payload)
    result = client.get(key + "/1").json()
    assert result["balances"] == []
    assert [r["reasons"] for r in result["items"]] == [
        ["Missing in ERP", "Ambiguous mapping"], ["Duplicate ERP ID", "No approved mapping"],
        ["Ambiguous mapping"], ["ERP only"]]
    assert client.post(key+"/approve", json=dict(revision=1, reviewer="X")).status_code == 409
    client.post(key+"/recheck", json=dict(revision=1, target=export("corrected.csv")))
    assert client.get(key+"/2").json()["items"][-1]["change"] == "Resolved"


def test_multiple_mismatches(client, payload):
    payload["target"]["text"] = payload["target"]["text"].replace("40000,INR", "40001,USD")
    a = client.get(start(client, payload)+"/1").json()
    assert a["items"][0]["reasons"] == ["Wrong supplier", "Amount", "Currency"]
    assert "pair" not in a["items"][0]
    assert len(a["balances"]) == 4


def test_snapshot_decision_and_stale_writes(client, payload):
    key = start(client, payload)
    correct = dict(revision=1, target=export("corrected.csv"))
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(key+"/recheck", json=correct).json(), range(2)))
    assert sum(bool(r.get("unchanged")) for r in responses) == 1
    assert client.post(key+"/approve", json=dict(revision=2, reviewer="Ada")).is_success
    assert client.post(key+"/approve", json=dict(revision=2, reviewer="Rob")).status_code == 409
    stale = dict(revision=1, target=export("retry.csv"))
    assert client.post(key+"/recheck", json=stale).status_code == 409
    assert client.post(key+"/recheck", json=stale | {"revision":2}).is_success
    assert client.get(key+"/2").json()["reviewer"] == "reviewer@example.org"
    assert client.get(key+"/3").json()["reviewer"] is None
    assert client.delete(key+"/2").status_code == 409
    assert client.delete(key+"/3").status_code == 200
    assert client.get(key+"/1").status_code == 404 and not client.get("/api/reviews").json()


def test_private_and_invalid_inputs(client, payload):
    assert client.get("/api/reviews", headers={"Host":"untrusted.test"}).status_code == 400
    assert client.post("/api/reviews", json=payload, headers={"Origin":"https://evil.test"}).status_code == 403
    for text in ("", "bad,head", "a,a\nx,y", payload["target"]["text"].replace("2027","202x")):
        assert client.post("/api/reviews", json=payload | {"target":dict(name="bad",text=text)}).status_code == 422
    assert client.get("/api/reviews").json() == []


def test_packet(client, payload):
    payload["company"] = "Aster <West>"
    payload["target"]["text"] += "=1+1,<b>,0.01,USD,2026-01-01\n"
    key = start(client, payload)
    with ZipFile(io.BytesIO(client.get(key+"/1/packet").content)) as packet:
        rows = list(csv.DictReader(io.StringIO(packet.read("exceptions.csv").decode("utf-8-sig"))))
        assert rows[0]["invoice_id"] == "'=1+1"
        assert json.loads(packet.read("evidence.json"))["issues"] == 3
        summary = packet.read("review.html")
        assert "KaryaTrail · Invoice checks · Run 1".encode() in summary
        assert b"Aster &lt;West&gt;" in summary
        assert b"HOLD" in summary and b"&lt;b&gt;" in summary


def test_finance_count_catches_shared_omission(client, payload):
    payload["expected_count"] = 3
    payload["target"] = export("corrected.csv")
    for key in ("source", "target"):
        payload[key]["text"] = "\n".join(payload[key]["text"].splitlines()[:-1])
    response = client.post("/api/reviews", json=payload)
    assert response.status_code == 422 and "2 distinct IDs" in response.json()["error"]
    assert not client.get("/api/reviews").json()
    payload["expected_count"] = 2
    key = start(client, payload)
    client.post(key + "/recheck", json=dict(revision=1, target=export("retry.csv"))).raise_for_status()
    with ZipFile(io.BytesIO(client.get(key + "/2/packet").content)) as packet:
        assert b"Finance control matched 2" in packet.read("review.html")
        assert json.loads(packet.read("evidence.json"))["files"][0]["expected_count"] == 2
