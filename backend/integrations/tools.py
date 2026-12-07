"""Internal integration tools bridged into the existing tier/audit pipeline."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import uuid
from typing import Any

from mcp.types import CallToolResult, TextContent

from backend.db.repos import (
    IncidentIntegrationLinkRepo,
    IntegrationConnectorRepo,
    SkillRepo,
    TicketSyncStateRepo,
)
from backend.integrations.base import (
    IntegrationArgument,
    IntegrationCapability,
    IntegrationResult,
    describe_arguments,
)
from backend.integrations.http import provider_answers
from backend.integrations.probe import _scope_mismatch
from backend.integrations.registry import config_flag, get_adapter
from backend.skills.parser import (
    OperationClassification,
    OperationTierPolicy,
    SkillDefinition,
)

logger = logging.getLogger(__name__)

# Azure DevOps and Azure Pipelines answer a token they do not take with
# their sign-in page and HTTP 203 (M1-151), which an action may even return
# as content; the adapter's own error then says nothing useful.
_SIGN_IN_PAGE_KINDS = frozenset({"azure_devops", "azure_pipelines"})
_SIGN_IN_PAGE = "the provider answered with its sign-in page (HTTP 203)"

# Health writes still running, kept so they are not collected mid-write
# and so shutdown and tests can wait for them (``settle_health_writes``).
_HEALTH_WRITES: set[asyncio.Task] = set()
# Each connector's latest write: the next one waits for it, so this
# process's writes for a connector land in the order they were issued.
_LAST_WRITE: dict[uuid.UUID, asyncio.Task] = {}
# Connectors this process wrote a rejection for that no later acceptance
# of this process followed: a success then writes even when the count it
# read before the call was zero, since that rejection may not have landed.
_REJECTED_HERE: set[uuid.UUID] = set()


def credential_verdict(
    kind: str, result: IntegrationResult, answers: list[int]
) -> tuple[bool | None, str]:
    """What one real call says about the connector's credential (M1-190),
    and the cause to show for a rejection: ``True`` when the provider
    rejected it, ``False`` when the call succeeded on the provider's answer,
    ``None`` when it says nothing certain.

    Rejected means the provider's last answer was Azure's 203 sign-in page,
    whatever the call returned, or a 401 the call failed on. A 403 is a
    missing permission, and a 404, a rate limit, a timeout or a network
    error says nothing about the credential; Atlassian's 401 "scope does not
    match" names a credential it knows. A call that never reached the
    provider says nothing either."""
    cause = result.error or ""
    if not answers:
        return None, cause
    last = answers[-1]
    if last == 203 and kind in _SIGN_IN_PAGE_KINDS:
        return True, _SIGN_IN_PAGE
    if result.ok:
        return False, cause
    if last == 401:
        return (None if _scope_mismatch(cause) else True), cause
    return None, cause


def _forget_write(connector_id: uuid.UUID, task: asyncio.Task) -> None:
    if _LAST_WRITE.get(connector_id) is task:
        del _LAST_WRITE[connector_id]


def note_credential(
    factory,
    org_id: uuid.UUID,
    connector_id: uuid.UUID,
    verdict: bool | None,
    cause: str,
    earlier_failures: int,
) -> None:
    """Start the health write for one real call's ``credential_verdict``
    (M1-190): a tool call, a ticket sync push or creation, or a rejected
    target read before an approval is asked (M1-199). ``earlier_failures``
    is the count the caller read before the call. Called once the call's own
    records are written; the write runs in its own task and session, after
    this process's previous write for the connector, so it never delays,
    fails or changes what the call did."""
    if verdict is True:
        _REJECTED_HERE.add(connector_id)
    elif verdict is False and (earlier_failures or connector_id in _REJECTED_HERE):
        _REJECTED_HERE.discard(connector_id)
    else:
        return
    task = asyncio.create_task(
        _write_credential(
            factory, org_id, connector_id, verdict, cause, _LAST_WRITE.get(connector_id)
        )
    )
    _LAST_WRITE[connector_id] = task
    _HEALTH_WRITES.add(task)
    task.add_done_callback(_HEALTH_WRITES.discard)
    task.add_done_callback(functools.partial(_forget_write, connector_id))


async def _write_credential(
    factory,
    org_id: uuid.UUID,
    connector_id: uuid.UUID,
    rejected: bool,
    reason: str | None,
    previous: asyncio.Task | None = None,
) -> None:
    """Write what a real call said about the credential (M1-190), in a
    session of its own, after this process's previous write for the
    connector, on the connector of the workspace that made the call."""
    if previous is not None:
        await asyncio.wait([previous])
    try:
        async with factory() as db:
            if rejected:
                await IntegrationConnectorRepo.note_rejected_credential(
                    db, org_id, connector_id, reason or ""
                )
            else:
                await IntegrationConnectorRepo.note_accepted_credential(
                    db, org_id, connector_id
                )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - health never fails a call
        logger.warning(
            "Connector %s: its health after a call was not saved (%s)",
            connector_id,
            type(exc).__name__,
        )


async def settle_health_writes(timeout: float | None = None) -> None:
    """Wait for the health writes started so far; at shutdown, for at most
    ``timeout`` seconds, after which what is left is cancelled."""
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    while _HEALTH_WRITES:
        left = None if deadline is None else max(0.0, deadline - loop.time())
        _, pending = await asyncio.wait(list(_HEALTH_WRITES), timeout=left)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        # Let the finished writes leave the set.
        await asyncio.sleep(0)


@dataclasses.dataclass(frozen=True)
class IntegrationToolDescriptor:
    name: str
    description: str
    connector_id: uuid.UUID
    capability: IntegrationCapability
    authored_operation: OperationClassification | None = None
    arguments: tuple[IntegrationArgument, ...] = ()
    kind: str = ""


@dataclasses.dataclass(frozen=True)
class ConnectorInstructions:
    """Written per-tier guidance from one connector's bound skill."""

    connector_id: uuid.UUID
    name: str
    kind: str
    by_tier: dict[int, str]


