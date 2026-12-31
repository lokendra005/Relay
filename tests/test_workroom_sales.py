import pytest
from workroom import github


@pytest.mark.parametrize("invalid", ["a/b", "../other", "o?token=foo", "-", "x"*40])
def test_invalid_organization(invalid):
    with pytest.raises(ValueError):
        github.organization(invalid)


def test_handle_conflict(monkeypatch):
    monkeypatch.setattr(github, "get", lambda path: {"login": "other"})
    with pytest.raises(ValueError, match="identity"):
        github.organization("valid-org")
