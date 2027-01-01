"""Invitation-only operator accounts and tenant membership for the workroom."""
import hashlib
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import BoundedSemaphore
from time import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, field_validator

COOKIE = "relay_session"
LIFETIME = 8 * 60 * 60
IDLE = 30 * 60
HASH_SLOTS = BoundedSemaphore(2)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def verifier(password: SecretStr, salt: bytes) -> bytes:
    # Bound simultaneous work since each scrypt operation reserves 128 MiB.
    with HASH_SLOTS:
        return hashlib.scrypt(password.get_secret_value().encode(), salt=salt,
                              n=2**17, r=8, p=1, maxmem=192 * 1024**2, dklen=32)


@dataclass(frozen=True)
class Principal:
    user_id: str
    email: str
    name: str
    workspace: str
    role: str


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def normalize(cls, email):
        email = email.strip().lower()
        if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
            raise ValueError("Enter an email address.")
        return email


class Login(Address):
    password: SecretStr = Field(min_length=1, max_length=256)


class Named(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def clean(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("Enter a display name.")
        return value.strip()


class Join(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=128)


def strong(value: SecretStr):
    raw = value.get_secret_value()
    if not 15 <= len(raw) <= 256 or not raw.strip():
        raise ValueError("Use 15 to 256 characters.")
    return value


NewPassword = Annotated[SecretStr, AfterValidator(strong)]


class Registration(Address, Join, Named):
    password: NewPassword


class ChangePassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: NewPassword


def replace_password(db, user, salt, replacement):
    """Only commit if the password is still the one checked before hashing."""
    updated = db.execute("UPDATE users SET salt=?, verifier=? WHERE id=? AND salt=?",
                         (salt, replacement, user["id"], user["salt"]))
    if updated.rowcount != 1:
        return False
    db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
    db.execute("DELETE FROM attempts WHERE bucket=?", (digest("account." + user["email"]),))
    return True


class Switch(BaseModel):
    workspace: str = Field(min_length=1, max_length=32)


class Revoke(BaseModel):
    user_id: str = Field(min_length=1, max_length=32)


class AccountRoute(APIRoute):
    """Keep passwords and invite codes out of validation errors."""
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redacted(request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "Check your account details and try again.") from None

        return redacted


class Identity:
    def __init__(self, root: Path):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "identity.db"
        self.path.touch(mode=0o600, exist_ok=True)
        self.setup = root / "owner-setup.txt"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                  id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                  salt BLOB NOT NULL, verifier BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS project_links (
                  folder TEXT PRIMARY KEY, stamp TEXT NOT NULL, workspace TEXT UNIQUE REFERENCES workspaces);
                CREATE TABLE IF NOT EXISTS disconnected_projects (
                  workspace TEXT PRIMARY KEY REFERENCES workspaces);
                CREATE TABLE IF NOT EXISTS project_clients (
                  workspace TEXT REFERENCES workspaces, client TEXT, seen TEXT, PRIMARY KEY(workspace,client));
                CREATE TABLE IF NOT EXISTS membership (
                  workspace TEXT REFERENCES workspaces, user_id TEXT REFERENCES users,
                  role TEXT NOT NULL CHECK(role IN ('owner','member')), PRIMARY KEY(workspace,user_id));
                CREATE TABLE IF NOT EXISTS sessions (
                  key BLOB PRIMARY KEY, workspace TEXT NOT NULL, user_id TEXT NOT NULL,
                  expires INTEGER NOT NULL, seen INTEGER NOT NULL,
                  FOREIGN KEY(workspace,user_id) REFERENCES membership ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS invites (
                  key BLOB PRIMARY KEY, workspace TEXT NOT NULL REFERENCES workspaces,
                  email TEXT NOT NULL, expires INTEGER NOT NULL, UNIQUE(workspace,email));
                CREATE TABLE IF NOT EXISTS attempts (
                  bucket BLOB PRIMARY KEY, hits INTEGER NOT NULL, until INTEGER NOT NULL);
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone() and not self.setup.exists():
                with os.fdopen(os.open(self.setup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                    print(secrets.token_urlsafe(32), file=f)
        self.router = APIRouter(prefix="/api/account", route_class=AccountRoute)
        self._mount()

    @contextmanager
    def db(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def _limit(self, request, email=""):
        now = int(time())
        checks = [("ip." + (request.client.host if request.client else "unknown"), 60, 60)]
        if email:
            checks.append(("account." + email, 8, 600))
        with self.db(write=True) as db:
            db.execute("DELETE FROM attempts WHERE until<=?", (now,))
            for key, limit, seconds in checks:
                bucket = digest(key)
                row = db.execute("SELECT * FROM attempts WHERE bucket=?", (bucket,)).fetchone()
                if row and row["hits"] >= limit:
                    raise HTTPException(429, "Please wait before trying again.",
                                        headers={"Retry-After": str(row["until"] - now)})
                db.execute("""INSERT INTO attempts VALUES (?,1,?)
                              ON CONFLICT(bucket) DO UPDATE SET hits=hits+1""", (bucket, now + seconds))

    @staticmethod
    def _actor(db, request, owner=False):
        key = digest(request.cookies.get(COOKIE, ""))
        now = int(time())
        row = db.execute("""SELECT s.user_id,u.email,u.name,s.workspace,m.role,s.seen
                            FROM sessions s JOIN users u ON u.id=s.user_id
                            JOIN membership m ON m.user_id=s.user_id AND m.workspace=s.workspace
                            WHERE s.key=? AND s.expires>? AND s.seen>?""",
                         (key, now, now - IDLE)).fetchone()
        if not row:
            raise HTTPException(401, "Sign in to continue.")
        if owner and row["role"] != "owner":
            raise HTTPException(403, "Only the workspace owner can do this.")
        if request.headers.get("X-Workspace", row["workspace"]) != row["workspace"]:
            raise HTTPException(409, "Your workspace changed. Refresh this page.")
        if row["seen"] < now - 60 and request.headers.get("X-Workspace-Passive") != "1":
            db.execute("UPDATE sessions SET seen=? WHERE key=?", (now, key))
        return Principal(row["user_id"], row["email"], row["name"], row["workspace"], row["role"])

    def current(self, request: Request):
        with self.db() as db:
            return self._actor(db, request)

    @staticmethod
    def _profile(db, actor):
        rows = db.execute("""SELECT w.id,w.name,m.role FROM workspaces w
                             JOIN membership m ON w.id=m.workspace WHERE m.user_id=?
                             ORDER BY w.rowid""", (actor.user_id,))
        return asdict(actor) | {"workspaces": [dict(row) for row in rows]}

    def _session(self, db, request, response, user_id, workspace=None):
        row = db.execute("""SELECT m.user_id,u.email,u.name,m.workspace,m.role FROM membership m
                            JOIN users u ON u.id=m.user_id WHERE u.id=? AND (? IS NULL OR m.workspace=?)
                            ORDER BY m.rowid LIMIT 1""", (user_id, workspace, workspace)).fetchone()
        if not row:
            raise HTTPException(403, "No access to this workspace.")
        actor = Principal(**row)
        now = int(time())
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE key=? OR expires<=? OR seen<=?",
                   (digest(request.cookies.get(COOKIE, "")), now, now - IDLE))
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,?)",
                   (digest(token), actor.workspace, user_id, now + LIFETIME, now))
        response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
        return self._profile(db, actor)

    def _mount(self):
        api = self.router

        @api.get("/me")
        def me(request: Request):
            with self.db() as db:
                actor = self._actor(db, request)
                session = db.execute("SELECT min(expires, seen + ?) - ? AS remaining FROM sessions WHERE key=?",
                                     (IDLE, int(time()), digest(request.cookies[COOKIE]))).fetchone()
                if not session or session["remaining"] <= 0:
                    raise HTTPException(401, "Sign in to continue.")
                return self._profile(db, actor) | {"session_seconds": session["remaining"]}

        @api.post("/login")
        def login(request: Request, response: Response, body: Login):
            self._limit(request, body.email)
            with self.db() as db:
                user = db.execute("SELECT * FROM users WHERE email=?", (body.email,)).fetchone()
            candidate = verifier(body.password, user["salt"] if user else bytes(16))
            if not user or not secrets.compare_digest(candidate, user["verifier"]):
                raise HTTPException(401, "Invalid email or password.")
            with self.db(write=True) as db:
                # A reset may have revoked all sessions while scrypt was running.
                if not db.execute("SELECT 1 FROM users WHERE id=? AND salt=?", (user["id"], user["salt"])).fetchone():
                    raise HTTPException(401, "Invalid email or password.")
                db.execute("DELETE FROM attempts WHERE bucket=?", (digest("account." + body.email),))
                return self._session(db, request, response, user["id"])

        @api.post("/password")
        def password(request: Request, response: Response, body: ChangePassword):
            actor = self.current(request)
            self._limit(request, actor.email)
            with self.db() as db:
                user = db.execute("SELECT * FROM users WHERE id=?", (actor.user_id,)).fetchone()
            if not secrets.compare_digest(verifier(body.current_password, user["salt"]), user["verifier"]):
                raise HTTPException(403, "Check your current password.")
            if body.current_password == body.new_password:
                raise HTTPException(422, "Choose a different password.")
            salt = os.urandom(16)
            replacement = verifier(body.new_password, salt)
            with self.db(write=True) as db:
                self._actor(db, request)
                if not replace_password(db, user, salt, replacement):
                    raise HTTPException(409, "Your password changed. Sign in again.")
                return self._session(db, request, response, actor.user_id, actor.workspace)

        @api.post("/logout")
        def logout(request: Request, response: Response):
            with self.db() as db:
                db.execute("DELETE FROM sessions WHERE key=?", (digest(request.cookies.get(COOKIE, "")),))
            response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=request.url.scheme == "https")
            return {"ok": True}

        @api.post("/invite")
        def invite(request: Request, body: Address):
            with self.db(write=True) as db:
                actor = self._actor(db, request, owner=True)
                if db.execute("""SELECT 1 FROM users u JOIN membership m ON m.user_id=u.id
                                 WHERE m.workspace=? AND u.email=?""", (actor.workspace, body.email)).fetchone():
                    raise HTTPException(409, "Already a member.")
                code, expires = secrets.token_urlsafe(32), int(time()) + 86400
                db.execute("DELETE FROM invites WHERE expires<=?", (int(time()),))
                db.execute("INSERT OR REPLACE INTO invites VALUES(?,?,?,?)",
                           (digest(code), actor.workspace, body.email, expires))
                return {"code": code, "email": body.email, "expires": expires}

        @api.post("/join")
        def join(request: Request, response: Response, body: Registration | Join):
            creating = isinstance(body, Registration)
            self._limit(request, body.email if creating else "")
            with self.db(write=True) as db:
                actor = None if creating else self._actor(db, request)
                email = body.email if creating else actor.email
                code = digest(body.code.strip())
                first = not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
                if first:
                    expected = self.setup.read_text().strip() if self.setup.is_file() else ""
                    if len(expected) != 43 or not secrets.compare_digest(code, digest(expected)):
                        raise HTTPException(403, "Invalid or expired invitation.")
                    workspace = "personal"
                    db.execute("INSERT INTO workspaces VALUES(?,?)", (workspace, "Personal"))
                else:
                    row = db.execute("SELECT workspace FROM invites WHERE key=? AND email=? AND expires>?",
                                     (code, email, int(time()))).fetchone()
                    if not row:
                        raise HTTPException(403, "Invalid or expired invitation.")
                    workspace = row["workspace"]
                    db.execute("DELETE FROM invites WHERE key=?", (code,))
                if creating:
                    account = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
                    if account:
                        uid = account["id"]
                        if db.execute("SELECT 1 FROM membership WHERE user_id=?", (uid,)).fetchone():
                            raise HTTPException(409, "Sign in before accepting this invitation.")
                        # Rejoin after removal from the last workspace requires the original password.
                        if not secrets.compare_digest(verifier(body.password, account["salt"]), account["verifier"]):
                            raise HTTPException(401, "Use your existing password to rejoin.")
                    else:
                        uid, salt = uuid4().hex, os.urandom(16)
                        db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                                   (uid, email, body.name, salt, verifier(body.password, salt)))
                else:
                    uid = actor.user_id
                db.execute("INSERT INTO membership VALUES(?,?,?)", (workspace, uid, "owner" if first else "member"))
                profile = self._session(db, request, response, uid, workspace)
            if first:
                self.setup.unlink(missing_ok=True)
            return profile

        @api.get("/projects")
        def projects(request: Request):
            from .projects import connected
            with self.db() as db:
                return connected(db, self._actor(db, request).user_id)

        @api.post("/projects/disconnect")
        def disconnect(request: Request, body: Switch):
            from .projects import forget_sessions, owner
            with self.db(write=True) as db:
                actor = self._actor(db, request)
                if actor.user_id != owner(db):
                    raise HTTPException(403, "Only the desktop owner can disconnect a project.")
                if db.execute("""INSERT OR IGNORE INTO disconnected_projects
                              SELECT workspace FROM project_links WHERE workspace=?""", (body.workspace,)).rowcount:
                    forget_sessions(self.path.parent, body.workspace)
                return {"disconnected": True}

        @api.post("/workspaces")
        def create(request: Request, response: Response, body: Named):
            with self.db(write=True) as db:
                actor = self._actor(db, request)
                workspace = uuid4().hex
                db.execute("INSERT INTO workspaces VALUES(?,?)", (workspace, body.name))
                db.execute("INSERT INTO membership VALUES(?,?,'owner')", (workspace, actor.user_id))
                return self._session(db, request, response, actor.user_id, workspace)

        @api.post("/switch")
        def switch(request: Request, response: Response, body: Switch):
            with self.db(write=True) as db:
                actor = self._actor(db, request)
                return self._session(db, request, response, actor.user_id, body.workspace)

        @api.get("/members")
        def members(request: Request):
            with self.db() as db:
                actor = self._actor(db, request, owner=True)
                rows = db.execute("""SELECT m.user_id,u.email,u.name,m.role FROM membership m
                                     JOIN users u ON u.id=m.user_id WHERE m.workspace=? ORDER BY u.name""",
                                  (actor.workspace,))
                return [dict(row) for row in rows]

        @api.post("/revoke")
        def revoke(request: Request, body: Revoke):
            with self.db(write=True) as db:
                actor = self._actor(db, request, owner=True)
                if db.execute("DELETE FROM membership WHERE workspace=? AND user_id=? AND role='member'",
                              (actor.workspace, body.user_id)).rowcount != 1:
                    raise HTTPException(404, "Member not found.")
                return {"ok": True}


def main(argv=None):
    """Operator recovery requires local access to an existing identity database."""
    import argparse
    import getpass
    import sys
    import warnings

    parser = argparse.ArgumentParser(description="Reset a local workspace account and revoke its sessions.")
    parser.add_argument("command", choices=["reset-password"])
    parser.parse_args(argv)
    if not sys.stdin.isatty():
        raise SystemExit("Run recovery from a private, interactive terminal.")
    root = Path(os.getenv("RELAY_CUTOVER_DIR") or Path.home() / ".relay-cutover")
    uri = (root / "identity.db").resolve().as_uri() + "?mode=rw"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=8)) as db:
            db.row_factory = sqlite3.Row
            email = input("Account email: ").strip().lower()
            user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not user:
                raise SystemExit("Unknown account. Check the email and server data directory.")
            with warnings.catch_warnings():
                # Refuse getpass's fallback to terminal input with echo enabled.
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = strong(SecretStr(getpass.getpass("New password (15–256 characters): ")))
                if password != SecretStr(getpass.getpass("Repeat new password: ")):
                    raise SystemExit("Passwords do not match. No changes made.")
            if secrets.compare_digest(verifier(password, user["salt"]), user["verifier"]):
                raise SystemExit("Choose a different password.")
            salt = os.urandom(16)
            replacement = verifier(password, salt)
            with db:
                if not replace_password(db, user, salt, replacement):
                    raise SystemExit("The account changed during recovery. Try again.")
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        raise SystemExit("Recovery cancelled. Use a terminal that can hide input.") from None
    except ValueError:
        raise SystemExit("Choose a password of 15 to 256 characters.") from None
    except sqlite3.Error:
        raise SystemExit("Unable to update the existing account database. Check RELAY_CUTOVER_DIR.") from None
    print("Password reset. All sessions for this account have been revoked.")


if __name__ == "__main__":
    main()
