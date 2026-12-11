"""Exchange-side protection (Phase 2b). Fake exchanges only, no network."""
import ccxt
import pytest
from pathlib import Path
from uuid import uuid4

from bot.engine import Engine, Position
from bot.exchange import CcxtExchange, Fill


class FakeAlerts:
    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)


class FakeStore:
    def __init__(self):
        self.rows = []

    def upsert_trade(self, row):
        self.rows.append(row)

    def log_decision(self, row):
        pass


class Cfg:
    quote, mode, fee_rate, symbols = "USDT", "demo", 0.001, ["BTC/USDT"]


class ProtectedExchange:
    """Behaves like a Bybit-spot exchange that supports protective orders."""
    supports_protection = True

    def __init__(self, base=1.0):
        self.base, self.protected, self.calls = base, False, []
        self.fail_place = self.fail_cancel = self.fail_sell = False
        self.fill_info = None

    def fetch_free(self, currency):
        return self.base if currency == "BTC" else 1000.0

    def fetch_price(self, symbol):
        return 100.0

    def has_protection(self, symbol, protection=None):
        return self.protected

    def place_protection(self, symbol, qty, stop, take):
        self.calls.append(("place", qty, stop, take))
        if self.fail_place:
            raise RuntimeError("boom")
        self.protected = True
        return {"orderIds": ["s1", "t1"]}

    def cancel_protection(self, symbol, protection):
        self.calls.append(("cancel",))
        if self.fail_cancel:
            raise RuntimeError("cancel boom")
        self.protected = False

    def protection_fill(self, symbol, protection):
        return self.fill_info

    def market_sell(self, symbol, qty):
        self.calls.append(("sell", qty))
        if self.fail_sell:
            raise RuntimeError("sell boom")
        self.base = 0.0
        return Fill(101.0, qty, 0.1)


def make_engine(ex):
    engine = object.__new__(Engine)
    engine.cfg, engine.ex = Cfg(), ex
    engine.alerts, engine.store = FakeAlerts(), FakeStore()
    engine.positions, engine.history = {}, []
    engine.halt_reason, engine.realized_today = None, 0.0
    engine._daily_trades = engine._daily_wins = engine._daily_losses = 0
    engine._alert_times, engine._prices = {}, {}
    engine._exchange_error_type, engine._exchange_error_count = None, 0
    engine.clock = lambda: __import__("datetime").datetime(2026, 1, 1)
    return engine


def pos(protection=None):
    return Position("t1", "BTC/USDT", 1.0, 100.0, 98.0, 104.0, "now", 80, [], 0.1, protection or {})


def test_close_cancels_protection_before_selling():
    ex = ProtectedExchange()
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions["BTC/USDT"] = p
    engine._close(p, "manual")
    assert [c[0] for c in ex.calls] == ["cancel", "sell"]
    assert engine.history[-1]["status"] == "closed"


def test_close_when_exchange_already_closed_does_not_sell_again():
    ex = ProtectedExchange(base=0.0)
    ex.fill_info = ("exchange stop-loss", Fill(98.0, 1.0, 0.1))
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions["BTC/USDT"] = p
    engine._close(p, "take-profit hit")
    assert ("sell", 1.0) not in ex.calls
    assert engine.history[-1]["exit_reason"] == "exchange stop-loss"
    assert engine.history[-1]["exit"] == 98.0
    assert "BTC/USDT" not in engine.positions


def test_cancel_failure_but_position_gone_is_recorded_not_sold():
    ex = ProtectedExchange(base=0.0)
    ex.fail_cancel = True
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions["BTC/USDT"] = p
    engine._close(p, "stop-loss hit")
    assert not any(c[0] == "sell" for c in ex.calls)
    assert engine.history[-1]["status"] == "closed"


def test_cancel_failure_with_position_still_open_keeps_position():
    ex = ProtectedExchange(base=1.0)
    ex.fail_cancel = True
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions["BTC/USDT"] = p
    with pytest.raises(RuntimeError):
        engine._close(p, "manual")
    assert "BTC/USDT" in engine.positions
    assert not any(c[0] == "sell" for c in ex.calls)


def test_invalid_nonce_cancel_failure_keeps_position_and_protection():
    class NonceExchange(ProtectedExchange):
        def cancel_protection(self, symbol, protection):
            raise ccxt.InvalidNonce("clock drift")

    ex = NonceExchange()
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions[p.symbol] = p
    with pytest.raises(ccxt.InvalidNonce):
        engine._close(p, "manual")
    assert engine.positions[p.symbol] is p
    assert p.protection == {"orderIds": ["s1", "t1"]}
    assert engine.alerts.sent and "InvalidNonce" in engine.alerts.sent[-1]


