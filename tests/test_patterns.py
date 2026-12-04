from bot.patterns import (
    find_breakers, find_fvgs, find_ifvgs, find_order_blocks, is_displacement,
    rejection, sweep,
)

from helpers import candle


def quiet(n, price=100.0):
    """n small overlapping candles (body 0.2) around `price`."""
    return [candle(i, price, price + 0.3, price - 0.3, price + 0.2 * (1 if i % 2 else -1)) for i in range(n)]


def test_bullish_fvg():
    cs = [candle(0, 9, 10, 8, 9.5), candle(1, 9.5, 13, 9.4, 12.5), candle(2, 12.5, 14, 12, 13.5)]
    z = find_fvgs(cs)
    assert len(z) == 1 and z[0].side == "bullish" and (z[0].low, z[0].high) == (10, 12)


def test_bearish_fvg():
    cs = [candle(0, 14, 15, 13, 13.5), candle(1, 13.5, 13.6, 10, 10.5), candle(2, 10.5, 11, 9, 9.5)]
    z = find_fvgs(cs)
    assert len(z) == 1 and z[0].side == "bearish" and (z[0].low, z[0].high) == (11, 13)


def test_no_fvg_when_overlapping():
    cs = [candle(0, 9, 10, 8, 9.5), candle(1, 9.5, 11, 9, 10.5), candle(2, 10.5, 10.9, 9.8, 10)]
    assert find_fvgs(cs) == []


def test_ifvg_flips_after_body_close_through():
    cs = [candle(0, 9, 10, 8, 9.5), candle(1, 9.5, 13, 9.4, 12.5), candle(2, 12.5, 14, 12, 13.5),
          candle(3, 13.5, 13.6, 9.0, 9.2)]  # closes below the bullish FVG low (10)
    z = find_ifvgs(cs)
    assert len(z) == 1 and z[0].kind == "ifvg" and z[0].side == "bearish"


def test_wick_through_fvg_is_not_an_ifvg():
    cs = [candle(0, 9, 10, 8, 9.5), candle(1, 9.5, 13, 9.4, 12.5), candle(2, 12.5, 14, 12, 13.5),
          candle(3, 13.5, 13.6, 9.0, 11.0)]  # wick below 10 but closes inside
    assert find_ifvgs(cs) == []


def test_displacement():
    cs = quiet(15) + [candle(15, 100, 106.2, 99.9, 106)]
    assert is_displacement(cs, 15) == "bullish"
    assert is_displacement(quiet(16), 15) is None
    wicky = quiet(15) + [candle(15, 100, 110, 90, 105)]  # big range, small body ratio
    assert is_displacement(wicky, 15) is None


def test_order_block_and_breaker():
    cs = quiet(15)
    cs.append(candle(15, 100.2, 100.3, 99.5, 99.7))      # last bearish candle -> bullish OB
    cs.append(candle(16, 99.7, 106.0, 99.6, 105.9))      # bullish displacement
    cs += [candle(17, 105.9, 106.0, 105.5, 105.7)]
    obs = find_order_blocks(cs)
    assert any(z.side == "bullish" and z.index == 15 for z in obs)
    # now a fast drop closing below the OB low turns it into a bearish breaker
    cs.append(candle(18, 105.7, 105.8, 96.0, 96.2))
    br = find_breakers(cs)
    assert any(z.kind == "breaker" and z.side == "bearish" and z.index == 18 for z in br)


def test_rejection_patterns():
    doji = [candle(0, 100, 101, 99, 100.1)]
    assert rejection(doji) == "doji"
    bull = [candle(0, 102, 102.5, 100, 100.5), candle(1, 100.2, 104, 100, 103)]
    assert rejection(bull) == "bullish_engulfing"
    bear = [candle(0, 100, 102.5, 99.8, 102), candle(1, 102.3, 102.5, 98, 99.5)]
    assert rejection(bear) == "bearish_engulfing"
    plain = [candle(0, 100, 102, 99.9, 101.5), candle(1, 101.5, 103, 101.4, 102.5)]
    assert rejection(plain) is None


def test_sweeps():
    c = candle(0, 10, 12, 9, 11)
    assert sweep(c, level_high=11.5, level_low=8) == "high"
    assert sweep(c, level_high=13, level_low=9.5) == "low"
    assert sweep(c, level_high=11.5, level_low=9.5) == "both"
    assert sweep(c, level_high=13, level_low=8) is None
    assert sweep(c, level_high=11.5, require_close_back=True) == "high"
    assert sweep(candle(0, 10, 12, 9, 12.2), level_high=11.5, require_close_back=True) is None
