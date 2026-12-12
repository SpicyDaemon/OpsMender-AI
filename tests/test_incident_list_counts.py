"""The incident list counts its incidents by status and severity.

M1-181: the dashboard reads "Open incidents", "Critical severity" and the
count beside "Critical, open" from the 200 incidents it loads, so each one
stops at what those 200 hold. Asking the list three more times, once for
each number, runs the whole list response three more times. The list now
answers ``status_severity_counts``: one row for each status and severity
that has incidents, with how many, from one grouped query. Merged
incidents are left out, as they are from the list. The counts follow the
service, team, source, date and search filters, and are the same whatever
the status and severity filters, the limit and the offset.
"""

# ruff: noqa: F811

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import event

from backend.db.models import Organization
from backend.db.repos import IncidentRepo, ServiceRepo, TeamRepo
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

OTHER_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000181")

# (status, severity, how many). Twelve incidents, one of them merged.
MIXED = [
    ("open", "critical", 3),
    ("in_progress", "critical", 2),
    ("resolved", "critical", 1),
    ("open", "high", 2),
    ("open", None, 1),
    ("resolved", "low", 2),
    ("merged", "critical", 1),
]
MIXED_COUNTS = {
    ("open", "critical"): 3,
    ("in_progress", "critical"): 2,
    ("resolved", "critical"): 1,
    ("open", "high"): 2,
    ("open", None): 1,
    ("resolved", "low"): 2,
}


async def _incidents(
    app, rows, *, org_id=TEST_ORG_ID, title="Disk full", updated_at=None, **fields
):
    """``count`` incidents for each (status, severity, count) in rows."""
    async with app.state.session_factory() as db:
        for status, severity, count in rows:
            for _ in range(count):
                incident = await IncidentRepo.create(
                    db,
                    org_id,
                    title=title,
                    description="The volume has no space left",
                    severity=severity,
                    **fields,
                )
                incident.status = status
                if updated_at is not None:
                    incident.updated_at = updated_at
        await db.commit()


