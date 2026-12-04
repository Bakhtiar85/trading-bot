"""Strategy 1: daily bias + higher-timeframe FVG + 1H rejection + 1m/3m MSS.

Steps (all must hold):
  1. Bias: 1W, 1D and 4H trends agree.
  2. Price is inside an FVG on 1D or 4H that matches the bias direction.
  3. The latest closed 1H candle touches that FVG and is a rejection candle
     (Doji, or an engulfing candle in the bias direction).
  4. On 3m or 1m, a fresh MSS in the bias direction, together with an FVG,
     IFVG or Breaker Block in the same direction formed around the MSS.
Then enter at market.

Note: the document lists sweeps of the weekly/daily/4H high-low as extra
contexts. The entry process itself requires the FVG, so sweeps are not
needed to trigger and are not checked here.
"""
from __future__ import annotations

from ..config import Config, DEFAULT
from ..patterns import find_fvgs, rejection
from ..structure import daily_bias, last_mss
from .base import (
    MarketData, Signal, aligned_zones, direction_of, mss_invalidation,
)

NAME = "S1"


def evaluate(data: MarketData, cfg: Config = DEFAULT) -> Signal | None:
    side = daily_bias(data.get("1W"), data.get("1D"), data.get("4H"), cfg)
    if side is None:
        return None
    direction = direction_of(side)

    # 2. price inside a matching 1D / 4H FVG
    htf_zone = None
    htf_tf = None
    for tf in ("1D", "4H"):
        candles = data.get(tf)
        recent = [z for z in find_fvgs(candles) if z.index >= len(candles) - cfg.htf_fvg_lookback]
        for z in reversed(recent):
            if z.side == side and z.low <= data.price <= z.high:
                htf_zone, htf_tf = z, tf
                break
        if htf_zone:
            break
    if htf_zone is None:
        return None

    # 3. 1H rejection candle touching the zone
    h1 = data.get("1H")
    if not h1 or not htf_zone.touched_by(h1[-1]):
        return None
    allowed = {"doji", "bullish_engulfing" if side == "bullish" else "bearish_engulfing"}
    rej = rejection(h1, cfg)
    if rej not in allowed:
        return None

    # 4. MSS + confirmation on 3m or 1m
    for tf in ("3m", "1m"):
        candles = data.get(tf)
        if len(candles) < 10:
            continue
        mss = last_mss(candles, cfg=cfg)
        if mss is None or mss.direction != side:
            continue
        near = [z for z in aligned_zones(candles, side, cfg) if abs(z.index - mss.index) <= cfg.mss_confirm_window]
        if not near:
            continue
        zone = max(near, key=lambda z: z.index)
        inval = mss_invalidation(candles, mss, direction, cfg)
        return Signal(
            strategy=NAME,
            direction=direction,
            entry=data.price,
            invalidation=inval,
            zone=zone,
            key=f"{NAME}:{direction.value}:{candles[mss.index].time.isoformat()}",
            reason=f"bias {side}; {htf_tf} FVG; 1H {rej}; {tf} MSS + {zone.kind}",
        )
    return None
