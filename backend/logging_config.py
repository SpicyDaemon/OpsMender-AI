"""Central logging configuration for OpsMender AI.

Log verbosity is a **process-global** concern. The effective level is sourced
in this order (later wins):

  1. ``OPSMENDER_LOG_LEVEL`` env var / ``.env`` - applied at process start.
  2. The persisted ``logging_level`` runtime-config override saved from the
     dashboard Config page - applied at startup once the DB is reachable, and
     again **live** whenever an admin saves a new value.

Before this module existed, ``OPSMENDER_LOG_LEVEL`` was read into config but
never applied to Python's logging system or uvicorn, so the level was always
effectively INFO regardless of env var, UI, or restart.

``configure_logging`` is idempotent and safe to call repeatedly.

Every server process also keeps a masked copy of its log in a rotating file
(``attach_log_file``, M1-182), so ``opsmender doctor`` can show the warnings
and errors behind a problem without access to the console output.
"""

from __future__ import annotations

import dataclasses
import logging
import logging.handlers
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# The field masker tool output goes through; reused so a quoted JSON field is
# masked the same way in the log.
from backend.agent.hygiene import (
    _LOG_PATTERNS,
    _MORE_PATTERNS,
    _NOT_A_NAME,
    _REDACTED,
    _redact_text_fields,
    redact_secrets,
)

VALID_LEVELS: frozenset[str] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)

_DEFAULT_LEVEL = "INFO"

# uvicorn installs these loggers with their own handlers + ``propagate=False``.
# Setting their level explicitly is what makes the dashboard setting govern
# HTTP access logs (the "GET /config 200 OK" lines) too - not just OpsMender's
# own loggers.
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

# The HTTP client logs every request's full URL at INFO (and more at DEBUG).
# Some outbound URLs are credentials: a Slack response_url, a Discord
# interaction follow-up, a chat bot token in the path. These loggers never go
# below WARNING, whatever the level.
_HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")


# A service's intake URL carries its secret in the path, and the access log
# prints paths (S-108). Keep the first eight characters, like the UI's hint.
_INTAKE_SECRET = re.compile(r"(/api/v1/intake/[^/?#\s\"]{0,8})[^/?#\s\"]*")

# A stream's bearer token used to travel in the URL (``?token=<JWT>``), and
# older clients or a proxy may still send it that way. The access log prints
# the request line with its query string, so blank the value of any token
# parameter before the record is formatted (F6).
_QUERY_TOKEN = re.compile(r"([?&](?:token|access_token)=)[^&\s\"']*")


def redact_intake_secrets(text: str) -> str:
    """Replace everything past a service intake token's first eight characters."""
    return _INTAKE_SECRET.sub(r"\g<1>…", text)


def redact_query_tokens(text: str) -> str:
    """Blank the value of a ``token`` or ``access_token`` query parameter."""
    return _QUERY_TOKEN.sub(r"\g<1>[redacted]", text)


def redact_access_secrets(text: str) -> str:
    """Every redaction the access log needs: intake paths and query tokens."""
    return redact_query_tokens(redact_intake_secrets(text))


