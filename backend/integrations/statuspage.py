"""Statuspage component and incident integration adapter."""

from __future__ import annotations

from typing import Any

from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    unpinned,
)
from backend.integrations.http import (
    bounded,
    connector_http_client,
    HttpClientFactory,
    default_http_client,
    path_segment,
    required,
    response_error,
)
from backend.integrations.probe import probe
from backend.integrations.registry import register_adapter


class StatuspageAdapter(IntegrationAdapter):
    kind = "statuspage"
    capabilities = (
        IntegrationCapability("test_connection", "Validate status-page access."),
        IntegrationCapability("list_components", "List page components."),
        IntegrationCapability("list_incidents", "List page incidents."),
        IntegrationCapability("get_incident", "Read an incident."),
        # A public post that can notify every subscriber of the page
        # (M1-152): destructive, always asked, and quiet unless asked.
        IntegrationCapability(
            "create_incident",
            "Create a public status incident on the configured page. "
            "Subscribers are notified only with deliver_notifications true.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
            customer_facing=True,
        ),
        # A follow-up or the close of a public incident (M1-195): the same
        # posture as the post. The incident is read before anyone is asked.
        IntegrationCapability(
            "update_incident",
            "Post an update to a public status incident on the configured "
            "page, with a new status (investigating, identified, monitoring, "
            "or resolved to close it) and an optional body. Subscribers are "
            "notified only with deliver_notifications true.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
            customer_facing=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        return (connector.base_url or "https://api.statuspage.io/v1").rstrip("/")

    @staticmethod
    def _headers(auth: dict[str, Any]) -> dict[str, str]:
        token = required(auth.get("api_key") or auth.get("token"), "api_key")
        return {"Authorization": f"OAuth {token}", "Content-Type": "application/json"}

    @staticmethod
    def _page(connector: IntegrationConnector, page_id=None) -> str:
        return required(page_id or connector.config.get("page_id"), "page_id")

    async def _request(self, connector, auth, method, path, **kwargs):
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=self._headers(auth),
                **kwargs,
            )
        return (
            (None, response_error("Statuspage", response))
            if response.status_code >= 400
            else (response, None)
        )

    def _path(self, connector, page_id, suffix):
        return (
            f"/pages/{path_segment(self._page(connector, page_id), 'page_id')}{suffix}"
        )

    async def test_connection(self, connector, auth):
        page = self._page(connector)
        # The pages the key manages prove the key; then the page (M1-151).
        _, failure = await probe(
            "Statuspage",
            self._request(connector, auth, "GET", "/pages"),
            expect=lambda body: isinstance(body, list),
            # A key that may not list pages (403) is left to the page read.
            limited="refusal",
        )
        if failure:
            return failure
        _, failure = await probe(
            "Statuspage",
            self._request(connector, auth, "GET", self._path(connector, None, "")),
            expect="id",
            scope=f"page '{page}'",
        )
        return failure or IntegrationResult.success(
            detail=f"Statuspage accepted the key for page {page}."
        )

    async def list_components(self, connector, auth, page_id: str | None = None):
        response, failure = await self._request(
            connector, auth, "GET", self._path(connector, page_id, "/components")
        )
        return failure or IntegrationResult.success(components=response.json())

    async def list_incidents(self, connector, auth, page_id: str | None = None):
        response, failure = await self._request(
            connector, auth, "GET", self._path(connector, page_id, "/incidents")
        )
        return failure or IntegrationResult.success(incidents=response.json())

    async def get_incident(
        self, connector, auth, incident_id: str, page_id: str | None = None
    ):
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            self._path(
                connector,
                page_id,
                f"/incidents/{path_segment(incident_id, 'incident_id')}",
            ),
        )
        return failure or IntegrationResult.success(incident=response.json())

    async def create_incident(
        self,
        connector,
        auth,
        name: str,
        body: str,
        page_id: str | None = None,
        status: str = "investigating",
        impact_override: str | None = None,
        component_ids: list[str] | None = None,
        deliver_notifications: bool = False,
    ):
        configured = str(connector.config.get("page_id") or "").strip()
        if page_id and configured and str(page_id).strip() != configured:
            # A public post goes to the connector's own page only (M1-152).
            return IntegrationResult.failure(
                f"statuspage.create_incident posts only to the configured page "
                f"'{configured}', not '{str(page_id)[:80]}'."
            )
        incident: dict[str, Any] = {
            "name": required(name, "name"),
            "body": required(body, "body"),
            "status": status,
            "deliver_notifications": bool(deliver_notifications),
        }
        if impact_override:
            incident["impact_override"] = impact_override
        if component_ids:
            incident["component_ids"] = component_ids
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            self._path(connector, page_id, "/incidents"),
            json={"incident": incident},
        )
        return failure or IntegrationResult.success(incident=response.json())

    async def update_incident(
        self,
        connector,
        auth,
        incident_id: str,
        status: str,
        body: str | None = None,
        deliver_notifications: bool = False,
        current_status: str | None = None,
        incident_name: str | None = None,
        configured_page_id: str | None = None,
    ):
        refused = _update_refusal(status, body)
        if refused:
            return refused
        if not current_status:
            return unpinned("statuspage.update_incident", "incident's status")
        # Read again just before the update: still an open incident of the
        # page the approver saw, in the status the approver saw.
        incident, failure = await self._incident(
            connector, auth, incident_id, requested=status
        )
        if failure:
            return failure
        page = str(connector.config.get("page_id") or "").strip()
        if configured_page_id and str(configured_page_id) != page:
            return IntegrationResult.failure(
                f"The connector's page is now '{page}', not "
                f"'{str(configured_page_id)[:80]}' as approved; the incident "
                "was not updated."
            )
        if incident["status"] != current_status:
            return IntegrationResult.failure(
                f"Incident {str(incident_id)[:80]} is now '{incident['status']}', "
                f"not '{str(current_status)[:40]}' as approved; it was not updated."
            )
        refused = _unchanged_refusal(status, body, incident["status"])
        if refused:
            return refused
        # Statuspage notifies subscribers of an update unless told not to,
        # so the flag is always sent (M1-195).
        update: dict[str, Any] = {
            "status": status,
            "deliver_notifications": bool(deliver_notifications),
        }
        if body:
            update["body"] = body
        response, failure = await self._request(
            connector,
            auth,
            "PATCH",
            self._path(
                connector,
                None,
                f"/incidents/{path_segment(incident_id, 'incident_id')}",
            ),
            json={"incident": update},
        )
        return failure or IntegrationResult.success(incident=response.json())

    async def pin_update_incident(
        self,
        connector,
        auth,
        incident_id: str,
        status: str,
        body: str | None = None,
        deliver_notifications: bool = False,
        **_: Any,
    ):
        """The page, the incident's status and name, read before the
        approval (M1-195), and whether subscribers will be told, so the
        approver sees them. An incident of another page, a resolved one, a
        scheduled maintenance, or an update that would change nothing is
        refused."""
        refused = _update_refusal(status, body)
        if refused:
            return refused
        incident, failure = await self._incident(
            connector, auth, incident_id, requested=status
        )
        if failure:
            return failure
        refused = _unchanged_refusal(status, body, incident["status"])
        if refused:
            return refused
        return IntegrationResult.success(
            configured_page_id=str(connector.config.get("page_id") or "").strip(),
            current_status=incident["status"],
            incident_name=incident["name"],
            deliver_notifications=bool(deliver_notifications),
        )

    async def _incident(self, connector, auth, incident_id, requested=None):
        """An open incident of the configured page, or the refusal."""
        page = str(connector.config.get("page_id") or "").strip()
        if not page:
            return None, IntegrationResult.failure(
                "statuspage.update_incident updates incidents of the configured "
                "page only, and this connector has no page_id."
            )
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            self._path(
                connector,
                None,
                f"/incidents/{path_segment(incident_id, 'incident_id')}",
            ),
        )
        if failure:
            return None, failure
        data = response.json()
        data = data if isinstance(data, dict) else {}
        owner = str(data.get("page_id") or "")
        shown = str(incident_id)[:80]
        if owner != page:
            return None, IntegrationResult.failure(
                f"Incident {shown} belongs to page '{owner[:80]}', not the "
                f"configured page '{page}'; it is not updated."
            )
        status = str(data.get("status") or "")
        if status == "resolved" and requested == "resolved":
            # Someone resolved it first: what was asked is already done.
            return None, IntegrationResult.failure(
                f"Incident {shown} is already resolved; nothing was sent."
            )
        if status not in _OPEN_STATUSES:
            return None, IntegrationResult.failure(
                f"Incident {shown} is '{status[:40]}'. "
                + _CLOSED.get(
                    status, "OpsMender does not update an incident in that state."
                )
                + " It is not updated."
            )
        return {"status": status, "name": str(data.get("name") or "")}, None


