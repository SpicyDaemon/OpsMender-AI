"""TOTP MFA enrollment, verification, recovery, and organization policy."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from jose import JWTError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.auth import (
    create_access_token,
    decode_access_token,
    get_current_org,
    issued_before_password_change,
    reject_api_tokens,
    require_role,
)
from backend.api.deps import get_db
from backend.api.schemas import (
    MFAConfirmRequest,
    MFAConfirmResponse,
    MFADisableRequest,
    MFASetupResponse,
    MFAStatusResponse,
    MFAVerifyRequest,
    OrganizationMFASettingsResponse,
    OrganizationMFASettingsUpdate,
    TokenResponse,
)
from backend.auth.mfa import (
    find_recovery_code,
    generate_recovery_codes,
    hash_recovery_code,
    matching_totp_counter,
    new_totp_secret,
    provisioning_uri,
    qr_data_url,
)
from backend.auth.secrets import decrypt_secret, encrypt_secret
from backend.auth.signin_throttle import sign_in_attempt
from backend.db.models import User, UserMFA
from backend.db.repos import OrganizationRepo, UserMFARepo, UserRepo

router = APIRouter(tags=["mfa"])
logger = logging.getLogger(__name__)

UNREADABLE_SECRET = (
    "Your authenticator secret cannot be read with this server's secret key, "
    "so authenticator codes cannot be checked. Use a recovery code, or "
    "contact an administrator."
)


def _totp_secret(row: UserMFA) -> str | None:
    """The stored TOTP secret, or ``None`` when this server's key cannot
    open it; the log names the cause and the way out, never the value."""
    try:
        return decrypt_secret(row.totp_secret_encrypted)
    except ValueError:
        logger.warning(
            "The MFA secret of user %s cannot be opened with the secret key "
            "in force (the key changed, or another server stored it). "
            "Run opsmender doctor to list the stored secrets the key cannot "
            "open, and opsmender rotate-secrets --old-key-env NAME to move "
            "them to the key in force.",
            row.user_id,
        )
        return None


async def _verify_factor(
    db: AsyncSession,
    row: UserMFA,
    *,
    totp_code: str | None,
    recovery_code: str | None,
) -> bool:
    if bool(totp_code) == bool(recovery_code):
        return False

    if totp_code:
        secret = _totp_secret(row)
        if secret is None:
            # No code is checked, so this is neither a used factor nor a
            # wrong code: 503, which the sign-in throttle does not count.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=UNREADABLE_SECRET,
            )
        counter = matching_totp_counter(secret, totp_code)
        if counter is None or row.last_used_code == f"totp:{counter}":
            return False
        await UserMFARepo.record_totp_use(db, row, counter)
        return True

    index = find_recovery_code(recovery_code or "", list(row.recovery_codes or []))
    if index is None:
        return False
    await UserMFARepo.consume_recovery_code(db, row, index)
    return True


@router.get("/auth/mfa/status", response_model=MFAStatusResponse)
async def mfa_status(
    user: User = Depends(reject_api_tokens),
    org_id: uuid.UUID = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    row = await UserMFARepo.get(db, user.id)
    org = await OrganizationRepo.get_by_id(db, org_id)
    return MFAStatusResponse(
        enabled=bool(row and row.enabled_at),
        required=bool(org and org.mfa_required and user.auth_source == "local"),
        recovery_codes_remaining=len(row.recovery_codes or []) if row else 0,
    )


def _local_accounts_only(user: User) -> None:
    """An SSO account follows its identity provider's MFA, and no sign-in
    of its asks for OpsMender's."""
    if user.auth_source != "local":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MFA enrollment is available for local accounts only.",
        )


