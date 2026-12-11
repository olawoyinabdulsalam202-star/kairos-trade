"""Small bounded retry helper for idempotent HTTP operations only."""
from __future__ import annotations

import random
import time

import requests


RETRYABLE_STATUSES = {408, 425, 429, 500, 502, 503, 504}


def request_with_retry(method: str, url: str, *, retry_safe: bool,
                       attempts: int = 3, base_delay: float = 0.5,
                       max_delay: float = 10.0, **kwargs):
    """Retry transient network/server failures only when the operation is idempotent.

    Never retries an order placement or arbitrary database write. Callers must
    opt in only for GETs or writes protected by a stable upsert key.
    """
    attempts = max(1, int(attempts))
    for attempt in range(attempts):
        try:
            response = requests.request(method, url, **kwargs)
        except requests.RequestException:
            if not retry_safe or attempt + 1 >= attempts:
                raise
            delay = min(max_delay, base_delay * (2 ** attempt))
            time.sleep(random.uniform(delay * 0.8, delay * 1.2))
            continue

        if (retry_safe and response.status_code in RETRYABLE_STATUSES
                and attempt + 1 < attempts):
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = min(max_delay, max(0.0, float(retry_after)))
            except (TypeError, ValueError):
                delay = min(max_delay, base_delay * (2 ** attempt))
            if delay == 0:
                delay = min(max_delay, base_delay * (2 ** attempt))
            time.sleep(random.uniform(delay * 0.8, delay * 1.2))
        else:
            return response

    raise RuntimeError("request retry loop exhausted")  # defensive; loop returns or raises
