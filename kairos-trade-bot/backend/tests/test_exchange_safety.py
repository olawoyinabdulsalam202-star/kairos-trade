from bot.exchange import CcxtExchange
from bot.config import Config
from types import SimpleNamespace


class FakeCcxt:
    id = "binance"

    def __init__(self):
        self.calls = 0
        self.params = []

    def fetch_order(self, order_id, symbol, params=None):
        self.calls += 1
        self.params.append(params)
        if self.calls == 1:
            raise TimeoutError("not indexed")
        return {"average": 12.5, "filled": 2}


class FakeBybit(FakeCcxt):
    id = "bybit"


def _client_factory(monkeypatch, exchange_id="bybit"):
    calls = []

    class Client:
        id = exchange_id
        def __init__(self, _config):
            pass
        def enable_demo_trading(self, enabled):
            calls.append(("bybit_demo", enabled))
        def set_sandbox_mode(self, enabled):
            calls.append(("sandbox", enabled))
        def load_markets(self):
            calls.append(("load_markets",))

    factory = lambda config: Client(config)
    monkeypatch.setitem(__import__("sys").modules, "ccxt",
                        SimpleNamespace(**{exchange_id: factory}))
    return calls


def _exchange_config(mode, *, allow_live=False, confirmed=False):
    return Config(
        mode=mode, exchange="bybit", api_key="test-key", api_secret="test-secret",
        plan="pro", allow_live=allow_live, live_confirmed=confirmed,
    )


def test_demo_mode_selects_bybit_demo_endpoint(monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE", "false")
    calls = _client_factory(monkeypatch)

    CcxtExchange(_exchange_config("demo"))

    assert calls == [("bybit_demo", True), ("load_markets",)]


def test_live_mode_selects_production_endpoint_only_after_all_guards(monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE", "true")
    calls = _client_factory(monkeypatch)

    CcxtExchange(_exchange_config("live", allow_live=True, confirmed=True))

    assert calls == [("load_markets",)]


def test_live_mode_never_constructs_exchange_without_confirm_and_server_flag(monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE", "false")
    calls = _client_factory(monkeypatch)

    try:
        CcxtExchange(_exchange_config("live", allow_live=True, confirmed=True))
    except ValueError as exc:
        assert "live trading" in str(exc)
    else:
        raise AssertionError("live construction must require the server flag")

    monkeypatch.setenv("ALLOW_LIVE", "true")
    try:
        CcxtExchange(_exchange_config("live", allow_live=True, confirmed=False))
    except ValueError as exc:
        assert "live trading" in str(exc)
    else:
        raise AssertionError("live construction must require explicit confirmation")
    assert calls == []


def test_demo_plan_cannot_construct_live_exchange_even_with_server_flag(monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE", "true")
    calls = _client_factory(monkeypatch)
    cfg = _exchange_config("live", allow_live=True, confirmed=True)
    cfg.plan = "demo"

    try:
        CcxtExchange(cfg)
    except ValueError as exc:
        assert "Pro/Elite" in str(exc)
    else:
        raise AssertionError("Demo plan must not select a live exchange endpoint")

    assert calls == []


def test_fill_retries_lookup_and_uses_resolved_fill(monkeypatch):
    exchange = object.__new__(CcxtExchange)
    exchange.ex = FakeCcxt()
    exchange.fee_rate = 0.001
    monkeypatch.setattr("bot.exchange.time.sleep", lambda _: None)
    fill = exchange._fill("BTC/USDT", {"id": "x"}, 9)
    assert exchange.ex.calls == 2
    assert fill.price == 12.5 and fill.qty == 2


def test_bybit_order_lookup_acknowledges_unified_account_limit(monkeypatch):
    exchange = object.__new__(CcxtExchange)
    exchange.ex, exchange.fee_rate = FakeBybit(), 0.001
    monkeypatch.setattr("bot.exchange.time.sleep", lambda _: None)
    fill = exchange._fill("BTC/USDT", {"id": "x"}, 1)
    assert fill.price == 12.5
    assert exchange.ex.params == [{"acknowledged": True}, {"acknowledged": True}]


def test_fill_falls_back_to_ticker_when_lookup_has_no_price(monkeypatch):
    class Empty(FakeCcxt):
        def fetch_order(self, order_id, symbol, params=None):
            return {"id": order_id}

    exchange = object.__new__(CcxtExchange)
    exchange.ex, exchange.fee_rate = Empty(), 0.001
    exchange.fetch_price = lambda _: 14.0
    monkeypatch.setattr("bot.exchange.time.sleep", lambda _: None)
    fill = exchange._fill("BTC/USDT", {"id": "x"}, 3)
    assert fill.price == 14 and fill.qty == 3
