"""Durable local workflow records. Never share an account with public demo data."""
import json
import sqlite3
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


def _claim_cutoff():
    return (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()


def action_record(row, cutoff=None):
    result = dict(row)
    result.update(json.loads(result.pop("payload")))
    if result["receipt"]:
        result["receipt"] = json.loads(result["receipt"])
    if result["status"] == "executing" and result["approved_at"] < (cutoff or _claim_cutoff()):
        result.update(status="uncertain", error="Check the destination before taking further action.")
    return result


def action_history(db, key, workspace):
    cutoff = _claim_cutoff()
    return [action_record(row, cutoff) for row in db.execute(
        "SELECT * FROM actions WHERE job=? AND workspace=? ORDER BY created DESC", (key, workspace))]


class AtCapacity(Exception):
    pass


class Journal:
    def __init__(self, root):
        self.path = root / "workroom.db"
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS task_starts (
              id TEXT PRIMARY KEY, channel TEXT, source TEXT, subject TEXT, task TEXT, created TEXT, session TEXT);
            CREATE TABLE IF NOT EXISTS partial_key_cleanup (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS partial_key_records (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS pending_turns (
              channel TEXT, source TEXT, session TEXT, turn TEXT, subject TEXT, project TEXT, pid INTEGER, path TEXT,
              PRIMARY KEY(channel,source,session));
            CREATE TABLE IF NOT EXISTS cursor_sessions (
              channel TEXT, session TEXT, position INTEGER, updated INTEGER,
              PRIMARY KEY(channel, session));
            CREATE TABLE IF NOT EXISTS active_cases (
              channel TEXT, client TEXT, session TEXT, subject TEXT, updated INTEGER,
              PRIMARY KEY(channel,client,session));
            CREATE TABLE IF NOT EXISTS auto_memory (channel TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS handoffs (
              id TEXT PRIMARY KEY, channel TEXT NOT NULL, source TEXT NOT NULL, created TEXT NOT NULL,
              title TEXT NOT NULL, summary TEXT NOT NULL, state TEXT NOT NULL, decision_id TEXT, reviewer TEXT);
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, channel TEXT NOT NULL, brief TEXT NOT NULL,
              created TEXT NOT NULL, status TEXT NOT NULL, inputs TEXT NOT NULL,
              outcome TEXT, parent TEXT, decision TEXT);
            CREATE TABLE IF NOT EXISTS steps (
              seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
              created TEXT NOT NULL, actor TEXT NOT NULL, message TEXT NOT NULL, detail TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS discussions (
              job TEXT PRIMARY KEY REFERENCES jobs(id), message TEXT);
            CREATE TABLE IF NOT EXISTS actions (
              id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
              workspace TEXT NOT NULL, creator TEXT NOT NULL, payload TEXT NOT NULL,
              digest TEXT NOT NULL UNIQUE, status TEXT NOT NULL, created TEXT NOT NULL,
              approved_by TEXT, approved_at TEXT, receipt TEXT, error TEXT);
            CREATE INDEX IF NOT EXISTS actions_by_job ON actions(job, workspace);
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

    def jobs(self, workspace=None, *, channel=None, approved_only=False):
        # Aggregate only the visible runs. Never load message bodies into the monitor.
        with self.db() as db:
            rows = db.execute("""
                WITH recent AS (
                    SELECT id,channel,brief,status,created,parent FROM jobs
                    WHERE (:channel IS NULL OR channel=:channel)
                      AND (:approved_only=0 OR status='approved')
                    ORDER BY created DESC LIMIT 200
                )
                SELECT recent.*,
                    CASE WHEN a.status='executing' AND a.approved_at < :cutoff THEN 'uncertain'
                         ELSE a.status END AS delivery_status, count(a.id) AS total
                FROM recent LEFT JOIN actions a ON a.job=recent.id AND a.workspace=:workspace
                GROUP BY recent.id, delivery_status ORDER BY recent.created DESC
            """, dict(channel=channel, approved_only=approved_only, cutoff=_claim_cutoff(), workspace=workspace))
            jobs = {}
            for row in rows:
                item = dict(row)
                state, total = item.pop("delivery_status"), item.pop("total")
                job = jobs.setdefault(item["id"], item | {"delivery": {}})
                if total:
                    job["delivery"][state] = total
            return list(jobs.values())

    def read(self, key, *, action_workspace=None):
        with self.db() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            job = dict(row)
            if action_workspace is not None:
                job["actions"] = action_history(db, key, action_workspace)
                job["delivery"] = dict(Counter(a["status"] for a in job["actions"]))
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
            row = db.execute("""UPDATE jobs SET status=?, outcome=? WHERE id=? AND status='running'
                                RETURNING channel,brief""", (state, json.dumps(result), key)).fetchone()
            if row and state == "review" and result.get("summary"):
                from .automatic import capture
                capture(db, row["channel"], "KaryaTrail", result["summary"], job=key, brief=row["brief"])
            return row is not None

    def cancel(self, key):
        with self.db() as db:
            return db.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status IN ('running','queued')",
                              (key,)).rowcount == 1

    def recover(self):
        """Call once on startup of the single-process desktop app."""
        with self.db() as db:
            from .automatic import interrupted, topic
            rows = db.execute("""UPDATE jobs SET status='failed', outcome=?
                          WHERE status IN ('running','queued') RETURNING id,channel,brief""",
                       (json.dumps({"error": "KaryaTrail stopped during this run. Review saved steps before retrying."}),))
            for row in rows.fetchall():
                steps = db.execute("SELECT detail FROM steps WHERE job=? ORDER BY seq", (row["id"],))
                answers = [item["answer"] for detail, in steps if isinstance(item := json.loads(detail), dict)
                           and item.get("state") == "done" and isinstance(item.get("answer"), str)]
                interrupted(db, row["channel"], "KaryaTrail", topic(row["brief"]), "\n".join(answers))

    def decide(self, key, approve, reviewer, note):
        reviewer = reviewer.strip()
        if not reviewer or not isinstance(approve, bool):
            raise ValueError("Name the reviewer and choose a decision.")
        state = "approved" if approve else "rejected"
        receipt = json.dumps(dict(reviewer=reviewer, note=note.strip(), at=now(), state=state))
        with self.db() as db:
            saved = db.execute("UPDATE jobs SET status=?,decision=? WHERE id=? AND status='review'",
                               (state, receipt, key)).rowcount == 1
            if saved and not approve:
                db.execute("UPDATE handoffs SET state='withdrawn' WHERE id=? AND source='KaryaTrail'", (key,))
            return saved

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