# The statuses an update may set, and those of an incident it may update:
# reopening a resolved public incident is not asked of OpsMender (M1-195).
_INCIDENT_STATUSES = ("investigating", "identified", "monitoring", "resolved")
_OPEN_STATUSES = ("investigating", "identified", "monitoring")
_MAINTENANCE = "A scheduled maintenance is not updated through an incident update."
_CLOSED = {
    "resolved": "OpsMender does not reopen or update a resolved incident.",
    "postmortem": (
        "The incident is resolved and has a postmortem; OpsMender does not "
        "reopen or update it."
    ),
    "scheduled": _MAINTENANCE,
    "in_progress": _MAINTENANCE,
    "verifying": _MAINTENANCE,
    "completed": _MAINTENANCE,
}
# OpsMender's own bound on an update's text; Statuspage's own limit was not
# found in its documentation.
_BODY_LIMIT = 20_000


def _update_refusal(status: Any, body: Any) -> IntegrationResult | None:
    if status not in _INCIDENT_STATUSES:
        return IntegrationResult.failure(
            f"statuspage.update_incident: status must be one of "
            f"{', '.join(_INCIDENT_STATUSES)}, not '{str(status)[:40]}'."
        )
    try:
        bounded(body, "body", _BODY_LIMIT)
    except ValueError as exc:
        return IntegrationResult.failure(f"statuspage.update_incident: {exc}")
    return None


def _unchanged_refusal(
    status: str, body: Any, current: str
) -> IntegrationResult | None:
    """An update that keeps the status and says nothing would change
    nothing, yet be reported as done."""
    if status != current or str(body or "").strip():
        return None
    return IntegrationResult.failure(
        f"statuspage.update_incident: the incident is already '{current}' and "
        "no body was given, so the update would change nothing. Give a body "
        "or a new status."
    )


register_adapter(StatuspageAdapter())
