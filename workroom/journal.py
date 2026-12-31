"""Durable local workflow records. Never share an account with public demo data."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, root):
        self.path = root / "workroom.db"
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, channel TEXT NOT NULL, brief TEXT NOT NULL,
              created TEXT NOT NULL, status TEXT NOT NULL, inputs TEXT NOT NULL,
              outcome TEXT, parent TEXT, decision TEXT);
            CREATE TABLE IF NOT EXISTS steps (
              seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
              created TEXT NOT NULL, actor TEXT NOT NULL, message TEXT NOT NULL, detail TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS thread ON steps(job, seq);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def create(self, channel, brief, inputs, parent=None):
        key = uuid4().hex
        with self.db() as db:
            db.execute("INSERT INTO jobs(id,channel,brief,created,status,inputs,parent) VALUES(?,?,?,?,'queued',?,?)",
                       (key, channel, brief, now(), json.dumps(inputs), parent))
        return key

    def jobs(self):
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,channel,brief,status,created,parent FROM jobs ORDER BY created DESC LIMIT 200")]

    def read(self, key):
        with self.db() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            job = dict(row)
            for name in ("inputs", "outcome", "decision"):
                if job[name] is not None:
                    job[name] = json.loads(job[name])
            job["steps"] = [dict(r) | {"detail": json.loads(r["detail"])} for r in
                            db.execute("SELECT * FROM steps WHERE job=? ORDER BY seq", (key,))]
        return job
