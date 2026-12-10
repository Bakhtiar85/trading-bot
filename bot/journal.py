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
                    exit=r.get("exit"), pnl=r.get("pnl"), outcome=r.get("outcome"), closed_at=r.get("time"),
                    fees=r.get("fees"), gross_pnl=r.get("gross_pnl"),
                    exit_slip=r.get("exit_slip"), entry_slip=r.get("entry_slip"))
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

    def events(self, limit: int = 100, skipped: bool = True) -> list[dict]:
        """Newest first. `skipped=False` leaves out the many 'skipped setup' lines (alerts only)."""
        rows = self._read("events.jsonl")
        if not skipped:
            rows = [e for e in rows if e.get("kind") != "skipped"]
        return rows[-limit:][::-1]

    def skip_counts(self, cfg: Config = DEFAULT, now: datetime | None = None) -> dict:
        """How often each skip reason happened: today (trading day from 18:00 NY) and all time."""
        return count_skips(self._read("events.jsonl"), cfg, now)


def count_skips(events: list[dict], cfg: Config = DEFAULT, now: datetime | None = None) -> dict:
    """Skipped-setup lines hold one or more reasons separated by ';'. Count each reason."""
    today_key = trading_day_key(now or datetime.now(timezone.utc), cfg)
    total: dict[str, int] = {}
    today: dict[str, int] = {}
    for e in events:
        if e.get("kind") != "skipped":
            continue
        is_today = bool(e.get("time")) and trading_day_key(datetime.fromisoformat(e["time"]), cfg) == today_key
        for reason in (r.strip() for r in str(e.get("message", "")).split(";")):
            if reason:
                total[reason] = total.get(reason, 0) + 1
                if is_today:
                    today[reason] = today.get(reason, 0) + 1
    rows = [{"reason": r, "today": today.get(r, 0), "total": n} for r, n in total.items()]
    rows.sort(key=lambda x: (-x["total"], x["reason"]))
    return {"rows": rows}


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
    losses = [t for t in closed if t["pnl"] <= 0]
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = -sum(t["pnl"] for t in losses)
    avg_win = gross_win / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    outcomes: dict[str, int] = {}
    for t in closed:
        outcomes[t.get("outcome") or "closed"] = outcomes.get(t.get("outcome") or "closed", 0) + 1
    costed = [t for t in closed if t.get("fees") is not None]  # trades recorded since fee tracking began
    exit_slips = [t["exit_slip"] for t in closed if t.get("exit_slip") is not None]
    entry_slips = [t["entry_slip"] for t in closed if t.get("entry_slip") is not None]
    return {
        "costed_trades": len(costed),
        "total_fees": round(sum(t["fees"] for t in costed), 2),
        "avg_fee": round(sum(t["fees"] for t in costed) / len(costed), 2) if costed else None,
        "gross_pnl": round(sum(t["pnl"] + t["fees"] for t in costed), 2) if costed else None,
        "avg_exit_slip": round(sum(exit_slips) / len(exit_slips), 3) if exit_slips else None,
        "avg_entry_slip": round(sum(entry_slips) / len(entry_slips), 3) if entry_slips else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "realized_rr": round(avg_win / avg_loss, 2) if avg_win and avg_loss else None,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "expectancy": round(total / len(closed), 2) if closed else None,
        "outcomes": outcomes,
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
