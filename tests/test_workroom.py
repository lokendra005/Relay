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
