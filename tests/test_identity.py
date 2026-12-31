from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from workroom import identity
from workroom.identity import COOKIE, IDLE, LIFETIME, Identity

API = "/api/account"
ALICE = dict(email="Alice@example.org", name="Alice", password="a long example passphrase")
BOB = dict(email="bob@example.org", name="Bob", password="another test passphrase")


@pytest.fixture
def directory(tmp_path):
    auth = Identity(tmp_path)
    app = FastAPI()
    app.include_router(auth.router)
    return app, auth


@pytest.fixture
def owner(directory):
    app, auth = directory
    client = TestClient(app)
    res = client.post(API + "/join", json=ALICE | {"code": auth.setup.read_text()})
    assert res.status_code == 200 and res.json()["role"] == "owner"
    return client


def test_owner_bootstrap_cannot_be_claimed_by_first_visitor(directory, tmp_path):
    app, auth = directory
    client = TestClient(app, base_url="https://example.org")
    assert client.get(API + "/me").status_code == 401
    assert auth.setup.stat().st_mode & 0o077 == 0
    code = auth.setup.read_text().strip()
    assert Identity(tmp_path).setup.read_text().strip() == code
    assert client.post(API + "/join", json=ALICE | {"code": "wrong"}).status_code == 403
    data = ALICE | {"code": code}
    rejected = client.post(API + "/join", json=data | {"password": "short"})
    assert rejected.status_code == 422
    assert "short" not in rejected.text and code not in rejected.text
    res = client.post(API + "/join", json=data)
    assert res.json()["workspace"] == "personal"
    assert res.json()["email"] == ALICE["email"].lower()
    assert not auth.setup.exists()
    cookie = res.headers["set-cookie"].lower()
    assert all(s in cookie for s in ("secure", "httponly", "samesite=strict"))
    assert client.post(API + "/join", json=BOB | {"code": code}).status_code == 403
    assert not Identity(tmp_path).setup.exists()
    assert auth.path.stat().st_mode & 0o077 == 0
    raw = auth.path.read_bytes()
    for secret in (code, ALICE["password"], client.cookies[COOKIE]):
        assert secret.encode() not in raw


def test_logout_login_and_session_rotation(owner, directory):
    app, _ = directory
    old = owner.cookies[COOKIE]
    assert owner.post(API + "/logout", json={}).status_code == 200
    copy = TestClient(app, cookies={COOKIE: old})
    assert copy.get(API + "/me").status_code == 401
    data = {"email": "alice@example.org", "password": "invalid"}
    assert owner.post(API + "/login", json=data).status_code == 401
    assert owner.post(API + "/login", json=data | {"password": ALICE["password"]}).status_code == 200
    assert old != owner.cookies[COOKIE]
    assert copy.get(API + "/me").status_code == 401


def test_account_throttling_is_persistent(directory, monkeypatch):
    app, auth = directory
    monkeypatch.setattr(identity, "verifier", lambda *a: b"test")
    data = dict(email="alice@example.org", password="test")
    for _ in range(8):
        assert TestClient(app).post(API + "/login", json=data).status_code == 401
    result = TestClient(app).post(API + "/login", json=data)
    assert result.status_code == 429 and int(result.headers["Retry-After"]) > 0


def test_email_bound_invite_and_revocation(owner, directory):
    app, auth = directory
    invited = TestClient(app)
    first = owner.post(API + "/invite", json={"email": BOB["email"]}).json()
    code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    assert code.encode() not in auth.path.read_bytes()
    assert invited.post(API + "/join", json=BOB | {"code": first["code"]}).status_code == 403
    assert invited.post(API + "/join", json=ALICE | {"code": code}).status_code == 403
    res = invited.post(API + "/join", json=BOB | {"code": code})
    assert res.json()["role"] == "member"
    assert TestClient(app).post(API + "/join", json=BOB | {"code": code}).status_code == 403
    assert invited.post(API + "/invite", json={"email": "x@example.org"}).status_code == 403
    assert invited.get(API + "/members").status_code == 403
    assert len(owner.get(API + "/members").json()) == 2
    member = dict(user_id=res.json()["user_id"])
    assert invited.post(API + "/revoke", json=member).status_code == 403
    assert owner.post(API + "/revoke", json=member).status_code == 200
    assert invited.get(API + "/me").status_code == 401
    assert len(owner.get(API + "/members").json()) == 1