def _tool_name(kind: str, action: str, connector_id: uuid.UUID) -> str:
    return f"integration__{kind}__{action}__{connector_id.hex}"


def _operation_for(
    descriptor: IntegrationToolDescriptor,
) -> OperationClassification:
    capability = descriptor.capability
    tiers = {
        0: OperationTierPolicy(
            enabled=not capability.mutating and not capability.always_requires_approval,
            mode=(
                "autonomous"
                if not capability.mutating and not capability.always_requires_approval
                else "blocked"
            ),
            require_reversible=False,
        ),
        1: OperationTierPolicy(
            enabled=True,
            mode=(
                "approval"
                if capability.mutating or capability.always_requires_approval
                else "autonomous"
            ),
        ),
        # A read-only, safe capability may run at Tier 2 (M1-94).
        2: (
            OperationTierPolicy(enabled=True, mode="autonomous")
            if not capability.mutating
            and not capability.always_requires_approval
            and capability.classification == "safe"
            else OperationTierPolicy(enabled=False, mode="advisory")
        ),
    }
    return OperationClassification(
        tool=descriptor.name,
        classification=capability.classification,
        notes=descriptor.description,
        reversible=not capability.mutating,
        tiers=tiers,
    )


_CLASSIFICATION_RANK = {"safe": 0, "caution": 1, "destructive": 2}
_MODE_RANK = {"blocked": 0, "advisory": 0, "approval": 1, "autonomous": 2}


def _restrict_operation(
    capability_policy: OperationClassification,
    authored_policy: OperationClassification | None,
) -> OperationClassification:
    """Intersect authored policy with the connector capability baseline."""
    if authored_policy is None:
        return capability_policy
    classification = max(
        (capability_policy.classification, authored_policy.classification),
        key=lambda value: _CLASSIFICATION_RANK.get(value, 2),
    )
    if capability_policy.deny or authored_policy.deny:
        return OperationClassification(
            tool=capability_policy.tool,
            classification=classification,
            notes=authored_policy.notes or capability_policy.notes,
            deny=True,
        )

    tiers: dict[int, OperationTierPolicy] = {}
    for tier in (0, 1, 2):
        baseline = capability_policy.policy_for_tier(tier)
        authored = authored_policy.policy_for_tier(tier)
        if baseline is None or authored is None:
            tiers[tier] = OperationTierPolicy(enabled=False, mode="blocked")
            continue
        mode = min(
            (baseline.mode, authored.mode),
            key=lambda value: _MODE_RANK.get(value, 0),
        )
        if _MODE_RANK.get(mode, 0) == 0:
            mode = (
                "blocked" if "blocked" in {baseline.mode, authored.mode} else "advisory"
            )
        require_reversible = (
            True
            if True in {baseline.require_reversible, authored.require_reversible}
            else (
                False
                if baseline.require_reversible is False
                and authored.require_reversible is False
                else None
            )
        )
        tiers[tier] = OperationTierPolicy(
            enabled=baseline.enabled and authored.enabled,
            mode=mode,
            require_reversible=require_reversible,
        )
    return OperationClassification(
        tool=capability_policy.tool,
        classification=classification,
        notes=authored_policy.notes or capability_policy.notes,
        reversible=(
            capability_policy.effective_reversible
            and authored_policy.effective_reversible
        ),
        compensating_inverse=authored_policy.compensating_inverse,
        allow_generic=authored_policy.allow_generic,
        tiers=tiers,
    )


