import re, sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

def patch(path, edits):
    path = BACKEND_ROOT / path
    s = open(path, encoding="utf-8").read()
    for old, new in edits:
        if old not in s:
            sys.exit(f"STOP: could not find expected text in {path}:\n{old[:80]}")
        s = s.replace(old, new, 1)
    open(path, "w", encoding="utf-8").write(s)
    print("patched", path)

# ---------------- bot/exchange.py ----------------
BASE_OLD = '''    def market_sell(self, symbol: str, qty: float) -> Fill:
        raise NotImplementedError


class CcxtExchange'''
BASE_NEW = '''    def market_sell(self, symbol: str, qty: float) -> Fill:
        raise NotImplementedError

    # ---- exchange-side protective orders (stop-loss / take-profit) ----
    supports_protection = False

    def has_protection(self, symbol: str, protection: dict | None = None) -> bool:
        return False

    def place_protection(self, symbol: str, qty: float, stop: float, take: float) -> dict:
        return {}

    def cancel_protection(self, symbol: str, protection: dict | None) -> None:
        return None

    def protection_fill(self, symbol: str, protection: dict | None):
        """If a protective order already executed, return (reason, Fill); otherwise None."""
        return None


class CcxtExchange'''

CCXT_METHODS = '''    # ---------- exchange-side protection ----------
    # Bybit spot has no OCO: place TWO conditional market sells (stop-loss, take-profit).
    # When one fires, the engine cancels the other. Both are cancelled before any bot-side exit.
    @property
    def supports_protection(self) -> bool:
        return getattr(self.ex, "id", "") == "bybit"

    def _params(self, extra: dict | None = None) -> dict:
        params = {"acknowledged": True} if getattr(self.ex, "id", "") == "bybit" else {}
        params.update(extra or {})
        return params

    def _open_orders(self, symbol) -> list[dict]:
        seen, merged = set(), []
        for extra in ({}, {"trigger": True}):
            try:
                orders = self.ex.fetch_open_orders(symbol, None, None, self._params(extra))
            except Exception as exc:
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

    def place_protection(self, symbol, qty, stop, take):
        amount = float(self.ex.amount_to_precision(symbol, qty))
        self._check_limits(symbol, amount)
        stop_p = float(self.ex.price_to_precision(symbol, stop))
        take_p = float(self.ex.price_to_precision(symbol, take))
        placed: list[str] = []
        try:
            for key, price in (("stopLossPrice", stop_p), ("takeProfitPrice", take_p)):
                order = self.ex.create_order(symbol, "market", "sell", amount, None, self._params({key: price}))
                placed.append(str(order["id"]))
        except Exception:
            for order_id in placed:
                try:
                    self.ex.cancel_order(order_id, symbol, self._params({"trigger": True}))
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
        return len(triggers) >= 2

    def cancel_protection(self, symbol, protection):
        import ccxt

        problems = []
        for order_id in (protection or {}).get("orderIds", []):
            try:
                self.ex.cancel_order(order_id, symbol, self._params({"trigger": True}))
            except ccxt.OrderNotFound:
                continue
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
                order = self.ex.fetch_order(order_id, symbol, self._params({"trigger": True}))
            except Exception as exc:
                log.warning("protective order lookup failed (%s)", type(exc).__name__)
                continue
            price, filled = order.get("average") or order.get("price"), order.get("filled")
            if str(order.get("status")).lower() in ("closed", "filled") and price and filled:
                price, filled = float(price), float(filled)
                return labels[min(index, 1)], Fill(price, filled, price * filled * self.fee_rate)
        return None


'''

patch("bot/exchange.py", [
    (BASE_OLD, BASE_NEW),
    ('    SUPPORTED = ("binance", "bybit")\n',
     '    SUPPORTED = ("binance", "bybit")\n    PRICE_TOLERANCE = 0.002\n'),
    ("class SyntheticFeed:", CCXT_METHODS + "class SyntheticFeed:"),
])

# ---------------- bot/engine.py ----------------
s = open(BACKEND_ROOT / "bot/engine.py", encoding="utf-8").read()
s = s.replace("from .exchange import BaseExchange", "from .exchange import BaseExchange, Fill", 1)

