"""Every encrypted value a test writes must be one the key rotation reads
(M1-206).

``ENCRYPTED_COLUMNS`` in ``backend/auth/stored_secrets.py`` is the one list
of stored encrypted values: ``opsmender rotate-secrets`` rewrites what it
lists and the doctor reads the same list. A value encrypted with the secret
key and written anywhere else would be skipped by both, silently.

So every INSERT and UPDATE the suite sends through SQLAlchemy statements
(ORM or Core) is watched, whatever writes it: a route, a repository, a
startup step, a fixture. ``tests/conftest.py`` registers the listener
before any fixture runs and fails the test whose setup, call or teardown
(with the wider fixtures set up or torn down there) made the write. Each
value bound to a column is read as given and, when that finds nothing and
the column's type is one an application defines (``TypeDecorator``,
``UserDefinedType``), as that type binds it, so a type that encrypts on
the way in is seen; bytes are read as ASCII. A Fernet token found in it,
with or without the ``enc:`` prefix, at any depth of a JSON value, as a
JSON key or inside a longer text, must sit where the rotation reads it:

- the whole value of a listed column (``EncryptedColumn.column``);
- the whole value of a top-level field of a listed JSON column whose
  values are sealed (``sealed=True``), as ``enc:<token>``;
- anything in a listed column of values stored as entered (``legacy``),
  which the rotation encrypts as it finds it.

Anywhere else the test fails, naming the table, column and field, never
the value. The token is recognised by its form (it starts ``gAAAA`` and
decodes to 57 plus a multiple of 16 bytes), not by a key, so a value under
any key is seen.

Not seen: SQL text (``text()``, driver SQL); a value copied by the database
(``UPDATE ... SET a = b``, ``INSERT ... FROM SELECT``) or built inside an
SQL expression or function; a token stored without its padding, in the
standard base64 alphabet, encoded again (base64, hex) or wrapped over
lines; and a value no test writes. A parameter that is only compared (in
a WHERE clause) is not a write and is not checked.
"""

from __future__ import annotations

import base64
import binascii
import re
import weakref

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.sql.elements import BindParameter, ClauseElement
from sqlalchemy.types import TypeDecorator, UserDefinedType

_CUSTOM = (TypeDecorator, UserDefinedType)

# As ``backend.bots.connectors.credentials.ENCRYPTED_PREFIX``; not imported,
# so registering the listener imports no application code.
SEALED_PREFIX = "enc:"
# The start of a Fernet token: version byte 0x80, then a timestamp whose
# first bytes are zero for centuries, so it starts "gAAAA".
_TOKEN = re.compile(r"(?:enc:)?gAAAA[A-Za-z0-9_-]{90,}={0,2}")
# Columns of a multi-row INSERT are bound as ``name_m0``, ``name_m1``, ...
_MULTI_ROW = re.compile(r"_m\d+$")
# A dict key that holds a token: the rotation never reads one.
AS_KEY = "(as a key)"


class UnlistedEncryptedValue(AssertionError):
    """Raised at a test's teardown; its report stays failed (conftest)."""


# What was written where it should not be, since the last ``take()``.
found: list[str] = []


def _is_token(text: str) -> bool:
    try:
        raw = base64.b64decode(text, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return False
    return raw[:1] == b"\x80" and len(raw) >= 73 and (len(raw) - 57) % 16 == 0


def _starts_with_token(text: str) -> bool:
    """Whether *text* starts with a token followed by more characters: a
    token without padding runs on into what follows it."""
    size = 73
    while (length := -(-size // 3) * 4) < len(text):
        if _is_token(text[:length]):
            return True
        size += 16
    return False


def _tokens(value: object, path: tuple = ()):
    """``(path, whole, sealed)`` for each Fernet token in *value*: where it
    is, whether it is the whole text there, and whether it has the
    ``enc:`` prefix."""
    if isinstance(value, bytes | bytearray | memoryview):
        value = bytes(value).decode("latin-1")
    if isinstance(value, str):
        if len(value) < 100:
            return
        for match in _TOKEN.finditer(value):
            text = match.group()
            sealed = text.startswith(SEALED_PREFIX)
            body = text[len(SEALED_PREFIX) :] if sealed else text
            if _is_token(body):
                yield path, text == value, sealed
            elif _starts_with_token(body):
                yield path, False, sealed
    elif isinstance(value, dict):
        for key, item in value.items():
            if next(_tokens(key), None) is not None:
                # Named by where it is, never by the key, which holds it.
                yield (*path, AS_KEY), False, False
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
            field = "".join(
                f" {step}" if step == AS_KEY else f"[{step!r}]" for step in path
            )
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
        "List it in ENCRYPTED_COLUMNS (backend/auth/stored_secrets.py), as "
        "a column holding one token or a JSON column of sealed (enc:) "
        "top-level values, and add it to COLUMNS, with a writer and a "
        "reader, in tests/test_rotate_secrets.py."
    )


_targets_of: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _targets(compiled) -> dict[str, list[str]]:
    """The columns each bound parameter of an INSERT or UPDATE writes, by
    parameter name. A value given for several columns is checked against
    each, so a listed column never hides an unlisted one. A parameter that
    is only compared is left out."""
    if compiled in _targets_of:
        return _targets_of[compiled]
    statement = compiled.statement
    table = statement.table
    # Values given to ``values()``, ``ordered_values()`` and an upsert's
    # ``set_``.
    given = [
        *(getattr(statement, "_values", None) or {}).items(),
        *(getattr(statement, "_ordered_values", None) or ()),
        *getattr(
            getattr(statement, "_post_values_clause", None),
            "update_values_to_set",
            (),
        ),
    ]
    targets: dict[str, list[str]] = {}
    for name, bind in compiled.binds.items():
        if bind._is_crud:
            column = table.c.get(name)
            if column is None:
                column = table.c.get(_MULTI_ROW.sub("", name))
            targets[name] = [name if column is None else column.name]
            continue
        for key, value in given:
            if isinstance(value, BindParameter):
                mine = value.key == bind.key
            else:
                # A plain value (not an SQL expression) is bound as it is.
                mine = value is bind.value and not isinstance(value, ClauseElement)
            if mine:
                column = key if hasattr(key, "name") else table.c.get(key)
                targets.setdefault(name, []).append(
                    str(key) if column is None else column.name
                )
    _targets_of[compiled] = targets
    return targets


def _bound(processor, value):
    try:
        return processor(value)
    except Exception:  # noqa: BLE001  the driver reports a value it refuses
        return None


@event.listens_for(Engine, "before_cursor_execute")
def _watch(conn, cursor, statement, parameters, context, executemany):
    compiled = getattr(context, "compiled", None)
    if compiled is None or not (context.isinsert or context.isupdate):
        return
    table = compiled.statement.table.name
    targets = _targets(compiled)
    processors = compiled._bind_processors
    for params in context.compiled_parameters:
        for name, value in params.items():
            columns = targets.get(name)
            if not columns or value is None:
                continue
            if next(_tokens(value), None) is None:
                # As the column's type binds it, when the type is one an
                # application defines: SQLAlchemy's own never encrypt.
                kind = compiled.binds[name].type
                if name not in processors or not isinstance(kind, _CUSTOM):
                    continue
                value = _bound(processors[name], value)
            for column in columns:
                found.extend(check(table, column, value))
