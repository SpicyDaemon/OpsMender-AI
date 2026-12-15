"""Startup stops the AI sessions no live process runs (EC-D05, M1-239,
M1-270): running or waiting for an approval in a process that shut down in
order and deleted its row, or running with no process recorded, as an
earlier release left them. A session waiting for an approval with no process
recorded (the demo seed's) is left, as before."""

# The app, client and auth fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.db.models import (
    ApprovalRequest,
    Base,
    Incident,
    IncidentComment,
    ModelConfig,
    Organization,
    Service,
    Session,
)
from backend.db.repos import ApprovalRequestRepo, SessionRepo
from backend.services.session_orchestration import (
    admit_session,
    drain_session_queue,
)
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

ORG_ID = uuid.UUID("10000000-0000-0000-0000-000000000023")
# A process that shut down in order: it deleted its row (M1-270).
GONE = uuid.UUID("27000000-0000-0000-0000-00000000600e")

# The incident timeline note for each kind of session the restart stopped.
RUNNING_NOTE = (
    "The app restarted while an AI session was working on this incident, "
    "so the session was stopped. Nothing it was doing was retried."
)
APPROVAL_NOTE = (
    "The app restarted while an AI session on this incident was waiting for "
    "an approval, so the session was stopped and its approval request can no "
    "longer be answered. The action it asked for was not run."
)


async def _notes(db, incident_id) -> list[str]:
    return list(
        (
            await db.execute(
                select(IncidentComment.body).where(
                    IncidentComment.incident_id == incident_id,
                    IncidentComment.source == "lifecycle",
                )
            )
        )
        .scalars()
        .all()
    )


@pytest.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(Organization(id=ORG_ID, name="Restart", slug="restart"))
        await db.commit()
    yield maker
    await engine.dispose()


def _app(factory):
    return SimpleNamespace(
        state=SimpleNamespace(
            session_factory=factory,
            background_tasks=set(),
            session_tasks=set(),
            config=SimpleNamespace(
                deployment=SimpleNamespace(mode="monolith", service_role="all"),
                sessions=SimpleNamespace(
                    approval_warning_seconds=60,
                    approval_hold_ttl_seconds=900,
                ),
            ),
        )
    )


async def _model(db, name):
    model = ModelConfig(
        org_id=ORG_ID,
        name=f"{name}-{uuid.uuid4().hex[:8]}",
        provider="ollama",
        model_id=f"{name}-{uuid.uuid4().hex[:8]}",
        max_concurrent_sessions=1,
        is_default=name == "main",
    )
    db.add(model)
    await db.flush()
    service = Service(
        org_id=ORG_ID,
        team_id=uuid.uuid4(),
        name=f"Restart {name} {uuid.uuid4().hex[:6]}",
        slug=f"restart-{name}-{uuid.uuid4().hex[:8]}",
        priority="P2",
        model_config_ids=[str(model.id)],
    )
    db.add(service)
    await db.flush()
    return model, service


async def _incident(db, service, title):
    incident = Incident(
        org_id=ORG_ID,
        title=title,
        description="restart test",
        priority="P1",
        service_id=service.id,
    )
    db.add(incident)
    await db.flush()
    return incident


