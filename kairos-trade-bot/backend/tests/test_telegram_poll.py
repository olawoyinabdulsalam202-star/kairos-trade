import json

import api.telegram_poll as telegram_poll
from api.telegram_poll import poll_once


class FakeResponse:
    def __init__(self, updates):
        self.payload = {"ok": True, "result": updates}

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, batches):
        self.batches = iter(batches)
        self.calls = []

    def get(self, url, *, params, timeout):
        self.calls.append((url, params, timeout))
        return FakeResponse(next(self.batches))


def test_poll_once_handles_updates_in_order_and_advances_offset():
    session = FakeSession([
        [{"update_id": 10}, {"update_id": 11}],
        [],
    ])
    handled = []
    attempts = {}

    offset = poll_once(session, "test-token", None, handled.append, attempts)

    assert handled == [{"update_id": 10}, {"update_id": 11}]
    assert offset == 12
    url, params, timeout = session.calls[0]
    assert url.endswith("/getUpdates")
    assert "offset" not in params
    assert params["timeout"] == 25
    assert json.loads(params["allowed_updates"]) == ["message"]
    assert timeout == 35

    offset = poll_once(session, "test-token", offset, handled.append, attempts)

    assert offset == 12
    assert session.calls[1][1]["offset"] == 12


def test_poll_once_retries_failed_update_then_skips_after_five_attempts():
    session = FakeSession([[{"update_id": 41}]] * 5)
    attempts = {}
    offset = None

    def fail(_update):
        raise RuntimeError("handler failure")

    for _ in range(4):
        offset = poll_once(session, "test-token", offset, fail, attempts)
        assert offset is None
        assert attempts == {41: _ + 1}

    offset = poll_once(session, "test-token", offset, fail, attempts)

    assert offset == 42
    assert 41 not in attempts


def test_handle_update_uses_webhook_connect_reply_text(monkeypatch):
    outcomes = iter([("connected", 7001), ("invalid", 7002), ("ignored", None)])
    replies = []
    monkeypatch.setattr(telegram_poll, "process_start_update",
                        lambda db, update: next(outcomes))
    monkeypatch.setattr(telegram_poll, "send_telegram_reply",
                        lambda chat_id, text: replies.append((chat_id, text)))

    telegram_poll.handle_update({"update_id": 1})
    telegram_poll.handle_update({"update_id": 2})
    telegram_poll.handle_update({"update_id": 3})

    assert replies == [
        (7001, "Connected"),
        (7002, "This link has expired. Generate a new one in Settings."),
    ]
