#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ -f data/cutover.pid ]]; then
  pid=$(cat data/cutover.pid)
  if [[ "$pid" == <-> && "$(ps -p "$pid" -o command=)" == *" -m cutover" ]] &&
      lsof -a -p "$pid" -d cwd -Fn | grep -Fxq "n$PWD"; then
    kill -TERM "$pid"
    echo "Stopped Relay Cutover."
  fi
  rm -f data/cutover.pid
fi
