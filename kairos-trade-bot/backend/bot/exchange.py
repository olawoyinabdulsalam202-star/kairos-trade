from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np

log = logging.getLogger("kairos.exchange")


@dataclass
class Fill:
    price: float
    qty: float
    fee: float  # estimated, in quote currency


class BaseExchange:
    def fetch_closed_candles(self, symbol: str, timeframe: str, limit: int = 200) -> list[list]:
        raise NotImplementedError

    def fetch_price(self, symbol: str) -> float:
        raise NotImplementedError

    def fetch_free(self, currency: str) -> float:
        raise NotImplementedError

    def market_buy(self, symbol: str, qty: float) -> Fill:
        raise NotImplementedError

    def market_sell(self, symbol: str, qty: float) -> Fill:
        raise NotImplementedError

    # ---- exchange-side protective orders (stop-loss / take-profit) ----
    # Exchanges that cannot do this keep supports_protection = False and the
    # engine falls back to its own bot-side price checks.
    supports_protection = False

    def has_protection(self, symbol: str, protection: dict | None = None) -> bool:
        return False

    def place_protection(self, symbol: str, qty: float, stop: float, take: float | None = None) -> dict:
        return {}

    def cancel_protection(self, symbol: str, protection: dict | None) -> None:
        return None

    def protection_fill(self, symbol: str, protection: dict | None):
        """If a protective order already executed, return (reason, Fill); otherwise None."""
        return None


