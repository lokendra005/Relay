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

## Check a delivery

Use the normal authenticated session and the current `X-Workspace` header for writes. These routes are under `/api/work/actions`.

1. `GET /services` checks each configured account live. A successful identity check does not prove write permissions.
2. `POST /jobs/{key}` accepts `kind` (`github`, `slack`, `gmail_draft` or `gmail_send`), `target`, `title` (omit for Slack) and `body`. The run must be approved. Preview does not deliver.
3. Inspect the returned record. Only the owner who requested the preview can submit `POST /{id}/execute` with `{"approve":true,"digest":"<preview digest>"}`. The server checks the account and approved work again and commits a single claim before the provider write.
4. `GET /jobs/{key}` lists persisted action records. A verified receipt means a second API read matched the issue, message or draft. Gmail send also checks the SENT label. This cannot confirm inbox delivery or human attention.

Repeated identical previews return the existing record. A declined write is `failed`. A timeout, mismatched read-back, interrupted process or unconfirmed result is `uncertain` (a pending claim appears as such after five minutes). Neither state automatically retries. Inspect the destination before creating another action or approving a revised run. Never assume a timeout means nothing happened.

The isolated protocol suite uses synthetic accounts and HTTP mock transports. Run `python -m pytest -q tests/test_actions.py`. Live checks require operator credentials. Start with identity checks, then a separately approved delivery to a sandbox destination.
