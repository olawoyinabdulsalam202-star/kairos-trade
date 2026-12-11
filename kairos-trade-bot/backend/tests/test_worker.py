import worker.manager as manager
from api.network import add_host_to_no_proxy
from pathlib import Path
import asyncio
import pytest


class StopLoop(BaseException):
    pass


def test_supabase_host_is_added_to_proxy_exclusions_without_changing_other_proxies():
    environment = {
        "HTTP_PROXY": "http://proxy.invalid:8080",
        "NO_PROXY": "localhost",
        "no_proxy": "127.0.0.1",
    }

    assert add_host_to_no_proxy("https://project.supabase.co", environment)
    assert environment["NO_PROXY"] == "localhost,project.supabase.co"
    assert environment["no_proxy"] == "127.0.0.1,project.supabase.co"
    assert environment["HTTP_PROXY"] == "http://proxy.invalid:8080"
    assert not add_host_to_no_proxy("https://project.supabase.co", environment)


def _one_poll(monkeypatch):
    async def immediate_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    async def stop_sleep(_seconds):
        raise StopLoop()

    monkeypatch.setattr(manager.asyncio, "to_thread", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", stop_sleep)


def test_create_engine_uses_each_users_settings_keys_and_chat(monkeypatch):
    users = {
        "user-a": {
            "key": {"encrypted_key": "cipher-a", "encrypted_secret": "secret-a", "exchange": "bybit", "mode": "demo"},
            "profile": {"plan": "demo", "telegram_chat_id": "chat-a"},
            "settings": {"user_id": "user-a", "exchange_key_id": "key-a", "mode": "demo", "symbols": ["BTC/USDT"]},
        },
        "user-b": {
            "key": {"encrypted_key": "cipher-b", "encrypted_secret": "secret-b", "exchange": "binance", "mode": "demo"},
            "profile": {"plan": "demo", "telegram_chat_id": "chat-b"},
            "settings": {"user_id": "user-b", "exchange_key_id": "key-b", "mode": "demo", "symbols": ["ETH/USDT"]},
        },
    }

    def fake_db(method, table, params=None, body=None, prefer=None):
        uid = params.get("user_id", "eq.").removeprefix("eq.") if params else ""
        user = users[uid]
        if table == "exchange_keys":
            return [user["key"]]
        if table == "profiles":
            return [user["profile"]]
        if table == "trades":
            return []
        raise AssertionError(table)

    seen = []
    reconciled = []
    monkeypatch.setattr(manager, "_db", fake_db)
    monkeypatch.setattr(manager, "decrypt_secret", lambda value: f"plain-{value}")
    monkeypatch.setattr(manager, "enforce_plan", lambda *a, **k: None)
    monkeypatch.setattr(manager, "CcxtExchange", lambda cfg: (seen.append(cfg) or object()))
    monkeypatch.setattr(manager, "SupabaseStore", lambda *a, **k: object())
    monkeypatch.setattr(manager, "RiskManager", lambda cfg: object())
    class FakeEngine:
        def __init__(self, cfg, exchange, scorer, risk, store, alerts):
            self.cfg, self.alerts = cfg, alerts
        def reconcile(self, rows):
            reconciled.append((self.cfg.user_id, rows))

    monkeypatch.setattr(manager, "Engine", FakeEngine)
    monkeypatch.setattr(manager.Config, "from_user", lambda settings, key, secret, **kwargs:
                        type("Cfg", (), {"user_id": settings["user_id"], "symbols": settings["symbols"],
                                         "api_key": key, "api_secret": secret, "exchange": kwargs["exchange"],
                                         "data_dir": Path("."), "supabase_url": "", "supabase_key": ""})())
    monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "placeholder")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    engines = [manager.create_engine(users[uid]["settings"]) for uid in ("user-a", "user-b")]
    assert [(cfg.user_id, cfg.api_key, cfg.exchange, cfg.symbols) for cfg in seen] == [
        ("user-a", "plain-cipher-a", "bybit", ["BTC/USDT"]),
        ("user-b", "plain-cipher-b", "binance", ["ETH/USDT"]),
    ]
    assert [engine.alerts.chat_id for engine in engines] == ["chat-a", "chat-b"]
    assert reconciled == [("user-a", []), ("user-b", [])]
    assert engines[0].alerts.chat_id_provider() == "chat-a"
    assert engines[1].alerts.chat_id_provider() == "chat-b"
    users["user-a"]["profile"]["telegram_chat_id"] = "chat-a-updated"
    assert engines[0].alerts.chat_id_provider() == "chat-a-updated"


