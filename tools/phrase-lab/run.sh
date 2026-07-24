#!/usr/bin/env bash
# Launch the overnight phrase-mining loop: generate lo-fi with ACE-Step, harvest
# symbolic phrases into assets/phrases/mined.jsonl. Runs until killed.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${LOFI_ANALYSIS_PYTHON:-$HOME/.cache/lofi-tools/audio-analysis/.venv/bin/python}"

# Never run two miners (the watchdog and a manual restart can race).
if pgrep -f "[m]ine.py --forever" > /dev/null; then
  echo "miner already running; not starting a second one"
  exit 0
fi
OUT="$REPO/assets/phrases/mined.jsonl"
WORK="$REPO/target/phrase-lab/runs"
LOG="$REPO/target/phrase-lab/overnight-$(date +%s).log"

mkdir -p "$(dirname "$OUT")" "$WORK" "$(dirname "$LOG")"
echo "$LOG" > "$REPO/target/phrase-lab/current-log.txt"

nohup "$VENV" "$REPO/tools/phrase-lab/mine.py" \
  --forever --start-server --bars 12 \
  --output "$OUT" --work "$WORK" > "$LOG" 2>&1 &

echo "overnight miner pid $! -> $LOG"
disown
