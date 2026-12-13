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
first, and the log says so. A path that does not name a regular file in a
folder (a pipe, a device, /dev/stdout) is written to as before.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import signal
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


# ---------------------------------------------------------------------------
# A path that does not name a regular file in a folder (a pipe, a device,
# /dev/stdout) is written to as before: opened and written, never replaced,
# no mode set, nothing logged. The in-place write opens only the regular
# file it checked.
# ---------------------------------------------------------------------------

TEXT = '{"mcpServers": {"new": {"type": "stdio", "command": "fake-new"}}}\n'


@posix_modes
async def test_a_pipe_is_written_to_as_before(world, tmp_path, caplog):
    path = tmp_path / "mirror" / "mcp.json"
    path.parent.mkdir()
    os.mkfifo(path)
    path.chmod(0o644)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        _mirror(world, path)
        with caplog.at_level("WARNING"):
            await _create(world, "fine", transport="http", url=URL)
        received = os.read(reader, 65536)
    finally:
        os.close(reader)

    assert sorted(json.loads(received)["mcpServers"]) == ["fine"]
    assert stat.S_ISFIFO(os.lstat(path).st_mode) and _mode(path) == 0o644
    assert os.listdir(path.parent) == ["mcp.json"]
    assert _warnings(caplog) == []