def test_workspace_switch_requires_membership_and_invalidates_old_cookie(owner, directory):
    app, _ = directory
    code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    guest = TestClient(app)
    guest.post(API + "/join", json=BOB | {"code": code}).raise_for_status()
    old = owner.cookies[COOKIE]
    team = owner.post(API + "/workspaces", json={"name": "Delta"}).json()
    assert team["role"] == "owner" and len(team["workspaces"]) == 2
    assert TestClient(app, cookies={COOKIE: old}).get(API + "/me").status_code == 401
    assert owner.get(API + "/me", headers={"X-Workspace": "personal"}).status_code == 409
    switch = {"workspace": team["workspace"]}
    assert guest.post(API + "/switch", json=switch).status_code == 403
    assert guest.get(API + "/me").json()["workspace"] == "personal"
    second = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    assert guest.post(API + "/join", json=BOB | {"code": second}).status_code == 409
    assert guest.post(API + "/join", json={"code": second}).json()["workspace"] == team["workspace"]
    assert guest.post(API + "/switch", json={"workspace": "personal"}).json()["role"] == "member"


def test_timeouts_and_expired_invitations(owner, directory, monkeypatch):
    app, _ = directory
    code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    now = int(identity.time())
    monkeypatch.setattr(identity, "time", lambda: now + IDLE + 1)
    assert owner.get(API + "/me").status_code == 401
    monkeypatch.setattr(identity, "time", lambda: now + 86410)
    assert TestClient(app).post(API + "/join", json=BOB | {"code": code}).status_code == 403


def test_active_session_still_expires_at_absolute_limit(owner, monkeypatch):
    now = int(identity.time())
    for offset in range(0, LIFETIME, IDLE // 2):
        monkeypatch.setattr(identity, "time", lambda: now + offset)
        assert owner.get(API + "/me").status_code == 200
    monkeypatch.setattr(identity, "time", lambda: now + LIFETIME + 1)
    assert owner.get(API + "/me").status_code == 401


def test_single_consumer_per_invite(owner, directory):
    app, _ = directory
    code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]

    def join(_):
        return TestClient(app).post(API + "/join", json=BOB | {"code": code}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(join, range(2))) == [200, 403]


def test_rejoin_after_last_membership_removed(owner, directory):
    app, _ = directory
    client = TestClient(app)
    code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    before = client.post(API + "/join", json=BOB | {"code": code}).json()
    owner.post(API + "/revoke", json={"user_id": before["user_id"]}).raise_for_status()
    new_code = owner.post(API + "/invite", json={"email": BOB["email"]}).json()["code"]
    request = BOB | {"code": new_code}
    assert client.post(API + "/join", json=request | {"password": "a different password"}).status_code == 401
    assert client.post(API + "/join", json=request).json()["user_id"] == before["user_id"]