def _merge_instructions(
    base: dict[int, str], connectors: list[ConnectorInstructions]
) -> dict[int, str]:
    """Base guidance first, then one labelled section per connector, per tier.

    Guidance never changes policy: tools, tiers and approvals come from the
    merged operations, not from this text.
    """
    merged = dict(base)
    ordered = sorted(connectors, key=lambda c: (c.name, str(c.connector_id)))
    for tier in (0, 1, 2):
        sections = [
            f'Connector "{c.name}" ({c.kind}, {c.connector_id.hex[:8]}):\n'
            f"{c.by_tier[tier]}"
            for c in ordered
            if c.by_tier.get(tier)
        ]
        if sections:
            merged[tier] = "\n\n".join(
                [*([merged[tier]] if merged.get(tier) else []), *sections]
            )
    return merged


def _authored_policy(
    skill: SkillDefinition, tool_name: str
) -> OperationClassification | None:
    """A Skill's policy for one tool, with deny winning over entry order."""
    if skill.is_denied(tool_name):
        return OperationClassification(
            tool=tool_name,
            classification="destructive",
            deny=True,
            notes="Denied by the Skill.",
        )
    return skill.operation_for(tool_name)


def merge_integration_skill(
    base: SkillDefinition,
    descriptors: list[IntegrationToolDescriptor],
    connector_instructions: list[ConnectorInstructions] | None = None,
) -> SkillDefinition:
    descriptor_names = {descriptor.name for descriptor in descriptors}
    base_operations = [
        operation
        for operation in base.operations
        if operation.tool not in descriptor_names
    ]
    integration_operations = []
    for descriptor in descriptors:
        operation = _operation_for(descriptor)
        operation = _restrict_operation(
            operation, _authored_policy(base, descriptor.name)
        )
        operation = _restrict_operation(operation, descriptor.authored_operation)
        integration_operations.append(operation)
    return SkillDefinition(
        version=base.version,
        environment=base.environment,
        operations=[*base_operations, *integration_operations],
        default_tier=base.default_tier,
        workflow=list(base.workflow),
        custom_instructions=_merge_instructions(
            base.custom_instructions, connector_instructions or []
        ),
    )


