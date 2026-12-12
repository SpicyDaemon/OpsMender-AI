"""The incident list's counts by status and severity, and its total.

M1-181: the dashboard's "Open incidents" and "Critical, open" counted among
the 200 most recently updated incidents it asks for. The list now carries
``status_severity_counts``, ``{status: {severity: count}}`` of the incidents
its other filters match, from one grouped COUNT, whatever its status and
severity filters, as the approvals list's ``status_counts`` are whatever its
status filter. Merged incidents are counted only when the status filter
names them, as they are listed only then. ``total`` is taken from these
counts, so a list request makes no count query of its own.
"""

# ruff: noqa: F811

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import event

from backend.api.auth import create_access_token
from backend.db.models import Incident, Organization, Service, Team
from backend.db.repos import UserRepo
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

OTHER_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000182")


async def _incidents(app, rows, *, org_id=TEST_ORG_ID, **fields):
    """One incident for each (status, severity) in rows."""
    async with app.state.session_factory() as db:
        for status, severity in rows:
            db.add(
                Incident(
                    org_id=org_id,
                    title=fields.get("title", "Disk filling up"),
                    description="d",
                    status=status,
                    severity=severity,
                    **{k: v for k, v in fields.items() if k != "title"},
                )
            )
        await db.commit()


async def _headers(app, role) -> dict[str, str]:
    async with app.state.session_factory() as db:
        user = await UserRepo.create(
            db,
            username=f"incident-count-{role}",
            email=f"incident-count-{role}@test.com",
            password_hash="x",
            role=role,
        )
        user.primary_org_id = TEST_ORG_ID
        await db.commit()
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role)}"}


async def _list(client, headers, query=""):
    resp = await client.get(f"/incidents?{query}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _grouped(items) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for (status, severity), n in Counter(
        (item["status"], item["severity"] or "none") for item in items
    ).items():
        counts.setdefault(status, {})[severity] = n
    return counts


SEEDED = (
    [("open", "high")] * 150
    + [("in_progress", "critical")] * 60
    + [("resolved", "critical")] * 20
    + [("resolved", None)] * 5
    + [("merged", "critical")] * 3
)
COUNTS = {
    "open": {"high": 150},
    "in_progress": {"critical": 60},
    "resolved": {"critical": 20, "none": 5},
}


async def test_the_counts_hold_every_incident_past_the_page(client, app, auth_headers):
    # What the dashboard asks: the 200 most recently updated, with the counts.
    await _incidents(app, SEEDED)

    data = await _list(client, auth_headers, "limit=200")

    assert len(data["items"]) == 200
    assert data["total"] == 235
    # Merged incidents are left out, as they are from the rows.
    assert data["status_severity_counts"] == COUNTS


async def test_the_counts_are_the_same_whatever_the_status_and_severity_filters(
    client, app, auth_headers
):
    await _incidents(app, SEEDED)

    for query, total in (
        ("status=resolved&limit=1", 25),
        ("severity=critical&limit=1", 80),
        ("status=open&status=in_progress&severity=critical&limit=1", 60),
        ("severity=low&limit=1", 0),
        # An all-unknown status lists nothing; the counts stay.
        ("status=closed&limit=1", 0),
        # An unknown severity is dropped, so it filters nothing.
        ("severity=unknown&limit=1", 235),
        # Near the end of the list: the total is not the rows left.
        ("limit=2&offset=233", 235),
    ):
        data = await _list(client, auth_headers, query)

        assert data["total"] == total, query
        assert data["status_severity_counts"] == COUNTS, query


async def test_merged_incidents_are_counted_only_when_the_status_filter_names_them(
    client, app, auth_headers
):
    await _incidents(app, SEEDED)
    with_merged = {**COUNTS, "merged": {"critical": 3}}

    merged = await _list(client, auth_headers, "status=merged&limit=200")
    open_or_merged = await _list(client, auth_headers, "status=open&status=merged")

    assert (len(merged["items"]), merged["total"]) == (3, 3)
    assert merged["status_severity_counts"] == with_merged
    assert open_or_merged["total"] == 153
    assert open_or_merged["status_severity_counts"] == with_merged


async def test_the_total_and_counts_match_the_rows_for_every_filter(
    client, app, auth_headers
):
    async with app.state.session_factory() as db:
        team = Team(org_id=TEST_ORG_ID, name="Platform", slug="platform")
        other_team = Team(org_id=TEST_ORG_ID, name="Data", slug="data")
        db.add_all([team, other_team])
        await db.flush()
        service = Service(org_id=TEST_ORG_ID, team_id=team.id, name="API", slug="api")
        db.add(service)
        await db.commit()
    old = datetime.now(timezone.utc) - timedelta(days=3)
    await _incidents(app, [("open", "critical"), ("resolved", "low")] * 3)
    await _incidents(
        app,
        [("open", "high"), ("in_progress", "critical"), ("resolved", None)],
        service_id=service.id,
    )
    await _incidents(
        app, [("open", "critical"), ("merged", "high")], team_id=other_team.id
    )
    await _incidents(
        app,
        [("in_progress", "medium"), ("open", "critical")],
        external_source="alerts",
        title="Database down",
    )
    await _incidents(app, [("resolved", "critical"), ("open", "low")], updated_at=old)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    for query in (
        "",
        "status=open",
        "status=open&status=in_progress",
        "severity=critical",
        "severity=critical&severity=low",
        "status=resolved&severity=high",
        f"service_id={service.id}",
        f"team_id={team.id}",
        f"team_id={other_team.id}&severity=critical",
        "source=manual",
        "source=ingested&status=open",
        "q=database",
        "updated_from=" + since.replace("+", "%2B"),
    ):
        data = await _list(client, auth_headers, f"{query}&limit=200")
        unfiltered = re.sub(r"(^|&)(status|severity)=[^&]*", "", query)
        others = await _list(client, auth_headers, f"{unfiltered}&limit=200")

        assert data["total"] == len(data["items"]), query
        assert data["status_severity_counts"] == _grouped(others["items"]), query


