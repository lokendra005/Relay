# Deliver an approved run

A workspace owner approves a run, previews one external action and explicitly approves the exact destination, account and content. A run decision alone never sends anything. Members can see previews and receipts in that workspace, including message text. Do not put secrets in them.

## Connect a workspace

Delivery is off until an operator provisions that workspace. Use the directory containing its `workroom.db`. The personal workspace uses `RELAY_CUTOVER_DIR` (default `~/.relay-cutover`). Other workspaces use `spaces/<workspace-id>` beneath it. Protect the directory with mode `0700`. Create a regular `integrations.json` file owned by the service user, mode `0600`. Keep it outside the source tree and protect backups. Symlinks and group or world access are refused.

Install only the entries you need. This example uses placeholders.

```json
{
  "github": {
    "token": "fine-grained-personal-access-token",
    "repositories": ["example/pilot"]
  },
  "slack": {
    "token": "bot-token",
    "channels": ["C0123456789"]
  },
  "gmail": {
    "client_id": "google-client-id",
    "client_secret": "google-client-secret",
    "refresh_token": "offline-refresh-token",
    "recipients": ["pilot@example.org"]
  }
}
```

Use explicit, case-sensitive allowlists for company deployments. An empty list disables all destinations for that service. Omitting the list permits any valid destination the account can access. The lists are checked at preview and again at execution.