def test_failed_sell_rearms_protection():
    ex = ProtectedExchange()
    ex.fail_sell = True
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    engine.positions["BTC/USDT"] = p
    with pytest.raises(RuntimeError):
        engine._close(p, "manual")
    assert p.protection == {"orderIds": ["s1", "t1"]}  # stop was put back
    assert ex.calls[-1][0] == "place"


def test_manage_positions_syncs_when_exchange_stop_fired():
    ex = ProtectedExchange(base=0.0)
    ex.fill_info = ("exchange take-profit", Fill(104.0, 1.0, 0.1))
    engine = make_engine(ex)
    engine.risk = None  # must not be reached
    engine.positions["BTC/USDT"] = pos({"orderIds": ["s1", "t1"]})
    engine._note_exchange_success = lambda: None
    engine._note_exchange_failure = lambda e: None
    engine._manage_positions()
    assert engine.history[-1]["exit_reason"] == "exchange take-profit"
    assert engine.positions == {}


def test_exchange_exception_text_is_not_written_to_engine_logs(caplog):
    class LeakyErrorExchange(ProtectedExchange):
        def fetch_price(self, symbol):
            raise RuntimeError("request failed apiKey=credential-secret")

    ex = LeakyErrorExchange()
    engine = make_engine(ex)
    engine.positions["BTC/USDT"] = pos()
    engine._sync_exchange_exit = lambda _position: False

    with caplog.at_level("ERROR", logger="kairos.engine"):
        engine._manage_positions()

    assert "credential-secret" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_reconcile_position_gone_marks_closed_externally():
    ex = ProtectedExchange(base=0.0)
    engine = make_engine(ex)
    engine.positions["BTC/USDT"] = pos()
    engine.reconcile()
    assert engine.history[-1]["exit_reason"] == "closed externally"
    assert engine.positions == {}


def test_reconcile_persists_positions_closed_by_exchange():
    state_path = Path(__file__).with_name(f".reconcile-state-{uuid4().hex}.json")
    ex = ProtectedExchange(base=0.0)
    engine = make_engine(ex)
    engine.positions["BTC/USDT"] = pos()
    engine.state_path = state_path
    engine.day = "2026-01-01"
    engine._protection_failures = {}
    engine._disabled_symbols = set()
    try:
        engine.reconcile()
        saved = __import__("json").loads(state_path.read_text())
        assert saved["positions"] == []
        assert engine.positions == {}
    finally:
        state_path.unlink(missing_ok=True)


def test_reconcile_restores_missing_protection():
    ex = ProtectedExchange(base=0.5)
    engine = make_engine(ex)
    engine.positions["BTC/USDT"] = pos()
    engine.reconcile()
    assert ex.calls == [("place", 0.5, 98.0, 104.0)]
    assert engine.positions["BTC/USDT"].protection["orderIds"] == ["s1", "t1"]


def test_reconcile_never_sells_untracked_balance_and_warns():
    ex = ProtectedExchange(base=2.0)
    engine = make_engine(ex)
    engine.reconcile()
    assert not any(c[0] == "sell" for c in ex.calls)
    assert any("not tracking" in m for m in engine.alerts.sent)


def test_reconcile_protection_failure_keeps_bot_side_stop_and_does_not_halt():
    ex = ProtectedExchange(base=1.0)
    ex.fail_place = True
    engine = make_engine(ex)
    engine.positions["BTC/USDT"] = pos()
    engine.reconcile()
    assert engine.halt_reason is None
    assert "BTC/USDT" in engine.positions
    assert any("UNPROTECTED" in m for m in engine.alerts.sent)


class FakeRisk:
    def position_size(self, equity, free_quote, price):
        return 1.0

    def levels(self, price):
        return 98.0, 104.0


class Sig:
    symbol, score, reasons = "BTC/USDT", 90, ["test"]


def open_engine(ex):
    engine = make_engine(ex)
    engine.risk = FakeRisk()
    engine._note_exchange_success = lambda: None
    engine._note_exchange_failure = lambda e: None
    engine._decision = lambda *a, **k: None
    def buy(symbol, qty):
        ex.base += qty  # the bought coins arrive in the account
        return Fill(100.0, qty, 0.1)

    ex.market_buy = buy
    engine._prices = {}
    return engine


