#!/bin/sh
# Stop Roci: end and remove the system terminals start.sh made (runner first, then core).
# Touches only <inst>-runner-<m> and <inst>-core (roci-runner-<m>, roci-core for the default
# instance), and only when they carry roci.role=system and this instance's roci label.
# Worker sessions (roci.role=worker) keep running; a restarted runner re-attaches to them.
#
# Env: ROCI_CONFIG, ROCI_MACHINE (as start.sh), HC (default hc).
set -eu

HC=${HC:-hc}
PY=$(command -v python3 || echo python3)
CORE=$(cd "$(dirname "$0")/.." && pwd)
ROCI_DIR=$(dirname "$CORE")   # the instance home: the folder that holds core/, instance/, packs/
ENV_OUT=$("$PY" "$CORE/bin/roci_env.py") || { echo "stop.sh: cannot read the instance config" >&2; exit 2; }
eval "$ENV_OUT"

role_of() {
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
role = labels.get("roci.role", "-")
print(role if labels.get("roci") == sys.argv[1] else "foreign")
' "$ROCI_LABEL" || echo none
}

stop_one() {
  name=$1
  role=$(role_of "$name")
  if [ "$role" = "none" ]; then
    echo "$name: not running"
    return 0
  fi
  if [ "$role" != "system" ]; then
    echo "$name: carries no roci.role=system with roci=$ROCI_LABEL; not touching it" >&2
    return 1
  fi
  "$HC" kill "$name" >/dev/null 2>&1 || true
  if ! "$HC" rm "$name" >/dev/null 2>&1; then
    "$HC" wait "$name" --timeout 15 >/dev/null 2>&1 || true
    "$HC" rm "$name" >/dev/null
  fi
  echo "$name: stopped"
}

rc=0
stop_one "$ROCI_RUNNER_TERM" || rc=1
if [ "$ROCI_IS_HOME" = "1" ]; then
  stop_one "$ROCI_CORE_TERM" || rc=1
fi
exit "$rc"