* GitHub uses the [authenticated user](https://docs.github.com/en/rest/users/users) and [issue API](https://docs.github.com/en/rest/issues/issues). Grant Issues read and write on a dedicated test repository. For a local pilot, replace the `token` property with `"gh_user": "your-login"` to explicitly select an existing GitHub CLI identity. This requires `gh auth token --user` with `--no-refresh` support. The service checks the returned login. It never changes profiles or automatically falls back to CLI credentials. Review issue Markdown and mentions before publishing.
* Slack uses [auth.test](https://docs.slack.dev/reference/methods/auth.test/), [chat.postMessage](https://docs.slack.dev/reference/methods/chat.postMessage/) and [conversations.history](https://docs.slack.dev/reference/methods/conversations.history/). Invite the bot to a dedicated pilot channel. Grant `chat:write` and the history permission for the conversation type, such as `channels:history` for public channels or `groups:history` for private channels. Use the channel ID. Text is escaped, with formatting and link previews disabled. A rate limit on history can leave a posted message unconfirmed.
* Gmail uses [profile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile), [drafts](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.drafts/create) and [messages](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send). Enable the Gmail API. Use `gmail.compose` and `gmail.readonly` for draft, send and read-back verification with an [offline refresh token](https://developers.google.com/identity/protocols/oauth2/web-server). A temporary `access_token` alone works until expiration. Start with a draft in a test mailbox. A send creates a new plain-text message to one address. It does not send an existing draft.

## Use signed-in apps on a trusted Mac

KaryaTrail can use the local Codex [app server](https://developers.openai.com/codex/app-server/) for the host's connected Gmail and Slack accounts. This desktop option is separate from assigning a Codex specialist. It starts an ephemeral session, calls a fixed set of app operations directly and never starts a model turn. Only enable this for a trusted personal workspace. For a company server, use dedicated OAuth clients.

Sign in to Codex and connect the apps first. From the checkout, run this local identity check as the account running KaryaTrail. It displays the mailbox and Slack IDs needed below. Keep the output private.

```sh
.venv/bin/python - <<'PYTHON'
from workroom.connected_apps import session
for service in ("gmail", "slack"):
    with session(service) as client:
        print(service, client.identity())
PYTHON
```

Replace only the relevant entries in the protected `integrations.json` file. Do not include OAuth credentials or tokens in these entries. Copy the exact account identifiers. Use an explicit Slack conversation ID and individual email addresses.

```json
{
  "slack": {
    "codex_apps": true,
    "account": "T0123456789 · U0123456789",
    "channels": ["D0123456789"]
  },
  "gmail": {
    "codex_apps": true,
    "account": "pilot@example.org",
    "recipients": ["pilot@example.org"],
    "senders": ["pilot@example.org"]
  }
}
```

The owner can inspect accounts and allowed destinations under Connections. The desktop adapter requires a single Slack workspace and an explicit destination list per service. An empty list disables delivery. Gmail imports require an explicit sender list. Slack supports exact parent messages with text. Avoid links, mentions and formatting in posts. Slack may append a “Sent using ChatGPT” attribution. The adapter checks the app and bot before accepting this exact suffix. The receipt discloses the attribution and links to the saved message when Slack provides a matching permalink. Slack can transform formatted text, which can leave a post unverified. A Gmail send and a Gmail draft are separate actions.

Every preview and execution checks the signed-in identity. Changing the account or delivery method requires a fresh preview. If a provider requests an interactive grant, reconnect in Codex and inspect the destination before attempting another action. To disable host access, remove the service entry. Revoking the underlying connection is managed in Codex. This adapter uses an experimental interface tested with Codex CLI 0.153.4. Verify it again after updates.

## Connect Slack or Gmail in the browser

Register a [Google web application](https://developers.google.com/identity/protocols/oauth2/web-server) with Gmail API access or a [Slack OAuth app](https://docs.slack.dev/authentication/installing-with-oauth/). Use the exact address of the work page as the registered redirect URI. Slack requires HTTPS. Google also accepts a loopback origin for development, such as `http://127.0.0.1:8000/work`. Keep callback query strings out of access logs, including reverse proxy logs.

Replace that service's entry in `integrations.json`. A configured `redirect_uri` selects the browser flow and disables static-token fallback.

```json
{
  "slack": {
    "client_id": "slack-app-client-id",
    "client_secret": "slack-app-client-secret",
    "redirect_uri": "https://pilot.example.org/work",
    "channels": ["C0123456789"]
  },
  "gmail": {
    "client_id": "google-web-client-id",
    "client_secret": "google-web-client-secret",
    "redirect_uri": "https://pilot.example.org/work",
    "recipients": ["pilot@example.org"]
  }
}
```

1. Sign in as the workspace owner. Open service connections and choose **Connect**. Complete consent in the same browser within ten minutes. Starting another authorization replaces the pending one in that session.
2. Confirm the connected account before previewing. Slack requests `chat:write` and `channels:history`. Set `"private_channels": true` to also request `groups:history`. Invite the bot to each channel. The app supports [Slack refresh token rotation](https://docs.slack.dev/authentication/using-token-rotation/). Gmail requests offline access with compose and read-only permissions to confirm saved content. Check [Google’s restricted scope requirements](https://developers.google.com/workspace/gmail/api/auth/scopes) before public distribution.
3. Protect `oauth.db` alongside `integrations.json`. The workspace stores access and refresh tokens in a mode `0600` SQLite database, separate from work history. The database itself is unencrypted. Use encrypted storage and restrict or exclude credential backups. **Disconnect** removes the local grant and pending authorizations. To end provider access, also revoke the installation in Slack or remove third-party access in the Google account. Disconnecting cannot cancel an in-flight request.

The server checks the signed-in owner, workspace, session cookie, exact callback URI and a single-use state value before exchanging a code. Google authorization uses PKCE. Refreshes are serialized so competing requests cannot both redeem the same rotating token. After provider revocation, disconnect and reconnect to grant access again.

## Check a delivery

Use the normal authenticated session and the current `X-Workspace` header for writes. These routes are under `/api/work/actions`.

1. `GET /services` checks each configured account live. A successful identity check does not prove write permissions.
2. `POST /jobs/{key}` accepts `kind` (`github`, `slack`, `gmail_draft` or `gmail_send`), `target`, `title` (omit for Slack) and `body`. The run must be approved. Preview does not deliver.
3. Inspect the returned record. Only the owner who requested the preview can submit `POST /{id}/execute` with `{"approve":true,"digest":"<preview digest>"}`. The server checks the account and approved work again and commits a single claim before the provider write.
4. `GET /jobs/{key}` lists persisted action records. A verified receipt means a second API read matched the issue, message or draft. Gmail send also checks the SENT label. This cannot confirm inbox delivery or human attention.

When GitHub or a signed-in Codex app returns an item ID before a read fails, the owner who made the preview can choose **Recheck receipt without resending**. This calls `POST /{id}/recheck` with an empty object. The server reads the stored item again using the same approved account and destination. For GitHub it checks the repository, issue number, unique issue ID, author, title and body. A mismatch remains uncertain. If the provider gave no usable identifier, inspect the destination manually.

Repeated identical previews return the existing record. A declined write is `failed`. A timeout, mismatched read-back, interrupted process or unconfirmed result is `uncertain` (a pending claim appears as such after five minutes). Neither state automatically retries. Inspect the destination before creating another action or approving a revised run. Never assume a timeout means nothing happened.

The isolated protocol suite uses synthetic accounts and HTTP mock transports. Run `python -m pytest -q tests/test_actions.py`. Live checks require operator credentials. Start with identity checks, then a separately approved delivery to a sandbox destination.
