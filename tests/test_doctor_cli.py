"""`opsmender doctor` as an operator runs it: the checks, then the evidence
from the server's log file, masked and printable on any console (M1-182)."""

from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone

import pytest

from cli.opsmender import main
from tests.password_shapes import database_url, fragments


def _stamp(when: datetime) -> str:
    return f"{when:%Y-%m-%dT%H:%M:%SZ}"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A throwaway installation: an empty env file, a SQLite database, the
    audit log and so the server's log under tmp, and a built frontend."""
    env_file = tmp_path / "site.env"
    env_file.write_text("")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html></html>")
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/x.db")
    monkeypatch.setenv("OPSMENDER_AUDIT_LOG", str(logs / "audit.jsonl"))
    monkeypatch.setenv("OPSMENDER_FRONTEND_STATIC_DIR", str(static))
    monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
    monkeypatch.delenv("OPSMENDER_LOG_FILE", raising=False)  # the default name
    return env_file, logs / "opsmender.log"


def _doctor(capsys, env_file, *args: str) -> tuple[int, str]:
    with pytest.raises(SystemExit) as exit_info:
        main(["--config", str(env_file), "doctor", *args])
    return exit_info.value.code, capsys.readouterr().out


def _write(path, *lines: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")


def test_errors_are_shown_masked_and_printable_anywhere(site, capsys):
    env_file, log = site
    now = datetime.now(timezone.utc)
    _write(
        log,
        f"{_stamp(now - timedelta(minutes=1))} INFO uvicorn.error: Started",
        f"{_stamp(now)} ERROR backend.services.session_runner: session failed "
        "for postgresql+asyncpg://opsmender:Cli-Secret-2024@db:5432/opsmender "
        "\x1b[31mred\x1b[0m caf\N{LATIN SMALL LETTER E WITH ACUTE} \N{SNOWMAN}",
        "Traceback (most recent call last):",
        "RuntimeError: refused with password=Tail-Secret-98765",
    )

    _, out = _doctor(capsys, env_file)

    assert "[!!] Application log: 1 error and 0 warnings" in out
    assert "Recent warnings and errors (masked, newest last):" in out
    assert "session failed for postgresql+asyncpg://db:5432/..." in out
    assert "RuntimeError: refused with password=[redacted secret]" in out
    assert "Run doctor with --logs 100 to see the full lines." in out
    assert "Cli-Secret-2024" not in out
    assert "Tail-Secret-98765" not in out
    assert out.isascii()
    assert "\x1b" not in out
    assert "caf\\xe9" in out


def test_a_quiet_log_prints_no_section(site, capsys):
    env_file, log = site
    _write(log, f"{_stamp(datetime.now(timezone.utc))} INFO uvicorn.error: Started")

    _, out = _doctor(capsys, env_file)

    assert "[ok] Application log:" in out
    assert "no warnings or errors in the last 24 hours" in out
    assert "Recent warnings and errors" not in out
    # A check named like a secret ("JWT secret: ...") keeps its detail.
    assert "[!!] JWT secret: Still using placeholder secret" in out


def test_logs_prints_the_last_lines_masked(site, capsys):
    env_file, log = site
    now = _stamp(datetime.now(timezone.utc))
    _write(
        log,
        f"{now} INFO backend.x: alpha",
        f"{now} INFO backend.x: bravo",
        f"{now} INFO backend.x: charlie",
        f"{now} INFO backend.x: delta",
        f"{now} INFO backend.x: echo https://hooks.example.com/T0/B0/Hook-Secret-55",
    )

    _, out = _doctor(capsys, env_file, "--logs", "3")

    assert f"Last 3 lines of {log.absolute()} (masked):" in out
    tail = out.split("(masked):", 1)[1]
    assert "alpha" not in tail and "bravo" not in tail
    assert "charlie" in tail and "delta" in tail
    assert "echo https://hooks.example.com/..." in tail
    assert "Hook-Secret-55" not in out


def test_a_config_that_cannot_load_fails_and_the_log_still_shows(
    site, capsys, monkeypatch, tmp_path
):
    # The bad value and the log's directory are in the env file the loader
    # reads, not in the process environment (the review's case).
    env_file, _ = site
    monkeypatch.delenv("OPSMENDER_AUDIT_LOG")
    monkeypatch.delenv("OPSMENDER_TIER", raising=False)
    log = tmp_path / "data" / "opsmender.log"
    log.parent.mkdir()
    env_file.write_text(
        f"OPSMENDER_TIER=two\nOPSMENDER_AUDIT_LOG={tmp_path / 'data' / 'audit.jsonl'}\n"
    )
    _write(
        log,
        f"{_stamp(datetime.now(timezone.utc))} ERROR uvicorn.error: "
        "Application startup failed. Exiting.",
    )

    code, out = _doctor(capsys, env_file)

    assert code == 1
    assert "[XX] Configuration: ValueError: OPSMENDER_TIER must be an integer" in out
    assert "[!!] Application log: 1 error and 0 warnings" in out
    assert str(log.absolute()) in out
    assert "Application startup failed. Exiting." in out
    assert "Database" not in out


def test_only_the_application_log_warning_leaves_the_exit_code_at_zero(
    site, capsys, tmp_path
):
    import asyncio

    from sqlalchemy import text

    from backend.api.health import migration_head
    from backend.db.engine import get_engine
    from backend.db.models import Base

    async def ready_database():
        engine = get_engine(f"sqlite+aiosqlite:///{tmp_path}/x.db")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32))")
            )
            await conn.execute(
                text("INSERT INTO alembic_version VALUES (:rev)"),
                {"rev": migration_head()},
            )
        await engine.dispose()

    asyncio.run(ready_database())
    env_file, log = site
    _write(
        log,
        f"{_stamp(datetime.now(timezone.utc))} ERROR backend.x: the session failed",
    )

    code, out = _doctor(capsys, env_file)

    assert "[!!] Application log: 1 error" in out
    assert "[XX]" not in out
    assert code == 0


