"""Zendesk, Freshservice, and Asana native integration adapters."""

from __future__ import annotations

import base64
from typing import Any


from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    allowed_fields,
)
from backend.integrations.http import (
    connector_http_client,
    HttpClientFactory,
    default_http_client,
    numeric_id,
    required,
    response_error,
)
from backend.integrations.probe import probe
from backend.integrations.registry import register_adapter


# ─── Zendesk ────────────────────────────────────────────────────────────────


def _zendesk_base(connector: IntegrationConnector) -> str:
    base = (connector.base_url or "").rstrip("/")
    if not base:
        raise ValueError("base_url is required (e.g. https://acme.zendesk.com)")
    return base


def _zendesk_headers(
    connector: IntegrationConnector, auth: dict[str, Any]
) -> dict[str, str]:
    if connector.auth_type == "oauth":
        token = required(auth.get("access_token"), "access_token")
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    email = required(auth.get("email"), "email")
    token = required(auth.get("token") or auth.get("api_token"), "token")
    cred = base64.b64encode(f"{email}/token:{token}".encode()).decode()
    return {"Authorization": f"Basic {cred}", "Content-Type": "application/json"}


# What update_ticket may change (M1-152). Not a comment (a public one emails
# the requester), not tags (the list is replaced), not the requester. An
# admin allows more in the connector's Additional updatable fields.
_ZENDESK_FIELDS = frozenset(
    {
        "status",
        "priority",
        "type",
        "subject",
        "assignee_id",
        "group_id",
        "custom_fields",
    }
)


def _reaches_requester(fields: Any, closing: frozenset[str]) -> IntegrationResult:
    """The mark on an update_ticket approval that sets a status the
    requester may be emailed about (M1-192). The action's flags are fixed
    for every update, so the stored request says it: ``customer_facing``
    among the parameters the approver sees. It changes no tier decision,
    and the call sends only ``fields``."""
    status = fields.get("status") if isinstance(fields, dict) else None
    closes = str(status).strip().lower() in closing
    return IntegrationResult.success(customer_facing=True if closes else None)


# Statuses whose change the provider's default notifications may email to
# the requester: Zendesk's solved and closed; Freshservice's Resolved (4)
# and Closed (5).
_ZENDESK_CLOSING = frozenset({"solved", "closed"})
_FRESHSERVICE_CLOSING = frozenset({"4", "5", "resolved", "closed"})