async def test_every_role_is_given_the_workspaces_counts_and_no_others(
    client, app, auth_headers
):
    # The incident list shows every role the whole workspace (no team
    # scoping) and nothing of another.
    async with app.state.session_factory() as db:
        db.add(Organization(id=OTHER_ORG_ID, name="Other Org", slug="other-org"))
        await db.commit()
    await _incidents(app, [("open", "critical")] * 7, org_id=OTHER_ORG_ID)
    await _incidents(app, [("open", "critical")] * 2 + [("resolved", "low")])

    for headers in (
        auth_headers,
        await _headers(app, "operator"),
        await _headers(app, "viewer"),
    ):
        data = await _list(client, headers, "limit=1")

        assert data["total"] == 3
        assert data["status_severity_counts"] == {
            "open": {"critical": 2},
            "resolved": {"low": 1},
        }


async def test_the_counts_are_one_grouped_count_with_the_lists_own_filter(
    client, app, auth_headers
):
    await _incidents(app, SEEDED)
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        text = " ".join(statement.split())
        if re.search(r"\bFROM incidents\b", text):
            statements.append(text)

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        await _list(client, auth_headers, "limit=200")
    finally:
        event.remove(engine, "before_cursor_execute", record)

    # The grouped count and the page's rows; no count query besides.
    assert len(statements) == 2, statements
    counts, rows = statements
    assert counts.startswith("SELECT incidents.status, incidents.severity, count(*)")
    assert counts.endswith(" GROUP BY incidents.status, incidents.severity")

    def where(text):
        return text.split(" WHERE ", 1)[1].split(" GROUP BY ")[0].split(" ORDER BY ")[0]

    assert where(counts) == where(rows)


async def test_no_incidents_count_as_empty(client, app, auth_headers):
    data = await _list(client, auth_headers)

    assert data == {"items": [], "total": 0, "status_severity_counts": {}}


async def test_the_counts_follow_the_date_filters(client, app, auth_headers):
    now = datetime.now(timezone.utc)
    await _incidents(
        app,
        [("resolved", "critical")] * 2 + [("open", "low")],
        updated_at=now - timedelta(days=3),
    )
    await _incidents(app, [("open", "critical")] * 4 + [("resolved", "high")])
    cut = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    before = await _list(client, auth_headers, f"updated_to={cut}&status=open")
    after = await _list(client, auth_headers, f"updated_from={cut}&status=open")

    assert before["total"] == 1
    assert before["status_severity_counts"] == {
        "resolved": {"critical": 2},
        "open": {"low": 1},
    }
    assert after["total"] == 4
    assert after["status_severity_counts"] == {
        "open": {"critical": 4},
        "resolved": {"high": 1},
    }


async def test_the_counts_follow_the_search_and_source_filters(
    client, app, auth_headers
):
    await _incidents(app, [("open", "critical")] * 2 + [("resolved", "low")])
    await _incidents(
        app,
        [("open", "high")] * 3 + [("in_progress", "critical")],
        title="Queue stalled",
        external_source="monitoring",
        external_id="backlog-17",
    )
    ingested = {"open": {"high": 3}, "in_progress": {"critical": 1}}

    # The search finds them by their external id alone.
    for query in ("q=backlog", "source=ingested"):
        data = await _list(client, auth_headers, f"{query}&severity=high")

        assert data["total"] == 3, query
        assert data["status_severity_counts"] == ingested, query


async def _statements_of_a_list(client, app, headers):
    """The SQL statements one ``GET /incidents?limit=200`` runs."""
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        await _list(client, headers, "limit=200")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return statements


async def test_the_counts_cost_one_statement_however_many_incidents(
    client, app, auth_headers
):
    await _incidents(app, [("open", "critical")])
    few = await _statements_of_a_list(client, app, auth_headers)
    await _incidents(
        app,
        [("open", "critical")] * 3
        + [("in_progress", "critical")] * 2
        + [("resolved", "critical"), ("open", None), ("merged", "critical")]
        + [("open", "high")] * 2
        + [("resolved", "low")] * 2,
    )
    many = await _statements_of_a_list(client, app, auth_headers)

    grouped = [s for s in many if "GROUP BY" in s.upper() and "incidents" in s]
    assert len(grouped) == 1, many
    assert len(many) == len(few)
