"""Non-blocking outbound ticket status synchronization."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any

from backend.db.repos import (
    IncidentIntegrationLinkRepo,
    IncidentRepo,
    IntegrationConnectorRepo,
    ServiceRepo,
    TicketSyncStateRepo,
)
from backend.bots.incident_card import incident_link
from backend.integrations.http import provider_answers
from backend.integrations.registry import config_flag, get_adapter
from backend.integrations.tools import credential_verdict, note_credential

logger = logging.getLogger(__name__)

# Integration kinds that can hold an incident's ticket. Each exposes a create
# method that returns ``integration_link`` + ``ticket_sync`` payloads when given
# an ``incident_id`` (see the jira/servicenow adapters).
TICKETING_KINDS = {"jira", "servicenow"}

# OpsMender lifecycle statuses synced onto a ticket, lowest → highest. The
# guardrail refuses to push a status whose rank is below the last one synced
# (e.g. a reopen must not drag a Done ticket backward).
SYNC_STATUSES: tuple[str, ...] = ("open", "acknowledged", "in_progress", "resolved")
STATUS_RANK: dict[str, int] = {name: i for i, name in enumerate(SYNC_STATUSES)}

DEFAULT_STATUS_MAPS: dict[str, dict[str, str]] = {
    "jira": {
        "open": "To Do",
        "acknowledged": "In Progress",
        "in_progress": "In Progress",
        "resolved": "Done",
    },
    "servicenow": {
        "open": "1",
        "acknowledged": "2",
        "in_progress": "2",
        "resolved": "6",
    },
}


def normalized_status_map(kind: str, value: Any) -> dict[str, str]:
    base = dict(DEFAULT_STATUS_MAPS.get(kind, {}))
    if isinstance(value, dict):
        for key, mapped in value.items():
            if key in STATUS_RANK and mapped is not None:
                base[key] = str(mapped)
    return base


# The statuses an incident can hold, in lifecycle order. ``acknowledged`` is in
# the outbound map because an acknowledgement is pushed to the ticket, but it
# is an event, not a status an incident stores.
INCIDENT_STATUSES: tuple[str, ...] = ("open", "in_progress", "resolved")


def reverse_status(status_map: dict[str, Any], external_status: str) -> str | None:
    """The incident status an external ticket status stands for.

    Only a status an incident can hold is returned. The default maps send
    both ``acknowledged`` and ``in_progress`` to the same ticket status, and
    the first match used to win, so a ticket moved to In Progress stored
    ``acknowledged`` on the incident (M1-139). A ticket status that only
    ``acknowledged`` maps to reads as work in progress; nobody is recorded as
    having acknowledged the incident.
    """
    target = str(external_status).strip().casefold()
    matches = {
        internal
        for internal, external in status_map.items()
        if str(external).strip().casefold() == target
    }
    for status in INCIDENT_STATUSES:
        if status in matches:
            return status
    if "acknowledged" in matches:
        return "in_progress"
    return None


async def sync_incident_status(
    factory,
    *,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
    new_status: str,
) -> None:
    # What each push said about its connector's credential, noted once the
    # sync's own session is closed (M1-199).
    heard: list[tuple] = []
    try:
        async with factory() as db:
            states = await TicketSyncStateRepo.list_for_incident(
                db,
                org_id,
                incident_id,
            )
            for state in states:
                connector = await IntegrationConnectorRepo.get_by_id(
                    db,
                    org_id,
                    state.integration_connector_id,
                )
                if (
                    connector is None
                    or not connector.is_enabled
                    or not config_flag(connector.config, "ticket_sync_enabled", False)
                ):
                    continue
                adapter = get_adapter(connector.kind)
                if adapter is None:
                    continue
                # No-backward-move guardrail: never push a status that ranks
                # below the last one synced onto this ticket (e.g. a reopen must
                # not drag a resolved/Done ticket back). Unknown statuses and a
                # NULL last status fall through and sync normally.
                last = state.last_synced_status
                if (
                    last in STATUS_RANK
                    and new_status in STATUS_RANK
                    and STATUS_RANK[new_status] < STATUS_RANK[last]
                ):
                    logger.info(
                        "ticket sync skipped backward move %s->%s connector=%s "
                        "incident=%s",
                        last,
                        new_status,
                        connector.id,
                        incident_id,
                    )
                    continue
                status_map = normalized_status_map(
                    connector.kind,
                    state.status_map or connector.config.get("status_map"),
                )
                external_status = status_map.get(new_status)
                if not external_status:
                    continue
                try:
                    auth = IntegrationConnectorRepo.decrypt_auth(connector)
                    earlier_failures = connector.auth_failures or 0
                    with provider_answers() as answers:
                        result = await adapter.safe_invoke(
                            "sync_status_out",
                            connector,
                            auth,
                            {
                                "ticket_id": state.external_ticket_id,
                                "new_status": external_status,
                            },
                        )
                    verdict, cause = credential_verdict(connector.kind, result, answers)
                    heard.append((connector.id, verdict, cause, earlier_failures))
                    if result.ok:
                        await TicketSyncStateRepo.mark_synced(
                            db,
                            state,
                            direction="outbound",
                            internal_status=new_status,
                        )
                    else:
                        logger.warning(
                            "ticket sync failed connector=%s incident=%s: %s",
                            connector.id,
                            incident_id,
                            result.error,
                        )
                except Exception:
                    logger.exception(
                        "ticket sync failed connector=%s incident=%s",
                        connector.id,
                        incident_id,
                    )
            await db.commit()
    except Exception:
        logger.exception("outbound ticket sync task failed incident=%s", incident_id)
    finally:
        for connector_id, verdict, cause, earlier_failures in heard:
            note_credential(
                factory, org_id, connector_id, verdict, cause, earlier_failures
            )


def schedule_ticket_status_sync(
    app,
    *,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
    new_status: str,
) -> None:
    factory = getattr(app.state, "session_factory", None)
    if factory is None:
        return
    task = asyncio.create_task(
        sync_incident_status(
            factory,
            org_id=org_id,
            incident_id=incident_id,
            new_status=new_status,
        ),
        name=f"ticket-sync:{incident_id}:{new_status}",
    )
    registry = getattr(app.state, "background_tasks", None)
    if isinstance(registry, set):
        registry.add(task)
        task.add_done_callback(registry.discard)


def _create_params(kind: str, incident) -> tuple[str, dict[str, Any]]:
    """The adapter action + kwargs to open a ticket for *incident*."""
    summary = incident.title or f"Incident {incident.id}"
    # The way back from the ticket, first so a length limit cannot cut it
    # off: the incident's page asks for a sign-in, so the link is safe in a
    # ticket other people can read. Only with a public address configured;
    # a link to the local default would be dead in the provider (M1-140).
    backlink = (
        f"OpsMender incident: {incident_link(incident.id)}"
        if os.environ.get("OPSMENDER_PUBLIC_URL")
        else ""
    )
    description = "\n\n".join(
        part for part in (backlink, incident.description or "") if part
    )
    if kind == "servicenow":
        return "create_record", {
            "fields": {
                "short_description": summary,
                "description": description,
            },
            "incident_id": str(incident.id),
        }
    # jira (default)
    return "create_issue", {
        "summary": summary,
        "description": description,
        "incident_id": str(incident.id),
    }


async def provision_incident_tickets(
    factory,
    *,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
) -> int:
    """Open + link a ticket per sync-enabled ticketing connector on the service.

    For each integration connector in the incident's service allowlist that is a
    ticketing kind with ``ticket_sync_enabled``, create a ticket (unless one is
    already linked), persist the incident link + ticket-sync state, then push the
    incident's current status onto it. Idempotent: connectors with an existing
    sync state are skipped, so a repeated dispatch never opens a duplicate."""

    created = 0
    # As in sync_incident_status: each creation's answer counts toward its
    # connector's health once this session is closed (M1-199).
    heard: list[tuple] = []
    try:
        async with factory() as db:
            incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
            if incident is None or incident.service_id is None:
                return 0
            service = await ServiceRepo.get_by_id(db, org_id, incident.service_id)
            if service is None:
                return 0
            already_linked = {
                state.integration_connector_id
                for state in await TicketSyncStateRepo.list_for_incident(
                    db, org_id, incident_id
                )
            }
            overrides = service.integration_action_overrides or {}
            for raw_id in service.allowed_integration_connector_ids or []:
                try:
                    connector_id = uuid.UUID(str(raw_id))
                except (TypeError, ValueError):
                    continue
                if connector_id in already_linked:
                    continue
                # Per-service opt-out: an explicit ticket_lifecycle=false keeps
                # the connector available to the agent but skips auto-ticketing.
                override = overrides.get(str(connector_id)) or overrides.get(
                    str(raw_id)
                )
                if (
                    isinstance(override, dict)
                    and override.get("ticket_lifecycle") is False
                ):
                    continue
                connector = await IntegrationConnectorRepo.get_by_id(
                    db, org_id, connector_id
                )
                if (
                    connector is None
                    or not connector.is_enabled
                    or connector.kind not in TICKETING_KINDS
                    or not config_flag(connector.config, "ticket_sync_enabled", False)
                ):
                    continue
                adapter = get_adapter(connector.kind)
                if adapter is None:
                    continue
                action, params = _create_params(connector.kind, incident)
                try:
                    auth = IntegrationConnectorRepo.decrypt_auth(connector)
                    earlier_failures = connector.auth_failures or 0
                    with provider_answers() as answers:
                        result = await adapter.safe_invoke(
                            action, connector, auth, params
                        )
                    verdict, cause = credential_verdict(connector.kind, result, answers)
                    heard.append((connector.id, verdict, cause, earlier_failures))
                except Exception:
                    logger.exception(
                        "ticket provisioning failed connector=%s incident=%s",
                        connector.id,
                        incident_id,
                    )
                    continue
                if not result.ok:
                    logger.warning(
                        "ticket provisioning failed connector=%s incident=%s: %s",
                        connector.id,
                        incident_id,
                        result.error,
                    )
                    continue
                link = result.data.get("integration_link")
                if isinstance(link, dict):
                    await IncidentIntegrationLinkRepo.upsert(
                        db,
                        org_id,
                        incident_id=incident_id,
                        connector_id=connector.id,
                        reference_type=str(link.get("reference_type") or "ticket"),
                        external_id=str(link["external_id"]),
                        url=str(link["url"]),
                        title=str(link["title"]) if link.get("title") else None,
                        reference_meta={},
                    )
                sync = result.data.get("ticket_sync")
                if isinstance(sync, dict):
                    await TicketSyncStateRepo.upsert(
                        db,
                        org_id,
                        connector_id=connector.id,
                        incident_id=incident_id,
                        external_ticket_id=str(sync["external_ticket_id"]),
                        external_ticket_url=(
                            str(sync["external_ticket_url"])
                            if sync.get("external_ticket_url")
                            else None
                        ),
                        status_map=dict(connector.config.get("status_map") or {}),
                    )
                    created += 1
            await db.commit()
    except Exception:
        logger.exception("ticket provisioning task failed incident=%s", incident_id)
        return created
    finally:
        for connector_id, verdict, cause, earlier_failures in heard:
            note_credential(
                factory, org_id, connector_id, verdict, cause, earlier_failures
            )

    if created:
        # Push the incident's current status onto the freshly opened ticket(s)
        # (e.g. "open" -> the admin-mapped status). A no-op/illegal transition is
        # logged and ignored inside sync_incident_status.
        async with factory() as db:
            incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
            status = incident.status if incident is not None else None
        if status:
            await sync_incident_status(
                factory, org_id=org_id, incident_id=incident_id, new_status=status
            )
    return created


def schedule_incident_ticket_provisioning(
    app,
    *,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
) -> None:
    factory = getattr(app.state, "session_factory", None)
    if factory is None:
        return
    task = asyncio.create_task(
        provision_incident_tickets(factory, org_id=org_id, incident_id=incident_id),
        name=f"ticket-provision:{incident_id}",
    )
    registry = getattr(app.state, "background_tasks", None)
    if isinstance(registry, set):
        registry.add(task)
        task.add_done_callback(registry.discard)
