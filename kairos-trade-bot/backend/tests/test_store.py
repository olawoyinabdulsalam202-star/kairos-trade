import logging
from types import SimpleNamespace

from bot.store import SupabaseStore


def test_supabase_store_never_logs_response_or_exception_text(tmp_path, monkeypatch, caplog):
    secret = "SERVICE_KEY_MUST_NOT_BE_LOGGED"
    store = SupabaseStore(tmp_path, "https://example.invalid", secret, "user-1")
    monkeypatch.setattr("bot.http_retry.requests.request", lambda *_a, **_kw:
                        SimpleNamespace(status_code=400, text=f"rejected {secret}"))

    caplog.set_level(logging.WARNING, logger="kairos.store")
    store.upsert_trade({"id": "trade-1", "status": "open"})
    assert secret not in caplog.text
    assert "HTTP 400" in caplog.text

    def failed_request(*_args, **_kwargs):
        raise RuntimeError(f"request failed with {secret}")

    monkeypatch.setattr("bot.http_retry.requests.request", failed_request)
    store.upsert_trade({"id": "trade-2", "status": "open"})
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


def test_supabase_store_retries_transient_upsert_failures(tmp_path, monkeypatch):
    store = SupabaseStore(tmp_path, "https://example.invalid", "test-service-key", "user-1")
    responses = [SimpleNamespace(status_code=503, headers={}),
                 SimpleNamespace(status_code=204, headers={})]
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs["json"]["id"]))
        return responses.pop(0)

    monkeypatch.setattr("bot.http_retry.requests.request", fake_request)
    monkeypatch.setattr("bot.http_retry.time.sleep", lambda _delay: None)
    monkeypatch.setattr("bot.http_retry.random.uniform", lambda low, _high: low)

    store.upsert_trade({"id": "trade-1", "status": "open"})

    assert len(calls) == 2
    assert calls[0] == calls[1]


def test_retry_helper_does_not_retry_non_idempotent_requests(monkeypatch):
    from bot.http_retry import request_with_retry
    calls = []

    def failed_request(*_args, **_kwargs):
        calls.append("request")
        raise __import__("requests").ConnectionError("connection lost")

    monkeypatch.setattr("bot.http_retry.requests.request", failed_request)
    try:
        request_with_retry("POST", "https://example.invalid/orders", retry_safe=False)
    except __import__("requests").ConnectionError:
        pass
    else:
        raise AssertionError("the failed request should be raised")

    assert calls == ["request"]