def test_open_places_protection_from_fill_price():
    ex = ProtectedExchange(base=0.0)
    engine = open_engine(ex)
    engine._open(Sig())
    assert ex.calls == [("place", 1.0, 98.0, 104.0)]
    assert engine.positions["BTC/USDT"].protection["orderIds"] == ["s1", "t1"]


def test_live_open_uses_one_exchange_stop_and_keeps_bot_take_profit():
    ex = ProtectedExchange(base=0.0)
    engine = open_engine(ex)
    engine.cfg.mode = "live"

    engine._open(Sig())

    assert ex.calls == [("place", 1.0, 98.0, None)]
    assert engine.positions["BTC/USDT"].take_profit == 104.0


def test_open_loudly_warns_when_stop_loss_is_bot_side_only():
    class BotSideOnlyExchange(ProtectedExchange):
        supports_protection = False

    engine = open_engine(BotSideOnlyExchange(base=0.0))
    engine._open(Sig())

    assert "BTC/USDT" in engine.positions
    assert any("bot-side only" in alert and "worker and network" in alert
               for alert in engine.alerts.sent)


def test_shutdown_gate_prevents_new_market_buy():
    ex = ProtectedExchange(base=0.0)
    engine = open_engine(ex)
    buys = []
    engine.ex.market_buy = lambda symbol, qty: buys.append((symbol, qty))

    engine.request_stop_accepting_entries()
    engine._open(Sig())

    assert buys == []
    assert engine.positions == {}


def test_shutdown_waits_for_inflight_entry_to_be_protected():
    import threading

    ex = ProtectedExchange(base=0.0)
    engine = open_engine(ex)
    buy_started, release_buy, stop_returned = threading.Event(), threading.Event(), threading.Event()
    buys = []

    def blocked_buy(symbol, qty):
        buys.append((symbol, qty))
        buy_started.set()
        assert release_buy.wait(timeout=2)
        ex.base += qty
        return Fill(100.0, qty, 0.1)

    engine.ex.market_buy = blocked_buy
    opener = threading.Thread(target=engine._open, args=(Sig(),))
    opener.start()
    assert buy_started.wait(timeout=2)
    stopper = threading.Thread(target=lambda: (engine.request_stop_accepting_entries(), stop_returned.set()))
    stopper.start()
    assert not stop_returned.wait(timeout=0.05)
    release_buy.set()
    opener.join(timeout=2)
    stopper.join(timeout=2)

    assert not opener.is_alive() and not stopper.is_alive()
    assert stop_returned.is_set()
    assert [call[0] for call in ex.calls] == ["place"]
    assert len(engine.store.rows) == 1
    engine._open(Sig())
    assert len(buys) == 1


def test_open_places_exchange_protection_before_persisting_trade():
    ex = ProtectedExchange(base=0.0)
    engine = open_engine(ex)
    events = []
    place = ex.place_protection
    ex.place_protection = lambda *args: (events.append("protect"), place(*args))[1]
    engine.store.upsert_trade = lambda _row: events.append("persist")

    engine._open(Sig())

    assert events == ["protect", "persist"]


def test_open_closes_immediately_when_protection_fails():
    ex = ProtectedExchange(base=0.0)
    ex.fail_place = True
    engine = open_engine(ex)
    engine._open(Sig())
    assert ("sell", 1.0) in ex.calls
    assert engine.positions == {}
    assert engine.history[-1]["exit_reason"] == "protection failed"


def test_protection_exception_text_is_not_logged_or_alerted(caplog):
    class LeakyProtectionExchange(ProtectedExchange):
        def place_protection(self, symbol, qty, stop, take):
            raise RuntimeError("signed request apiKey=credential-secret signature=private-signature")

    engine = open_engine(LeakyProtectionExchange(base=0.0))
    with caplog.at_level("ERROR", logger="kairos.engine"):
        engine._open(Sig())

    combined = caplog.text + " ".join(engine.alerts.sent)
    assert "credential-secret" not in combined
    assert "private-signature" not in combined
    assert "RuntimeError" in combined


