from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.engine import DAILY, MANUAL, Engine, Position
from bot.exchange import Fill
from bot.strategy import Signal


class FakeAlerts:
    def __init__(self, fail=False):
        self.messages = []
        self.fail = fail

    def send(self, text):
        if self.fail:
            raise RuntimeError("simulated Telegram failure")
        self.messages.append(text)


class FakeExchange:
    def __init__(self, fail_buy=False, fail_sell=False, protected=False):
        self.fail_buy, self.fail_sell, self.protected = fail_buy, fail_sell, protected

    def fetch_price(self, symbol):
        return 100.0

    def fetch_free(self, currency):
        return 1000.0 if currency == "USDT" else 0.0

    def market_buy(self, symbol, qty):
        if self.fail_buy:
            raise RuntimeError("exchange buy failure")
        return Fill(100, qty, 0.1)

    def market_sell(self, symbol, qty):
        if self.fail_sell:
            raise RuntimeError("exchange sell failure")
        return Fill(102, qty, 0.1)

    def has_protection(self, symbol):
        return self.protected


class FakeRisk:
    def position_size(self, equity, free_quote, price):
        return 1.0

    def levels(self, price):
        return 98.5, 103.0

    def can_open(self, count):
        return True, ""

    def daily_limit_hit(self, pnl):
        return False


class FakeStore:
    def __init__(self):
        self.trades, self.decisions = [], []

    def upsert_trade(self, trade):
        self.trades.append(trade)

    def log_decision(self, decision):
        self.decisions.append(decision)


class FakeStatePath:
    def write_text(self, text):
        self.text = text


def make_engine(*, now=None, alerts=None, exchange=None):
    engine = object.__new__(Engine)
    engine.cfg = SimpleNamespace(
        mode="demo", exchange="bybit", symbols=["BTC/USDT"], timeframe="15m",
        stop_loss_pct=1.5, take_profit_pct=3, daily_loss_limit=300,
        min_score=70, quote="USDT", loop_seconds=1, close_on_exit=False,
    )
    engine.clock = lambda: now or datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
    engine.alerts = alerts or FakeAlerts()
    engine.ex, engine.risk, engine.store = exchange or FakeExchange(), FakeRisk(), FakeStore()
    engine.positions, engine.history = {}, []
    engine.realized_today, engine.day = 0.0, engine.clock().date().isoformat()
    engine._prices, engine._scores, engine._steps = {}, {}, 0
    engine._daily_trades = engine._daily_wins = engine._daily_losses = 0
    engine._alert_times = {}
    engine._exchange_error_type, engine._exchange_error_count = None, 0
    engine.state_path = FakeStatePath()
    engine.stop_path = SimpleNamespace(exists=lambda: False)
    engine.halt_reason, engine.halts = None, 0
    return engine


def test_start_message_includes_settings_but_no_credentials():
    alerts = FakeAlerts()
    engine = make_engine(alerts=alerts)
    engine.cfg.api_key = "DO_NOT_SEND_KEY"
    engine.notify_start()
    message = alerts.messages[-1]
    for value in ("demo", "bybit", "BTC/USDT", "15m", "1.5%", "3%", "300 USDT", "70"):
        assert value in message
    assert "DO_NOT_SEND_KEY" not in message


def test_open_and_close_messages_have_requested_fields():
    alerts = FakeAlerts()
    engine = make_engine(alerts=alerts)
    engine._open(Signal("BTC/USDT", 84, 100, ["trend confirmed", "RSI healthy", "volume rising", "extra"]))
    opened = alerts.messages[-1]
    for value in ("BTC/USDT", "qty 1", "entry 100", "stop-loss 98.5", "take-profit 103", "score 84", "trend confirmed", "RSI healthy"):
        assert value in opened
    engine._close(engine.positions["BTC/USDT"], "stop-loss hit")
    closed = alerts.messages[-1]
    for value in ("entry 100", "exit 102", "reason stop-loss", "PnL +1.8000 USDT", "today +1.8000 USDT"):
        assert value in closed


def test_halt_and_resume_alerts_cover_stop_and_daily_limit():
    alerts = FakeAlerts()
    engine = make_engine(alerts=alerts)
    engine._halt(MANUAL, close_all=False)
    assert "STOP file" in alerts.messages[-1]
    engine._notify("BOT RESUMED | STOP file removed")
    assert "BOT RESUMED" in alerts.messages[-1]
    engine._halt(DAILY, close_all=False)
    assert "daily loss limit" in alerts.messages[-1]


def test_daily_rollover_sends_summary_then_resume():
    alerts = FakeAlerts()
    next_day = [datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)]
    engine = make_engine(alerts=alerts)
    engine.clock = lambda: next_day[0]
    engine.realized_today = -12.5
    engine._daily_trades, engine._daily_wins, engine._daily_losses = 4, 2, 2
    engine.halt_reason = DAILY
    engine._roll_day()
    assert "trades 4" in alerts.messages[0] and "wins 2" in alerts.messages[0]
    assert "PnL -12.50 USDT" in alerts.messages[0]
    assert "BOT RESUMED" in alerts.messages[1]
    assert engine.realized_today == 0


def test_error_alert_throttled_by_type_for_15_minutes():
    alerts = FakeAlerts()
    current = [datetime(2026, 11, 12, 12, tzinfo=timezone.utc)]
    engine = make_engine(alerts=alerts)
    engine.clock = lambda: current[0]
    for _ in range(5):
        engine._note_exchange_failure(TimeoutError())
    assert len(alerts.messages) == 1
    engine._notify_error("TimeoutError", "order failed")
    assert len(alerts.messages) == 1
    current[0] += timedelta(minutes=15)
    engine._notify_error("TimeoutError", "order failed")
    assert len(alerts.messages) == 2


def test_failed_order_alerts_and_alert_transport_failures_do_not_raise():
    engine = make_engine(exchange=FakeExchange(fail_buy=True))
    with pytest.raises(RuntimeError):
        engine._open(Signal("BTC/USDT", 80, 100, []))
    assert "buy order failed" in engine.alerts.messages[-1]

    failing_alerts = FakeAlerts(fail=True)
    make_engine(alerts=failing_alerts)._notify("does not raise")


def test_healthcheck_ping_and_shutdown_protection_report(monkeypatch):
    alerts = FakeAlerts()
    engine = make_engine(alerts=alerts, exchange=FakeExchange(protected=False))
    engine.positions["BTC/USDT"] = Position("p", "BTC/USDT", 1, 100, 98, 103, "now", 80)
    monkeypatch.setenv("HEALTHCHECK_URL", "https://healthcheck.invalid/token")
    seen = []
    monkeypatch.setattr("bot.engine.requests.get", lambda url, timeout: seen.append((url, timeout)) or SimpleNamespace(status_code=200))
    engine._ping_healthcheck()
    engine._notify_shutdown()
    assert seen == [("https://healthcheck.invalid/token", 5)]
    assert "1 unprotected" in alerts.messages[-1]


def test_main_loop_sends_start_and_shutdown_notifications(monkeypatch):
    alerts = FakeAlerts()
    engine = make_engine(alerts=alerts)
    engine.step = lambda: None
    monkeypatch.delenv("HEALTHCHECK_URL", raising=False)
    monkeypatch.setattr("bot.engine.time.sleep", lambda _seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
    engine.run_forever()
    assert alerts.messages[0].startswith("BOT STARTED")
    assert alerts.messages[-1] == "BOT SHUTDOWN | no open trades remain"

