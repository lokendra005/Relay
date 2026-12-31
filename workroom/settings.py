"""Local credentials stay outside the checkout and never enter API responses."""
import os
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr


def home():
    return Path(os.environ.get("RELAY_HOME", Path.home() / ".relay"))


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: UUID
    sales: UUID
    procurement: UUID
    general: UUID | None = None
    token: SecretStr
    model_key: SecretStr
    model: str = "qwen2.5-3b"

    @classmethod
    def load(cls):
        return cls.model_validate_json((home() / "connections.json").read_bytes())

    def save(self):
        home().mkdir(mode=0o700, parents=True, exist_ok=True)
        path = home() / "connections.json"
        data = self.model_dump(mode="json")
        for key in ("token", "model_key"):
            data[key] = getattr(self, key).get_secret_value()
        import json
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(data, f)
