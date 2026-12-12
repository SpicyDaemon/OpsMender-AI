"""Admin management for external integration connectors."""

from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import backend.integrations  # noqa: F401 - register bundled adapters
from backend.api.auth import get_current_org, require_role
from backend.api.deps import get_db
from backend.api.schemas import (
    IntegrationCapabilityResponse,
    IntegrationConnectorListResponse,
    IntegrationConnectorResponse,
    IntegrationConnectorUpsert,
    IntegrationFieldOptionResponse,
    IntegrationFieldResponse,
    IntegrationKindListResponse,
    IntegrationKindResponse,
    IntegrationTestResponse,
)
from backend.db.models import IntegrationConnector, User
from backend.db.repos import (
    AUTH_UNSET,
    IntegrationConnectorRepo,
    TicketSyncStateRepo,
)
from backend.integrations.addresses import (
    ADDRESS_CREDENTIALS,
    address_origin,
    check_url,
    effective_origin,
    normalize_base_url,
)
from backend.integrations.base import IntegrationFieldSpec
from backend.integrations.http import (
    certificate_context,
    checked_header_name,
    checked_headers,
)
from backend.integrations.registry import (
    base_url_metadata,
    coerce_config,
    config_fields,
    credential_fields_by_auth,
    credential_read_order,
    get_adapter,
    get_kind,
    list_kinds,
    missing_required_credentials,
    missing_required_settings,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])

UNREADABLE_CREDENTIALS = (
    "The stored credentials cannot be read with this server's secret key "
    "(the key changed, or another server saved them). Enter them again."
)


def _field_response(
    field: IntegrationFieldSpec, read_order: tuple[str, ...] = ()
) -> IntegrationFieldResponse:
    return IntegrationFieldResponse(
        name=field.name,
        label=field.label,
        kind=field.kind,
        group=field.group,
        required=field.required,
        helper=field.helper,
        placeholder=field.placeholder,
        doc_url=field.doc_url,
        options=[
            IntegrationFieldOptionResponse(value=value, label=label)
            for value, label in field.options
        ],
        default=field.default,
        read_order=list(read_order),
    )


def _legacy_headers(row: IntegrationConnector) -> bool:
    """Whether a Custom HTTP connector keeps request headers in its
    settings, as it was saved before they were credentials (M1-193)."""
    return row.kind == "custom" and bool((row.config or {}).get("headers"))


def _response(row: IntegrationConnector) -> IntegrationConnectorResponse:
    auth_keys: list[str] = []
    unreadable = False
    if row.auth_encrypted:
        try:
            auth_keys = sorted(IntegrationConnectorRepo.decrypt_auth(row))
        except (ValueError, TypeError):
            auth_keys = []
            unreadable = True
    config = dict(row.config or {})
    if row.kind == "custom":
        # Request headers are shown as a credential: set or not, never
        # their values.
        if config.pop("headers", None):
            auth_keys = sorted({*auth_keys, "headers"})
    return IntegrationConnectorResponse(
        id=row.id,
        org_id=row.org_id,
        kind=row.kind,
        name=row.name,
        base_url=row.base_url,
        auth_type=row.auth_type,
        auth_keys=auth_keys,
        has_auth=bool(row.auth_encrypted) or bool(auth_keys),
        auth_unreadable=unreadable,
        config=config,
        is_enabled=row.is_enabled,
        status=row.status,
        last_checked_at=row.last_checked_at,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _validate_body(
    body: IntegrationConnectorUpsert,
    row: IntegrationConnector | None = None,
) -> tuple[str | None, dict]:
    definition = get_kind(body.kind)
    if definition is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported integration kind: {body.kind}",
        )
    if body.auth_type not in definition.auth_types:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Authentication type '{body.auth_type}' is not supported "
                f"for {definition.label}"
            ),
        )
    if body.auth is not None and body.clear_auth:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide auth or clear_auth, not both",
        )
    # Checked and converted on the server, so an API client cannot store a
    # setting the form would refuse or an address a connector must not use
    # (M1-157). On an update only what the request changes is checked, so a
    # row saved before these rules can still be renamed or disabled; its
    # address is checked again before every call.
    same_kind = row is not None and row.kind == body.kind
    stored = (row.config or {}) if same_kind else None
    try:
        if body.kind == "custom":
            _headers_to_credentials(body)
        _check_headers(body)
        config = coerce_config(body.kind, body.config, stored)
        base_url = str(body.base_url or "").strip() or None
        unchanged = (
            same_kind
            and base_url == (str(row.base_url or "").strip() or None)
            and config.get("edition") == (stored or {}).get("edition")
        )
        if not unchanged:
            base_url = normalize_base_url(body.kind, base_url, config)
        ca_cert = (body.auth or {}).get("ca_cert")
        if ca_cert:
            certificate_context(ca_cert)
        for name in ADDRESS_CREDENTIALS:
            value = (body.auth or {}).get(name)
            if isinstance(value, str):
                # Stored as checked, as base_url is (M1-193).
                body.auth[name] = value = value.strip()
            if value:
                check_url(str(value), name)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    if row is None or (config, body.kind, body.auth_type, base_url) != (
        row.config or {},
        row.kind,
        row.auth_type,
        row.base_url,
    ):
        # Like the address, only what an update changes is checked, so an
        # older connector missing a setting can still be renamed, enabled
        # or disabled (M1-193).
        missing = missing_required_settings(body.kind, config)
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{definition.label} needs these settings: {', '.join(missing)}."
                ),
            )
    return base_url, config


