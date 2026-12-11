from types import SimpleNamespace

from run import verify_strategy_demo


class FakePosition:
    id = "verification-position"
    symbol = "BTC/USDT"


class FakeExchange:
    supports_protection = True


class FakeEngine:
    def __init__(self, cfg, *, signal_after=None, protected=True, existing=False):
        self.cfg = cfg
        self.signal_after = signal_after
        self.protected = protected
        self.positions = {"BTC/USDT": FakePosition()} if existing else {}
        self.history = []
        self.steps = self.closed = self.saved = 0
        self.close_reasons = []

    def reconcile(self):
        pass

    def step(self):
        self.steps += 1
        if self.signal_after == self.steps:
            self.positions["BTC/USDT"] = FakePosition()

    def _has_protection(self, _symbol, _position):
        return self.protected

    def _close(self, position, reason):
        self.closed += 1
        self.close_reasons.append(reason)
        self.positions.pop(position.symbol, None)

    def _save_state(self):
        self.saved += 1


def setup_check(*, signal_after=None, protected=True, existing=False, mode="demo"):
    cfg = SimpleNamespace(mode=mode, exchange="bybit", max_open_trades=4, loop_seconds=30)
    engines = []

    def build_engine(given_cfg, _exchange):
        engine = FakeEngine(given_cfg, signal_after=signal_after,
                            protected=protected, existing=existing)
        engines.append(engine)
        return engine

    current = [0.0]
    def sleep(seconds):
        current[0] += seconds
    output = []
    code = verify_strategy_demo(
        cfg, 1, exchange_factory=lambda _cfg: FakeExchange(), engine_factory=build_engine,
        monotonic=lambda: current[0], sleep=sleep, output=output.append,
    )
    return code, cfg, engines, output


def test_strategy_check_refuses_live_mode_before_creating_exchange():
    cfg = SimpleNamespace(mode="live", exchange="bybit")
    called = []
    code = verify_strategy_demo(cfg, 1, exchange_factory=lambda _cfg: called.append(True))
    assert code == 1
    assert called == []


def test_strategy_check_times_out_without_forcing_an_order():
    code, cfg, engines, output = setup_check()
    assert code == 2
    assert cfg.max_open_trades == 1
    assert engines[0].steps == 2
    assert engines[0].closed == 0
    assert any("no order was placed" in message for message in output)


def test_real_strategy_entry_must_show_protection_then_close():
    code, _cfg, engines, output = setup_check(signal_after=1)
    assert code == 0
    assert engines[0].closed == 1
    assert engines[0].close_reasons == ["strategy verification close"]
    assert engines[0].positions == {}
    assert any("exchange stop and take-profit visible: True" in message for message in output)


def test_unprotected_strategy_entry_fails_check_and_attempts_close():
    code, _cfg, engines, output = setup_check(signal_after=1, protected=False)
    assert code == 1
    assert engines[0].closed == 1
    assert engines[0].positions == {}
    assert any("visible: False" in message for message in output)


def test_existing_position_is_not_closed_or_used_for_verification():
    code, _cfg, engines, output = setup_check(existing=True)
    assert code == 1
    assert engines[0].steps == 0
    assert engines[0].closed == 0
    assert engines[0].positions
    assert any("Existing position remains" in message for message in output)


def test_network_error_reports_safe_action_without_exception_text():
    class NetworkError(Exception):
        pass

    cfg = SimpleNamespace(mode="demo", exchange="bybit")
    output = []
    secret_text = "apiKey=must-not-be-shown"
    code = verify_strategy_demo(
        cfg, 1,
        exchange_factory=lambda _cfg: (_ for _ in ()).throw(NetworkError(secret_text)),
        output=output.append,
    )
    assert code == 1
    assert any("Network failure during Bybit demo API initialization" in line for line in output)
    assert any("DNS and VPN/proxy" in line for line in output)
    assert secret_text not in " ".join(output)
