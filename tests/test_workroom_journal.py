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
