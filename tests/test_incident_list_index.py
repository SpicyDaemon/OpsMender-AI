"""M1-255: indexes for the incident list.

Every ``GET /incidents`` runs two statements over a workspace's incidents:
its page, newest update first, with a limit, and one count grouped by status
and severity (M1-181). ``ix_incidents_org_updated_created`` gives the page
in its order and ``ix_incidents_org_status_severity`` holds every column of
the count. The migration ``66f330764b86`` adds both to a table with rows,
changing none, and its downgrade drops them; a database built from the
models has the same two. On SQLite the planner reads the page through the
first and the count from the second alone. The plans on PostgreSQL are not
tested here.
"""

# ruff: noqa: F811

from __future__ import annotations

import importlib
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event

from backend.api.health import migration_head
from backend.db.models import Base, Incident, Organization
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

MIGRATION = "backend.db.migrations.versions.66f330764b86_incident_list_indexes"
PAGE_INDEX = "ix_incidents_org_updated_created"
COUNT_INDEX = "ix_incidents_org_status_severity"
INDEX_SQL = {
    PAGE_INDEX: (
        f"CREATE INDEX {PAGE_INDEX} ON incidents (org_id, updated_at, created_at)"
    ),
    COUNT_INDEX: f"CREATE INDEX {COUNT_INDEX} ON incidents (org_id, status, severity)",
}
FINGERPRINT_INDEX = "ix_incidents_external_fingerprint"
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
ORGS = [uuid.UUID(int=0x255000 + n) for n in range(2)]
ROWS = [
    ("open", "critical"),
    ("in_progress", "high"),
    ("resolved", "low"),
    ("merged", None),
    ("open", None),
]


# ---------------------------------------------------------------------------
# The migration on SQLite
# ---------------------------------------------------------------------------


@pytest.fixture
def before(tmp_path):
    """A database as the release before left it: every table, without the
    two indexes."""
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'before.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for name in INDEX_SQL:
            connection.exec_driver_sql(f"DROP INDEX {name}")
    yield engine
    engine.dispose()


def _fill(engine) -> None:
    with engine.begin() as connection:
        for n, org_id in enumerate(ORGS):
            connection.execute(
                Organization.__table__.insert().values(
                    id=org_id, name=f"Workspace {n}", slug=f"workspace-{n}"
                )
            )
            connection.execute(
                Incident.__table__.insert(),
                [
                    {
                        "id": uuid.UUID(int=0x255100 + 16 * n + i),
                        "org_id": org_id,
                        "title": f"Incident {n}-{i}",
                        "description": "Disk filling up",
                        "status": status,
                        "severity": severity,
                        "created_at": T0 + timedelta(minutes=i),
                        "updated_at": T0 + timedelta(minutes=10 - i),
                    }
                    for i, (status, severity) in enumerate(ROWS)
                ],
            )


def _migrate(engine, monkeypatch, step: str) -> None:
    module = importlib.import_module(MIGRATION)
    with engine.begin() as connection:
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(connection))
        )
        getattr(module, step)()


def _indexes(engine) -> dict[str, str]:
    """The incidents table's declared indexes, by name, as SQLite holds them."""
    with engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'incidents' AND sql IS NOT NULL"
            )
        )
        return dict(rows.all())


def _incidents(engine) -> list[dict]:
    with engine.connect() as connection:
        rows = connection.execute(
            sa.select(Incident.__table__).order_by(Incident.id)
        ).mappings()
        return [dict(row) for row in rows]


def test_the_migration_follows_the_last_one_and_is_the_head():
    module = importlib.import_module(MIGRATION)

    assert module.down_revision == "89d04b399d90"
    assert migration_head() == module.revision == "66f330764b86"


def test_the_upgrade_adds_the_indexes_to_a_table_with_rows(before, monkeypatch):
    _fill(before)
    rows = _incidents(before)
    assert len(rows) == len(ORGS) * len(ROWS)
    assert _indexes(before).keys() == {FINGERPRINT_INDEX}

    _migrate(before, monkeypatch, "upgrade")

    indexes = _indexes(before)
    assert {name: indexes.get(name) for name in INDEX_SQL} == INDEX_SQL
    assert FINGERPRINT_INDEX in indexes
    assert _incidents(before) == rows


def test_the_models_build_the_indexes_the_migration_builds(
    before, tmp_path, monkeypatch
):
    built = sa.create_engine(f"sqlite:///{(tmp_path / 'built.db').as_posix()}")
    Base.metadata.create_all(built)
    try:
        _migrate(before, monkeypatch, "upgrade")

        assert _indexes(built) == _indexes(before)
        assert _indexes(built).keys() == {FINGERPRINT_INDEX, *INDEX_SQL}
    finally:
        built.dispose()


def test_the_downgrade_drops_what_the_upgrade_adds(before, monkeypatch):
    _fill(before)
    rows = _incidents(before)
    _migrate(before, monkeypatch, "upgrade")

    _migrate(before, monkeypatch, "downgrade")

    assert _indexes(before).keys() == {FINGERPRINT_INDEX}
    assert _incidents(before) == rows
    # And the upgrade runs again on the downgraded table.
    _migrate(before, monkeypatch, "upgrade")
    assert _indexes(before).keys() == {FINGERPRINT_INDEX, *INDEX_SQL}


# ---------------------------------------------------------------------------
# The list's two statements, as the planner reads them on SQLite
# ---------------------------------------------------------------------------


async def _statements(client, app, headers, query: str) -> dict[str, tuple]:
    """The count and the page one ``GET /incidents`` runs, with their
    parameters."""
    seen: list[tuple] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if re.search(r"\bFROM incidents\b", statement):
            seen.append((statement, parameters))

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = await client.get(f"/incidents?{query}", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert response.json()["total"] > 0
    assert len(seen) == 2, seen
    count, page = seen
    assert "GROUP BY" in count[0] and "ORDER BY" in page[0]
    return {"count": count, "page": page}


async def _plan(app, statement: str, parameters) -> list[str]:
    async with app.state.engine.connect() as connection:
        rows = await connection.exec_driver_sql(
            "EXPLAIN QUERY PLAN " + statement, parameters
        )
        return [row[3] for row in rows.all()]


@pytest.mark.parametrize(
    "query",
    [
        # The dashboard and the Incidents page as they open.
        "limit=200",
        # The dashboard's request for the critical open incidents.
        "status=open&status=in_progress&severity=critical&limit=4",
    ],
)
async def test_the_list_reads_through_the_indexes(client, app, auth_headers, query):
    async with app.state.session_factory() as db:
        for i, (status, severity) in enumerate(ROWS):
            db.add(
                Incident(
                    org_id=TEST_ORG_ID,
                    title=f"Incident {i}",
                    description="Disk filling up",
                    status=status,
                    severity=severity,
                )
            )
        await db.commit()
    statements = await _statements(client, app, auth_headers, query)

    count = await _plan(app, *statements["count"])
    page = await _plan(app, *statements["page"])

    # The count reads the index alone, already in its groups' order.
    assert any(f"USING COVERING INDEX {COUNT_INDEX} " in line for line in count)
    assert not any("TEMP B-TREE" in line for line in count), count
    # The page reads one of the two, never the whole table.
    assert any(
        re.search(rf"USING INDEX ({PAGE_INDEX}|{COUNT_INDEX}) ", line) for line in page
    ), page
    if query == "limit=200":
        # In the page's order: no sort.
        assert any(f"USING INDEX {PAGE_INDEX} " in line for line in page), page
        assert not any("TEMP B-TREE" in line for line in page), page
