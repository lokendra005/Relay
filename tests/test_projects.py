import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutover.app import create_app
from workroom import connect, projects
from workroom.journal import Journal
from workspace_login import login
from test_cutover_ui import review_server


def test_project_scope_worktree_and_disconnect(tmp_path, monkeypatch):
    home = tmp_path/"home"
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(home))
    client = TestClient(create_app(home), base_url="http://localhost")
    assert client.get("/api/account/projects").status_code == 401
    login(client, home)
    root = tmp_path/"two words"
    tree = tmp_path/"other"
    pointer = root/".git/worktrees/other"
    pointer.mkdir(parents=True)
    tree.mkdir()
    (tree/".git").write_text("gitdir: "+str(pointer))
    (pointer/"gitdir").write_text(str(tree/".git"))
    key = projects.connect(root)
    assert projects.connect(tree) == key == projects.connect(root)
    assert projects.resolve(tree)[1] == key
    (root/"nested/.git").mkdir(parents=True)
    assert projects.resolve(root/"nested") is None
    assert projects.connect(root/"nested") != key
    fake = tmp_path/"spoof"
    fake.mkdir()
    (fake/".git").write_text((tree/".git").read_text())
    with pytest.raises(ValueError):
        projects.resolve(fake)
    assert projects.resolve(tmp_path) is None
    rows = client.get("/api/account/projects").json()
    assert len(rows) == 2 and all("folder" not in r for r in rows)
    with Journal(home/"spaces"/key).db() as db:
        assert db.execute("select channel from auto_memory").fetchone()[0] == "engineering"
        db.execute("INSERT INTO pending_turns VALUES('engineering','cursor','session','', 'GO-12','',1234,'')")
    client.post("/api/account/projects/disconnect", json={"workspace":key}).raise_for_status()
    with Journal(home/"spaces"/key).db() as db:
        assert not db.execute("SELECT * FROM pending_turns").fetchall()
    assert projects.resolve(tree) is None
    assert key not in [r["id"] for r in client.get("/api/account/projects").json()]
    assert projects.connect(tree) == key
    assert projects.resolve(root)[1] == key
    assert any(w["id"] == key for w in client.get("/api/account/me").json()["workspaces"])


@pytest.mark.parametrize("client", ["claude", "codex", "cursor"])
def test_install_preserves_host_config(tmp_path, client):
    config = tmp_path/"settings.json"
    before = '{"hooks":{"Stop":[{"hooks":[{"command":"original"}]}]},"theme":"light"}'
    config.write_text(before)
    for _ in range(2):
        connect.update(config, lambda d: connect.hooks(d, client, "path to hook"))
    data = json.loads(config.read_text())
    assert (tmp_path/"settings.json.before-karyatrail").read_text() == before
    assert data["theme"] == "light" and data["hooks"]["Stop"][0]["hooks"][0]["command"] == "original"
    assert len(data["hooks"]["Stop"]) == (1 if client == "cursor" else 2)


def test_connect_first_login_and_switch(review_server, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from workspace_login import owner
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    monkeypatch.setattr("workroom.knuten.memories", lambda *_: [])
    monkeypatch.setattr("workroom.routes.Settings.load", lambda: object())
    project = tmp_path / "Sample project"
    project.mkdir()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width":375,"height":810})
        pg.set_default_timeout(8000)
        errors = []
        pg.on("pageerror", lambda exc: errors.append(str(exc)))
        pg.route("**/api/work/services", lambda r: r.fulfill(json={"model":"local", "knuten":True}))
        pg.goto(review_server+"/signin#join")
        for field, value in owner(tmp_path).items():
            pg.fill(f'input[name="{field}"]',value)
        pg.click("button[type=submit]")
        pg.wait_for_url("**/work#connect")
        pg.get_by_text("Start with one project").wait_for()
        assert pg.locator("#project-guide-body").is_visible()
        assert "Enable backup" in pg.inner_text("#project-guide-body")
        key = projects.connect(project)
        pg.click("#project-refresh")
        pg.get_by_text("Sample project",exact=True).wait_for()
        assert pg.evaluate("document.documentElement.scrollWidth<=innerWidth")
        pg.fill("#project-search","missing")
        pg.get_by_text("No matching project.",exact=False).wait_for()
        pg.fill("#project-search","sample")
        pg.get_by_text("Open memory",exact=True).click()
        pg.wait_for_url("**/work#memory/engineering")
        pg.get_by_text("Pause automatic handoffs").wait_for()
        assert pg.request.get(review_server+"/api/account/me").json()["workspace"] == key
        assert not errors
        browser.close()


def test_long_lived_client_rechecks_binding(tmp_path):
    import asyncio
    from mcp import Client
    from workroom.memory_mcp import server

    permitted = True

    def guard():
        if not permitted:
            raise ValueError("Disconnected")

    async def check():
        nonlocal permitted
        async with Client(server(Journal(tmp_path), "engineering", "cursor", guard=guard)) as c:
            assert not (await c.call_tool("karyatrail_resume", {})).is_error
            permitted = False
            assert (await c.call_tool("karyatrail_resume", {})).is_error
            assert (await c.call_tool("karyatrail_checkpoint", {"title":"Task","summary":"do not save"})).is_error

    asyncio.run(check())


def test_fresh_desktop_can_share_before_provider_setup(tmp_path, monkeypatch):
    from workroom import automatic

    home = tmp_path/"app"
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(home))
    monkeypatch.setenv("RELAY_HOME", str(tmp_path/"operator"))
    client = TestClient(create_app(home), base_url="http://localhost")
    login(client, home)
    project = tmp_path/"new"
    project.mkdir()
    key = projects.connect(project)
    journal = Journal(home/"spaces"/key)
    with journal.db() as db:
        automatic.capture(db, "engineering", "cursor", "TRY-42 packaging review")
    packet = automatic.recall(journal, "engineering", "TRY-42")
    assert packet["local_notes"] and packet["notes"][0]["summary"] == "TRY-42 packaging review"
    (journal.path.parent/"channels.json").write_text("{}")
    with pytest.raises(FileNotFoundError):
        automatic.recall(journal, "engineering", "TRY-42")


def test_install_respects_first_run_client_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path/"custom codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path/"custom claude"))
    monkeypatch.setattr(connect, "runtime", lambda: ["python", "my bridge"])
    monkeypatch.setattr(connect.shutil, "which", lambda _: None)
    connect.install()
    for name in ["custom codex/hooks.json", "custom claude/settings.json", ".cursor/hooks.json"]:
        assert json.loads((tmp_path/name).read_text())["hooks"]
    assert not (tmp_path/".codex").exists()
