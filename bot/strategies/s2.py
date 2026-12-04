"""Strategy 2: sweep of a key 1H candle (02:00, 09:00, 13:00 NY).

  1. The 1H candle right after a key candle sweeps its high or low.
     High swept -> sell setup. Low swept -> buy setup. Both -> skip.
  2. On 1m, after the sweep: a valid MSS in the reversal direction.
  3. A displacement in the reversal direction, and an FVG / IFVG / Breaker
     formed on or before the MSS.
  4. Entry when price returns into that zone (the latest 1m candle touches it).
  5. The RR (1:2 / 1:3) must be achievable, otherwise no trade (see risk.choose_rr).

The setup is valid from the end of the key candle until cfg.setup_valid_hours later.
"""
from __future__ import annotations

from datetime import timedelta

from ..config import Config, DEFAULT
from ..patterns import find_displacements, sweep
from ..risk import Direction
from ..sessions import is_key_candle_open
from ..structure import Candle, last_mss
from .base import (
    MarketData, Signal, aligned_zones, extreme_since, index_at_or_after, latest_touched,
)

NAME = "S2"


def _key_candle(h1, now):
    for c in reversed(h1):
        if is_key_candle_open(c.time):
            return c
    return None


def evaluate(data: MarketData, cfg: Config = DEFAULT) -> Signal | None:
    h1, m1 = data.get("1H"), data.get("1m")
    if not h1 or len(m1) < 10:
        return None
    key = _key_candle(h1, data.now)
    if key is None:
        return None
    key_end = key.time + timedelta(hours=1)
    if not (key_end <= data.now < key_end + timedelta(hours=cfg.setup_valid_hours)):
        return None

    # 1. the next hour sweeps the key candle (built from 1m candles so it works mid-hour)
    hour = [c for c in m1 if key_end <= c.time < key_end + timedelta(hours=1)]
    if not hour:
        return None
    synth = Candle(key_end, hour[0].open, max(c.high for c in hour), min(c.low for c in hour), hour[-1].close)
    swept = sweep(synth, key.high, key.low)
    if swept in (None, "both"):
        return None
    direction = Direction.SELL if swept == "high" else Direction.BUY
    side = "bearish" if direction is Direction.SELL else "bullish"

    sweep_idx = index_at_or_after(m1, key_end)
    if sweep_idx is None:
        return None

    # 2. MSS in the reversal direction after the sweep
    mss = last_mss(m1, max_age=len(m1) - sweep_idx, cfg=cfg)
    if mss is None or mss.direction != side or mss.index < sweep_idx:
        return None

    # 3. displacement in reversal + a zone formed on/before the MSS
    if not any(s == side and i >= sweep_idx for i, s in find_displacements(m1, cfg)):
        return None
    zones = [z for z in aligned_zones(m1, side, cfg) if sweep_idx <= z.index <= mss.index]

    # 4. price returns into the zone
    zone = latest_touched(zones, m1, after=mss.index)
    if zone is None:
        return None

    inval = extreme_since(m1, sweep_idx, direction)
    return Signal(
        strategy=NAME,
        direction=direction,
        entry=data.price,
        invalidation=inval,
        zone=zone,
        key=f"{NAME}:{direction.value}:{key.time.isoformat()}",
        reason=f"key candle {key.time:%H:%M} {swept} swept; 1m MSS; retrace into {zone.kind}",
    )