def _headers_to_credentials(body: IntegrationConnectorUpsert) -> None:
    """Custom HTTP request headers are credentials (M1-193): headers sent as
    a setting, as they were saved before, go to the encrypted credentials."""
    config = dict(body.config)
    legacy = config.pop("headers", None)
    auth = dict(body.auth or {})
    if legacy not in (None, "", {}) and "headers" not in auth and not body.clear_auth:
        auth["headers"] = legacy
    body.config = config
    if auth or body.auth is not None:
        body.auth = auth


def _check_headers(body: IntegrationConnectorUpsert) -> None:
    """A kind's request headers credential (Custom HTTP, Kubernetes) must be
    a JSON object of valid HTTP fields, so a value cannot carry a line break
    into a request, or into the HTTP library's error and from there into
    the connector's last error (M1-193). So must a header name credential
    (Custom HTTP's API key header)."""
    auth = body.auth or {}
    # Any sign-in method: an adapter reads the headers it is given.
    fields = {
        field.name: field
        for fields in credential_fields_by_auth(body.kind).values()
        for field in fields
    }
    if "headers" in fields and auth.get("headers") is not None:
        auth["headers"] = checked_headers(auth["headers"], fields["headers"].label)
    if "header" in fields and str(auth.get("header") or "").strip():
        # Blank means the adapter's default name.
        auth["header"] = checked_header_name(auth["header"], fields["header"].label)


def _move(
    row: IntegrationConnector,
    body: IntegrationConnectorUpsert,
    base_url: str | None,
) -> str | None:
    """How this update moves where the connector's credentials go, or
    ``None`` when it does not: another origin (scheme, host, port), another
    kind or sign-in method, or another address in a credential (Google's
    token URI)."""
    if row.kind != body.kind or row.auth_type != body.auth_type:
        return "changes the connector's kind or sign-in method"
    before = effective_origin(row.kind, row.base_url)
    after = effective_origin(body.kind, base_url)
    if before != after:
        return (
            f"moves the connector from {before or 'no address'} to "
            f"{after or 'no address'}"
        )
    entered = body.auth or {}
    if any(entered.get(name) is not None for name in ADDRESS_CREDENTIALS):
        try:
            stored = IntegrationConnectorRepo.decrypt_auth(row)
        except (ValueError, TypeError):
            stored = {}
        for name, default in ADDRESS_CREDENTIALS.items():
            # A blank value means the kind's own default address.
            if entered.get(name) is not None and address_origin(
                str(entered[name] or default)
            ) != address_origin(str(stored.get(name) or default)):
                return f"changes the connector's {name}"
    return None


