"""M1-199: ticket sync and the reads before an approval count toward health.

With M1-190 only a tool call changed a connector's health, so a Jira
connector whose ticket sync pushes the provider refused with 401, or a
connector whose target read before an approval was refused, kept reading
healthy. Here, through the real Jira and Statuspage adapters over a mock
transport: three rejected pushes, ticket creations or pre-approval reads
with no success between mark the connector error, with the same rule as a
tool call (a 404 and Atlassian's "scope does not match" count for nothing,
a success starts the count again), the write lands on the connector of the
workspace that made the call, and a failed health write leaves the sync and
the approval as they were.
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.approvals.service import ApprovalNotAsked
from backend.db.models import Base, Incident, Organization, Service, Team
from backend.db.repos import IntegrationConnectorRepo, TicketSyncStateRepo
from backend.integrations import registry
from backend.integrations.atlassian import JiraAdapter
from backend.integrations.statuspage import StatuspageAdapter
from backend.integrations.tools import IntegrationToolRuntime, settle_health_writes
from backend.services.ticket_sync import (
    provision_incident_tickets,
    sync_incident_status,
)

REJECTED = (401, {"errorMessages": ["Unauthorized"]})
SCOPE = (401, {"message": "Unauthorized; scope does not match"})
MISSING = (404, {"errorMessages": ["Issue does not exist"]})
TRANSITIONS = (200, {"transitions": [{"id": "31", "name": "Done"}]})
MOVED = (204, None)
CAUSE = "Jira HTTP 401: Unauthorized"


class Provider:
    """A provider double that gives each request the next answer."""

    def __init__(self) -> None:
        self.answers: list = []
        self.requests: list[tuple[str, str]] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        status, body = self.answers.pop(0)
        if body is None:
            return httpx.Response(status)
        return httpx.Response(status, json=body)


def _mock(adapter_type, provider):
    return adapter_type(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(provider.handle)
        )
    )


async def _connector(factory, org_id, **fields):
    async with factory() as db:
        row = await IntegrationConnectorRepo.create(
            db, org_id, is_enabled=True, **fields
        )
        await IntegrationConnectorRepo.mark_status(
            db, row, status="healthy", error=None
        )
        await db.commit()
        return row.id


async def _row(factory, org_id, connector_id):
    async with factory() as db:
        return await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)


async def _health(factory, org_id, connector_id):
    row = await _row(factory, org_id, connector_id)
    return row.status, row.auth_failures, row.last_error


@pytest.fixture
async def env(tmp_path, monkeypatch):
    """A file database, so the health write uses its own connection, one
    workspace with a Jira connector that syncs tickets (Test found it
    healthy) and an incident of a service that lists it."""
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "integration-test-secret")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sync.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Sync", slug="sync"))
        await db.commit()
    connector_id = await _connector(
        factory,
        org_id,
        kind="jira",
        name="Jira OPS",
        base_url="https://jira.example.test",
        auth_type="pat",
        auth={"email": "ops@example.test", "api_token": "fixture-token"},
        config={
            "ticket_sync_enabled": True,
            "project_key": "OPS",
            "status_map": {"resolved": "Done"},
        },
    )
    async with factory() as db:
        team = Team(org_id=org_id, name="Team", slug="team")
        db.add(team)
        await db.flush()
        service = Service(
            org_id=org_id,
            team_id=team.id,
            name="API",
            slug="api",
            allowed_integration_connector_ids=[str(connector_id)],
        )
        db.add(service)
        await db.flush()
        incident = Incident(
            org_id=org_id,
            title="API down",
            description="Errors on every request",
            status="open",
            priority="P1",
            service_id=service.id,
        )
        db.add(incident)
        await db.commit()
        incident_id = incident.id
    provider = Provider()
    monkeypatch.setitem(registry._ADAPTERS, "jira", _mock(JiraAdapter, provider))
    yield factory, org_id, connector_id, incident_id, provider
    await settle_health_writes()
    await engine.dispose()


async def _link_ticket(factory, org_id, connector_id, incident_id):
    async with factory() as db:
        await TicketSyncStateRepo.upsert(
            db,
            org_id,
            connector_id=connector_id,
            incident_id=incident_id,
            external_ticket_id="OPS-7",
            external_ticket_url=None,
            status_map={},
        )
        await db.commit()


async def _push(factory, org_id, incident_id, status="resolved"):
    await sync_incident_status(
        factory, org_id=org_id, incident_id=incident_id, new_status=status
    )
    await settle_health_writes()


# Ticket sync -----------------------------------------------------------------


async def test_three_rejected_ticket_sync_pushes_mark_the_connector_error(env):
    factory, org_id, connector_id, incident_id, provider = env
    await _link_ticket(factory, org_id, connector_id, incident_id)
    provider.answers = [REJECTED, REJECTED]
    for _ in range(2):
        await _push(factory, org_id, incident_id)
    assert await _health(factory, org_id, connector_id) == ("healthy", 2, None)

    provider.answers = [REJECTED]
    await _push(factory, org_id, incident_id)
    assert await _health(factory, org_id, connector_id) == (
        "error",
        3,
        f"The provider rejected the credential in 3 calls in a row (last: "
        f"{CAUSE}). Check the credential, and press Test once it is fixed.",
    )
    # Each push asked the provider, and none was recorded as synced.
    assert provider.requests == [("GET", "/rest/api/3/issue/OPS-7/transitions")] * 3
    async with factory() as db:
        (state,) = await TicketSyncStateRepo.list_for_incident(db, org_id, incident_id)
        assert state.last_synced_status is None


async def test_a_ticket_sync_push_that_succeeds_starts_the_count_again(env):
    factory, org_id, connector_id, incident_id, provider = env
    await _link_ticket(factory, org_id, connector_id, incident_id)
    provider.answers = [REJECTED, REJECTED, REJECTED]
    for _ in range(3):
        await _push(factory, org_id, incident_id)
    assert (await _health(factory, org_id, connector_id))[:2] == ("error", 3)

    provider.answers = [TRANSITIONS, MOVED]
    await _push(factory, org_id, incident_id)
    # As after a successful tool call: configured until the next Test.
    assert await _health(factory, org_id, connector_id) == ("configured", 0, None)
    async with factory() as db:
        (state,) = await TicketSyncStateRepo.list_for_incident(db, org_id, incident_id)
        assert state.last_synced_status == "resolved"


@pytest.mark.parametrize("answer", [MISSING, SCOPE], ids=["not-found", "scope"])
async def test_ticket_sync_answers_that_say_nothing_about_the_credential(env, answer):
    factory, org_id, connector_id, incident_id, provider = env
    await _link_ticket(factory, org_id, connector_id, incident_id)
    provider.answers = [REJECTED, answer, answer, REJECTED]
    for _ in range(4):
        await _push(factory, org_id, incident_id)
    # Neither counted nor started the count again.
    assert await _health(factory, org_id, connector_id) == ("healthy", 2, None)


async def test_three_rejected_ticket_creations_mark_the_connector_error(env):
    factory, org_id, connector_id, incident_id, provider = env
    provider.answers = [REJECTED, REJECTED, REJECTED]
    for _ in range(3):
        assert (
            await provision_incident_tickets(
                factory, org_id=org_id, incident_id=incident_id
            )
            == 0
        )
        await settle_health_writes()
    status, count, last_error = await _health(factory, org_id, connector_id)
    assert (status, count) == ("error", 3)
    assert f"(last: {CAUSE})" in last_error
    assert provider.requests == [("POST", "/rest/api/3/issue")] * 3


async def test_a_failed_health_write_leaves_the_ticket_sync_as_it_was(env, monkeypatch):
    factory, org_id, connector_id, incident_id, provider = env
    await _link_ticket(factory, org_id, connector_id, incident_id)
    provider.answers = [REJECTED]
    await _push(factory, org_id, incident_id)

    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(IntegrationConnectorRepo, "note_accepted_credential", broken)
    provider.answers = [TRANSITIONS, MOVED]
    await _push(factory, org_id, incident_id)
    async with factory() as db:
        (state,) = await TicketSyncStateRepo.list_for_incident(db, org_id, incident_id)
        assert state.last_synced_status == "resolved"
    assert await _health(factory, org_id, connector_id) == ("healthy", 1, None)


async def test_the_health_write_lands_on_the_connector_of_the_calling_workspace(
    env,
):
    factory, org_id, connector_id, incident_id, provider = env
    await _link_ticket(factory, org_id, connector_id, incident_id)
    other_org = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=other_org, name="Other", slug="other"))
        await db.commit()
    other_id = await _connector(
        factory,
        other_org,
        kind="jira",
        name="Jira OPS",
        base_url="https://jira.example.test",
        auth_type="pat",
        auth={"email": "ops@example.test", "api_token": "fixture-token"},
        config={"ticket_sync_enabled": True, "project_key": "OPS"},
    )
    provider.answers = [REJECTED, REJECTED, REJECTED]
    for _ in range(3):
        await _push(factory, org_id, incident_id)
    assert (await _health(factory, org_id, connector_id))[:2] == ("error", 3)
    assert await _health(factory, other_org, other_id) == ("healthy", 0, None)


# Target reads before an approval (M1-152's pins) ----------------------------

INCIDENT_READ = (
    200,
    {"id": "i1", "page_id": "p1", "status": "investigating", "name": "API down"},
)
PAGE_REJECTED = (401, {"message": "Unauthorized"})


@pytest.fixture
async def pins(env, monkeypatch):
    factory, org_id, _, _, _ = env
    connector_id = await _connector(
        factory,
        org_id,
        kind="statuspage",
        name="Status",
        base_url="https://statuspage.example.test",
        auth_type="api_key",
        auth={"api_key": "fixture-key"},
        config={"page_id": "p1"},
    )
    provider = Provider()
    monkeypatch.setitem(
        registry._ADAPTERS, "statuspage", _mock(StatuspageAdapter, provider)
    )
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    tool = next(
        d.name
        for d in runtime.descriptors
        if d.connector_id == connector_id and d.capability.action == "update_incident"
    )
    action = {
        "tool_name": tool,
        "tool_parameters": {"incident_id": "i1", "status": "identified"},
    }
    return factory, org_id, connector_id, provider, runtime, action


async def _pin(runtime, action):
    try:
        return await runtime.pin_action(action)
    finally:
        await settle_health_writes()


async def test_three_rejected_reads_before_an_approval_mark_the_connector_error(
    pins,
):
    factory, org_id, connector_id, provider, runtime, action = pins
    provider.answers = [PAGE_REJECTED] * 3
    for count in (1, 2, 3):
        with pytest.raises(ApprovalNotAsked, match="Statuspage HTTP 401"):
            await _pin(runtime, action)
        status, failures, _ = await _health(factory, org_id, connector_id)
        assert failures == count
    status, _, last_error = await _health(factory, org_id, connector_id)
    assert status == "error"
    assert "(last: Statuspage HTTP 401: Unauthorized)" in last_error


async def test_a_read_before_an_approval_that_succeeds_starts_the_count_again(pins):
    factory, org_id, connector_id, provider, runtime, action = pins
    provider.answers = [PAGE_REJECTED, PAGE_REJECTED, INCIDENT_READ, PAGE_REJECTED]
    for _ in range(2):
        with pytest.raises(ApprovalNotAsked):
            await _pin(runtime, action)
    pinned = await _pin(runtime, action)
    assert pinned["tool_parameters"]["current_status"] == "investigating"
    assert await _health(factory, org_id, connector_id) == ("healthy", 0, None)
    with pytest.raises(ApprovalNotAsked):
        await _pin(runtime, action)
    assert await _health(factory, org_id, connector_id) == ("healthy", 1, None)


async def test_a_refused_target_says_nothing_about_the_credential(pins):
    factory, org_id, connector_id, provider, runtime, action = pins
    other_page = (200, {**INCIDENT_READ[1], "page_id": "p2"})
    provider.answers = [PAGE_REJECTED, other_page, (404, {"message": "Not found"})]
    for _ in range(3):
        with pytest.raises(ApprovalNotAsked):
            await _pin(runtime, action)
    # A target the read refuses and a 404 neither count nor start the
    # count again, as for a tool call that fails on them.
    assert await _health(factory, org_id, connector_id) == ("healthy", 1, None)


async def test_a_failed_health_write_leaves_the_approval_request_as_it_was(
    pins, monkeypatch
):
    factory, org_id, connector_id, provider, runtime, action = pins

    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(IntegrationConnectorRepo, "note_rejected_credential", broken)
    provider.answers = [PAGE_REJECTED, INCIDENT_READ]
    with pytest.raises(ApprovalNotAsked, match="Statuspage HTTP 401"):
        await _pin(runtime, action)
    pinned = await _pin(runtime, action)
    assert pinned["tool_parameters"]["current_status"] == "investigating"
    assert await _health(factory, org_id, connector_id) == ("healthy", 0, None)
