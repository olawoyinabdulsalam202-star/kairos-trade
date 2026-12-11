from __future__ import annotations

import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable


def generate_connect_code(user_id: str, now: datetime | None = None) -> dict:
    """Create a short, high-entropy single-use start code for one user."""
    now = now or datetime.now(timezone.utc)
    return {
        "code": secrets.token_urlsafe(9),
        "user_id": str(user_id),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "used_at": None,
    }


def telegram_code_is_valid(row: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if row.get("used_at"):
        return False
    try:
        expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            return False
        return expires > now
    except (KeyError, TypeError, ValueError):
        return False


def consume_connect_code(db_call: Callable, code: str, chat_id: str | int,
                         now: datetime | None = None) -> bool:
    """Atomically claim a live code, then associate its chat with that code's user."""
    now = now or datetime.now(timezone.utc)
    timestamp = now.isoformat()
    rows = db_call("GET", "telegram_connect_codes", params={
        "code": f"eq.{code}", "select": "code,user_id,expires_at,used_at",
    }) or []
    if not rows or not telegram_code_is_valid(rows[0], now):
        return False

    claimed = db_call("PATCH", "telegram_connect_codes", params={
        "code": f"eq.{code}", "used_at": "is.null", "expires_at": f"gt.{timestamp}",
    }, body={"used_at": timestamp}, prefer="return=representation") or []
    if not claimed:
        return False

    user_id = rows[0]["user_id"]
    try:
        db_call("POST", "profiles", params={"on_conflict": "user_id"}, body={
            "user_id": user_id, "telegram_chat_id": str(chat_id),
        }, prefer="resolution=merge-duplicates,return=minimal")
    except Exception:
        # Let Telegram retry a transient DB failure; only release our own claim.
        try:
            db_call("PATCH", "telegram_connect_codes", params={
                "code": f"eq.{code}", "used_at": f"eq.{timestamp}",
                "expires_at": f"gt.{timestamp}",
            }, body={"used_at": None})
        except Exception:
            pass
        raise
    return True


def process_start_update(db_call: Callable, update: dict,
                         now: datetime | None = None) -> tuple[str, str | int | None]:
    message = update.get("message", {}) if isinstance(update, dict) else {}
    if not isinstance(message, dict):
        return "ignored", None
    text = message.get("text", "")
    chat_id = (message.get("chat") or {}).get("id")
    if not isinstance(text, str) or not text.startswith("/start") or not chat_id:
        return "ignored", None
    command, _, code = text.partition(" ")
    if command.split("@", 1)[0] != "/start":
        return "ignored", None
    if not code.strip() or not consume_connect_code(db_call, code.strip(), chat_id, now):
        return "invalid", chat_id
    return "connected", chat_id


def disconnect_chat(db_call: Callable, user_id: str) -> None:
    db_call("PATCH", "profiles", params={"user_id": f"eq.{user_id}"},
            body={"telegram_chat_id": None})


def valid_bot_username(username: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_]{5,32}", username.lstrip("@")))


def webhook_secret_matches(supplied: str | None, expected: str | None) -> bool:
    return bool(supplied and expected and hmac.compare_digest(supplied, expected))
