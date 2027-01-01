#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
if [[ ! -x .venv/bin/python ]]; then
  echo 'Open Start Relay.command to finish installing KaryaTrail first.'
  exit 1
fi
echo 'Reset a local KaryaTrail password. This signs the account out of all workspaces.'
exec .venv/bin/python -m workroom.identity reset-password
