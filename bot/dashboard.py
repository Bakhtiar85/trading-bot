"""Read-only web dashboard for the trader.

  python -m bot.dashboard                      # 127.0.0.1:8012, needs DASH_PASSWORD in .env
  python -m bot.dashboard --host 0.0.0.0       # listen on all interfaces

Serves the static page in ./dashboard and a small JSON API built from the
journal folder written by the bot. It never writes anything and never talks to
the exchange. Everything except /healthz needs the password (HTTP Basic).

/healthz is open and returns no trading data, only whether the bot is alive:
200 when the heartbeat is fresh, 503 when it is stale. Point an uptime monitor
at it.
"""
from __future__ import annotations

import argparse
import base64
import hmac
import json
import logging
import os
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import DEFAULT
from .journal import Journal, summarize
from .runner import ROOT, load_env

log = logging.getLogger("dashboard")
STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}


def status_with_age(journal: Journal) -> dict:
    st = journal.read_status()
    if not st:
        return {"alive": False, "age_seconds": None, "note": "No status yet. Has the bot been started?"}
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(st["updated"])).total_seconds()
    return {**st, "age_seconds": round(age), "alive": age <= DEFAULT.heartbeat_stale_seconds}


def make_server(host: str, port: int, data_dir: str | Path, user: str, password: str | None,
                static_dir: str | Path | None = None) -> ThreadingHTTPServer:
    journal = Journal(data_dir)
    static = Path(static_dir or ROOT / "dashboard")
    expected = None if password is None else "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        server_version = "GoldBotDashboard"

        def log_message(self, fmt, *args):  # quiet: no per-request noise, never log credentials
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _authorized(self) -> bool:
            if expected is None:
                return True
            return hmac.compare_digest(self.headers.get("Authorization", ""), expected)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                st = status_with_age(journal)
                return self._json({"ok": bool(st.get("alive")), "age_seconds": st.get("age_seconds")},
                                  200 if st.get("alive") else 503)
            if not self._authorized():
                return self._send(401, b"Authentication required", "text/plain; charset=utf-8",
                                  {"WWW-Authenticate": 'Basic realm="Gold bot dashboard"'})
            if path in STATIC:
                f = static / STATIC[path]
                if not f.is_file():
                    return self._send(404, b"Not found", "text/plain; charset=utf-8")
                return self._send(200, f.read_bytes(), TYPES[f.suffix])
            if path == "/api/status":
                return self._json(status_with_age(journal))
            if path == "/api/summary":
                return self._json(summarize(journal.trades()))
            if path == "/api/trades":
                return self._json(list(reversed(journal.trades()))[:200])  # newest first
            if path == "/api/events":
                return self._json(journal.events(100, skipped=False))
            if path == "/api/skips":
                return self._json(journal.skip_counts())
            self._send(404, b"Not found", "text/plain; charset=utf-8")

        def do_POST(self):  # noqa: N802
            self._send(405, b"Read-only", "text/plain; charset=utf-8", {"Allow": "GET"})

        do_PUT = do_DELETE = do_PATCH = do_POST

    return ThreadingHTTPServer((host, port), Handler)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 only if no reverse proxy is in front")
    ap.add_argument("--port", type=int, default=8012)
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--no-auth", action="store_true", help="DANGEROUS: serve without a password")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    load_env(ROOT / ".env")
    user = os.environ.get("DASH_USER", "trader")
    password = os.environ.get("DASH_PASSWORD", "")
    if args.no_auth:
        password = None
        log.warning("running WITHOUT a password: anyone with the link can see the balance and trades")
    elif not password:
        log.error("set DASH_PASSWORD in .env (and optionally DASH_USER, default 'trader'), or use --no-auth")
        return 2

    srv = make_server(args.host, args.port, args.data_dir, user, password)
    log.info("dashboard on http://%s:%d  (data: %s)", args.host, args.port, args.data_dir)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
