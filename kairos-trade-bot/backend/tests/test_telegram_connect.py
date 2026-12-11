from datetime import datetime, timedelta, timezone
import importlib
import logging

import pytest

from api.telegram import (
    consume_connect_code,
    disconnect_chat,
    generate_connect_code,
    process_start_update,
    telegram_code_is_valid,
    webhook_secret_matches,
)
from api.telegram_webhook_setup import register_webhook, webhook_callback_url
from bot.alerts import Alerts


NOW = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


def test_webhook_setup_uses_tunnel_origin_and_preserves_pending_updates():
    assert webhook_callback_url("https://sample.trycloudflare.com/") == (
        "https://sample.trycloudflare.com/telegram/webhook"
    )

    class Response:
        status_code = 200
        def json(self):
            return {"ok": True, "result": True}

    class Session:
        def __init__(self):
            self.call = None
        def post(self, url, *, data, timeout):
            self.call = (url, data, timeout)
            return Response()

    session = Session()
    callback = register_webhook(
        "https://sample.trycloudflare.com", "test-token", "test-secret", session=session,
    )

    assert callback == "https://sample.trycloudflare.com/telegram/webhook"
    assert session.call[0] == "https://api.telegram.org/bottest-token/setWebhook"
    assert session.call[1]["secret_token"] == "test-secret"
    assert session.call[1]["drop_pending_updates"] == "false"
    assert session.call[1]["allowed_updates"] == '["message"]'
    assert session.call[2] == 15


@pytest.mark.parametrize("url", [
    "http://sample.trycloudflare.com", "https://user:pass@sample.trycloudflare.com",
    "https://sample.trycloudflare.com/path", "https://sample.trycloudflare.com?token=x",
])
def test_webhook_setup_rejects_non_origin_urls(url):
    with pytest.raises(ValueError):
        webhook_callback_url(url)


def test_connect_code_is_short_random_user_bound_and_expires_in_ten_minutes():
    first = generate_connect_code("user-1", NOW)
    second = generate_connect_code("user-1", NOW)

    assert first["user_id"] == "user-1"
    assert len(first["code"]) <= 16
    assert first["code"] != second["code"]
    assert datetime.fromisoformat(first["expires_at"]) == NOW + timedelta(minutes=10)
    assert first["used_at"] is None
    assert telegram_code_is_valid(first, NOW)


@pytest.mark.parametrize("row", [
    None,
    {"expires_at": (NOW - timedelta(seconds=1)).isoformat(), "used_at": None},
    {"expires_at": (NOW + timedelta(minutes=1)).isoformat(), "used_at": NOW.isoformat()},
])
def test_webhook_rejects_missing_expired_or_used_code_without_profile_write(row):
    calls = []

    def fake_db(method, table, *, params=None, body=None, prefer=None):
        calls.append((method, table, params, body))
        return [row] if method == "GET" and row else []

    result, chat_id = process_start_update(fake_db, {
        "message": {"text": "/start test-code", "chat": {"id": 777}},
    }, NOW)

    assert result == "invalid"
    assert chat_id == 777
    assert not any(call[1] == "profiles" for call in calls)
    assert not any(call[0] == "PATCH" for call in calls)


def test_webhook_claims_code_and_connects_chat_to_code_owner():
    user_id = "00000000-0000-4000-8000-000000000123"
    row = {
        "code": "test-code", "user_id": user_id,
        "expires_at": (NOW + timedelta(minutes=10)).isoformat(), "used_at": None,
    }
    calls = []

    def fake_db(method, table, *, params=None, body=None, prefer=None):
        calls.append((method, table, params, body, prefer))
        if method == "GET" and table == "telegram_connect_codes":
            return [row]
        if method == "PATCH" and table == "telegram_connect_codes":
            return [{**row, "used_at": body["used_at"]}]
        return []

    result, chat_id = process_start_update(fake_db, {
        "message": {"text": "/start test-code", "chat": {"id": 777}},
    }, NOW)

    assert (result, chat_id) == ("connected", 777)
    profile_write = next(call for call in calls if call[1] == "profiles")
    assert profile_write[3] == {"user_id": user_id, "telegram_chat_id": "777"}
    assert "used_at" in calls[1][2] and calls[1][2]["used_at"] == "is.null"


def test_disconnect_clears_only_the_authenticated_users_chat():
    calls = []
    disconnect_chat(lambda *args, **kwargs: calls.append((args, kwargs)), "user-1")

    args, kwargs = calls[0]
    assert args == ("PATCH", "profiles")
    assert kwargs["params"] == {"user_id": "eq.user-1"}
    assert kwargs["body"] == {"telegram_chat_id": None}


def test_webhook_secret_comparison_requires_a_matching_configured_secret():
    assert webhook_secret_matches("test-secret", "test-secret")
    assert not webhook_secret_matches("wrong-secret", "test-secret")
    assert not webhook_secret_matches("test-secret", None)


def test_alerts_skip_when_user_has_no_connected_chat(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="kairos.alerts")
    def unexpected_send(*_args, **_kwargs):
        raise AssertionError("Telegram must not be called without a linked chat")

    monkeypatch.setattr("bot.alerts.requests.post", unexpected_send)
    alerts = Alerts("fake-shared-token", user_id="user-42")

    alerts.send("test alert")

    assert "disabled for user user-42 until they connect" in caplog.text
    assert "fake-shared-token" not in caplog.text


