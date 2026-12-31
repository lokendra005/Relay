import pytest

from workroom.journal import Journal


def test_reload_and_lookup(tmp_path):
    j = Journal(tmp_path)
    key = j.create("sales", "Find prospects", {"target": "supabase"})
    reopened = Journal(tmp_path)
    assert reopened.jobs()[0]["id"] == key
    assert reopened.read(key)["inputs"]["target"] == "supabase"
    with pytest.raises(KeyError):
        reopened.read("unknown")


def test_one_worker_and_immutable_history(tmp_path):
    j = Journal(tmp_path)
    key = j.create("sales", "Research", {})
    assert j.start(key) and not j.start(key)
    j.record(key, "Scout", "Found", {"org": "A"})
    assert j.finish(key, "review", {"count": 1})
    assert not j.finish(key, "failed", {})
    with pytest.raises(InterruptedError):
        j.record(key, "Scout", "late")
    with pytest.raises(ValueError):
        j.finish(key, "approved", {})
    assert j.read(key)["steps"][0]["detail"]["org"] == "A"


def test_stopping_and_restart_do_not_replay_work(tmp_path):
    j = Journal(tmp_path)
    a, b, c = [j.create("sales", "Find leads", {}) for _ in range(3)]
    assert j.start(a) and j.cancel(a)
    assert not j.finish(a, "review", {})
    assert j.start(b)
    j.recover()
    assert [j.read(i)["status"] for i in (a, b, c)] == ["cancelled", "failed", "failed"]


@pytest.mark.parametrize("status", ["review", "failed", "blocked"])
def test_human_decision_applies_to_one_reviewable_draft(tmp_path, status):
    j = Journal(tmp_path)
    key = j.create("sales", "Find leads", {})
    j.start(key)
    j.finish(key, status, {"draft": "version one"})
    assert j.decide(key, True, "Jo", "Read it") == (status == "review")
    assert not j.decide(key, False, "Kay", "stale")
    if status == "review":
        assert j.read(key)["decision"]["reviewer"] == "Jo"
