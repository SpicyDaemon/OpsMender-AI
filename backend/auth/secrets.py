"""Symmetric encryption for tenant-scoped secrets at rest (e.g. SSO client
secrets).

Uses Fernet (AES-128-CBC + HMAC-SHA256) from ``cryptography``. The key is
derived deterministically from ``OPSMENDER_SECRET_KEY`` if set, otherwise from
``OPSMENDER_JWT_SECRET`` so existing single-tenant deployments don't need a new
env var. If neither is set we raise - secrets must never be written to the
DB in plain text.
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken


# Where the key comes from when no secret is set anywhere.
BUILT_IN_SOURCE = (
    "the built-in development JWT secret (no OPSMENDER_SECRET_KEY or "
    "OPSMENDER_JWT_SECRET is set)"
)


def key_for_seed(seed: str) -> bytes:
    """The Fernet key derived from *seed*, the text of
    ``OPSMENDER_SECRET_KEY`` (or of the JWT secret when it is not set)."""
    return base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest())


def current_key() -> tuple[bytes, str]:
    """This process's key and where its seed came from: the variable's name,
    never its value. Raises ``RuntimeError`` when no seed is configured."""
    for name in ("OPSMENDER_SECRET_KEY", "OPSMENDER_JWT_SECRET"):
        seed = os.environ.get(name)
        if seed:
            return key_for_seed(seed), name
    # Fall back to the loaded AppConfig (which reads .env via python-dotenv).
    try:
        from backend.config_loader import AppConfig, _read_env

        config = AppConfig.load()
        seed = config.auth.jwt_secret
        # Not in the environment (checked above), so in the env file, or
        # not set at all and the config's built-in default.
        in_file = bool(_read_env()[1].get("OPSMENDER_JWT_SECRET"))
    except Exception:
        seed = None
    if not seed:
        raise RuntimeError(
            "Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET is set. "
            "Set OPSMENDER_SECRET_KEY (preferred) to enable encrypted secret storage."
        )
    if in_file:
        return key_for_seed(seed), f"OPSMENDER_JWT_SECRET in {config.env_file}"
    return key_for_seed(seed), BUILT_IN_SOURCE


def _derive_key() -> bytes:
    return current_key()[0]


def _fernet() -> Fernet:
    return Fernet(_derive_key())


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a UTF-8 string and return the URL-safe base64 ciphertext."""
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a Fernet token written by ``encrypt_secret``.

    Raises ``ValueError`` if the ciphertext was produced under a different
    key (e.g. OPSMENDER_SECRET_KEY was rotated).
    """
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError(
            "Failed to decrypt secret. The encryption key has changed."
        ) from exc
