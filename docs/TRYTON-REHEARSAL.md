# Rehearse a purchase in Tryton

The optional adapter saves a single draft purchase in a disposable local Tryton company. It reads back the amount, currency, supplier name, vendor reference and draft status. A successful result proves the test draft round-tripped. It cannot establish that a real supplier exists or that a production ERP would accept it.

Install the adapter separately from the main Python environment. Use a new folder on the machine running Relay.

```sh
python3.12 -m venv "$HOME/.relay/tryton"
"$HOME/.relay/tryton/bin/python" -m pip install -r workroom/requirements-tryton.txt
```

Alternatively set `RELAY_TRYTON_PYTHON` to the absolute path of a dedicated interpreter before launching Relay. The Connections panel reports interpreter presence. The rehearsal itself tests the modules.

1. Follow the supplier setup in the workspace guide. Open Procurement and load the sample quotes.
2. Choose **Check offers**. Aster Tools should qualify at ₹45,000. Review the exclusions and select **Rehearse in Tryton**.
3. Check that Tryton reports a draft with supplier V01 and amount ₹45,000. On a slow drive the first rehearsal can take a minute.
4. Open the original request to check the quote evidence. Reviewing a draft and issuing an order are separate operations. Relay does not issue orders.

The adapter sets the database to an in-memory SQLite instance. It models the entire quote as one line, with no item-level tax breakdown. The folder and order are discarded when the process exits. Keep production credentials out of this environment.
