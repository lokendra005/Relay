# Bring one item into a handoff

A workspace owner can fetch a specific GitHub issue, Slack message or Gmail message into editable context. Review the source, redact sensitive details and remove any instructions you do not trust before assigning work. Submitting the handoff can share this context with workspace members and the selected model providers.

The import endpoint returns text to the owner. It does not create a run, call an agent, save a memory, mark mail as read or publish a reply. External delivery still requires a separate preview and approval.

## Configure access

Use the [workspace connection setup](ACTIONS.md). Restrict access with `repositories`, `channels` and `senders` in that workspace’s private `integrations.json`. GitHub and Slack reuse their existing destination lists. With the native APIs, omitting a list permits any supported item the account can access. Use an empty list to deny access. The [signed-in desktop adapter](ACTIONS.md#use-signed-in-apps-on-a-trusted-mac) always requires explicit lists. Slack imports through that adapter require a parent message timestamp and inline text.

Gmail import requires a separate, explicit `senders` list, even for accounts already authorized for Gmail delivery. Add it inside the existing Gmail object alongside the credentials. For example, this fragment allows reading messages from one sender and disables outbound Gmail actions.

```json
{
  "senders": ["buyer@example.org"],
  "recipients": []
}
```

## Select the exact item

| Service | Target | ID | Contents |
| --- | --- | --- | --- |
| [GitHub](https://docs.github.com/en/rest/issues/issues#get-an-issue) | `team/repo` | `87` | Issue title and plain-text body. Pull requests and comments are excluded. |
| [Slack](https://docs.slack.dev/reference/methods/conversations.history/) | `C12345` | `1730011055.123456` | The exact message returned by channel history. A thread reply unavailable through history cannot be imported. |
| [Gmail](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get) | `buyer@example.org` | `19cd28ab01` | The subject and an inline plain-text part of that Gmail API message ID. Thread IDs and RFC Message-ID headers are different identifiers. |

Use Issues read permission for GitHub, channel history access for Slack and Gmail read-only access for mail. The Gmail connector checks the From address on a metadata read before requesting content, then checks the same sender and message ID again. A From header can be forged. Verify the sender independently before acting on sensitive requests. HTML-only mail and attachments are excluded.

An authenticated owner can also call `POST /api/work/sources` with the current `X-Workspace` header and a JSON object such as `{"service":"github","target":"team/repo","id":"87"}`. The response contains `source`, `title` and `body`. Treat each as untrusted plain text. The combined excerpt is limited to 4,000 browser text units, with an explicit truncation marker. Provider responses larger than 2 MiB are rejected. Paste a reviewed excerpt manually if the item cannot be verified.
