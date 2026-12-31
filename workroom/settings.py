"""Local credentials stay outside the checkout and never enter API responses."""
import json
import os
from threading import Lock
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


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


def _channels(settings, root):
    from .knuten import connect
    path = root / "channels.json"
    with _setup_lock:
        if path.is_file():
            ids = json.loads(path.read_bytes())
        else:
            with connect(settings) as client:
                def create(route, **body):
                    return client.post(route, json=body).raise_for_status().json()["data"]["id"]

                workspace = create("workspaces", name="Knotlane " + root.name)
                ids = {"workspace": workspace}
                for name in ("general", "sales", "procurement"):
                    ids[name] = create("channels", name=name, visibility="private", workspace_id=workspace)
            pending = path.with_suffix(".tmp")
            pending.write_text(json.dumps(ids))
            pending.replace(path)
    if not isinstance(ids, dict) or set(ids) != {"workspace", "general", "sales", "procurement"}:
        raise ValueError("Incomplete Knuten workspace.")
    return {name: UUID(value) for name, value in ids.items()}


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
