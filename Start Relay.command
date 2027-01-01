#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
url=http://127.0.0.1:8765/
# Optional local launcher provisioned by the operator, never from the checkout.
launcher="${RELAY_HOME:-$HOME/.relay}/start-knuten"
if [[ -x "$launcher" ]]; then
  "$launcher" || echo "Knuten is unavailable. Saved work and invoice reviews remain accessible."
fi
ready() { curl -fsS --max-time 2 "${url}api/reviews/sample/1" 2>/dev/null | grep -q '"id":"sample"'; }
if ! ready; then
  if [[ ! -x .venv/bin/python ]]; then
    python=$(command -v python3.12 || command -v python3 || true)
    if [[ -z "$python" ]] || ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
      echo 'Install Python 3.12 or newer and open Start Relay.command again.'
      exit 1
    fi
    "$python" -m venv .venv
  fi
  if ! .venv/bin/python -c 'from mcp import Client; from mcp.server.mcpserver import MCPServer; import uvicorn, fastapi, httpx' 2>/dev/null; then
    .venv/bin/python -m pip install -r requirements.txt
  fi
  mkdir -p data
  pid=$(.venv/bin/python - <<'PYTHON'
import subprocess, sys
with open("data/cutover.log", "w") as log:
    proc = subprocess.Popen([sys.executable, "-m", "cutover"], start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    print(proc.pid)
PYTHON
)
  for i in {1..50}; do
    if ready; then break; fi
    sleep .2
  done
  if ! ready || ! kill -0 $pid 2>/dev/null; then
    cat data/cutover.log
    exit 1
  fi
  echo "$pid" > data/cutover.pid
fi
if ! curl -fsS --max-time 3 "${url}" | grep -q 'welcome.js' ||
    [[ "$(curl -sS --max-time 3 -o /dev/null -w '%{http_code}' "${url}api/work/jobs")" != 401 ]]; then
  echo "An older Relay server is running. Use Stop Relay.command before starting the workspace."
  exit 1
fi
echo "KaryaTrail is running at ${url}"
setup="${RELAY_CUTOVER_DIR:-$HOME/.relay-cutover}/owner-setup.txt"
if [[ -f "$setup" ]]; then
  echo "Open the highlighted setup file and paste its one-time code into the account form."
  open -R "$setup"
  open "${url}signin#join"
else
  open "${url}"
fi
