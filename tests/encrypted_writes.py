"""Every encrypted value a test writes must be one the key rotation reads
(M1-206).

``ENCRYPTED_COLUMNS`` in ``backend/auth/stored_secrets.py`` is the one list
of stored encrypted values: ``opsmender rotate-secrets`` rewrites what it
lists and the doctor reads the same list. A value encrypted with the secret
key and written anywhere else would be skipped by both, silently.

So every INSERT and UPDATE the suite sends is watched, whatever writes it
(a route, a repository, a startup step, a fixture through the ORM or a Core
statement). A Fernet token found in a value, with or without the ``enc:``
prefix, at any depth of a JSON value and also inside a longer text, must
sit where the rotation reads it:

- the whole value of a listed column (``EncryptedColumn.column``);
- the whole value of a top-level field of a listed JSON column whose
  values are sealed (``sealed=True``), as ``enc:<token>``;
- anything in a listed column of values stored as entered (``legacy``),
  which the rotation encrypts as it finds it.

Anywhere else the test fails, naming the table, column and field. The
token is recognised by its form (version byte, length), not by a key, so
a value under any key is seen. Not seen: SQL text (``text()`` and driver
SQL), which names no table and column, and a value no test writes.
"""

from __future__ import annotations

import base64
import binascii
import re

from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.bots.connectors.credentials import ENCRYPTED_PREFIX

# A Fernet token: version byte 0x80, then a timestamp whose first bytes are
# zero for centuries, so it starts "gAAAA"; at least 73 bytes in all.
_TOKEN = re.compile(r"(?:enc:)?gAAAA[A-Za-z0-9_-]{90,}={0,2}")
# Columns of a multi-row INSERT are bound as ``name_m0``, ``name_m1``, ...
_MULTI_ROW = re.compile(r"_m\d+$")

# What was written where it should not be, since the last ``take()``.
found: list[str] = []


def _is_token(text: str) -> bool:
    try:
        raw = base64.b64decode(text, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return False
    return raw[:1] == b"\x80" and len(raw) >= 73 and (len(raw) - 57) % 16 == 0


def _tokens(value: object, path: tuple = ()):
    """``(path, whole, sealed)`` for each Fernet token in *value*: where it
    is, whether it is the whole text there, and whether it has the
    ``enc:`` prefix."""
    if isinstance(value, str):
        if len(value) < 100:
            return
        for match in _TOKEN.finditer(value):
            text = match.group()
            sealed = text.startswith(ENCRYPTED_PREFIX)
            if _is_token(text[len(ENCRYPTED_PREFIX) :] if sealed else text):
                yield path, text == value, sealed
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _tokens(item, (*path, key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from _tokens(item, (*path, index))


def _declared() -> dict[tuple[str, str], str]:
    """Where the rotation reads, by table and column name: ``"whole"``,
    ``"sealed"`` or ``"as entered"``. Read at each check, so a test can
    patch the list."""
    from backend.auth import stored_secrets

    where: dict[tuple[str, str], str] = {}
    for entry in stored_secrets.ENCRYPTED_COLUMNS:
        mapper = entry.model.__mapper__
        (column,) = mapper.attrs[entry.column].columns
        where[(entry.table, column.name)] = "sealed" if entry.sealed else "whole"
        if entry.legacy is not None:
            (legacy,) = mapper.attrs[entry.legacy].columns
            where[(entry.table, legacy.name)] = "as entered"
    return where


def _read(path: tuple, whole: bool, sealed: bool, how: str | None) -> bool:
    if how == "as entered":
        return True
    if how == "whole":
        return path == () and whole and not sealed
    if how == "sealed":
        return len(path) == 1 and whole and sealed
    return False


def check(table: str, column: str, value: object) -> list[str]:
    """Each place in *value*, written to *table*.*column*, that holds a
    Fernet token the rotation would not read."""
    tokens = list(_tokens(value))
    if not tokens:
        return []
    how = _declared().get((table, column))
    missed = []
    for path, whole, sealed in tokens:
        if not _read(path, whole, sealed, how):
            field = "".join(f"[{step!r}]" for step in path)
            missed.append(f"{table}.{column}{field}")
    return missed


def take() -> list[str]:
    """What was written where it should not be since the last call."""
    missed = list(found)
    found.clear()
    return missed


def report(missed: list[str]) -> str:
    places = ", ".join(sorted(set(missed)))
    return (
        f"A value encrypted with the secret key was written to {places}, "
        "where opsmender rotate-secrets and the doctor do not read it. "
        "List it in ENCRYPTED_COLUMNS (backend/auth/stored_secrets.py): a "
        "column holding one token, or a JSON column of sealed (enc:) "
        "top-level values."
    )


@event.listens_for(Engine, "before_cursor_execute")
def _watch(conn, cursor, statement, parameters, context, executemany):
    compiled = getattr(context, "compiled", None)
    if compiled is None or not (context.isinsert or context.isupdate):
        return
    table = compiled.statement.table
    for params in context.compiled_parameters:
        for key, value in params.items():
            if not isinstance(value, str | dict | list):
                continue
            column = table.c.get(key)
            if column is None:
                column = table.c.get(_MULTI_ROW.sub("", key))
            name = column.name if column is not None else key
            found.extend(check(table.name, name, value))
