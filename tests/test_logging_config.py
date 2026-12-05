"""Tests for the process-global log-level configuration.

Before ``backend/logging_config.py`` existed, ``OPSMENDER_LOG_LEVEL`` was read
into config but never applied to Python logging or uvicorn, so the level was
always effectively INFO. These tests lock in the apply behavior.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import logging_config
from backend.logging_config import (
    attach_log_file,
    configure_logging,
    log_file_path,
    normalize_level,
    read_log_records,
    redact_log_text,
    tail_lines,
)
from tests.password_shapes import PASSWORDS, database_url, fragments


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("debug", "DEBUG"),
        ("INFO", "INFO"),
        (" warning ", "WARNING"),
        ("Error", "ERROR"),
        ("critical", "CRITICAL"),
        ("", "INFO"),
        (None, "INFO"),
        ("verbose", "INFO"),  # unknown → safe default
    ],
)
def test_normalize_level(raw, expected):
    assert normalize_level(raw) == expected


def test_configure_logging_sets_root_and_uvicorn_levels():
    try:
        applied = configure_logging("CRITICAL")
        assert applied == "CRITICAL"
        assert logging.getLogger().level == logging.CRITICAL
        # The uvicorn access logger is what emits the "GET / 200 OK" lines;
        # the setting must govern it too, not just OpsMender's own loggers.
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            assert logging.getLogger(name).level == logging.CRITICAL
    finally:
        # Restore a sane default so other tests aren't silenced.
        configure_logging("INFO")


def test_http_client_loggers_stay_at_warning_or_above():
    # httpx logs every request's full URL at INFO. Some are credentials (a
    # Slack response_url, a bot token in the path), so no level lets them out.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.NOTSET)
    try:
        for level, expected in (
            ("DEBUG", logging.WARNING),
            ("INFO", logging.WARNING),
            ("ERROR", logging.ERROR),
        ):
            configure_logging(level)
            for name in ("httpx", "httpcore"):
                assert logging.getLogger(name).level == expected
            assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    finally:
        configure_logging("INFO")


def test_configure_logging_unknown_falls_back_to_info():
    try:
        assert configure_logging("nonsense") == "INFO"
        assert logging.getLogger().level == logging.INFO
    finally:
        configure_logging("INFO")


# ---------------------------------------------------------------------------
# The server's log file (M1-182)
# ---------------------------------------------------------------------------


class TestLogFilePath:
    def test_monolith_default_sits_beside_the_audit_log(self):
        path = log_file_path(None, "/srv/ops/logs/audit.jsonl", "monolith", "all")
        assert path == Path("/srv/ops/logs/opsmender.log")

    def test_relative_audit_log_gives_a_relative_default(self):
        assert log_file_path("", "./logs/audit.jsonl") == Path("logs/opsmender.log")

    def test_each_distributed_role_gets_its_own_file(self):
        path = log_file_path(None, "/app/logs/audit.jsonl", "distributed", "worker")
        assert path == Path("/app/logs/opsmender-worker.log")

    def test_an_explicit_path_is_used_as_given(self):
        path = log_file_path(
            "/var/log/ops/server.log", "/app/logs/audit.jsonl", "distributed", "api"
        )
        assert path == Path("/var/log/ops/server.log")

    @pytest.mark.parametrize("setting", ["off", "OFF", " Off "])
    def test_off_turns_the_file_off(self, setting):
        assert log_file_path(setting, "/app/logs/audit.jsonl") is None


@contextlib.contextmanager
def fresh_root():
    """The root logger as a new server process has it: no handlers, so
    ``configure_logging`` adds the console handler. Entered inside a test,
    because pytest adds its capture handlers to root for the test's call.
    Afterwards they come back and the log file is detached."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    uvicorn = logging.getLogger("uvicorn")
    saved_uvicorn = uvicorn.handlers[:], uvicorn.propagate
    root.handlers = []
    try:
        yield root
    finally:
        attach_log_file(None)
        for handler in root.handlers:
            handler.close()
        root.handlers = saved_handlers
        root.setLevel(saved_level)
        uvicorn.handlers, uvicorn.propagate = saved_uvicorn
        configure_logging("INFO")


def _file_handlers(logger: logging.Logger) -> list[logging.FileHandler]:
    return [h for h in logger.handlers if isinstance(h, logging.FileHandler)]


def _flush(root: logging.Logger) -> None:
    for handler in root.handlers:
        handler.flush()


