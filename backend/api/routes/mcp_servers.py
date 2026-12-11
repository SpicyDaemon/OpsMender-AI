"""MCP server management endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.auth import get_current_org, get_current_user, require_role
from backend.api.deps import get_db
from backend.auth.roles import request_role
from backend.api.schemas import (
    MCPServerListResponse,
    MCPServerResponse,
    MCPServerStatusListResponse,
    MCPServerStatusResponse,
    MCPServerTestResponse,
    MCPServerUpsert,
)
from backend.config_loader import MCPServerConfig
from backend.db.models import MCPServer, UnreadableMCPSecret, User
from backend.db.repos import MCPServerOAuthTokenRepo, MCPServerRepo
from backend.mcp.client import connect, list_tools
from backend.mcp.oauth import (
    ClientRegistration,
    MCPOAuthError,
    build_authorize_url,
    canonical_resource_uri,
    discover_protected_resource_metadata,
    exchange_code,
    fetch_authz_server_metadata,
    generate_pkce_pair,
    register_client_dynamically,
    sign_state,
    verify_redirect_issuer,
    verify_state,
)

router = APIRouter(prefix="/mcp-servers", tags=["mcp-servers"])


async def _maybe_sync_mcp_json(request: Request, org_id: uuid.UUID) -> None:
    """Best-effort file mirror (Sprint 42 step 6). No-op when disabled."""
    syncer = getattr(request.app.state, "mcp_json_syncer", None)
    if syncer is None or not syncer.enabled:
        return
    try:
        await syncer.export_org(org_id)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "mcp_json: export after CRUD failed", exc_info=True
        )


def _public_base_url(request: Request) -> str:
    fwd_proto = request.headers.get("x-forwarded-proto")
    fwd_host = request.headers.get("x-forwarded-host")
    scheme = fwd_proto or request.url.scheme
    host = fwd_host or request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}"


def _oauth_redirect_uri(request: Request) -> str:
    return f"{_public_base_url(request)}/mcp-servers/oauth/callback"


def _redirect_with(request: Request, params: dict[str, str]) -> RedirectResponse:
    target = f"{_public_base_url(request)}/dashboard/mcp-servers?{urlencode(params)}"
    return RedirectResponse(target, status_code=status.HTTP_302_FOUND)


def _readable_env(server: MCPServer) -> dict[str, str] | None:
    """The server's environment values, or ``None`` when this server's key
    cannot open them (M1-205): the Test button and the doctor name that."""
    try:
        return server.env_vars
    except UnreadableMCPSecret:
        return None


def _scopes_from_server(server: MCPServer) -> list[str]:
    raw = (_readable_env(server) or {}).get("OPSMENDER_MCP_OAUTH_SCOPES", "")
    return [part for part in raw.replace(",", " ").split() if part]


def _env_client_registration(server: MCPServer) -> ClientRegistration | None:
    env = _readable_env(server) or {}
    client_id = env.get("OPSMENDER_MCP_OAUTH_CLIENT_ID")
    client_secret = env.get("OPSMENDER_MCP_OAUTH_CLIENT_SECRET")
    if not client_id:
        return None
    return ClientRegistration(client_id=client_id, client_secret=client_secret)


def _expires_at(expires_in: int | None) -> datetime | None:
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=expires_in)


def _to_runtime_config(
    body: MCPServerUpsert,
    *,
    token: str | None,
    env: dict[str, str] | None,
) -> MCPServerConfig:
    return MCPServerConfig(
        name=body.name,
        transport=body.transport,
        command=body.command,
        args=body.args,
        env=env,
        url=body.url,
        token=token,
    )


def _oauth_status_from_token(token_row) -> str | None:
    """Compute the oauth_status string from a token row (or None)."""
    if token_row is None:
        return None
    now = datetime.now(timezone.utc)
    if (
        token_row.expires_at is not None
        and token_row.expires_at < now
        and not token_row.refresh_token_encrypted
    ):
        return "reconnect_needed"
    return "connected"


def _to_response(
    server: MCPServer, token_row=None, *, reveal: bool = True
) -> MCPServerResponse:
    """``reveal`` is for admins: command, args, URL and environment values
    carry the credentials the AI uses, so others get the key names only. The
    token is never returned."""
    env = _readable_env(server)
    unreadable = server.unreadable_values()
    return MCPServerResponse(
        id=server.id,
        name=server.name,
        transport=server.transport,
        command=server.command if reveal else None,
        args=server.args if reveal else None,
        url=server.url if reveal else None,
        env_vars=env if reveal else None,
        env_keys=sorted(env or {}),
        inherit_env=server.inherit_env,
        is_active=server.is_active,
        created_at=server.created_at,
        has_token=server.has_token,
        token_unreadable="token" in unreadable,
        env_vars_unreadable="environment values" in unreadable,
        oauth_status=_oauth_status_from_token(token_row),
    )


def _resolve_token(
    body: MCPServerUpsert, existing: MCPServer | None = None
) -> str | None:
    if body.clear_token:
        return None
    if body.token is None:
        if existing is None:
            return None
        try:
            return existing.token
        except UnreadableMCPSecret as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
    if body.token == "":
        return None
    return body.token


def _resolve_env(
    body: MCPServerUpsert, existing: MCPServer | None = None
) -> dict[str, str] | None:
    """As :func:`_resolve_token` for the token: environment values this
    server's key cannot open are replaced only by values entered again and
    cleared only with ``clear_env_vars``. A save that sends none (the page
    shows none for them) is refused, so they are not lost to a save made
    for something else, and putting the key back still recovers them."""
    if body.clear_env_vars:
        return None
    if existing is not None and not body.env_vars:
        try:
            existing.env_vars
        except UnreadableMCPSecret as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{exc} Putting back the secret key that saved them "
                "makes them readable again; to remove them, save with "
                "clear_env_vars.",
            ) from exc
    return body.env_vars


def _status_from_server(server: MCPServer) -> str:
    now = datetime.now(timezone.utc)
    if server.last_successful_call_at is None:
        return "error"
    last_success = server.last_successful_call_at
    if last_success.tzinfo is None:
        last_success = last_success.replace(tzinfo=timezone.utc)
    age = now - last_success
    if age < timedelta(minutes=5):
        return "healthy"
    if age <= timedelta(minutes=60):
        return "stale"
    return "error"


@router.get(
    "/oauth/start",
    summary="Begin OAuth authorization for an HTTP MCP server",
)
async def start_mcp_oauth(
    request: Request,
    id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    """Return an authorization URL for the frontend to navigate to."""

    server = await MCPServerRepo.get_by_id(db, org_id, id)
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found",
        )
    if server.transport not in {"http", "sse"} or not server.url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth is only available for URL-based MCP servers.",
        )

    redirect_uri = _oauth_redirect_uri(request)
    try:
        prm = await discover_protected_resource_metadata(server.url)
        metadata = None
        last_error: Exception | None = None
        for issuer in prm.authorization_servers:
            try:
                metadata = await fetch_authz_server_metadata(issuer)
                break
            except MCPOAuthError as exc:
                last_error = exc
        if metadata is None:
            raise MCPOAuthError(
                f"No usable authorization server metadata found: {last_error}"
            )

        client_registration = _env_client_registration(server)
        if client_registration is None:
            client_registration = await register_client_dynamically(
                metadata,
                redirect_uris=[redirect_uri],
            )

        resource = prm.resource or canonical_resource_uri(server.url)
        pkce = generate_pkce_pair()
        state = sign_state(
            server_id=str(server.id),
            issuer=metadata.issuer,
            code_verifier=pkce.code_verifier,
            resource=resource,
            org_id=str(org_id),
            client_id=client_registration.client_id,
            client_secret=client_registration.client_secret,
        )
        authorize_url = build_authorize_url(
            metadata,
            client_id=client_registration.client_id,
            redirect_uri=redirect_uri,
            resource=resource,
            scopes=_scopes_from_server(server),
            state=state,
            code_challenge=pkce.code_challenge,
        )
        return {"authorize_url": authorize_url}
    except MCPOAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get(
    "/oauth/callback",
    summary="OAuth callback for HTTP MCP server authorization",
)
async def mcp_oauth_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Public callback. The state, a single-use random reference to the
    request kept on the server, is the authentication boundary."""

    error = request.query_params.get("error")
    code = request.query_params.get("code")
    state_raw = request.query_params.get("state")
    received_iss = request.query_params.get("iss")

    if error:
        return _redirect_with(request, {"mcp_oauth": "error", "detail": error})
    if not code or not state_raw:
        return _redirect_with(
            request,
            {"mcp_oauth": "error", "detail": "Missing OAuth code or state."},
        )

    try:
        state_claims = verify_state(state_raw)
        server_id = uuid.UUID(str(state_claims["sub"]))
        org_id = uuid.UUID(str(state_claims["org"]))
        issuer = str(state_claims["asiss"])
        code_verifier = str(state_claims["cv"])
        resource = str(state_claims["res"])
        client_id = str(state_claims["cid"])
        client_secret = state_claims.get("csec")
        verify_redirect_issuer(received_iss, issuer)
    except (KeyError, ValueError, MCPOAuthError) as exc:
        return _redirect_with(
            request,
            {"mcp_oauth": "error", "detail": f"Invalid OAuth callback: {exc}"},
        )

    server = await MCPServerRepo.get_by_id(db, org_id, server_id)
    if server is None:
        return _redirect_with(
            request,
            {"mcp_oauth": "error", "detail": "MCP server no longer exists."},
        )

    try:
        metadata = await fetch_authz_server_metadata(issuer)
        token = await exchange_code(
            metadata,
            code=code,
            code_verifier=code_verifier,
            redirect_uri=_oauth_redirect_uri(request),
            resource=resource,
            client_registration=ClientRegistration(
                client_id=client_id,
                client_secret=(
                    str(client_secret)
                    if isinstance(client_secret, str) and client_secret
                    else None
                ),
            ),
        )
        await MCPServerOAuthTokenRepo.upsert(
            db,
            org_id,
            mcp_server_id=server_id,
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=_expires_at(token.expires_in),
            scopes=token.scope,
            issuer=issuer,
            token_type=token.token_type,
            client_id=client_id,
            client_secret=(
                str(client_secret)
                if isinstance(client_secret, str) and client_secret
                else None
            ),
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - provider failures vary widely
        await db.rollback()
        return _redirect_with(
            request,
            {"mcp_oauth": "error", "detail": f"Code exchange failed: {exc}"},
        )

    return _redirect_with(
        request,
        {
            "mcp_oauth": "ok",
            "server_id": str(server_id),
            "detail": f"OAuth connected for MCP server {server.name}.",
        },
    )


@router.get(
    "",
    response_model=MCPServerListResponse,
    summary="List saved MCP servers",
)
async def list_mcp_servers(
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    items = await MCPServerRepo.list_all(db, org_id)
    token_map = await MCPServerOAuthTokenRepo.map_by_server_id(db, org_id)
    reveal = request_role(user) == "admin"
    return MCPServerListResponse(
        items=[
            _to_response(item, token_map.get(item.id), reveal=reveal) for item in items
        ],
        total=len(items),
    )


@router.get(
    "/status",
    response_model=MCPServerStatusListResponse,
    summary="List runtime connection status for saved MCP servers",
)
async def list_mcp_server_statuses(
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    items = await MCPServerRepo.list_all(db, org_id)
    # A connection error can echo the URL or a credential: admins only.
    reveal = request_role(user) == "admin"
    return MCPServerStatusListResponse(
        items=[
            MCPServerStatusResponse(
                server_id=item.id,
                status=_status_from_server(item),
                last_successful_call_at=item.last_successful_call_at,
                last_error=item.last_error if reveal else None,
            )
            for item in items
        ],
        total=len(items),
    )


@router.post(
    "",
    response_model=MCPServerResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a saved MCP server",
)
async def create_mcp_server(
    request: Request,
    body: MCPServerUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    token = _resolve_token(body)
    env_vars = _resolve_env(body)
    try:
        _to_runtime_config(body, token=token, env=env_vars)
        server = await MCPServerRepo.create(
            db,
            org_id,
            name=body.name,
            transport=body.transport,
            command=body.command,
            args=body.args,
            url=body.url,
            token=token,
            env_vars=env_vars,
            is_active=body.is_active,
        )
        await db.commit()
        await db.refresh(server)
        await _maybe_sync_mcp_json(request, org_id)
        return _to_response(server)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="MCP server name already exists",
        ) from exc


@router.put(
    "/{server_id}",
    response_model=MCPServerResponse,
    summary="Update a saved MCP server",
)
async def update_mcp_server(
    request: Request,
    server_id: uuid.UUID,
    body: MCPServerUpsert,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    existing = await MCPServerRepo.get_by_id(db, org_id, server_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found",
        )

    token = _resolve_token(body, existing)
    env_vars = _resolve_env(body, existing)
    try:
        _to_runtime_config(body, token=token, env=env_vars)
        updated = await MCPServerRepo.update(
            db,
            org_id,
            server_id,
            name=body.name,
            transport=body.transport,
            command=body.command,
            args=body.args,
            url=body.url,
            token=token,
            env_vars=env_vars,
            is_active=body.is_active,
        )
        await db.commit()
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="MCP server not found",
            )
        await db.refresh(updated)
        await _maybe_sync_mcp_json(request, org_id)
        return _to_response(updated)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="MCP server name already exists",
        ) from exc


@router.delete(
    "/{server_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a saved MCP server",
)
async def delete_mcp_server(
    request: Request,
    server_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    deleted = await MCPServerRepo.delete(db, org_id, server_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found",
        )
    await db.commit()
    await _maybe_sync_mcp_json(request, org_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{server_id}/test",
    response_model=MCPServerTestResponse,
    summary="Test live connectivity to a saved MCP server",
)
async def test_mcp_server(
    server_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    server = await MCPServerRepo.get_by_id(db, org_id, server_id)
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found",
        )

    try:
        runtime_config = MCPServerConfig(
            name=server.name,
            transport=server.transport,
            command=server.command,
            args=server.args,
            env=server.env_vars,
            url=server.url,
            token=server.token,
            inherit_env=server.inherit_env,
        )
        async with connect(runtime_config) as session:
            tools = await list_tools(session)
        tool_names = [tool.name for tool in tools]
        await MCPServerRepo.mark_connection_success(db, org_id, server_id)
        await db.commit()
        return MCPServerTestResponse(
            success=True,
            detail="Connection successful",
            tool_count=len(tool_names),
            tool_names=tool_names,
        )
    except Exception as exc:
        await MCPServerRepo.mark_connection_failure(
            db,
            org_id,
            server_id,
            error=str(exc),
        )
        await db.commit()
        return MCPServerTestResponse(
            success=False,
            detail=str(exc),
        )
