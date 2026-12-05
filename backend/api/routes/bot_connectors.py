"""External chat bot connector management endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.auth import get_current_org, get_current_user, require_role
from backend.api.deps import get_db
from backend.api.schemas import (
    BotConnectorFieldOption,
    BotConnectorFieldSchema,
    BotConnectorListResponse,
    BotConnectorPlatformListResponse,
    BotConnectorPlatformSchema,
    BotConnectorResponse,
    BotConnectorRoutingChannel,
    BotConnectorRoutingChannelList,
    BotConnectorTestCheck,
    BotConnectorTestRequest,
    BotConnectorTestResponse,
    BotConnectorUpsert,
    BotUserLinkCreate,
    BotUserLinkListResponse,
    BotUserLinkResponse,
)
import backend.bots  # noqa: F401 - triggers adapter registry side-effect
from backend.bots.capabilities import (
    display_name,
    get_platform_capabilities,
    supports_interactive_actions,
)
from backend.bots.connectors import FieldSpec, get_adapter, list_platforms
from backend.bots.post_budget import LIVE_TEST_COMMAND, activity_checks, budget_for
from backend.bots.slack_socket import (
    SocketModeError,
    app_token,
    app_token_env,
    open_socket_url,
    socket_connectors,
    token_conflicts,
    uses_socket_mode,
)
from backend.bots.connectors.credentials import (
    UNREADABLE_HINT,
    readable,
    seal_credentials,
)
from backend.db.models import BotConnector, User
from backend.db.repos import (
    BotActionAuditRepo,
    BotConnectorRepo,
    BotUserLinkRepo,
    TeamRepo,
    UserRepo,
)

router = APIRouter(prefix="/bot-connectors", tags=["bot-connectors"])

ALLOWED_CAPABILITIES = {
    "incident_lookup",
    "session_status",
    "approvals",
    "copilot_chat",
    "notifications",
}

REQUIRED_CREDENTIAL_KEYS = {
    "telegram": ("bot_token",),
    "signal": ("service_url", "bot_number", "webhook_secret"),
    "whatsapp": ("access_token", "phone_number_id"),
    "slack": ("signing_secret", "bot_token"),
    "discord": ("public_key", "bot_token"),
    "google_chat": ("client_email", "private_key"),
    "teams": ("tenant_id", "client_id", "client_secret"),
    "teams_workflows": ("webhook_url",),
    "email": ("mailgun_api_key", "mailgun_domain"),
    "smtp": ("smtp_host", "smtp_port", "from_email"),
    "eventbridge": ("region", "event_bus_name"),
    "custom": (),
}

ALLOWED_LANES = {"respond", "track"}


def _validate_capabilities(capabilities: list[str]) -> list[str]:
    cleaned = sorted({item.strip() for item in capabilities if item and item.strip()})
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one capability is required",
        )

    invalid = [item for item in cleaned if item not in ALLOWED_CAPABILITIES]
    if invalid:
        allowed = ", ".join(sorted(ALLOWED_CAPABILITIES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported capabilities: {', '.join(invalid)}. Allowed: {allowed}",
        )
    return cleaned


def _validate_lanes(lanes: list[str]) -> list[str]:
    cleaned = [lane for lane in ("respond", "track") if lane in set(lanes)]
    invalid = sorted({lane for lane in lanes if lane not in ALLOWED_LANES})
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported lanes: {', '.join(invalid)}",
        )
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one delivery lane.",
        )
    return cleaned


def _validate_platform_lanes(platform: str, lanes: list[str]) -> list[str]:
    cleaned = _validate_lanes(lanes)
    # Not Teams (M1-96): Teams delivery is being rebuilt, so it gets no lane.
    if "track" in cleaned and platform not in {
        "slack",
        "discord",
        "google_chat",
        "eventbridge",
    }:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Track lane currently supports Slack, Discord, Google Chat, "
                "and AWS EventBridge."
            ),
        )
    return cleaned


def _encrypt_platform_credentials(
    platform: str,
    credentials: dict | None,
) -> dict | None:
    # Sealed platforms (Teams Workflows, Google Chat, EventBridge and, since
    # M1-113, Slack) never store a credential value in the clear.
    return seal_credentials(platform, credentials)


def _resolve_credentials(
    body: BotConnectorUpsert,
    existing: BotConnector | None = None,
) -> dict | None:
    if body.clear_credentials:
        return None
    if body.credentials is None:
        return None if existing is None else existing.credentials
    return body.credentials


def _callback_status(
    body: BotConnectorUpsert,
    credentials: dict | None,
    existing: BotConnector | None = None,
) -> str:
    """Describe callback readiness without claiming a callback ran."""

    enabled = (
        supports_interactive_actions(body.platform) and body.native_actions_enabled
    )
    verifier = _callback_verifier(
        body.platform,
        config=body.config,
        credentials=credentials,
    )
    if not enabled or not verifier:
        return "not_configured"
    if (
        existing is not None
        and existing.platform == body.platform
        and existing.callback_status == "verified"
        and _callback_verifier(
            existing.platform,
            config=existing.config,
            credentials=existing.credentials,
        )
        == verifier
    ):
        return "verified"
    return "configured"


def _callback_verifier(
    platform: str,
    *,
    config: dict | None,
    credentials: dict | None,
) -> str:
    if platform == "slack":
        # Stored sealed (M1-113): compare what the secret is, not its ciphertext.
        return readable((credentials or {}).get("signing_secret")) or ""
    if platform == "teams":
        return str(
            (config or {}).get("bot_app_id")
            or (credentials or {}).get("bot_app_id")
            or ""
        ).strip()
    if platform == "discord":
        return str((credentials or {}).get("public_key") or "").strip()
    return ""


def _scoped_config(
    config: dict | None,
    *,
    team_scope: str,
    team_ids: list[uuid.UUID],
) -> dict | None:
    next_config = dict(config or {})
    if team_scope == "teams":
        next_config["team_scope"] = "teams"
        next_config["team_ids"] = [str(team_id) for team_id in team_ids]
    else:
        next_config.pop("team_scope", None)
        next_config.pop("team_ids", None)
    return next_config or None


def _connector_team_scope(connector: BotConnector) -> tuple[str, list[uuid.UUID]]:
    config = connector.config or {}
    if config.get("team_scope") != "teams":
        return "workspace", []
    out: list[uuid.UUID] = []
    for raw in config.get("team_ids") or []:
        try:
            out.append(raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    if not out:
        return "workspace", []
    return "teams", out


async def _validate_team_scope(
    db: AsyncSession,
    org_id: uuid.UUID,
    body: BotConnectorUpsert,
) -> list[uuid.UUID]:
    if body.team_scope != "teams":
        return []
    if not body.team_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one team or use workspace-wide scope.",
        )
    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for team_id in body.team_ids:
        if team_id in seen:
            continue
        seen.add(team_id)
        if await TeamRepo.get_by_id(db, org_id, team_id) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Team scope contains an unknown team.",
            )
        ordered.append(team_id)
    return ordered


async def _to_response(
    db: AsyncSession,
    org_id: uuid.UUID,
    connector: BotConnector,
) -> BotConnectorResponse:
    credentials = connector.credentials or {}
    caps = get_platform_capabilities(connector.platform)
    team_scope, team_ids = _connector_team_scope(connector)
    team_names: list[str] = []
    for team_id in team_ids:
        team = await TeamRepo.get_by_id(db, org_id, team_id)
        if team is not None:
            team_names.append(team.name)
    return BotConnectorResponse(
        id=connector.id,
        name=connector.name,
        platform=connector.platform,
        config=connector.config,
        allowed_capabilities=list(connector.allowed_capabilities or []),
        lanes=list(connector.lanes or []),
        status=connector.status,
        is_enabled=connector.is_enabled,
        created_at=connector.created_at,
        updated_at=connector.updated_at,
        last_checked_at=connector.last_checked_at,
        last_error=connector.last_error,
        credential_keys=sorted(credentials.keys()),
        has_credentials=bool(credentials),
        platform_label=display_name(connector.platform),
        platform_capabilities=caps.as_dict() if caps is not None else None,
        team_scope=team_scope,
        team_ids=team_ids,
        team_names=team_names,
        native_actions_enabled=connector.native_actions_enabled,
        callback_status=connector.callback_status,
        callback_last_verified_at=connector.callback_last_verified_at,
        callback_last_error=connector.callback_last_error,
    )


def _check(name: str, level: str, detail: str) -> BotConnectorTestCheck:
    return BotConnectorTestCheck(name=name, level=level, detail=detail)


def _resolve_test_chat_id(
    connector: BotConnector,
    requested: str | None,
) -> str | None:
    """Pick the destination for a live test: a channel with one fixed
    destination (M1-100: Teams Workflows) always uses it; otherwise
    caller-supplied wins, then the channel's default chat, then the first
    allowlisted chat."""
    fixed = getattr(get_adapter(connector.platform), "fixed_destination", None)
    if fixed:
        return fixed
    if requested and requested.strip():
        return requested.strip()
    config = connector.config or {}
    default_chat_id = config.get("default_chat_id")
    if default_chat_id:
        return str(default_chat_id)
    allowed = config.get("allowed_chat_ids") or []
    if isinstance(allowed, list):
        for item in allowed:
            if item:
                return str(item)
    return None


def _connector_config_checks(
    connector: BotConnector,
    *,
    requested_chat_id: str | None = None,
    shared_token_with: list[str] | None = None,
) -> list[BotConnectorTestCheck]:
    """Structured, network-free configuration + readiness checks.

    ``shared_token_with`` names the other Socket Mode channels that use this
    channel's app-level token (M1-97).

    Each check is a ``pass`` / ``warn`` / ``fail``. ``fail`` means the channel
    cannot work as configured; ``warn`` means it will work but a useful behavior
    is missing (e.g. no destination, native actions not yet verified).
    """
    checks: list[BotConnectorTestCheck] = []

    if not connector.is_enabled:
        checks.append(_check("enabled", "fail", "Connector is disabled."))
        return checks
    checks.append(_check("enabled", "pass", "Connector is enabled."))

    # A platform that sends nothing (M1-96: Teams) gets its reason and no
    # other check: credential, destination and native-action checks would read
    # as if the channel could post.
    platform_caps = get_platform_capabilities(connector.platform)
    if platform_caps is not None and platform_caps.unavailable_reason:
        checks.append(_check("platform", "fail", platform_caps.unavailable_reason))
        return checks

    credentials = connector.credentials or {}
    required_keys = REQUIRED_CREDENTIAL_KEYS.get(connector.platform, ())
    missing = [key for key in required_keys if not credentials.get(key)]
    # A sealed value this server's key cannot open is present but unusable.
    unreadable = [
        key
        for key in required_keys
        if connector.platform == "slack"
        and key not in missing
        and readable(credentials.get(key)) is None
    ]
    if missing:
        checks.append(
            _check(
                "credentials",
                "fail",
                f"Missing required credential keys: {', '.join(missing)}.",
            )
        )
    elif unreadable:
        checks.append(
            _check(
                "credentials",
                "fail",
                f"Stored {', '.join(unreadable)} {UNREADABLE_HINT}.",
            )
        )
    else:
        checks.append(
            _check(
                "credentials",
                "pass",
                (
                    "Required stored credentials are present."
                    if required_keys
                    else "No stored credentials required for this platform."
                ),
            )
        )

    if uses_socket_mode(connector):
        variable = app_token_env(connector)
        if app_token(connector) is None:
            checks.append(
                _check(
                    "socket_mode",
                    "fail",
                    f"Socket Mode is on, but the environment variable {variable} "
                    "does not hold an app-level token (xapp-).",
                )
            )
        elif shared_token_with:
            checks.append(
                _check(
                    "socket_mode",
                    "fail",
                    f"Socket Mode: this channel shares its Slack app (the app-level "
                    f"token in {variable} or the bot token) with "
                    f"{', '.join(shared_token_with)}. Each Socket Mode channel needs "
                    "its own Slack app, so none of them gets a socket; give each its "
                    "own app or switch the others to Request URLs.",
                )
            )
        else:
            checks.append(
                _check(
                    "socket_mode",
                    "pass",
                    f"Socket Mode: the app-level token comes from {variable}; "
                    "no public URL is needed.",
                )
            )

    capabilities = list(connector.allowed_capabilities or [])
    if not capabilities:
        checks.append(
            _check("capabilities", "fail", "At least one capability is required.")
        )
    else:
        checks.append(
            _check(
                "capabilities",
                "pass",
                f"Enabled capabilities: {', '.join(sorted(capabilities))}.",
            )
        )

    # Platform checks the adapter knows, without a network call (M1-100: the
    # Teams workflow URL, Microsoft Entra fields and OPSMENDER_PUBLIC_URL).
    adapter = get_adapter(connector.platform)
    if not missing:
        hook = getattr(adapter, "config_checks", None)
        if callable(hook):
            checks += [_check(*row) for row in hook(connector)]

    # Destination - a notifications channel with no chat target silently
    # delivers nowhere, so surface it as a warning operators can act on.
    if "notifications" in capabilities:
        target = _resolve_test_chat_id(connector, requested_chat_id)
        if getattr(adapter, "fixed_destination", None):
            checks.append(
                _check(
                    "destination",
                    "pass",
                    "Cards go to the channel or chat the workflow posts to.",
                )
            )
        elif target:
            checks.append(
                _check("destination", "pass", f"Lifecycle posts target chat {target}.")
            )
        else:
            checks.append(
                _check(
                    "destination",
                    "warn",
                    "No destination chat configured (set a default channel ID or "
                    "allowed chat IDs); lifecycle posts will be skipped.",
                )
            )

    # Team scope - informational. The resolver collapses an empty/invalid team
    # list back to workspace, so flag the case where the channel *meant* to be
    # team-scoped but no valid teams survived (it would silently go workspace-wide).
    scope, team_ids = _connector_team_scope(connector)
    raw_team_scope = (connector.config or {}).get("team_scope")
    if scope == "teams":
        checks.append(
            _check("team_scope", "pass", f"Scoped to {len(team_ids)} team(s).")
        )
    elif raw_team_scope == "teams":
        checks.append(
            _check(
                "team_scope",
                "warn",
                "Team-scoped channel has no valid teams; it will fall back to "
                "workspace-wide delivery.",
            )
        )
    else:
        checks.append(_check("team_scope", "pass", "Workspace-wide channel."))

    # Native-action readiness - only meaningful for verified-callback platforms.
    caps = get_platform_capabilities(connector.platform)
    if connector.native_actions_enabled:
        if not (caps and caps.interactive_actions):
            checks.append(
                _check(
                    "native_actions",
                    "warn",
                    "Native actions enabled but this platform does not support "
                    "verified interactive actions; posts use authenticated links.",
                )
            )
        elif connector.callback_status == "verified":
            checks.append(
                _check(
                    "native_actions",
                    "pass",
                    "Native actions enabled and a callback has been verified.",
                )
            )
        elif connector.callback_status == "configured":
            checks.append(
                _check(
                    "native_actions",
                    "warn",
                    "Native actions configured but not yet verified by a real "
                    "callback; buttons render and the first valid click verifies.",
                )
            )
        else:
            checks.append(
                _check(
                    "native_actions",
                    "warn",
                    "Native actions enabled but no callback verifier is configured; "
                    "posts fall back to authenticated links.",
                )
            )

    return checks


def _status_from_checks(checks: list[BotConnectorTestCheck]) -> tuple[bool, str, str]:
    """Derive (success, status, error_or_none) from structured checks."""
    failed = [c for c in checks if c.level == "fail"]
    if failed:
        # Map the first hard failure to a connector status for the badge.
        first = failed[0]
        if first.name == "enabled":
            return False, "disabled", first.detail
        if first.name == "credentials":
            return False, "not_configured", first.detail
        return False, "error", first.detail
    return True, "healthy", ""


def _field_spec_to_schema(spec: FieldSpec) -> BotConnectorFieldSchema:
    return BotConnectorFieldSchema(
        name=spec.name,
        label=spec.label,
        kind=spec.kind,
        group=spec.group,
        required=spec.required,
        default=spec.default,
        helper=spec.helper,
        doc_url=spec.doc_url,
        placeholder=spec.placeholder,
        options=[
            BotConnectorFieldOption(value=value, label=label)
            for value, label in spec.options
        ],
    )


def _platform_schema(platform: str) -> BotConnectorPlatformSchema | None:
    adapter = get_adapter(platform)
    if adapter is None:
        return None
    schema_fn = getattr(adapter, "form_schema", None)
    fields = schema_fn() if callable(schema_fn) else []
    from backend.auth.bot_oauth import is_platform_enabled as _oauth_enabled

    caps = get_platform_capabilities(platform)
    return BotConnectorPlatformSchema(
        platform=platform,
        fields=[_field_spec_to_schema(f) for f in fields],
        oauth_enabled=_oauth_enabled(platform),
        label=display_name(platform),
        capabilities=caps.as_dict() if caps is not None else None,
    )


@router.get(
    "/platforms",
    response_model=BotConnectorPlatformListResponse,
    summary="List supported chat platforms with their form schemas",
)
async def list_bot_platform_schemas(
    user: User = Depends(require_role("admin")),
):
    items: list[BotConnectorPlatformSchema] = []
    for platform in list_platforms():
        schema = _platform_schema(platform)
        if schema is not None:
            items.append(schema)
    return BotConnectorPlatformListResponse(items=items, total=len(items))


@router.get(
    "/platforms/{platform}/schema",
    response_model=BotConnectorPlatformSchema,
    summary="Get the form schema for a single chat platform",
)
async def get_bot_platform_schema(
    platform: str,
    user: User = Depends(require_role("admin")),
):
    schema = _platform_schema(platform)
    if schema is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown platform: {platform}",
        )
    return schema


@router.get(
    "/routing-channels",
    response_model=BotConnectorRoutingChannelList,
    summary="List the workspace's chat channels for personal routing",
)
async def list_routing_channels(
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    """Any member may route a stage to a chat channel (My routing), so any
    member may read each channel's id, name, platform and whether it is
    enabled. Nothing else: the full list stays admin-only."""
    items = await BotConnectorRepo.list_all(db, org_id)
    return BotConnectorRoutingChannelList(
        items=[BotConnectorRoutingChannel.model_validate(item) for item in items],
        total=len(items),
    )


@router.get(
    "",
    response_model=BotConnectorListResponse,
    summary="List external chat bot connectors",
)
async def list_bot_connectors(
    platform: str | None = Query(default=None),
    enabled_only: bool = False,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    items = await BotConnectorRepo.list_all(
        db,
        org_id,
        platform=platform,
        enabled_only=enabled_only,
    )
    return BotConnectorListResponse(
        items=[await _to_response(db, org_id, item) for item in items],
        total=len(items),
    )


@router.post(
    "",
    response_model=BotConnectorResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an external chat bot connector",
)
async def create_bot_connector(
    body: BotConnectorUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    team_ids = await _validate_team_scope(db, org_id, body)
    credentials = _resolve_credentials(body)
    credentials = _encrypt_platform_credentials(body.platform, credentials)
    try:
        connector = await BotConnectorRepo.create(
            db,
            org_id,
            name=body.name,
            platform=body.platform,
            config=_scoped_config(
                body.config, team_scope=body.team_scope, team_ids=team_ids
            ),
            credentials=credentials,
            allowed_capabilities=_validate_capabilities(body.allowed_capabilities),
            lanes=_validate_platform_lanes(body.platform, body.lanes),
            status="configured" if body.credentials else body.status,
            is_enabled=body.is_enabled,
            native_actions_enabled=(
                body.native_actions_enabled
                if supports_interactive_actions(body.platform)
                else False
            ),
        )
        connector.callback_status = _callback_status(body, credentials)
        await db.commit()
        await db.refresh(connector)
        return await _to_response(db, org_id, connector)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bot connector name already exists",
        ) from exc


@router.put(
    "/{connector_id}",
    response_model=BotConnectorResponse,
    summary="Update an external chat bot connector",
)
async def update_bot_connector(
    connector_id: uuid.UUID,
    body: BotConnectorUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    existing = await BotConnectorRepo.get_by_id(db, org_id, connector_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bot connector not found",
        )

    credentials = _resolve_credentials(body, existing)
    credentials = _encrypt_platform_credentials(body.platform, credentials)
    # Decide the callback state against the row as it was: the ORM update
    # below also rewrites ``existing`` in this session, so comparing after it
    # would always find the verifier unchanged.
    callback_status = _callback_status(body, credentials, existing)
    team_ids = await _validate_team_scope(db, org_id, body)
    try:
        updated = await BotConnectorRepo.update(
            db,
            org_id,
            connector_id,
            name=body.name,
            platform=body.platform,
            config=_scoped_config(
                body.config, team_scope=body.team_scope, team_ids=team_ids
            ),
            credentials=credentials,
            allowed_capabilities=_validate_capabilities(body.allowed_capabilities),
            lanes=_validate_platform_lanes(body.platform, body.lanes),
            status=(
                "configured"
                if credentials and body.status == "not_configured"
                else body.status
            ),
            is_enabled=body.is_enabled,
            native_actions_enabled=(
                body.native_actions_enabled
                if supports_interactive_actions(body.platform)
                else False
            ),
        )
        if updated is not None:
            updated.callback_status = callback_status
        await db.commit()
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Bot connector not found",
            )
        await db.refresh(updated)
        return await _to_response(db, org_id, updated)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bot connector name already exists",
        ) from exc


@router.post(
    "/{connector_id}/test",
    response_model=BotConnectorTestResponse,
    summary="Validate an external chat bot connector configuration",
)
async def test_bot_connector(
    connector_id: uuid.UUID,
    body: BotConnectorTestRequest | None = None,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    connector = await BotConnectorRepo.get_by_id(db, org_id, connector_id)
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bot connector not found",
        )

    request = body or BotConnectorTestRequest()
    adapter = get_adapter(connector.platform)
    shared_token_with = None
    if uses_socket_mode(connector):
        others = [c for c in await socket_connectors(db) if c.id != connector.id]
        shared_token_with = token_conflicts([*others, connector]).get(connector.id)
    checks = _connector_config_checks(
        connector,
        requested_chat_id=request.chat_id,
        shared_token_with=shared_token_with,
    )
    # A channel with a post limit (M1-100) also shows its recent posts.
    caps = get_platform_capabilities(connector.platform)
    budget = budget_for(connector.platform)
    if (
        connector.is_enabled
        and budget is not None
        and not (caps is not None and caps.unavailable_reason)
    ):
        checks += [
            _check(*row)
            for row in await activity_checks(
                db, org_id, connector, budget, now=datetime.now(timezone.utc)
            )
        ]
    target_chat_id = _resolve_test_chat_id(connector, request.chat_id)
    live_message_sent = False
    live_test_note = getattr(adapter, "live_test_note", None)

    # Only attempt a live check when configuration is sound - no point calling a
    # provider with missing credentials.
    config_ok = not any(c.level == "fail" for c in checks)
    if request.live and config_ok:
        if adapter is None:
            checks.append(
                _check(
                    "connection", "fail", "No adapter is registered for this platform."
                )
            )
        else:
            # Provider reachability, where the adapter supports a dedicated probe.
            probe = getattr(adapter, "test_connection", None)
            if callable(probe):
                ok, err = await probe(connector)
                checks.append(
                    _check("connection", "pass", "Provider credentials accepted.")
                    if ok
                    else _check("connection", "fail", f"Connection failed: {err}")
                )
            # Socket Mode: Slack must accept the app-level token. Asking for a
            # socket URL proves it without holding a socket (M1-97).
            token = app_token(connector) if uses_socket_mode(connector) else None
            if token is not None:
                try:
                    await open_socket_url(token)
                    checks.append(
                        _check(
                            "socket_mode_live",
                            "pass",
                            "Slack accepted the app-level token for Socket Mode.",
                        )
                    )
                except SocketModeError as exc:
                    checks.append(
                        _check(
                            "socket_mode_live",
                            "fail",
                            f"Slack refused Socket Mode for the app-level token: {exc}."
                            if exc.refused
                            else f"Slack did not open a socket ({exc}); try again later.",
                        )
                    )
                except Exception as exc:  # noqa: BLE001 - a network failure
                    checks.append(
                        _check(
                            "socket_mode_live",
                            "fail",
                            f"Could not reach Slack: {type(exc).__name__}.",
                        )
                    )
            # Live delivery - actually send a message to the resolved destination.
            if not any(c.level == "fail" for c in checks):
                if not target_chat_id:
                    checks.append(
                        _check(
                            "delivery",
                            "fail",
                            "No destination chat to send a live test message to.",
                        )
                    )
                else:
                    send = getattr(adapter, "send_message", None)
                    if not callable(send):
                        checks.append(
                            _check(
                                "delivery",
                                "warn",
                                "This adapter does not support an outbound test message.",
                            )
                        )
                    else:
                        ok, err = await send(
                            connector,
                            chat_id=target_chat_id,
                            text=(
                                "OpsMender test message: your Notification Channel "
                                "is configured correctly."
                            ),
                        )
                        if budget is not None:
                            # Counted toward the post limit, never blocked by
                            # it (an admin action; the margin covers it). An
                            # accepted test lets held cards post again.
                            await BotActionAuditRepo.create(
                                db,
                                org_id,
                                connector_id=connector.id,
                                platform=connector.platform,
                                chat_id=target_chat_id,
                                command=LIVE_TEST_COMMAND,
                                status="ok" if ok else "delivery_failed",
                                detail=None if ok else (err or "")[:1000],
                            )
                        if ok:
                            live_message_sent = True
                            checks.append(
                                _check(
                                    "delivery",
                                    "pass",
                                    live_test_note
                                    or f"Test message delivered to {target_chat_id}.",
                                )
                            )
                        else:
                            checks.append(
                                _check("delivery", "fail", f"Delivery failed: {err}")
                            )

    success, next_status, error = _status_from_checks(checks)
    await BotConnectorRepo.mark_status(
        db,
        org_id,
        connector_id,
        status=next_status,
        error=error or None,
    )
    await db.commit()

    if not success:
        summary = next(c.detail for c in checks if c.level == "fail")
    elif live_message_sent:
        summary = (
            live_test_note
            or "Live test message delivered; configuration looks healthy."
        )
    elif request.live:
        summary = "Configuration checks passed."
    else:
        summary = (
            "Configuration and readiness checks passed. Run a live test to send "
            "a real message."
        )

    return BotConnectorTestResponse(
        success=success,
        detail=summary,
        status=next_status,
        checks=checks,
        live_message_sent=live_message_sent,
        target_chat_id=target_chat_id,
    )


@router.delete(
    "/{connector_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an external chat bot connector",
)
async def delete_bot_connector(
    connector_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    deleted = await BotConnectorRepo.delete(db, org_id, connector_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bot connector not found",
        )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Bot user links - map external chat-platform identities to OpsMender users
# ---------------------------------------------------------------------------


async def _link_to_response(db: AsyncSession, link) -> BotUserLinkResponse:
    opsmender_user = await UserRepo.get_by_id(db, link.opsmender_user_id)
    return BotUserLinkResponse(
        id=link.id,
        connector_id=link.connector_id,
        platform_user_id=link.platform_user_id,
        opsmender_user_id=link.opsmender_user_id,
        opsmender_username=opsmender_user.username if opsmender_user else "(deleted)",
        opsmender_role=opsmender_user.role if opsmender_user else "viewer",
        created_at=link.created_at,
        external_username=link.external_username,
        external_display_name=link.external_display_name,
        last_seen_at=link.last_seen_at,
        verified=link.verified,
    )


@router.get(
    "/{connector_id}/user-links",
    response_model=BotUserLinkListResponse,
    summary="List chat-platform identity mappings for a connector",
)
async def list_bot_user_links(
    connector_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    connector = await BotConnectorRepo.get_by_id(db, org_id, connector_id)
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bot connector not found",
        )
    links = await BotUserLinkRepo.list_by_connector(db, org_id, connector_id)
    items = [await _link_to_response(db, link) for link in links]
    return BotUserLinkListResponse(items=items, total=len(items))


@router.post(
    "/{connector_id}/user-links",
    response_model=BotUserLinkResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Map a chat-platform user to an OpsMender user",
)
async def create_bot_user_link(
    connector_id: uuid.UUID,
    body: BotUserLinkCreate,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    connector = await BotConnectorRepo.get_by_id(db, org_id, connector_id)
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bot connector not found",
        )

    opsmender_user = await UserRepo.get_by_id(db, body.opsmender_user_id)
    if opsmender_user is None or not await UserRepo.is_member(
        db, body.opsmender_user_id, org_id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OpsMender user not found in this workspace",
        )

    platform_user_id = body.platform_user_id.strip()
    if not platform_user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="platform_user_id is required",
        )

    existing = await BotUserLinkRepo.get_by_platform_user(
        db,
        org_id,
        connector_id=connector_id,
        platform_user_id=platform_user_id,
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This platform user is already linked on this connector",
        )

    link = await BotUserLinkRepo.create(
        db,
        org_id,
        connector_id=connector_id,
        platform_user_id=platform_user_id,
        opsmender_user_id=body.opsmender_user_id,
        created_by=user.id,
        external_username=body.external_username,
        external_display_name=body.external_display_name,
    )
    await db.commit()
    await db.refresh(link)
    return await _link_to_response(db, link)


@router.delete(
    "/{connector_id}/user-links/{link_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a chat-platform identity mapping",
)
async def delete_bot_user_link(
    connector_id: uuid.UUID,
    link_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    link = await BotUserLinkRepo.get_by_id(db, org_id, link_id)
    if link is None or link.connector_id != connector_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Link not found",
        )
    await BotUserLinkRepo.delete(db, org_id, link_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
