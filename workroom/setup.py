"""Provision a single-operator account on the local Knuten server."""
import argparse
import os
import secrets
from pathlib import Path

import httpx

from .knuten import API
from .settings import Settings, home


def provision(key_file):
    key = key_file.read_text().strip()
    if not key:
        raise ValueError("The local model key is empty.")
    home().mkdir(mode=0o700, parents=True, exist_ok=True)
    if (home() / "connections.json").exists():
        raise FileExistsError("Relay is already connected.")
    account = home() / "knuten-login.txt"
    email = f"relay-{secrets.token_hex(6)}@localhost.invalid"
    password = secrets.token_urlsafe(28)
    with httpx.Client(base_url=API, timeout=20, trust_env=False) as client:
        def create(route, **payload):
            return client.post(route, json=payload).raise_for_status().json()["data"]

        if account.exists():
            email, password = account.read_text().splitlines()
            login = create("auth/login", email=email, password=password)
        else:
            login = create("auth/register", name="Relay Operator", email=email, password=password)
            with os.fdopen(os.open(account, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                print(email, password, sep="\n", file=f)
        client.headers["Authorization"] = "Bearer " + login["access_token"]
        workspace = create("workspaces", name="Relay Operations")["id"]
        channels = {name: create("channels", name=name, workspace_id=workspace, visibility="private")["id"]
                    for name in ("sales", "procurement", "general")}
        token = create("auth/tokens", name="Relay local workspace", expires_in_days=90)["token"]
        settings = Settings(workspace=workspace, token=token, model_key=key, **channels)
        settings.save()
    return settings


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key_file", type=Path, help="llama-server API key file")
    provision(parser.parse_args().key_file)
    print("Workspace ready. Local Knuten credentials saved in", home() / "knuten-login.txt")
