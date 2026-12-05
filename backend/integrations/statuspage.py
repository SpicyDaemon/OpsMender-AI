"""Statuspage component and incident integration adapter."""

from __future__ import annotations

from typing import Any

from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
)
from backend.integrations.http import (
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


register_adapter(StatuspageAdapter())
