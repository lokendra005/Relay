"""Exercise the same first-owner enrollment as the installed app."""
def owner(root):
    return {"code": (root / "owner-setup.txt").read_text().strip(), "name": "Reviewer",
            "email": "reviewer@example.org", "password": "test account disposable"}


def login(client, root):
    profile = client.post("/api/account/join", json=owner(root)).raise_for_status().json()
    client.headers["X-Workspace"] = profile["workspace"]


def browser_login(page, server, root):
    assert page.request.post(server + "/api/account/join", data=owner(root)).ok
