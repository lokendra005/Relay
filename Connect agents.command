#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -f "$HOME/.relay-cutover/identity.db" || ! -x .venv/bin/python ]]; then
  echo 'Open Start Relay.command and finish account setup first.'
  exit 1
fi
folders=$(osascript -e 'set picked to choose folder with prompt "Connect project folders to KaryaTrail. Eligible agent replies will be shared within each project." with multiple selections allowed' \
 -e 'set paths to {}' -e 'repeat with itemRef in picked' -e 'set end of paths to POSIX path of itemRef' -e 'end repeat' \
 -e 'set AppleScript'\''s text item delimiters to linefeed' -e 'return paths as text') || exit 0
choice=$(osascript -e 'button returned of (display dialog "Back up tasks before agents start? This adds a line to ~/.zshrc for new terminals and saves eligible prompts privately on this Mac in all connected projects until completion. Existing settings stay in place if you skip." buttons {"Skip", "Enable backup"} default button "Enable backup")') || exit 0
backup_flags=()
if [[ "$choice" == "Enable backup" ]]; then
  backup_flags=(--shell --save-tasks)
fi
echo "Connecting your coding assistants. Keep this window open until setup finishes."
.venv/bin/python -m workroom.connect --install "${backup_flags[@]}" -- "${(@f)folders}"
open 'http://127.0.0.1:8765/work#connect'
