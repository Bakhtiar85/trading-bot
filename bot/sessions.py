"""New York time, trading day, liquidity sessions and key candles.

All datetimes passed in must be timezone-aware. The MT5 adapter is responsible
for converting broker server time to UTC before it reaches this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from .config import Config, DEFAULT


class Session(str, Enum):
    ASIA = "asia"  # 18:00-02:00
    LONDON = "london"  # 02:00-08:00
    NEWYORK = "newyork"  # 08:00-16:00


@dataclass(frozen=True)
class SessionWindow:
    session: Session
    start: datetime
    end: datetime


def to_ny(dt: datetime, cfg: Config = DEFAULT) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return dt.astimezone(ZoneInfo(cfg.timezone))


def _at(day: datetime, hour: int) -> datetime:
    return day.replace(hour=hour, minute=0, second=0, microsecond=0)


def trading_day_start(now: datetime, cfg: Config = DEFAULT) -> datetime:
    """Most recent 18:00 NY at or before `now` (start of the trading day)."""
    local = to_ny(now, cfg)
    start = _at(local, cfg.day_start_hour)
    if local < start:
        start -= timedelta(days=1)
    return start


def trading_day_key(now: datetime, cfg: Config = DEFAULT) -> str:
    return trading_day_start(now, cfg).strftime("%Y-%m-%dT%H:%M")


def in_no_trade_window(now: datetime, cfg: Config = DEFAULT) -> bool:
    h = to_ny(now, cfg).hour
    return cfg.no_trade_start_hour <= h < cfg.no_trade_end_hour


def _fri_close(local: datetime, cfg: Config) -> datetime:
    return _at(local - timedelta(days=local.weekday() - 4), cfg.weekend_close_hour)


def weekend_closed(now: datetime, cfg: Config = DEFAULT) -> bool:
    """Live gold is shut from Friday `weekend_close_hour` to Sunday `day_start_hour` (NY time)."""
    if not cfg.weekend_guard:
        return False
    local = to_ny(now, cfg)
    wd = local.weekday()  # Mon=0 ... Sun=6
    return (wd == 4 and local.hour >= cfg.weekend_close_hour) or wd == 5 or (wd == 6 and local.hour < cfg.day_start_hour)


def weekend_flatten_due(now: datetime, cfg: Config = DEFAULT) -> bool:
    """True from a few minutes before the Friday close through the weekend: open trades must go."""
    if not cfg.weekend_guard:
        return False
    if weekend_closed(now, cfg):
        return True
    local = to_ny(now, cfg)
    return local.weekday() == 4 and local >= _fri_close(local, cfg) - timedelta(minutes=cfg.weekend_flat_minutes)


def current_session(now: datetime, cfg: Config = DEFAULT) -> SessionWindow | None:
    """Liquidity session containing `now`, or None inside the 16:00-18:00 gap."""
    local = to_ny(now, cfg)
    h = local.hour
    if h >= cfg.asia_start:
        s = _at(local, cfg.asia_start)
        return SessionWindow(Session.ASIA, s, _at(local + timedelta(days=1), cfg.london_start))
    if h < cfg.london_start:
        s = _at(local - timedelta(days=1), cfg.asia_start)
        return SessionWindow(Session.ASIA, s, _at(local, cfg.london_start))
    if h < cfg.newyork_start:
        return SessionWindow(Session.LONDON, _at(local, cfg.london_start), _at(local, cfg.newyork_start))
    if h < cfg.newyork_end:
        return SessionWindow(Session.NEWYORK, _at(local, cfg.newyork_start), _at(local, cfg.newyork_end))
    return None


def previous_session(win: SessionWindow, cfg: Config = DEFAULT) -> SessionWindow:
    """The session that ended when `win` started."""
    prev_end = win.start
    if win.session is Session.LONDON:
        return SessionWindow(Session.ASIA, _at(prev_end - timedelta(days=1), cfg.asia_start), prev_end)
    if win.session is Session.NEWYORK:
        return SessionWindow(Session.LONDON, _at(prev_end, cfg.london_start), prev_end)
    # Asia follows New York; the 16:00-18:00 gap sits between them.
    return SessionWindow(Session.NEWYORK, _at(prev_end - timedelta(hours=2), cfg.newyork_start), _at(prev_end - timedelta(hours=2), cfg.newyork_end))


def is_key_candle_open(candle_open: datetime, cfg: Config = DEFAULT) -> bool:
    """True if a 1H candle opening at `candle_open` is a strategy-2 key candle."""
    local = to_ny(candle_open, cfg)
    return local.minute == 0 and local.hour in cfg.key_candle_hours