@posix_modes
@pytest.mark.parametrize("how", ["no-name", "no-new-files"])
def test_a_descriptor_is_written_to_as_before(tmp_path, monkeypatch, caplog, how):
    """As `/dev/stdout` sent to a file: on Linux it resolves to a name the
    file no longer has once unlinked; on macOS to /dev/fd, which holds no
    new files."""
    path = _existing(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        if how == "no-name":
            patched.setattr(os.path, "realpath", lambda p: str(elsewhere / "gone"))
        else:
            _refuse(patched, "mkstemp", errno.ENOENT)
        mcp_json._write_owner_only(path, TEXT)

    assert path.read_text(encoding="utf-8") == TEXT
    assert _mode(path) == 0o644
    assert os.listdir(path.parent) == ["mcp.json"]
    assert os.listdir(elsewhere) == []
    assert _warnings(caplog) == []


@posix_modes
@pytest.mark.parametrize("put", ["symlink", "pipe"])
def test_in_place_only_the_regular_file_checked_is_written(tmp_path, monkeypatch, put):
    """Something put at the resolved path after it was checked, while the
    temporary file is refused: nothing is written through it."""
    path = _existing(tmp_path)
    victim = tmp_path / "elsewhere" / "victim"
    victim.parent.mkdir()
    victim.write_bytes(b"fake-victim\n")
    victim.chmod(0o644)
    readers = []

    def swap_then_refuse(*args, **kwargs):
        path.unlink()
        if put == "symlink":
            path.symlink_to(victim)
        else:
            os.mkfifo(path)
            path.chmod(0o644)
            readers.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(tempfile, "mkstemp", swap_then_refuse)
    try:
        with pytest.raises(OSError) as raised:
            mcp_json._write_owner_only(path, TEXT)
        if put == "pipe":
            assert raised.value.errno == errno.EACCES
            assert os.read(readers[0], 65536) == b""
            assert _mode(path) == 0o644
    finally:
        for reader in readers:
            os.close(reader)

    assert victim.read_bytes() == b"fake-victim\n" and _mode(victim) == 0o644


# Two races, forced by doing the other party's step inside the writer's own
# calls. The write fails and no file is created, at the umask's mode or any.


def test_a_file_removed_after_its_check_is_not_created_again(tmp_path, monkeypatch):
    path = _existing(tmp_path)
    check, removed = os.stat, []

    def check_then_remove(name, *args, **kwargs):
        found = check(name, *args, **kwargs)
        if not removed and os.fspath(name) == os.fspath(path):
            removed.append(name)
            os.unlink(path)
        return found

    with monkeypatch.context() as patched:
        patched.setattr(os, "stat", check_then_remove)
        with pytest.raises(FileNotFoundError):
            mcp_json._write_owner_only(path, TEXT)

    assert removed and os.listdir(path.parent) == []


@posix_modes
def test_a_symlinked_folder_switched_to_one_without_the_file_gets_none(
    tmp_path, monkeypatch
):
    """As a deploy's `current -> releases/N`: switched to a new release, the
    old one removed, before the temporary file is made."""
    first, second = tmp_path / "releases" / "1", tmp_path / "releases" / "2"
    first.mkdir(parents=True)
    second.mkdir()
    (first / "mcp.json").write_bytes(OLD.encode())
    current = tmp_path / "current"
    current.symlink_to(first)
    create = tempfile.mkstemp

    def switch_then_create(*args, **kwargs):
        switched = tmp_path / "current.new"
        switched.symlink_to(second)
        os.replace(switched, current)
        shutil.rmtree(first)
        return create(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(tempfile, "mkstemp", switch_then_create)
        with pytest.raises(FileNotFoundError):
            mcp_json._write_owner_only(current / "mcp.json", TEXT)

    assert os.listdir(second) == []


# ---------------------------------------------------------------------------
# What the card asks, pinned: the temporary file holds the values only while
# it is owner-only, and so does a file written in place; a write cut short
# leaves the earlier file; a real unwritable folder and a real size limit.
# ---------------------------------------------------------------------------


def _fd_mode(fd: int) -> int:
    return stat.S_IMODE(os.fstat(fd).st_mode)


@posix_modes
async def test_the_temporary_file_is_created_owner_only(
    world, tmp_path, monkeypatch, umask_022
):
    """Created 0o600 (not created wider and narrowed later), and still so
    when its content is flushed to disk."""
    path = tmp_path / "mirror" / "mcp.json"
    modes = []
    create, flush = tempfile.mkstemp, os.fsync

    def created(*args, **kwargs):
        fd, name = create(*args, **kwargs)
        modes.append(("created", _fd_mode(fd)))
        return fd, name

    def flushed(fd):
        modes.append(("flushed", _fd_mode(fd)))
        flush(fd)

    _mirror(world, path)
    with monkeypatch.context() as patched:
        patched.setattr(tempfile, "mkstemp", created)
        patched.setattr(os, "fsync", flushed)
        await _create(world, "fine", transport="http", url=URL)

    assert modes == [("created", 0o600), ("flushed", 0o600)]
    assert _mode(path) == 0o600


@posix_modes
async def test_in_place_the_file_is_owner_only_before_its_first_byte(
    world, tmp_path, monkeypatch
):
    path = _existing(tmp_path)
    modes = []
    truncate, flush = os.ftruncate, os.fsync

    def truncated(fd, length):
        modes.append(("truncated", _fd_mode(fd)))
        truncate(fd, length)

    def flushed(fd):
        modes.append(("flushed", _fd_mode(fd)))
        flush(fd)

    _mirror(world, path)
    with monkeypatch.context() as patched:
        _refuse(patched, "replace", errno.EBUSY)
        patched.setattr(os, "ftruncate", truncated)
        patched.setattr(os, "fsync", flushed)
        await _create(world, "fine", transport="http", url=URL)

    # The temporary file is flushed first, then the file written in place.
    assert modes == [("flushed", 0o600), ("truncated", 0o600), ("flushed", 0o600)]
    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]


class _DiskFillsMidway:
    """The temporary file's text layer: half the text reaches the file, then
    the write fails as on a full disk."""

    def __init__(self, file):
        self._file = file

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._file.close()

    def write(self, text):
        self._file.write(text[: len(text) // 2])
        self._file.flush()
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


async def test_a_write_cut_short_leaves_the_file_as_it_was(
    world, tmp_path, monkeypatch, caplog
):
    path = _existing(tmp_path)
    opened = os.fdopen
    _mirror(world, path)
    with monkeypatch.context() as patched, caplog.at_level("WARNING"):
        patched.setattr(os, "fdopen", lambda *a, **k: _DiskFillsMidway(opened(*a, **k)))
        await _create(world, "fine", transport="http", url=URL)

    assert path.read_bytes() == OLD.encode()
    assert os.listdir(path.parent) == ["mcp.json"]
    assert _warnings(caplog) == [
        f"mcp_json: export failed ({path}): "
        f"[Errno {errno.ENOSPC}] {os.strerror(errno.ENOSPC)}"
    ]


@posix_modes
@pytest.mark.skipif(
    os.name != "nt" and os.geteuid() == 0, reason="root writes any folder"
)
async def test_a_writable_file_in_a_real_unwritable_folder_is_written_in_place(
    world, tmp_path, caplog
):
    path = _existing(tmp_path)
    _mirror(world, path)
    path.parent.chmod(0o555)
    try:
        with caplog.at_level("WARNING"):
            await _create(world, "fine", transport="http", url=URL)
    finally:
        path.parent.chmod(0o755)

    assert sorted(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == [
        "fine"
    ]
    assert _mode(path) == 0o600
    assert os.listdir(path.parent) == ["mcp.json"]
    (message,) = _warnings(caplog)
    assert message.startswith(
        f"mcp_json: {path} was written in place, not atomically: "
        f"[Errno {errno.EACCES}] {os.strerror(errno.EACCES)}: "
        f"'{path.parent / '.mcp.json.'}"
    )


@posix_modes
def test_a_real_write_cut_short_by_a_size_limit_leaves_the_file_as_it_was(
    tmp_path,
):
    """The process may write only 32 bytes into any file while the export
    writes (RLIMIT_FSIZE, SIGXFSZ ignored), as on a disk that fills: the
    write fails midway. Only the writer runs inside the limit."""
    resource = pytest.importorskip("resource")
    path = _existing(tmp_path)
    entries = {f"fake-{n}": {"type": "stdio", "command": "fake"} for n in range(40)}
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.getsignal(signal.SIGXFSZ)
    try:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (32, hard))
        with pytest.raises(OSError) as raised:
            mcp_json._write_entries(path, entries)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, handler)

    assert raised.value.errno == errno.EFBIG
    assert path.read_bytes() == OLD.encode()
    assert os.listdir(path.parent) == ["mcp.json"]