class CcxtExchange(BaseExchange):
    """Binance or Bybit spot via ccxt, sandboxed unless the gated mode is live."""

    SUPPORTED = ("binance", "bybit")
    PRICE_TOLERANCE = 0.002  # 0.2% when matching an open order's trigger to the expected level

    def __init__(self, cfg):
        # Recheck the plan, server flag and explicit confirmation at the last
        # boundary before selecting any exchange endpoint.
        cfg.validate_live_access()
        if cfg.mode not in ("demo", "live"):
            raise ValueError("CcxtExchange requires demo or live mode")
        if cfg.exchange not in self.SUPPORTED:
            raise ValueError(f"EXCHANGE must be one of {self.SUPPORTED}")
        import ccxt

        self.fee_rate = cfg.fee_rate
        self.mode = cfg.mode
        client_config = {
            "apiKey": cfg.api_key,
            "secret": cfg.api_secret,
            "enableRateLimit": True,
            "timeout": 30000,
        }
        # adjustForTimeDifference makes ccxt measure the offset between this PC's clock and the
        # exchange's clock at startup and correct for it (fixes InvalidNonce when the clock is off).
        options = {"adjustForTimeDifference": True}
        if cfg.exchange == "bybit":
            # CCXT's Bybit signer reads options.recvWindow and maps it to recv_window.
            options["recvWindow"] = cfg.recv_window_ms
        client_config["options"] = options
        self.ex = getattr(ccxt, cfg.exchange)(
            client_config
        )
        if cfg.mode == "demo":
            if cfg.exchange == "bybit":
                self.ex.enable_demo_trading(True)
            else:
                self.ex.set_sandbox_mode(True)
        # In live mode, leave CCXT on the exchange's production endpoint.
        self.ex.load_markets()
        self._nonce_alert_at = 0.0

    def _signed(self, fn, *args, **kwargs):
        """Retry one signed request after refreshing the exchange clock offset."""
        import ccxt
        try:
            return fn(*args, **kwargs)
        except ccxt.InvalidNonce:
            try:
                self.ex.load_time_difference()
            except Exception as exc:
                log.warning("exchange time sync failed (%s)", type(exc).__name__)
            try:
                return fn(*args, **kwargs)
            except ccxt.InvalidNonce:
                now = time.monotonic()
                if now - self._nonce_alert_at >= 900:
                    self._nonce_alert_at = now
                    notifier = getattr(self, "error_notifier", None)
                    if notifier:
                        notifier("InvalidNonce", "signed exchange request failed after time sync; positions and protection were left in place")
                    else:
                        log.error("signed exchange request still has clock drift after time sync")
                raise

    def fetch_closed_candles(self, symbol, timeframe, limit=200):
        rows = self.ex.fetch_ohlcv(symbol, timeframe, limit=limit + 1)
        return rows[:-1]  # last candle is still forming

    def fetch_price(self, symbol):
        return float(self.ex.fetch_ticker(symbol)["last"])

    def fetch_free(self, currency):
        bal = self._signed(self.ex.fetch_balance)
        return float((bal.get(currency) or {}).get("free") or 0.0)

    def _check_limits(self, symbol, amount):
        lo = (((self.ex.market(symbol).get("limits") or {}).get("amount")) or {}).get("min")
        if amount <= 0 or (lo and amount < lo):
            raise ValueError(f"amount {amount} is below the exchange minimum {lo}")

    def _fill(self, symbol, order, amount) -> Fill:
        """Some exchanges (Bybit) return only an order id at first. Look the order up a few times,
        and if that fails fall back to the ticker price so a placed order is never left untracked."""
        price, filled = order.get("average") or order.get("price"), order.get("filled")
        for _ in range(0 if (price and filled) else 3):
            time.sleep(0.6)
            try:
                params = {"acknowledged": True} if getattr(self.ex, "id", "") == "bybit" else {}
                order = self._signed(self.ex.fetch_order, order["id"], symbol, params)
                price, filled = order.get("average") or order.get("price"), order.get("filled")
                if price and filled:
                    break
            except Exception as e:
                log.warning("fetch_order after placing order failed (%s)", type(e).__name__)
        price = float(price or self.fetch_price(symbol))
        qty = float(filled or amount)
        return Fill(price, qty, price * qty * self.fee_rate)

    def market_buy(self, symbol, qty):
        amount = float(self.ex.amount_to_precision(symbol, qty))
        self._check_limits(symbol, amount)
        return self._fill(symbol, self._signed(self.ex.create_market_buy_order, symbol, amount), amount)

    def market_sell(self, symbol, qty):
        base = symbol.split("/")[0]
        # exchanges often take the buy fee in the base asset, so sell what we actually hold
        held = self.fetch_free(base)
        amount = float(self.ex.amount_to_precision(symbol, min(qty, held) if held > 0 else qty))
        self._check_limits(symbol, amount)
        return self._fill(symbol, self._signed(self.ex.create_market_sell_order, symbol, amount), amount)


    # ---------- exchange-side protection ----------
    # Bybit's public API documentation says OCO orders are not available to API users.
    # Demo keeps the two independently-triggered exits for the verified test flow. Live
    # mode uses only the exchange-side stop-loss; the engine manages take-profit and
    # cancels the stop before selling. Two full-size independent sell triggers can race
    # and sell more than the bot's position.
    # Binance testnet is intentionally not enabled here (bot-side exits only for now).
    @property
    def supports_protection(self) -> bool:
        return getattr(self.ex, "id", "") == "bybit"

    def _params(self, extra: dict | None = None) -> dict:
        params = {"acknowledged": True} if getattr(self.ex, "id", "") == "bybit" else {}
        params.update(extra or {})
        return params

    def _open_orders(self, symbol) -> list[dict]:
        """Regular and conditional (trigger) open orders for a symbol, merged and de-duplicated."""
        seen, merged = set(), []
        for extra in ({}, {"trigger": True}):
            try:
                orders = self._signed(self.ex.fetch_open_orders, symbol, None, None, self._params(extra))
            except Exception as exc:
                import ccxt
                if isinstance(exc, ccxt.InvalidNonce):
                    raise
                if not extra:
                    raise
                log.warning("conditional order lookup failed (%s)", type(exc).__name__)
                continue
            for order in orders or []:
                key = str(order.get("id"))
                if key not in seen:
                    seen.add(key)
                    merged.append(order)
        return merged

    @staticmethod
    def _trigger(order) -> float | None:
        for key in ("triggerPrice", "stopPrice", "stopLossPrice", "takeProfitPrice"):
            value = order.get(key)
            if value:
                return float(value)
        return None

    def _place_one(self, symbol, amount, key, price) -> str:
        # Bybit Spot StopOrder conditionals do not reserve base coins until triggered.
        params = {"triggerPrice": price, "orderFilter": "StopOrder"}
        order = self._signed(self.ex.create_order, symbol, "market", "sell", amount, None, self._params(params))
        return str(order["id"])

    def place_protection(self, symbol, qty, stop, take=None):
        import ccxt

        # the buy fee is often taken in the base asset, so never offer to sell more than we hold
        free = self.fetch_free(symbol.split("/")[0])
        amount = float(self.ex.amount_to_precision(symbol, min(qty, free) if free > 0 else qty))
        self._check_limits(symbol, amount)
        stop_p = float(self.ex.price_to_precision(symbol, stop))
        take_p: float | None = float(self.ex.price_to_precision(symbol, take)) if take is not None else None
        placed: list[str] = []
        try:
            placed.append(self._place_one(symbol, amount, "stopLossPrice", stop_p))
            if take_p is not None:
                try:
                    placed.append(self._place_one(symbol, amount, "takeProfitPrice", take_p))
                except ccxt.InsufficientFunds as exc:
                    # Conditional StopOrders do not reserve spot assets before they trigger.
                    # Preserve the stop-loss if the exchange rejects only the take-profit.
                    # Exchange messages may contain signed request details; log type only.
                    log.warning("take-profit conditional order rejected (%s)", type(exc).__name__)
                    take_p = None
        except Exception:
            for order_id in placed:
                try:
                    self._signed(self.ex.cancel_order, order_id, symbol, self._params({"trigger": True}))
                except Exception as exc:
                    log.warning("cleanup cancel failed (%s)", type(exc).__name__)
            raise
        return {"orderIds": placed, "stop": stop_p, "take": take_p, "qty": amount}

    def has_protection(self, symbol, protection=None):
        orders = [o for o in self._open_orders(symbol) if str(o.get("side", "")).lower() == "sell"]
        if protection and protection.get("orderIds"):
            open_ids = {str(o.get("id")) for o in orders}
            return all(str(i) in open_ids for i in protection["orderIds"])
        triggers = [t for t in (self._trigger(o) for o in orders) if t]
        if protection and protection.get("stop") and protection.get("take"):
            def near(level):
                return any(abs(t - level) <= level * self.PRICE_TOLERANCE for t in triggers)
            return near(protection["stop"]) and near(protection["take"])
        if protection and protection.get("stop") and protection.get("take") is None:
            return any(abs(t - protection["stop"]) <= protection["stop"] * self.PRICE_TOLERANCE
                       for t in triggers)
        return len(triggers) >= 2  # no reference levels known: need at least a stop and a take

    def cancel_protection(self, symbol, protection):
        """Cancel every protective order. Orders that are already gone are fine; any other
        failure is raised so the caller does not assume the position is safe to sell."""
        import ccxt

        problems = []
        for order_id in (protection or {}).get("orderIds", []):
            try:
                self._signed(self.ex.cancel_order, order_id, symbol, self._params({"trigger": True}))
            except ccxt.OrderNotFound:
                continue
            except ccxt.InvalidNonce:
                raise
            except Exception as exc:
                msg = str(exc).lower()
                if "not exist" in msg or "not found" in msg or "too late" in msg or "already" in msg:
                    continue
                problems.append(type(exc).__name__)
        if problems:
            raise RuntimeError(f"could not cancel protective orders ({', '.join(problems)})")

    def protection_fill(self, symbol, protection):
        orders = (protection or {}).get("orderIds", [])
        labels = ("exchange stop-loss", "exchange take-profit")
        for index, order_id in enumerate(orders):
            try:
                order = self._signed(self.ex.fetch_order, order_id, symbol, self._params({"trigger": True}))
            except Exception as exc:
                log.warning("protective order lookup failed (%s)", type(exc).__name__)
                continue
            price, filled = order.get("average") or order.get("price"), order.get("filled")
            if str(order.get("status")).lower() in ("closed", "filled") and price and filled:
                price, filled = float(price), float(filled)
                return labels[min(index, 1)], Fill(price, filled, price * filled * self.fee_rate)
        return None


