from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import pandas as pd
import requests

from .alerts import Alerts
from .config import Config
from .exchange import BaseExchange, Fill
from .risk import RiskManager
from .store import JsonlStore
from .strategy import Signal

log = logging.getLogger("kairos.engine")

COLS = ["ts", "open", "high", "low", "close", "volume"]
MANUAL = "manual stop (STOP file found)"
DAILY = "daily loss limit reached"
ALERT_COOLDOWN_SECONDS = 15 * 60
PROTECT_COOLDOWN_SECONDS = 30 * 60  # no re-entry on a symbol after its protection failed


class ShutdownRequested(BaseException):
    """Raised by the SIGTERM handler to exit the main loop cleanly."""


@dataclass
class Position:
    id: str
    symbol: str
    qty: float
    entry: float
    stop_loss: float
    take_profit: float
    opened_at: str
    score: int
    reasons: list = field(default_factory=list)
    fee_open: float = 0.0
    protection: dict = field(default_factory=dict)
    base_before: float = 0.0  # coins of this asset already held before the buy (not ours)


class Engine:
    def __init__(self, cfg: Config, exchange: BaseExchange, scorer, risk: RiskManager,
                 store: JsonlStore, alerts: Alerts | None = None, clock=None):
        self.cfg, self.ex, self.scorer, self.risk = cfg, exchange, scorer, risk
        self.store, self.alerts = store, alerts or Alerts()
        if hasattr(self.ex, "error_notifier") or self.ex.__class__.__name__ == "CcxtExchange":
            self.ex.error_notifier = self._notify_error
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.positions: dict[str, Position] = {}
        self.history: list[dict] = []
        self.halt_reason: str | None = None
        self.halts = 0
        self.day = self.clock().date().isoformat()
        self.realized_today = 0.0
        self._prices: dict[str, float] = {}
        self._scores: dict[str, str] = {}
        self._steps = 0
        self._daily_trades = 0
        self._daily_wins = 0
        self._daily_losses = 0
        self._alert_times: dict[str, float] = {}
        self._protection_failures: dict[str, dict] = {}
        self._disabled_symbols: set[str] = set()
        self._entry_lock = threading.Lock()
        self._stop_new_entries = False
        self._exchange_error_type: str | None = None
        self._exchange_error_count = 0
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = cfg.data_dir / "state.json"
        self.stop_path = cfg.data_dir / "STOP"
        self._load_state()

    # ---------- state ----------
    def _save_state(self) -> None:
        state = {"day": self.day, "realized_today": self.realized_today,
                 "halt_reason": self.halt_reason,
                 "protection_failures": getattr(self, "_protection_failures", {}),
                 "disabled_symbols": sorted(getattr(self, "_disabled_symbols", set())),
                 "positions": [asdict(p) for p in self.positions.values()]}
        self.state_path.write_text(json.dumps(state, indent=2))

    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        s = json.loads(self.state_path.read_text())
        self.positions = {p["symbol"]: Position(**p) for p in s.get("positions", [])}
        self._protection_failures = s.get("protection_failures", {})
        self._disabled_symbols = set(s.get("disabled_symbols", []))
        if s.get("day") == self.day:
            self.realized_today = s.get("realized_today", 0.0)
            self.halt_reason = s.get("halt_reason")
        if self.positions:
            log.warning("Recovered %d open position(s) from state file", len(self.positions))

    @staticmethod
    def _owned(pos: Position, balance: float) -> float:
        """Part of the exchange balance that belongs to this trade (excludes coins held before it)."""
        return max(0.0, balance - getattr(pos, "base_before", 0.0))

    def _uses_protection(self) -> bool:
        return bool(getattr(self.ex, "supports_protection", False))

    def _exchange_take_profit(self, pos_or_symbol) -> float | None:
        """Keep Bybit's production spot protection to one stop order; TP stays bot-managed."""
        if getattr(getattr(self, "cfg", None), "mode", "") == "live" and getattr(self.ex, "supports_protection", False):
            return None
        return (pos_or_symbol.take_profit if hasattr(pos_or_symbol, "take_profit")
                else None)

    def _has_protection(self, symbol: str, pos: Position) -> bool:
        try:
            return bool(self.ex.has_protection(symbol, pos.protection or None))
        except TypeError:  # older/fake exchanges that only take the symbol
            return bool(self.ex.has_protection(symbol))

    def reconcile(self, trade_rows: list[dict] | None = None) -> None:
        """Run at startup: rebuild open trades, compare them to the REAL exchange, and make sure
        every real position has an exchange-side stop. Never sells a balance the bot did not open."""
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
                balance = self._owned(pos, float(self.ex.fetch_free(symbol.split("/")[0])))
                if balance < pos.qty * 0.1:
                    # the position is gone from the exchange (protective order fired, or closed by hand)
                    self._close_from_exchange(pos, default_reason="closed externally")
                    continue
                pos.qty = min(pos.qty, balance)
                if hasattr(self.ex, "has_protection") and getattr(self.ex, "supports_protection", True):
                    if not self._has_protection(symbol, pos):
                        self._restore_protection(pos)
                elif getattr(self.cfg, "mode", "") in ("demo", "live"):
                    self._warn_bot_side_stop(symbol)
            except Exception as exc:
                # one symbol failing must not stop the others; it stays bot-managed (bot-side stop)
                log.error("position reconciliation failed for %s (%s)", symbol, type(exc).__name__)
                self._notify_error(type(exc).__name__, f"reconcile failed for {symbol}; position and protection left in place")
                self._notify(f"RECONCILIATION FAILED for {symbol}; check the exchange. "
                             "Position stays on bot-side stop-loss only.")
        self._warn_untracked_balances()
        # Reconciliation may discover exchange-side exits and remove stale local positions.
        # Persist that result so a subsequent restart does not resurrect closed trades.
        if getattr(self, "state_path", None):
            self._save_state()

    def _restore_protection(self, pos: Position) -> None:
        if not hasattr(self.ex, "place_protection"):
            self._notify(f"RECONCILIATION WARNING {pos.symbol}: exchange protection is unavailable")
            return
        try:
            if pos.protection:  # stale ids from before the restart: clear leftovers first
                try:
                    self.ex.cancel_protection(pos.symbol, pos.protection)
                except Exception as exc:
                    log.warning("stale protection cleanup failed (%s)", type(exc).__name__)
                    raise
            pos.protection = self.ex.place_protection(
                pos.symbol, pos.qty, pos.stop_loss, self._exchange_take_profit(pos)) or {}
            self._notify(f"RECONCILED {pos.symbol}: protective order restored")
        except Exception as exc:
            log.error("could not restore protection for %s (%s)", pos.symbol, type(exc).__name__)
            if type(exc).__name__ == "InvalidNonce":
                self._notify_error("InvalidNonce", f"could not reconcile {pos.symbol}; existing protection was left in place")
                return
            self._record_protection_failure(pos.symbol)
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

    def _warn_bot_side_stop(self, symbol: str) -> None:
        log.critical("%s has bot-side stop-loss only; exchange protection is unavailable", symbol)
        self._notify(f"PROTECTION WARNING {symbol}: stop-loss is bot-side only. "
                     "The worker and network must stay online for it to be monitored.")

    # ---------- helpers ----------
    def _now(self) -> str:
        return self.clock().isoformat()

    def _decision(self, symbol: str, action: str, **kw) -> None:
        self.store.log_decision({"time": self._now(), "symbol": symbol, "action": action, **kw})

    def _notify(self, text: str) -> None:
        log.info(text)
        try:
            self.alerts.send(text)
        except Exception as exc:
            # Alert transports are best-effort and must never affect trading.
            log.warning("alert delivery failed (%s)", type(exc).__name__)

    def notify_start(self) -> None:
        self._notify(
            f"BOT STARTED | mode {self.cfg.mode} | exchange {self.cfg.exchange} | "
            f"symbols {', '.join(self.cfg.symbols)} | timeframe {self.cfg.timeframe} | "
            f"SL {self.cfg.stop_loss_pct:g}% | TP {self.cfg.take_profit_pct:g}% | "
            f"daily loss limit {self.cfg.daily_loss_limit:g} {self.cfg.quote} | "
            f"min score {self.cfg.min_score}"
        )

    def _notify_error(self, error_type: str, message: str) -> None:
        now = self.clock().timestamp()
        if now - self._alert_times.get(error_type, float("-inf")) < ALERT_COOLDOWN_SECONDS:
            return
        self._alert_times[error_type] = now
        self._notify(f"ERROR {error_type}: {message}")

    def enable_symbol(self, symbol: str) -> None:
        """Explicitly re-enable a symbol disabled by repeated protection failures."""
        self.__dict__.setdefault("_disabled_symbols", set()).discard(symbol)
        self.__dict__.setdefault("_protection_failures", {}).pop(symbol, None)
        if getattr(self, "state_path", None):
            self._save_state()

    def _record_protection_failure(self, symbol: str) -> None:
        today = self.clock().date().isoformat()
        failures = self.__dict__.setdefault("_protection_failures", {})
        disabled = self.__dict__.setdefault("_disabled_symbols", set())
        entry = failures.get(symbol, {})
        count = int(entry.get("count", 0)) if entry.get("day") == today else 0
        count += 1
        failures[symbol] = {"day": today, "count": count}
        if count >= 3 and symbol not in disabled:
            disabled.add(symbol)
            self._notify(f"TRADING DISABLED | {symbol} had 3 protection failures today. "
                         "Re-enable this symbol after checking its exchange-side stop.")
        if getattr(self, "state_path", None):
            self._save_state()

    def _note_exchange_success(self) -> None:
        self._exchange_error_type = None
        self._exchange_error_count = 0

    def _note_exchange_failure(self, exc: Exception) -> None:
        error_type = type(exc).__name__
        if error_type == "InvalidNonce":
            self._notify_error(error_type, "exchange clock sync retry failed; open positions and protection were left in place")
        if error_type == self._exchange_error_type:
            self._exchange_error_count += 1
        else:
            self._exchange_error_type = error_type
            self._exchange_error_count = 1
        if self._exchange_error_count == 5:
            self._notify_error(error_type, "5 consecutive exchange errors; bot will keep retrying")

    def _ping_healthcheck(self) -> None:
        url = os.getenv("HEALTHCHECK_URL", "").strip()
        if not url:
            return
        try:
            response = requests.get(url, timeout=5)
            if response.status_code >= 300:
                log.warning("healthcheck ping rejected (HTTP %d)", response.status_code)
        except Exception as exc:
            # Healthcheck URLs can contain secret tokens; don't log the URL or exception text.
            log.warning("healthcheck ping failed (%s)", type(exc).__name__)

    def _notify_shutdown(self) -> None:
        total = len(self.positions)
        unprotected = 0
        for symbol, pos in self.positions.items():
            protected = bool(pos.protection)
            if hasattr(self.ex, "has_protection"):
                try:
                    protected = self._has_protection(symbol, pos)
                except Exception:
                    protected = False
            if not protected:
                unprotected += 1
        if total == 0:
            self._notify("BOT SHUTDOWN | no open trades remain")
        else:
            self._notify(f"BOT SHUTDOWN | {total} open trade(s) remain; {unprotected} unprotected")

    def _daily_summary(self) -> None:
        self._notify(
            f"UTC DAILY SUMMARY | trades {self._daily_trades} | wins {self._daily_wins} | "
            f"losses {self._daily_losses} | PnL {self.realized_today:+.2f} {self.cfg.quote} | "
            f"open trades {len(self.positions)}"
        )

    def equity(self) -> float:
        free = self.ex.fetch_free(self.cfg.quote)
        held = sum(p.qty * self._prices.get(s, p.entry) for s, p in self.positions.items())
        return free + held

    def _record(self, pos: Position, status: str, exit_price=None, pnl=None, fees=None, reason=None) -> dict:
        return {"id": pos.id, "symbol": pos.symbol, "side": "buy", "qty": pos.qty, "entry": pos.entry,
                "exit": exit_price, "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "status": status, "pnl": pnl, "fees": fees, "score": pos.score, "reasons": pos.reasons,
                "exit_reason": reason, "mode": self.cfg.mode, "opened_at": pos.opened_at,
                "closed_at": self._now() if status == "closed" else None}

    # ---------- trading ----------
    def request_stop_accepting_entries(self) -> None:
        """Block new buys after the current in-flight entry and its protection finish."""
        lock = self.__dict__.get("_entry_lock")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_entry_lock"] = lock
        with lock:
            self.__dict__["_stop_new_entries"] = True

    def _open(self, sig, quote_cap: float | None = None) -> None:
        try:
            price = self.ex.fetch_price(sig.symbol)
            equity = self.equity()
            free_quote = self.ex.fetch_free(self.cfg.quote)
            base_before = (self.ex.fetch_free(sig.symbol.split("/")[0])
                           if self._uses_protection() else 0.0)
            self._note_exchange_success()
        except Exception as exc:
            self._note_exchange_failure(exc)
            raise
        qty = self.risk.position_size(equity, free_quote, price)
        if quote_cap is not None:
            qty = min(qty, quote_cap / price)
        if qty <= 0:
            self._decision(sig.symbol, "skip", note="position size is zero", score=sig.score)
            return
        lock = self.__dict__.get("_entry_lock")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_entry_lock"] = lock
        with lock:
            if self.__dict__.get("_stop_new_entries", False):
                self._decision(sig.symbol, "skip", note="worker is shutting down", score=sig.score)
                return
            try:
                fill = self.ex.market_buy(sig.symbol, qty)
                self._note_exchange_success()
            except Exception as exc:
                self._note_exchange_failure(exc)
                self._notify_error(type(exc).__name__, "buy order failed; check the demo exchange and balance")
                raise
            sl, tp = self.risk.levels(fill.price)
            pos = Position(str(uuid.uuid4()), sig.symbol, fill.qty, fill.price, sl, tp,
                           self._now(), sig.score, sig.reasons, fill.fee, base_before=base_before)
            self.positions[sig.symbol] = pos
            if self._uses_protection():
                try:
                    # Attach the exchange stop immediately after the fill, before database I/O.
                    exchange_take = None if (getattr(self.cfg, "mode", "") == "live"
                                             and self._uses_protection()) else tp
                    pos.protection = self.ex.place_protection(
                        pos.symbol, pos.qty, sl, exchange_take) or {}
                    self._note_exchange_success()
                except Exception as exc:
                    # Rule: never hold an unprotected position. Get out immediately.
                    # Exchange exception messages can contain signed request details. Log type only.
                    log.error("protective orders failed for %s (%s)", pos.symbol, type(exc).__name__)
                    self._record_protection_failure(pos.symbol)
                    self.__dict__.setdefault("_protect_cooldown", {})[pos.symbol] = (
                        self.clock().timestamp() + PROTECT_COOLDOWN_SECONDS)
                    self._notify(f"PROTECTION FAILED {pos.symbol} ({type(exc).__name__}); "
                                 "closing the position now and pausing entries on it for 30 minutes")
                    try:
                        self._close(pos, "protection failed")
                    except Exception:
                        self.store.upsert_trade(self._record(pos, "open"))
                        self._notify(f"URGENT: {pos.symbol} is open WITHOUT protection and could not be closed. "
                                     "Check the exchange now.")
                    return
            elif getattr(self.cfg, "mode", "") in ("demo", "live"):
                # This exchange has no exchange-side conditional stop support.
                # Be explicit that the stop depends on this process and network.
                self._warn_bot_side_stop(pos.symbol)
            self.store.upsert_trade(self._record(pos, "open"))
        self._decision(sig.symbol, "open", score=sig.score, reasons=sig.reasons)
        top_reasons = "; ".join(str(reason) for reason in sig.reasons[:3]) or "none"
        self._notify(
            f"OPEN | {pos.symbol} | qty {pos.qty:.8g} | entry {pos.entry:.8g} | "
            f"stop-loss {sl:.8g} | take-profit {tp:.8g} | score {sig.score} | reasons: {top_reasons}"
        )

    def run_demo_smoke_trade(self, quote_cap: float = 10.0) -> dict:
        """Place and immediately close one small demo order to verify the order/alert path."""
        if self.cfg.mode != "demo":
            raise ValueError("smoke trades are only allowed in demo mode")
        if self.positions:
            raise RuntimeError("close existing positions before running a demo smoke trade")
        if quote_cap <= 0 or quote_cap > 25:
            raise ValueError("demo smoke trade size must be between 0 and 25 quote units")
        symbol = self.cfg.symbols[0]
        self._open(Signal(symbol, 100, 0.0, ["explicit demo smoke test"]), quote_cap=quote_cap)
        pos = self.positions.get(symbol)
        if pos is None:
            raise RuntimeError("demo smoke trade could not open; check balance and exchange minimums")
        try:
            self._close(pos, "demo smoke test close")
        except Exception:
            self.halt_reason = "demo smoke test close failed; inspect the demo exchange immediately"
            self._save_state()
            self._notify("URGENT: demo smoke order opened but could not be closed; inspect the demo account")
            raise
        return self.history[-1]

    def _close(self, pos: Position, reason: str) -> None:
        # 1) cancel exchange-side protection FIRST so it can never sell after we do
        if pos.protection:
            try:
                self.ex.cancel_protection(pos.symbol, pos.protection)
            except Exception as exc:
                # cannot confirm the orders are gone: if the position is already gone it was the
                # exchange that closed it, otherwise stay protected and retry later
                if self._position_gone(pos):
                    self._close_from_exchange(pos)
                    return
                self._note_exchange_failure(exc)
                self._notify_error(type(exc).__name__, "could not cancel protective orders; position kept open")
                raise
            pos.protection = {}
        # 2) the exchange may have closed the position already (stop/take triggered)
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
            return self._owned(pos, float(self.ex.fetch_free(pos.symbol.split("/")[0]))) < pos.qty * 0.1
        except Exception:
            return False

    def _rearm_protection(self, pos: Position) -> None:
        """A sell failed after we cancelled protection: put the stop back so the position is not naked."""
        if not self._uses_protection() or pos.protection:
            return
        try:
            pos.protection = self.ex.place_protection(
                pos.symbol, pos.qty, pos.stop_loss, self._exchange_take_profit(pos)) or {}
        except Exception as exc:
            log.error("could not re-arm protection for %s (%s)", pos.symbol, type(exc).__name__)
            if type(exc).__name__ != "InvalidNonce":
                self._record_protection_failure(pos.symbol)
            self._notify(f"UNPROTECTED {pos.symbol}: sell failed and protection could not be restored")

    def _close_from_exchange(self, pos: Position, default_reason: str = "exchange exit") -> None:
        """The position no longer exists on the exchange. Record how it closed; never sell again."""
        found = None
        try:
            found = self.ex.protection_fill(pos.symbol, pos.protection)
        except Exception as exc:
            log.warning("protective fill lookup failed (%s)", type(exc).__name__)
        try:  # remove the leftover sibling order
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
        """Before price checks: did the exchange-side stop/take already close this position?"""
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

    def _halt(self, reason: str, close_all: bool) -> None:
        self.halt_reason = reason
        self.halts += 1
        if DAILY in reason.lower():
            self._notify(f"BOT HALTED | daily loss limit reached ({reason})")
        elif "stop file" in reason.lower() or "manual" in reason.lower():
            self._notify("BOT HALTED | STOP file detected")
        else:
            self._notify(f"BOT HALTED | {reason}")
        if close_all:
            for pos in list(self.positions.values()):
                try:
                    self._close(pos, f"halt: {reason}")
                except Exception as e:
                    # ccxt errors may include signed URLs or request credentials.
                    log.error("could not close %s during halt (%s)", pos.symbol, type(e).__name__)

    def _roll_day(self) -> None:
        today = self.clock().date().isoformat()
        if today != self.day:
            self._daily_summary()
            self.day, self.realized_today = today, 0.0
            self._daily_trades = self._daily_wins = self._daily_losses = 0
            if self.halt_reason == DAILY:
                self.halt_reason = None
                self._notify("BOT RESUMED | daily loss limit reset at 00:00 UTC")

    def _manage_positions(self) -> None:
        for sym, pos in list(self.positions.items()):
            try:
                if self._sync_exchange_exit(pos):
                    continue
                price = self.ex.fetch_price(sym)
                self._note_exchange_success()
                self._prices[sym] = price
                reason = self.risk.check_exit(pos, price)
                if reason:
                    self._close(pos, reason)
            except Exception as e:
                self._note_exchange_failure(e)
                log.error("managing %s failed (%s)", sym, type(e).__name__)
                if type(e).__name__ == "InvalidNonce":
                    self._notify_error("InvalidNonce", f"signed request failed for {sym}; position and protection left in place")

    def _check_daily_cap(self) -> None:
        unreal = sum((self._prices.get(s, p.entry) - p.entry) * p.qty for s, p in self.positions.items())
        if self.risk.daily_limit_hit(self.realized_today + unreal):
            self._halt(DAILY, close_all=True)

    def _look_for_entries(self) -> None:
        for sym in self.cfg.symbols:
            if self.__dict__.get("_stop_new_entries", False):
                break
            if sym in self.positions:
                continue
            if sym in self._disabled_symbols:
                self._scores[sym] = f"{sym} score n/a (disabled after protection failures)"
                continue
            until = getattr(self, "_protect_cooldown", {}).get(sym)
            if until and self.clock().timestamp() < until:
                self._scores[sym] = f"{sym} score n/a (paused after protection failure)"
                continue
            ok, why = self.risk.can_open(len(self.positions))
            if not ok:
                self._scores[sym] = f"{sym} score n/a (blocked: yes)"
                log.debug("%s entry blocked: %s", sym, why)
                self._decision(sym, "skip", note=why)
                break
            scored = False
            try:
                df = pd.DataFrame(self.ex.fetch_closed_candles(sym, self.cfg.timeframe, 200), columns=COLS)
                self._note_exchange_success()
                sig = self.scorer.score(sym, df)
                scored = True
                try:
                    bar_time = pd.to_datetime(df["ts"].iloc[-1], unit="ms", utc=True).strftime("%H:%MZ")
                except (IndexError, TypeError, ValueError):
                    bar_time = "n/a"
                reasons = "; ".join(sig.reasons) or "no confirmations"
                blocked = not sig.trend_confirmed or sig.score < self.cfg.min_score
                self._scores[sym] = f"{sym} score {sig.score} (blocked: {'yes' if blocked else 'no'})"
                log.debug(
                    "%s score detail: %d (bar %s; trend confirmed: %s; %s)",
                    sym, sig.score, bar_time, sig.trend_confirmed, reasons,
                )
                if not sig.trend_confirmed:
                    self._decision(sym, "skip", score=sig.score, reasons=sig.reasons,
                                   note="trend not confirmed; entry blocked")
                    continue
                if sig.score < self.cfg.min_score:
                    self._decision(sym, "skip", score=sig.score, reasons=sig.reasons, note="score below threshold")
                    continue
                self._open(sig)
            except Exception as e:
                if not scored:
                    self._scores[sym] = f"{sym} score n/a (blocked: yes)"
                    self._note_exchange_failure(e)
                log.error("entry check for %s failed (%s; will retry next loop)", sym, type(e).__name__)

    # ---------- main loop ----------
    def step(self) -> None:
        self._roll_day()
        stop = self.stop_path.exists()
        if stop and self.halt_reason != MANUAL:
            self._halt(MANUAL, close_all=True)
        elif not stop and self.halt_reason == MANUAL:
            self.halt_reason = None
            self._notify("BOT RESUMED | STOP file removed")
        self._manage_positions()
        if not self.halt_reason:
            self._check_daily_cap()
        if not self.halt_reason:
            self._look_for_entries()
        self._steps += 1
        if self._steps % 10 == 1:  # first loop, then about every 5 minutes at 30s loops
            scores = ", ".join(self._scores.values()) or "none yet"
            log.info("Alive. Scores (need %d to trade): %s | open trades: %d | %s",
                     self.cfg.min_score, scores, len(self.positions), self.halt_reason or "running")
        self._save_state()

    def run_forever(self, start_notified: bool = False) -> None:
        errors = 0
        error_streak_type = None
        next_healthcheck = 0.0
        previous_sigterm = None

        def request_shutdown(_signum, _frame):
            raise ShutdownRequested()

        try:
            previous_sigterm = signal.signal(signal.SIGTERM, request_shutdown)
        except (ValueError, AttributeError):  # Not the main thread or platform lacks SIGTERM.
            previous_sigterm = None

        log.info("Kairos Trade bot running (%s mode). Create %s to stop it safely.", self.cfg.mode, self.stop_path)
        if not start_notified:
            self.notify_start()
        try:
            while True:
                try:
                    self.step()
                    errors = 0
                    error_streak_type = None
                    now = time.monotonic()
                    if now >= next_healthcheck:
                        self._ping_healthcheck()
                        next_healthcheck = now + 60
                except Exception as e:
                    error_type = type(e).__name__
                    errors = errors + 1 if error_type == error_streak_type else 1
                    error_streak_type = error_type
                    # Exchange exception messages can contain signed request details.
                    log.error("loop error (%d in a row): %s", errors, error_type)
                    if errors == 5:
                        self._notify_error(error_type, "5 consecutive loop/exchange errors; bot will keep retrying")
                time.sleep(self.cfg.loop_seconds)
        except (KeyboardInterrupt, ShutdownRequested):
            if self.cfg.close_on_exit:
                for pos in list(self.positions.values()):
                    try:
                        self._close(pos, "halt: bot shutdown")
                    except Exception as exc:
                        log.error("shutdown close failed (%s)", type(exc).__name__)
                self._save_state()
            elif self.positions:
                log.warning("Bot stopped with %d open position(s)", len(self.positions))
        finally:
            self._notify_shutdown()
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)
