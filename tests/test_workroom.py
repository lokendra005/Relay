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


def test_memory_is_scoped_to_channel_and_workspace(settings, monkeypatch):
    import httpx
    from workroom.knuten import memories

    def get(self, url, params):
        assert params["channel_id"] == str(settings.sales)
        assert params["status"] == "active"
        assert self.headers["Authorization"].startswith("Bearer knuten_")
        return httpx.Response(200, request=httpx.Request("GET", "http://localhost"), json={"data": [
            {"workspace_id": str(uuid4())},
            {"workspace_id": str(settings.workspace), "source_channel_id": str(settings.sales), "generated_by": "kt"},
            {"workspace_id": str(settings.workspace), "source_channel_id": str(settings.sales),
             "generated_by": "human", "title": "Audience", "id": "a", "summary": "Dev tools"},
        ]})
    monkeypatch.setattr(httpx.Client, "get", get)
    assert memories(settings, "sales") == [{"id": "a", "title": "Audience", "summary": "Dev tools"}]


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
