# Run Relay on one trusted computer

Relay coordinates local model workers, reads human decisions from Knuten and stores reviews in SQLite. It binds to loopback and has no multi-user sign-in or role enforcement. Run one desktop process on an encrypted, single-user machine. Do not forward the port, host the app publicly or put passwords and customer secrets in a handoff.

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

Open [Relay](http://127.0.0.1:8765/work). On macOS you can also double-click **Start Relay.command**. An optional executable `~/.relay/start-knuten` can start already installed local dependencies. Only install a script you trust. **Stop Relay.command** stops the Relay process started by that launcher. Manage Knuten separately. Stop both before unplugging external storage.

## Storage and recovery

- `RELAY_HOME` overrides the settings and supplier folder. `RELAY_CUTOVER_DIR` overrides the journal folder, which defaults to `~/.relay-cutover`. Keep separate folders per operator and dataset.
- The journal contains briefs, handoffs, agent outputs and review decisions. A downloaded record contains this data too. Keep exports private. Team templates in the browser contain roles and tasks. They omit the contextual handoff and specialist instructions.
- Shut down before backing up the complete journal directory and local settings. Knuten has its own PostgreSQL data and backup needs. The app does not synchronize backups.
- Restart marks interrupted jobs failed. Retry creates a linked run. Stop prevents future results from being saved but cannot recall a network request already in progress.
- The Connections panel checks the configured model and private channels. Tryton is optional. Follow the [rehearsal guide](TRYTON-REHEARSAL.md). The sample register is for fictional suppliers only.

## Live smoke test

Use a test profile with the sample supplier register. Run `.venv/bin/python -m workroom.smoke`. The command uses a temporary journal, reads channel decisions and public GitHub organization information, and invokes the local model. It checks calculated totals, sales research and procurement outcomes without posting a message, approving a draft or issuing an order. Model responses can vary. The regular pytest suite uses isolated fixtures.
