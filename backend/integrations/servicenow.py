"""ServiceNow Table API connector."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import quote as url_quote


from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    allowed_fields,
    listed,
)
from backend.integrations.http import (
    connector_http_client,
    HttpClientFactory,
    default_http_client,
    path_segment,
    required,
    response_error,
)
from backend.integrations.probe import probe, rejected
from backend.integrations.registry import register_adapter


# What create_record and update_record may set (M1-152): the common task
# columns. Not ``comments``, the journal the caller sees, not the caller,
# and not any other column of whatever table is named. These are the
# incident table's names; an admin allows other columns, for another
# allowed table or an instance's own mandatory fields, in the connector's
# Additional updatable fields.
_SERVICENOW_FIELDS = frozenset(
    {
        "state",
        "impact",
        "urgency",
        "priority",
        "assigned_to",
        "assignment_group",
        "short_description",
        "description",
        "work_notes",
        "close_code",
        "close_notes",
        "hold_reason",
        "category",
        "subcategory",
        "cmdb_ci",
        "business_service",
    }
)


class ServiceNowAdapter(IntegrationAdapter):
    kind = "servicenow"
    argument_fallbacks = {"table": "incident"}
    capabilities = (
        IntegrationCapability("test_connection", "Validate ServiceNow access."),
        IntegrationCapability("get_record", "Read a table record."),
        IntegrationCapability(
            "create_record",
            "Create a table record.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "update_record",
            "Update a table record.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        root = required(connector.base_url, "base_url").rstrip("/")
        return root if root.endswith("/api/now/table") else root + "/api/now/table"

    @staticmethod
    def _headers(
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> dict[str, str]:
        if connector.auth_type == "oauth":
            token = required(auth.get("access_token"), "access_token")
            authorization = f"Bearer {token}"
        else:
            username = required(auth.get("username"), "username")
            password = required(auth.get("password"), "password")
            encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
            authorization = f"Basic {encoded}"
        return {
            "Accept": "application/json",
            "Authorization": authorization,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _table(connector: IntegrationConnector, table: str | None) -> str:
        """The table a call reads or writes: the connector's default table,
        or one of its allowed tables (M1-152). The model names the table, so
        any other is refused before a request."""
        default = str(connector.config.get("table") or "incident").strip()
        chosen = str(table or "").strip() or default
        allowed = {default} | listed(connector.config.get("allowed_tables"))
        if chosen not in allowed:
            raise ValueError(
                f"The table '{chosen[:80]}' is not one this connector may use. "
                f"Allowed: {', '.join(sorted(allowed))}. An admin adds tables "
                "under Allowed tables."
            )
        return required(chosen, "table")

    async def _request(self, connector, auth, method, path, **kwargs):
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=self._headers(connector, auth),
                **kwargs,
            )
        return (
            (None, response_error("ServiceNow", response))
            if response.status_code >= 400
            else (response, None)
        )

    async def test_connection(self, connector, auth):
        table = self._table(connector, None)
        answered = []

        async def read():
            async with connector_http_client(self._factory()) as client:
                response = await client.get(
                    f"{self._base(connector)}/{path_segment(table, 'table')}",
                    headers=self._headers(connector, auth),
                    params={"sysparm_limit": 1, "sysparm_fields": "sys_id"},
                )
            answered.append(response)
            return response

        _, failure = await probe(
            "ServiceNow", read(), expect="result", scope=f"table '{table}'"
        )
        # A caller ServiceNow did not sign in may still be answered (a table
        # opened to the public) or refused as if the table were missing; the
        # answer says so in this header (M1-151).
        if answered and answered[0].headers.get("X-Is-Logged-In", "") == "false":
            return rejected("ServiceNow", "it answered for a caller not signed in")
        return failure or IntegrationResult.success(
            detail=f"ServiceNow accepted the credentials for table {table}."
        )

    async def get_record(self, connector, auth, sys_id: str, table: str | None = None):
        table = self._table(connector, table)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/{path_segment(table, 'table')}/{path_segment(sys_id, 'sys_id')}",
        )
        return failure or IntegrationResult.success(
            record=response.json().get("result", {})
        )

    async def create_record(
        self,
        connector,
        auth,
        fields: dict[str, Any],
        table: str | None = None,
        incident_id: str | None = None,
    ):
        fields = allowed_fields(
            "servicenow.create_record",
            fields,
            _SERVICENOW_FIELDS,
            connector.config.get("updatable_fields"),
        )
        table = self._table(connector, table)
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/{path_segment(table, 'table')}",
            json=fields,
        )
        if failure:
            return failure
        record = response.json().get("result", {})
        data: dict[str, Any] = {"record": record}
        ticket_id = record.get("sys_id")
        if incident_id and ticket_id:
            root = required(connector.base_url, "base_url").rstrip("/")
            target = f"{table}.do?sys_id={ticket_id}"
            url = f"{root}/nav_to.do?uri={url_quote(target, safe='')}"
            data["integration_link"] = {
                "incident_id": incident_id,
                "reference_type": "ticket",
                "external_id": str(ticket_id),
                "url": url,
                "title": record.get("number"),
            }
            data["ticket_sync"] = {
                "incident_id": incident_id,
                "external_ticket_id": str(ticket_id),
                "external_ticket_url": url,
            }
        return IntegrationResult.success(**data)

    async def update_record(
        self,
        connector,
        auth,
        sys_id: str,
        fields: dict[str, Any],
        table: str | None = None,
    ):
        fields = allowed_fields(
            "servicenow.update_record",
            fields,
            _SERVICENOW_FIELDS,
            connector.config.get("updatable_fields"),
        )
        table = self._table(connector, table)
        response, failure = await self._request(
            connector,
            auth,
            "PATCH",
            f"/{path_segment(table, 'table')}/{path_segment(sys_id, 'sys_id')}",
            json=fields,
        )
        return failure or IntegrationResult.success(
            record=response.json().get("result", {})
        )

    async def sync_status_out(
        self,
        connector,
        auth,
        ticket_id,
        new_status,
    ):
        return await self.update_record(
            connector,
            auth,
            sys_id=ticket_id,
            fields={"state": new_status},
        )


register_adapter(ServiceNowAdapter())
