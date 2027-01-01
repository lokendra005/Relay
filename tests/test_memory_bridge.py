import asyncio
import json

import httpx
from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters

from cutover.app import create_app
from workroom import knuten, memory_mcp
from workroom.journal import Journal
from workroom.settings import Settings
from workspace_login import login


def test_cross_client_handoff_and_owner_publication(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    owner = TestClient(app, base_url="http://localhost")
    login(owner, tmp_path)
    journal = Journal(tmp_path)
    note = dict(title="Issue", summary="Required text: QA-88")
    created = []
    monkeypatch.setattr(Settings, "load", lambda: object())
    monkeypatch.setattr(knuten, "remember", lambda _, channel, title, summary: created.append(summary) or "saved")
    monkeypatch.setattr(knuten, "memories", lambda *_: [dict(id="saved", **note)] if created else [])
    path = "/api/work/handoffs/engineering"

    async def propose():
        async with Client(memory_mcp.server(journal, "engineering", "codex")) as c:
            assert len((await c.list_tools()).tools) == 4
            assert (await c.call_tool("karyatrail_checkpoint", dict(note, summary="x"*501))).is_error
            result = await c.call_tool("karyatrail_propose", note)
            return json.loads(result.content[0].text)["id"]

    key = asyncio.run(propose())
    assert memory_mcp.call(journal, "engineering", "recall", {})["items"] == []
    assert owner.get(path).json()["items"][0]["id"] == key
    assert owner.get("/api/work/handoffs/product").json()["items"] == []
    assert owner.post("/api/work/handoffs/product/"+key, json={"approve": True}).status_code == 409
    member = TestClient(app, base_url="http://localhost")
    email = "member@example.org"
    invite = owner.post("/api/account/invite", json={"email": email}).json()
    joined = member.post("/api/account/join", json=dict(email=email, name="Member", code=invite["code"],
                                                       password="a disposable test passphrase")).json()
    member.headers["X-Workspace"] = joined["workspace"]
    review = path + "/" + key
    assert member.post(review, json={"approve": True}).status_code == 403
    assert owner.post(review, json={"approve": "false"}).status_code == 422
    assert owner.post(review, json={"approve": True}).json()["id"] == "saved"
    assert owner.post(review, json={"approve": True}).status_code == 409
    assert created == [note["summary"]]
    assert memory_mcp.call(journal, "engineering", "recall", {"ids": ["saved"]}, object())["items"] == [dict(id="saved", **note)]
    assert owner.post(path, json=note).status_code == 201
    assert owner.get(path).json()["items"][0]["source"] == "KaryaTrail"
    other = owner.post("/api/account/workspaces", json={"name": "Isolated"}).json()
    owner.headers["X-Workspace"] = other["workspace"]
    assert owner.get(path).json()["items"] == []


def test_lost_knuten_reply_requires_reconciliation(tmp_path, monkeypatch):
    owner = TestClient(create_app(tmp_path), base_url="http://localhost")
    login(owner, tmp_path)
    journal = Journal(tmp_path)
    monkeypatch.setattr(Settings, "load", lambda: object())

    def lost(*args):
        raise httpx.ReadTimeout("lost")

    monkeypatch.setattr(knuten, "remember", lost)
    path = "/api/work/handoffs/general"
    for approve in (False, True):
        row = memory_mcp.call(journal, "general", "propose", dict(title="Test", summary="One rule."))
        review = path + "/" + row["id"]
        assert owner.post(review, json={"approve": approve}).status_code == (503 if approve else 200)
        assert owner.post(review, json={"approve": True}).status_code == 409
    assert [r["state"] for r in owner.get(path).json()["items"]] == ["uncertain"]


def test_stdio_cross_client_resume(tmp_path):
    import sys
    workspace = "a"*32
    root = tmp_path / "spaces" / workspace
    root.mkdir(parents=True)
    (root / "channels.json").write_text("{}")
    journal = Journal(root)
    note = dict(title="Dry run", summary="Continue QA-88")
    memory_mcp.call(journal, "engineering", "checkpoint", note)

    async def resume():
        params = StdioServerParameters(command=sys.executable, args=["-m", "workroom.memory_mcp",
            "--workspace", workspace, "--channel", "engineering", "--client", "cursor"],
            env={"RELAY_CUTOVER_DIR": str(tmp_path)})
        async with Client(params) as c:
            result = await c.call_tool("karyatrail_resume", {"query": "qa-88"})
            assert json.loads(result.content[0].text)["items"][0]["summary"] == note["summary"]

    asyncio.run(resume())