class ZendeskAdapter(IntegrationAdapter):
    kind = "zendesk"
    # The mark is the reader's alone; a value the call gives is replaced.
    shown_pins = frozenset({"customer_facing"})
    capabilities = (
        IntegrationCapability("test_connection", "Validate Zendesk credentials."),
        IntegrationCapability(
            "get_ticket",
            "Read a ticket.",
        ),
        IntegrationCapability(
            "list_tickets",
            "List tickets.",
        ),
        IntegrationCapability(
            "create_ticket",
            "Create a ticket.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "update_ticket",
            "Update a ticket.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "comment_ticket",
            "Add a private (internal) note to a ticket.",
            classification="caution",
            mutating=True,
        ),
        # A public comment emails the requester (M1-152): its own action,
        # destructive and always asked.
        IntegrationCapability(
            "public_comment_ticket",
            "Add a public comment to a ticket; the requester is emailed.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
            customer_facing=True,
        ),
        IntegrationCapability(
            "link_ticket_to_incident",
            "Add an OpsMender incident link comment.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    async def test_connection(self, connector, auth):
        data, failure = await probe(
            "Zendesk",
            self._get(connector, auth, "/api/v2/users/me.json"),
            expect=lambda body: (
                isinstance(body, dict) and isinstance(body.get("user"), dict)
            ),
        )
        if failure:
            return failure
        user = data["user"]
        # An end user's credential passes the request, and the evaluation
        # recorded that Zendesk can answer it with an anonymous user, so the
        # role decides (M1-151).
        if user.get("id") is None or user.get("role") not in {"agent", "admin"}:
            return IntegrationResult.failure(
                "Zendesk answered, but for an end user or an anonymous one, not "
                "an agent: check the email and token, and use an agent's or an "
                "admin's."
            )
        return IntegrationResult.success(
            detail=f"Zendesk accepted the credentials ({user.get('name') or 'agent'})."
        )

    async def _get(self, connector, auth, path):
        async with connector_http_client(self._factory()) as client:
            return await client.get(
                f"{_zendesk_base(connector)}{path}",
                headers=_zendesk_headers(connector, auth),
            )

    async def get_ticket(self, connector, auth, ticket_id: int | str):
        base = _zendesk_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/api/v2/tickets/{tid}.json",
                headers=_zendesk_headers(connector, auth),
            )
        if r.status_code >= 400:
            return response_error("Zendesk", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def list_tickets(
        self,
        connector,
        auth,
        status: str | None = None,
        assignee_id: int | str | None = None,
        page: int = 1,
    ):
        base = _zendesk_base(connector)
        params: dict[str, Any] = {"page": page, "per_page": 25}
        if status:
            params["status"] = status
        if assignee_id:
            params["assignee_id"] = assignee_id
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/api/v2/tickets.json",
                headers=_zendesk_headers(connector, auth),
                params=params,
            )
        if r.status_code >= 400:
            return response_error("Zendesk", r)
        body = r.json()
        return IntegrationResult.success(
            tickets=body.get("tickets", []),
            count=body.get("count"),
            next_page=body.get("next_page"),
        )

    async def create_ticket(
        self,
        connector,
        auth,
        subject: str,
        description: str,
        priority: str | None = None,
        type: str | None = None,
    ):
        base = _zendesk_base(connector)
        ticket: dict[str, Any] = {
            "subject": required(subject, "subject"),
            "comment": {"body": required(description, "description")},
        }
        if priority:
            ticket["priority"] = priority
        if type:
            ticket["type"] = type
        async with connector_http_client(self._factory()) as client:
            r = await client.post(
                f"{base}/api/v2/tickets.json",
                headers=_zendesk_headers(connector, auth),
                json={"ticket": ticket},
            )
        if r.status_code >= 400:
            return response_error("Zendesk", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def update_ticket(
        self,
        connector,
        auth,
        ticket_id: int | str,
        fields: dict[str, Any],
        customer_facing: bool | None = None,
    ):
        base = _zendesk_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        fields = allowed_fields(
            "zendesk.update_ticket",
            fields,
            _ZENDESK_FIELDS,
            connector.config.get("updatable_fields"),
        )
        async with connector_http_client(self._factory()) as client:
            r = await client.put(
                f"{base}/api/v2/tickets/{tid}.json",
                headers=_zendesk_headers(connector, auth),
                json={"ticket": fields},
            )
        if r.status_code >= 400:
            return response_error("Zendesk", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def pin_update_ticket(self, connector, auth, fields: Any = None, **_: Any):
        """Marks an update to solved or closed as customer facing."""
        return _reaches_requester(fields, _ZENDESK_CLOSING)

    async def comment_ticket(self, connector, auth, ticket_id: int | str, body: str):
        return await self._comment(connector, auth, ticket_id, body, public=False)

    async def public_comment_ticket(
        self, connector, auth, ticket_id: int | str, body: str
    ):
        return await self._comment(connector, auth, ticket_id, body, public=True)

    async def _comment(self, connector, auth, ticket_id, body, *, public: bool):
        base = _zendesk_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        comment_body = required(body, "body")
        async with connector_http_client(self._factory()) as client:
            r = await client.put(
                f"{base}/api/v2/tickets/{tid}.json",
                headers=_zendesk_headers(connector, auth),
                json={
                    "ticket": {
                        "comment": {"body": comment_body, "public": bool(public)}
                    }
                },
            )
        if r.status_code >= 400:
            return response_error("Zendesk", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def link_ticket_to_incident(
        self, connector, auth, ticket_id: int | str, incident_id: str, incident_url: str
    ):
        body = (
            f"Linked to OpsMender incident {required(incident_id, 'incident_id')}."
            f"\nView: {required(incident_url, 'incident_url')}"
        )
        return await self.comment_ticket(connector, auth, ticket_id, body)


register_adapter(ZendeskAdapter())


# ─── Freshservice ────────────────────────────────────────────────────────────


def _freshservice_base(connector: IntegrationConnector) -> str:
    base = (connector.base_url or "").rstrip("/")
    if not base:
        raise ValueError("base_url is required (e.g. https://acme.freshservice.com)")
    return base


def _freshservice_headers(
    connector: IntegrationConnector, auth: dict[str, Any]
) -> dict[str, str]:
    api_key = required(auth.get("api_key") or auth.get("token"), "api_key")
    cred = base64.b64encode(f"{api_key}:X".encode()).decode()
    return {"Authorization": f"Basic {cred}", "Content-Type": "application/json"}


_FS_PRIORITY = {"low": 1, "medium": 2, "high": 3, "urgent": 4}
# What update_ticket may change (M1-152): not the description or the
# requester, which the requester sees or receives, and not tags, which an
# update replaces as Zendesk's do. An admin allows more in the connector's
# Additional updatable fields.
_FRESHSERVICE_FIELDS = frozenset(
    {
        "status",
        "priority",
        "urgency",
        "impact",
        "subject",
        "group_id",
        "responder_id",
        "department_id",
        "type",
        "category",
        "sub_category",
        "item_category",
        "custom_fields",
    }
)


class FreshserviceAdapter(IntegrationAdapter):
    kind = "freshservice"
    # The mark is the reader's alone; a value the call gives is replaced.
    shown_pins = frozenset({"customer_facing"})
    capabilities = (
        IntegrationCapability("test_connection", "Validate Freshservice credentials."),
        IntegrationCapability(
            "get_ticket",
            "Read a ticket.",
        ),
        IntegrationCapability(
            "list_tickets",
            "List tickets.",
        ),
        # The requester is the email the call names: Freshservice adds an
        # unknown one as a contact, and its notification rules may email
        # them (M1-152). Destructive and always asked.
        IntegrationCapability(
            "create_ticket",
            "Create a ticket for the requester email given; the requester "
            "may be emailed.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
            customer_facing=True,
        ),
        IntegrationCapability(
            "update_ticket",
            "Update a ticket.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "comment_ticket",
            "Add a private note to a ticket.",
            classification="caution",
            mutating=True,
        ),
        # A public note reaches the requester (M1-152): its own action,
        # destructive and always asked.
        IntegrationCapability(
            "public_comment_ticket",
            "Add a public note to a ticket; the requester can see it.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
            customer_facing=True,
        ),
        IntegrationCapability(
            "link_ticket_to_incident",
            "Add an OpsMender link note.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    async def test_connection(self, connector, auth):
        # The ticket list the connector reads, rather than an agent route the
        # evaluation could not confirm (M1-151).
        _, failure = await probe(
            "Freshservice",
            self._get(connector, auth, "/api/v2/tickets", {"per_page": 1}),
            expect="tickets",
        )
        return failure or IntegrationResult.success(
            detail="Freshservice accepted the key."
        )

    async def _get(self, connector, auth, path, params=None):
        async with connector_http_client(self._factory()) as client:
            return await client.get(
                f"{_freshservice_base(connector)}{path}",
                headers=_freshservice_headers(connector, auth),
                params=params,
            )

    async def get_ticket(self, connector, auth, ticket_id: int | str):
        base = _freshservice_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/api/v2/tickets/{tid}",
                headers=_freshservice_headers(connector, auth),
            )
        if r.status_code >= 400:
            return response_error("Freshservice", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def list_tickets(
        self,
        connector,
        auth,
        status: int | str | None = None,
        priority: int | str | None = None,
        page: int = 1,
    ):
        base = _freshservice_base(connector)
        params: dict[str, Any] = {"page": page, "per_page": 25}
        if status:
            params["status"] = status
        if priority:
            params["priority"] = _FS_PRIORITY.get(str(priority).lower(), priority)
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/api/v2/tickets",
                headers=_freshservice_headers(connector, auth),
                params=params,
            )
        if r.status_code >= 400:
            return response_error("Freshservice", r)
        body = r.json()
        return IntegrationResult.success(tickets=body.get("tickets", []))

    async def create_ticket(
        self,
        connector,
        auth,
        subject: str,
        description: str,
        email: str,
        priority: int | str | None = None,
    ):
        base = _freshservice_base(connector)
        payload: dict[str, Any] = {
            "subject": required(subject, "subject"),
            "description": required(description, "description"),
            "email": required(email, "email"),
            "status": 2,  # Open
        }
        if priority:
            payload["priority"] = _FS_PRIORITY.get(str(priority).lower(), 2)
        async with connector_http_client(self._factory()) as client:
            r = await client.post(
                f"{base}/api/v2/tickets",
                headers=_freshservice_headers(connector, auth),
                json=payload,
            )
        if r.status_code >= 400:
            return response_error("Freshservice", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def update_ticket(
        self,
        connector,
        auth,
        ticket_id: int | str,
        fields: dict[str, Any],
        customer_facing: bool | None = None,
    ):
        base = _freshservice_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        fields = allowed_fields(
            "freshservice.update_ticket",
            fields,
            _FRESHSERVICE_FIELDS,
            connector.config.get("updatable_fields"),
        )
        async with connector_http_client(self._factory()) as client:
            r = await client.put(
                f"{base}/api/v2/tickets/{tid}",
                headers=_freshservice_headers(connector, auth),
                json=fields,
            )
        if r.status_code >= 400:
            return response_error("Freshservice", r)
        return IntegrationResult.success(ticket=r.json().get("ticket"))

    async def pin_update_ticket(self, connector, auth, fields: Any = None, **_: Any):
        """Marks an update to Resolved or Closed as customer facing."""
        return _reaches_requester(fields, _FRESHSERVICE_CLOSING)

    async def comment_ticket(self, connector, auth, ticket_id: int | str, body: str):
        return await self._note(connector, auth, ticket_id, body, private=True)

    async def public_comment_ticket(
        self, connector, auth, ticket_id: int | str, body: str
    ):
        return await self._note(connector, auth, ticket_id, body, private=False)

    async def _note(self, connector, auth, ticket_id, body, *, private: bool):
        base = _freshservice_base(connector)
        tid = numeric_id(ticket_id, "ticket_id")
        async with connector_http_client(self._factory()) as client:
            r = await client.post(
                f"{base}/api/v2/tickets/{tid}/notes",
                headers=_freshservice_headers(connector, auth),
                json={"body": required(body, "body"), "private": bool(private)},
            )
        if r.status_code >= 400:
            return response_error("Freshservice", r)
        return IntegrationResult.success(note=r.json().get("note"))

    async def link_ticket_to_incident(
        self, connector, auth, ticket_id: int | str, incident_id: str, incident_url: str
    ):
        body = (
            f"Linked to OpsMender incident {required(incident_id, 'incident_id')}."
            f"\nView: {required(incident_url, 'incident_url')}"
        )
        return await self.comment_ticket(connector, auth, ticket_id, body)


register_adapter(FreshserviceAdapter())


# ─── Asana ───────────────────────────────────────────────────────────────────


def _asana_base(connector: IntegrationConnector) -> str:
    return (connector.base_url or "https://app.asana.com/api/1.0").rstrip("/")


def _asana_headers(
    connector: IntegrationConnector, auth: dict[str, Any]
) -> dict[str, str]:
    token = required(
        auth.get("access_token") or auth.get("token") or auth.get("pat"), "token"
    )
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


# What update_task may change (M1-152): not its projects, its followers or
# its parent.
_ASANA_FIELDS = frozenset(
    {
        "name",
        "notes",
        "completed",
        "assignee",
        "due_on",
        "due_at",
        "start_on",
        "custom_fields",
    }
)


class AsanaAdapter(IntegrationAdapter):
    kind = "asana"
    capabilities = (
        IntegrationCapability("test_connection", "Validate Asana credentials."),
        IntegrationCapability(
            "get_task",
            "Read a task.",
        ),
        IntegrationCapability(
            "list_tasks",
            "List tasks in a project.",
        ),
        IntegrationCapability(
            "create_task",
            "Create a task.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "update_task",
            "Update a task.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "comment_task",
            "Add a comment to a task.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "link_task_to_incident",
            "Add an OpsMender incident link story.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    async def test_connection(self, connector, auth):
        def found(body):
            return isinstance(body, dict) and isinstance(body.get("data"), dict)

        project = str(connector.config.get("project_id") or "").strip()
        # The account proves the token (M1-151). An OAuth grant of task and
        # project scopes only is refused it (403), and Asana has no anonymous
        # access, so with a project set its read decides.
        data, failure = await probe(
            "Asana",
            self._get(connector, auth, "/users/me"),
            expect=found,
            limited="refusal" if project else None,
        )
        if failure:
            return failure
        if project:
            # Tasks are listed and created in the default project: read it.
            _, failure = await probe(
                "Asana",
                self._get(
                    connector, auth, f"/projects/{numeric_id(project, 'project_id')}"
                ),
                expect=found,
                scope=f"project '{project}'",
            )
            return failure or IntegrationResult.success(
                detail=f"Asana accepted the token for project {project}."
            )
        return IntegrationResult.success(
            detail=f"Asana accepted the token ({data['data'].get('name') or 'user'}). "
            "No default project is set, so none was checked."
        )

    async def _get(self, connector, auth, path):
        async with connector_http_client(self._factory()) as client:
            return await client.get(
                f"{_asana_base(connector)}{path}",
                headers=_asana_headers(connector, auth),
            )

    async def get_task(self, connector, auth, task_id: str):
        base = _asana_base(connector)
        tid = numeric_id(task_id, "task_id")
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/tasks/{tid}",
                headers=_asana_headers(connector, auth),
                params={"opt_fields": "gid,name,notes,completed,assignee,projects"},
            )
        if r.status_code >= 400:
            return response_error("Asana", r)
        return IntegrationResult.success(task=r.json().get("data"))

    async def list_tasks(
        self, connector, auth, project_id: str | None = None, completed: bool = False
    ):
        base = _asana_base(connector)
        pid = required(project_id or connector.config.get("project_id"), "project_id")
        params = {
            "project": pid,
            "opt_fields": "gid,name,completed,assignee",
            "completed_since": "now" if not completed else "",
        }
        if completed:
            params.pop("completed_since", None)
        async with connector_http_client(self._factory()) as client:
            r = await client.get(
                f"{base}/tasks",
                headers=_asana_headers(connector, auth),
                params=params,
            )
        if r.status_code >= 400:
            return response_error("Asana", r)
        return IntegrationResult.success(tasks=r.json().get("data", []))

    async def create_task(
        self,
        connector,
        auth,
        name: str,
        projects: list[str] | None = None,
        notes: str | None = None,
        assignee: str | None = None,
    ):
        base = _asana_base(connector)
        task: dict[str, Any] = {"name": required(name, "name")}
        resolved_projects = projects or (
            [connector.config["project_id"]]
            if connector.config.get("project_id")
            else None
        )
        if resolved_projects:
            task["projects"] = resolved_projects
        if notes is not None:
            task["notes"] = notes
        if assignee:
            task["assignee"] = assignee
        async with connector_http_client(self._factory()) as client:
            r = await client.post(
                f"{base}/tasks",
                headers=_asana_headers(connector, auth),
                json={"data": task},
            )
        if r.status_code >= 400:
            return response_error("Asana", r)
        return IntegrationResult.success(task=r.json().get("data"))

    async def update_task(self, connector, auth, task_id: str, fields: dict[str, Any]):
        base = _asana_base(connector)
        tid = numeric_id(task_id, "task_id")
        fields = allowed_fields(
            "asana.update_task",
            fields,
            _ASANA_FIELDS,
            connector.config.get("updatable_fields"),
        )
        async with connector_http_client(self._factory()) as client:
            r = await client.put(
                f"{base}/tasks/{tid}",
                headers=_asana_headers(connector, auth),
                json={"data": fields},
            )
        if r.status_code >= 400:
            return response_error("Asana", r)
        return IntegrationResult.success(task=r.json().get("data"))

    async def comment_task(self, connector, auth, task_id: str, text: str):
        base = _asana_base(connector)
        tid = numeric_id(task_id, "task_id")
        async with connector_http_client(self._factory()) as client:
            r = await client.post(
                f"{base}/tasks/{tid}/stories",
                headers=_asana_headers(connector, auth),
                json={"data": {"text": required(text, "text")}},
            )
        if r.status_code >= 400:
            return response_error("Asana", r)
        return IntegrationResult.success(story=r.json().get("data"))

    async def link_task_to_incident(
        self, connector, auth, task_id: str, incident_id: str, incident_url: str
    ):
        text = (
            f"Linked to OpsMender incident {required(incident_id, 'incident_id')}."
            f" View: {required(incident_url, 'incident_url')}"
        )
        return await self.comment_task(connector, auth, task_id, text)


register_adapter(AsanaAdapter())