a = s.index("    def reconcile(self")
b = s.index("    # ---------- helpers ----------")
RECONCILE = '''    def _uses_protection(self) -> bool:
        return bool(getattr(self.ex, "supports_protection", False))

    def _has_protection(self, symbol: str, pos: Position) -> bool:
        try:
            return bool(self.ex.has_protection(symbol, pos.protection or None))
        except TypeError:
            return bool(self.ex.has_protection(symbol))

    def reconcile(self, trade_rows: list[dict] | None = None) -> None:
        """Startup check: compare saved trades with the REAL exchange and make sure every
        real position has an exchange-side stop. Never sells a balance the bot did not open."""
        persisted = {row["symbol"]: row for row in (trade_rows or []) if row.get("status") == "open"}
        for symbol, row in persisted.items():
            if symbol not in self.positions:
                self.positions[symbol] = Position(
                    str(row["id"]), symbol, float(row["qty"]), float(row["entry"]),
                    float(row["stop_loss"]), float(row["take_profit"]), str(row["opened_at"]),
                    int(row.get("score") or 0), row.get("reasons") or [],
                )
        for symbol, pos in list(self.positions.items()):
            try:
                balance = float(self.ex.fetch_free(symbol.split("/")[0]))
                if balance < pos.qty * 0.1:
                    self._close_from_exchange(pos, default_reason="closed externally")
                    continue
                pos.qty = min(pos.qty, balance)
                if hasattr(self.ex, "has_protection") and getattr(self.ex, "supports_protection", True):
                    if not self._has_protection(symbol, pos):
                        self._restore_protection(pos)
            except Exception as exc:
                log.error("position reconciliation failed for %s (%s)", symbol, type(exc).__name__)
                self._notify(f"RECONCILIATION FAILED for {symbol}; check the exchange. "
                             "Position stays on bot-side stop-loss only.")
        self._warn_untracked_balances()

    def _restore_protection(self, pos: Position) -> None:
        if not hasattr(self.ex, "place_protection"):
            self._notify(f"RECONCILIATION WARNING {pos.symbol}: exchange protection is unavailable")
            return
        try:
            if pos.protection:
                try:
                    self.ex.cancel_protection(pos.symbol, pos.protection)
                except Exception as exc:
                    log.warning("stale protection cleanup failed (%s)", type(exc).__name__)
            pos.protection = self.ex.place_protection(pos.symbol, pos.qty, pos.stop_loss, pos.take_profit) or {}
            self._notify(f"RECONCILED {pos.symbol}: protective order restored")
        except Exception as exc:
            pos.protection = {}
            log.error("could not restore protection for %s (%s)", pos.symbol, type(exc).__name__)
            self._notify(f"UNPROTECTED {pos.symbol}: could not place exchange stop-loss. "
                         "Bot-side stop-loss is still active; check the exchange.")

    def _warn_untracked_balances(self) -> None:
        cfg = getattr(self, "cfg", None)
        for symbol in getattr(cfg, "symbols", []) or []:
            if symbol in self.positions:
                continue
            try:
                if float(self.ex.fetch_free(symbol.split("/")[0])) > 0:
                    self._notify(f"RECONCILIATION WARNING {symbol}: exchange holds a balance the bot "
                                 "is not tracking. It was left untouched.")
            except Exception as exc:
                log.warning("untracked balance check failed (%s)", type(exc).__name__)

'''
s = s[:a] + RECONCILE + s[b:]

OPEN_OLD = '''        self.positions[sig.symbol] = pos
        self.store.upsert_trade(self._record(pos, "open"))
'''
OPEN_NEW = OPEN_OLD + '''        if self._uses_protection():
            try:
                pos.protection = self.ex.place_protection(pos.symbol, pos.qty, sl, tp) or {}
                self._note_exchange_success()
            except Exception as exc:
                log.error("protective orders failed for %s (%s)", pos.symbol, type(exc).__name__)
                self._notify(f"PROTECTION FAILED {pos.symbol} ({type(exc).__name__}); closing the position now")
                try:
                    self._close(pos, "protection failed")
                except Exception:
                    self._notify(f"URGENT: {pos.symbol} is open WITHOUT protection and could not be closed. "
                                 "Check the exchange now.")
                return
'''
assert OPEN_OLD in s, "STOP: _open anchor not found"
s = s.replace(OPEN_OLD, OPEN_NEW, 1)