async def test_startup_stops_an_orphan_and_frees_its_slot(factory, monkeypatch):
    from backend.services.session_orchestration import (
        INTERRUPTED_SUMMARY,
        release_interrupted_sessions,
    )

    dispatched: list[uuid.UUID] = []

    async def capture_dispatch(_app, session_id):
        dispatched.append(session_id)

    monkeypatch.setattr(
        "backend.services.session_orchestration.dispatch_session_ready",
        capture_dispatch,
    )
    monkeypatch.setattr(
        "backend.services.session_orchestration.schedule_session_chat_event",
        lambda *args, **kwargs: None,
    )
    now = datetime.now(timezone.utc)
    async with factory() as db:
        model, service = await _model(db, "main")
        held_model, held_service = await _model(db, "held")
        cut_off = await _incident(db, service, "Cut off by the restart")
        waiting = await _incident(db, service, "Waiting for capacity")
        approval_incident = await _incident(db, held_service, "Waiting for approval")
        # The process died mid-run: still active, holding the only slot. An
        # earlier release recorded no process.
        orphan = Session(
            org_id=ORG_ID,
            tier=1,
            status="active",
            incident_id=cut_off.id,
            model_config_id=model.id,
            model_provider=model.provider,
            model_id=model.model_id,
        )
        # Waiting in a process that shut down in order.
        held = Session(
            org_id=ORG_ID,
            tier=1,
            status="awaiting_approval",
            incident_id=approval_incident.id,
            model_config_id=held_model.id,
            model_provider=held_model.provider,
            model_id=held_model.model_id,
            runner_id=GONE,
        )
        db.add_all([orphan, held])
        await db.flush()
        approval = ApprovalRequest(
            org_id=ORG_ID,
            session_id=held.id,
            action={"tool": "restart_service"},
            expires_at=now + timedelta(minutes=10),
        )
        db.add(approval)
        queued = await admit_session(
            db, ORG_ID, incident=waiting, tier=0, queue_ttl_seconds=900
        )
        assert queued.queued
        await db.commit()

    app = _app(factory)
    # Before the release the orphan blocks the queue.
    assert await drain_session_queue(app, org_id=ORG_ID) == 0

    # The running session and the one waiting for an approval (M1-239).
    assert await release_interrupted_sessions(factory) == 2
    assert dispatched == []  # nothing is replayed or started
    # Running it again changes nothing and adds no second note.
    assert await release_interrupted_sessions(factory) == 0
    async with factory() as db:
        for session_id in (orphan.id, held.id):
            stopped = await db.get(Session, session_id)
            assert stopped.status == "stopped"
            assert stopped.summary == INTERRUPTED_SUMMARY
            assert stopped.ended_at is not None
        assert await _notes(db, cut_off.id) == [RUNNING_NOTE]
        assert await _notes(db, approval_incident.id) == [APPROVAL_NOTE]
        assert (await db.get(ApprovalRequest, approval.id)).status == "expired"
        # Queued work is left alone.
        assert (await db.get(Session, queued.session.id)).status == "queued"

    assert await drain_session_queue(app, org_id=ORG_ID) == 1
    assert dispatched == [queued.session.id]
    async with factory() as db:
        assert (await db.get(Session, queued.session.id)).status == "active"


