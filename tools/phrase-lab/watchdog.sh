#!/usr/bin/env bash
# Keep the overnight phrase-mining stack alive: the ACE-Step server, the miner
# loop, and the gallery web server. Checks every 2 minutes and self-heals.
# Launch detached:  nohup bash tools/phrase-lab/watchdog.sh >/dev/null 2>&1 &
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PORT="${1:-8899}"
WLOG="$REPO/target/phrase-lab/watchdog.log"

log() { echo "$(date '+%F %T') $*" >> "$WLOG"; }
log "watchdog started (port $PORT)"

while true; do
  miner_up=$(pgrep -f "mine.py --forever" >/dev/null && echo 1 || echo 0)
  ace_up=$(curl -s -m3 http://127.0.0.1:8001/v1/models >/dev/null 2>&1 && echo 1 || echo 0)
  srv_up=$(curl -s -m3 http://127.0.0.1:"$PORT"/ >/dev/null 2>&1 && echo 1 || echo 0)

  if [ "$miner_up" = "0" ]; then
    log "miner down -> relaunching (run.sh will start ACE if needed)"
    bash "$REPO/tools/phrase-lab/run.sh" >> "$WLOG" 2>&1
  elif [ "$ace_up" = "0" ]; then
    log "ACE down while miner up -> restarting miner so it respawns ACE"
    pkill -f "mine.py --forever" 2>/dev/null; sleep 3
    pkill -f "acestep-api" 2>/dev/null; sleep 3
    bash "$REPO/tools/phrase-lab/run.sh" >> "$WLOG" 2>&1
  fi

  if [ "$srv_up" = "0" ]; then
    log "gallery server down -> restarting"
    bash "$REPO/tools/phrase-lab/serve.sh" "$PORT" >> "$WLOG" 2>&1
  fi

  sleep 120
done
