"""Network routing helpers for trusted configured service hosts."""
from __future__ import annotations

import os
from urllib.parse import urlsplit


def add_host_to_no_proxy(service_url: str, environ=None) -> bool:
    """Bypass inherited HTTP proxies only for the configured Supabase hostname.

    A proxy setting must not prevent this app from connecting to its explicitly
    configured Supabase service. HTTPS certificate verification remains enabled.
    """
    target_env = os.environ if environ is None else environ
    host = urlsplit(service_url).hostname
    if not host:
        return False
    host = host.lower()
    changed = False
    for name in ("NO_PROXY", "no_proxy"):
        current = target_env.get(name, "")
        entries = [item.strip().lower() for item in current.split(",") if item.strip()]
        matches = any(
            item == "*" or host == item.lstrip("*.")
            or host.endswith("." + item.lstrip("*."))
            for item in entries
        )
        if not matches:
            target_env[name] = ",".join([current.strip(", "), host]).strip(", ")
            changed = True
    return changed
