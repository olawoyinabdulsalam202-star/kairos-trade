"""Register a public HTTPS API origin as the shared Telegram bot webhook."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
except ImportError:
    pass


def webhook_callback_url(api_origin: str) -> str:
    parsed = urlsplit(api_origin.strip().rstrip("/"))
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Provide the public HTTPS API origin only")
    return urlunsplit(("https", parsed.netloc, "/telegram/webhook", "", ""))


def register_webhook(api_origin: str, token: str, secret: str, *, session=None) -> str:
    """Set the shared bot webhook without printing or returning credentials."""
    callback = webhook_callback_url(api_origin)
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not configured")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret or ""):
        raise ValueError("TELEGRAM_WEBHOOK_SECRET is invalid")

    client = session
    if client is None:
        client = requests.Session()
        # Telegram is a single explicit HTTPS destination; avoid broken inherited proxies.
        client.trust_env = False
    response = client.post(
        f"https://api.telegram.org/bot{token}/setWebhook",
        data={
            "url": callback,
            "secret_token": secret,
            "allowed_updates": json.dumps(["message"]),
            "drop_pending_updates": "false",
        },
        timeout=15,
    )
    if response.status_code >= 300:
        raise RuntimeError(f"Telegram rejected webhook setup (HTTP {response.status_code})")
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned an invalid setup response") from None
    if not isinstance(result, dict) or not result.get("ok"):
        raise RuntimeError("Telegram rejected webhook setup")
    return callback


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("api_origin", help="public HTTPS origin, for example a trycloudflare.com URL")
    args = parser.parse_args(argv)
    try:
        callback = register_webhook(
            args.api_origin,
            os.getenv("TELEGRAM_BOT_TOKEN", ""),
            os.getenv("TELEGRAM_WEBHOOK_SECRET", ""),
        )
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        message = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__
        print(f"Telegram webhook setup failed: {message}")
        return 1
    print(f"Telegram webhook registered at {callback}; pending updates were preserved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
