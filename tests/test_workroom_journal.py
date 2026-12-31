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