async def _list(client, headers, query=""):
    resp = await client.get(f"/incidents?{query}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _counts(data):
    """``{(status, severity): count}``; a pair listed twice fails here."""
    rows = data["status_severity_counts"]
    counts = {(row["status"], row["severity"]): row["count"] for row in rows}
    assert len(counts) == len(rows), rows
    return counts


async def test_the_counts_cover_every_incident_past_the_page(client, app, auth_headers):
    await _incidents(app, MIXED)

    data = await _list(client, auth_headers, "limit=1")

    assert len(data["items"]) == 1
    assert data["total"] == 11
    assert _counts(data) == MIXED_COUNTS
    # With no filter the counts add up to the total.
    assert sum(_counts(data).values()) == data["total"]


async def test_the_counts_answer_the_dashboards_three_numbers(
    client, app, auth_headers
):
    # More open incidents than the 200 the dashboard loads.
    await _incidents(
        app,
        [
            ("open", "critical", 150),
            ("in_progress", "critical", 60),
            ("open", "low", 20),
            ("resolved", "critical", 5),
            ("merged", "critical", 2),
        ],
    )

    data = await _list(client, auth_headers, "limit=200")
    counts = _counts(data)
    active = ("open", "in_progress")

    assert len(data["items"]) == 200
    # "Open incidents", "Critical severity" and "Critical, open".
    assert sum(n for (status, _), n in counts.items() if status in active) == 230
    assert sum(n for (_, severity), n in counts.items() if severity == "critical") == (
        215
    )
    assert counts[("open", "critical")] + counts[("in_progress", "critical")] == 210


async def test_a_merged_incident_is_never_counted(client, app, auth_headers):
    await _incidents(app, MIXED)

    data = await _list(client, auth_headers, "status=merged")

    # The list shows a merged incident to a caller who asks for it; the
    # counts stay those of the list without a status filter.
    assert [item["status"] for item in data["items"]] == ["merged"]
    assert data["total"] == 1
    assert _counts(data) == MIXED_COUNTS


async def test_the_counts_are_the_same_whatever_status_and_severity_are_asked(
    client, app, auth_headers
):
    await _incidents(app, MIXED)

    for query, total in (
        ("status=open&severity=critical&limit=1", 3),
        ("status=open&status=in_progress", 8),
        ("severity=low", 2),
        ("severity=unknown", 11),
        ("limit=2&offset=9", 11),
    ):
        data = await _list(client, auth_headers, query)

        assert data["total"] == total, query
        assert _counts(data) == MIXED_COUNTS, query


async def test_a_status_no_incident_has_lists_nothing_and_still_counts(
    client, app, auth_headers
):
    await _incidents(app, MIXED)

    data = await _list(client, auth_headers, "status=closed")

    assert data["items"] == []
    assert data["total"] == 0
    assert _counts(data) == MIXED_COUNTS


async def test_the_counts_follow_the_service_and_team_filters(
    client, app, auth_headers
):
    async with app.state.session_factory() as db:
        team = await TeamRepo.create(db, TEST_ORG_ID, name="Storage", slug="storage")
        service = await ServiceRepo.create(
            db, TEST_ORG_ID, team_id=team.id, name="Volumes", slug="volumes"
        )
        await db.commit()
    await _incidents(
        app,
        [("open", "critical", 2), ("resolved", "high", 1), ("merged", "high", 1)],
        service_id=service.id,
    )
    await _incidents(app, [("open", "critical", 4), ("open", "medium", 1)])
    mine = {("open", "critical"): 2, ("resolved", "high"): 1}

    for query in (f"service_id={service.id}", f"team_id={team.id}"):
        data = await _list(client, auth_headers, f"{query}&status=open&limit=1")

        assert data["total"] == 2, query
        assert _counts(data) == mine, query


async def test_the_counts_follow_the_search_and_source_filters(
    client, app, auth_headers
):
    await _incidents(app, [("open", "critical", 2), ("resolved", "low", 1)])
    await _incidents(
        app,
        [("open", "high", 3), ("in_progress", "critical", 1)],
        title="Queue backlog",
        external_source="alertmanager",
        external_id="backlog",
    )
    ingested = {("open", "high"): 3, ("in_progress", "critical"): 1}

    for query in ("q=backlog", "source=ingested"):
        data = await _list(client, auth_headers, f"{query}&severity=high")

        assert data["total"] == 3, query
        assert _counts(data) == ingested, query


async def test_the_counts_follow_the_date_filters(client, app, auth_headers):
    now = datetime.now(timezone.utc)
    await _incidents(
        app,
        [("resolved", "critical", 2), ("open", "low", 1)],
        updated_at=now - timedelta(days=3),
    )
    await _incidents(app, [("open", "critical", 4), ("resolved", "high", 1)])
    cut = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    older = {("resolved", "critical"): 2, ("open", "low"): 1}
    newer = {("open", "critical"): 4, ("resolved", "high"): 1}

    before = await _list(client, auth_headers, f"updated_to={cut}&status=open")
    after = await _list(client, auth_headers, f"updated_from={cut}&status=open")

    assert before["total"] == 1
    assert _counts(before) == older
    assert after["total"] == 4
    assert _counts(after) == newer


async def test_another_organizations_incidents_are_not_counted(
    client, app, auth_headers
):
    async with app.state.session_factory() as db:
        db.add(Organization(id=OTHER_ORG_ID, name="Other Org", slug="other-org"))
        await db.commit()
    await _incidents(app, [("open", "critical", 3)], org_id=OTHER_ORG_ID)
    await _incidents(app, [("open", "critical", 1)])

    data = await _list(client, auth_headers)

    assert data["total"] == 1
    assert _counts(data) == {("open", "critical"): 1}


async def test_no_incidents_count_as_an_empty_list(client, app, auth_headers):
    data = await _list(client, auth_headers)

    assert data["total"] == 0
    assert data["status_severity_counts"] == []


async def test_the_rows_come_in_one_order(client, app, auth_headers):
    await _incidents(app, MIXED)

    data = await _list(client, auth_headers)

    # By status, then by severity, an incident with no severity first.
    assert [
        (row["status"], row["severity"]) for row in data["status_severity_counts"]
    ] == [
        ("in_progress", "critical"),
        ("open", None),
        ("open", "critical"),
        ("open", "high"),
        ("resolved", "critical"),
        ("resolved", "low"),
    ]


async def _statements_of_a_list(client, app, headers):
    """The SQL statements one ``GET /incidents?limit=200`` runs."""
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        await _list(client, headers, "limit=200")
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return statements


async def test_the_counts_cost_one_statement_however_many_incidents(
    client, app, auth_headers
):
    await _incidents(app, [("open", "critical", 1)])
    few = await _statements_of_a_list(client, app, auth_headers)
    await _incidents(app, MIXED)
    many = await _statements_of_a_list(client, app, auth_headers)

    grouped = [s for s in many if "GROUP BY" in s.upper() and "incidents" in s]
    assert len(grouped) == 1, many
    assert len(many) == len(few)
