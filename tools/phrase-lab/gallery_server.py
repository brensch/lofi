#!/usr/bin/env python3
"""Gallery web server: static files plus a tiny vote endpoint.

POST /vote  {"id": "<entry id>", "verdict": "up"|"down", "note": "..."}
appends one line to votes.jsonl next to the gallery. The votes are the sparse
human ground truth used to calibrate the automatic fidelity metric.
GET /votes.jsonl serves the collected votes back (the page shows your own
verdicts). Everything else is plain static file serving from the gallery dir.
"""

from __future__ import annotations

import json
import sys
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GALLERY = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8899
VOTES = GALLERY / "votes.jsonl"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(GALLERY), **kwargs)

    def do_POST(self):  # noqa: N802 (stdlib naming)
        if self.path != "/vote":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length))
            record = {
                "ts": int(time.time()),
                "id": str(body["id"])[:128],
                "verdict": "up" if body.get("verdict") == "up" else "down",
                "note": str(body.get("note", ""))[:500],
            }
        except (ValueError, KeyError, json.JSONDecodeError):
            self.send_error(400)
            return
        with VOTES.open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # keep the log quiet; the watchdog polls /
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