@router.post("/auth/mfa/setup", response_model=MFASetupResponse)
async def setup_mfa(
    user: User = Depends(reject_api_tokens),
    _org_id: uuid.UUID = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    _local_accounts_only(user)
    existing = await UserMFARepo.get(db, user.id)
    if existing is not None and existing.enabled_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="MFA is already enabled.",
        )

    secret = new_totp_secret()
    uri = provisioning_uri(secret, email=user.email)
    await UserMFARepo.upsert_pending(
        db,
        user.id,
        totp_secret_encrypted=encrypt_secret(secret),
    )
    await db.commit()
    return MFASetupResponse(
        secret=secret,
        otpauth_url=uri,
        qr_data_url=qr_data_url(uri),
    )


@router.post("/auth/mfa/confirm", response_model=MFAConfirmResponse)
async def confirm_mfa(
    body: MFAConfirmRequest,
    user: User = Depends(reject_api_tokens),
    _org_id: uuid.UUID = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    _local_accounts_only(user)
    # Locked, as an SSO link reads it: a link that removed this setup
    # first leaves no row here (409), never a confirm of a removed row.
    row = await UserMFARepo.get(db, user.id, for_update=True)
    if row is None or row.enabled_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Start MFA setup before confirming.",
        )
    secret = _totp_secret(row)
    if secret is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The pending MFA setup cannot be read with this server's "
                "secret key. Start MFA setup again."
            ),
        )
    if matching_totp_counter(secret, body.totp_code) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid authenticator code.",
        )

    plaintext = generate_recovery_codes()
    await UserMFARepo.enable(
        db,
        row,
        recovery_codes=[hash_recovery_code(code) for code in plaintext],
    )
    await db.commit()
    return MFAConfirmResponse(recovery_codes=plaintext)


@router.post("/auth/mfa/verify", response_model=TokenResponse)
async def verify_mfa(
    body: MFAVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    try:
        payload = decode_access_token(body.mfa_token)
        if payload.get("token_type") != "mfa":
            raise ValueError("wrong token type")
        user_id: uuid.UUID | None = uuid.UUID(payload["sub"])
    except (JWTError, KeyError, TypeError, ValueError):
        payload = {}
        user_id = None

    # Wrong codes count per user and per address (KI-014).
    async with sign_in_attempt(
        request,
        endpoint="mfa_verify",
        account=None if user_id is None else f"user:{user_id}",
        failures=(401,),
    ):
        if user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired MFA challenge.",
            )
        user = await UserRepo.get_by_id(db, user_id)
        row = await UserMFARepo.get(db, user_id)
        if (
            user is None
            or not user.is_active
            or user.deleted_at is not None
            # A challenge started before a password change is stale (S-109).
            or issued_before_password_change(payload.get("iat"), user)
            or row is None
            or row.enabled_at is None
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired MFA challenge.",
            )
        if not await _verify_factor(
            db,
            row,
            totp_code=body.totp_code,
            recovery_code=body.recovery_code,
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authenticator or recovery code.",
            )

    await db.commit()
    return TokenResponse(access_token=create_access_token(user.id, user.role))


@router.delete("/auth/mfa", status_code=status.HTTP_204_NO_CONTENT)
async def disable_mfa(
    body: MFADisableRequest,
    user: User = Depends(reject_api_tokens),
    _org_id: uuid.UUID = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    row = await UserMFARepo.get(db, user.id)
    if row is None or row.enabled_at is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MFA is not enabled.",
        )
    if not await _verify_factor(
        db,
        row,
        totp_code=body.totp_code,
        recovery_code=body.recovery_code,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid authenticator or recovery code.",
        )
    await UserMFARepo.delete(db, row)
    await db.commit()


@router.patch(
    "/admin/org/settings",
    response_model=OrganizationMFASettingsResponse,
)
async def update_org_mfa_settings(
    body: OrganizationMFASettingsUpdate,
    org_id: uuid.UUID = Depends(get_current_org),
    _admin: User = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
):
    org = await OrganizationRepo.update(
        db,
        org_id,
        mfa_required=body.mfa_required,
    )
    if org is None:
        raise HTTPException(status_code=404, detail="Organization not found.")
    await db.commit()
    return OrganizationMFASettingsResponse(
        org_id=org.id,
        mfa_required=org.mfa_required,
    )
