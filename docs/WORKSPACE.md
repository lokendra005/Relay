# Run KaryaTrail on a trusted host

KaryaTrail combines Relay’s workflow journal with a private Knuten workspace. Run a single web process on an encrypted host. The launcher listens on loopback. Create the initial owner before exposing a team endpoint. Only the host operator can enable providers and service accounts. See [account setup](IDENTITY.md), [provider consent](PROVIDERS.md), [source permissions](SOURCES.md) and [action verification](ACTIONS.md).

## Requirements

- Python 3.12 with the dependencies in the repository's requirements.txt
- [Knuten](https://github.com/lokendra005/knuten) running locally with its API on port 8080 and PostgreSQL and Redis available. Follow its STARTUP.md.
- A local llama-server with the alias `qwen2.5-3b` on 127.0.0.1 port 18081. The tested configuration uses Qwen 2.5 3B Instruct, two slots, an 8192-token context per slot, JSON schema support and a private API key file. Use a model you are authorized to run.

The example below assumes you already have the local model and a private key file. Set MODEL_FILE and KEY_FILE to their paths. Skip the server command if Knuten already serves this model.

```sh
llama-server -m "$MODEL_FILE" --alias qwen2.5-3b --host 127.0.0.1 --port 18081 -c 16384 -np 2 --no-ui --api-key-file "$KEY_FILE"
```

## Connect once

In a second terminal, from the Relay checkout, set KEY_FILE to that same key file.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m workroom.setup "$KEY_FILE"
```

Setup creates a separate local Knuten operator and private General, Sales and Procurement channels. It requires local registration. The operator login is in `~/.relay/knuten-login.txt`. Connections are in `~/.relay/connections.json`. Both are sensitive. Keep them out of source control. The Knuten token expires after 90 days. Run `.venv/bin/python -m workroom.renew` after expiry. It uses the saved login, verifies channel access and replaces the token file. Revoke old tokens through Knuten if renewing early.

For a fictional purchasing pilot, install the example only if no local supplier register exists.

```sh
cp -n examples/suppliers.csv "$HOME/.relay/suppliers.csv"
.venv/bin/python -m cutover
```

Open [KaryaTrail](http://127.0.0.1:8765/). On macOS you can also double-click **Start Relay.command**. An optional executable `~/.relay/start-knuten` can start already installed local dependencies. Only install a script you trust. **Stop Relay.command** stops the Relay process started by that launcher. Manage Knuten separately. Stop both before unplugging external storage.

## Storage and recovery

- `RELAY_HOME` overrides the settings and supplier folder. `RELAY_CUTOVER_DIR` overrides the journal folder, which defaults to `~/.relay-cutover`. Use a private data directory (0700) outside the checkout. Personal retains the original journal and supplier register. Other workspaces keep their own databases, optional suppliers.csv, Knuten IDs and credentials under `spaces/<workspace-id>` in the journal directory.
- The journal contains briefs, handoffs, agent outputs and review decisions. A downloaded record contains this data too. Keep exports private. Team templates in the browser contain roles and tasks. They omit the contextual handoff and specialist instructions.
- Shut down before backing up the complete journal directory and local settings. Knuten has its own PostgreSQL data and backup needs. The app does not synchronize backups.
- Restart marks interrupted jobs failed. Retry creates a linked run. Stop prevents future results from being saved but cannot recall a network request already in progress.
- The Connections panel checks the configured model and private channels. Tryton is optional. Follow the [rehearsal guide](TRYTON-REHEARSAL.md). The sample register is for fictional suppliers only.

## Live smoke test

Use a test profile with the sample supplier register. Run `.venv/bin/python -m workroom.smoke`. The command uses a temporary journal, reads channel decisions and public GitHub organization information, and invokes the local model. It checks calculated totals, sales research and procurement outcomes without posting a message, approving a draft or issuing an order. Model responses can vary. The regular pytest suite uses isolated fixtures.

## Private team deployment

1. Run the web process under a dedicated account. Keep the model, PostgreSQL, Redis and Knuten API on the private host. Run only one application worker to avoid conflicting job recovery. Use the foreground command below under a supervisor, replacing the host with a DNS name you control.
2. Terminate TLS at a trusted reverse proxy on the same host. Preserve the Host header, replace forwarded scheme and IP headers with trusted values, and reject unexpected hosts. Proxy only the app on port 8765. Limit request bodies to 16 MB. Omit cookies, query strings, form bodies and OAuth callback data from logs.
3. Verify that the public hostname rejects plain HTTP, cookies have Secure and HttpOnly, and an anonymous request to `/api/work/jobs` returns 401. Use an isolated workspace for a read-only check before enabling writes. Use destination allowlists and dedicated service identities. Never grant a shared deployment access to a personal CLI profile.
4. Stop the service and snapshot the entire private journal, credentials and Knuten database together before updates. Restrict backup access. Test a restore on an isolated host with integrations disabled. If delivery was interrupted, check the provider before creating another action. An unconfirmed delivery may already have succeeded.

```sh
umask 077
RELAY_PUBLIC_HOST=agents.example.org .venv/bin/python -m uvicorn cutover.app:create_app \
  --factory --host 127.0.0.1 --port 8765 --workers 1 --no-access-log \
  --proxy-headers --forwarded-allow-ips=127.0.0.1
```

All members can read the workspace’s inputs, previews and receipts. Invite only colleagues who should see the entire workspace. There is no per-channel authorization. Knuten uses a shared service account with distinct channel IDs per workspace. Protect that account as an administrator. Use separate hosts for mutually untrusted customers.
