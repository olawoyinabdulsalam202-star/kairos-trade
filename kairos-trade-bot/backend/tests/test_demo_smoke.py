from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from bot.engine import Engine
from bot.exchange import Fill


class FakeExchange:
    def __init__(self):
        self.buys = []
        self.sells = []

    def fetch_price(self, symbol):
        return 100.0

    def fetch_free(self, currency):
        return 1000.0 if currency == "USDT" else 0.0

    def market_buy(self, symbol, qty):
        self.buys.append(qty)
        return Fill(100.0, qty, 0.01)

    def market_sell(self, symbol, qty):
        self.sells.append(qty)
        return Fill(100.1, qty, 0.01)


class FakeRisk:
    def position_size(self, equity, free_quote, price):
        return 1.0

    def levels(self, price):
        return price * 0.985, price * 1.03


class FakeStore:
    def __init__(self):
        self.trades = []

    def upsert_trade(self, trade):
        self.trades.append(trade)

    def log_decision(self, decision):
        pass


class FakeAlerts:
    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(message)


def make_engine(mode="demo"):
    engine = object.__new__(Engine)
    engine.cfg = SimpleNamespace(mode=mode, quote="USDT", symbols=["BTC/USDT"])
    engine.ex, engine.risk = FakeExchange(), FakeRisk()
    engine.positions, engine.history = {}, []
    engine.store, engine.alerts = FakeStore(), FakeAlerts()
    engine.clock = lambda: datetime.now(timezone.utc)
    engine.realized_today = 0.0
    engine._prices = {}
    engine._daily_trades = engine._daily_wins = engine._daily_losses = 0
    engine._alert_times = {}
    engine._exchange_error_type, engine._exchange_error_count = None, 0
    return engine


def test_smoke_trade_bypasses_signal_but_caps_order_and_closes():
    engine = make_engine()
    result = engine.run_demo_smoke_trade(10.0)
    assert engine.ex.buys == pytest.approx([0.1])
    assert engine.ex.sells == pytest.approx([0.1])
    assert result["status"] == "closed"
    assert result["exit_reason"] == "demo smoke test close"
    assert len(engine.alerts.messages) == 3
    assert "PROTECTION WARNING" in engine.alerts.messages[0]
    assert engine.alerts.messages[1].startswith("OPEN |")
    assert engine.alerts.messages[2].startswith("CLOSE |")


def test_smoke_trade_is_refused_outside_demo():
    with pytest.raises(ValueError, match="demo mode"):
        make_engine("live").run_demo_smoke_trade()
