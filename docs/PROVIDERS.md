# Choose a provider for each specialist

The General workflow defaults to local inference. Its planner runs locally.
The review page preserves the specialists’ answers without another model pass. A workspace owner can choose a different provider for each
of up to four specialists. Two can work concurrently. Each result records the
provider, state, answer and elapsed time.

## Enable a workspace

Use the host account that runs the server. Place a regular, owner-only
`providers.json` file (mode `0600`) in the private workspace data directory.
Use `${RELAY_CUTOVER_DIR:-$HOME/.relay-cutover}` for Personal, or its
`spaces/<workspace-id>/` subdirectory for another team. Keep secrets outside
the checkout and web root. The file is read at dispatch time. Removing it
disables future external requests in that workspace.

Replace the placeholders and omit any entries you do not need.

```json
{
  "codex_key": "<OpenAI project key for Codex>",
  "openai_key": "<OpenAI project key for general work>",
  "claude_key": "<Anthropic API key>"
}
```

| Assignment | Backend |
| --- | --- |
| `local` | The local model configured in Connections |
| `codex` | Codex CLI with ChatGPT on an opted-in Mac, or [GPT-5.3-Codex](https://developers.openai.com/api/docs/models/gpt-5.3-codex) through OpenAI Responses |
| `openai` | GPT-5.4 mini through [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create/) |
| `claude` | Claude Sonnet 5.6 through [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create) |

### Local Codex sign-in on a trusted Mac

For a trusted Personal workspace, the operator can replace `codex_key` with `"codex": true`
to run [Codex CLI](https://developers.openai.com/codex/noninteractive/) using
the host account's ChatGPT subscription. Check `codex --version` and
`codex login status` as that account. Use `codex login` if required. Never
copy login tokens into KaryaTrail. Keep the other enabled providers in the file.
Setting both Codex options disables Codex. This option still sends the
approved brief to OpenAI and uses the host account's quota.

The text worker requires macOS with `/usr/bin/sandbox-exec`, Codex CLI
`0.180.0-alpha.5.1`, ChatGPT login and access to `gpt-6.3-astra`. The Mac launcher looks in `~/.local/bin` before Homebrew. Confirm the version in that location if the app and terminal disagree.
It runs in a temporary directory, limits the model's tool catalog to zero,
blocks global AGENTS.md, disables hooks, plugins, shell, search and delegation,
and accepts only one completed text answer. The login and installed CLI
must be trusted. Use an API key for shared infrastructure or an unsupported
CLI version. Before changing the pinned CLI version or model, run the
loopback test in `tests/test_providers.py` to verify the request contains
no tools or unrequested instructions, then run a synthetic handoff.

### API model lifetime

For the `codex_key` API path,
OpenAI lists [April 1, 2027 as the shutdown date for GPT-5.3-Codex](https://developers.openai.com/api/docs/deprecations).
Plan a migration before that date. The app will never silently substitute
another provider.

### Local Claude sign-in

For a trusted personal desktop, the administrator can replace `claude_key`
with `"claude": true` to opt into the host's signed-in
[Claude Code CLI](https://code.claude.com/docs/en/cli-reference) and default model.
Check `claude auth status` as the server account. Use a trusted installation
and PATH. The command runs in a new temporary directory with restricted and
safe modes, no built-in tools, strict MCP configuration, prompts disabled
and session persistence off. The adapter checks the CLI's reported tools
and servers and requires a single completed turn. Managed policies and hooks
can still apply. For a shared deployment use separate API keys per workspace
and set spending limits with the providers. Setting both Claude options
disables that provider.

## Review the handoff

1. In General, choose the specialists, their providers and any Knuten decisions.
   `GET /api/work/providers` reports configured options for the owner. It
   does not test account access, quota or billing.
2. Check the exact goal, context, decisions and specialist instructions.
   Each selected provider receives those shared inputs, its own assignment
   and any verified calculation. Sequential teams also send the preceding
   answer, which may reflect that specialist's guidance. Parallel specialists
   do not see other drafts. Exclude credentials and unapproved customer data.
3. Confirm sharing. API callers must submit `remote_consent: true` with the
   handoff and include `approved_decisions` containing each selected decision's
   exact `id`, `title` and `summary`. The server checks them against Knuten
   before dispatch. Changes or missing decisions block the run.
4. Review the draft. Provider output is untrusted text. It cannot run tools
   or approve connector actions. To repeat an external run, edit the handoff
   and confirm sharing again. Cancelling cannot recall an in-flight request.

OpenAI requests specify `store: false`. Each vendor's service terms and
retention rules still apply. Workspace members can read recorded runs.
A run may incur charges even when another specialist fails.

For an isolated check run
`python -m pytest -q tests/test_providers.py tests/test_provider_routes.py tests/test_workroom_teams.py`.
These tests use fake provider responses. A live check can use a synthetic
warehouse with 42 units on hand and a target of 50 plus 2 in reserve.
The expected shortage is 10 units.
