"""`mcp.json` file mirror - Sprint 42 Step 6.

Two-way sync between the org's ``mcp_servers`` rows and a
Claude-Code-compatible JSON file (default ``~/.opsmender/mcp.json``).

Schema (matches Claude Code's project-scope ``.mcp.json`` byte-for-byte
so the same file works in both tools):

.. code-block:: json

    {
      "mcpServers": {
        "<name>": {
          "type": "stdio" | "http" | "sse",
          "command": "...",  "args": [...],  "env": {...},
          "url": "...",       "headers": {...},
          "opsmender": {
            "is_active": true
          }
        }
      }
    }

Secret-handling rules:

* OAuth tokens live in ``mcp_server_oauth_tokens`` (encrypted via
  Fernet) and **never** land in this file.
* The static bearer ``token`` column is also not written to disk by
  default - operators who want a static bearer should keep it in DB
  via the UI. (Pre-existing tokens in DB are preserved across a
  reconcile because the file simply omits them.)

Conflict semantics:

* **DB→file**: ``export_org`` overwrites the file with the current DB
  state for the org (UI mutations win). A server whose stored environment
  values this server's secret key cannot open keeps its entry from the file
  as it is, or is left out when the file has none, and is named in a
  warning (M1-223).
* **File→DB on startup**: ``reconcile_on_startup`` reads the file and
  for each server-by-name applies create-or-update. **Servers present
  only in the DB are not deleted** (additive reconciliation). Use
  ``opsmender mcp reload --prune`` (Step 7) when a destructive sync is
  intended.
* A stored token or environment values this server's secret key cannot
  open (M1-211) are replaced when the file sets them, and that is logged
  and reported; when the file does not set them, the server is left
  unchanged and reported as an error. The other servers are applied.
  ``prune`` never deletes such a server; it is reported as an error.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import stat
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.db.models import MCPServer, UnreadableMCPSecret
from backend.db.repos import MCPServerRepo

logger = logging.getLogger(__name__)

# The repo keyword that carries each value MCPServer.unreadable_values names.
_KWARG = {"token": "token", "environment values": "env_vars"}


def default_path() -> Path:
    """Resolve the mirror path from ``OPSMENDER_MCP_CONFIG_PATH``.

    Falls back to ``~/.opsmender/mcp.json``.
    """
    override = os.environ.get("OPSMENDER_MCP_CONFIG_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".opsmender" / "mcp.json"


def sync_enabled() -> bool:
    """``OPSMENDER_MCP_JSON_SYNC`` env flag (default off).

    Conservative default - multi-tenant deployments must opt in. The
    single-tenant binary path that the locked decisions reference will
    set this to ``true`` in its bundled environment.
    """
    raw = os.environ.get("OPSMENDER_MCP_JSON_SYNC", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def sync_org_id() -> uuid.UUID | None:
    """Optional pinned org UUID from ``OPSMENDER_MCP_JSON_ORG_ID``.

    When unset the syncer mirrors every org's servers serially during
    reconciliation, but route-driven writes mirror only the active org.
    """
    raw = os.environ.get("OPSMENDER_MCP_JSON_ORG_ID", "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        logger.warning(
            "mcp_json: OPSMENDER_MCP_JSON_ORG_ID=%r is not a valid UUID; ignoring",
            raw,
        )
        return None


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def server_to_entry(server: MCPServer) -> dict[str, Any]:
    """Serialize one ``MCPServer`` row into the per-server dict shape."""
    entry: dict[str, Any] = {"type": server.transport}
    if server.transport == "stdio":
        if server.command is not None:
            entry["command"] = server.command
        if server.args:
            entry["args"] = list(server.args)
        if server.env_vars:
            entry["env"] = dict(server.env_vars)
    else:
        if server.url is not None:
            entry["url"] = server.url
        # env_vars on http transport may carry static request headers via
        # OPSMENDER_MCP_HEADER_* - round-trip them under "env" to keep the
        # shape regular. (Claude Code uses "headers"; we accept both on
        # read for compatibility.)
        if server.env_vars:
            entry["env"] = dict(server.env_vars)
    extension: dict[str, Any] = {}
    if not server.is_active:
        extension["is_active"] = False
    if server.inherit_env:
        extension["inherit_env"] = True
    if extension:
        entry["opsmender"] = extension
    return entry


def entry_to_kwargs(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    """Convert one mcp.json per-server dict to ``MCPServerRepo`` kwargs.

    Tolerates both ``type`` (Claude Code) and ``transport`` (OpsMender).
    HTTP servers may carry a bearer token via either an explicit
    ``headers.Authorization: Bearer <X>`` value or the OpsMender
    ``opsmender.token`` extension; both are extracted into the ``token``
    kwarg so callers can persist them to the DB column.
    """
    transport = entry.get("type") or entry.get("transport") or "stdio"
    opsmender_ext = entry.get("opsmender") or {}

    kwargs: dict[str, Any] = {
        "name": name,
        "transport": transport,
        "command": entry.get("command"),
        "args": list(entry["args"]) if entry.get("args") else None,
        "url": entry.get("url"),
        "env_vars": None,
        "token": None,
        "is_active": bool(opsmender_ext.get("is_active", True)),
        "inherit_env": bool(opsmender_ext.get("inherit_env", False)),
    }

    env = entry.get("env")
    if isinstance(env, dict) and env:
        kwargs["env_vars"] = dict(env)

    headers = entry.get("headers")
    if isinstance(headers, dict):
        auth = headers.get("Authorization") or headers.get("authorization")
        if isinstance(auth, str) and auth.lower().startswith("bearer "):
            kwargs["token"] = auth.split(" ", 1)[1].strip() or None

    # Explicit OpsMender extension wins over header-derived token.
    if isinstance(opsmender_ext.get("token"), str):
        kwargs["token"] = opsmender_ext["token"]

    return kwargs


# ---------------------------------------------------------------------------
# File IO
# ---------------------------------------------------------------------------


def read_from_disk(path: Path) -> dict[str, dict[str, Any]]:
    """Return ``{server_name: entry_dict}`` or ``{}`` when file missing.

    Raises ``ValueError`` on malformed JSON or non-dict ``mcpServers``.
    """
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"mcp.json at {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"mcp.json at {path} must be a JSON object")
    servers = raw.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(
            f"mcp.json 'mcpServers' must be an object, got {type(servers).__name__}"
        )
    out: dict[str, dict[str, Any]] = {}
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            raise ValueError(f"mcp.json server '{name}' must be a JSON object")
        out[name] = entry
    return out


def write_to_disk(path: Path, servers: Iterable[MCPServer]) -> None:
    """Serialize ``servers`` to ``path``, creating parent dirs as needed."""
    _write_entries(path, {srv.name: server_to_entry(srv) for srv in servers})


def _write_entries(path: Path, entries: dict[str, Any]) -> None:
    payload: dict[str, Any] = {"mcpServers": entries}
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_owner_only(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


# The errors that say a temporary file cannot be created beside an existing
# file (a folder this process may not write) or renamed over it (also EBUSY,
# a file mounted on its own, and EXDEV): that file is then written in place.
# Any other error (a full disk, a read-only file system) is raised.
_NOT_CREATED = {errno.EACCES, errno.EPERM}
_NOT_RENAMED_OVER = _NOT_CREATED | {errno.EBUSY, errno.EXDEV}


def _write_owner_only(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` (M1-245). The file holds environment
    values in plain text, so the text goes to a temporary file beside it,
    created readable by its owner only, flushed to disk and renamed over
    it: a file others could read becomes owner-only, a write that fails (a
    full disk) leaves the earlier file as it was and removes the temporary
    one, and a crash before the rename leaves the earlier file too. A
    symlink is followed, as an in-place write did: the file it points to
    is replaced and the link kept. Without POSIX modes the file gets the
    mode the platform gives.

    When the temporary file cannot be created or renamed over an existing
    file for one of the reasons above (a file mounted on its own into a
    container, a writable file in a folder this process may not write),
    that file is written in place instead (``_write_in_place``). A path
    that is there but does not name a regular file in a folder (a pipe, a
    device, ``/dev/stdout`` sent to one) is written to as before, never
    replaced (``_write_plain``)."""
    target = Path(os.path.realpath(path))
    try:
        opened = os.stat(path)
    except FileNotFoundError:
        opened = None
    if opened is not None and not _regular_at(opened, target):
        _write_plain(path, text)
        return
    try:
        fd, temporary = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
    except OSError as exc:
        if exc.errno == errno.ENOENT and _still(path, opened):
            # A folder that holds no new files, such as macOS's /dev/fd for
            # /dev/stdout sent to a file: written to as before.
            _write_plain(path, text)
            return
        if exc.errno not in _NOT_CREATED or opened is None:
            raise
        _write_in_place(path, target, text, exc)
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.replace(temporary, target)
            return
        except OSError as exc:
            if exc.errno not in _NOT_RENAMED_OVER or opened is None:
                raise
            refused = exc
    except BaseException:
        _remove(temporary)
        raise
    _remove(temporary)
    _write_in_place(path, target, text, refused)