def _reentered_auth(
    body: IntegrationConnectorUpsert, change: str, *, legacy_headers: bool = False
) -> dict | None:
    """The credentials of a connector whose credentials would go somewhere
    else: only those entered in this request.

    Stored credentials never follow a connector to another server, or an
    admin could point it at a server of their own and press Test to
    receive its token (M1-157). Neither do request headers a Custom HTTP
    connector kept in its settings: they are entered again or cleared
    (M1-193).
    """
    entered = {
        key: value for key, value in (body.auth or {}).items() if value is not None
    }
    missing = missing_required_credentials(body.kind, body.auth_type, entered)
    if legacy_headers and "headers" not in (body.auth or {}):
        missing += [
            field.label
            for field in credential_fields_by_auth(body.kind)[body.auth_type]
            if field.name == "headers" and not field.required
        ]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"This change {change}, so its stored credentials are not "
                f"kept. Enter them again: {', '.join(missing)}."
            ),
        )
    return entered or None


def _require_credentials(body: IntegrationConnectorUpsert, auth: dict | None) -> None:
    """Refuse a connector whose sign-in method requires a credential that
    ``auth``, what the connector will hold, leaves empty (M1-198). Only the
    field is named, never a value."""
    missing = missing_required_credentials(body.kind, body.auth_type, auth)
    if missing:
        definition = get_kind(body.kind)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"{definition.label if definition else body.kind} needs these "
                f"credentials: {', '.join(missing)}."
            ),
        )


def _new_credentials(row: IntegrationConnector, auth: dict | None | object) -> bool:
    """Whether a save stores other credentials than the connector holds."""
    if auth is AUTH_UNSET:
        return False
    try:
        stored = IntegrationConnectorRepo.decrypt_auth(row)
    except (ValueError, TypeError):
        return True
    return (auth or {}) != stored


@router.get("/kinds", response_model=IntegrationKindListResponse)
async def list_integration_kinds(
    user: User = Depends(require_role("admin")),
):
    items: list[IntegrationKindResponse] = []
    for definition in list_kinds():
        adapter = get_adapter(definition.kind)
        base_url_helper, base_url_placeholder = base_url_metadata(definition.kind)
        items.append(
            IntegrationKindResponse(
                kind=definition.kind,
                label=definition.label,
                supports_base_url=definition.supports_base_url,
                base_url_helper=base_url_helper,
                base_url_placeholder=base_url_placeholder,
                default_origin=(
                    effective_origin(definition.kind, None)
                    if definition.supports_base_url
                    else None
                ),
                auth_types=list(definition.auth_types),
                adapter_available=adapter is not None,
                capabilities=[
                    IntegrationCapabilityResponse(
                        action=capability.action,
                        description=capability.description,
                        classification=capability.classification,
                        mutating=capability.mutating,
                        always_requires_approval=(capability.always_requires_approval),
                    )
                    for capability in (() if adapter is None else adapter.capabilities)
                ],
                credential_fields={
                    auth_type: [
                        _field_response(
                            field,
                            credential_read_order(
                                definition.kind, auth_type, field.name
                            ),
                        )
                        for field in fields
                    ]
                    for auth_type, fields in credential_fields_by_auth(
                        definition.kind
                    ).items()
                },
                config_fields=[
                    _field_response(field) for field in config_fields(definition.kind)
                ],
            )
        )
    return IntegrationKindListResponse(items=items, total=len(items))


