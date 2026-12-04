"""ICT-style pattern detectors: FVG, IFVG, displacement, order/breaker blocks,
rejection candles and liquidity sweeps.

Thresholds the document does not define (displacement size, doji ratio) come
from Config and are assumptions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

from .config import Config, DEFAULT
from .structure import Candle

Side = Literal["bullish", "bearish"]


@dataclass(frozen=True)
class Zone:
    kind: str  # "fvg" | "ifvg" | "breaker"
    side: Side  # direction a trade from this zone would take
    low: float
    high: float
    index: int  # candle index the zone is anchored to

    def touched_by(self, c: Candle) -> bool:
        return c.low <= self.high and c.high >= self.low


# --- Fair value gaps ---------------------------------------------------------
def find_fvgs(candles: Sequence[Candle]) -> list[Zone]:
    """Three-candle imbalance. Anchored to the middle candle."""
    out: list[Zone] = []
    for i in range(1, len(candles) - 1):
        a, c = candles[i - 1], candles[i + 1]
        if a.high < c.low:
            out.append(Zone("fvg", "bullish", a.high, c.low, i))
        elif a.low > c.high:
            out.append(Zone("fvg", "bearish", c.high, a.low, i))
    return out


def find_ifvgs(candles: Sequence[Candle]) -> list[Zone]:
    """An FVG that a later candle BODY-closes through; it flips role.

    A bullish FVG closed below -> bearish IFVG (resistance).
    A bearish FVG closed above -> bullish IFVG (support).
    """
    out: list[Zone] = []
    for z in find_fvgs(candles):
        for j in range(z.index + 2, len(candles)):
            close = candles[j].close
            if z.side == "bullish" and close < z.low:
                out.append(Zone("ifvg", "bearish", z.low, z.high, j))
                break
            if z.side == "bearish" and close > z.high:
                out.append(Zone("ifvg", "bullish", z.low, z.high, j))
                break
    return out


# --- Displacement ------------------------------------------------------------
def is_displacement(candles: Sequence[Candle], i: int, cfg: Config = DEFAULT) -> Side | None:
    """Big, one-sided candle: body much larger than recent average and mostly body."""
    start = max(0, i - cfg.displacement_lookback)
    prior = candles[start:i]
    if not prior:
        return None
    avg_body = sum(c.body for c in prior) / len(prior)
    c = candles[i]
    if avg_body <= 0 or c.range <= 0:
        return None
    if c.body >= cfg.displacement_body_mult * avg_body and c.body / c.range >= cfg.displacement_min_body_ratio:
        return "bullish" if c.bullish else "bearish"
    return None


def find_displacements(candles: Sequence[Candle], cfg: Config = DEFAULT) -> list[tuple[int, Side]]:
    out = []
    for i in range(len(candles)):
        side = is_displacement(candles, i, cfg)
        if side:
            out.append((i, side))
    return out


# --- Order blocks and breakers ----------------------------------------------
def find_order_blocks(candles: Sequence[Candle], cfg: Config = DEFAULT, search: int = 5) -> list[Zone]:
    """Last opposite candle before a displacement. kind is "ob"."""
    out: list[Zone] = []
    for i, side in find_displacements(candles, cfg):
        for k in range(i - 1, max(i - 1 - search, -1), -1):
            c = candles[k]
            if (side == "bullish" and c.bearish) or (side == "bearish" and c.bullish):
                out.append(Zone("ob", side, c.low, c.high, k))
                break
    return out


def find_breakers(candles: Sequence[Candle], cfg: Config = DEFAULT) -> list[Zone]:
    """An order block later broken by a fast opposite move becomes a breaker.

    Bullish OB broken down (displacement bearish closing below OB low) ->
    bearish breaker; bearish OB broken up -> bullish breaker.
    """
    out: list[Zone] = []
    for ob in find_order_blocks(candles, cfg):
        for j in range(ob.index + 1, len(candles)):
            side = is_displacement(candles, j, cfg)
            if ob.side == "bullish" and side == "bearish" and candles[j].close < ob.low:
                out.append(Zone("breaker", "bearish", ob.low, ob.high, j))
                break
            if ob.side == "bearish" and side == "bullish" and candles[j].close > ob.high:
                out.append(Zone("breaker", "bullish", ob.low, ob.high, j))
                break
    return out


# --- Rejection candles (1H, strategy 1) --------------------------------------
def rejection(candles: Sequence[Candle], cfg: Config = DEFAULT) -> str | None:
    """Label of the latest candle's rejection pattern, or None.

    Returns "doji", "bullish_engulfing" or "bearish_engulfing".
    """
    if not candles:
        return None
    c = candles[-1]
    if c.range > 0 and c.body / c.range <= cfg.doji_max_body_ratio:
        return "doji"
    if len(candles) >= 2:
        p = candles[-2]
        if (
            p.bearish and c.bullish
            and c.open <= p.close and c.close >= p.open
        ):
            return "bullish_engulfing"
        if (
            p.bullish and c.bearish
            and c.open >= p.close and c.close <= p.open
        ):
            return "bearish_engulfing"
    return None


# --- Liquidity sweeps --------------------------------------------------------
def sweep(
    c: Candle,
    level_high: float | None = None,
    level_low: float | None = None,
    require_close_back: bool = False,
) -> Literal["high", "low", "both"] | None:
    """Did candle `c` take out a prior high and/or low?

    A wick beyond the level counts. With require_close_back the candle must
    also close back inside (a stricter "stop hunt" reading).
    """
    hi = level_high is not None and c.high > level_high
    lo = level_low is not None and c.low < level_low
    if require_close_back:
        hi = hi and c.close <= level_high
        lo = lo and c.close >= level_low
    if hi and lo:
        return "both"
    if hi:
        return "high"
    if lo:
        return "low"
    return None
