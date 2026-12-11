from __future__ import annotations

import json
import logging
from pathlib import Path

from bot.http_retry import request_with_retry

log = logging.getLogger("kairos.store")


class JsonlStore:
    """Local files. Good for Phase 1 testing."""

    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _append(self, name: str, rec: dict) -> None:
        with open(self.dir / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def upsert_trade(self, rec: dict) -> None:
        self._append("trades.jsonl", rec)

    def log_decision(self, rec: dict) -> None:
        self._append("decisions.jsonl", rec)


class SupabaseStore(JsonlStore):
    """Writes trades to the Supabase `trades` table (see supabase_schema.sql).
    Uses the service key, so run it server-side only. Decisions stay in local files."""

    def __init__(self, data_dir: Path, url: str, key: str, user_id: str):
        super().__init__(data_dir)
        self.url, self.user_id = url, user_id
        self.headers = {
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }

    def upsert_trade(self, rec: dict) -> None:
        super().upsert_trade(rec)  # local copy as a safety net
        body = {**rec, "user_id": self.user_id}
        try:
            r = request_with_retry(
                "POST", f"{self.url}/rest/v1/trades?on_conflict=id", retry_safe=True,
                headers=self.headers, json=body, timeout=10,
            )
            if r.status_code >= 300:
                # Database response bodies can echo request fields; never put them in logs.
                log.warning("supabase upsert failed (HTTP %s)", r.status_code)
        except Exception as e:
            log.warning("supabase upsert error (%s)", type(e).__name__)


def make_store(cfg) -> JsonlStore:
    if cfg.store == "supabase":
        return SupabaseStore(cfg.data_dir, cfg.supabase_url, cfg.supabase_key, cfg.user_id)
    return JsonlStore(cfg.data_dir)