# ---------- CcxtExchange (fake ccxt client) ----------
class FakeCcxt:
    id = "bybit"

    def __init__(self):
        self.created, self.cancelled = [], []
        self.open = []
        self.fail_second = False
        self.orders = {}

    free = 5.0

    def fetch_balance(self):
        return {"BTC": {"free": self.free}}

    def amount_to_precision(self, symbol, amount):
        return f"{amount:.3f}"

    def price_to_precision(self, symbol, price):
        return f"{price:.1f}"

    def market(self, symbol):
        return {"limits": {"amount": {"min": 0.001}}}

    def create_order(self, symbol, type_, side, amount, price=None, params=None):
        if self.fail_second and self.created:
            raise RuntimeError("second order rejected")
        self.created.append((side, amount, params))
        return {"id": f"o{len(self.created)}"}

    def cancel_order(self, order_id, symbol, params=None):
        self.cancelled.append(order_id)

    def fetch_open_orders(self, symbol, since=None, limit=None, params=None):
        return list(self.open)

    def fetch_order(self, order_id, symbol, params=None):
        return self.orders[order_id]


def ccxt_exchange(fake):
    ex = object.__new__(CcxtExchange)
    ex.ex, ex.fee_rate = fake, 0.001
    return ex


def test_ccxt_place_protection_rounds_and_places_stop_and_take():
    fake = FakeCcxt()
    result = ccxt_exchange(fake).place_protection("BTC/USDT", 0.123456, 97.123, 104.987)
    assert result["orderIds"] == ["o1", "o2"]
    assert fake.created[0][1] == 0.123
    assert fake.created[0][2]["triggerPrice"] == 97.1 and fake.created[0][2]["orderFilter"] == "StopOrder"
    assert fake.created[1][2]["triggerPrice"] == 105.0


def test_ccxt_live_style_protection_places_only_the_stop():
    fake = FakeCcxt()
    result = ccxt_exchange(fake).place_protection("BTC/USDT", 0.123456, 97.123, None)
    assert result["orderIds"] == ["o1"]
    assert result["stop"] == 97.1 and result["take"] is None
    assert len(fake.created) == 1


def test_signed_call_syncs_clock_and_retries_once():
    class NonceOnce(FakeCcxt):
        def __init__(self):
            super().__init__()
            self.balance_calls = self.syncs = 0

        def fetch_balance(self):
            self.balance_calls += 1
            if self.balance_calls == 1:
                raise ccxt.InvalidNonce("clock drift")
            return {"BTC": {"free": 2.5}}

        def load_time_difference(self):
            self.syncs += 1

    fake = NonceOnce()
    assert ccxt_exchange(fake).fetch_free("BTC") == 2.5
    assert (fake.balance_calls, fake.syncs) == (2, 1)


def test_ccxt_place_protection_cleans_up_when_second_order_fails():
    fake = FakeCcxt()
    fake.fail_second = True
    with pytest.raises(RuntimeError):
        ccxt_exchange(fake).place_protection("BTC/USDT", 1, 98, 104)
    assert fake.cancelled == ["o1"]


def test_ccxt_has_protection_by_ids_and_by_price():
    fake = FakeCcxt()
    fake.open = [{"id": "o1", "side": "sell", "triggerPrice": 98.0},
                 {"id": "o2", "side": "sell", "triggerPrice": 104.0}]
    ex = ccxt_exchange(fake)
    assert ex.has_protection("BTC/USDT", {"orderIds": ["o1", "o2"]})
    assert not ex.has_protection("BTC/USDT", {"orderIds": ["o1", "gone"]})
    assert ex.has_protection("BTC/USDT", {"stop": 98.05, "take": 104.0})
    assert not ex.has_protection("BTC/USDT", {"stop": 90.0, "take": 104.0})
    fake.open = [{"id": "x", "side": "buy", "triggerPrice": 98.0}]
    assert not ex.has_protection("BTC/USDT")


def test_ccxt_cancel_ignores_missing_orders_but_raises_on_real_errors():
    class Fake(FakeCcxt):
        def cancel_order(self, order_id, symbol, params=None):
            if order_id == "gone":
                raise ccxt.OrderNotFound("order not exists")
            if order_id == "bad":
                raise ccxt.NetworkError("timeout")

    ex = ccxt_exchange(Fake())
    ex.cancel_protection("BTC/USDT", {"orderIds": ["gone"]})
    with pytest.raises(RuntimeError):
        ex.cancel_protection("BTC/USDT", {"orderIds": ["gone", "bad"]})


def test_ccxt_protection_fill_labels_stop_and_take():
    fake = FakeCcxt()
    fake.orders = {"o1": {"status": "open"},
                   "o2": {"status": "closed", "average": 104.0, "filled": 1.0}}
    reason, fill = ccxt_exchange(fake).protection_fill("BTC/USDT", {"orderIds": ["o1", "o2"]})
    assert reason == "exchange take-profit" and fill.price == 104.0