def test_invalid_user_key_does_not_stop_another_users_loop(monkeypatch):
    _one_poll(monkeypatch)
    seen_steps, heartbeats, alerts = [], [], []
    settings = {
        "bad-user": {"user_id": "bad-user", "enabled": True, "emergency_stop": False},
        "good-user": {"user_id": "good-user", "enabled": True, "emergency_stop": False},
    }
    monkeypatch.setattr(manager, "_db", lambda method, table, params=None, **_kw:
                        [settings[params["user_id"].removeprefix("eq.")]])

    class GoodEngine:
        halt_reason = None
        def step(self):
            seen_steps.append("good-user")

    def create(row):
        if row["user_id"] == "bad-user":
            raise ValueError("invalid encrypted exchange key")
        return GoodEngine()

    monkeypatch.setattr(manager, "create_engine", create)
    monkeypatch.setattr(manager, "heartbeat", lambda uid, status, *_a, **_kw:
                        heartbeats.append((uid, status)))
    monkeypatch.setattr(manager, "_notify_user_error", lambda uid, err:
                        alerts.append((uid, err)))

    async def run():
        await asyncio.gather(manager.user_loop("bad-user"), manager.user_loop("good-user"),
                             return_exceptions=True)

    asyncio.run(run())
    assert seen_steps == ["good-user"]
    assert ("bad-user", "error") in heartbeats
    assert ("good-user", "online") in heartbeats
    assert alerts == [("bad-user", "ValueError")]


def test_emergency_stop_halts_only_its_user(monkeypatch):
    _one_poll(monkeypatch)
    settings = {
        "user-a": {"user_id": "user-a", "enabled": True, "emergency_stop": True},
        "user-b": {"user_id": "user-b", "enabled": True, "emergency_stop": False},
    }
    monkeypatch.setattr(manager, "_db", lambda method, table, params=None, **_kw:
                        [settings[params["user_id"].removeprefix("eq.")]])
    events = []

    class FakeEngine:
        halt_reason = None
        def __init__(self, uid):
            self.uid = uid
        def request_stop_accepting_entries(self):
            events.append((self.uid, "stop-entries"))
        def _halt(self, reason, close_all):
            events.append((self.uid, "halt", reason, close_all))
            self.halt_reason = reason
        def step(self):
            events.append((self.uid, "step"))

    monkeypatch.setattr(manager, "create_engine", lambda row: FakeEngine(row["user_id"]))
    monkeypatch.setattr(manager, "heartbeat", lambda *_a, **_kw: None)

    async def run():
        await asyncio.gather(manager.user_loop("user-a"), manager.user_loop("user-b"),
                             return_exceptions=True)

    asyncio.run(run())
    assert ("user-a", "halt", "emergency stop", True) in events
    assert ("user-b", "step") in events
    assert not any(event[0] == "user-b" and event[1] == "halt" for event in events)


def test_disabled_user_exits_without_building_engine(monkeypatch):
    settings = {"user_id": "disabled-user", "enabled": False, "emergency_stop": False}
    monkeypatch.setattr(manager, "_db", lambda *_a, **_kw: [settings])
    monkeypatch.setattr(manager, "create_engine", lambda _row: pytest.fail("must not create an engine"))
    heartbeats = []
    monkeypatch.setattr(manager, "heartbeat", lambda uid, status, *_a, **_kw:
                        heartbeats.append((uid, status)))
    asyncio.run(manager.user_loop("disabled-user"))
    assert heartbeats == [("disabled-user", "offline")]


