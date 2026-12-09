#!/bin/sh
# Start Roci on this machine: hc terminals that outlive the shell that started them.
#   <inst>-core          roci serve  --config <instance>   (store, loops, API, Telegram, agents)
#   <inst>-runner-<m>    roci runner --config <instance>   (leases jobs, drives sessions)
# <inst> is `[instance] name` (default `roci`: roci-core, roci-runner-<m>). The core starts only on
# the home machine (`machine` in the config); elsewhere only the runner starts.
# Labels roci=<label> roci.role=system herdr.space=<inst> herdr.tab=<name>: both sit in one fixed
# Herdr space named after the instance ("Roci") in the window (bin/name_space.py, the runner's own
# app-host call, run in the background after the start; it never blocks or fails it).
# Idempotent: a terminal that already runs is left alone; a finished one of ours is removed and
# started again. Never touches the hc core itself.
#
# Labels are fixed when a terminal starts and the window never moves a placed terminal, so a
# terminal started before it carried herdr.space=roci stays out of the space until it is started
# again: `bin/stop.sh && bin/start.sh` (worker sessions keep running; the runner re-attaches).
#
# Env: ROCI_CONFIG (default: the machine-local selector ~/.config/roci/instance, else
# ../instance/roci.toml), ROCI_MACHINE (default: `machine` in the config), HC (default hc).
set -eu

CORE=$(cd "$(dirname "$0")/.." && pwd)
ROCI_DIR=$(dirname "$CORE")   # the instance home: the folder that holds core/, instance/, packs/
HC=${HC:-hc}
ROCI="$CORE/bin/roci"

PY=$(command -v python3 || true)
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "start.sh: python3 3.11 or newer is needed on PATH" >&2
  exit 2
fi
ENV_OUT=$("$PY" "$CORE/bin/roci_env.py") || { echo "start.sh: cannot read the instance config" >&2; exit 2; }
eval "$ENV_OUT"
CONFIG=$ROCI_CONFIG
MACHINE=$ROCI_MACHINE

# "<alive|finished> <roci.role or ->", or "none" when there is no such terminal.
info() {
  "$HC" get --json "$1" 2>/dev/null | "$PY" -c '
import json, sys
try:
    raw = json.load(sys.stdin)
except ValueError:
    raw = None
if not isinstance(raw, dict) or not raw:
    print("none"); sys.exit()
labels = raw.get("labels") or {}
if isinstance(labels, list):
    out = {}
    for x in labels:
        if isinstance(x, dict):
            out[str(x.get("key"))] = str(x.get("value"))
        elif isinstance(x, str) and "=" in x:
            k, v = x.split("=", 1); out[k] = v
    labels = out
state = "finished" if raw.get("state") == "finished" else "alive"
print(state, labels.get("roci.role", "-"))
' || echo none
}

start_one() {
  name=$1; shift
  set -- $(info "$name")
  state=$1; role=${2:--}
  if [ "$state" = "alive" ]; then
    echo "$name: already running (role $role); left alone"
    return 0
  fi
  if [ "$state" = "finished" ]; then
    if [ "$role" != "system" ]; then
      echo "$name: a finished terminal without roci.role=system holds the name; not touching it" >&2
      return 1
    fi
    "$HC" rm "$name" >/dev/null
  fi
  return 2
}

launch() {
  name=$1; shift
  rc=0
  start_one "$name" || rc=$?
  [ "$rc" -eq 2 ] || return "$rc"
  "$HC" run --bg --no-parent --no-notify --name "$name" --cwd "$ROCI_DIR" \
    --label "roci=$ROCI_LABEL" --label roci.role=system --label "herdr.space=$SPACE" --label "herdr.tab=$name" \
    -- "$PY" "$ROCI" "$@" --config "$CONFIG"
  echo "$name: started"
}

SPACE=$ROCI_SPACE
SPACE_NAME=$ROCI_SPACE_NAME
URL=$ROCI_URL_LOCAL

if [ "$ROCI_IS_HOME" = "1" ]; then
  launch "$ROCI_CORE_TERM" serve
  # the runner announces itself through the API at start, so wait for the core to answer
  i=0
  until ROCI_URL=$URL "$PY" "$ROCI" now >/dev/null 2>&1; do
    i=$((i + 1))
    if [ "$i" -ge 60 ]; then
      echo "start.sh: the core does not answer at $URL after 30 s; see '$HC read $ROCI_CORE_TERM'" >&2
      exit 1
    fi
    sleep 0.5
  done
  launch "$ROCI_RUNNER_TERM" runner
else
  echo "start.sh: $MACHINE is not the home machine; starting only its runner"
  launch "$ROCI_RUNNER_TERM" runner --machine "$MACHINE"
fi
# name the space once the window has it (best effort, in the background: retries for 20 s while the
# space is not there yet, stops at once if the window is unreachable; logs to <state_dir>/logs/name-space.log)
nohup "$PY" "$CORE/bin/name_space.py" "$CONFIG" "$SPACE" "$SPACE_NAME" >/dev/null 2>&1 </dev/null &
echo "Check with: $PY $ROCI doctor --config $CONFIG"
