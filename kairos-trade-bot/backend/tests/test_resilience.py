import json
import logging
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace

import requests

import worker.manager as manager
from bot.http_retry import request_with_retry


def test_retry_helper_retries_transient_status_for_idempotent_request(monkeypatch):
    responses = [SimpleNamespace(status_code=503, headers={}),
                 SimpleNamespace(status_code=429, headers={}),
                 SimpleNamespace(status_code=200, headers={})]
    calls, delays = [], []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return responses.pop(0)

    monkeypatch.setattr("bot.http_retry.requests.request", fake_request)
    monkeypatch.setattr("bot.http_retry.time.sleep", delays.append)
    monkeypatch.setattr("bot.http_retry.random.uniform", lambda low, _high: low)

    result = request_with_retry("GET", "https://example.invalid/health", retry_safe=True)

    assert result.status_code == 200
    assert len(calls) == 3
    assert delays == [0.4, 0.8]


def test_worker_healthcheck_never_logs_tokenized_url(caplog, monkeypatch):
    tokenized_url = "https://hc.example.invalid/ping/secret-health-token"
    monkeypatch.setenv("WORKER_HEALTHCHECK_URL", tokenized_url)

    def failed_ping(url, **_kwargs):
        assert url == tokenized_url
        raise requests.ConnectionError(f"failed for {tokenized_url}")

    monkeypatch.setattr(manager.requests, "get", failed_ping)
    with caplog.at_level(logging.WARNING, logger="kairos.worker"):
        assert manager._ping_worker_healthcheck() is False

    assert "secret-health-token" not in caplog.text
    assert "ConnectionError" in caplog.text


def test_manager_pings_global_healthcheck_only_after_successful_settings_poll(monkeypatch):
    pings = []
    shutdown = manager.asyncio.Event()
    monkeypatch.setattr(manager, "enabled_settings", lambda: [])
    monkeypatch.setattr(manager, "_ping_worker_healthcheck", lambda: pings.append("ping") or True)

    async def immediate_to_thread(fn, *args):
        return fn(*args)

    async def stop_after_poll(_seconds):
        shutdown.set()

    monkeypatch.setattr(manager, "_to_thread_complete", immediate_to_thread)
    monkeypatch.setattr(manager.asyncio, "sleep", stop_after_poll)
    manager.asyncio.run(manager.run_manager(shutdown))

    assert pings == ["ping"]


def test_worker_logging_is_json_and_file_handler_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_LOG_DIR", str(tmp_path))
    root = logging.getLogger()
    first_handlers = manager.configure_worker_logging()
    handlers = manager.configure_worker_logging()
    try:
        assert all(handler not in root.handlers for handler in first_handlers)
        file_handler = next(h for h in handlers if isinstance(h, RotatingFileHandler))
        assert file_handler.backupCount == manager.WORKER_LOG_BACKUPS
        assert file_handler.maxBytes == manager.WORKER_LOG_MAX_BYTES
        record = logging.LogRecord("kairos.worker", logging.WARNING, __file__, 1,
                                   "exchange request failed (NetworkError)", (), None)
        structured = json.loads(file_handler.format(record))
        assert structured["level"] == "WARNING"
        assert structured["logger"] == "kairos.worker"
        assert structured["message"] == "exchange request failed (NetworkError)"
    finally:
        for handler in first_handlers:
            if handler in root.handlers:
                root.removeHandler(handler)
            handler.close()
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()


def test_worker_db_retries_reads_and_heartbeat_upserts_but_not_trade_writes(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://db.example.invalid")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-service-key")
    calls, delays = [], []
    responses = [
        SimpleNamespace(status_code=503, headers={}, content=b""),
        SimpleNamespace(status_code=200, headers={}, content=b""),
        SimpleNamespace(status_code=503, headers={}, content=b""),
        SimpleNamespace(status_code=204, headers={}, content=b""),
        SimpleNamespace(status_code=503, headers={}, content=b""),
    ]

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        return responses.pop(0)

    monkeypatch.setattr("bot.http_retry.requests.request", fake_request)
    monkeypatch.setattr("bot.http_retry.time.sleep", delays.append)
    monkeypatch.setattr("bot.http_retry.random.uniform", lambda low, _high: low)

    assert manager._db("GET", "bot_settings", {"select": "user_id"}) is None
    manager._db("POST", "bot_heartbeats", body={"user_id": "user-a"})
    try:
        manager._db("POST", "trades", body={"id": "trade-a"})
    except RuntimeError as exc:
        assert "(503)" in str(exc)
    else:
        raise AssertionError("a failed non-idempotent write must not be hidden")

    assert [call[0] for call in calls] == ["GET", "GET", "POST", "POST", "POST"]
    assert len(delays) == 2
