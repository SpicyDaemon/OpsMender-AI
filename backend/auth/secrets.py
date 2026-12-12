"""Symmetric encryption for tenant-scoped secrets at rest (e.g. SSO client
secrets).

Uses Fernet (AES-128-CBC + HMAC-SHA256) from ``cryptography``. The key is
derived deterministically from ``OPSMENDER_SECRET_KEY`` if set, otherwise from
``OPSMENDER_JWT_SECRET`` so existing single-tenant deployments don't need a new
env var. Each is read as every setting is: from the process environment, else
from the env file the configuration loads. If neither is set and the
configuration cannot be read we raise - secrets must never be written to the
DB in plain text.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from typing import NamedTuple

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

logger = logging.getLogger(__name__)


# Where the key comes from when no secret is set anywhere.
BUILT_IN_SOURCE = (
    "the built-in development JWT secret (no OPSMENDER_SECRET_KEY or "
    "OPSMENDER_JWT_SECRET is set)"
)
_NO_KEY = (
    "Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET is set. "
    "Set OPSMENDER_SECRET_KEY (preferred) to enable encrypted secret storage."
)


def key_for_seed(seed: str) -> bytes:
    """The Fernet key derived from *seed*, the text of
    ``OPSMENDER_SECRET_KEY`` (or of the JWT secret when it is not set)."""
    return base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest())


class SecretKeys(NamedTuple):
    """The key in force and where its seed came from (a variable's name,
    never its value). ``earlier`` is the key used before
    ``OPSMENDER_SECRET_KEY`` was read from the env file, while it differs:
    the one derived from the JWT secret. Only reads fall back to it."""

    key: bytes
    source: str
    earlier: bytes | None = None
    earlier_source: str | None = None


def secret_keys() -> SecretKeys:
    """This process's keys. Raises ``RuntimeError`` when the configuration
    cannot be read and the environment sets neither variable."""
    from backend.config_loader import AuthConfig, read_setting

    try:
        found = read_setting("OPSMENDER_SECRET_KEY")
        in_environment = found is not None and found[1] == "OPSMENDER_SECRET_KEY"
        jwt = None if in_environment else read_setting("OPSMENDER_JWT_SECRET")
    except Exception as exc:
        raise RuntimeError(_NO_KEY) from exc
    if in_environment:
        return SecretKeys(key_for_seed(found[0]), found[1])
    # The JWT secret's key, or the configuration's built-in default's.
    seed, source = jwt or (AuthConfig.jwt_secret, BUILT_IN_SOURCE)
    if found is None:
        return SecretKeys(key_for_seed(seed), source)
    # OPSMENDER_SECRET_KEY only in the env file. Until it was read from
    # there (outside Docker), the JWT secret's key was in force, so values
    # stored then are still under it.
    key, earlier = key_for_seed(found[0]), key_for_seed(seed)
    if earlier == key:
        return SecretKeys(key, found[1])
    return SecretKeys(key, found[1], earlier, source)


def current_key() -> tuple[bytes, str]:
    """This process's key and where its seed came from: the variable's name,
    never its value. Raises ``RuntimeError`` when no seed is configured."""
    keys = secret_keys()
    return keys.key, keys.source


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

    A value the key in force does not open is tried with the earlier key
    (see :class:`SecretKeys`), which values stored before the upgrade are
    under. Raises ``ValueError`` if the ciphertext was produced under a
    different key (e.g. OPSMENDER_SECRET_KEY was rotated).
    """
    if not ciphertext:
        return ""
    keys = secret_keys()
    fernets = [Fernet(key) for key in (keys.key, keys.earlier) if key is not None]
    try:
        return MultiFernet(fernets).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError(
            "Failed to decrypt secret. The encryption key has changed."
        ) from exc


# How answers and logs name the value each kind of stored setting keeps
# encrypted. Callers pass the kind, never a name of their own, so nothing
# that reaches a log comes from an identifier named after a credential.
STORED_LABELS = {
    "sso": "SSO client secret",
    "email": "SMTP password",
    "voice": "voice auth token",
}


class StoredSecretUnreadable(ValueError):
    """A stored setting's encrypted value this server's key cannot open.
    The message names it by its ``kind``'s label and gives the way out,
    never its value."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.label = STORED_LABELS[kind]
        super().__init__(
            f"The stored {self.label} cannot be read with this server's "
            "secret key (the key changed, or another server saved it). Enter "
            "it again, or run opsmender rotate-secrets with the old key."
        )

    @property
    def not_kept(self) -> str:
        """The answer to a save that would keep it as it is."""
        return (
            f"The stored {self.label} cannot be read with this server's secret "
            "key (the key changed, or another server saved it), so it cannot "
            "be kept. Enter it again."
        )


def key_cannot_open(ciphertext: str | None) -> bool:
    """Whether *ciphertext* is a stored value this server's key cannot open,
    for a settings read to say so before a Test or a save (M1-219). Returns
    no value and logs nothing; with no key configured at all nothing can be
    judged, so it answers False."""
    if not ciphertext:
        return False
    try:
        decrypt_secret(ciphertext)
    except ValueError:
        return True
    except RuntimeError:
        return False
    return False


def open_stored_secret(ciphertext: str, kind: str, org_id: object) -> str:
    """``decrypt_secret`` for the value that workspace *org_id*'s settings
    of *kind* (a key of :data:`STORED_LABELS`) store encrypted.

    A value the key cannot open is logged once, with the cause and the way
    out, and raised as :class:`StoredSecretUnreadable`. A missing key still
    raises ``RuntimeError``.
    """
    label = STORED_LABELS[kind]
    try:
        return decrypt_secret(ciphertext)
    except ValueError as exc:
        logger.warning(
            "The stored %s of workspace %s cannot be opened with the secret "
            "key in force "
            "(the key changed, or another server stored it). Run opsmender "
            "doctor to list the stored secrets the key cannot open, and "
            "opsmender rotate-secrets --old-key-env NAME to move them to the "
            "key in force.",
            label,
            org_id,
        )
        raise StoredSecretUnreadable(kind) from exc
