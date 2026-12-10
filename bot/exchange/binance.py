"""Binance USDⓈ-M Futures adapter. TESTNET / DEMO ONLY for trading.

* Orders and account calls go to a Binance test host (fake money). Any other
  host, including the real exchange, is refused in the constructor.
* Candles come from the real exchange's PUBLIC market-data endpoint (read-only,
  no key). Testnet candles can be thin or odd, real ones show real structure.
* XAUUSDT is a TradFi perpetual (gold). 1 unit = 1 oz, step 0.001.

Conditional orders (stop loss / take profit) go through POST /fapi/v1/algoOrder
because Binance moved them to the Algo Service (Dec 2025). The old endpoint is
tried as a fallback. Both are UNTESTED here until testnet keys are supplied.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from urllib.parse import urlencode

import requests

from ..config import Config, DEFAULT
from ..risk import Direction, TradePlan
from ..strategies.base import MarketData
from ..structure import Candle

TESTNET = "https://testnet.binancefuture.com"
DEMO = "https://demo-fapi.binance.com"
TRADING_HOSTS = {TESTNET, DEMO}  # the ONLY hosts orders may go to
PUBLIC_DATA = "https://fapi.binance.com"  # read-only candles

# bot timeframe -> (Binance interval, candles to fetch)
TIMEFRAMES = {
    "1W": ("1w", 60),
    "1D": ("1d", 90),
    "4H": ("4h", 120),
    "1H": ("1h", 60),
    "15m": ("15m", 100),
    "5m": ("5m", 500),
    "3m": ("3m", 100),
    "1m": ("1m", 500),
}


class BinanceError(Exception):
    def __init__(self, code, msg, status=None):
        super().__init__(f"Binance error {code}: {msg}")
        self.code, self.msg, self.status = code, msg, status


def _round_down(value: float, step: float) -> float:
    d = Decimal(str(step))
    return float((Decimal(str(value)) / d).to_integral_value(rounding=ROUND_DOWN) * d)


def _round_nearest(value: float, step: float) -> float:
    d = Decimal(str(step))
    return float((Decimal(str(value)) / d).quantize(Decimal(1)) * d)


class BinanceFutures:
    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = TESTNET,
        data_url: str = PUBLIC_DATA,
        http=None,
        time_fn=time.time,
        cfg: Config = DEFAULT,
    ):
        base = base_url.rstrip("/")
        if base not in TRADING_HOSTS:
            raise ValueError(f"refusing to trade on {base}: only {sorted(TRADING_HOSTS)} are allowed")
        self.key, self.secret = api_key, api_secret
        self.base, self.data_url = base, data_url.rstrip("/")
        self.http = http or requests.Session()
        self.time = time_fn
        self.cfg = cfg
        self._filters: dict[str, dict] = {}

    # ------------------------------------------------------------ transport
    def _call(self, method: str, host: str, path: str, params: dict | None = None, signed: bool = False):
        params = dict(params or {})
        headers = {}
        if signed:
            if not (self.key and self.secret):
                raise RuntimeError("API key/secret required for this call")
            params["timestamp"] = int(self.time() * 1000)
            params["recvWindow"] = 10000
            query = urlencode(params)
            params["signature"] = hmac.new(self.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
            headers["X-MBX-APIKEY"] = self.key
        r = self.http.request(method, host + path, params=params, headers=headers, timeout=15)
        try:
            body = r.json()
        except ValueError:
            raise BinanceError(-1, f"non-JSON response (HTTP {r.status_code})", r.status_code)
        if isinstance(body, dict) and isinstance(body.get("code"), int) and body["code"] < 0:
            raise BinanceError(body["code"], body.get("msg", ""), r.status_code)
        return body

    # ---------------------------------------------------------- market data
    def klines(self, symbol: str, interval: str, limit: int) -> list[Candle]:
        rows = self._call("GET", self.data_url, "/fapi/v1/klines",
                          {"symbol": symbol, "interval": interval, "limit": limit})
        now_ms = self.time() * 1000
        out = []
        for r in rows:
            if r[6] >= now_ms:  # close time in the future -> candle still forming
                continue
            out.append(Candle(datetime.fromtimestamp(r[0] / 1000, tz=timezone.utc),
                              float(r[1]), float(r[2]), float(r[3]), float(r[4])))
        return out

    def last_price(self, symbol: str, host: str | None = None) -> float:
        d = self._call("GET", host or self.data_url, "/fapi/v1/ticker/price", {"symbol": symbol})
        return float(d["price"])

    def market_data(self, symbol: str, now: datetime | None = None) -> MarketData:
        candles = {tf: self.klines(symbol, iv, n) for tf, (iv, n) in TIMEFRAMES.items()}
        return MarketData(
            now=now or datetime.fromtimestamp(self.time(), tz=timezone.utc),
            price=self.last_price(symbol),
            candles=candles,
        )

    def price_gap_pct(self, symbol: str) -> float:
        """% difference between testnet and real price (warn if large)."""
        real, test = self.last_price(symbol), self.last_price(symbol, self.base)
        return abs(test - real) / real * 100

    # -------------------------------------------------------------- account
    def _filters_for(self, symbol: str) -> dict:
        if symbol not in self._filters:
            info = self._call("GET", self.base, "/fapi/v1/exchangeInfo", {"symbol": symbol})
            sym = info["symbols"][0]
            self._filters[symbol] = {f["filterType"]: f for f in sym["filters"]}
        return self._filters[symbol]

    def round_qty(self, symbol: str, qty: float) -> float:
        f = self._filters_for(symbol)["LOT_SIZE"]
        q = _round_down(qty, float(f["stepSize"]))
        if q < float(f["minQty"]):
            raise ValueError(f"quantity {q} below minimum {f['minQty']}")
        return q

    def round_price(self, symbol: str, price: float) -> float:
        return _round_nearest(price, float(self._filters_for(symbol)["PRICE_FILTER"]["tickSize"]))

    def account(self) -> dict:
        """wallet balance, equity (margin balance) and unrealized PnL, in USDT."""
        try:
            a = self._call("GET", self.base, "/fapi/v3/account", signed=True)
        except BinanceError:
            a = self._call("GET", self.base, "/fapi/v2/account", signed=True)
        return {
            "wallet": float(a["totalWalletBalance"]),
            "equity": float(a["totalMarginBalance"]),
            "unrealized": float(a["totalUnrealizedProfit"]),
        }

    def _position_rows(self, symbol: str) -> list:
        try:
            return self._call("GET", self.base, "/fapi/v3/positionRisk", {"symbol": symbol}, signed=True)
        except BinanceError:
            return self._call("GET", self.base, "/fapi/v2/positionRisk", {"symbol": symbol}, signed=True)

    def position_amount(self, symbol: str) -> float:
        """Absolute open position size (0 when flat). One-way mode assumed."""
        return sum(abs(float(r["positionAmt"])) for r in self._position_rows(symbol))

    # --------------------------------------------------------------- orders
    def _conditional(self, symbol: str, side: str, kind: str, trigger: float) -> dict:
        """Close-position stop / take-profit trigger. Algo endpoint first."""
        p = {"symbol": symbol, "side": side, "type": kind, "triggerPrice": trigger,
             "closePosition": "true", "workingType": "CONTRACT_PRICE"}
        try:
            return self._call("POST", self.base, "/fapi/v1/algoOrder", {"algoType": "CONDITIONAL", **p}, signed=True)
        except BinanceError as e_algo:
            legacy = {"symbol": symbol, "side": side, "type": kind, "stopPrice": trigger,
                      "closePosition": "true", "workingType": "CONTRACT_PRICE"}
            try:
                return self._call("POST", self.base, "/fapi/v1/order", legacy, signed=True)
            except BinanceError as e_old:
                raise BinanceError(e_old.code, f"algo: {e_algo.msg} | legacy: {e_old.msg}") from e_old

    def _take_profit_limit(self, symbol: str, side: str, qty: float, price: float) -> dict:
        """Take profit as a resting reduce-only LIMIT order: it pays the maker fee (0% on the
        demo) instead of the taker fee. Falls back to a take-profit market trigger if the
        exchange refuses the limit order, so the trade is never left without a target."""
        try:
            return self._call("POST", self.base, "/fapi/v1/order",
                              {"symbol": symbol, "side": side, "type": "LIMIT", "timeInForce": "GTC",
                               "quantity": qty, "price": price, "reduceOnly": "true"}, signed=True)
        except BinanceError:
            return self._conditional(symbol, side, "TAKE_PROFIT_MARKET", price)

    def place_trade(self, symbol: str, plan: TradePlan) -> dict:
        """Market entry, then SL and TP anchored to the actual fill price.

        If a protective order cannot be placed the position is closed at once,
        so an unprotected trade never stays open.
        """
        qty = self.round_qty(symbol, plan.lot * self.cfg.contract_size)
        buy = plan.direction is Direction.BUY
        entry_side, exit_side = ("BUY", "SELL") if buy else ("SELL", "BUY")
        fill = self._call("POST", self.base, "/fapi/v1/order",
                          {"symbol": symbol, "side": entry_side, "type": "MARKET",
                           "quantity": qty, "newOrderRespType": "RESULT"}, signed=True)
        avg = float(fill.get("avgPrice") or 0) or self.last_price(symbol, self.base)
        sl = self.round_price(symbol, avg + (plan.sl - plan.entry))
        tp = self.round_price(symbol, avg + (plan.tp - plan.entry))
        try:
            sl_o = self._conditional(symbol, exit_side, "STOP_MARKET", sl)
            tp_o = self._take_profit_limit(symbol, exit_side, qty, tp)
        except Exception:
            self.close_all(symbol)
            raise
        return {"qty": qty, "fill": avg, "sl": sl, "tp": tp, "entry_order": fill,
                "sl_order": sl_o, "tp_order": tp_o}

    def fills_since(self, symbol: str, start_ms: int) -> list[dict]:
        """Executed fills (price, qty, side, realizedPnl, commission) since a time."""
        return self._call("GET", self.base, "/fapi/v1/userTrades",
                          {"symbol": symbol, "startTime": start_ms, "limit": 1000}, signed=True)

    def cancel_conditionals(self, symbol: str) -> None:
        for path in ("/fapi/v1/algoOpenOrders", "/fapi/v1/allOpenOrders"):
            try:
                self._call("DELETE", self.base, path, {"symbol": symbol}, signed=True)
            except BinanceError:
                pass

    def close_all(self, symbol: str) -> None:
        """Cancel protective orders and flatten the position."""
        self.cancel_conditionals(symbol)
        for r in self._position_rows(symbol):
            amt = float(r["positionAmt"])
            if amt:
                self._call("POST", self.base, "/fapi/v1/order",
                           {"symbol": symbol, "side": "SELL" if amt > 0 else "BUY", "type": "MARKET",
                            "quantity": abs(amt), "reduceOnly": "true"}, signed=True)
