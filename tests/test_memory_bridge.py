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
            assert len((await c.list_tools()).tools) == 6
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
    assert member.post("/api/work/automatic/engineering", json={"enabled": True}).status_code == 403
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


def test_auto_scope_and_draft_withdrawal(tmp_path, monkeypatch):
    from workroom import automatic
    from workroom.engine import Engine
    owner = TestClient(create_app(tmp_path), base_url="http://localhost")
    login(owner, tmp_path)
    journal = Journal(tmp_path)
    rule = dict(id="x", title="QA-88 verification", summary="Required text: green")
    unrelated = dict(id="y", title="QA-888 review", summary="Keep private")
    monkeypatch.setattr(Settings, "load", lambda: object())
    monkeypatch.setattr(knuten, "memories", lambda *_: [rule, unrelated])
    path = "/api/work/automatic/engineering"
    assert owner.get(path).json() == {"enabled": False}
    with journal.db() as db:
        automatic.capture(db, "engineering", "claude", "QA-88 paused")
    assert owner.post(path, json={"enabled": True}).status_code == 200
    with journal.db() as db:
        for msg in ["QA-88 password = temp", "QA-88 test@example.org", "QA-88 and QA-888", "QA-88 done", "QA-88 done",
                    "QA-888 other", "QA-88 " + "working " * 100]:
            automatic.capture(db, "engineering", "codex", msg)
    packet = owner.post(path+"/preview", json={"brief":"Continue qa-88"}).json()
    assert packet["decisions"] == [rule]
    assert len(packet["notes"]) == 2 and packet["notes"][0]["summary"] == ("QA-88 " + "working " * 100).strip()
    assert packet["notes"][1]["summary"] == "QA-88 done"
    assert not automatic.recall(journal, "support", "QA-88")
    body = dict(channel="engineering", brief="Resume QA-88", context="Initial facts",
                assignments=[dict(role="Analyst", task="Write a plan")])
    captured = []
    monkeypatch.setattr(Engine, "submit", lambda self, req: captured.append(req) or "submitted")
    assert owner.post("/api/work/jobs", json=body).status_code == 202
    assert captured[0].memory_ids == ["x"] and "QA-88 done" in captured[0].context
    assert "QA-888" not in captured[0].context
    for state in ["blocked", "failed", "review"]:
        key = journal.create("engineering", body["brief"], body)
        journal.start(key)
        journal.finish(key, state, {"summary": "QA-88 candidate"})
    result = automatic.recall(journal, "engineering", "QA-88")
    assert sum(r["source"] == "KaryaTrail" for r in result["notes"]) == 1
    assert journal.decide(key, False, "reviewer", "")
    assert not any(r["source"] == "KaryaTrail" for r in automatic.recall(journal, "engineering", "QA-88")["notes"])
    assert owner.post(path+"/hide/"+packet["notes"][0]["id"], json={}).status_code == 200
    assert owner.post(path, json={"enabled":False}).status_code == 200
    assert automatic.recall(journal, "engineering", "QA-88") is None


def test_hook_filters_project_and_does_not_save_prompts(tmp_path, monkeypatch, capsys):
    import io
    from workroom import automatic
    with Journal(tmp_path).db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    monkeypatch.setattr(Settings, "load", lambda: object())
    monkeypatch.setattr(knuten, "memories", lambda *_: [])

    def fire(client, **evt):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(evt).encode())))
        automatic.hook(tmp_path, "engineering", client, str(tmp_path))

    fire("claude", cwd="/elsewhere", hook_event_name="Stop", last_assistant_message="QA-1 wrong")
    fire("cursor", workspace_roots=[str(tmp_path)], hook_event_name="afterAgentResponse", text="QA-1 done")
    fire("codex", cwd=str(tmp_path), hook_event_name="UserPromptSubmit", prompt="QA-1 private question")
    output = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "QA-1 done" in output and "wrong" not in output and "private question" not in output


def test_full_checkpoint_pagination_and_withdrawal(tmp_path, monkeypatch):
    from workroom import automatic
    j = Journal(tmp_path)
    text = "QA-21 " + "alpha 🌻\n"*2000 + "ending"
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
        key = automatic.capture(db, "engineering", "codex", text)
        other = automatic.capture(db, "engineering", "codex", text.replace("alpha", "bravo"))
    assert key != other
    monkeypatch.setattr(knuten, "memories", lambda *_: [])
    packet = automatic.recall(j, "engineering", "QA-21", object())
    assert packet["notes"][0]["partial"] and packet["notes"][0]["summary"].endswith("ending")
    chunks, offset = [], 0
    while offset is not None:
        result = memory_mcp.call(j, "engineering", "read", {"note_id": key, "offset": offset})
        chunks.append(result["summary"])
        offset = result["next_offset"]
    assert "".join(chunks) == text
    import pytest
    with pytest.raises(ValueError):
        automatic.read_note(j, "support", key)
    with j.db() as db:
        db.execute("UPDATE handoffs SET state='withdrawn' WHERE id=?", (key,))
    with pytest.raises(ValueError):
        automatic.read_note(j, "engineering", key)


def test_session_follows_case_without_saving_prompt(tmp_path, monkeypatch, capsys):
    from workroom import automatic
    j = Journal(tmp_path)
    with j.db() as db:
        db.execute("INSERT INTO auto_memory VALUES('engineering')")
    monkeypatch.setattr(Settings, "load", lambda: object())
    monkeypatch.setattr(knuten, "memories", lambda *_: [])
    def event(kind, **data):
        automatic.hook(tmp_path, "engineering", "codex", tmp_path, dict(
            hook_event_name=kind, session_id="one", cwd=str(tmp_path), **data))
    event("UserPromptSubmit", prompt="QA-14 confidential instruction")
    event("Stop", last_assistant_message="ready for review")
    event("UserPromptSubmit", prompt="continue")
    assert "ready for review" in capsys.readouterr().out
    event("UserPromptSubmit", prompt="QA-141 different issue")
    assert "ready for review" not in capsys.readouterr().out