def test_binance_and_paper_do_not_claim_protection_support():
    class Binance(FakeCcxt):
        id = "binance"
    assert ccxt_exchange(Binance()).supports_protection is False
    assert ccxt_exchange(FakeCcxt()).supports_protection is True


def test_ccxt_protection_amount_is_capped_to_free_balance():
    fake = FakeCcxt()
    fake.free = 0.1  # buy fee was taken in the coin, so we hold less than we bought
    ccxt_exchange(fake).place_protection("BTC/USDT", 0.1234, 98, 104)
    assert fake.created[0][1] == 0.1 and fake.created[1][1] == 0.1


def test_ccxt_keeps_stop_loss_when_take_profit_rejected_without_logging_exception_text(caplog):
    class Fake(FakeCcxt):
        def create_order(self, symbol, type_, side, amount, price=None, params=None):
            if len(self.created) == 1:
                raise ccxt.InsufficientFunds("apiKey=credential-secret signature=private-signature")
            return super().create_order(symbol, type_, side, amount, price, params)

    fake = Fake()
    with caplog.at_level("WARNING", logger="kairos.exchange"):
        result = ccxt_exchange(fake).place_protection("BTC/USDT", 1, 98, 104)
    assert result["orderIds"] == ["o1"] and result["take"] is None
    assert fake.cancelled == []
    assert "credential-secret" not in caplog.text
    assert "private-signature" not in caplog.text


def test_ccxt_cancels_everything_when_stop_loss_itself_fails():
    class Fake(FakeCcxt):
        def create_order(self, *args, **kwargs):
            raise ccxt.InsufficientFunds("insufficient balance")

    with pytest.raises(ccxt.InsufficientFunds):
        ccxt_exchange(Fake()).place_protection("BTC/USDT", 1, 98, 104)


def test_protection_failure_pauses_that_symbol_instead_of_rebuying_every_loop():
    ex = ProtectedExchange(base=0.0)
    ex.fail_place = True
    engine = open_engine(ex)
    engine._open(Sig())
    assert "BTC/USDT" in engine._protect_cooldown
    engine.cfg.min_score = 1
    engine.cfg.timeframe = "15m"
    engine.risk.can_open = lambda n: (True, "")
    engine.scorer = None  # would crash if the paused symbol were scored
    engine._scores = {}
    engine._look_for_entries()
    assert "paused" in engine._scores["BTC/USDT"]


def test_third_protection_failure_disables_symbol_until_explicit_reenable():
    state_path = Path(__file__).with_name(f".protect-state-{uuid4().hex}.json")
    engine = object.__new__(Engine)
    engine._protection_failures, engine._disabled_symbols = {}, set()
    engine.clock = lambda: __import__("datetime").datetime(2026, 1, 1)
    engine.state_path = state_path
    engine.day, engine.realized_today, engine.halt_reason, engine.positions = "2026-01-01", 0.0, None, {}
    engine.alerts = FakeAlerts()
    try:
        engine._record_protection_failure("BTC/USDT")
        engine._record_protection_failure("BTC/USDT")
        engine._record_protection_failure("BTC/USDT")
        assert "BTC/USDT" in engine._disabled_symbols
        restarted = object.__new__(Engine)
        restarted.state_path, restarted.day = state_path, "2026-01-01"
        restarted.positions = {}
        restarted._load_state()
        assert "BTC/USDT" in restarted._disabled_symbols
        restarted._protection_failures = restarted._protection_failures
        restarted._disabled_symbols = restarted._disabled_symbols
        restarted._save_state = engine._save_state.__get__(restarted, Engine)
        restarted.enable_symbol("BTC/USDT")
        assert "BTC/USDT" not in restarted._disabled_symbols
    finally:
        state_path.unlink(missing_ok=True)


def test_coins_held_before_the_buy_do_not_hide_an_exchange_exit():
    ex = ProtectedExchange(base=3.0)  # 3.0 untracked coins still on the account
    engine = make_engine(ex)
    p = pos({"orderIds": ["s1", "t1"]})
    p.base_before = 3.0
    engine.positions["BTC/USDT"] = p
    assert engine._position_gone(p) is True   # all 3.0 are the old holding, our 1.0 is gone
    ex.base = 4.0
    assert engine._position_gone(p) is False  # our 1.0 is still there