class TestAttachLogFile:
    @pytest.mark.parametrize("uvicorn_configured", [True, False])
    def test_app_and_server_records_reach_the_file_once_and_access_lines_never(
        self, tmp_path, uvicorn_configured
    ):
        with fresh_root() as root:
            # uvicorn's own logging setup stops its loggers propagating to
            # root; without it (tests, scripts) they do. Both give one file.
            logging.getLogger("uvicorn").propagate = not uvicorn_configured
            configure_logging("INFO")
            path = tmp_path / "logs" / "opsmender.log"

            assert attach_log_file(path) == path

            consoles = [
                h
                for h in root.handlers
                if isinstance(h, logging.StreamHandler)
                and not isinstance(h, logging.FileHandler)
            ]
            assert len(consoles) == 1
            assert [h.baseFilename for h in _file_handlers(root)] == [
                str(path.absolute())
            ]

            logging.getLogger("backend.paging.scheduler").warning(
                "tick failed: timeout"
            )
            logging.getLogger("uvicorn.error").error(
                "Application startup failed. Exiting."
            )
            logging.getLogger("uvicorn.access").info(
                '%s - "%s" %d', "10.0.0.9:51000", "GET /health/ready HTTP/1.1", 200
            )
            _flush(root)

        text = path.read_text(encoding="utf-8")
        assert text.count("tick failed: timeout") == 1
        assert text.count("Application startup failed. Exiting.") == 1
        assert "/health/ready" not in text
        assert "10.0.0.9" not in text

        records = read_log_records(path)
        assert [(r.level, r.name, r.message) for r in records] == [
            ("WARNING", "backend.paging.scheduler", "tick failed: timeout"),
            ("ERROR", "uvicorn.error", "Application startup failed. Exiting."),
        ]
        now = datetime.now(timezone.utc)
        for record in records:
            assert record.time.tzinfo is not None
            assert abs(now - record.time) < timedelta(minutes=1)

    def test_attaching_twice_keeps_one_handler_and_a_new_path_replaces_it(
        self, tmp_path
    ):
        first = tmp_path / "first.log"
        second = tmp_path / "second.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(first)
            attach_log_file(first)
            assert len(_file_handlers(root)) == 1
            old = _file_handlers(root)[0]

            attach_log_file(second)
            handlers = _file_handlers(root)
            assert [h.baseFilename for h in handlers] == [str(second.absolute())]
            assert old.stream is None  # closed
            assert all(h is not old for h in logging.getLogger("uvicorn").handlers)

            logging.getLogger("backend.x").warning("after the switch")
            _flush(root)

        assert "after the switch" in second.read_text(encoding="utf-8")
        assert "after the switch" not in first.read_text(encoding="utf-8")

    def test_none_detaches_the_file(self, tmp_path):
        with fresh_root() as root:
            configure_logging("INFO")
            logging.getLogger("uvicorn").propagate = False
            attach_log_file(tmp_path / "opsmender.log")
            assert _file_handlers(logging.getLogger("uvicorn"))

            assert attach_log_file(None) is None

            assert _file_handlers(root) == []
            assert _file_handlers(logging.getLogger("uvicorn")) == []

    def test_an_unwritable_location_warns_once_and_keeps_the_console(
        self, tmp_path, capsys
    ):
        blocker = tmp_path / "logs"
        blocker.write_text("a file where the directory should be")
        path = blocker / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")

            assert attach_log_file(path) is None
            # The lifespan attaches again; the server still says so once.
            assert attach_log_file(path) is None

            assert _file_handlers(root) == []
            assert len(root.handlers) == 1  # the console handler
            logging.getLogger("backend.x").warning("still on the console")
            err = capsys.readouterr().err

        warnings = [line for line in err.splitlines() if str(path) in line]
        assert len(warnings) == 1
        assert warnings[0].startswith("WARNING")
        assert "still on the console" in err

    def test_secrets_are_masked_in_the_file(self, tmp_path):
        path = tmp_path / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            log = logging.getLogger("backend.secrets")

            log.error(
                "connect to "
                "postgresql+asyncpg://opsmender:Pg-Secret-4471@db:5432/opsmender"
            )
            log.warning("header Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345")
            log.warning(
                "stream https://ops.example.com/api/stream?token=Query-Secret-8812"
            )
            log.warning("POST /api/v1/intake/abcdefghIntakeSecret9932 rejected")
            log.warning("GET /api/stream?access_token=Path-Query-Secret-1203 closed")
            log.error("provider refused key sk-live-AbCdEf0123456789XyZ")
            log.error(
                "webhook https://hooks.example.com/services/T000/B000/WebhookSecret5521"
            )
            log.error(
                "(sqlite3.IntegrityError) UNIQUE failed\n"
                "[SQL: INSERT INTO users (password) VALUES (?)]\n"
                "[parameters: ('Param-Secret-6610',)]"
            )
            try:
                raise RuntimeError(
                    "login failed for postgresql://u:Exc-Secret-3390@db/x"
                )
            except RuntimeError:
                log.exception("session failed")
            _flush(root)

        text = path.read_text(encoding="utf-8")
        for secret in (
            "Pg-Secret-4471",
            "abcdefghijklmnopqrstuvwxyz012345",
            "Query-Secret-8812",
            "IntakeSecret9932",
            "Path-Query-Secret-1203",
            "AbCdEf0123456789XyZ",
            "WebhookSecret5521",
            "Param-Secret-6610",
            "Exc-Secret-3390",
        ):
            assert secret not in text, secret
        # What is left still says what happened.
        assert "postgresql+asyncpg://db:5432/" in text
        # The webhook URL is cut after its host: scheme and host stay, the path does not.
        assert re.search(r"https://hooks\.example\.com/\.\.\.(?!\S)", text)
        assert "[parameters: masked]" in text
        assert "RuntimeError: login failed" in text
        assert "Traceback (most recent call last)" in text

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
    def test_the_file_and_its_rotated_copies_are_owner_only(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(logging_config, "LOG_FILE_MAX_BYTES", 300)
        path = tmp_path / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            for n in range(60):
                logging.getLogger("backend.x").warning("record number %d", n)
            _flush(root)

        files = sorted(p.name for p in tmp_path.iterdir())
        assert files == ["opsmender.log", "opsmender.log.1", "opsmender.log.2"]
        for name in files:
            assert stat.S_IMODE(os.stat(tmp_path / name).st_mode) == 0o600, name

    def test_a_failed_write_warns_once_and_stops_writing(self, tmp_path, capsys):
        path = tmp_path / "opsmender.log"

        class DiskFull:
            def tell(self):
                return 10

            def write(self, _text):
                raise OSError(28, "No space left on device")

            def flush(self):
                pass

            def close(self):
                pass

        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            _file_handlers(root)[0].stream = DiskFull()
            for n in range(3):
                logging.getLogger("backend.x").error("record %d", n)
            # The lifespan attaches again; the file stays off until restart.
            attach_log_file(path)
            logging.getLogger("backend.x").error("record 3")
            _flush(root)
            err = capsys.readouterr().err

        assert "record 3" not in path.read_text(encoding="utf-8")
        assert "Logging error" not in err
        assert "Traceback" not in err
        about_the_file = [line for line in err.splitlines() if str(path) in line]
        assert len(about_the_file) == 1
        assert "No space left on device" in about_the_file[0]
        # The console still has every record.
        for n in range(3):
            assert f"record {n}" in err

    def test_configure_logging_never_adds_a_file(self):
        with fresh_root() as root:
            for level in ("DEBUG", "WARNING", "INFO"):
                configure_logging(level)
            assert _file_handlers(root) == []
            assert _file_handlers(logging.getLogger("uvicorn")) == []


def _line(when: datetime, level: str, name: str, message: str) -> str:
    return f"{when:%Y-%m-%dT%H:%M:%SZ} {level} {name}: {message}"


class TestReadLogRecords:
    def test_a_traceback_belongs_to_its_record_and_stray_lines_are_survived(
        self, tmp_path
    ):
        t = datetime(2026, 12, 4, 17, 0, 0, tzinfo=timezone.utc)
        path = tmp_path / "opsmender.log"
        path.write_text(
            "\n".join(
                [
                    "a continuation line whose record is not in the file",
                    _line(t, "INFO", "uvicorn.error", "Started server process"),
                    _line(t, "ERROR", "backend.sla.poller", "SLA poller tick failed"),
                    "Traceback (most recent call last):",
                    '  File "/app/backend/sla/poller.py", line 210, in _tick',
                    "socket.gaierror: [Errno -3] Temporary failure",
                    "not a log line at all",
                    _line(t, "WARNING", "backend.x", "after the traceback"),
                    "2026-13-45T99:99:99Z ERROR backend.y: an impossible date",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        records = read_log_records(path)

        assert [(r.level, r.name) for r in records] == [
            ("INFO", "uvicorn.error"),
            ("ERROR", "backend.sla.poller"),
            ("WARNING", "backend.x"),
        ]
        failed = records[1]
        assert failed.time == t
        assert failed.message == "SLA poller tick failed"
        assert failed.lines[0].endswith("SLA poller tick failed")
        assert failed.lines[-2] == "socket.gaierror: [Errno -3] Temporary failure"
        assert failed.lines[-1] == "not a log line at all"
        assert records[2].lines[-1].endswith("an impossible date")

    def test_a_read_that_starts_inside_a_line_drops_that_line(self, tmp_path):
        t = datetime(2026, 12, 4, 17, 0, 0, tzinfo=timezone.utc)
        path = tmp_path / "opsmender.log"
        first = _line(t, "ERROR", "backend.old", "x" * 200)
        second = _line(t, "WARNING", "backend.new", "the newest record")
        path.write_text(first + "\n" + second + "\n", encoding="utf-8")

        records = read_log_records(path, max_bytes=len(second) + 50)

        assert [r.name for r in records] == ["backend.new"]

    def test_a_read_that_starts_at_a_line_keeps_it(self, tmp_path):
        t = datetime(2026, 12, 4, 17, 0, 0, tzinfo=timezone.utc)
        path = tmp_path / "opsmender.log"
        first = _line(t, "ERROR", "backend.old", "older")
        second = _line(t, "WARNING", "backend.new", "newer")
        path.write_text(first + "\n" + second + "\n", encoding="utf-8")

        records = read_log_records(path, max_bytes=len(second) + 1)

        assert [r.name for r in records] == ["backend.new"]

    def test_tail_lines_returns_the_last_lines(self, tmp_path):
        path = tmp_path / "opsmender.log"
        path.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

        assert tail_lines(path, 2) == ["three", "four"]
        assert tail_lines(path, 10) == ["one", "two", "three", "four"]
        assert tail_lines(path, 0) == []


# ---------------------------------------------------------------------------
# Review findings of M1-182
# ---------------------------------------------------------------------------


class TestPasswordsInUrls:
    @pytest.mark.parametrize("password", PASSWORDS)
    def test_no_part_of_a_url_password_survives(self, password):
        text = redact_log_text(f"connect to {database_url(password)} failed")
        for fragment in fragments(password):
            assert fragment not in text, (password, text)
        assert "postgresql+asyncpg://" in text
        assert text.endswith(" failed")

    def test_a_url_without_a_password_keeps_its_host_and_port(self):
        text = redact_log_text(
            "Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C) for ops@example.com"
        )
        assert "http://0.0.0.0:8000 (Press CTRL+C) for ops@example.com" in text


class TestSecretShapes:
    @pytest.mark.parametrize(
        "line,secret",
        [
            ('{"password": "hunter2"}', "hunter2"),
            ('{"client_secret": "abc12345678"}', "abc12345678"),
            ('{"secret_key": "abc12345678"}', "abc12345678"),
            ("{'password': 'hunter2xxxx'}", "hunter2xxxx"),
            ("{'client_secret': 'abc12345678'}", "abc12345678"),
            ("client_secret=abc12345678", "abc12345678"),
            ("PGPASSWORD=hunter2! psql -h db", "hunter2!"),
            ("OPSMENDER_JWT_SECRET=jwt-value-1 set", "jwt-value-1"),
            (
                "AuthConfig(jwt_secret='jwt-repr-77', jwt_algorithm='HS256')",
                "jwt-repr-77",
            ),
            ('PeopleConfig(bootstrap_admin_password="Boot-pw-1")', "Boot-pw-1"),
            ("password: hunter2", "hunter2"),
            ("Authorization: Bearer short123", "short123"),
            ("rejected Bearer short123 from client", "short123"),
            ("headers={'X-Auth-Token': 'tok123'}", "tok123"),
            ("headers={'PRIVATE-TOKEN': 'glp-123'}", "glp-123"),
            ("headers={'X-Vault-Token': 'hvs.abc'}", "hvs.abc"),
            ("headers={'api-key': 'k-123'}", "k-123"),
            ("X-Api-Key: k-123", "k-123"),
            ("Cookie: session=abc9; theme=dark9", "abc9"),
            ("Cookie: session=abc9; theme=dark9", "dark9"),
            ("[SQL: UPDATE users SET password='hunter2' WHERE id=1]", "hunter2"),
            (
                "socket token xapp-1-A0123-4567-abcdef refused",
                "xapp-1-A0123-4567-abcdef",
            ),
        ],
    )
    def test_a_secret_is_masked(self, line, secret):
        assert secret not in redact_log_text(line)

    @pytest.mark.parametrize(
        "line",
        [
            "token bucket refilled for the intake",
            "max_tokens=1024 temperature=0.2",
            "SELECT users.password_hash FROM users",
            "the bearer token was rejected",
            "secret_name=db-creds mounted",
        ],
    )
    def test_words_without_a_secret_value_are_kept(self, line):
        assert redact_log_text(line) == line


class TestWriteTime:
    def test_a_bad_record_does_not_turn_the_file_off(self, tmp_path, capsys):
        path = tmp_path / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            # A library's format bug, then text decoded with surrogateescape.
            logging.getLogger("somelib").warning("two args %s %s", "only-one")
            logging.getLogger("backend.x").warning("after the format bug")
            logging.getLogger("backend.x").warning(
                "%s", b"caf\xe9".decode("utf-8", "surrogateescape")
            )
            logging.getLogger("backend.x").warning("after the surrogate")
            _flush(root)
            err = capsys.readouterr().err

        text = path.read_text(encoding="utf-8")
        assert "after the format bug" in text
        assert "after the surrogate" in text
        assert "caf\\udce9" in text
        assert "the log stays on the console only" not in err

    def test_a_logger_named_like_a_secret_keeps_its_message(self, tmp_path):
        path = tmp_path / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            logging.getLogger("backend.auth.token").warning("refresh scheduled")
            logging.getLogger("backend.auth.token").warning("token: Tok-Value-42")
            _flush(root)

        text = path.read_text(encoding="utf-8")
        assert "backend.auth.token: refresh scheduled" in text
        assert "Tok-Value-42" not in text

    def test_a_line_break_in_a_message_cannot_forge_a_record(self, tmp_path):
        path = tmp_path / "opsmender.log"
        with fresh_root() as root:
            configure_logging("INFO")
            attach_log_file(path)
            logging.getLogger("backend.x").warning(
                "user said \x1b[31mhi\x1b[0m\n"
                "2099-01-01T00:00:00Z CRITICAL backend.x: forged\r\nend\tok"
            )
            _flush(root)

        text = path.read_text(encoding="utf-8")
        assert "\x1b" not in text and "\r" not in text
        assert "\\x1b[31mhi" in text
        assert "end\tok" in text
        records = read_log_records(path)
        assert [(r.level, r.name) for r in records] == [("WARNING", "backend.x")]
        assert any("forged" in line for line in records[0].lines)

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
    def test_the_directory_the_server_creates_is_owner_only(self, tmp_path):
        path = tmp_path / "new-logs" / "opsmender.log"
        old = os.umask(0)
        try:
            with fresh_root():
                configure_logging("INFO")
                attach_log_file(path)
        finally:
            os.umask(old)
        assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@contextlib.contextmanager
def uvicorn_logging_restored():
    """uvicorn's own logging setup changes its loggers; put them back."""
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {
        name: (
            logging.getLogger(name).handlers[:],
            logging.getLogger(name).propagate,
            logging.getLogger(name).level,
        )
        for name in names
    }
    try:
        yield
    finally:
        for name, (handlers, propagate, level) in saved.items():
            logger = logging.getLogger(name)
            logger.handlers, logger.propagate = handlers, propagate
            logger.setLevel(level)


class TestServerStart:
    """The server's records reach the file once, whether uvicorn sets up its
    logging before the app is built (``--factory``, ``opsmender serve``) or
    after (``scripts/dev_server.py``), and a URL that cannot be read leaves
    no part of its password in the startup traceback."""

    @pytest.mark.parametrize("order", ["factory", "prebuilt"])
    async def test_a_failed_start_is_in_the_file_once_without_the_password(
        self, tmp_path, monkeypatch, order
    ):
        import uvicorn
        from uvicorn.lifespan.on import LifespanOn

        from backend.api.app import create_app
        from backend.config_loader import set_env_path

        password = "Pq4s@Wr7d:Xy9z"  # SQLAlchemy cannot read the port
        log_file = tmp_path / "opsmender.log"
        env_file = tmp_path / ".env"
        env_file.write_text("")
        monkeypatch.setenv(
            "OPSMENDER_DATABASE_URL", database_url(password, "127.0.0.1:5432")
        )
        monkeypatch.setenv("OPSMENDER_LOG_FILE", str(log_file))
        set_env_path(env_file)
        try:
            with fresh_root(), uvicorn_logging_restored():
                if order == "factory":
                    config = uvicorn.Config(
                        create_app, factory=True, lifespan="on", ws="none"
                    )
                else:
                    config = uvicorn.Config(create_app(), lifespan="on", ws="none")
                config.load()
                lifespan = LifespanOn(config)
                await lifespan.startup()
                assert lifespan.should_exit
                logging.getLogger("backend.x").warning("an app record")
                for handler in logging.getLogger().handlers:
                    handler.flush()
        finally:
            set_env_path(None)

        text = log_file.read_text(encoding="utf-8")
        assert text.count("Application startup failed. Exiting.") == 1
        assert text.count("an app record") == 1
        assert "DatabaseURLError" in text
        for fragment in fragments(password):
            assert fragment not in text
