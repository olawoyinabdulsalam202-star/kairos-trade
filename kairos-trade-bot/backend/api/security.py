from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def _master_key(value: str | None = None) -> bytes:
    raw = value or os.environ.get("MASTER_KEY", "")
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception as exc:
        raise ValueError("MASTER_KEY must be base64 for exactly 32 bytes") from exc
    if len(key) != 32:
        raise ValueError("MASTER_KEY must be base64 for exactly 32 bytes")
    return key


def encrypt_secret(value: str, master_key: str | None = None) -> str:
    nonce = os.urandom(12)
    encrypted = AESGCM(_master_key(master_key)).encrypt(nonce, value.encode(), None)
    return base64.urlsafe_b64encode(nonce + encrypted).decode()


def decrypt_secret(value: str, master_key: str | None = None) -> str:
    raw = base64.urlsafe_b64decode(value.encode())
    return AESGCM(_master_key(master_key)).decrypt(raw[:12], raw[12:], None).decode()