def test_password_change_invalidates_other_workspaces_and_rotates_cookie(owner, directory):
    app, auth = directory
    login = {"email": ALICE["email"], "password": ALICE["password"]}
    other = TestClient(app)
    other.post(API + "/login", json=login).raise_for_status()
    space = owner.post(API + "/workspaces", json={"name": "Operations"}).json()["workspace"]
    old_cookie = owner.cookies[COOKIE]
    data = dict(current_password=login["password"], new_password="a different example password")
    route = API + "/password"
    assert TestClient(app).post(route, json=data).status_code == 401
    assert owner.post(route, json=data | {"current_password": "wrong"}).status_code == 403
    assert owner.post(route, json=data | {"new_password": login["password"]}).status_code == 422
    rejected = owner.post(route, json=data | {"new_password": "short"})
    assert rejected.status_code == 422
    assert login["password"] not in rejected.text and "short" not in rejected.text
    assert other.get(API + "/me").status_code == 200
    new = owner.post(route, json=data).raise_for_status()
    assert new.json()["workspace"] == space == owner.get(API + "/me").json()["workspace"]
    assert old_cookie != owner.cookies[COOKIE]
    assert TestClient(app, cookies={COOKIE: old_cookie}).get(API + "/me").status_code == 401
    assert other.get(API + "/me").status_code == 401
    assert other.post(API + "/login", json=login).status_code == 401
    assert other.post(API + "/login", json=login | {"password": data["new_password"]}).status_code == 200
    assert data["new_password"] not in new.text and data["new_password"].encode() not in auth.path.read_bytes()


def test_host_reset_and_in_flight_login(owner, directory, tmp_path, monkeypatch, capsys):
    from threading import Event

    app, auth = directory
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: ALICE["email"])
    new = "a disposable host recovery passphrase"
    monkeypatch.setattr("getpass.getpass", lambda _: new)
    login = dict(email=ALICE["email"], password=ALICE["password"])
    second = TestClient(app)
    second.post(API + "/login", json=login).raise_for_status()
    waiting, resume = Event(), Event()
    original = identity.verifier

    def pause_login(password, salt):
        candidate = original(password, salt)
        if password.get_secret_value() == ALICE["password"]:
            waiting.set()
            assert resume.wait(8)
        return candidate

    monkeypatch.setattr(identity, "verifier", pause_login)
    client = TestClient(app)
    with ThreadPoolExecutor(1) as pool:
        in_flight = pool.submit(client.post, API + "/login", json=login)
        try:
            assert waiting.wait(5)
            identity.main(["reset-password"])
        finally:
            resume.set()
        assert in_flight.result().status_code == 401
    assert owner.get(API + "/me").status_code == second.get(API + "/me").status_code == 401
    assert client.post(API + "/login", json=login).status_code == 401
    assert client.post(API + "/login", json=login | {"password": new}).status_code == 200
    out, err = capsys.readouterr()
    assert new not in out + err and new.encode() not in auth.path.read_bytes()
    assert not auth.setup.exists()


def test_recovery_fails_closed(owner, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit, match="interactive"):
        identity.main(["reset-password"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: ALICE["email"])
    answers = iter(["short", "new password sample", "new password mismatch"])
    monkeypatch.setattr("getpass.getpass", lambda _: next(answers))
    with pytest.raises(SystemExit, match="15 to 256"):
        identity.main(["reset-password"])
    with pytest.raises(SystemExit, match="do not match"):
        identity.main(["reset-password"])
    monkeypatch.setattr("builtins.input", lambda _: "unknown@example.org")
    with pytest.raises(SystemExit, match="Unknown account"):
        identity.main(["reset-password"])
    monkeypatch.setenv("RELAY_CUTOVER_DIR", str(tmp_path / "missing"))
    with pytest.raises(SystemExit, match="RELAY_CUTOVER_DIR"):
        identity.main(["reset-password"])
    assert not (tmp_path / "missing").exists()
    assert owner.get(API + "/me").status_code == 200


def test_passive_polling_does_not_extend_session(owner, monkeypatch):
    now = int(identity.time())
    for offset in (300, 600, 1200, 1500):
        monkeypatch.setattr(identity, "time", lambda: now + offset)
        response = owner.get(API + "/me", headers={"X-Workspace-Passive": "1"})
        assert 0 < response.json()["session_seconds"] <= IDLE - offset
    monkeypatch.setattr(identity, "time", lambda: now + IDLE + 1)
    assert owner.get(API + "/me").status_code == 401
