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


def test_writer_uses_research_and_knuten_policy(monkeypatch):
    from workroom.sales import draft
    seen = []

    def model(settings, prompt, data, *args):
        seen.append(data)
        return "research" if len(seen) == 1 else "How do you onboard customers?"
    monkeypatch.setattr("workroom.model.generate", model)
    result = draft(None, "Intro", {"name": "Ada"}, [dict(id="private", title="Voice", summary="Stay concise.")])
    assert seen[1]["analyst_note"] == result["research"]
    assert seen[1]["team_context"] == [dict(title="Voice", summary="Stay concise.")]


def test_placeholder_is_not_a_finished_draft(monkeypatch):
    from workroom.sales import draft
    monkeypatch.setattr("workroom.model.generate", lambda *args: "Hello [Your name]?")
    with pytest.raises(ValueError, match="format"):
        draft(None, "Our product", {}, [])


def test_empty_campaign_is_blocked(monkeypatch):
    from workroom import sales
    monkeypatch.setattr(sales, "research", lambda *args: ([], ["missing"]))
    state, result = sales.run(None, None, [], lambda *args: None)
    assert state == "blocked"
    assert result == {"drafts": [], "skipped": ["missing"]}


def test_named_accounts_survive_queue_roundtrip():
    from workroom.engine import Sales, inputs
    request = Sales(channel="sales", brief="Approach teams", accounts=["supabase"])
    assert inputs.validate_python(request.model_dump()) == request


def test_repository_research_is_read_only_and_skips_pull_requests(monkeypatch):
    def get(path, **params):
        if path == "repos/company/code":
            return dict(private=False, full_name="company/code", description=None, language="Go", pushed_at="today")
        assert path == "repos/company/code/issues"
        return [dict(number=3, title="Defect"), dict(number=4, title="Patch", pull_request={})]
    monkeypatch.setattr(github, "get", get)
    assert github.repository("company/code")["issues"] == [{"number": 3, "title": "Defect"}]
    with pytest.raises(ValueError):
        github.repository("x/../../private")


def test_intro_does_not_establish_a_customer_relationship(monkeypatch):
    from workroom.sales import draft
    bad = "How does your team use Beacon today?"
    answers = iter(["Research", bad, "How does your team review drafts?", "Research", bad, bad])
    monkeypatch.setattr("workroom.model.generate", lambda *args: next(answers))
    args = (None, "We are building Beacon for editors.", {"name": "Ada"}, [])
    assert draft(*args)["draft"].endswith("How does your team review drafts?")
    with pytest.raises(ValueError, match="relationship"):
        draft(*args)


def test_retry_preserves_policy_without_turning_a_list_of_brands_into_placeholders(monkeypatch):
    from workroom.sales import draft
    calls = []
    def generate(settings, prompt, data, *args):
        calls.append(data)
        return ["Research", "What tools do you integrate with Gmail?", "How do you review work?"][len(calls) - 1]
    monkeypatch.setattr("workroom.model.generate", generate)
    brief = "We review work before sharing with GitHub, Gmail, and Slack."
    context = [dict(title="Policy", summary="Do not suggest a relationship.")]
    result = draft(None, brief, {"name":"Example"}, context)
    assert calls[2]["goal"] == "We review work before sharing with software."
    assert calls[2]["team_context"] == context and brief in result["draft"]
