"""Strategy 3: session liquidity sweep.

Sessions (NY time): 18:00-02:00, 02:00-08:00, 08:00-16:00.

  1. A new session sweeps the high or low of the previous session
     (detected on 5m candles, or 15m if 5m is not supplied).
     High swept -> sell. Low swept -> buy. Both swept first -> skip.
  2. On 1m, after the sweep: a displacement, FVG or IFVG in the reversal direction.
  3. Entry when price returns into that area (latest 1m candle touches it).
  4. The RR (1:2 / 1:3) must be achievable (see risk.choose_rr).
"""
from __future__ import annotations

from ..config import Config, DEFAULT
from ..patterns import find_fvgs, find_ifvgs, sweep
from ..risk import Direction
from ..sessions import current_session, previous_session
from .base import (
    MarketData, Signal, displacement_zones, extreme_since, index_at_or_after, latest_touched,
)

NAME = "S3"


def evaluate(data: MarketData, cfg: Config = DEFAULT) -> Signal | None:
    win = current_session(data.now, cfg)
    if win is None:
        return None
    prev = previous_session(win, cfg)

    tf = "5m" if data.get("5m") else "15m"
    tf_candles = data.get(tf)
    m1 = data.get("1m")
    if not tf_candles or len(m1) < 10:
        return None

    prev_c = [c for c in tf_candles if prev.start <= c.time < prev.end]
    if not prev_c:
        return None
    p_high, p_low = max(c.high for c in prev_c), min(c.low for c in prev_c)

    # 1. first candle of the new session that takes out the previous session's range
    swept, sweep_candle = None, None
    for c in (c for c in tf_candles if win.start <= c.time <= data.now):
        s = sweep(c, p_high, p_low)
        if s == "both":
            return None
        if s:
            swept, sweep_candle = s, c
            break
    if swept is None:
        return None
    direction = Direction.SELL if swept == "high" else Direction.BUY
    side = "bearish" if direction is Direction.SELL else "bullish"

    start = index_at_or_after(m1, sweep_candle.time)
    if start is None:
        return None

    # 2. displacement / FVG / IFVG in the reversal direction after the sweep
    zones = [
        z for z in find_fvgs(m1) + find_ifvgs(m1) + displacement_zones(m1, side, cfg)
        if z.side == side and z.index >= start
    ]
    # 3. price returns into the area
    zone = latest_touched(zones, m1)
    if zone is None:
        return None

    inval = extreme_since(m1, start, direction)
    return Signal(
        strategy=NAME,
        direction=direction,
        entry=data.price,
        invalidation=inval,
        zone=zone,
        key=f"{NAME}:{direction.value}:{win.start.isoformat()}",
        reason=f"{win.session.value} swept previous session {swept}; retrace into {zone.kind}",
    )
