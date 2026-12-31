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


def test_discover_companies_once(monkeypatch):
    def search(path, **params):
        assert params["q"].startswith("topic:devops ")
        return {"items": [{"owner": {"type": kind, "login": name}, "full_name": name+"/repo"}
                          for kind, name in [("User", "A"), ("Organization", "B"),
                                             ("Organization", "b"), ("Organization", "C")]]}
    monkeypatch.setattr(github, "get", search)
    assert github.discover("devops") == {"b": "B/repo", "c": "C/repo"}


def test_one_sales_source():
    from workroom.requests import Sales
    fields = dict(channel="sales", brief="Reach data teams")
    assert Sales(**fields, accounts=["a", "A", "b"]).accounts == ["a", "b"]
    for inputs in ({}, {"topic": "ai", "accounts": ["a"]}, {"topic": "ai", "limit": 30}):
        with pytest.raises(ValueError):
            Sales(**fields, **inputs)


def test_missing_profile_does_not_hide_good_account(monkeypatch):
    from workroom.requests import Sales
    from workroom.sales import research

    def org(handle):
        if handle == "missing":
            raise ValueError()
        return {"name": handle}
    monkeypatch.setattr(github, "organization", org)
    req = Sales(channel="sales", brief="Find sales leads", accounts=["good", "missing"])
    assert research(req, lambda *a: None) == ([{"name": "good"}], ["missing"])
