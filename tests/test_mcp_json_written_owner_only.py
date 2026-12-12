"""M1-245: mcp.json holds MCP servers' environment values in plain text,
so every writer of it (the app's export after a save, `opsmender mcp
export`) writes a temporary file beside it, created readable by its owner
only, flushes it to disk and renames it over the file.

Before, the file was written in place: its mode came from the umask (0o644
under the usual 0o022), an existing file kept its mode, and a write that
failed midway (a full disk) left a truncated file that the next start's
reconcile read. A symlink is still followed, as before: the file it points
to is replaced and the link kept. Where no temporary file can replace the
file (a file mounted on its own, a writable file in a folder this process
may not write), that file is written in place, as before, made owner-only
first, and the log says so.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import tempfile

import pytest

from backend.mcp import mcp_json
from tests import test_mcp_server_secrets_at_rest as at_rest
from tests.test_mcp_json_export_unreadable import (
    KUBE,
    URL,
    _cli,
    _create,
    _mirror,
    _plant,
)
from tests.test_mcp_server_secrets_at_rest import _run

# M1-205's fixtures: its key (autouse), its SQLite database and its app.
key = at_rest.key
db_url = at_rest.db_url
app = at_rest.app
client = at_rest.client
world = at_rest.world

posix_modes = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
OLD = '{"mcpServers": {"old": {"type": "stdio", "command": "fake-old"}}}\n'


@pytest.fixture
def umask_022():
    earlier = os.umask(0o022)
    yield
    os.umask(earlier)


@pytest.fixture
def writes(monkeypatch) -> list:
    """Each path the helper writes, the helper still writing it."""
    calls = []
    # Looked up leniently so that, without the helper, the test fails on
    # what it asserts rather than in this fixture.
    helper = getattr(mcp_json, "_write_owner_only", None)

    def spy(path, text):
        calls.append(path)
        helper(path, text)

    monkeypatch.setattr(mcp_json, "_write_owner_only", spy, raising=False)
    return calls


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def _refuse(patched, step: str, code: int) -> None:
    """Make the writer's ``step`` (an ``os`` function, or ``mkstemp``)
    fail with ``code``."""

    def fail(*args, **kwargs):
        raise OSError(code, os.strerror(code))

    patched.setattr(tempfile if step == "mkstemp" else os, step, fail)


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


@posix_modes
async def test_a_save_writes_the_file_owner_only(world, tmp_path, umask_022, writes):
    path = tmp_path / "mirror" / "mcp.json"
    _mirror(world, path)
    await _create(world, "fine", transport="http", url=URL)

    assert _mode(path) == 0o600
    assert writes == [path]
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "mcpServers": {"fine": {"type": "http", "url": URL}}
    }
    assert os.listdir(path.parent) == ["mcp.json"]


@posix_modes
@pytest.mark.parametrize("mode", [0o644, 0o640], ids=["0644", "0640"])
async def test_a_file_others_could_read_becomes_owner_only(
    world, tmp_path, umask_022, mode
):
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    path.write_text(OLD, encoding="utf-8")
    path.chmod(mode)
    _mirror(world, path)
    await _create(world, "fine", transport="http", url=URL)

    assert _mode(path) == 0o600
    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]


@posix_modes
def test_the_command_writes_the_file_owner_only(
    db_url, tmp_path, capsys, umask_022, writes
):
    _run(db_url, lambda factory: _plant(factory, [KUBE]))
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    path.write_text(OLD, encoding="utf-8")
    path.chmod(0o644)

    code, out = _cli(db_url, tmp_path, capsys, "mcp", "export", "--path", str(path))

    assert code == 0, out
    assert _mode(path) == 0o600
    assert writes == [path]
    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "kube"
    ]
    assert os.listdir(path.parent) == ["mcp.json"]


@pytest.mark.parametrize("step", ["fsync", "replace"])
async def test_a_write_that_fails_midway_leaves_the_file_as_it_was(
    world, tmp_path, monkeypatch, caplog, step
):
    """The disk fills while the new content is flushed, or the rename fails:
    the earlier file is left byte for byte and the temporary one removed."""
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    path.write_bytes(OLD.encode())
    _mirror(world, path)

    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        _refuse(patched, step, errno.ENOSPC)
        await _create(world, "fine", transport="http", url=URL)

    assert path.read_bytes() == OLD.encode()
    assert os.listdir(path.parent) == ["mcp.json"]
    (message,) = _warnings(caplog)
    assert message.startswith(f"mcp_json: export failed ({path}): [Errno 28]")


# ---------------------------------------------------------------------------
# Where no temporary file can replace the file: a file mounted on its own
# into a container (the rename fails with EBUSY), a writable file in a folder
# this process may not write. That file is written in place, as before, made
# owner-only first, and the log says so. Never for any other error, and
# never a file that does not exist yet.
# ---------------------------------------------------------------------------


def _existing(tmp_path):
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    path.write_bytes(OLD.encode())
    path.chmod(0o644)
    return path


def _ids(cases) -> list[str]:
    return [f"{step}-{errno.errorcode[code]}" for step, code in cases]


IN_PLACE = [
    ("replace", errno.EBUSY),
    ("replace", errno.EXDEV),
    ("replace", errno.EACCES),
    ("replace", errno.EPERM),
    ("mkstemp", errno.EACCES),
    ("mkstemp", errno.EPERM),
]
NEVER_IN_PLACE = [
    ("mkstemp", errno.EROFS),
    ("mkstemp", errno.ENOSPC),
    ("fsync", errno.EACCES),
    ("replace", errno.EIO),
    ("replace", errno.EROFS),
]


@posix_modes
@pytest.mark.parametrize(("step", "code"), IN_PLACE, ids=_ids(IN_PLACE))
async def test_a_file_no_temporary_file_can_replace_is_written_in_place(
    world, tmp_path, monkeypatch, caplog, step, code
):
    path = _existing(tmp_path)
    _mirror(world, path)
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        _refuse(patched, step, code)
        await _create(world, "fine", transport="http", url=URL)

    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]
    assert _mode(path) == 0o600
    assert os.listdir(path.parent) == ["mcp.json"]
    assert _warnings(caplog) == [
        f"mcp_json: {path} was written in place, not atomically: "
        f"[Errno {code}] {os.strerror(code)}"
    ]


@posix_modes
async def test_a_mode_that_cannot_be_set_in_place_is_logged_and_the_file_written(
    world, tmp_path, monkeypatch, caplog
):
    path = _existing(tmp_path)
    _mirror(world, path)
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        _refuse(patched, "replace", errno.EBUSY)
        _refuse(patched, "fchmod", errno.EPERM)
        await _create(world, "fine", transport="http", url=URL)

    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]
    assert _mode(path) == 0o644
    assert _warnings(caplog) == [
        f"mcp_json: {path} could not be made readable by its owner only: "
        f"[Errno {errno.EPERM}] {os.strerror(errno.EPERM)}",
        f"mcp_json: {path} was written in place, not atomically: "
        f"[Errno {errno.EBUSY}] {os.strerror(errno.EBUSY)}",
    ]


@pytest.mark.parametrize(("step", "code"), NEVER_IN_PLACE, ids=_ids(NEVER_IN_PLACE))
async def test_any_other_error_leaves_the_file_as_it_was(
    world, tmp_path, monkeypatch, caplog, step, code
):
    path = _existing(tmp_path)
    _mirror(world, path)
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        _refuse(patched, step, code)
        await _create(world, "fine", transport="http", url=URL)

    assert path.read_bytes() == OLD.encode()
    assert os.listdir(path.parent) == ["mcp.json"]
    assert _warnings(caplog) == [
        f"mcp_json: export failed ({path}): [Errno {code}] {os.strerror(code)}"
    ]


@pytest.mark.parametrize("step", ["mkstemp", "replace"])
async def test_a_file_that_does_not_exist_is_never_written_in_place(
    world, tmp_path, monkeypatch, caplog, step
):
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    _mirror(world, path)
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        _refuse(patched, step, errno.EACCES)
        await _create(world, "fine", transport="http", url=URL)

    assert os.listdir(path.parent) == []
    assert _warnings(caplog) == [
        f"mcp_json: export failed ({path}): "
        f"[Errno {errno.EACCES}] {os.strerror(errno.EACCES)}"
    ]


@posix_modes
async def test_a_symlink_is_followed_and_kept(world, tmp_path, umask_022):
    """As main wrote through it: the file it points to gets the content and
    the link stays a link."""
    real = tmp_path / "project" / ".mcp.json"
    real.parent.mkdir()
    real.write_text(OLD, encoding="utf-8")
    real.chmod(0o644)
    link = tmp_path / "mirror" / "mcp.json"
    link.parent.mkdir()
    link.symlink_to(real)
    _mirror(world, link)
    await _create(world, "fine", transport="http", url=URL)

    assert link.is_symlink() and link.resolve() == real.resolve()
    assert _mode(real) == 0o600
    assert sorted(json.loads(real.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]
    assert os.listdir(real.parent) == [".mcp.json"]
    assert os.listdir(link.parent) == ["mcp.json"]
