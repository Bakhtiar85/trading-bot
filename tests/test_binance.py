import hashlib
import hmac
from urllib.parse import urlencode

import pytest

from bot.exchange.binance import BinanceError, BinanceFutures, TESTNET
from bot.risk import Direction, build_plan


class Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


class FakeHTTP:
    """Routes by path; records every call."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, params=None, headers=None, timeout=None):
        path = "/" + url.split("/", 3)[3]
        self.calls.append((method, url, dict(params or {}), dict(headers or {})))
        r = self.routes[(method, path)]
        return Resp(*(r(params) if callable(r) else (r,)))


INFO = {"symbols": [{"filters": [
    {"filterType": "LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
]}]}


def ex(routes, **kw):
    return BinanceFutures("KEY", "SECRET", http=FakeHTTP(routes), time_fn=lambda: 1_800_000_000, **kw)


def test_refuses_real_exchange():
    for host in ("https://fapi.binance.com", "https://api.binance.com", "https://example.com"):
        with pytest.raises(ValueError):
            BinanceFutures("k", "s", base_url=host)
    BinanceFutures("k", "s", base_url=TESTNET)  # allowed


def test_signature_is_hmac_of_query():
    e = ex({("GET", "/fapi/v3/account"): {"totalWalletBalance": "10", "totalMarginBalance": "11", "totalUnrealizedProfit": "1"}})
    e.account()
    _, _, params, headers = e.http.calls[0]
    sig = params.pop("signature")
    assert sig == hmac.new(b"SECRET", urlencode(params).encode(), hashlib.sha256).hexdigest()
    assert headers["X-MBX-APIKEY"] == "KEY"


def test_klines_drop_forming_candle_and_parse():
    now_ms = 1_800_000_000_000
    rows = [
        [now_ms - 120_000, "10", "12", "9", "11", "1", now_ms - 60_001],  # closed
        [now_ms - 60_000, "11", "13", "10", "12", "1", now_ms + 1],       # still forming
    ]
    e = ex({("GET", "/fapi/v1/klines"): rows})
    out = e.klines("XAUUSDT", "1m", 2)
    assert len(out) == 1 and (out[0].open, out[0].high, out[0].low, out[0].close) == (10, 12, 9, 11)
    assert out[0].time.tzinfo is not None


def test_error_body_raises():
    e = ex({("GET", "/fapi/v1/ticker/price"): lambda p: ({"code": -1121, "msg": "Invalid symbol."}, 400)})
    with pytest.raises(BinanceError) as err:
        e.last_price("NOPE")
    assert err.value.code == -1121


def test_rounding():
    e = ex({("GET", "/fapi/v1/exchangeInfo"): INFO})
    assert e.round_qty("XAUUSDT", 1.00049) == 1.0
    assert e.round_price("XAUUSDT", 2000.126) == 2000.13
    with pytest.raises(ValueError):
        e.round_qty("XAUUSDT", 0.0004)


def routes_for_trade(algo_ok=True, fill=2001.0):
    calls = {"n": 0}

    def order(p):
        calls["n"] += 1
        if p.get("type") == "MARKET":
            return {"avgPrice": str(fill), "status": "FILLED"},
        return ({"code": -4120, "msg": "use algo"}, 400)

    def algo(p):
        return ({"algoId": calls["n"] + 100}, 200) if algo_ok else ({"code": -2015, "msg": "denied"}, 400)

    return {
        ("GET", "/fapi/v1/exchangeInfo"): INFO,
        ("POST", "/fapi/v1/order"): order,
        ("POST", "/fapi/v1/algoOrder"): algo,
        ("DELETE", "/fapi/v1/algoOpenOrders"): {"code": 200},
        ("DELETE", "/fapi/v1/allOpenOrders"): {"code": 200},
        ("GET", "/fapi/v3/positionRisk"): [{"positionAmt": "-1.000"}],
    }


def test_place_trade_anchors_levels_to_fill_price():
    e = ex(routes_for_trade(fill=2001.0))
    plan = build_plan(Direction.SELL, 2000.0, 500, rr=2, tp_pct=5)  # SL 2012.5, TP 1975
    res = e.place_trade("XAUUSDT", plan)
    assert res["qty"] == 1.0
    assert res["sl"] == pytest.approx(2013.5) and res["tp"] == pytest.approx(1976.0)  # shifted +1 with the fill
    kinds = [(c[2].get("type"), c[1].endswith("/algoOrder")) for c in e.http.calls if c[0] == "POST"]
    assert ("MARKET", False) in kinds
    assert ("STOP_MARKET", True) in kinds and ("TAKE_PROFIT_MARKET", True) in kinds
    algo = [c[2] for c in e.http.calls if c[1].endswith("/algoOrder")][0]
    assert algo["algoType"] == "CONDITIONAL" and algo["closePosition"] == "true" and algo["side"] == "BUY"


def test_protective_failure_closes_the_position():
    e = ex(routes_for_trade(algo_ok=False))  # algo denied AND legacy rejects -> must flatten
    plan = build_plan(Direction.SELL, 2000.0, 500, rr=2, tp_pct=5)
    with pytest.raises(BinanceError):
        e.place_trade("XAUUSDT", plan)
    reduce_orders = [c for c in e.http.calls if c[2].get("reduceOnly") == "true"]
    assert reduce_orders and reduce_orders[0][2]["side"] == "BUY" and reduce_orders[0][2]["quantity"] == 1.0