def test_emergency_stop_only_loop_is_not_restarted_every_manager_poll(monkeypatch):
    row = {"user_id": "user-a", "enabled": False, "emergency_stop": True}
    monkeypatch.setattr(manager, "enabled_settings", lambda: [row])
    calls = []

    async def one_shot(_user_id, *_args, **_kwargs):
        calls.append("run")

    monkeypatch.setattr(manager, "user_loop", one_shot)
    original_sleep = asyncio.sleep
    sleeps = 0

    async def stop_after_two_polls(_seconds):
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise StopLoop()
        await original_sleep(0.01)

    monkeypatch.setattr(manager.asyncio, "sleep", stop_after_two_polls)
    async def run():
        try:
            await manager.run_manager()
        except StopLoop:
            pass

    asyncio.run(run())
    assert calls == ["run"]


def test_restart_reconciles_disabled_users_with_open_trades_per_user(monkeypatch):
    settings = [
        {"user_id": "user-a", "enabled": False, "emergency_stop": False},
        {"user_id": "user-b", "enabled": True, "emergency_stop": False},
        {"user_id": "user-c", "enabled": False, "emergency_stop": False},
    ]
    trades = [{"user_id": "user-a"}, {"user_id": "user-b"}, {"user_id": "missing-settings"}]

    def fake_db(_method, table, *_args, **_kwargs):
        return settings if table == "bot_settings" else trades

    monkeypatch.setattr(manager, "_db", fake_db)
    reconciled, alerts = [], []
    monkeypatch.setattr(manager.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(manager.random, "uniform", lambda low, _high: low)

    def create(row):
        user_id = row["user_id"]
        reconciled.append(user_id)
        if user_id == "user-a":
            raise ConnectionError("exchange unavailable")
        return object()

    monkeypatch.setattr(manager, "create_engine", create)
    monkeypatch.setattr(manager, "_notify_user_error", lambda uid, error: alerts.append((uid, error)))

    assert manager.reconcile_disabled_open_positions() == [
        ("missing-settings", "MissingSettings"), ("user-a", "ConnectionError")
    ]
    assert reconciled == ["user-a"] * 3
    assert alerts == []


def test_engine_client_rebuild_retries_transient_network_error(monkeypatch):
    calls, delays = [], []
    engine = object()

    def flaky_create(_settings):
        calls.append("create")
        if len(calls) == 1:
            raise __import__("requests").ConnectionError("temporary network failure")
        return engine

    monkeypatch.setattr(manager, "create_engine", flaky_create)
    monkeypatch.setattr(manager.random, "uniform", lambda low, _high: low)
    monkeypatch.setattr(manager.time, "sleep", delays.append)

    assert manager.create_engine_with_retry({"user_id": "user-a"}) is engine
    assert calls == ["create", "create"]
    assert delays == [0.4]


def test_user_loop_rebuilds_exchange_after_repeated_network_failures(monkeypatch):
    settings = {"user_id": "user-a", "enabled": True, "emergency_stop": False}
    monkeypatch.setattr(manager, "POLL_SECONDS", 5)
    monkeypatch.setattr(manager, "_db", lambda *_args, **_kwargs: [settings])
    monkeypatch.setattr(manager.random, "uniform", lambda low, _high: low)
    clock, stop = [0.0], asyncio.Event()
    created, heartbeat_rows = [], []

    class Engine:
        halt_reason = None
        cfg = type("Cfg", (), {"loop_seconds": 30})()
        def __init__(self, fail):
            self.fail, self.steps = fail, 0
        def step(self):
            self.steps += 1
            if self.fail:
                raise __import__("requests").ConnectionError("temporary outage")
        def request_stop_accepting_entries(self):
            pass
        def _save_state(self):
            pass

    def create(_settings):
        engine = Engine(fail=not created)
        created.append(engine)
        return engine

    monkeypatch.setattr(manager, "create_engine", create)
    monkeypatch.setattr(manager, "heartbeat", lambda _uid, status, *_args:
                        heartbeat_rows.append(status))
    monkeypatch.setattr(manager.time, "monotonic", lambda: clock[0])

    async def immediate_to_thread(fn, *args):
        return fn(*args)

    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 40:
            stop.set()

    monkeypatch.setattr(manager, "_to_thread_complete", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", tick)
    asyncio.run(manager.user_loop("user-a", stop_event=stop))

    assert len(created) == 2
    assert created[0].steps == 3
    assert created[1].steps == 1
    assert heartbeat_rows[-1] == "online"


def test_user_loop_reconnects_when_engine_catches_repeated_exchange_errors(monkeypatch):
    settings = {"user_id": "user-a", "enabled": True, "emergency_stop": False}
    monkeypatch.setattr(manager, "POLL_SECONDS", 5)
    monkeypatch.setattr(manager, "_db", lambda *_args, **_kwargs: [settings])
    monkeypatch.setattr(manager.random, "uniform", lambda low, _high: low)
    clock, stop = [0.0], asyncio.Event()
    created, statuses, alerts = [], [], []

    class Engine:
        halt_reason = None
        cfg = type("Cfg", (), {"loop_seconds": 30})()
        def __init__(self, failures):
            self._exchange_error_count = failures
            self._exchange_error_type = "NetworkError" if failures else None
            self.steps = 0
        def step(self):
            self.steps += 1
        def request_stop_accepting_entries(self):
            pass
        def _save_state(self):
            pass

    def create(_settings):
        engine = Engine(3 if not created else 0)
        created.append(engine)
        return engine

    monkeypatch.setattr(manager, "create_engine", create)
    monkeypatch.setattr(manager, "heartbeat", lambda _uid, status, *_args:
                        statuses.append(status))
    monkeypatch.setattr(manager, "_notify_user_error", lambda uid, error:
                        alerts.append((uid, error)))
    monkeypatch.setattr(manager.time, "monotonic", lambda: clock[0])

    async def immediate_to_thread(fn, *args):
        return fn(*args)

    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 25:
            stop.set()

    monkeypatch.setattr(manager, "_to_thread_complete", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", tick)
    asyncio.run(manager.user_loop("user-a", stop_event=stop))

    assert len(created) == 2
    assert created[0].steps == 1
    assert created[1].steps == 1
    assert statuses == ["error"] * 4 + ["online"]
    assert alerts == [("user-a", "NetworkError")]


def test_worker_error_alert_uses_only_the_affected_users_chat(monkeypatch):
    selected = []
    monkeypatch.setattr(manager, "_profile_chat_id", lambda uid: selected.append(uid) or f"chat-{uid}")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")

    class FakeAlerts:
        def __init__(self, token, chat_id, *, user_id):
            self.chat_id, self.user_id = chat_id, user_id
        def send(self, message):
            selected.append((self.user_id, self.chat_id, message))

    monkeypatch.setattr(manager, "Alerts", FakeAlerts)
    manager._notify_user_error("user-a", "ValueError")

    assert selected[0] == "user-a"
    assert selected[1][0:2] == ("user-a", "chat-user-a")
    assert "ValueError" in selected[1][2]
    assert "test-token" not in selected[1][2]


def test_user_loop_polls_settings_frequently_but_steps_at_engine_interval(monkeypatch):
    settings = {"user_id": "user-a", "enabled": True, "emergency_stop": False}
    monkeypatch.setattr(manager, "POLL_SECONDS", 5)
    monkeypatch.setattr(manager, "_db", lambda *_args, **_kwargs: [settings])
    clock = [0.0]
    step_times = []
    heartbeats = []
    stop = asyncio.Event()
    monkeypatch.setattr(manager.time, "monotonic", lambda: clock[0])

    class TimedEngine:
        halt_reason = None
        cfg = type("Cfg", (), {"loop_seconds": 30})()
        def step(self):
            step_times.append(clock[0])
        def request_stop_accepting_entries(self):
            pass
        def _save_state(self):
            pass

    monkeypatch.setattr(manager, "create_engine", lambda _settings: TimedEngine())
    monkeypatch.setattr(manager, "heartbeat", lambda _uid, status, *_args:
                        heartbeats.append((clock[0], status)))

    async def immediate_to_thread(fn, *args):
        return fn(*args)

    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 35:
            stop.set()

    monkeypatch.setattr(manager, "_to_thread_complete", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", tick)
    asyncio.run(manager.user_loop("user-a", stop_event=stop))

    assert step_times == [0.0, 30.0]
    assert len(heartbeats) == 7


def test_engine_error_status_and_alert_cooldown_persist_until_retry(monkeypatch):
    settings = {"user_id": "user-a", "enabled": True, "emergency_stop": False}
    monkeypatch.setattr(manager, "POLL_SECONDS", 5)
    monkeypatch.setattr(manager, "_db", lambda *_args, **_kwargs: [settings])
    clock = [0.0]
    statuses, alerts, step_times = [], [], []
    stop = asyncio.Event()
    monkeypatch.setattr(manager.time, "monotonic", lambda: clock[0])

    class FailingEngine:
        halt_reason = None
        cfg = type("Cfg", (), {"loop_seconds": 30})()
        def step(self):
            step_times.append(clock[0])
            raise ValueError("private exchange details")
        def request_stop_accepting_entries(self):
            pass
        def _save_state(self):
            pass

    monkeypatch.setattr(manager, "create_engine", lambda _settings: FailingEngine())
    monkeypatch.setattr(manager.random, "uniform", lambda lower, _upper: lower)
    monkeypatch.setattr(manager, "heartbeat", lambda _uid, status, reason=None:
                        statuses.append((status, reason)))
    monkeypatch.setattr(manager, "_notify_user_error", lambda _uid, error_type:
                        alerts.append((clock[0], error_type)))

    async def immediate_to_thread(fn, *args):
        return fn(*args)

    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 40:
            stop.set()

    monkeypatch.setattr(manager, "_to_thread_complete", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", tick)
    asyncio.run(manager.user_loop("user-a", stop_event=stop))

    assert statuses == [("error", "ValueError")] * 8
    assert step_times == [0.0, 5.0, 15.0, 35.0]
    assert alerts == [(0.0, "ValueError")]


def test_manager_shutdown_waits_for_inflight_step_without_cancelling_it(monkeypatch):
    row = {"user_id": "user-a", "enabled": True, "emergency_stop": False}
    monkeypatch.setattr(manager, "enabled_settings", lambda: [row])
    monkeypatch.setattr(manager, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(manager, "_db", lambda *_a, **_kw: [row])
    monkeypatch.setattr(manager, "heartbeat", lambda *_a, **_kw: None)
    started = __import__("threading").Event()
    release = __import__("threading").Event()

    class InflightEngine:
        halt_reason = None
        def __init__(self):
            self.stop_requested = False
            self.saved = False
        def step(self):
            started.set()
            release.wait(timeout=5)
        def request_stop_accepting_entries(self):
            self.stop_requested = True
        def _save_state(self):
            self.saved = True

    engine = InflightEngine()
    monkeypatch.setattr(manager, "create_engine", lambda _settings: engine)
    shutdown = asyncio.Event()

    async def run():
        task = asyncio.create_task(manager.run_manager(shutdown))
        started_ok = await asyncio.to_thread(started.wait, 2)
        assert started_ok
        shutdown.set()
        await asyncio.sleep(0.05)
        assert not task.done(), "manager must wait for the in-flight step"
        release.set()
        await asyncio.wait_for(task, timeout=3)

    asyncio.run(run())
    assert engine.stop_requested
    assert engine.saved
