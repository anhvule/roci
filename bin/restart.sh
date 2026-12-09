#!/bin/sh
# Restart Roci on this machine: bin/stop.sh, then bin/start.sh. Worker sessions keep running and the
# restarted runner re-attaches to them. The core's restart service (core/roci/runtime/restart.py)
# starts this in its own hc terminal `roci-restart` (--rm) once nothing in flight would be lost, so
# it survives the stop of `roci-core`. Safe to run by hand too.
# Env: ROCI_CONFIG, ROCI_MACHINE, HC (as start.sh / stop.sh).
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
STATE=$(python3 "$DIR/roci_env.py" 2>/dev/null | sed -n "s/^ROCI_STATE_DIR=//p" | tr -d "'")
LOG_DIR=${ROCI_LOG_DIR:-${STATE:-$HOME/.roci}/logs}
mkdir -p "$LOG_DIR"
{
  echo "--- $(date '+%Y-%m-%d %H:%M:%S') restart"
  sleep 1
  sh "$DIR/stop.sh" || echo "restart.sh: stop.sh exited $?"
  sh "$DIR/start.sh"
  echo "restart.sh: start.sh exited $?"
} >>"$LOG_DIR/restart.log" 2>&1
