import base64
import json
import threading
import urllib.error
import urllib.request

import pytest

from bot.dashboard import make_server
from bot.journal import Journal


@pytest.fixture
def server(tmp_path):
    j = Journal(tmp_path)
    j.write_status({"mode": "dry-run", "price": 3600.0, "balance": 500})
    j.record_open(dict(id="S2:sell:1", strategy="S2", direction="sell", reason="why", entry=1, sl=2, tp=0, rr=2,
                       tp_pct=5, lot=0.01, dry_run=True))
    j.record_event("skipped", "S3 no proper RR")
    srv = make_server("127.0.0.1", 0, tmp_path, "trader", "secret")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", tmp_path
    srv.shutdown()
    srv.server_close()


def get(url, auth=None, method="GET"):
    req = urllib.request.Request(url, method=method)
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def test_password_required_everywhere_except_healthz(server):
    base, _ = server
    for path in ("/", "/api/status", "/api/trades", "/api/summary", "/api/events", "/api/skips", "/app.js"):
        code, _, headers = get(base + path)
        assert code == 401 and "Basic" in headers["WWW-Authenticate"], path
    assert get(base + "/api/status", "trader:wrong")[0] == 401
    assert get(base + "/api/status", "other:secret")[0] == 401


def test_api_with_password(server):
    base, _ = server
    code, body, headers = get(base + "/api/status", "trader:secret")
    st = json.loads(body)
    assert code == 200 and st["price"] == 3600.0 and st["alive"] is True
    assert headers["Cache-Control"] == "no-store"
    assert json.loads(get(base + "/api/trades", "trader:secret")[1])[0]["id"] == "S2:sell:1"
    assert json.loads(get(base + "/api/events", "trader:secret")[1]) == []  # skipped lines are counted, not listed
    skips = json.loads(get(base + "/api/skips", "trader:secret")[1])["rows"]
    assert skips[0]["reason"] == "S3 no proper RR" and skips[0]["total"] == 1
    assert json.loads(get(base + "/api/summary", "trader:secret")[1])["trades_total"] == 1


def test_static_files_served(server):
    base, _ = server
    code, body, headers = get(base + "/", "trader:secret")
    assert code == 200 and b"Gold Bot" in body and "text/html" in headers["Content-Type"]
    assert get(base + "/app.js", "trader:secret")[0] == 200
    assert get(base + "/style.css", "trader:secret")[0] == 200


def test_healthz_open_and_minimal(server):
    base, tmp = server
    code, body, _ = get(base + "/healthz")
    assert code == 200 and set(json.loads(body)) == {"ok", "age_seconds"}  # no balance, price or trades
    (tmp / "status.json").write_text(json.dumps({"updated": "2020-01-01T00:00:00+00:00"}))
    code, body, _ = get(base + "/healthz")
    assert code == 503 and json.loads(body)["ok"] is False


def test_healthz_503_when_bot_never_started(tmp_path):
    srv = make_server("127.0.0.1", 0, tmp_path, "u", "p")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert get(f"http://127.0.0.1:{srv.server_address[1]}/healthz")[0] == 503
    finally:
        srv.shutdown(); srv.server_close()


def test_read_only_and_no_path_tricks(server):
    base, _ = server
    for m in ("POST", "PUT", "DELETE"):
        assert get(base + "/api/status", "trader:secret", method=m)[0] in (405, 501)
    assert get(base + "/../bot/runner.py", "trader:secret")[0] == 404
    assert get(base + "/.env", "trader:secret")[0] == 404
    assert get(base + "/bot.log", "trader:secret")[0] == 404
