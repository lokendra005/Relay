"""Durable local workflow records. Never share an account with public demo data."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class AtCapacity(Exception):
    pass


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
            CREATE TABLE IF NOT EXISTS discussions (
              job TEXT PRIMARY KEY REFERENCES jobs(id), message TEXT);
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
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= 12:
                raise AtCapacity("Twelve runs are active. Stop a run or wait for a slot.")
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
            delivery = db.execute("SELECT message FROM discussions WHERE job=?", (key,)).fetchone()
            if delivery:
                job["discussion"] = delivery[0] or "unconfirmed"
            for name in ("inputs", "outcome", "decision"):
                if job[name] is not None:
                    job[name] = json.loads(job[name])
            job["steps"] = [dict(r) | {"detail": json.loads(r["detail"])} for r in
                            db.execute("SELECT * FROM steps WHERE job=? ORDER BY seq", (key,))]
        return job

    def start(self, key):
        with self.db() as db:
            return db.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'",
                              (key,)).rowcount == 1

    def record(self, key, actor, message, detail=None):
        with self.db() as db:
            saved = db.execute("""INSERT INTO steps(job,created,actor,message,detail)
                SELECT id,?,?,?,? FROM jobs WHERE id=? AND status='running'""",
                               (now(), actor, message, json.dumps(detail), key))
            if saved.rowcount != 1:
                raise InterruptedError("This run is no longer active.")

    def finish(self, key, state, result):
        if state not in ("review", "blocked", "failed"):
            raise ValueError("Invalid agent outcome.")
        with self.db() as db:
            return db.execute("UPDATE jobs SET status=?, outcome=? WHERE id=? AND status='running'",
                              (state, json.dumps(result), key)).rowcount == 1

    def cancel(self, key):
        with self.db() as db:
            return db.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status IN ('running','queued')",
                              (key,)).rowcount == 1

    def recover(self):
        """Call once on startup of the single-process desktop app."""
        with self.db() as db:
            db.execute("""UPDATE jobs SET status='failed', outcome=?
                          WHERE status IN ('running','queued')""",
                       (json.dumps({"error": "Relay stopped during this run. Start a new run to retry."}),))

    def decide(self, key, approve, reviewer, note):
        reviewer = reviewer.strip()
        if not reviewer or not isinstance(approve, bool):
            raise ValueError("Name the reviewer and choose a decision.")
        state = "approved" if approve else "rejected"
        receipt = json.dumps(dict(reviewer=reviewer, note=note.strip(), at=now(), state=state))
        with self.db() as db:
            return db.execute("UPDATE jobs SET status=?,decision=? WHERE id=? AND status='review'",
                              (state, receipt, key)).rowcount == 1

    def revise(self, parent, request):
        previous = self.read(parent)
        if previous["channel"] != request.channel or previous["status"] in ("queued", "running"):
            raise ValueError("Finish this run before revising it in the same channel.")
        return self.create(request.channel, request.brief, request.model_dump(), parent)

    def claim_discussion(self, key):
        with self.db() as db:
            return db.execute("INSERT OR IGNORE INTO discussions(job) VALUES(?)", (key,)).rowcount == 1

    def confirm_discussion(self, key, message):
        with self.db() as db:
            db.execute("UPDATE discussions SET message=? WHERE job=?", (message, key))
