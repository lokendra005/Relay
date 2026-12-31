from workroom import engine
from workroom.journal import Journal


def test_missing_credentials_fail_visibly(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path))
    j = Journal(tmp_path)
    e = engine.Engine(j)
    key = e.submit(engine.Sales(channel="sales", brief="Find leads", topic="devtools"))
    e.pool.shutdown()
    assert j.read(key)["status"] == "failed"
    assert j.read(key)["outcome"]["reason"] == "FileNotFoundError"
