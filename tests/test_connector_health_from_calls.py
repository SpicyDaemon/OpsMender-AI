"""M1-190 (FW-13's second half): a connector's health follows its real calls.

Health changed only when an admin pressed Test, so a connector whose calls
the provider refused with 401 kept reading healthy, and one moved to
another address or given other credentials kept the health of the old ones
(seen live on 2026-12-05: a Jenkins connector moved to another port kept
"healthy"). Here, through the real runtime and adapters over a mock
transport: three rejected calls in a row make it read error with the
cause, a success in between starts the count again, other failures do not
count, calls failing together each count, and a failed health write leaves
the call's result alone; through the save route: another origin, kind,
sign-in method or credentials make it read configured (saved, not tested)
again, and a rename does not.
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import importlib
import json
import os
import uuid

import httpx
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.db.models import AuditEntry, Base, IntegrationConnector, Organization
from backend.db.repos import IntegrationConnectorRepo
from backend.integrations import registry
from backend.integrations.azure_devops import AzureDevOpsAdapter
from backend.integrations.statuspage import StatuspageAdapter
from backend.integrations import tools as tools_module
from backend.integrations.tools import IntegrationToolRuntime, settle_health_writes
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

MIGRATION = "backend.db.migrations.versions.c7d8e9f0a1b2_connector_auth_failures"
REJECTED = (401, {"message": "Unauthorized"})
ANSWERED = (200, [{"id": "c1", "name": "API"}])


class Provider:
    """A Statuspage double that gives each request the next answer."""

    def __init__(self) -> None:
        self.answers: list = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, json=body)


@pytest.fixture
async def setup(tmp_path, monkeypatch):
    """A file database, so calls at the same time use their own
    connections, and one enabled Statuspage connector Test found healthy."""
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "integration-test-secret")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'health.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Health", slug="health"))
        row = await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="statuspage",
            name="Status",
            base_url="https://statuspage.example.test",
            auth_type="api_key",
            auth={"api_key": "fixture-key"},
            config={"page_id": "p1"},
            is_enabled=True,
        )
        await IntegrationConnectorRepo.mark_status(
            db, row, status="healthy", error=None
        )
        await db.commit()
        connector_id = row.id
    provider = Provider()
    monkeypatch.setitem(
        registry._ADAPTERS,
        "statuspage",
        StatuspageAdapter(
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(provider.handle)
            )
        ),
    )
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    tool = next(
        d.name for d in runtime.descriptors if d.capability.action == "list_components"
    )
    yield factory, org_id, connector_id, provider, runtime, tool
    await settle_health_writes()
    await engine.dispose()


async def _call(runtime, tool, parameters=None) -> dict:
    result = await runtime.call_tool(runtime, tool, parameters or {})
    payload = json.loads(result.content[0].text)
    assert result.isError is (not payload["ok"])
    # The health write runs in its own task after the call returns.
    await settle_health_writes()
    return payload


async def _row(factory, org_id, connector_id) -> IntegrationConnector:
    async with factory() as db:
        return await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)


# Rejected credentials in real calls -----------------------------------------


async def test_the_third_rejected_call_in_a_row_reads_error_with_the_cause(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, REJECTED]
    for _ in range(2):
        payload = await _call(runtime, tool)
        assert payload["error"] == "Statuspage HTTP 401: Unauthorized"
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.last_error, row.auth_failures) == ("healthy", None, 2)
    tested_at = row.last_checked_at

    provider.answers = [REJECTED]
    payload = await _call(runtime, tool)
    # The call's own answer is what it was.
    assert payload == {
        "ok": False,
        "data": {},
        "error": "Statuspage HTTP 401: Unauthorized",
    }
    row = await _row(factory, org_id, connector_id)
    assert row.status == "error"
    assert row.auth_failures == 3
    assert row.last_error == (
        "The provider rejected the credential in 3 calls in a row (last: "
        "Statuspage HTTP 401: Unauthorized). Check the credential, and press "
        "Test once it is fixed."
    )
    assert row.last_checked_at is not None and row.last_checked_at >= tested_at

    provider.answers = [REJECTED]
    await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert row.status == "error" and row.auth_failures == 4
    assert "in 4 calls in a row" in row.last_error


async def test_a_success_between_rejections_starts_the_count_again(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, REJECTED, ANSWERED, REJECTED, REJECTED]
    for _ in range(5):
        await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.last_error, row.auth_failures) == ("healthy", None, 2)


async def test_a_success_after_the_error_reads_configured_until_test(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, REJECTED, REJECTED, ANSWERED]
    for _ in range(3):
        await _call(runtime, tool)
    assert (await _row(factory, org_id, connector_id)).status == "error"
    payload = await _call(runtime, tool)
    assert payload["ok"] is True
    row = await _row(factory, org_id, connector_id)
    # The provider took the credential again; only a Test proves the rest.
    assert (row.status, row.last_error, row.auth_failures) == ("configured", None, 0)


async def test_a_success_writes_nothing_and_keeps_an_error_a_test_wrote(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    async with factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        await IntegrationConnectorRepo.mark_status(
            db, row, status="error", error="The default page could not be read."
        )
        await db.commit()
    before = await _row(factory, org_id, connector_id)
    provider.answers = [ANSWERED, ANSWERED]
    for _ in range(2):
        assert (await _call(runtime, tool))["ok"] is True
    after = await _row(factory, org_id, connector_id)
    assert after.status == "error"
    assert after.last_error == "The default page could not be read."
    # Nothing to change, so nothing was written.
    assert after.updated_at == before.updated_at


async def test_a_token_the_provider_echoes_is_masked_in_the_last_error(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    planted = "ghp_FIXTUREFAKETOKEN000000000000000000"
    echoed = (401, {"message": f"Bad credentials for token {planted}"})
    provider.answers = [echoed] * 3
    for _ in range(3):
        await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert row.status == "error"
    assert planted not in row.last_error
    assert "Bad credentials for token [redacted secret]" in row.last_error


async def test_enabling_again_starts_the_count_and_clears_the_error(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED] * 3
    for _ in range(3):
        await _call(runtime, tool)
    for enabled in (False, True):
        async with factory() as db:
            row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
            await IntegrationConnectorRepo.update(
                db,
                row,
                kind=row.kind,
                name=row.name,
                base_url=row.base_url,
                auth_type=row.auth_type,
                config=row.config,
                is_enabled=enabled,
            )
            await db.commit()
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures) == ("configured", 0)
    assert row.last_error is None and row.last_checked_at is None
    provider.answers = [REJECTED]
    await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures, row.last_error) == ("configured", 1, None)


async def test_a_success_clears_a_rejection_text_under_any_badge(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    stale = "The provider rejected the credential in 3 calls in a row (last: x)."
    async with factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        row.status, row.auth_failures, row.last_error = "configured", 3, stale
        await db.commit()
    provider.answers = [ANSWERED]
    await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures, row.last_error) == ("configured", 0, None)


async def test_the_result_returns_while_the_health_write_waits_or_is_cancelled(
    setup, monkeypatch
):
    factory, org_id, connector_id, provider, runtime, tool = setup
    started = asyncio.Event()
    release = asyncio.Event()
    real = IntegrationConnectorRepo.note_rejected_credential

    async def slow(*args, **kwargs):
        started.set()
        await release.wait()
        await real(*args, **kwargs)

    monkeypatch.setattr(IntegrationConnectorRepo, "note_rejected_credential", slow)
    provider.answers = [REJECTED, REJECTED]
    # A caller's deadline that falls while the write waits does not cost
    # the committed call its result.
    result = await asyncio.wait_for(runtime.call_tool(runtime, tool, {}), 2)
    assert json.loads(result.content[0].text)["error"] == (
        "Statuspage HTTP 401: Unauthorized"
    )
    await asyncio.wait_for(started.wait(), 2)
    release.set()
    await settle_health_writes()
    assert (await _row(factory, org_id, connector_id)).auth_failures == 1

    # A write cancelled outright (a stopping loop) loses only the write.
    release.clear()
    started.clear()
    result = await asyncio.wait_for(runtime.call_tool(runtime, tool, {}), 2)
    assert result.isError is True
    await asyncio.wait_for(started.wait(), 2)
    for task in list(tools_module._HEALTH_WRITES):
        task.cancel()
    await settle_health_writes()
    assert (await _row(factory, org_id, connector_id)).auth_failures == 1


async def test_a_test_starts_the_count_again(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, REJECTED]
    for _ in range(2):
        await _call(runtime, tool)
    async with factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        await IntegrationConnectorRepo.mark_status(
            db, row, status="healthy", error=None
        )
        await db.commit()
    provider.answers = [REJECTED]
    await _call(runtime, tool)
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures) == ("healthy", 1)


@pytest.mark.parametrize(
    "answer",
    [
        (403, {"message": "Forbidden"}),
        (404, {"message": "Not found"}),
        (429, {"message": "Too many requests"}),
        (500, {"message": "Internal error"}),
        (401, {"message": "Unauthorized; scope does not match"}),
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("connection refused"),
    ],
    ids=["403", "404", "429", "500", "scope-401", "timeout", "network"],
)
async def test_failures_that_say_nothing_about_the_credential_do_not_count(
    setup, answer
):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [answer] * 4
    for _ in range(4):
        assert (await _call(runtime, tool))["ok"] is False
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.last_error, row.auth_failures) == ("healthy", None, 0)


async def test_rejected_calls_at_the_same_time_each_count(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    arrived = 0
    all_in = asyncio.Event()

    async def together(request: httpx.Request) -> httpx.Response:
        # Every call has read the connector and is at the provider before
        # any answers, so a count read before the call is the same for all.
        nonlocal arrived
        arrived += 1
        if arrived == 3:
            all_in.set()
        await all_in.wait()
        return httpx.Response(401, json={"message": "Unauthorized"})

    registry._ADAPTERS["statuspage"] = StatuspageAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(together)
        )
    )
    results = await asyncio.gather(*(_call(runtime, tool) for _ in range(3)))
    assert all(payload["ok"] is False for payload in results)
    row = await _row(factory, org_id, connector_id)
    assert row.auth_failures == 3
    assert row.status == "error"


@pytest.mark.parametrize("answer", [REJECTED, ANSWERED], ids=["rejected", "success"])
async def test_a_failed_health_write_leaves_the_call_as_it_was(
    setup, monkeypatch, answer
):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, answer]
    await _call(runtime, tool)  # one failure on record, so a success writes
    expected = (
        {"ok": False, "data": {}, "error": "Statuspage HTTP 401: Unauthorized"}
        if answer is REJECTED
        else {"ok": True, "data": {"components": ANSWERED[1]}, "error": None}
    )

    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(IntegrationConnectorRepo, "note_rejected_credential", broken)
    monkeypatch.setattr(IntegrationConnectorRepo, "note_accepted_credential", broken)
    assert await _call(runtime, tool) == expected
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures) == ("healthy", 1)


async def test_azure_devops_sign_in_page_counts_as_a_rejected_credential(
    setup, monkeypatch
):
    factory, org_id, _, _, _, _ = setup

    async def sign_in(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            203, text="<html>Sign in</html>", headers={"Content-Type": "text/html"}
        )

    monkeypatch.setitem(
        registry._ADAPTERS,
        "azure_devops",
        AzureDevOpsAdapter(
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(sign_in)
            )
        ),
    )
    async with factory() as db:
        row = await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="azure_devops",
            name="Boards",
            base_url="https://dev.azure.com/fixture-org",
            auth_type="pat",
            auth={"token": "fixture-token"},
            config={"project": "service", "repository": "api"},
            is_enabled=True,
        )
        await db.commit()
        azure_id = row.id
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    tools = {
        d.capability.action: d.name
        for d in runtime.descriptors
        if d.connector_id == azure_id
    }
    for count in (1, 2, 3):
        failed = await _call(runtime, tools["get_repository"])
        assert failed["ok"] is False
        # The adapter judges the 203 a rejected credential (M1-191) and the
        # runtime reads it from the answer (M1-190): one count per call.
        assert "HTTP 203" in failed["error"]
        row = await _row(factory, org_id, azure_id)
        assert row.auth_failures == count
    assert row.status == "error"
    # The cause is the runtime's own, whatever the adapter's text.
    assert "(last: the provider answered with its sign-in page (HTTP 203))" in (
        row.last_error
    )
    # A read answered with the sign-in page now fails (M1-191) and is one
    # more rejection; the error stays.
    read = await _call(runtime, tools["get_file"], {"path": "README.md"})
    assert read["ok"] is False
    assert "HTTP 203" in read["error"]
    row = await _row(factory, org_id, azure_id)
    assert (row.status, row.auth_failures) == ("error", 4)


# Calls in quick succession, and a Test or a save between them ---------------


async def _raw_call(runtime, tool) -> bool:
    """One call that does not wait for its health write."""
    result = await runtime.call_tool(runtime, tool, {})
    return not result.isError


async def test_a_success_right_after_a_rejection_starts_the_count_again(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, ANSWERED]
    # The second call reads the count before the first call's write lands.
    assert await _raw_call(runtime, tool) is False
    assert await _raw_call(runtime, tool) is True
    await settle_health_writes()
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures, row.last_error) == ("healthy", 0, None)


async def test_rejected_rejected_accepted_rejected_leaves_one(setup):
    factory, org_id, connector_id, provider, runtime, tool = setup
    provider.answers = [REJECTED, REJECTED, ANSWERED, REJECTED]
    for _ in range(4):
        await _raw_call(runtime, tool)
    await settle_health_writes()
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures) == ("healthy", 1)


async def test_writes_for_a_connector_land_in_the_order_they_were_issued(
    setup, monkeypatch
):
    factory, org_id, connector_id, provider, runtime, tool = setup
    release = asyncio.Event()
    real = IntegrationConnectorRepo.note_rejected_credential

    async def slow(*args, **kwargs):
        await release.wait()
        await real(*args, **kwargs)

    monkeypatch.setattr(IntegrationConnectorRepo, "note_rejected_credential", slow)
    provider.answers = [REJECTED, ANSWERED]
    await _raw_call(runtime, tool)
    await _raw_call(runtime, tool)
    # The acceptance waits for the slowed rejection instead of overtaking it.
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await settle_health_writes()
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures) == ("healthy", 0)


async def _rejected_meanwhile(factory, org_id, connector_id) -> None:
    """Three real calls rejected while a Test or a save holds the row."""
    for _ in range(3):
        async with factory() as db:
            await IntegrationConnectorRepo.note_rejected_credential(
                db, org_id, connector_id, "Statuspage HTTP 401"
            )
            await db.commit()


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("failed-test", ("error", 0, "Test: the default page was not found.")),
        ("passed-test", ("healthy", 0, None)),
        ("reset", ("configured", 0, None)),
        ("enabled-again", ("configured", 0, None)),
    ],
)
async def test_a_test_or_a_save_stores_what_it_decided_over_calls_meanwhile(
    setup, operation, expected
):
    factory, org_id, connector_id, provider, runtime, tool = setup
    if operation == "enabled-again":
        async with factory() as db:
            row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
            row.status, row.is_enabled = "disabled", False
            await db.commit()
    async with factory() as db:
        # The request loads the row before the calls are rejected.
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        if operation == "enabled-again":
            async with factory() as other:
                stored = await IntegrationConnectorRepo.get_by_id(
                    other, org_id, connector_id
                )
                stored.is_enabled = True
                await other.commit()
        await _rejected_meanwhile(factory, org_id, connector_id)
        if operation == "failed-test":
            await IntegrationConnectorRepo.mark_status(
                db, row, status="error", error="Test: the default page was not found."
            )
        elif operation == "passed-test":
            await IntegrationConnectorRepo.mark_status(
                db, row, status="healthy", error=None
            )
        elif operation == "reset":
            await IntegrationConnectorRepo.reset_health(db, row)
        else:
            await IntegrationConnectorRepo.update(
                db,
                row,
                kind=row.kind,
                name=row.name,
                base_url=row.base_url,
                auth_type=row.auth_type,
                config=row.config,
                is_enabled=True,
            )
        await db.commit()
        # The loaded row reads what was stored.
        assert (row.status, row.auth_failures, row.last_error) == expected
    row = await _row(factory, org_id, connector_id)
    assert (row.status, row.auth_failures, row.last_error) == expected
    if operation == "failed-test":
        # The Test's own error outlives a later success.
        async with factory() as db:
            await IntegrationConnectorRepo.note_accepted_credential(
                db, org_id, connector_id
            )
            await db.commit()
        row = await _row(factory, org_id, connector_id)
        assert (row.status, row.auth_failures, row.last_error) == expected


# Shutdown --------------------------------------------------------------------


async def test_shutdown_lands_the_health_writes_before_the_engine_goes(
    tmp_path, monkeypatch
):
    import gc
    import warnings
    from types import SimpleNamespace

    from backend.api import deps
    from backend.api.app import create_app
    from backend.config_loader import AppConfig

    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "integration-test-secret")
    url = f"sqlite+aiosqlite:///{(tmp_path / 'shutdown.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid.uuid4()
    async with maker() as db:
        db.add(Organization(id=org_id, name="Shutdown", slug="shutdown"))
        row = await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="statuspage",
            name="Status",
            base_url="https://statuspage.example.test",
            auth_type="api_key",
            auth={"api_key": "fixture-key"},
            config={"page_id": "p1"},
            is_enabled=True,
        )
        await db.commit()
        connector_id = row.id

    async def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Unauthorized"})

    monkeypatch.setitem(
        registry._ADAPTERS,
        "statuspage",
        StatuspageAdapter(
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(refused)
            )
        ),
    )
    monkeypatch.setenv("OPSMENDER_DEPLOYMENT_MODE", "monolith")
    monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    monkeypatch.delenv("OPSMENDER_SERVICE_ROLE", raising=False)
    env_file = tmp_path / "shutdown.env"
    env_file.write_text(
        f"OPSMENDER_JWT_SECRET=shutdown-test-secret\nOPSMENDER_DATABASE_URL={url}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "backend.services.incident_events.IncidentEventPublisher",
        lambda database_url: SimpleNamespace(database_url=database_url),
    )
    monkeypatch.setattr(deps, "_session_factory", deps._session_factory)
    application = create_app(AppConfig.load(env_file))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        async with application.router.lifespan_context(application):
            runtime = await IntegrationToolRuntime.create(
                application.state.session_factory, org_id
            )
            tool = next(
                d.name
                for d in runtime.descriptors
                if d.capability.action == "list_components"
            )
            for _ in range(5):
                await runtime.call_tool(runtime, tool, {})
        # Shutdown waited for every write before it disposed the engine.
        assert not tools_module._HEALTH_WRITES
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]
    async with maker() as db:
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        assert (row.status, row.auth_failures) == ("error", 5)
    await engine.dispose()


async def test_shutdown_waits_a_bounded_time_then_cancels(monkeypatch):
    stuck = asyncio.Event()

    async def never() -> None:
        await stuck.wait()

    task = asyncio.create_task(never())
    tools_module._HEALTH_WRITES.add(task)
    task.add_done_callback(tools_module._HEALTH_WRITES.discard)
    await asyncio.wait_for(settle_health_writes(timeout=0.05), 2)
    assert task.cancelled()
    assert not tools_module._HEALTH_WRITES


# A save that changes what was tested ----------------------------------------


async def _connector(app, **row) -> str:
    async with app.state.session_factory() as db:
        created = await IntegrationConnectorRepo.create(
            db,
            TEST_ORG_ID,
            **{
                "kind": "custom",
                "name": "Status API",
                "base_url": "https://status.example.test",
                "auth_type": "pat",
                "auth": {"token": "fixture-token"},
                "config": {},
                "is_enabled": True,
                **row,
            },
        )
        await IntegrationConnectorRepo.mark_status(
            db, created, status="healthy", error=None
        )
        created.auth_failures = 2
        await db.commit()
        return str(created.id)


def _body(**changes) -> dict:
    return {
        "kind": "custom",
        "name": "Status API",
        "base_url": "https://status.example.test",
        "auth_type": "pat",
        "config": {},
        "is_enabled": True,
        **changes,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"base_url": "https://status.example.test:8443"},
        {"kind": "jenkins", "auth": {"username": "op", "api_token": "fixture"}},
        {"auth_type": "basic", "auth": {"username": "op", "password": "fixture"}},
        {"auth": {"token": "fixture-new-token"}},
        {"clear_auth": True},
    ],
    ids=["origin", "kind", "sign-in", "credentials", "cleared"],
)
async def test_a_save_that_changes_what_was_tested_reads_configured(
    app, client, auth_headers, change
):
    connector_id = await _connector(app)
    body = _body(**change)
    if "auth" not in body and not body.get("clear_auth"):
        body["auth"] = {"token": "fixture-token"}
    response = await client.put(
        f"/integrations/{connector_id}", headers=auth_headers, json=body
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert (saved["status"], saved["last_error"], saved["last_checked_at"]) == (
        "configured",
        None,
        None,
    )
    async with app.state.session_factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(connector_id)
        )
        assert row.auth_failures == 0
        entries = (
            (
                await db.execute(
                    select(AuditEntry).where(AuditEntry.entry_type == "admin_change")
                )
            )
            .scalars()
            .all()
        )
    change_entry = next(e.result for e in entries if "status" in e.result["fields"])
    assert change_entry["before"]["status"] == "healthy"
    assert change_entry["after"]["status"] == "configured"
    assert change_entry["before"]["auth_failures"] == 2
    assert change_entry["after"]["auth_failures"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Status API (primary)"},
        {"base_url": "https://status.example.test/v2/"},
        {"auth": {"token": "fixture-token"}},
    ],
    ids=["rename", "same-origin-path", "same-credentials"],
)
async def test_a_save_that_keeps_what_was_tested_keeps_its_health(
    app, client, auth_headers, change
):
    connector_id = await _connector(app)
    response = await client.put(
        f"/integrations/{connector_id}", headers=auth_headers, json=_body(**change)
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "healthy"
    assert response.json()["last_checked_at"] is not None


async def test_a_moved_connector_saved_disabled_stays_disabled(
    app, client, auth_headers
):
    connector_id = await _connector(app)
    response = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_body(
            base_url="https://other.example.test",
            auth={"token": "fixture-token"},
            is_enabled=False,
        ),
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "disabled"
    assert response.json()["last_checked_at"] is None


# The migration ----------------------------------------------------------------


def _exercise(connection, monkeypatch) -> None:
    """Upgrade, check, downgrade, check; on one connection."""
    migration = importlib.import_module(MIGRATION)
    metadata = sa.MetaData()
    table = sa.Table(
        "integration_connectors",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("status", sa.String(30), nullable=False),
    )
    metadata.drop_all(connection)
    metadata.create_all(connection)
    connection.execute(table.insert(), [{"id": 1, "status": "healthy"}])
    monkeypatch.setattr(
        migration, "op", Operations(MigrationContext.configure(connection))
    )

    migration.upgrade()
    # An existing row starts at zero, and so does a row written without it.
    connection.execute(table.insert(), [{"id": 2, "status": "configured"}])
    rows = connection.execute(
        sa.text("SELECT id, status, auth_failures FROM integration_connectors")
    ).all()
    assert sorted(tuple(row) for row in rows) == [
        (1, "healthy", 0),
        (2, "configured", 0),
    ]

    migration.downgrade()
    columns = {
        column["name"]
        for column in sa.inspect(connection).get_columns("integration_connectors")
    }
    assert columns == {"id", "status"}
    assert (
        connection.execute(sa.select(sa.func.count()).select_from(table)).scalar() == 2
    )
    metadata.drop_all(connection)


def test_the_migration_adds_the_count_at_zero_and_removes_it_on_sqlite(monkeypatch):
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        _exercise(connection, monkeypatch)
    engine.dispose()


@pytest.mark.integration
async def test_the_migration_adds_the_count_at_zero_and_removes_it_on_postgresql(
    monkeypatch,
):
    url = os.environ.get("PART4_PG_URL")
    if not url:
        pytest.fail("PART4_PG_URL must target an isolated PostgreSQL database")
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_exercise, monkeypatch)
    finally:
        await engine.dispose()
