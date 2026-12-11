"""Every value the database stores encrypted with the server's secret key,
and their rotation from an old key to the current one (M1-197).

:data:`ENCRYPTED_COLUMNS` is the one inventory: ``opsmender rotate-secrets``
rewrites what it lists and the doctor's "Stored credentials" check reads
the same list, so the two cannot drift. A test that writes a value
encrypted with the secret key, through an SQLAlchemy insert or update,
anywhere this list does not name fails (``tests/encrypted_writes.py``
says what it sees); ``tests/test_rotate_secrets.py`` fails when a column
named ``*_encrypted`` or a new encrypting call site is added without
being listed here.

Nothing here prints, logs or raises with a stored value or a key in it: a
row is named by its table, id, column and, in a JSON object, its field.

An entry with a ``legacy`` column (an MCP server's token and environment
values, M1-205) also has values stored as entered, saved before they were
encrypted. They are told apart by their column, never by their text: the
rotation encrypts them with the current key and counts them as rewritten,
the doctor counts them, and :func:`encrypt_as_entered` encrypts them when
the server starts.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from functools import partial

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.secrets import secret_keys
from backend.bots.connectors.credentials import ENCRYPTED_PREFIX, is_sealed
from backend.db.models import (
    BotConnector,
    IntegrationConnector,
    MCPServer,
    MCPServerOAuthToken,
    OrgEmailSettings,
    OrgSSOConfig,
    OrgVoiceSettings,
    User,
    UserMFA,
)


log = logging.getLogger(__name__)


def _connector_auth(plaintext: bytes) -> object:
    """Read as ``IntegrationConnectorRepo.decrypt_auth`` reads it: text that
    is not JSON makes the connector page call the credentials unreadable."""
    return json.loads(plaintext.decode("utf-8"))


def _mcp_env(plaintext: bytes) -> object:
    """Read as ``MCPServer.env_vars`` reads it: a JSON object."""
    env = json.loads(plaintext.decode("utf-8"))
    if not isinstance(env, dict):
        raise TypeError("not a JSON object")
    return env


# Not compared: the model attributes below build SQL on ``==``.
@dataclass(frozen=True, eq=False)
class EncryptedColumn:
    model: type
    column: str
    # How the doctor names a row of this table: the label, then the value of
    # ``name`` (read through ``join`` when it is in another table). With no
    # ``name`` the label alone: one workspace per instance, so one row.
    label: str
    name: object = None
    join: tuple = ()
    # A JSON object whose ``enc:<token>`` values are encrypted; its other
    # values are plain (chat channels of platforms that are not sealed).
    sealed: bool = False
    # For the doctor: how the product reads an opened value; ValueError or
    # TypeError means its page calls it unreadable. The rotation re-encrypts
    # the bytes as they are and does not read them.
    reader: Callable[[bytes], object] | None = None
    # The column holding values stored as entered, before they were
    # encrypted, and how one is encrypted (with the key in force). A value
    # there is the newer one: it replaces what ``column`` holds.
    legacy: str | None = None
    encrypt: Callable[[object], str | None] | None = None

    @property
    def table(self) -> str:
        return self.model.__tablename__


_MFA_USER = (User, User.id == UserMFA.user_id)
_MCP_SERVER = (MCPServer, MCPServer.id == MCPServerOAuthToken.mcp_server_id)
_MCP_SETTINGS = {"label": "MCP server", "name": MCPServer.name}
_MCP = {
    "label": "OAuth tokens of MCP server",
    "name": MCPServer.name,
    "join": _MCP_SERVER,
}

ENCRYPTED_COLUMNS: tuple[EncryptedColumn, ...] = (
    EncryptedColumn(
        IntegrationConnector,
        "auth_encrypted",
        "connector",
        name=IntegrationConnector.name,
        reader=_connector_auth,
    ),
    EncryptedColumn(
        BotConnector,
        "credentials",
        "chat channel",
        name=BotConnector.name,
        sealed=True,
    ),
    EncryptedColumn(OrgSSOConfig, "client_secret_encrypted", "SSO settings"),
    EncryptedColumn(
        UserMFA,
        "totp_secret_encrypted",
        "MFA enrolment of",
        name=User.email,
        join=_MFA_USER,
    ),
    EncryptedColumn(
        MCPServer,
        "token_encrypted",
        **_MCP_SETTINGS,
        legacy="token_as_entered",
        encrypt=MCPServer.encrypt_token,
    ),
    EncryptedColumn(
        MCPServer,
        "env_vars_encrypted",
        **_MCP_SETTINGS,
        reader=_mcp_env,
        legacy="env_vars_as_entered",
        encrypt=MCPServer.encrypt_env,
    ),
    EncryptedColumn(MCPServerOAuthToken, "access_token_encrypted", **_MCP),
    EncryptedColumn(MCPServerOAuthToken, "refresh_token_encrypted", **_MCP),
    EncryptedColumn(MCPServerOAuthToken, "client_secret_encrypted", **_MCP),
    EncryptedColumn(OrgEmailSettings, "password_encrypted", "email settings"),
    EncryptedColumn(OrgVoiceSettings, "auth_token_encrypted", "voice settings"),
)

CURRENT = "already_current"
REWRITE = "rewritten"
SKIPPED = "skipped"
UNREADABLE = "unreadable"
# Stored as entered (``EncryptedColumn.legacy``): encrypted on a rotation and
# counted as rewritten there.
AS_ENTERED = "as_entered"


@dataclass(frozen=True)
class Found:
    """One stored value and what the keys make of it."""

    entry: EncryptedColumn
    row_id: object
    name: str | None
    field: str | None
    outcome: str
    reason: str = "opens with neither the current key nor the old one"


@dataclass
class Counts:
    rewritten: int = 0
    already_current: int = 0
    skipped: int = 0


class UnreadableSecret(Exception):
    """A stored value neither key opens. The message names where it is,
    never what it holds."""

    def __init__(self, found: Found) -> None:
        what = "the value" if found.field is None else f"the {found.field} value"
        where = f"{found.entry.table}.{found.entry.column} of row {found.row_id}"
        super().__init__(f"Nothing was changed: {what} in {where} {found.reason}.")
        self.found = found


def _primary_key(model: type):
    (column,) = model.__table__.primary_key.columns
    return getattr(model, column.key)


def _open(fernet: Fernet | MultiFernet, token: str) -> bytes | None:
    try:
        return fernet.decrypt(token.encode("ascii"))
    except (InvalidToken, ValueError, TypeError):
        return None


def _judge(
    token: str, current: Fernet, old: Fernet | MultiFernet | None
) -> tuple[str, str | None, bytes | None]:
    """The outcome for one Fernet token, its replacement when the old key
    alone opens it, and what the key that opened it opened."""
    plaintext = _open(current, token)
    if plaintext is not None:
        return CURRENT, None, plaintext
    plaintext = _open(old, token) if old is not None else None
    if plaintext is None:
        return UNREADABLE, None, None
    return REWRITE, current.encrypt(plaintext).decode("ascii"), plaintext


async def _scan(
    db: AsyncSession,
    entry: EncryptedColumn,
    current: Fernet,
    old: Fernet | MultiFernet | None,
    *,
    lock: bool = False,
    checking: bool = False,
) -> AsyncIterator[tuple[list[Found], dict[str, object] | None]]:
    """For each row: what was found in the column, and the row's new stored
    values by attribute when something in it must be rewritten (``None``
    otherwise). The doctor's scan (*checking*) also names each row and
    reads each value a key opens as the product reads it."""
    model = entry.model
    key = _primary_key(model)
    named = checking and entry.name is not None
    columns = [key.label("row_id"), getattr(model, entry.column).label("value")]
    if entry.legacy is not None:
        columns.append(getattr(model, entry.legacy).label("as_entered"))
    if named:
        columns.append(entry.name.label("name"))
    stmt = select(*columns).select_from(model).order_by(key)
    if named and entry.join:
        stmt = stmt.outerjoin(*entry.join)
    if lock:
        # On PostgreSQL a server still running waits for this transaction
        # before it writes these rows, so its write is not lost to the
        # rewrite. SQLite has no row locks: stop the server there.
        stmt = stmt.with_for_update()
    for row in (await db.execute(stmt)).all():
        row_id, value = row.row_id, row.value
        found = partial(Found, entry, row_id, row.name if named else None)

        if not entry.sealed:
            as_entered = getattr(row, "as_entered", None)
            if as_entered is not None:
                # Told apart by its column, not its text. It is the newer
                # value, so it replaces what the encrypted column holds.
                new = {entry.column: entry.encrypt(as_entered), entry.legacy: None}
                yield [found(None, AS_ENTERED)], new
                continue
            if not value:
                yield [found(None, SKIPPED)], None
                continue
            outcome, new, plaintext = _judge(value, current, old)
            if checking and plaintext is not None and entry.reader is not None:
                try:
                    entry.reader(plaintext)
                except (ValueError, TypeError):
                    outcome = UNREADABLE
            yield [found(None, outcome)], None if new is None else {entry.column: new}
            continue

        if value is None:
            yield [found(None, SKIPPED)], None
            continue
        if not isinstance(value, dict):
            reason = "is not a JSON object, so nothing in it can be read"
            yield [found(None, UNREADABLE, reason)], None
            continue
        results: list[Found] = []
        rewritten = dict(value)
        for field, item in value.items():
            if not is_sealed(item):
                # Empty, or a plain value of a platform that is not sealed:
                # not touched, and not sealed here either.
                results.append(found(field, SKIPPED))
                continue
            outcome, new, _ = _judge(item[len(ENCRYPTED_PREFIX) :], current, old)
            results.append(found(field, outcome))
            if new is not None:
                rewritten[field] = ENCRYPTED_PREFIX + new
        changed = any(item.outcome == REWRITE for item in results)
        yield results, {entry.column: rewritten} if changed else None


async def rotate(
    factory, old_key: bytes, *, dry_run: bool = False
) -> dict[str, Counts]:
    """Re-encrypt every stored value the old key opens with the current key,
    in one transaction over every table. A value the current key opens is
    left as it is; empty values and plain chat channel values are skipped. A
    value the earlier key opens (the server reads it through that key) is
    rewritten too, and so is a value stored as entered (encrypted with the
    current key). A value no key opens raises :class:`UnreadableSecret`
    before anything is written, and the transaction is rolled back. A dry
    run reads and counts the same way and writes nothing."""
    keys = secret_keys()
    if old_key == keys.key:
        raise ValueError("The old key is the current key.")
    # The key in force alone decides "already current". A value the server
    # reads through the earlier key (secret_keys) is rewritten as one under
    # the old key, so a rotation from another old key does not stop on it.
    olds = [old_key, *([keys.earlier] if keys.earlier not in (None, old_key) else [])]
    current, old = Fernet(keys.key), MultiFernet([Fernet(k) for k in olds])
    counts = {entry.table: Counts() for entry in ENCRYPTED_COLUMNS}
    async with factory() as db, db.begin():
        writes: dict[tuple[type, object], dict[str, object]] = {}
        for entry in ENCRYPTED_COLUMNS:
            async for results, new in _scan(db, entry, current, old, lock=not dry_run):
                for item in results:
                    if item.outcome == UNREADABLE:
                        raise UnreadableSecret(item)
                    tally = counts[entry.table]
                    field = REWRITE if item.outcome == AS_ENTERED else item.outcome
                    setattr(tally, field, getattr(tally, field) + 1)
                if new is not None:
                    writes.setdefault((entry.model, results[0].row_id), {}).update(new)
        if dry_run:
            return counts
        for (model, row_id), values in writes.items():
            if hasattr(model, "updated_at"):
                # Re-encrypting is not an edit: keep the row's change time.
                values["updated_at"] = model.updated_at
            await db.execute(
                update(model)
                .where(_primary_key(model) == row_id)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
    return counts


@dataclass(frozen=True)
class Checked:
    """What the doctor's scan found: how many stored values this server's
    key was asked to open; the rows holding one no key it reads with
    opens, named as an operator finds them (for example ``connector
    Jenkins``, ``MFA enrolment of ops@example.test`` or ``SSO settings``),
    in inventory order; how many values open only with the earlier key
    (:class:`backend.auth.secrets.SecretKeys`), which the server reads and
    a rotation moves to the key in force; and how many are still stored as
    entered, which the server reads as they are and encrypts when it
    starts."""

    checked: int
    unreadable: list[str]
    earlier: int
    as_entered: int = 0


async def unreadable_rows(factory) -> Checked:
    """Every stored value, judged as the server reads it: with the key in
    force, else with the earlier key when there is one."""
    keys = secret_keys()
    current = Fernet(keys.key)
    earlier = Fernet(keys.earlier) if keys.earlier is not None else None
    checked = under_earlier = as_entered = 0
    named: dict[tuple[str, object], str] = {}
    async with factory() as db:
        for entry in ENCRYPTED_COLUMNS:
            async for results, _ in _scan(db, entry, current, earlier, checking=True):
                for item in results:
                    if item.outcome == SKIPPED:
                        continue
                    checked += 1
                    if item.outcome == REWRITE:
                        under_earlier += 1
                    if item.outcome == AS_ENTERED:
                        as_entered += 1
                    if item.outcome == UNREADABLE:
                        label = entry.label
                        if entry.name is not None:
                            label += f" {item.name or item.row_id}"
                        named.setdefault((entry.table, item.row_id), label)
    return Checked(checked, list(named.values()), under_earlier, as_entered)


async def encrypt_as_entered(factory) -> int:
    """Encrypt with the key in force every value still stored as entered
    (M1-205), in one transaction, and return how many. Runs when the server
    starts, so the values are encrypted with the key that server reads
    with. Without a key nothing is written and one warning says so; the
    values keep working, read as they are. A row saved since it was read
    (every save empties the column stored as entered) is left as saved; a
    value still stored as entered is picked up at the next start. No value
    is logged."""
    try:
        keys = secret_keys()
    except RuntimeError as exc:
        log.warning("stored secrets: values stored as entered are kept: %s", exc)
        return 0
    current = Fernet(keys.key)
    moved = 0
    async with factory() as db, db.begin():
        for entry in ENCRYPTED_COLUMNS:
            if entry.legacy is None:
                continue
            async for results, new in _scan(db, entry, current, None, lock=True):
                if results[0].outcome != AS_ENTERED:
                    continue
                # Only while the value is still stored as entered: on SQLite,
                # which has no row locks, an admin's save in between wins.
                written = await db.execute(
                    update(entry.model)
                    .where(
                        _primary_key(entry.model) == results[0].row_id,
                        getattr(entry.model, entry.legacy).is_not(None),
                    )
                    .values(**new)
                    .execution_options(synchronize_session=False)
                )
                moved += written.rowcount
    if moved:
        log.info("stored secrets: encrypted %d value(s) stored as entered", moved)
    return moved