class IntegrationToolRuntime:
    def __init__(
        self,
        factory,
        *,
        org_id: uuid.UUID,
        descriptors: list[IntegrationToolDescriptor],
        connector_instructions: list[ConnectorInstructions] | None = None,
    ) -> None:
        self._factory = factory
        self._org_id = org_id
        self.descriptors = descriptors
        self.connector_instructions = connector_instructions or []
        self._by_name = {item.name: item for item in descriptors}

    @classmethod
    async def create(
        cls,
        factory,
        org_id: uuid.UUID,
        *,
        allowed_connector_ids: set[uuid.UUID] | None = None,
    ) -> "IntegrationToolRuntime":
        """Build the integration tool surface for one org.

        ``allowed_connector_ids`` is the strict per-service integration
        allowlist. Sessions always pass a set: their service's allowlist, or
        an empty set when there is no service (S-107), and an empty set yields
        no integration tools at all. ``None`` exposes every enabled connector;
        only authoring tools such as the Skill Studio generator use it."""

        async with factory() as db:
            connectors = await IntegrationConnectorRepo.list_for_org(
                db, org_id, enabled_only=True
            )
            authored_skills = {
                connector.id: await SkillRepo.get_for_integration_connector(
                    db, org_id, connector.id
                )
                for connector in connectors
            }
        if allowed_connector_ids is not None:
            connectors = [
                connector
                for connector in connectors
                if connector.id in allowed_connector_ids
            ]
        descriptors: list[IntegrationToolDescriptor] = []
        connector_instructions: list[ConnectorInstructions] = []
        for connector in connectors:
            adapter = get_adapter(connector.kind)
            if adapter is None:
                continue
            authored_definition = None
            authored_failed = False
            authored_skill = authored_skills.get(connector.id)
            if authored_skill is not None:
                try:
                    from backend.skills.parser import loads

                    authored_definition = loads(authored_skill.content_md)
                except Exception:  # noqa: BLE001 - malformed policy fails closed
                    authored_failed = True
            if (
                authored_definition is not None
                and authored_definition.custom_instructions
            ):
                connector_instructions.append(
                    ConnectorInstructions(
                        connector_id=connector.id,
                        name=connector.name,
                        kind=connector.kind,
                        by_tier=dict(authored_definition.custom_instructions),
                    )
                )
            for capability in adapter.capabilities:
                if capability.action == "test_connection":
                    # A connector's health is the operator's Test, not the
                    # model's: a session's test overwrote it (M1-151).
                    continue
                name = _tool_name(connector.kind, capability.action, connector.id)
                authored_operation = (
                    OperationClassification(
                        tool=name,
                        classification="destructive",
                        deny=True,
                        notes="Malformed connector skill; denied fail-closed.",
                    )
                    if authored_failed
                    else (
                        None
                        if authored_definition is None
                        else _authored_policy(authored_definition, name)
                    )
                )
                # The planner must see the exact keyword arguments: without
                # them it guessed (issue_id_or_key for issue_key) and every
                # native read failed in the adapter (M1-138).
                # An argument that falls back to this connector's
                # configuration shows that value as its default, and is
                # required when the connector has none.
                arguments = adapter.arguments_for(capability.action, connector)
                contract = describe_arguments(arguments)
                descriptors.append(
                    IntegrationToolDescriptor(
                        name=name,
                        description=(
                            f"{capability.description} Connector: "
                            f"{connector.name} ({connector.kind}). {contract}"
                        ),
                        connector_id=connector.id,
                        capability=capability,
                        authored_operation=authored_operation,
                        arguments=arguments,
                        kind=connector.kind,
                    )
                )
        return cls(
            factory,
            org_id=org_id,
            descriptors=descriptors,
            connector_instructions=connector_instructions,
        )

    def owns(self, tool_name: str) -> bool:
        return tool_name in self._by_name

    @property
    def descriptions(self) -> dict[str, str]:
        return {
            descriptor.name: descriptor.description for descriptor in self.descriptors
        }

    async def pin_action(self, action: dict[str, Any]) -> dict[str, Any]:
        """The action an operator is asked about, with its target read
        (M1-152): the arguments the adapter's reader returns are added to the
        action's parameters, so the request shows them and the approved call
        sends them. An action of another tool source, or one this runtime
        cannot run, is returned as it is: the call refuses it later as it
        always did.

        Raises ``ApprovalNotAsked`` when the target cannot be read, or when
        the model gave a value for a pinned argument that is not what the
        target now holds: nobody is asked, and the gate blocks the action
        with that reason.
        """
        from backend.approvals.service import ApprovalNotAsked

        descriptor = self._by_name.get(str(action.get("tool_name") or ""))
        parameters = action.get("tool_parameters")
        if parameters is None:
            parameters = {}
        if descriptor is None or not isinstance(parameters, dict):
            return action
        name = descriptor.capability.action
        adapter = get_adapter(descriptor.kind)
        if adapter is None or not adapter.pins(name):
            # Nothing to read: the connector and its credentials are not
            # touched before asking, as before M1-152.
            return action
        label = f"{descriptor.kind}.{name}"
        not_asked = "the approval was not asked"
        try:
            async with self._factory() as db:
                connector = await IntegrationConnectorRepo.get_by_id(
                    db, self._org_id, descriptor.connector_id
                )
        except Exception as exc:  # noqa: BLE001 - blocked, never a crash
            raise ApprovalNotAsked(
                f"{label}: the connector could not be loaded to read the "
                f"action's target ({type(exc).__name__}); {not_asked}"
            ) from exc
        if connector is None or not connector.is_enabled:
            return action
        problem = adapter.check_arguments(name, parameters, connector)
        if problem:
            raise ApprovalNotAsked(
                f"{label}: the call does not fit the action ({problem}); {not_asked}"
            )
        try:
            auth = IntegrationConnectorRepo.decrypt_auth(connector)
        except Exception as exc:  # noqa: BLE001 - the cause holds no secret
            raise ApprovalNotAsked(
                f"{label}: the connector's credentials could not be read "
                f"({type(exc).__name__}), so the action's target was not read; "
                f"{not_asked}"
            ) from exc
        with provider_answers() as answers:
            result = await adapter.pin(name, connector, auth, parameters)
        # A rejected read counts toward health (M1-199); a served one does
        # not start the count again. A provider may serve a read without the
        # credential (Jira on a public project), and the gated call that
        # follows notes its own answer: a served read before every refused
        # call would keep the count from ever reaching the limit.
        verdict, cause = credential_verdict(connector.kind, result, answers)
        if verdict is True:
            note_credential(
                self._factory,
                self._org_id,
                connector.id,
                verdict,
                cause,
                connector.auth_failures or 0,
            )
        if not result.ok:
            raise ApprovalNotAsked(
                f"{label}: its target could not be read ({result.error}); {not_asked}"
            )
        if not result.data and not adapter.shown_pins.intersection(parameters):
            return action
        for key, value in result.data.items():
            given = parameters.get(key)
            if key in adapter.shown_pins:
                # Set by the reader only (M1-192).
                continue
            if given is None or (isinstance(given, str) and not given.strip()):
                # Left out: the value read is the one asked about.
                continue
            if not adapter.same_pin(key, given, value):
                raise ApprovalNotAsked(
                    f"{label}: the action names {key} '{str(given)[:80]}', "
                    f"but the target now reads '{str(value)[:80]}'; {not_asked}"
                )
        pinned = {**parameters, **result.data}
        for key in adapter.shown_pins:
            if result.data.get(key) is None:
                pinned.pop(key, None)
        return {**action, "tool_parameters": pinned}

    async def call_tool(
        self,
        _session,
        tool_name: str,
        parameters: dict[str, Any] | None = None,
    ) -> CallToolResult:
        descriptor = self._by_name.get(tool_name)
        if descriptor is None:
            return CallToolResult(
                isError=True,
                content=[
                    TextContent(
                        type="text", text=f"Unknown integration tool: {tool_name}"
                    )
                ],
            )
        async with self._factory() as db:
            connector = await IntegrationConnectorRepo.get_by_id(
                db, self._org_id, descriptor.connector_id
            )
            if connector is None or not connector.is_enabled:
                return CallToolResult(
                    isError=True,
                    content=[
                        TextContent(
                            type="text",
                            text="Integration connector is unavailable or disabled",
                        )
                    ],
                )
            adapter = get_adapter(connector.kind)
            if adapter is None:
                return CallToolResult(
                    isError=True,
                    content=[
                        TextContent(
                            type="text",
                            text=f"No adapter is installed for {connector.kind}",
                        )
                    ],
                )
            auth = IntegrationConnectorRepo.decrypt_auth(connector)
            earlier_failures = connector.auth_failures or 0
            with provider_answers() as answers:
                result = await adapter.safe_invoke(
                    descriptor.capability.action,
                    connector,
                    auth,
                    parameters or {},
                )
            verdict, cause = credential_verdict(connector.kind, result, answers)
            link_payload = result.data.get("integration_link")
            if result.ok and isinstance(link_payload, dict):
                try:
                    incident_id = uuid.UUID(str(link_payload["incident_id"]))
                    link = await IncidentIntegrationLinkRepo.upsert(
                        db,
                        self._org_id,
                        incident_id=incident_id,
                        connector_id=connector.id,
                        reference_type=str(link_payload["reference_type"]),
                        external_id=str(link_payload["external_id"]),
                        url=str(link_payload["url"]),
                        title=(
                            str(link_payload["title"])
                            if link_payload.get("title")
                            else None
                        ),
                        reference_meta=link_payload.get("reference_meta") or {},
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    result = dataclasses.replace(
                        result,
                        ok=False,
                        error=f"Invalid integration link payload: {exc}",
                    )
                else:
                    if link is None:
                        result = dataclasses.replace(
                            result,
                            ok=False,
                            error=(
                                "Incident or integration connector was not "
                                "found in this organization"
                            ),
                        )
            sync_payload = result.data.get("ticket_sync")
            if (
                result.ok
                and isinstance(sync_payload, dict)
                and config_flag(connector.config, "ticket_sync_enabled", False)
                and connector.kind in {"jira", "servicenow"}
            ):
                try:
                    await TicketSyncStateRepo.upsert(
                        db,
                        self._org_id,
                        connector_id=connector.id,
                        incident_id=uuid.UUID(str(sync_payload["incident_id"])),
                        external_ticket_id=str(sync_payload["external_ticket_id"]),
                        external_ticket_url=(
                            str(sync_payload["external_ticket_url"])
                            if sync_payload.get("external_ticket_url")
                            else None
                        ),
                        status_map=dict(connector.config.get("status_map") or {}),
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    result = dataclasses.replace(
                        result,
                        ok=False,
                        error=f"Invalid ticket sync payload: {exc}",
                    )
            await db.commit()
        # Its own task: the call has committed, and its result returns now,
        # whether the write is slow, fails or is cancelled.
        note_credential(
            self._factory,
            self._org_id,
            descriptor.connector_id,
            verdict,
            cause,
            earlier_failures,
        )
        payload = {
            "ok": result.ok,
            "data": result.data,
            "error": result.error,
        }
        return CallToolResult(
            isError=not result.ok,
            content=[TextContent(type="text", text=json.dumps(payload, default=str))],
        )