def test_alerts_use_latest_user_chat_id_provider(monkeypatch):
    sent = []
    monkeypatch.setattr("bot.alerts.requests.post", lambda url, **kwargs:
                        sent.append((url, kwargs)) or type("Response", (), {
                            "status_code": 200, "json": lambda self: {"ok": True},
                        })())
    alerts = Alerts("fake-shared-token", user_id="user-42", chat_id_provider=lambda: "chat-123")

    alerts.send("notification")

    assert len(sent) == 1
    assert sent[0][1]["json"]["chat_id"] == "chat-123"
    assert "fake-shared-token" not in str(sent[0][1]["json"])


def test_telegram_routes_use_env_username_require_webhook_secret_and_reply(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    api_module = importlib.import_module("api.app")
    user_id = "00000000-0000-4000-8000-000000000123"
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "KairosTradeBot")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "webhook-secret")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "never-return-this-token")
    api_module.app.dependency_overrides[api_module.current_user] = lambda: {"id": user_id}
    db_calls = []
    replies = []

    def fake_db(method, table, *, params=None, body=None, prefer=None):
        db_calls.append((method, table, params, body))
        if method == "GET" and table == "telegram_connect_codes":
            if params["code"] != "eq.one-time":
                return []
            return [{"code": "one-time", "user_id": user_id,
                     "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                     "used_at": None}]
        if method == "PATCH" and table == "telegram_connect_codes":
            return [{"code": "one-time"}]
        return []

    monkeypatch.setattr(api_module, "db", fake_db)
    monkeypatch.setattr(api_module, "send_telegram_reply", lambda chat_id, text: replies.append((chat_id, text)))
    client = TestClient(api_module.app)
    try:
        link = client.post("/telegram/connect")
        assert link.status_code == 200
        assert link.json()["url"].startswith("https://t.me/KairosTradeBot?start=")
        assert "never-return-this-token" not in link.text
        inserted_code = next(call for call in db_calls if call[0] == "POST")
        assert inserted_code[3]["user_id"] == user_id

        payload = {"message": {"text": "/start one-time", "chat": {"id": 8001}}}
        calls_before_unauthorized_webhook = len(db_calls)
        assert client.post("/telegram/webhook", json=payload).status_code == 403
        assert len(db_calls) == calls_before_unauthorized_webhook
        connected = client.post("/telegram/webhook", json=payload, headers={
            "X-Telegram-Bot-Api-Secret-Token": "webhook-secret",
        })
        assert connected.status_code == 200
        assert replies[-1] == (8001, "Connected")
        expired = client.post("/telegram/webhook", json={
            "message": {"text": "/start invalid", "chat": {"id": 8002}},
        }, headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret"})
        assert expired.status_code == 200
        assert replies[-1] == (8002, "This link has expired. Generate a new one in Settings.")
        profile_write = next(call for call in db_calls if call[1] == "profiles")
        assert profile_write[3] == {"user_id": user_id, "telegram_chat_id": "8001"}
    finally:
        api_module.app.dependency_overrides.pop(api_module.current_user, None)


def test_telegram_status_reports_webhook_failure_without_leaking_url_or_token(monkeypatch):
    api_module = importlib.import_module("api.app")
    monkeypatch.delenv("TELEGRAM_MODE", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "sensitive-token")
    requested = []

    class Response:
        status_code = 200
        def json(self):
            return {"ok": True, "result": {
                "url": "https://private-host.invalid/telegram/webhook",
                "pending_update_count": 2,
                "last_error_message": "Wrong response: HTTP 530 sensitive-token",
            }}

    def fake_get(url, *, timeout):
        requested.append((url, timeout))
        return Response()

    monkeypatch.setattr(api_module.requests, "get", fake_get)
    result = api_module.telegram_status({"id": "user-1"})
    assert result == {
        "bot_reachable": True, "webhook_configured": True,
        "webhook_uses_https": True, "webhook_route_matches": True,
        "last_webhook_error_code": 530, "pending_updates": 2,
    }
    assert len(requested) == 1 and requested[0][1] == 8
    assert "sensitive-token" not in str(result)
    assert "private-host" not in str(result)


def test_telegram_status_polling_mode_skips_webhook_request(monkeypatch):
    api_module = importlib.import_module("api.app")
    monkeypatch.setenv("TELEGRAM_MODE", " Polling ")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(api_module.requests, "get", lambda *_args, **_kwargs:
                        pytest.fail("polling status must not query Telegram webhook info"))

    assert api_module.telegram_status({"id": "user-1"}) == {
        "bot_reachable": True, "webhook_configured": True,
        "webhook_uses_https": True, "webhook_route_matches": True,
        "last_webhook_error_code": None, "pending_updates": 0,
        "delivery": "polling",
    }


@pytest.mark.parametrize(("error_type", "hint"), [
    (type("AuthenticationError", (Exception,), {}), "exchange rejected this key"),
    (type("InvalidNonce", (Exception,), {}), "computer's clock is out of sync"),
    (type("NetworkError", (Exception,), {}), "could not be reached"),
    (type("DDoSProtection", (Exception,), {}), "rate limiting"),
])
def test_key_failure_message_uses_safe_class_hint_only(error_type, hint, caplog):
    api_module = importlib.import_module("api.app")
    caplog.set_level(logging.WARNING, logger="kairos.api")
    error = error_type("signed-request-secret-must-not-escape")

    message = api_module.key_failure_message(error)

    assert error_type.__name__ in message
    assert hint in message
    assert "signed-request-secret-must-not-escape" not in message
    assert "signed-request-secret-must-not-escape" not in caplog.text