class AccessSecretFilter(logging.Filter):
    """Redacts secrets from access-log records before they are formatted.

    uvicorn logs the request line through ``%s`` arguments (and a WebSocket
    handshake as ``"WebSocket %s"``), so both the message and every string
    argument are redacted.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_access_secrets(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_access_secrets(arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        return True


# The filter's earlier name, kept for callers that install or look for it.
IntakeSecretFilter = AccessSecretFilter


def normalize_level(level: str | None) -> str:
    """Return *level* upper-cased if valid, else the INFO default."""
    candidate = (level or "").strip().upper()
    return candidate if candidate in VALID_LEVELS else _DEFAULT_LEVEL


def configure_logging(level: str | None) -> str:
    """Apply *level* process-wide. Returns the normalized level applied.

    Configures the root logger (so OpsMender's own ``logging.getLogger(__name__)``
    output reaches stdout) plus uvicorn's pre-installed loggers, and keeps the
    HTTP client's loggers at WARNING or above so no outbound URL is logged.
    """
    normalized = normalize_level(level)
    numeric = getattr(logging, normalized)

    root = logging.getLogger()
    # uvicorn only installs handlers on its own loggers; without a root handler
    # OpsMender's app logs would be swallowed. Add one the first time only.
    if not root.handlers:
        logging.basicConfig(level=numeric)
    root.setLevel(numeric)

    for name in _UVICORN_LOGGERS:
        logging.getLogger(name).setLevel(numeric)
    for name in _HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(max(numeric, logging.WARNING))

    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, AccessSecretFilter) for f in access.filters):
        access.addFilter(AccessSecretFilter())

    return normalized


# ---------------------------------------------------------------------------
# The log file (M1-182)
# ---------------------------------------------------------------------------

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"  # UTC
LOG_FILE_MAX_BYTES = 5 * 1024 * 1024
LOG_FILE_BACKUPS = 2
# How much of one log file the doctor reads: a whole rotated file.
LOG_READ_BYTES = LOG_FILE_MAX_BYTES

_DEFAULT_LOG_NAME = "opsmender.log"

# SQLAlchemy prints a failed statement's bound values in its error text.
_SQL_PARAMETERS = re.compile(r"\[parameters: [^\r\n]*")
# A URL's "user:password@", up to the line's last "@": SQLAlchemy reads a
# password that holds "@", ":", "/", quotes, spaces or angle brackets, so
# nothing short of that "@" is safe to keep. A ":" before a port is not one.
_USERINFO = re.compile(
    r"\b([A-Za-z][A-Za-z0-9+.\-]*://)[^\s:/@]*:(?!\d+(?:[/?#\s]|$))[^\n]*@"
)
# Every URL keeps its scheme and host only: this drops a webhook or bot
# token in the path and a signed query.
_URL = re.compile(r"\b([A-Za-z][A-Za-z0-9+.\-]*)://([^\s\"'<>]+)")
# A value after a name that ends like a secret's: a password, secret, token,
# API, access or private key, authorization or cookie, any prefix and any
# length (client_secret=..., PGPASSWORD=..., 'X-Vault-Token': '...').
_SECRET_NAME = (
    r"[\w.-]*?(?:pass(?:word|wd)|pwd|secret|token|"
    r"(?:api|access|private|secret)[_-]?key|authorization|cookie)"
)
_KEY_VALUE = re.compile(
    rf"(?<![\w.-])({_SECRET_NAME})([\"']?[ \t]*[:=][ \t]*)(?!\[redacted)"
    r"(\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'"
    r"|(?:(?:bearer|basic|token|digest)[ \t]+)?[^\s\"',;&)\]}]+)",
    re.I,
)
# An unquoted authorization or cookie header value runs to the end of its
# line (a scheme and its credentials, or several cookies).
_HEADER_LINE = re.compile(
    r"(?<![\w.-])((?:proxy-)?authorization|(?:set-)?cookie)"
    r"([ \t]*[:=][ \t]*)(?![\"'\[])[^\r\n]+",
    re.I,
)
# A bearer token of any length that has a digit (not "the bearer token"),
# and a Slack app-level token.
_BEARER = re.compile(r"\b(bearer)[ \t]+(?=\S*\d)(?!\[)[A-Za-z0-9._~+/=-]+", re.I)
_APP_TOKEN = re.compile(r"\bxapp-[A-Za-z0-9-]{10,}")
# A quoted value runs to the next quote on its line, so one not closed
# before the next field's opening quote (DB_PASSWORD="a b API_TOKEN="...")
# takes that field's name, and its value is left right after the mask's
# closing quote: it is masked to its own closing quote or the end of the
# line, when no other quote comes first (M1-248). Not after a mask, so a
# value masked this way is not taken as another, and not one that starts
# with ":", which makes the quoted value a field's name ("...": "...").
_RAN_ON = re.compile(
    rf"(?<!{re.escape(_REDACTED)})([\"']){re.escape(_REDACTED)}\1"
    r"(?=[^\s\"',;&)\]}\[:])(?>[^\"'\\\x00-\x1f]+)(?=\1|[\r\n]|\Z)" + _NOT_A_NAME
)


def _cut_url(match: re.Match[str]) -> str:
    rest = match[2].rsplit("@", 1)[-1]
    host = re.split(r"[/?#]", rest, maxsplit=1)[0]
    return f"{match[1]}://{host}" + ("/..." if len(rest) > len(host) else "")


def _mask_value(match: re.Match[str]) -> str:
    value = match[3]
    quote = value[0] if value[0] in "\"'" else ""
    return f"{match[1]}{match[2]}{quote}{_REDACTED}{quote}"


def redact_log_text(text: str) -> str:
    """Mask what looks like a credential in log text, best-effort.

    SQL parameters; a URL's user and password, and everything past its
    host; the access log's intake and query tokens; quoted JSON fields
    with a secret's name (``hygiene``'s field masker) and the token shapes
    it knows; authorization and cookie header values; any value after a
    name that ends like a secret's; bearer and Slack app-level tokens;
    then the forms tool text masks after its own patterns, and the value
    a quoted value ran on to.
    """
    text = _SQL_PARAMETERS.sub("[parameters: masked]", text)
    # No space in the marker: the URL cut below reads up to a space.
    text = _USERINFO.sub(r"\1[masked]@", text)
    text = _URL.sub(_cut_url, text)
    text = redact_access_secrets(text)
    text = _redact_text_fields(text, _LOG_PATTERNS)[0]
    text = _HEADER_LINE.sub(rf"\1\2{_REDACTED}", text)
    text = _KEY_VALUE.sub(_mask_value, text)
    text = _BEARER.sub(rf"\1 {_REDACTED}", text)
    text = _APP_TOKEN.sub(_REDACTED, text)
    # Last, so each only adds a mask: the forms tool text masks after its
    # own rules, then the value a quoted value ran on to.
    text = redact_secrets(text, _MORE_PATTERNS)[0]
    return _RAN_ON.sub(rf"\1{_REDACTED}\1{_REDACTED}", text)


def log_file_path(
    setting: str | None,
    audit_output: str,
    mode: str = "monolith",
    role: str = "all",
) -> Path | None:
    """Where this process keeps its log: ``OPSMENDER_LOG_FILE`` as given,
    ``None`` when it is ``off``, else ``opsmender.log`` beside the audit log
    (``opsmender-<role>.log`` for a distributed role, so roles that share the
    directory never write or rotate one file)."""
    value = (setting or "").strip()
    if value.lower() == "off":
        return None
    if value:
        return Path(value)
    name = f"opsmender-{role}.log" if mode == "distributed" else _DEFAULT_LOG_NAME
    return Path(audit_output).parent / name


def _owner_only(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


# Every control character but tab and line feed.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class _MaskingFormatter(logging.Formatter):
    """UTC timestamps; the message and traceback masked (not the time,
    level and logger name before them, which the code sets), with control
    characters written as escapes. Every line after the first is indented,
    so no line of a message can pass for a record of its own."""

    converter = time.gmtime

    def format(self, record: logging.LogRecord) -> str:
        text = _CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", super().format(record))
        head, sep, rest = text.partition(": ")
        return (head + sep + redact_log_text(rest)).replace("\n", "\n  ")


def _not_access(record: logging.LogRecord) -> bool:
    # Health probes would fill the file, and the lines carry client addresses.
    return not record.name.startswith("uvicorn.access")


class _LogFileHandler(logging.handlers.RotatingFileHandler):
    """Creates the file owner-only, and after a failed write (an OSError:
    disk full, permissions, a rotation that cannot rename) says so once on
    stderr and stops writing, instead of a "Logging error" traceback for
    every record. Any other error (a record whose message cannot be
    formatted) is reported as logging reports it, and the file stays on."""

    failed = False

    def _open(self):
        return self._builtin_open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_owner_only,
        )

    def emit(self, record: logging.LogRecord) -> None:
        if not self.failed:
            super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:
        exc = sys.exc_info()[1]
        if not isinstance(exc, OSError):
            super().handleError(record)
            return
        if self.failed:
            return
        self.failed = True
        sys.stderr.write(
            f"OpsMender: writing the log file {self.baseFilename} failed "
            f"({type(exc).__name__}: {exc}); the log stays on the console only.\n"
        )


# Paths this process could not open: not tried, nor warned about, again.
_UNOPENED: set[str] = set()


def _attached_file_handler() -> _LogFileHandler | None:
    for handler in logging.getLogger().handlers:
        if isinstance(handler, _LogFileHandler):
            return handler
    return None


def _follow_uvicorn(handler: _LogFileHandler) -> None:
    """uvicorn's logging setup stops its loggers propagating to root; the
    handler is on ``uvicorn`` then, and only then, or its records would be
    written twice."""
    uvicorn = logging.getLogger("uvicorn")
    attached = handler in uvicorn.handlers
    if uvicorn.propagate and attached:
        uvicorn.removeHandler(handler)
    elif not uvicorn.propagate and not attached:
        uvicorn.addHandler(handler)


def attach_log_file(path: Path | None) -> Path | None:
    """Keep a masked copy of the log in *path*, or none for ``None``.

    The handler goes on root and, once uvicorn has stopped its loggers
    propagating, on ``uvicorn`` too, so startup failures and unhandled errors
    are in the file; access lines never are. It has no level of its own, so
    it follows ``configure_logging``. Call it after ``configure_logging``:
    on a handler-less root that adds the console handler, and again once
    uvicorn has set up its logging (the lifespan does), for an app built
    before that. Another call with the same path only follows uvicorn's
    setup; another path replaces the file. When the file cannot be opened,
    or a write to it failed, the log stays on the console until the process
    restarts, with one warning. A directory it creates is owner-only.
    Returns the path written, or ``None``.
    """
    current = _attached_file_handler()
    target = None if path is None else os.path.abspath(path)
    if current is not None and current.baseFilename == target:
        # A file that failed to write stays off until the process restarts.
        if current.failed:
            return None
        _follow_uvicorn(current)
        return path
    if current is not None:
        logging.getLogger().removeHandler(current)
        logging.getLogger("uvicorn").removeHandler(current)
        current.close()
    if path is None or target in _UNOPENED:
        return None

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handler = _LogFileHandler(
            path,
            maxBytes=LOG_FILE_MAX_BYTES,
            backupCount=LOG_FILE_BACKUPS,
            encoding="utf-8",
            errors="backslashreplace",
        )
    except OSError as exc:
        _UNOPENED.add(target)
        logging.getLogger(__name__).warning(
            "Not keeping a log file at %s (%s: %s); the log stays on the console.",
            path.absolute(),
            type(exc).__name__,
            exc,
        )
        return None
    handler.setFormatter(_MaskingFormatter(LOG_FORMAT, LOG_DATE_FORMAT))
    handler.addFilter(_not_access)
    logging.getLogger().addHandler(handler)
    _follow_uvicorn(handler)
    return path


@dataclasses.dataclass
class LogEntry:
    """One record of a log file: its first line parsed, then every line."""

    time: datetime
    level: str
    name: str
    message: str
    lines: list[str]


_RECORD_START = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) "
    r"(DEBUG|INFO|WARNING|ERROR|CRITICAL) (\S+?): (.*)$"
)


def _read_lines(path: Path, max_bytes: int) -> list[str]:
    """The complete lines in the last *max_bytes* of *path*."""
    with open(path, "rb") as handle:
        start = max(0, handle.seek(0, os.SEEK_END) - max_bytes)
        handle.seek(max(0, start - 1))
        data = handle.read()
    if start:
        # Drop the line the read started inside (none when the byte before
        # the window ends a line).
        data = data[data.find(b"\n") + 1 :] if b"\n" in data else b""
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def tail_lines(path: Path, count: int, max_bytes: int | None = None) -> list[str]:
    """Up to the last *count* lines of *path* (of its last *max_bytes*,
    ``LOG_READ_BYTES`` by default)."""
    if count <= 0:
        return []
    return _read_lines(path, max_bytes or LOG_READ_BYTES)[-count:]


def read_log_records(path: Path, max_bytes: int | None = None) -> list[LogEntry]:
    """The records in the last *max_bytes* (``LOG_READ_BYTES`` by default)
    of a log file this module wrote.

    A line that does not start a record (a traceback, a multi-line message)
    belongs to the record before it; lines before the first record are
    dropped."""
    entries: list[LogEntry] = []
    for line in _read_lines(path, max_bytes or LOG_READ_BYTES):
        match = _RECORD_START.match(line)
        when = None
        if match:
            try:
                when = datetime.strptime(match[1], LOG_DATE_FORMAT).replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                when = None
        if when is not None:
            entries.append(LogEntry(when, match[2], match[3], match[4], [line]))
        elif entries and line.strip():
            entries[-1].lines.append(line)
    return entries
