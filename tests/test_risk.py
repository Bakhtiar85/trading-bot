import pytest

from bot.config import DEFAULT
from bot.risk import Direction, build_plan, choose_rr, lot_size, price_distance, sl_amount, tp_amount


def test_tp_matches_doc_tables():
    assert tp_amount(500, 5) == 25
    assert tp_amount(500, 10) == 50
    assert tp_amount(25, 5) == pytest.approx(1.25)
    assert tp_amount(1000, 10) == 100


def test_sl_matches_doc_tables():
    assert sl_amount(25, 2) == 12.5
    assert sl_amount(25, 3) == pytest.approx(8.333, abs=1e-3)
    assert sl_amount(1.25, 2) == 0.625
    assert sl_amount(1.25, 3) == pytest.approx(0.417, abs=1e-3)


def test_lot_rules():
    assert lot_size(100) == 0.01
    assert lot_size(100, human_override=0.5) == 0.01  # fixed band ignores humans
    assert lot_size(250, human_override=0.5) == 0.01  # 250 is still in the fixed band
    assert lot_size(300) == 0.01  # no override: stay at 0.01
    assert lot_size(300, human_override=0.05) == 0.05


def test_price_distance_gold_001_lot():
    # 0.01 lot of XAUUSD = 1 oz, so $1 of P/L is a $1 price move
    assert price_distance(12.5, 0.01) == pytest.approx(12.5)


def test_build_plan_buy_and_sell():
    p = build_plan(Direction.BUY, 2000.0, 500, rr=2, tp_pct=5)
    assert p.tp == pytest.approx(2025.0) and p.sl == pytest.approx(1987.5)
    s = build_plan(Direction.SELL, 2000.0, 500, rr=3, tp_pct=10)
    assert s.tp == pytest.approx(1950.0) and s.sl == pytest.approx(2016.667, abs=1e-3)
    assert p.lot == 0.01 and p.tp_amount == 25 and p.sl_amount == 12.5


def test_build_plan_rejects_unknown_rr_or_pct():
    with pytest.raises(ValueError):
        build_plan(Direction.BUY, 2000, 500, rr=1.5)
    with pytest.raises(ValueError):
        build_plan(Direction.BUY, 2000, 500, rr=2, tp_pct=7)


def test_fee_guard_skips_small_stops_and_widens():
    from dataclasses import replace
    cfg = replace(DEFAULT, initial_capital=50.0, fixed_lot=0.001, max_fee_share_pct=30.0)
    # balance 42, entry 3750, fee ~ $0.30 (0.04% x2 on 0.1 oz). 5%/1:3 stop = $0.70 -> fee 43% of it: rejected.
    # 5%/1:2 stop = $1.05 -> 29%: allowed, so a 5-point invalidation gets 1:2, not 1:3.
    plan = choose_rr(Direction.BUY, 3750.0, 3750.0 - 5.0, 42.0, cfg=cfg)
    assert plan is not None and plan.tp_pct == 5.0 and plan.rr == 2.0
    # fee guard off: the old 5% / 1:3 plan comes back
    off = replace(cfg, max_fee_share_pct=0.0)
    assert choose_rr(Direction.BUY, 3750.0, 3750.0 - 5.0, 42.0, cfg=off).rr == 3.0
    # a stricter guard (15%) pushes to 10% target / 1:2 (stop $2.10 -> 14%)
    strict = replace(cfg, max_fee_share_pct=15.0)
    p2 = choose_rr(Direction.BUY, 3750.0, 3750.0 - 5.0, 42.0, cfg=strict)
    assert p2 is not None and p2.tp_pct == 10.0 and p2.rr == 2.0