@router.get("", response_model=IntegrationConnectorListResponse)
async def list_integration_connectors(
    kind: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    rows = await IntegrationConnectorRepo.list_for_org(
        db, org_id, enabled_only=enabled_only, kind=kind
    )
    return IntegrationConnectorListResponse(
        items=[_response(row) for row in rows],
        total=len(rows),
    )


@router.post(
    "",
    response_model=IntegrationConnectorResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_integration_connector(
    body: IntegrationConnectorUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    base_url, config = _validate_body(body)
    _require_credentials(body, body.auth)
    try:
        row = await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind=body.kind,
            name=body.name,
            base_url=base_url,
            auth_type=body.auth_type,
            auth=body.auth,
            config=config,
            is_enabled=body.is_enabled,
        )
        await db.commit()
        await db.refresh(row)
        return _response(row)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Integration connector name already exists",
        ) from exc


@router.put(
    "/{connector_id}",
    response_model=IntegrationConnectorResponse,
)
async def update_integration_connector(
    connector_id: uuid.UUID,
    body: IntegrationConnectorUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Integration connector not found")
    base_url, config = _validate_body(body, row)
    legacy_headers = _legacy_headers(row) and body.kind == "custom"
    change = (
        _move(row, body, base_url) if row.auth_encrypted or legacy_headers else None
    )
    if (
        legacy_headers
        and change is None
        and not body.clear_auth
        and "headers" not in (body.auth or {})
    ):
        # Kept where they are until they are entered again (M1-193).
        config["headers"] = row.config["headers"]
    auth: dict | None | object
    if body.clear_auth:
        auth = None
    elif change is not None:
        auth = _reentered_auth(body, change, legacy_headers=legacy_headers)
    elif body.auth is not None:
        try:
            auth = IntegrationConnectorRepo.decrypt_auth(row)
        except (ValueError, TypeError):
            auth = {}
        for key, value in body.auth.items():
            if value is None:
                auth.pop(key, None)
            else:
                auth[key] = value
    else:
        auth = AUTH_UNSET
    if (body.kind, body.auth_type) != (row.kind, row.auth_type):
        # A new kind or sign-in method needs its credentials, judged on
        # what the connector will hold (M1-198). Left unset here means the
        # row stores none: stored credentials are entered again above. An
        # older row missing one can still be renamed, enabled or disabled.
        _require_credentials(body, auth if isinstance(auth, dict) else None)
    # Health is the tested setup's: another origin, kind, sign-in method or
    # credentials read configured (saved, not tested) until the next Test
    # (M1-190).
    retest = (
        change is not None
        or (not row.auth_encrypted and _move(row, body, base_url) is not None)
        or _new_credentials(row, auth)
    )
    try:
        await IntegrationConnectorRepo.update(
            db,
            row,
            kind=body.kind,
            name=body.name,
            base_url=base_url,
            auth_type=body.auth_type,
            auth=auth,
            config=config,
            is_enabled=body.is_enabled,
        )
        if retest:
            await IntegrationConnectorRepo.reset_health(db, row)
        status_map = config.get("status_map")
        if isinstance(status_map, dict):
            await TicketSyncStateRepo.update_status_map_for_connector(
                db,
                row.id,
                status_map,
            )
        await db.commit()
        await db.refresh(row)
        return _response(row)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Integration connector name already exists",
        ) from exc


@router.delete("/{connector_id}", status_code=204)
async def delete_integration_connector(
    connector_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    if not await IntegrationConnectorRepo.delete(db, org_id, connector_id):
        raise HTTPException(status_code=404, detail="Integration connector not found")
    await db.commit()
    return Response(status_code=204)


@router.post(
    "/{connector_id}/test",
    response_model=IntegrationTestResponse,
)
async def test_integration_connector(
    connector_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Integration connector not found")
    adapter = get_adapter(row.kind)
    start = time.monotonic()
    if adapter is None:
        result_error = f"No adapter is installed for {row.kind}"
        await IntegrationConnectorRepo.mark_status(
            db, row, status="error", error=result_error
        )
        await db.commit()
        return IntegrationTestResponse(success=False, detail=result_error)
    try:
        auth = IntegrationConnectorRepo.decrypt_auth(row)
    except ValueError:
        result_error = UNREADABLE_CREDENTIALS
        await IntegrationConnectorRepo.mark_status(
            db, row, status="error", error=result_error
        )
        await db.commit()
        return IntegrationTestResponse(success=False, detail=result_error)
    result = await adapter.safe_invoke("test_connection", row, auth)
    latency_ms = int((time.monotonic() - start) * 1000)
    detail = (
        str(result.data.get("detail") or "Connection successful.")
        if result.ok
        else (result.error or "Connection failed.")
    )
    await IntegrationConnectorRepo.mark_status(
        db,
        row,
        status="healthy" if result.ok else "error",
        error=None if result.ok else detail,
    )
    await db.commit()
    return IntegrationTestResponse(
        success=result.ok,
        detail=detail,
        latency_ms=latency_ms,
    )