async def test_an_orphans_pending_approval_expires_with_it(factory):
    from backend.services.session_orchestration import release_interrupted_sessions

    async with factory() as db:
        orphan = Session(org_id=ORG_ID, tier=1, status="active")
        db.add(orphan)
        await db.flush()
        approval = ApprovalRequest(
            org_id=ORG_ID,
            session_id=orphan.id,
            action={"tool": "restart_service"},
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        db.add(approval)
        await db.commit()

    assert await release_interrupted_sessions(factory) == 1
    async with factory() as db:
        assert (await db.get(Session, orphan.id)).status == "stopped"
        assert (await db.get(ApprovalRequest, approval.id)).status == "expired"


async def test_an_approval_held_session_is_stopped_and_frees_its_slot(
    factory, monkeypatch, caplog
):
    """The run that waited for the answer died with its process, which shut
    down in order, and nothing resumes it: answered, the session would be
    active with no run, holding its slot until the next restart (M1-239,
    M1-270)."""
    from backend.services.session_orchestration import (
        INTERRUPTED_SUMMARY,
        release_interrupted_sessions,
    )

    dispatched: list[uuid.UUID] = []

    async def capture_dispatch(_app, session_id):
        dispatched.append(session_id)

    monkeypatch.setattr(
        "backend.services.session_orchestration.dispatch_session_ready",
        capture_dispatch,
    )
    monkeypatch.setattr(
        "backend.services.session_orchestration.schedule_session_chat_event",
        lambda *args, **kwargs: None,
    )
    async with factory() as db:
        model, service = await _model(db, "main")
        held_incident = await _incident(db, service, "Waiting for approval")
        waiting = await _incident(db, service, "Waiting for capacity")
        held = Session(
            org_id=ORG_ID,
            tier=1,
            status="awaiting_approval",
            incident_id=held_incident.id,
            model_config_id=model.id,
            model_provider=model.provider,
            model_id=model.model_id,
            runner_id=GONE,
        )
        db.add(held)
        await db.flush()
        approval = ApprovalRequest(
            org_id=ORG_ID,
            session_id=held.id,
            action={"tool": "restart_service"},
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        db.add(approval)
        queued = await admit_session(
            db, ORG_ID, incident=waiting, tier=0, queue_ttl_seconds=900
        )
        assert queued.queued
        await db.commit()

    app = _app(factory)
    # Before the release the held session keeps the model's only slot.
    assert await drain_session_queue(app, org_id=ORG_ID) == 0

    with caplog.at_level(
        logging.WARNING, logger="backend.services.session_orchestration"
    ):
        assert await release_interrupted_sessions(factory) == 1
    assert (
        "session.startup_release stopped=1 active=0 awaiting_approval=1" in caplog.text
    )
    async with factory() as db:
        row = await db.get(Session, held.id)
        assert (row.status, row.summary) == ("stopped", INTERRUPTED_SUMMARY)
        assert row.ended_at is not None
        assert (await db.get(ApprovalRequest, approval.id)).status == "expired"
        assert await _notes(db, held_incident.id) == [APPROVAL_NOTE]
        assert (await db.get(Session, queued.session.id)).status == "queued"

    assert await drain_session_queue(app, org_id=ORG_ID) == 1
    assert dispatched == [queued.session.id]


async def test_the_log_line_counts_both_kinds(factory, caplog):
    from backend.services.session_orchestration import release_interrupted_sessions

    async with factory() as db:
        db.add_all(
            [
                Session(org_id=ORG_ID, tier=0, status="active"),
                Session(org_id=ORG_ID, tier=0, status="active", runner_id=GONE),
                Session(
                    org_id=ORG_ID, tier=1, status="awaiting_approval", runner_id=GONE
                ),
                Session(org_id=ORG_ID, tier=0, status="queued"),
            ]
        )
        await db.commit()

    with caplog.at_level(
        logging.WARNING, logger="backend.services.session_orchestration"
    ):
        assert await release_interrupted_sessions(factory) == 3
    assert (
        "session.startup_release stopped=3 active=2 awaiting_approval=1" in caplog.text
    )


async def _waiting_session(factory) -> tuple[uuid.UUID, uuid.UUID]:
    """A session waiting for an approval in a process that shut down in
    order, with its pending request."""
    async with factory() as db:
        session = await SessionRepo.create(
            db, TEST_ORG_ID, tier=1, status="awaiting_approval", runner_id=GONE
        )
        request = await ApprovalRequestRepo.create(
            db,
            TEST_ORG_ID,
            session_id=session.id,
            action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        await db.commit()
        return session.id, request.id


async def test_an_answer_after_the_restart_is_refused_as_after_a_stop(
    client: AsyncClient, app, auth_headers
):
    """An answer to the request is refused as one to a request a person's
    Stop expired, and the session stays stopped (M1-135, M1-239)."""
    from backend.services.session_orchestration import release_interrupted_sessions

    factory = app.state.session_factory
    restarted_session, restarted_request = await _waiting_session(factory)
    stopped_session, stopped_request = await _waiting_session(factory)
    resp = await client.post(f"/sessions/{stopped_session}/stop", headers=auth_headers)
    assert resp.status_code == 200, resp.text

    assert await release_interrupted_sessions(factory) == 1
    async with factory() as db:
        ended_at = (
            await SessionRepo.get_by_id(db, TEST_ORG_ID, restarted_session)
        ).ended_at

    for action, body in (
        ("approve", None),
        ("reject", None),
        ("redirect", {"guidance": "drain the node first"}),
    ):
        after_restart = await client.post(
            f"/approvals/{restarted_request}/{action}", json=body, headers=auth_headers
        )
        after_stop = await client.post(
            f"/approvals/{stopped_request}/{action}", json=body, headers=auth_headers
        )
        assert after_restart.status_code == after_stop.status_code == 409
        assert (
            after_restart.json()["detail"]
            == after_stop.json()["detail"]
            == "Approval request is already expired"
        )
    async with factory() as db:
        row = await SessionRepo.get_by_id(db, TEST_ORG_ID, restarted_session)
        assert (row.status, row.ended_at) == ("stopped", ended_at)
        request = await ApprovalRequestRepo.get_by_id(
            db, TEST_ORG_ID, restarted_request
        )
        assert (request.status, request.resolved_by) == ("expired", None)


# A live process, another app instance (M1-270).
LIVE = uuid.UUID("27000000-0000-0000-0000-0000000011fe")


def _app_config(tmp_path, monkeypatch, url, *, mode="development", role=None):
    from backend.api import deps
    from backend.config_loader import AppConfig

    monkeypatch.setenv("OPSMENDER_DEPLOYMENT_MODE", mode)
    monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    # No target is probed while the app is up.
    monkeypatch.setenv("OPSMENDER_SLA_POLLER_ENABLED", "false")
    if role is None:
        monkeypatch.delenv("OPSMENDER_SERVICE_ROLE", raising=False)
    else:
        monkeypatch.setenv("OPSMENDER_SERVICE_ROLE", role)
    env_file = tmp_path / "restart.env"
    env_file.write_text(
        f"OPSMENDER_JWT_SECRET=restart-test-secret\nOPSMENDER_DATABASE_URL={url}\n",
        encoding="utf-8",
    )
    # The PostgreSQL event bus is not under test; SQLite stands in.
    monkeypatch.setattr(
        "backend.services.incident_events.IncidentEventPublisher",
        lambda database_url: SimpleNamespace(database_url=database_url),
    )
    # The lifespan installs a process-wide session factory; restore it after.
    monkeypatch.setattr(deps, "_session_factory", deps._session_factory)
    return AppConfig.load(env_file)


@pytest.mark.parametrize(
    ("mode", "role", "released"),
    [("development", None, True), ("distributed", "scheduler", False)],
)
async def test_only_a_monolith_startup_releases_orphans(
    tmp_path, monkeypatch, mode, role, released
):
    """Distributed sessions run on workers that may still be up, and no
    process is recorded there. A monolith records itself while it runs and
    deletes its row when it shuts down; it leaves a live process's sessions
    and a waiting session with no process recorded (M1-270)."""
    from backend.api.app import create_app
    from backend.db.models import AppProcess

    url = f"sqlite+aiosqlite:///{(tmp_path / 'restart.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    async with maker() as db:
        db.add(Organization(id=ORG_ID, name="Restart", slug="restart"))
        db.add(AppProcess(id=LIVE, kind="server", started_at=now, last_seen_at=now))
        rows = {
            "orphan": Session(org_id=ORG_ID, tier=1, status="active"),
            "held": Session(
                org_id=ORG_ID, tier=1, status="awaiting_approval", runner_id=GONE
            ),
            "seeded": Session(org_id=ORG_ID, tier=1, status="awaiting_approval"),
            "live running": Session(
                org_id=ORG_ID, tier=1, status="active", runner_id=LIVE
            ),
            "live waiting": Session(
                org_id=ORG_ID, tier=1, status="awaiting_approval", runner_id=LIVE
            ),
        }
        db.add_all(rows.values())
        await db.commit()

    app = create_app(_app_config(tmp_path, monkeypatch, url, mode=mode, role=role))
    async with app.router.lifespan_context(app):
        async with maker() as db:
            processes = dict(
                (await db.execute(select(AppProcess.id, AppProcess.kind))).all()
            )

    async with maker() as db:
        statuses = {
            name: (await db.get(Session, row.id)).status for name, row in rows.items()
        }
        after = (await db.execute(select(AppProcess.id))).scalars().all()
    assert statuses == {
        "orphan": "stopped" if released else "active",
        "held": "stopped" if released else "awaiting_approval",
        "seeded": "awaiting_approval",
        "live running": "active",
        "live waiting": "awaiting_approval",
    }
    # A monolith's row is there while it runs, and gone after its shutdown.
    own = set(processes) - {LIVE}
    assert len(own) == (1 if released else 0)
    assert [processes[i] for i in own] == (["server"] if released else [])
    assert after == [LIVE]
    await engine.dispose()


async def test_the_demo_seeds_waiting_session_survives_a_start(tmp_path, monkeypatch):
    """``scripts/seed_demo.py`` writes its Tier 1 session waiting for an
    approval, with no process recorded, before the server starts: the start
    leaves the session and its request as they are, which
    ``scripts/take_screenshots.mjs`` looks for (M1-270)."""
    from backend.api.app import create_app
    from backend.config_loader import set_env_path
    from scripts import seed_demo

    url = f"sqlite+aiosqlite:///{(tmp_path / 'demo.db').as_posix()}"
    seed_env = tmp_path / "seed.env"
    seed_env.write_text("", encoding="utf-8")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    monkeypatch.setenv("OPSMENDER_BOOTSTRAP_ADMIN_EMAIL", "admin@example.test")
    monkeypatch.setenv("OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD", "DemoSeed123!")
    set_env_path(seed_env)
    try:
        await seed_demo.main()
    finally:
        set_env_path(None)

    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def tier_1() -> tuple[Session, list[str]]:
        async with maker() as db:
            session = (
                await db.execute(
                    select(Session)
                    .join(Incident, Incident.id == Session.incident_id)
                    .where(Incident.external_id == "demo-tier-1")
                )
            ).scalar_one()
            requests = (
                await db.execute(
                    select(ApprovalRequest.status).where(
                        ApprovalRequest.session_id == session.id
                    )
                )
            ).scalars()
            return session, list(requests)

    seeded, seeded_requests = await tier_1()
    assert (seeded.status, seeded.runner_id) == ("awaiting_approval", None)
    assert seeded_requests == ["pending"]

    app = create_app(_app_config(tmp_path, monkeypatch, url))
    async with app.router.lifespan_context(app):
        pass

    started, requests = await tier_1()
    assert (started.id, started.status, started.ended_at) == (
        seeded.id,
        "awaiting_approval",
        None,
    )
    assert requests == ["pending"]
    await engine.dispose()