@pytest.mark.parametrize("count", ["0", "-3"])
def test_logs_needs_a_count_of_at_least_one(site, capsys, count):
    env_file, _ = site
    with pytest.raises(SystemExit) as exit_info:
        main(["--config", str(env_file), "doctor", "--logs", count])
    assert exit_info.value.code == 2
    assert "--logs" in capsys.readouterr().err


def test_a_password_with_an_at_sign_is_never_printed(site, capsys, monkeypatch):
    env_file, _ = site
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv(
        "OPSMENDER_DATABASE_URL", database_url("Tr0ub@dor99", f"127.0.0.1:{port}")
    )

    code, out = _doctor(capsys, env_file)

    assert code == 1
    assert f"[XX] Database: postgresql+asyncpg 127.0.0.1:{port}/opsmender" in out
    assert "Tr0ub" not in out and "dor99" not in out


def test_a_url_that_cannot_be_read_is_named_by_its_error_type(
    site, capsys, monkeypatch
):
    env_file, _ = site
    monkeypatch.setenv(
        "OPSMENDER_DATABASE_URL", database_url("Pq4s@Wr7d:Xy9z", "127.0.0.1:5432")
    )

    code, out = _doctor(capsys, env_file)

    assert code == 1
    assert "[XX] Database: could not set up a connection" in out
    assert "ValueError" in out
    for fragment in fragments("Pq4s@Wr7d:Xy9z"):
        assert fragment not in out


def test_an_unreachable_database_skips_its_checks_without_the_password(
    site, capsys, monkeypatch
):
    env_file, _ = site
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv(
        "OPSMENDER_DATABASE_URL",
        f"postgresql+asyncpg://opsmender:Cli-Db-Secret-8080@127.0.0.1:{port}/ops",
    )

    code, out = _doctor(capsys, env_file)

    assert code == 1
    assert f"[XX] Database: postgresql+asyncpg 127.0.0.1:{port}/ops did not" in out
    assert "[!!] Database checks: skipped" in out
    assert "Application log" in out
    assert "Cli-Db-Secret-8080" not in out
