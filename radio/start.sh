#!/usr/bin/env bash
# Starts the ACE Music service and the radio's page, and opens it. Ctrl+C ends the page only:
# the models go on until `acemusic service stop` or the page's own button.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

page=http://127.0.0.1:23790/radio
needed=13000 # MiB the models use, roughly, on an RTX 5070 Ti.

answers() { curl -s -o /dev/null -m 2 "$1"; }
show() { xdg-open "$page" >/dev/null 2>&1 || echo "Open $page"; }

if ! answers http://127.0.0.1:23765/api/info; then
  if free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -n1) &&
    [[ $free =~ ^[0-9]+$ ]] && ((free < needed)); then
    echo "Only $free MiB of the GPU are free and the models need about $needed."
    echo "Loading them now may fail, or stop what is using the GPU."
    read -r -p "Load them anyway? [y/N] " reply || reply=
    [[ $reply == [yYsS]* ]] || exit 1
  fi
fi
# From here it would take this checkout's .venv, which may lack the GPU libraries, and its own library.
(cd ~ && acemusic service start)

if answers "$page"; then
  echo "The radio is running already."
  show
  exit
fi
(
  for _ in {1..40}; do
    answers "$page" && show && break
    sleep 0.25
  done
) &
python=.venv/bin/python
[[ -x $python ]] || python=python3
exec "$python" -m radio "$@"
