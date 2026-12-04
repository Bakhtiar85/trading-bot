"""Trade journal and status files: what the dashboard reads.

Plain files in one folder (default ./data), so the bot and the dashboard run as
separate processes and neither can break the other:

  status.json    latest heartbeat (overwritten every cycle)
  trades.jsonl   one line per trade event: "open" then, later, "close"
  events.jsonl   skipped setups, halts and errors
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import Config, DEFAULT
from .sessions import trading_day_key


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Journal:
    def __init__(self, folder: str | Path):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- low level
    def _append(self, name: str, rec: dict) -> None:
        with open(self.dir / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def _read(self, name: str) -> list[dict]:
        p = self.dir / name
        if not p.exists():
            return []
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # a half-written last line must never break the reader
        return out

    # ---------------------------------------------------------------- status
    def write_status(self, status: dict) -> None:
        status = {**status, "updated": now_iso(), "pid": os.getpid()}
        tmp = self.dir / "status.json.tmp"
        tmp.write_text(json.dumps(status), encoding="utf-8")
        os.replace(tmp, self.dir / "status.json")  # atomic: readers never see half a file

    def read_status(self) -> dict | None:
        p = self.dir / "status.json"
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def baseline(self, wallet: float) -> float:
        """Wallet balance when tracking began. Stored so a restart keeps the virtual balance."""
        p = self.dir / "baseline.json"
        try:
            return float(json.loads(p.read_text(encoding="utf-8"))["wallet"])
        except (OSError, ValueError, KeyError):
            p.write_text(json.dumps({"wallet": wallet}), encoding="utf-8")
            return wallet

    # ---------------------------------------------------------------- trades
    def record_open(self, rec: dict) -> None:
        self._append("trades.jsonl", {"type": "open", "time": now_iso(), **rec})

    def record_close(self, trade_id: str, **rec) -> None:
        self._append("trades.jsonl", {"type": "close", "id": trade_id, "time": now_iso(), **rec})

    def trades(self) -> list[dict]:
        """Open and close records merged per trade id, oldest first."""
        merged: dict[str, dict] = {}
        order: list[str] = []
        for r in self._read("trades.jsonl"):
            tid = r.get("id")
            if r.get("type") == "open":
                merged[tid] = {k: v for k, v in r.items() if k != "type"}
                order.append(tid)
            elif r.get("type") == "close" and tid in merged:
                merged[tid].update(
                    exit=r.get("exit"), pnl=r.get("pnl"), outcome=r.get("outcome"), closed_at=r.get("time"))
        return [merged[t] for t in order]

    def unclosed(self) -> dict | None:
        """Most recent real (non dry-run) trade that has no close record yet."""
        for t in reversed(self.trades()):
            if not t.get("dry_run") and t.get("pnl") is None:
                return t
        return None

    # ---------------------------------------------------------------- events
    def record_event(self, kind: str, message: str, **extra) -> None:
        self._append("events.jsonl", {"time": now_iso(), "kind": kind, "message": message, **extra})

    def events(self, limit: int = 100) -> list[dict]:
        return self._read("events.jsonl")[-limit:][::-1]  # newest first


def summarize(trades: list[dict], cfg: Config = DEFAULT, now: datetime | None = None) -> dict:
    """Numbers for the dashboard header and equity curve (closed trades only)."""
    closed = [t for t in trades if t.get("pnl") is not None]
    wins = [t for t in closed if t["pnl"] > 0]
    total = sum(t["pnl"] for t in closed)
    cum, curve = 0.0, []
    for t in closed:
        cum += t["pnl"]
        curve.append({"t": t.get("closed_at"), "pnl": round(cum, 2)})
    by_strategy: dict[str, dict] = {}
    for t in closed:
        s = by_strategy.setdefault(t["strategy"], {"trades": 0, "wins": 0, "pnl": 0.0})
        s["trades"] += 1
        s["wins"] += 1 if t["pnl"] > 0 else 0
        s["pnl"] = round(s["pnl"] + t["pnl"], 2)
    today_key = trading_day_key(now or datetime.now(timezone.utc), cfg)
    today = [t for t in closed if t.get("closed_at") and trading_day_key(datetime.fromisoformat(t["closed_at"]), cfg) == today_key]
    rrs = [t["rr"] for t in trades if t.get("rr")]
    return {
        "trades_total": len(trades),
        "trades_closed": len(closed),
        "wins": len(wins),
        "losses": len(closed) - len(wins),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "total_pnl": round(total, 2),
        "today_pnl": round(sum(t["pnl"] for t in today), 2),
        "avg_planned_rr": round(sum(rrs) / len(rrs), 2) if rrs else None,
        "by_strategy": by_strategy,
        "equity_curve": curve,
    }
