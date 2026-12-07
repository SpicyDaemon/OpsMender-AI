"""The frontend role tests' table of who may call each GET route matches the server.

``frontend/test/route-roles.json`` lists, for each signed-in GET route, the
roles the server lets through. The dashboard's role tests answer every request
from it and refuse with 403 what the role may not call, so a page that asks for
data its user's role cannot read fails a test. This keeps that table true to
the routes' ``require_role`` checks: a role check that changes, or a route that
goes away, fails here until the table follows.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from backend.api.app import create_app
from backend.config_loader import set_env_path

TABLE = Path(__file__).resolve().parents[1] / "frontend" / "test" / "route-roles.json"
EVERY_ROLE = ["admin", "operator", "viewer"]


def _allowed_roles(route: APIRoute) -> list[str] | None:
    """The roles the route admits, or ``None`` when it needs no sign-in."""
    signed_in = False
    allowed: set[str] | None = None
    pending = [route.dependant]
    while pending:
        dependant = pending.pop()
        call = dependant.call
        if getattr(call, "__name__", "") == "get_current_user":
            signed_in = True
        if getattr(call, "__name__", "") == "_checker" and call.__closure__:
            for cell in call.__closure__:
                if isinstance(cell.cell_contents, tuple):
                    roles = set(cell.cell_contents)
                    allowed = roles if allowed is None else allowed & roles
        pending.extend(dependant.dependencies)
    if allowed is not None:
        return [role for role in EVERY_ROLE if role in allowed]
    return list(EVERY_ROLE) if signed_in else None


@pytest.fixture
def get_routes(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPSMENDER_JWT_SECRET=test-secret\n")
    set_env_path(env)
    try:
        app = create_app()
    finally:
        set_env_path(None)
    return {
        route.path: route
        for route in app.routes
        if isinstance(route, APIRoute) and "GET" in route.methods
    }


def test_every_table_entry_matches_the_server_role_check(get_routes):
    entries = json.loads(TABLE.read_text())["routes"]
    assert entries, "the table lists no routes"
    mismatched = []
    for entry in entries:
        route = get_routes.get(entry["path"])
        actual = _allowed_roles(route) if route else "no such GET route"
        if actual != entry["roles"]:
            mismatched.append((entry["path"], entry["roles"], actual))
    assert mismatched == []


def test_the_table_names_each_route_once(get_routes):
    paths = [entry["path"] for entry in json.loads(TABLE.read_text())["routes"]]
    assert len(paths) == len(set(paths))


def test_the_checks_the_card_rests_on(get_routes):
    # What a viewer and an operator may read, as the dashboard relies on it.
    assert _allowed_roles(get_routes["/auth/users"]) == ["admin", "operator"]
    assert _allowed_roles(get_routes["/config"]) == ["admin", "operator"]
    assert _allowed_roles(get_routes["/sessions/{session_id}"]) == ["admin", "operator"]
    assert _allowed_roles(get_routes["/bot-connectors"]) == ["admin"]
    assert _allowed_roles(get_routes["/teams/{team_id}/on-call-calendar"]) == EVERY_ROLE
