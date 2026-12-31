"""Renew access to an existing operator's Knuten workspace after token expiry."""
import json
import os
import tempfile

import httpx

from .knuten import API
from .settings import Settings, home


def renew():
    root = home()
    settings = Settings.load()
    email, password = (root / "knuten-login.txt").read_text().splitlines()
    with httpx.Client(base_url=API, timeout=20, trust_env=False) as client:
        login = client.post("auth/login", json=dict(email=email, password=password))
        access = login.raise_for_status().json()["data"]["access_token"]
        client.headers["Authorization"] = "Bearer " + access
        channels = client.get("channels", params={"workspace_id": str(settings.workspace)})
        ids = {c["id"] for c in channels.raise_for_status().json()["data"]}
        if any(str(key) not in ids for key in (settings.sales, settings.procurement, settings.general)):
            raise ValueError("The login does not have access to all configured channels.")
        token = client.post("auth/tokens", json={"name": "Relay local workspace", "expires_in_days": 90})
        replacement = token.raise_for_status().json()["data"]["token"]
    path = root / "connections.json"
    data = json.loads(path.read_text())
    data["token"] = replacement
    Settings.model_validate(data)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


if __name__ == "__main__":
    renew()
    print("Knuten access renewed. Refresh Connections in Relay.")
