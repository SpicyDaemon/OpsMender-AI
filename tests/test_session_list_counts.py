"""The sessions list's total counts every session that matches its filter.

M1-181: the dashboard's "Active AI sessions" card asks the list for 25
active and 25 waiting sessions and showed the number of rows it got back,
because the route set ``total`` to the number of sessions in the answer.
With 132 sessions waiting for approval the card said 25. ``total`` is now
the number of sessions that match the status filter in the caller's
workspace, whatever the page's ``limit`` and ``offset``, counted by one
COUNT with the list's own WHERE.
"""

# ruff: noqa: F811

from __future__ import annotations

import uuid

from sqlalchemy import event

from backend.api.auth import create_access_token
from backend.db.models import Organization
from backend.db.repos import SessionRepo, UserRepo
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

OTHER_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000181")


async def _sessions(app, statuses, *, org_id=TEST_ORG_ID):
    """One session for each entry in statuses."""
    async with app.state.session_factory() as db:
        for status in statuses:
            await SessionRepo.create(db, org_id, tier=1, status=status)
        await db.commit()


async def _operator_headers(app) -> dict[str, str]:
    async with app.state.session_factory() as db:
        operator = await UserRepo.create(
            db,
            username="session-count-operator",
            email="session-count-operator@test.com",
            password_hash="x",
            role="operator",
        )
        operator.primary_org_id = TEST_ORG_ID
        await db.commit()
    token = create_access_token(operator.id, operator.role)
    return {"Authorization": f"Bearer {token}"}


async def _list(client, headers, query):
    resp = await client.get(f"/sessions?{query}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_the_total_counts_every_waiting_session_past_the_page(
    client, app, auth_headers
):
    # What the dashboard asks: 25 waiting sessions and the total.
    await _sessions(app, ["awaiting_approval"] * 132)

    data = await _list(client, auth_headers, "status_filter=awaiting_approval&limit=25")
    active = await _list(client, auth_headers, "status_filter=active&limit=25")

    assert len(data["items"]) == 25
    assert data["total"] == 132
    assert active == {"items": [], "total": 0}


async def test_each_status_filter_counts_its_own_sessions(client, app, auth_headers):
    counts = {
        "queued": 2,
        "active": 3,
        "awaiting_approval": 4,
        "completed": 5,
        "failed": 6,
        "timed_out": 7,
        "stopped": 8,
    }
    await _sessions(
        app, [status for status, count in counts.items() for _ in range(count)]
    )

    for status, count in counts.items():
        data = await _list(client, auth_headers, f"status_filter={status}&limit=1")

        assert len(data["items"]) == 1
        assert data["items"][0]["status"] == status
        assert data["total"] == count, status

    everything = await _list(client, auth_headers, "limit=1")
    assert len(everything["items"]) == 1
    assert everything["total"] == sum(counts.values())


async def test_a_status_no_session_has_lists_nothing_and_totals_zero(
    client, app, auth_headers
):
    await _sessions(app, ["active", "failed"])

    # An empty status is a status too: no session has it.
    for query in ("status_filter=unknown", "status_filter="):
        assert await _list(client, auth_headers, query) == {"items": [], "total": 0}


async def test_every_page_of_a_list_reports_the_same_total(client, app, auth_headers):
    await _sessions(app, ["failed"] * 5 + ["active"] * 2)

    pages = [
        await _list(
            client, auth_headers, f"status_filter=failed&limit=2&offset={offset}"
        )
        for offset in (0, 2, 4, 6)
    ]

    assert [len(page["items"]) for page in pages] == [2, 2, 1, 0]
    assert [page["total"] for page in pages] == [5, 5, 5, 5]
    # The pages hold each failed session once.
    ids = [item["id"] for page in pages for item in page["items"]]
    assert len(set(ids)) == 5


async def test_an_operator_is_given_the_same_total_as_an_admin(
    client, app, auth_headers
):
    # The list shows an operator every session of the workspace, as it does
    # an admin (a viewer is refused: tests/test_role_access.py), so the
    # count does too.
    await _sessions(app, ["awaiting_approval"] * 30 + ["active"] * 3)
    operator = await _operator_headers(app)

    for headers in (auth_headers, operator):
        waiting = await _list(
            client, headers, "status_filter=awaiting_approval&limit=25"
        )
        everything = await _list(client, headers, "limit=10")

        assert (len(waiting["items"]), waiting["total"]) == (25, 30)
        assert (len(everything["items"]), everything["total"]) == (10, 33)


async def test_another_organizations_sessions_are_not_counted(
    client, app, auth_headers
):
    async with app.state.session_factory() as db:
        db.add(Organization(id=OTHER_ORG_ID, name="Other Org", slug="other-org"))
        await db.commit()
    await _sessions(app, ["awaiting_approval"] * 3, org_id=OTHER_ORG_ID)
    await _sessions(app, ["awaiting_approval"] * 4)
    operator = await _operator_headers(app)

    for headers in (auth_headers, operator):
        waiting = await _list(
            client, headers, "status_filter=awaiting_approval&limit=2"
        )
        everything = await _list(client, headers, "limit=2")

        assert waiting["total"] == 4
        assert everything["total"] == 4
        assert len(everything["items"]) == 2


async def test_the_total_is_one_count_with_the_lists_own_filter(
    client, app, auth_headers
):
    await _sessions(app, ["awaiting_approval"] * 3 + ["active"])
    statements: list[tuple[str, tuple]] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        text = " ".join(statement.split())
        if " FROM sessions" in text:
            statements.append((text, tuple(parameters)))

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        data = await _list(
            client, auth_headers, "status_filter=awaiting_approval&limit=2"
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert data["total"] == 3
    # One statement loads the page's rows and one counts; nothing else reads
    # the table.
    assert len(statements) == 2, statements
    (rows, row_params), (count, count_params) = statements
    assert not rows.startswith("SELECT count(")
    assert rows.endswith("LIMIT ? OFFSET ?")
    assert count.startswith("SELECT count(*) AS count_1 FROM sessions WHERE ")

    def where(text):
        return text.split(" WHERE ", 1)[1].split(" ORDER BY ", 1)[0]

    assert where(count) == where(rows)
    assert count_params == row_params[: len(count_params)]
    assert row_params[len(count_params) :] == (2, 0)
