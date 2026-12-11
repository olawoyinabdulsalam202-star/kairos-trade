import logging

from bot.alerts import Alerts


class Response:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


def test_telegram_http_failure_is_reported_without_secrets(monkeypatch, caplog):
    token = "token-must-not-appear"
    monkeypatch.setattr("bot.alerts.requests.post", lambda *a, **kw: Response(401, {"ok": False}))
    with caplog.at_level(logging.WARNING):
        Alerts(token, "chat-id").send("hello")
    assert "HTTP 401" in caplog.text
    assert token not in caplog.text


def test_telegram_missing_configuration_is_reported(monkeypatch, caplog):
    def unexpected(*args, **kwargs):
        raise AssertionError("must not send without configuration")
    monkeypatch.setattr("bot.alerts.requests.post", unexpected)
    with caplog.at_level(logging.WARNING):
        Alerts().send("hello")
    assert "bot token or chat id is missing" in caplog.text
