"""Local credentials stay outside the checkout and never enter API responses."""
import json
import os
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .channels import TEAM_CHANNELS


def home():
    return Path(os.environ.get("RELAY_HOME", Path.home() / ".relay"))


# Each engine copies the request context into its background worker.
_scope = ContextVar("workspace", default=(None, True))
_setup_lock = Lock()


@contextmanager
def workspace_scope(root, personal):
    token = _scope.set((root, personal))
    try:
        yield
    finally:
        _scope.reset(token)


def register_root():
    root, personal = _scope.get()
    return home() if personal else root


_RESOURCES = ("workspace", "general", "sales", "procurement")


def _checkpoint(path, state):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        pending = Path(f.name)
        try:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _read_channels(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 4096:
            raise ValueError("Invalid Knuten mapping.")
        return json.load(f)


def _validated_ids(settings, ids):
    # Accept only a prefix of the provisioning sequence. A partial mapping must
    # never be passed to model_copy, which would retain missing personal IDs.
    if set(ids) != set(_RESOURCES[:len(ids)]):
        raise ValueError("Invalid Knuten resources.")
    parsed = {k: UUID(v) for k, v in ids.items()}
    reserved = {getattr(settings, k) for k in _RESOURCES} | {UUID(int=0)}
    if len(set(parsed.values())) != len(parsed) or reserved.intersection(parsed.values()):
        raise ValueError("Knuten resources must belong to a separate workspace.")
    return parsed


def _provision(client, name, body, recover):
    route = "workspaces" if name == "workspace" else "channels"
    if recover:
        # A previous POST may have succeeded despite a timeout or interrupted
        # checkpoint. Never adopt an unrelated workspace by display name.
        params = {} if name == "workspace" else {"workspace_id": body["workspace_id"]}
        rows = client.get(route, params=params).raise_for_status().json()["data"]
        if not isinstance(rows, list):
            raise ValueError("Knuten did not return its resource list.")
        candidates = [row for row in rows if row.get("description") == body["description"]]
        if candidates:
            candidate, = candidates
            if (any(candidate[k] != v for k, v in body.items())
                    or (name == "workspace" and candidate["role"] != "owner")):
                raise ValueError("Unexpected Knuten resource.")
            return candidate["id"]
    item = client.post(route, json=body).raise_for_status().json()["data"]
    if (any(k in item and item[k] != v for k, v in body.items())
            or (name == "workspace" and item.get("role", "owner") != "owner")):
        raise ValueError("Unexpected Knuten resource.")
    return item["id"]


def team_channel_id(settings, channel):
    """Provision on first use without changing an existing workspace's channel mapping."""
    from .knuten import connect
    if channel not in TEAM_CHANNELS or channel == "general":
        raise ValueError("Unknown team channel.")
    workspace = str(settings.workspace)
    body = dict(workspace_id=workspace, name=channel, visibility="private",
                description=f"KaryaTrail {workspace} {channel}")
    # A timeout can hide a successful create. Recover by private workspace and marker.
    with _setup_lock, connect(settings) as client:
        target = _provision(client, channel, body, recover=True)
    if not isinstance(target, str) or UUID(target) in {settings.workspace, settings.sales,
                                                       settings.procurement, settings.general, UUID(int=0)}:
        raise ValueError("Invalid Knuten destination.")
    return target


def _channels(settings, root):
    from .knuten import connect
    path = root / "channels.json"
    with _setup_lock:
        try:
            state = _read_channels(path)
            recover = True
        except FileNotFoundError:
            state = {"tenant": root.name, "setup": uuid4().hex}
            _checkpoint(path, state)
            recover = False
        if not isinstance(state, dict) or state.get("tenant", root.name) != root.name:
            raise ValueError("Invalid Knuten tenant.")
        ids = {k: v for k, v in state.items() if k not in ("tenant", "setup")}
        parsed = _validated_ids(settings, ids)
        if len(ids) == len(_RESOURCES):
            return parsed  # Also accepts legacy complete mappings without metadata.
        if state.get("tenant") != root.name or UUID(state["setup"]).hex != state["setup"]:
            raise ValueError("Incomplete Knuten workspace.")
        with connect(settings) as client:
            for name in _RESOURCES[len(ids):]:
                body = (dict(name="Knotshift " + root.name) if name == "workspace" else
                        dict(name=name, visibility="private", workspace_id=ids["workspace"]))
                body["description"] = f"Knotshift {state['setup']} {name}"
                ids[name] = _provision(client, name, body, recover)
                parsed = _validated_ids(settings, ids)
                _checkpoint(path, state | ids)
                recover = False
        return parsed


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_root: Path | None = Field(default=None, exclude=True)
    workspace: UUID
    sales: UUID
    procurement: UUID
    general: UUID | None = None
    token: SecretStr
    model_key: SecretStr
    model: str = "qwen2.5-3b"

    @classmethod
    def load(cls):
        root, personal = _scope.get()
        settings = cls.model_validate_json((home() / "connections.json").read_bytes())
        settings.provider_root = root
        if not personal:
            try:
                settings = settings.model_copy(update=_channels(settings, root))
            except Exception:
                raise ValueError("Could not connect this workspace to Knuten.") from None
        return settings

    def save(self):
        home().mkdir(mode=0o700, parents=True, exist_ok=True)
        path = home() / "connections.json"
        data = self.model_dump(mode="json")
        for key in ("token", "model_key"):
            data[key] = getattr(self, key).get_secret_value()
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(data, f)
