"""Shared types and helpers for the three strategies.

Strategies are stateless: each call gets a MarketData snapshot (closed candles
per timeframe + the live price) and returns a Signal or None. Deduplication of
setups is handled by the guard through `Signal.key`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

from ..config import Config, DEFAULT
from ..patterns import (
    Zone, find_breakers, find_displacements, find_fvgs, find_ifvgs,
)
from ..risk import Direction
from ..structure import MSS, Candle, find_swings


@dataclass(frozen=True)
class MarketData:
    now: datetime  # timezone-aware
    price: float  # live price
    candles: dict[str, Sequence[Candle]] = field(default_factory=dict)  # CLOSED candles, oldest first

    def get(self, tf: str) -> Sequence[Candle]:
        return self.candles.get(tf, ())


@dataclass(frozen=True)
class Signal:
    strategy: str  # "S1" | "S2" | "S3"
    direction: Direction
    entry: float
    invalidation: float  # structural level the stop must sit beyond
    zone: Zone | None
    key: str  # unique id of the setup, so it is traded once
    reason: str


def side_of(direction: Direction) -> str:
    return "bullish" if direction is Direction.BUY else "bearish"


def direction_of(side: str) -> Direction:
    return Direction.BUY if side == "bullish" else Direction.SELL


def aligned_zones(candles: Sequence[Candle], side: str, cfg: Config = DEFAULT) -> list[Zone]:
    """FVG, IFVG and breaker zones whose trade direction matches `side`."""
    zones = find_fvgs(candles) + find_ifvgs(candles) + find_breakers(candles, cfg)
    return [z for z in zones if z.side == side]


def displacement_zones(candles: Sequence[Candle], side: str, cfg: Config = DEFAULT) -> list[Zone]:
    """Body range of each displacement candle (an area price may return to)."""
    out = []
    for i, s in find_displacements(candles, cfg):
        if s == side:
            c = candles[i]
            out.append(Zone("displacement", s, min(c.open, c.close), max(c.open, c.close), i))
    return out


def zone_complete_index(z: Zone) -> int:
    """First candle index at which a retrace into the zone may count."""
    return z.index + 2 if z.kind == "fvg" else z.index + 1


def latest_touched(zones: Sequence[Zone], candles: Sequence[Candle], after: int = -1) -> Zone | None:
    """Most recent zone that the LAST candle touches and that formed earlier."""
    if not candles:
        return None
    last_i = len(candles) - 1
    hit = [
        z for z in zones
        if last_i >= max(zone_complete_index(z), after + 1) and z.touched_by(candles[-1])
    ]
    return max(hit, key=lambda z: z.index) if hit else None


def extreme_since(candles: Sequence[Candle], start: int, direction: Direction) -> float:
    """Stop-invalidation level: highest high (sell) or lowest low (buy) from `start`."""
    seg = candles[start:]
    return max(c.high for c in seg) if direction is Direction.SELL else min(c.low for c in seg)


def mss_invalidation(candles: Sequence[Candle], mss: MSS, direction: Direction, cfg: Config = DEFAULT) -> float:
    """Swing that started the move: last swing low (buy) / high (sell) before the MSS."""
    kind = "low" if direction is Direction.BUY else "high"
    swings = [s for s in find_swings(candles, cfg.swing_left, cfg.swing_right) if s.kind == kind and s.index < mss.index]
    if swings:
        return swings[-1].price
    return extreme_since(candles, max(0, mss.index - 20), direction)


def index_at_or_after(candles: Sequence[Candle], t: datetime) -> int | None:
    for i, c in enumerate(candles):
        if c.time >= t:
            return i
    return None
