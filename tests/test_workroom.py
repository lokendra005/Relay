from uuid import uuid4

import pytest

from workroom.settings import Settings, home


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path))
    return Settings(workspace=uuid4(), sales=uuid4(), procurement=uuid4(),
                    token="knuten_test-only", model_key="model_test-only")


def test_private_settings(settings):
    settings.save()
    assert Settings.load() == settings
    assert "test-only" not in repr(settings)
    assert (home() / "connections.json").stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        settings.save()


def memory_api(monkeypatch, records, change=None):
    import httpx

    def get(self, url, params):
        assert url == "knowledge" and params["status"] == "active" and params["knowledge_type"] == "decision"
        assert self.headers["Authorization"].startswith("Bearer knuten_")
        page, limit = params["page"], params["limit"]
        assert 1 <= limit <= 200 and 1 <= page <= 5
        result = {"success": True, "data": records[(page - 1) * limit:page * limit],
                  "pagination": dict(page=page, limit=limit, total=len(records), pages=-(-len(records) // limit))}
        if change:
            change(result)
        return httpx.Response(200, request=httpx.Request("GET", "http://localhost"), json=result)
    monkeypatch.setattr(httpx.Client, "get", get)


@pytest.mark.parametrize("change", [{"visibility": "public"}, {"workspace_id": "other"}, {"id": "unknown"},
                                     {"name": "spoof\nchannel"}, {"name": 42}])
def test_receipt_requires_a_verified_private_destination(settings, monkeypatch, change):
    import httpx
    from workroom.knuten import private_channel

    target = dict(id=str(settings.sales), workspace_id=str(settings.workspace), visibility="private", name="Sales")
    monkeypatch.setattr(httpx.Client, "get", lambda *_: httpx.Response(
        200, request=httpx.Request("GET", "http://localhost"), json={"data": target | change}))
    with pytest.raises(ValueError):
        private_channel(settings, "sales")


def test_memory_is_scoped_to_channel_and_workspace(settings, monkeypatch):
    from workroom.knuten import memories
    item = dict(workspace_id=str(settings.workspace), source_channel_id=str(settings.sales),
                status="active", knowledge_type="decision", generated_by="human", title="Audience", summary="Dev tools")
    records = [dict(item, id=str(i), generated_by="kt") for i in range(197)]
    records.extend([dict(item, id="1a", workspace_id=str(uuid4())),
                    dict(item, id="2a", source_channel_id=str(settings.procurement)),
                    dict(item, id="3a", status="archived"), dict(item, id="4a", knowledge_type="risk")])
    full = "x" * 501 + " Use case reference K-218."
    records.extend([dict(item, id="first", summary=full), dict(item, id="second", summary=None)])
    memory_api(monkeypatch, records)
    assert memories(settings, "sales") == [{"id": "first", "title": "Audience", "summary": full},
                                           {"id": "second", "title": "Audience", "summary": ""}]


@pytest.mark.parametrize("change", [
    lambda r: r.pop("pagination"),
    lambda r: r["pagination"].update(total=2),
    lambda r: r["pagination"].update(page=2),
    lambda r: r["pagination"].update(pages=2),
    lambda r: r["pagination"].update(total=1001, pages=6),
    lambda r: r["data"][0].update(contested_at="2026-12-01"),
    lambda r: r["data"][0].update(summary=42),
    lambda r: r["data"][0].pop("status"),
    lambda r: r["data"][0].update(title=" "),
])
def test_memory_rejects_partial_or_invalid_decisions(settings, monkeypatch, change):
    from workroom.knuten import memories
    record = dict(id="a", workspace_id=str(settings.workspace), source_channel_id=str(settings.sales),
                  generated_by="human", status="active", knowledge_type="decision", title="Audience")
    memory_api(monkeypatch, [record], change)
    with pytest.raises(ValueError, match="Knuten"):
        memories(settings, "sales")


def test_automatic_decisions_are_complete_or_blocked(settings, monkeypatch):
    from workroom.knuten import memories
    records = []
    memory_api(monkeypatch, records)
    assert memories(settings, "procurement") == []
    for i in range(11):
        records.append(dict(id=str(i), workspace_id=str(settings.workspace), source_channel_id=str(settings.procurement),
                            status="active", knowledge_type="decision", generated_by="human", title="Sourcing"))
    assert len(memories(settings, "procurement")) == 11
    records.append(records[0])
    with pytest.raises(ValueError, match="Knuten"):
        memories(settings, "procurement")
    records.pop()
    records[0]["summary"] = "x" * 6001
    with pytest.raises(ValueError, match="Knuten"):
        memories(settings, "procurement")
    for row in records:
        row["summary"] = "x" * 1000
    with pytest.raises(ValueError, match="Knuten"):
        memories(settings, "procurement")
    # An oversized channel can still be browsed for manual selection in General.
    general = settings.model_copy(update={"general": uuid4()})
    for row in records:
        row["source_channel_id"] = str(general.general)
    assert len(memories(general, "general")) == 11


def test_setup_never_replaces_live_connections(settings, tmp_path):
    from workroom.setup import provision
    settings.save()
    key = tmp_path / "key"
    key.write_text("local")
    with pytest.raises(FileExistsError):
        provision(key)
    assert Settings.load() == settings


def test_model_rejects_truncated_drafts(monkeypatch, settings):
    import httpx
    from workroom.model import generate

    def post(url, **kwargs):
        assert url.startswith("http://127.0.0.1:18081/")
        assert kwargs["trust_env"] is False
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]})
    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ValueError, match="incomplete"):
        generate(settings, "Find risks", {"amount": 42})


def test_memory_never_falls_back_to_another_channel(settings):
    from workroom.knuten import channel_id
    for field in ("general", "token", "workspace"):
        with pytest.raises(ValueError):
            channel_id(settings, field)


def test_renew_requires_current_workspace_membership(settings, monkeypatch):
    from workroom.renew import renew
    import httpx
    settings.save()
    (home() / "knuten-login.txt").write_text("operator\ntest")
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **kw: httpx.Response(
        200, request=httpx.Request("POST", "http://localhost"), json={"data": {"access_token": "mock"}}))
    monkeypatch.setattr(httpx.Client, "get", lambda *a, **kw: httpx.Response(
        200, request=httpx.Request("GET", "http://localhost"), json={"data": []}))
    with pytest.raises(ValueError, match="channels"):
        renew()
    assert Settings.load() == settings
