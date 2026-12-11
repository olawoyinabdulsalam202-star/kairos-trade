from __future__ import annotations

import logging

import requests

log = logging.getLogger("kairos.alerts")


class Alerts:
    def __init__(self, token: str = "", chat_id: str = "", *, user_id: str = "",
                 chat_id_provider=None):
        self.token, self.chat_id = token, chat_id
        self.user_id, self.chat_id_provider = user_id, chat_id_provider

    def send(self, text: str) -> None:
        chat_id = self.chat_id
        if self.chat_id_provider:
            try:
                chat_id = self.chat_id_provider() or ""
            except Exception as e:
                log.warning("telegram chat lookup failed for user %s (%s)",
                            self.user_id or "local", type(e).__name__)
                return
        if not chat_id:
            log.warning("telegram alert skipped: bot token or chat id is missing; "
                        "alerts disabled for user %s until they connect",
                        self.user_id or "local")
            return
        if not self.token:
            log.warning("telegram alerts disabled for user %s: shared bot is not configured",
                        self.user_id or "local")
            return
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": chat_id, "text": text},
                timeout=10,
            )
            if response.status_code >= 300:
                # Never include the response body or request URL; both can contain sensitive data.
                log.warning("telegram alert rejected (HTTP %d)", response.status_code)
            elif not response.json().get("ok", False):
                log.warning("telegram alert rejected by Telegram")
        except Exception as e:  # alert exceptions may include the token-bearing request URL
            log.warning("telegram alert failed (%s)", type(e).__name__)
