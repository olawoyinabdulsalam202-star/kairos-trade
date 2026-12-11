"""Kairos Trade bot, Phase 1.

  python run.py sim --steps 1500   offline simulation on synthetic data (no keys needed)
  python run.py check              test your demo API keys and show prices/balance
  python run.py demo               run the bot on your exchange demo account
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import time
from logging.handlers import RotatingFileHandler

from bot.alerts import Alerts
from bot.config import Config
from bot.engine import Engine
from bot.exchange import CcxtExchange, PaperExchange, SyntheticFeed
from bot.risk import RiskManager
from bot.store import make_store
from bot.strategy import RuleScorer


def setup_logging(cfg: Config, level=logging.INFO) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    for h in (logging.StreamHandler(), RotatingFileHandler(cfg.data_dir / "bot.log", maxBytes=2_000_000, backupCount=3)):
        h.setFormatter(fmt)
        root.addHandler(h)


def build_engine(cfg: Config, exchange, clock=None) -> Engine:
    return Engine(cfg, exchange, RuleScorer(), RiskManager(cfg), make_store(cfg),
                  Alerts(cfg.telegram_token, cfg.telegram_chat_id), clock)


def cmd_sim(args) -> None:
    os.environ["MODE"] = "sim"
    cfg = Config.from_env()
    cfg.store, cfg.data_dir = "jsonl", cfg.data_dir / "sim"
    shutil.rmtree(cfg.data_dir, ignore_errors=True)
    setup_logging(cfg, logging.INFO if args.verbose else logging.WARNING)
    feed = SyntheticFeed(cfg.symbols, total=args.steps + 200, seed=args.seed)
    ex = PaperExchange(cfg, feed)
    engine = build_engine(cfg, ex, clock=feed.now)
    start, curve = ex.fetch_free(cfg.quote), []
    for _ in range(args.steps):
        engine.step()
        curve.append(engine.equity())
        feed.step()
    peak, mdd = curve[0], 0.0
    for e in curve:
        peak = max(peak, e)
        mdd = max(mdd, (peak - e) / peak * 100)
    h = engine.history
    wins = sum(1 for t in h if t["pnl"] > 0)
    print("\n=== SIMULATION SUMMARY (synthetic data, tests the plumbing only) ===")
    print(f"steps: {args.steps}   closed trades: {len(h)}   open now: {len(engine.positions)}")
    print(f"win rate: {wins / len(h) * 100:.0f}%" if h else "win rate: n/a")
    print(f"net PnL after fees: {sum(t['pnl'] for t in h):+.2f}   fees paid: {sum(t['fees'] for t in h):.2f}")
    print(f"start equity: {start:.2f}   end equity: {curve[-1]:.2f}   max drawdown: {mdd:.1f}%")
    print(f"daily-limit halts triggered: {engine.halts}")
    print(f"logs and trades saved in {cfg.data_dir}")


def cmd_check(_args) -> None:
    cfg = Config.from_env()
    setup_logging(cfg)
    ex = CcxtExchange(cfg)
    print(f"Connected to {cfg.exchange} DEMO. Free {cfg.quote}: {ex.fetch_free(cfg.quote):.2f}")
    for s in cfg.symbols:
        print(f"{s}: last price {ex.fetch_price(s)}, candles ok: {len(ex.fetch_closed_candles(s, cfg.timeframe, 60))}")


def cmd_demo(_args) -> None:
    cfg = Config.from_env()
    if cfg.mode != "demo":
        raise SystemExit("Set MODE=demo in .env (Phase 1 never trades real money).")
    setup_logging(cfg)
    engine = build_engine(cfg, CcxtExchange(cfg))
    engine.reconcile()  # compare state.json with the real exchange before trading
    engine.notify_start()
    if _args.test_trade:
        rec = engine.run_demo_smoke_trade(quote_cap=10.0)
        logging.info("Demo smoke trade completed: %s PnL %+.4f", rec["symbol"], rec["pnl"])
    engine.run_forever(start_notified=True)


def verify_strategy_demo(cfg, minutes: int, *, exchange_factory=None, engine_factory=None,
                         monotonic=None, sleep=None, output=print) -> int:
    """Observe the real scorer on Bybit demo; never manufacture a signal or smoke trade.

    Returns 0 after a strategy entry was protected and closed, 2 when the observation
    window expires without a signal, and 1 on a verification/safety failure.
    """
    if cfg.mode != "demo" or cfg.exchange != "bybit":
        output("Strategy verification requires MODE=demo and EXCHANGE=bybit; no order was placed.")
        return 1
    if not 1 <= minutes <= 720:
        output("Observation window must be between 1 and 720 minutes; no order was placed.")
        return 1

    exchange_factory = exchange_factory or CcxtExchange
    engine_factory = engine_factory or build_engine
    monotonic = monotonic or time.monotonic
    sleep = sleep or time.sleep
    engine = None
    baseline_position_ids = None
    reconciliation_complete = False
    stage = "Bybit demo API initialization"

    def close_verification_positions() -> bool:
        """Verify protection, then close only positions opened by this invocation."""
        if not engine or baseline_position_ids is None or not reconciliation_complete:
            return True
        verification_positions = [pos for pos in engine.positions.values()
                                  if pos.id not in baseline_position_ids]
        if not verification_positions:
            return True
        protection_ok = True
        for pos in verification_positions:
            try:
                protected = engine._has_protection(pos.symbol, pos)
            except Exception as exc:
                protected = False
                output(f"Protection lookup failed ({type(exc).__name__}).")
            protection_ok = protection_ok and protected
            output(f"{pos.symbol} exchange stop and take-profit visible: {protected}")
            try:
                engine._close(pos, "strategy verification close")
            except Exception as exc:
                output(f"Could not close verification position ({type(exc).__name__}); position remains tracked.")
        try:
            engine._save_state()
        except Exception as exc:
            output(f"Could not persist verification state ({type(exc).__name__}).")
            return False
        remaining_verification_positions = [pos for pos in engine.positions.values()
                                            if pos.id not in baseline_position_ids]
        return protection_ok and not remaining_verification_positions

    try:
        exchange = exchange_factory(cfg)
        if not getattr(exchange, "supports_protection", False):
            output("Exchange-side stop protection is unavailable; no strategy observation started.")
            return 1
        stage = "engine initialization"
        engine = engine_factory(cfg, exchange)
        baseline_position_ids = {pos.id for pos in engine.positions.values()}
        stage = "startup reconciliation"
        engine.reconcile()
        baseline_position_ids.update(pos.id for pos in engine.positions.values())
        reconciliation_complete = True
        if engine.positions:
            output("Existing position remains after reconciliation; refusing to start a verification trade.")
            return 1

        # Bound demo exposure for this check without changing the scorer, threshold, symbols,
        # sizing, stop-loss, or take-profit settings.
        engine.cfg.max_open_trades = min(engine.cfg.max_open_trades, 1)
        output(f"Observing the configured strategy on Bybit demo for up to {minutes} minute(s).")
        deadline = monotonic() + minutes * 60
        while monotonic() < deadline:
            history_start = len(engine.history)
            stage = "strategy observation"
            engine.step()
            if any(row.get("exit_reason") == "protection failed"
                   for row in engine.history[history_start:]):
                output("The strategy entry could not be protected; the engine attempted its safety close.")
                close_verification_positions()
                return 1
            if engine.positions:
                closed = close_verification_positions()
                if closed:
                    output("Strategy-driven demo entry was protected and closed.")
                    return 0
                output("Verification did not confirm protection and closure; inspect the demo account now.")
                return 1
            remaining = deadline - monotonic()
            if remaining > 0:
                sleep(min(max(1, engine.cfg.loop_seconds), remaining))

        output("No qualifying strategy signal appeared; no order was placed by this check.")
        return 2
    except KeyboardInterrupt:
        output("Strategy verification interrupted.")
        return 130 if close_verification_positions() else 1
    except Exception as exc:
        if type(exc).__name__ in {"NetworkError", "RequestTimeout", "ExchangeNotAvailable"}:
            output(f"Network failure during {stage}. Check DNS and VPN/proxy connectivity; "
                   "inspect Bybit Demo orders before retrying.")
        else:
            output(f"Strategy verification stopped during {stage} ({type(exc).__name__}); "
                   "no exception text was exposed.")
        return 1 if close_verification_positions() else 1
    finally:
        if engine:
            try:
                engine._save_state()
            except Exception as exc:
                output(f"Final state save failed ({type(exc).__name__}).")


def cmd_strategy_check(args) -> None:
    cfg = Config.from_env()
    setup_logging(cfg)
    raise SystemExit(verify_strategy_demo(cfg, args.minutes))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sim")
    s.add_argument("--steps", type=int, default=1500)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(fn=cmd_sim)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    demo = sub.add_parser("demo")
    demo.add_argument("--test-trade", action="store_true",
                      help="place and immediately close one small demo order to test exchange and Telegram")
    demo.set_defaults(fn=cmd_demo)
    strategy_check = sub.add_parser(
        "verify-strategy",
        help="observe the real strategy on Bybit demo; no signal is forced",
    )
    strategy_check.add_argument("--minutes", type=int, default=60)
    strategy_check.set_defaults(fn=cmd_strategy_check)
    a = p.parse_args()
    a.fn(a)
