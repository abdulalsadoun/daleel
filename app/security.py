"""Secrets at rest and admin password hashing.

Provider config fields marked secret=True are encrypted with Fernet
using a key derived from DALEEL_SECRET_KEY before they touch SQLite.
The admin password is hashed with scrypt (stdlib, no extra deps).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

_SECRET_PREFIX = "enc::"


def _fernet(secret_key: str) -> Fernet:
    digest = hashlib.sha256(secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_value(secret_key: str, plaintext: str) -> str:
    return _SECRET_PREFIX + _fernet(secret_key).encrypt(plaintext.encode()).decode()


def decrypt_value(secret_key: str, stored: str) -> str:
    if not stored.startswith(_SECRET_PREFIX):
        return stored  # legacy/unencrypted value
    try:
        return _fernet(secret_key).decrypt(stored[len(_SECRET_PREFIX):].encode()).decode()
    except InvalidToken as exc:
        raise ValueError(
            "Could not decrypt a stored secret. Did DALEEL_SECRET_KEY change?"
        ) from exc


def encrypt_config(secret_key: str, config: dict[str, Any], secret_keys: set[str]) -> dict[str, Any]:
    return {
        k: encrypt_value(secret_key, str(v)) if k in secret_keys and v is not None else v
        for k, v in config.items()
    }


def decrypt_config(secret_key: str, config: dict[str, Any]) -> dict[str, Any]:
    return {
        k: decrypt_value(secret_key, v) if isinstance(v, str) else v
        for k, v in config.items()
    }


# -- admin password (scrypt) -------------------------------------------------

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, key_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(key_b64)
        candidate = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(candidate, expected)
    except (ValueError, TypeError):
        return False


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)