class SyntheticFeed:
    """Fake but realistic-looking candles (random walk with trending/sideways regimes).
    Only for testing the plumbing. Results on this data say nothing about real markets."""

    BASES = {"BTC": 64000.0, "ETH": 3100.0, "SOL": 148.0}

    def __init__(self, symbols, total=3000, warmup=120, seed=7, minutes=15):
        rng = np.random.default_rng(seed)
        self.idx, self.total, self.minutes = warmup, total, minutes
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.rows: dict[str, list[list]] = {}
        for s in symbols:
            price = self.BASES.get(s.split("/")[0], 100.0)
            rows, drift, left = [], 0.0, 0
            for i in range(total):
                if left <= 0:
                    drift = float(rng.choice([0.0006, 0.0, -0.0006]))
                    left = int(rng.integers(120, 400))
                left -= 1
                ret = drift + 0.0025 * rng.standard_normal()
                o, c = price, price * (1 + ret)
                h = max(o, c) * (1 + abs(rng.standard_normal()) * 0.0008)
                l = min(o, c) * (1 - abs(rng.standard_normal()) * 0.0008)
                v = float(rng.lognormal(3, 0.4) * (1 + 40 * abs(ret)))
                ts = int((self.start + timedelta(minutes=minutes * i)).timestamp() * 1000)
                rows.append([ts, o, h, l, c, v])
                price = c
            self.rows[s] = rows

    def candles(self, symbol, limit):
        return self.rows[symbol][: self.idx][-limit:]

    def price(self, symbol):
        return self.rows[symbol][self.idx - 1][4]

    def now(self):
        return self.start + timedelta(minutes=self.minutes * self.idx)

    def step(self) -> bool:
        self.idx += 1
        return self.idx < self.total