def _regular_at(opened: os.stat_result, target: Path) -> bool:
    """Whether the path opens a regular file and ``target``, the path
    resolved, names one; not so for a pipe or a device, nor for a
    descriptor (``/dev/stdout``) whose file has no name there. Inode
    numbers are not compared: not every file system keeps them stable."""
    if not stat.S_ISREG(opened.st_mode):
        return False
    try:
        return stat.S_ISREG(os.lstat(target).st_mode)
    except OSError:
        return False


def _still(path: Path, opened: os.stat_result | None) -> bool:
    """Whether ``path`` still opens the file it opened when it was checked."""
    try:
        return opened is not None and os.path.samestat(os.stat(path), opened)
    except OSError:
        return False


def _write_plain(path: Path, text: str) -> None:
    """Write to what is at ``path``, opened as it is, as the mirror always
    did, but never create a file: a path gone since it was checked raises,
    and nothing else changes."""
    fd = os.open(path, os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(text)


def _write_in_place(path: Path, target: Path, text: str, reason: OSError) -> None:
    """Write the existing ``target`` itself, made readable by its owner only
    first where the platform can (a failure to is logged, not raised), and
    log that it was written in place, with ``reason``. Not atomic: a write
    that fails midway leaves it truncated, as an in-place write did. When
    what is opened at ``target`` is no longer a regular file, ``reason``
    is raised and nothing is written."""
    # O_NOFOLLOW, O_NONBLOCK (POSIX): a symlink put at the resolved path
    # since is not followed and a pipe not waited on; neither changes how a
    # regular file is written. O_BINARY (Windows): newlines are translated
    # once, by the text layer, as in the temporary file mkstemp opens.
    flags = os.O_WRONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY"):
        flags |= getattr(os, name, 0)
    fd = os.open(target, flags)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise reason
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError as exc:
                logger.warning(
                    "mcp_json: %s could not be made readable by its owner only: %s",
                    path,
                    exc,
                )
        os.ftruncate(fd, 0)
        file.write(text)
        file.flush()
        os.fsync(fd)
    logger.warning(
        "mcp_json: %s was written in place, not atomically: %s", path, reason
    )


def _remove(name: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(name)


# ---------------------------------------------------------------------------
# Syncer
# ---------------------------------------------------------------------------


@dataclass
class ReconcileResult:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    db_only: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # Updated servers whose stored token or environment values this server's
    # key could not open, replaced by the file's (M1-211).
    replaced_unreadable: list[str] = field(default_factory=list)


@dataclass
class ExportResult:
    written: bool = False
    # A message naming each server whose stored environment values this
    # server's key cannot open, and what the export did with it (M1-223).
    unreadable: list[str] = field(default_factory=list)


class MCPJSONSyncer:
    """Lifespan-managed sync helper.

    Routes call ``export_org`` after a successful CRUD commit so the
    file stays in lock-step with DB writes. Startup calls
    ``reconcile_on_startup`` once per known org so file edits made
    while the service was down are applied (file wins on conflict;
    additive - DB-only entries are reported but never deleted).
    """

    def __init__(
        self,
        factory: async_sessionmaker | None,
        *,
        path: Path | None = None,
        enabled: bool | None = None,
        pinned_org_id: uuid.UUID | None = None,
    ) -> None:
        self._factory = factory
        self._path = path or default_path()
        self._enabled = sync_enabled() if enabled is None else enabled
        self._pinned_org_id = (
            pinned_org_id if pinned_org_id is not None else sync_org_id()
        )

    @property
    def enabled(self) -> bool:
        return self._enabled and self._factory is not None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def pinned_org_id(self) -> uuid.UUID | None:
        return self._pinned_org_id

    async def export_org(
        self, org_id: uuid.UUID, *, keep_all: bool = False
    ) -> ExportResult:
        """Write the org's current MCP servers to disk (DB→file).

        A server whose stored environment values cannot be read keeps its
        entry from the file as it is, or is left out when the file has none,
        and is named in a warning (M1-223). That entry may be the only copy
        of the values a key change made unreadable; the reconcile replaces
        them with it. Nothing is written when the file cannot be read to
        find those entries, nor, with ``keep_all`` (``opsmender mcp
        export``), when one such server has none.
        """
        result = ExportResult()
        if not self.enabled:
            return result
        if self._pinned_org_id is not None and self._pinned_org_id != org_id:
            return result
        assert self._factory is not None  # for type checker
        async with self._factory() as session:
            servers = await MCPServerRepo.list_all(session, org_id)
        entries: dict[str, Any] = {}
        unreadable: list[MCPServer] = []
        for srv in servers:
            try:
                entries[srv.name] = server_to_entry(srv)
            except UnreadableMCPSecret:
                unreadable.append(srv)
        write = True
        if unreadable:
            try:
                earlier, problem = read_from_disk(self._path), None
            except (OSError, ValueError) as exc:
                earlier, problem = {}, str(exc)
            write = problem is None and not (
                keep_all and any(srv.name not in earlier for srv in unreadable)
            )
            for srv in unreadable:
                if srv.name in earlier:
                    entries[srv.name] = earlier[srv.name]
                    what = f"Its earlier entry in {self._path} was kept."
                elif problem is not None:
                    what = f"Nothing was written: {problem}."
                else:
                    what = f"It is not in {self._path}."
                message = (
                    f"{srv.unreadable_error(srv.unreadable_values())} {what} "
                    f"{UnreadableMCPSecret.REMEDY}"
                )
                logger.warning("mcp_json: %s", message)
                result.unreadable.append(message)
        if not write:
            return result
        try:
            _write_entries(self._path, entries)
            result.written = True
            logger.info(
                "mcp_json: exported %d server(s) for org=%s to %s",
                len(entries),
                org_id,
                self._path,
            )
        except OSError as exc:
            logger.warning("mcp_json: export failed (%s): %s", self._path, exc)
        return result

    async def reconcile_on_startup(
        self,
        org_id: uuid.UUID,
        *,
        prune: bool = False,
        dry_run: bool = False,
    ) -> ReconcileResult:
        """Apply ``mcp.json`` deltas into the DB for one org.

        File wins on conflict for fields the file actually sets;
        DB-only servers are reported in ``ReconcileResult.db_only``
        and additionally deleted (and recorded in
        ``ReconcileResult.deleted``) when ``prune=True``. When
        ``dry_run=True`` the planned mutations are computed but never
        committed - used by ``opsmender mcp reload`` without
        ``--apply``.
        """
        result = ReconcileResult()
        if not self.enabled:
            return result
        if self._pinned_org_id is not None and self._pinned_org_id != org_id:
            return result
        assert self._factory is not None
        try:
            file_entries = read_from_disk(self._path)
        except ValueError as exc:
            logger.warning("mcp_json: reconcile aborted: %s", exc)
            result.errors.append(str(exc))
            return result

        async with self._factory() as session:
            existing = await MCPServerRepo.list_all(session, org_id)
            existing_by_name = {srv.name: srv for srv in existing}

            for name, entry in file_entries.items():
                try:
                    kwargs = entry_to_kwargs(name, entry)
                except (KeyError, TypeError, ValueError) as exc:
                    logger.warning("mcp_json: server %r invalid: %s", name, exc)
                    result.errors.append(f"{name}: {exc}")
                    continue
                row = existing_by_name.get(name)
                if row is None:
                    await MCPServerRepo.create(session, org_id, **kwargs)
                    result.created.append(name)
                    logger.info(
                        "mcp_json: reconcile created server=%r org=%s", name, org_id
                    )
                else:
                    # A stored value this server's key cannot open (M1-211):
                    # the file's replaces it, and that is said; one the file
                    # does not set is kept, with the whole server, and named.
                    unreadable = row.unreadable_values()
                    kept = [what for what in unreadable if kwargs[_KWARG[what]] is None]
                    if kept:
                        them = "them" if kept[-1].endswith("s") else "it"
                        message = (
                            f"{name}: {row.unreadable_error(kept)} The file "
                            f"does not set {them}, so the server was left "
                            f"unchanged. {UnreadableMCPSecret.REMEDY}"
                        )
                        logger.warning("mcp_json: %s", message)
                        result.errors.append(message)
                        continue
                    # Preserve DB-only token when file omits it.
                    if kwargs.get("token") is None:
                        kwargs["token"] = row.token
                    await MCPServerRepo.update(session, org_id, row.id, **kwargs)
                    result.updated.append(name)
                    logger.info(
                        "mcp_json: reconcile updated server=%r org=%s", name, org_id
                    )
                    if unreadable:
                        result.replaced_unreadable.append(name)
                        plural = unreadable[-1].endswith("s")
                        logger.warning(
                            "mcp_json: the stored %s of server %r could not be "
                            "read with this server's secret key and %s "
                            "replaced by the file's",
                            " and ".join(unreadable),
                            name,
                            ("would be" if dry_run else "were" if plural else "was"),
                        )

            for name, row in existing_by_name.items():
                if name in file_entries:
                    continue
                result.db_only.append(name)
                # Never pruned while its stored values cannot be read: the
                # file may lack it only for that reason (M1-223).
                unreadable = row.unreadable_values() if prune else []
                if unreadable:
                    message = (
                        f"{name}: {row.unreadable_error(unreadable)} The file "
                        "does not list it, and --prune keeps a server whose "
                        f"stored values cannot be read. {UnreadableMCPSecret.REMEDY}"
                    )
                    logger.warning("mcp_json: %s", message)
                    result.errors.append(message)
                elif prune:
                    await MCPServerRepo.delete(session, org_id, row.id)
                    result.deleted.append(name)
                    logger.info(
                        "mcp_json: reconcile deleted server=%r org=%s (--prune)",
                        name,
                        org_id,
                    )

            if dry_run:
                await session.rollback()
            else:
                await session.commit()

        if result.db_only and not prune:
            logger.info(
                "mcp_json: %d DB-only server(s) not in file (preserved): %s",
                len(result.db_only),
                ", ".join(result.db_only),
            )
        return result