c = s.index("    def _close(self, pos: Position, reason: str) -> None:")
d = s.index("    def _halt(self")
CLOSE = '''    def _close(self, pos: Position, reason: str) -> None:
        # 1) cancel exchange-side protection FIRST so it can never sell after we do
        if pos.protection:
            try:
                self.ex.cancel_protection(pos.symbol, pos.protection)
            except Exception as exc:
                if self._position_gone(pos):
                    self._close_from_exchange(pos)
                    return
                self._note_exchange_failure(exc)
                self._notify_error(type(exc).__name__, "could not cancel protective orders; position kept open")
                raise
            pos.protection = {}
        # 2) the exchange may already have closed it (stop/take triggered)
        if self._uses_protection() and self._position_gone(pos):
            self._close_from_exchange(pos)
            return
        try:
            fill = self.ex.market_sell(pos.symbol, pos.qty)
            self._note_exchange_success()
        except Exception as exc:
            self._note_exchange_failure(exc)
            self._notify_error(type(exc).__name__, "sell order failed; check the exchange and open position")
            self._rearm_protection(pos)
            raise
        self._book_close(pos, fill, reason)

    def _position_gone(self, pos: Position) -> bool:
        try:
            return float(self.ex.fetch_free(pos.symbol.split("/")[0])) < pos.qty * 0.1
        except Exception:
            return False

    def _rearm_protection(self, pos: Position) -> None:
        if not self._uses_protection() or pos.protection:
            return
        try:
            pos.protection = self.ex.place_protection(pos.symbol, pos.qty, pos.stop_loss, pos.take_profit) or {}
        except Exception as exc:
            log.error("could not re-arm protection for %s (%s)", pos.symbol, type(exc).__name__)
            self._notify(f"UNPROTECTED {pos.symbol}: sell failed and protection could not be restored")

    def _close_from_exchange(self, pos: Position, default_reason: str = "exchange exit") -> None:
        """Position no longer exists on the exchange. Record how it closed; never sell again."""
        found = None
        try:
            found = self.ex.protection_fill(pos.symbol, pos.protection)
        except Exception as exc:
            log.warning("protective fill lookup failed (%s)", type(exc).__name__)
        try:
            if pos.protection:
                self.ex.cancel_protection(pos.symbol, pos.protection)
        except Exception as exc:
            log.warning("leftover protection cleanup failed (%s)", type(exc).__name__)
        if found:
            reason, fill = found
        else:
            try:
                price = float(self.ex.fetch_price(pos.symbol))
            except Exception:
                price = pos.entry
            reason, fill = default_reason, Fill(price, pos.qty, price * pos.qty * getattr(self.cfg, "fee_rate", 0.0))
        pos.protection = {}
        self._book_close(pos, fill, reason)

    def _sync_exchange_exit(self, pos: Position) -> bool:
        if not (self._uses_protection() and pos.protection):
            return False
        if self._position_gone(pos):
            self._close_from_exchange(pos)
            return True
        return False

    def _book_close(self, pos: Position, fill: Fill, reason: str) -> None:
        fees = pos.fee_open + fill.fee
        pnl = (fill.price - pos.entry) * fill.qty - fees
        self.realized_today += pnl
        self._daily_trades += 1
        self._daily_wins += int(pnl > 0)
        self._daily_losses += int(pnl < 0)
        self.positions.pop(pos.symbol, None)
        rec = self._record(pos, "closed", fill.price, pnl, fees, reason)
        self.history.append(rec)
        self.store.upsert_trade(rec)
        if "stop-loss" in reason.lower():
            reason_label = "stop-loss"
        elif "take-profit" in reason.lower():
            reason_label = "take-profit"
        elif "manual" in reason.lower() or "stop file" in reason.lower():
            reason_label = "manual"
        elif "halt" in reason.lower() or DAILY in reason.lower():
            reason_label = "halt"
        else:
            reason_label = reason
        notional = pos.entry * fill.qty
        pnl_pct = (pnl / notional * 100) if notional else 0.0
        self._notify(
            f"CLOSE | {pos.symbol} | entry {pos.entry:.8g} | exit {fill.price:.8g} | "
            f"reason {reason_label} | PnL {pnl:+.4f} {self.cfg.quote} ({pnl_pct:+.2f}%) | "
            f"today {self.realized_today:+.4f} {self.cfg.quote}"
        )

'''
s = s[:c] + CLOSE + s[d:]

MANAGE_OLD = '''            try:
                price = self.ex.fetch_price(sym)
                self._note_exchange_success()
                self._prices[sym] = price'''
MANAGE_NEW = '''            try:
                if self._sync_exchange_exit(pos):
                    continue
                price = self.ex.fetch_price(sym)
                self._note_exchange_success()
                self._prices[sym] = price'''
assert MANAGE_OLD in s, "STOP: _manage_positions anchor not found"
s = s.replace(MANAGE_OLD, MANAGE_NEW, 1)
s = s.replace("protected = bool(self.ex.has_protection(symbol))",
              "protected = self._has_protection(symbol, pos)", 1)
open(BACKEND_ROOT / "bot/engine.py", "w", encoding="utf-8").write(s)
print("patched bot/engine.py")

# ---------------- run.py ----------------
patch("run.py", [(
    "    engine = build_engine(cfg, CcxtExchange(cfg))\n    engine.notify_start()",
    "    engine = build_engine(cfg, CcxtExchange(cfg))\n    engine.reconcile()  # compare state.json with the real exchange before trading\n    engine.notify_start()",
)])
print("DONE. Now run: python -m pytest -q")
