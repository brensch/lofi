#!/usr/bin/env bash
# Serve the symbolic-harvest A/B listening gallery over the local network /
# Tailscale. Binds 0.0.0.0 so it is reachable at the tailnet host, same as the
# mesh lab. Usage: serve.sh [port]
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
GALLERY="$REPO/target/phrase-lab/gallery"
PORT="${1:-8899}"
LOG="$REPO/target/phrase-lab/gallery-server.log"

mkdir -p "$GALLERY"
cp "$REPO/tools/phrase-lab/gallery.html" "$GALLERY/index.html"

# Kill any prior server on this port.
pkill -f "http.server $PORT" 2>/dev/null || true
pkill -f "gallery_server.py" 2>/dev/null || true
sleep 1

nohup python3 "$REPO/tools/phrase-lab/gallery_server.py" "$GALLERY" "$PORT" > "$LOG" 2>&1 &
echo "gallery server pid $! on 0.0.0.0:$PORT -> $LOG"
# WSL is NAT-mode: the tailnet reaches this via the Windows-side rule
#   tailscale.exe serve --bg --https 10000 http://127.0.0.1:8899
echo "open: https://schbox.tail3752a2.ts.net:10000/"
disown
