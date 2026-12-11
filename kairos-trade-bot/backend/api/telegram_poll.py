"""Local long polling for Telegram connect. Set TELEGRAM_MODE=polling in .env and do not run this alongside a registered webhook."""
from __future__ import annotations

import json
import logging
import os
import time

import requests

from api.app import db, send_telegram_reply
from api.telegram import process_start_update


log = logging.getLogger("kairos.telegram_poll")
MAX_ATTEMPTS_PER_UPDATE = 5


def handle_update(update: dict) -> None:
    result, chat_id = process_start_update(db, update)
    if result == "invalid":
        send_telegram_reply(chat_id, "This link has expired. Generate a new one in Settings.")
    elif result == "connected":
        send_telegram_reply(chat_id, "Connected")


def poll_once(session, token: str, offset: int | None, handle, attempts: dict,
              *, wait: int = 25) -> int | None:
    params = {
        "timeout": wait,
        "allowed_updates": json.dumps(["message"]),
    }
    if offset is not None:
        params["offset"] = offset
    response = session.get(
        f"https://api.telegram.org/bot{token}/getUpdates",
        params=params,
        timeout=wait + 10,
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned an invalid polling response") from None
    updates = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or not payload.get("ok") or not isinstance(updates, list):
        raise RuntimeError("Telegram rejected the polling request")

    next_offset = offset
    for update in updates:
        if not isinstance(update, dict):
            raise RuntimeError("Telegram returned an invalid update")
        try:
            update_id = int(update["update_id"])
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("Telegram returned an update without a valid id") from None
        try:
            handle(update)
        except Exception:
            failure_count = attempts.get(update_id, 0) + 1
            if failure_count < MAX_ATTEMPTS_PER_UPDATE:
                attempts[update_id] = failure_count
                # Retry this update next time, without replaying earlier handled updates.
                return next_offset
            attempts.pop(update_id, None)
            next_offset = update_id + 1
            continue
        attempts.pop(update_id, None)
        next_offset = update_id + 1
    return next_offset


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Telegram polling cannot start: TELEGRAM_BOT_TOKEN is missing from .env.")
        return 1

    session = requests.Session()
    session.trust_env = False
    try:
        response = session.post(
            f"https://api.telegram.org/bot{token}/deleteWebhook",
            data={"drop_pending_updates": "false"},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        print(f"Telegram is unreachable ({type(exc).__name__}).")
        return 1
    except ValueError:
        print("Telegram returned an invalid deleteWebhook response.")
        return 1
    if not isinstance(payload, dict) or not payload.get("ok"):
        print("Telegram refused to enable polling; check the bot configuration.")
        return 1

    print("Telegram polling started. Press Ctrl+C to stop.")
    offset = None
    attempts: dict[int, int] = {}
    try:
        while True:
            try:
                offset = poll_once(session, token, offset, handle_update, attempts)
            except Exception as exc:
                # Requests exceptions may contain the token-bearing URL; log only the class.
                log.warning("Telegram polling failed (%s)", type(exc).__name__)
                time.sleep(5)
    except KeyboardInterrupt:
        print("Telegram polling stopped.")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