class PaperExchange(BaseExchange):
    """Offline exchange for sim mode and tests. Includes fees and a little slippage."""

    SLIPPAGE = 0.0005

    def __init__(self, cfg, feed: SyntheticFeed, start_quote: float = 10000.0):
        self.feed, self.fee_rate = feed, cfg.fee_rate
        self.cash = {cfg.quote: start_quote}

    def fetch_closed_candles(self, symbol, timeframe, limit=200):
        return self.feed.candles(symbol, limit)

    def fetch_price(self, symbol):
        return self.feed.price(symbol)

    def fetch_free(self, currency):
        return self.cash.get(currency, 0.0)

    def market_buy(self, symbol, qty):
        base, quote = symbol.split("/")
        price = self.feed.price(symbol) * (1 + self.SLIPPAGE)
        cost = qty * price
        fee = cost * self.fee_rate
        if cost + fee > self.cash.get(quote, 0.0):
            raise ValueError("insufficient balance")
        self.cash[quote] -= cost + fee
        self.cash[base] = self.cash.get(base, 0.0) + qty
        return Fill(price, qty, fee)

    def market_sell(self, symbol, qty):
        base, quote = symbol.split("/")
        qty = min(qty, self.cash.get(base, 0.0))
        price = self.feed.price(symbol) * (1 - self.SLIPPAGE)
        proceeds = qty * price
        fee = proceeds * self.fee_rate
        self.cash[base] -= qty
        self.cash[quote] = self.cash.get(quote, 0.0) + proceeds - fee
        return Fill(price, qty, fee)
