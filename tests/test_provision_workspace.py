"""Exercise interrupted Knuten setup without a server or live credentials."""
from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4

import httpx
import pytest

from workroom import knuten
from workroom.settings import Settings, workspace_scope

NAMES = ("workspace", "general", "sales", "procurement")


@pytest.fixture
def tenant(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "personal"))
    Settings(**{key: uuid4() for key in NAMES}, token="sensitive-token", model_key="sensitive-key").save()
    monkeypatch.setattr(knuten, "connect", lambda _: pytest.fail("Unexpected request"))
    root = tmp_path / uuid4().hex
    root.mkdir()
    return root


def load(root):
    with workspace_scope(root, False):
        return Settings.load()


class FakeKnuten:
    def __init__(self, monkeypatch, fail=None, lost=False):
        self.fail, self.lost = fail, lost
        self.rows = {}
        self.posts = []
        self.reads = []
        monkeypatch.setattr(knuten, "connect", lambda _: httpx.Client(
            base_url="https://knuten.invalid", transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        workspace = request.url.path == "/workspaces"
        if not workspace:
            assert request.url.path == "/channels"
        if request.method == "GET":
            self.reads.append(request.url.path)
            if not workspace:
                assert request.url.params["workspace_id"] == self.rows["workspace"]["id"]
            rows = [row for key, row in self.rows.items() if (key == "workspace") == workspace]
            return httpx.Response(200, json={"data": rows})
        assert request.method == "POST"
        payload = json.loads(request.content)
        key = "workspace" if workspace else payload["name"]
        if not workspace:
            assert payload["workspace_id"] == self.rows["workspace"]["id"]
            assert payload["visibility"] == "private"
        self.posts.append(key)
        fail = self.fail == key
        if fail:
            self.fail = None
            if not self.lost:
                return httpx.Response(503, json={"error": "private server diagnostic"})
        assert key not in self.rows
        row = payload | {"id": str(uuid4())}
        if workspace:
            row["role"] = "owner"
        self.rows[key] = row
        if fail:
            raise httpx.ReadTimeout("private server diagnostic")
        return httpx.Response(201, json={"data": row})


@pytest.mark.parametrize("failed", NAMES)
@pytest.mark.parametrize("lost", [False, True])
def test_resume_from_last_checkpoint_even_if_response_lost(tenant, monkeypatch, failed, lost):
    remote = FakeKnuten(monkeypatch, failed, lost)
    personal = Settings.load()
    with pytest.raises(ValueError, match="Could not connect this workspace") as exc:
        load(tenant)
    assert "private" not in str(exc.value)
    path = tenant / "channels.json"
    snapshot = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert "sensitive" not in snapshot and str(personal.workspace) not in snapshot
    assert set(json.loads(snapshot)).intersection(NAMES) == set(NAMES[:NAMES.index(failed)])
    team = load(tenant)
    assert all(str(getattr(team, k)) == remote.rows[k]["id"] for k in NAMES)
    assert team.provider_root == tenant and Settings.load() == personal
    assert remote.reads == ["/workspaces" if failed == "workspace" else "/channels"]
    assert len(remote.posts) == (4 if lost else 5)
    monkeypatch.setattr(knuten, "connect", lambda _: pytest.fail("Should load cached mapping"))
    assert load(tenant) == team


@pytest.mark.parametrize("bad", ["wrong-tenant", "personal", "malformed", "partial", "duplicate", "symlink"])
def test_invalid_mapping_never_falls_back_or_auto_reprovisions(tenant, bad):
    data = {key: str(uuid4()) for key in NAMES}
    path = tenant / "channels.json"
    if bad == "wrong-tenant":
        data["tenant"] = uuid4().hex
    if bad == "personal":
        data["sales"] = str(Settings.load().sales)
    if bad == "malformed":
        data["sales"] = "invalid"
    if bad == "partial":
        data.pop("procurement")
    if bad == "duplicate":
        data["general"] = data["sales"]
    if bad == "symlink":
        path.symlink_to(tenant / "other")
    else:
        path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Could not connect this workspace"):
        load(tenant)


def test_legacy_complete_mappings_continue_to_work(tenant):
    data = {key: str(uuid4()) for key in NAMES}
    (tenant / "channels.json").write_text(json.dumps(data))
    settings = load(tenant)
    assert all(str(getattr(settings, k)) == data[k] for k in NAMES)


def test_recovery_requires_exact_private_channel_in_the_expected_workspace(tenant, monkeypatch):
    remote = FakeKnuten(monkeypatch, "sales", lost=True)
    with pytest.raises(ValueError):
        load(tenant)
    channel = remote.rows["sales"].copy()
    for changes in ({"workspace_id": str(uuid4())}, {"visibility": "public"}, {"name": "wrong"}):
        remote.rows["sales"] = channel | changes
        with pytest.raises(ValueError):
            load(tenant)
        assert remote.posts == ["workspace", "general", "sales"]
    remote.rows["sales"] = channel
    assert str(load(tenant).sales) == channel["id"]


def test_simultaneous_first_requests_provision_once(tenant, monkeypatch):
    remote = FakeKnuten(monkeypatch)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(load, [tenant] * 4))
    assert all(result == results[0] for result in results)
    assert remote.posts == list(NAMES)
    assert not remote.reads


def test_failed_atomic_replace_keeps_prior_progress_for_reconciliation(tenant, monkeypatch):
    from pathlib import Path

    remote = FakeKnuten(monkeypatch)
    initial_replace = Path.replace

    def interrupted(path, target):
        if "sales" in json.loads(path.read_text()):
            raise OSError("Interrupted disk write")
        return initial_replace(path, target)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "replace", interrupted)
        with pytest.raises(ValueError, match="Could not connect this workspace"):
            load(tenant)
    checkpoint, = tenant.iterdir()
    assert checkpoint.name == "channels.json"
    assert "sales" not in json.loads(checkpoint.read_text())
    assert str(load(tenant).sales) == remote.rows["sales"]["id"]
    assert remote.posts == list(NAMES)


def test_recovery_ignores_similar_names_and_rejects_wrong_role_or_ambiguous_match(tenant, monkeypatch):
    remote = FakeKnuten(monkeypatch, "workspace", lost=True)
    with pytest.raises(ValueError):
        load(tenant)
    row = remote.rows["workspace"]
    row["role"] = "member"
    with pytest.raises(ValueError):
        load(tenant)
    row["role"] = "owner"
    original_handle = remote.handle
    duplicate = row | {"id": str(uuid4())}

    def responses(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [duplicate, row]})
        return original_handle(request)

    remote.handle = responses
    with pytest.raises(ValueError):
        load(tenant)
    assert remote.posts == ["workspace"]
    duplicate["description"] = "Unrelated workspace with the same name"
    assert str(load(tenant).workspace) == row["id"]
