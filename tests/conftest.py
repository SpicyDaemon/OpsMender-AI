"""Shared pytest configuration and fixtures."""

import os

import pytest


# Sprint 56: the API now refuses anonymous /auth/register in production
# mode once any user exists. Test fixtures rely on register-based user
# bootstrap, so default the suite to development mode. Tests that
# specifically exercise production-safety branches monkeypatch the env
# var themselves (see tests/test_production_safety_guard.py). Set both the
# legacy value and the current topology-aware value so a repository-local
# production .env cannot leak into SQLite-backed tests.
os.environ.setdefault("OPSMENDER_DEPLOYMENT_MODE", "development")
os.environ.setdefault("OPSMENDER_ENVIRONMENT", "development")
# Every app the suite builds would otherwise keep a copy of its log in
# ./logs of the repository. Tests of the log file set their own path.
os.environ.setdefault("OPSMENDER_LOG_FILE", "off")

# Registers the listener on every engine before any fixture runs (M1-206).
from tests import encrypted_writes  # noqa: E402


def pytest_addoption(parser):
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Run live integration tests (requires K8s cluster + MCP server)",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-integration"):
        return
    skip = pytest.mark.skip(reason="need --run-integration to run")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """A test that writes an encrypted value where the key rotation does not
    read it fails at its teardown (M1-206); see tests/encrypted_writes.py.
    Checked once the test's teardown is over, so what the test's setup,
    call and teardown wrote counts, with the wider fixtures set up or torn
    down there."""
    try:
        return (yield)
    finally:
        missed = encrypted_writes.take()
        if missed:
            raise encrypted_writes.UnlistedEncryptedValue(
                encrypted_writes.report(missed)
            )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """The check's failure stays a failure, also for a test marked
    ``xfail``, which would otherwise report it as expected."""
    report = yield
    if call.when == "teardown" and call.excinfo is not None:
        if call.excinfo.errisinstance(encrypted_writes.UnlistedEncryptedValue):
            report.outcome = "failed"
            if hasattr(report, "wasxfail"):
                del report.wasxfail
    return report


def pytest_sessionfinish(session):
    """What was written after the last test's teardown."""
    missed = encrypted_writes.take()
    if missed:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(encrypted_writes.report(missed), red=True)
        if session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
