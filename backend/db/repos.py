"""Async repository layer for all DB models.

Each repository wraps common CRUD operations for a single model using
an async SQLAlchemy session.  All methods accept a session and return
model instances or lists - the caller controls the transaction boundary.

Usage::

    async with session_factory() as session:
        user = await UserRepo.create(session, username="ops", ...)
        await session.commit()
"""

from __future__ import annotations
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from sqlalchemy import (
    DateTime,
    String,
    and_,
    case,
    cast,
    delete,
    func,
    literal,
    null,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.ext.asyncio import AsyncSession
from backend.db.models import (
    ApiToken,
    ApprovalRequest,
    AuditEntry,
    BotActionAudit,
    BotConnector,
    BotUserLink,
    EscalationChain,
    EscalationStep,
    Incident,
    IncidentAssignment,
    IncidentChainState,
    IncidentComment,
    IncidentIntegrationLink,
    InAppNotification,
    NotificationEscalation,
    IncidentNotificationReceipt,
    IncidentTrackPost,
    IncidentMemory,
    IncidentMemoryRecallLog,
    IncidentPage,
    IncidentResponder,
    IncidentResponderRequest,
    ServiceEscalationChain,
    PriorityLLMOverrideLog,
    PriorityRule,
    RetentionConfig,
    Roster,
    RosterMember,
    RosterOverride,
    Service,
    ServiceRoster,
    Team,
    TeamMember,
    TicketSyncState,
    IngestLog,
    IngestToken,
    IntegrationConnector,
    MCPServer,
    MCPServerOAuthToken,
    ModelConfig,
    NativeActionInvocation,
    OrgEmailSettings,
    OrgVoiceSettings,
    RuntimeConfig,
    Session,
    SessionMessage,
    Skill,
    User,
    UserMFA,
    UserNotificationPref,
    ReportSchedule,
    WorkflowProfile,
    SLATarget,
    UptimeSample,
    UptimeSample1h,
    UptimeSample5m,
    SLO,
    MaintenanceWindow,
    Organization,
    OrganizationDomain,
    OrgInvite,
    OrgSAMLConfig,
    OrgSSOConfig,
    PasswordResetToken,
    UserOrganization,
)

# Sentinel distinguishing "argument omitted" from "explicitly set to None" so
# nullable fields can be cleared through keyword-only patch helpers.
_UNSET = object()


class UserRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        username: str | None,
        email: str,
        password_hash: str,
        auth_source: str = "local",
        role: str = "viewer",
        primary_org_id: uuid.UUID | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> User:
        user = User(
            username=username,
            email=email,
            password_hash=password_hash,
            auth_source=auth_source,
            role=role,
            primary_org_id=primary_org_id,
            first_name=first_name,
            last_name=last_name,
        )
        db.add(user)
        await db.flush()
        return user

    @staticmethod
    async def set_primary_org(
        db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID
    ) -> None:
        """Update a user's primary organization context."""
        stmt = update(User).where(User.id == user_id).values(primary_org_id=org_id)
        await db.execute(stmt)
        await db.flush()

    @staticmethod
    async def add_to_organization(
        db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID, role: str = "viewer"
    ) -> None:
        """Link a user to an organization."""
        link = UserOrganization(user_id=user_id, org_id=org_id, role=role)
        db.add(link)
        await db.flush()

    @staticmethod
    async def list_by_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[dict[str, Any]]:
        """List all users in an organization with their local roles."""
        from sqlalchemy import join

        stmt = (
            select(
                User.id.label("user_id"),
                User.username,
                User.email,
                UserOrganization.role,
                UserOrganization.joined_at,
            )
            .select_from(
                join(User, UserOrganization, User.id == UserOrganization.user_id)
            )
            .where(UserOrganization.org_id == org_id)
            .order_by(UserOrganization.joined_at)
        )
        result = await db.execute(stmt)
        return result.mappings().all()

    @staticmethod
    async def list_organizations(
        db: AsyncSession, user_id: uuid.UUID
    ) -> Sequence[dict[str, Any]]:
        """List all organizations a user belongs to with their per-org role."""
        from sqlalchemy import join

        stmt = (
            select(
                Organization.id,
                Organization.name,
                Organization.slug,
                Organization.branding,
                UserOrganization.role,
                UserOrganization.joined_at,
            )
            .select_from(
                join(
                    UserOrganization,
                    Organization,
                    UserOrganization.org_id == Organization.id,
                )
            )
            .where(UserOrganization.user_id == user_id)
            .order_by(UserOrganization.joined_at)
        )
        result = await db.execute(stmt)
        return result.mappings().all()

    @staticmethod
    async def is_member(
        db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID
    ) -> bool:
        stmt = select(UserOrganization).where(
            UserOrganization.user_id == user_id,
            UserOrganization.org_id == org_id,
        )
        result = await db.execute(stmt)
        return result.first() is not None

    @staticmethod
    async def remove_from_organization(
        db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID
    ) -> bool:
        """Remove a user's link to an organization."""
        from sqlalchemy import delete

        stmt = delete(UserOrganization).where(
            UserOrganization.user_id == user_id, UserOrganization.org_id == org_id
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0

    @staticmethod
    async def get_by_id(db: AsyncSession, user_id: uuid.UUID) -> User | None:
        return await db.get(User, user_id)

    @staticmethod
    async def get_by_username(db: AsyncSession, username: str) -> User | None:
        stmt = select(User).where(User.username == username)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_email(db: AsyncSession, email: str) -> User | None:
        stmt = select(User).where(User.email == email)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        *,
        limit: int = 100,
        offset: int = 0,
        include_deleted: bool = False,
        org_id: uuid.UUID | None = None,
    ) -> Sequence[User]:
        """Users, oldest first; only ``org_id``'s people when it is given: those
        whose primary workspace it is, or who are its members."""
        stmt = select(User).order_by(User.created_at).limit(limit).offset(offset)
        if not include_deleted:
            stmt = stmt.where(User.deleted_at.is_(None))
        if org_id is not None:
            stmt = stmt.where(
                or_(
                    User.primary_org_id == org_id,
                    User.id.in_(
                        select(UserOrganization.user_id).where(
                            UserOrganization.org_id == org_id
                        )
                    ),
                )
            )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def update_fields(
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        role: str | None = None,
        is_active: bool | None = None,
        auth_source: str | None = None,
        username: str | None = None,
        email: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        avatar_color: str | None = None,
        phone: str | None | object = _UNSET,
    ) -> User | None:
        """Admin or self patch - change role/active/profile fields. Only
        non-None arguments are applied.

        ``phone`` is the exception: it uses an ``_UNSET`` sentinel so an
        explicit ``None`` *clears* the stored number (the field is nullable and
        operators legitimately remove it), while omitting it leaves it intact."""

        values: dict[str, Any] = {}
        if role is not None:
            values["role"] = role
        if is_active is not None:
            values["is_active"] = is_active
        if auth_source is not None:
            values["auth_source"] = auth_source
        if username is not None:
            values["username"] = username
        if email is not None:
            values["email"] = email
        if first_name is not None:
            values["first_name"] = first_name
        if last_name is not None:
            values["last_name"] = last_name
        if avatar_color is not None:
            values["avatar_color"] = avatar_color
        if phone is not _UNSET:
            values["phone"] = phone
        if not values:
            return await db.get(User, user_id)
        stmt = update(User).where(User.id == user_id).values(**values)
        await db.execute(stmt)
        await db.flush()
        return await db.get(User, user_id)

    @staticmethod
    async def set_avatar(
        db: AsyncSession, user_id: uuid.UUID, image: bytes | None
    ) -> User | None:
        """Set (or clear when ``image`` is None) the user's uploaded avatar.

        ``image`` must already be the normalized PNG bytes. The updated-at
        timestamp is set on upload and cleared on removal."""

        user = await db.get(User, user_id)
        if user is None:
            return None
        user.avatar_image = image
        user.avatar_image_updated_at = (
            datetime.now(timezone.utc) if image is not None else None
        )
        await db.flush()
        return user

    @staticmethod
    async def count_roster_memberships(db: AsyncSession, user_id: uuid.UUID) -> int:
        """Sprint 56: gate for soft-delete. The user must be off every
        roster before deletion is allowed."""

        stmt = select(func.count(RosterMember.id)).where(
            RosterMember.user_id == user_id,
            RosterMember.removed_at.is_(None),
        )
        result = await db.execute(stmt)
        return int(result.scalar_one() or 0)

    @staticmethod
    async def soft_delete(db: AsyncSession, user_id: uuid.UUID) -> User | None:
        """Set ``deleted_at`` and scrub sensitive fields.

        Per owner direction (Session 135), the row is kept so past
        incidents continue to render the historical username. Email is
        replaced with a sentinel value to free the unique constraint
        for a future re-invite of the same address. Password hash is
        replaced with an empty string so the user cannot authenticate.
        """

        now = datetime.now(timezone.utc)
        scrubbed_email = f"deleted-{user_id}@deleted.opsmender.local"
        stmt = (
            update(User)
            .where(User.id == user_id)
            .values(
                deleted_at=now,
                is_active=False,
                email=scrubbed_email,
                password_hash="",
            )
        )
        await db.execute(stmt)
        await db.flush()
        return await db.get(User, user_id)


class ApiTokenRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        token_prefix: str,
        token_hash: str,
        role: str,
        created_by: uuid.UUID,
    ) -> ApiToken:
        token = ApiToken(
            org_id=org_id,
            name=name,
            token_prefix=token_prefix,
            token_hash=token_hash,
            role=role,
            created_by=created_by,
        )
        db.add(token)
        await db.flush()
        return token

    @staticmethod
    async def list_by_org(db: AsyncSession, org_id: uuid.UUID) -> Sequence[ApiToken]:
        stmt = (
            select(ApiToken)
            .where(ApiToken.org_id == org_id)
            .order_by(ApiToken.created_at.desc())
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID
    ) -> ApiToken | None:
        stmt = select(ApiToken).where(
            ApiToken.org_id == org_id,
            ApiToken.id == token_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def get_active_by_hash(db: AsyncSession, token_hash: str) -> ApiToken | None:
        stmt = select(ApiToken).where(
            ApiToken.token_hash == token_hash,
            ApiToken.revoked_at.is_(None),
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def revoke(db: AsyncSession, token: ApiToken) -> ApiToken:
        token.revoked_at = datetime.now(timezone.utc)
        await db.flush()
        return token

    @staticmethod
    async def revoke_for_creator(
        db: AsyncSession, user_id: uuid.UUID, *, at: datetime | None = None
    ) -> list[ApiToken]:
        """Revoke every live token ``user_id`` created and return them: a
        password change or reset ends them (O-09)."""
        stmt = (
            select(ApiToken)
            .where(ApiToken.created_by == user_id, ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at)
            .with_for_update()
        )
        tokens = list((await db.execute(stmt)).scalars().all())
        revoked_at = at or datetime.now(timezone.utc)
        for token in tokens:
            token.revoked_at = revoked_at
        await db.flush()
        return tokens


class UserMFARepo:
    @staticmethod
    async def get(
        db: AsyncSession, user_id: uuid.UUID, *, for_update: bool = False
    ) -> UserMFA | None:
        # Locked, the row is read again even if the session holds a copy.
        return await db.get(
            UserMFA, user_id, with_for_update=for_update, populate_existing=for_update
        )

    @staticmethod
    async def upsert_pending(
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        totp_secret_encrypted: str,
    ) -> UserMFA:
        row = await UserMFARepo.get(db, user_id)
        if row is None:
            row = UserMFA(
                user_id=user_id,
                totp_secret_encrypted=totp_secret_encrypted,
                recovery_codes=[],
            )
            db.add(row)
        else:
            row.totp_secret_encrypted = totp_secret_encrypted
            row.enabled_at = None
            row.recovery_codes = []
            row.last_used_code = None
            row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def enable(
        db: AsyncSession,
        row: UserMFA,
        *,
        recovery_codes: list[str],
    ) -> UserMFA:
        row.enabled_at = datetime.now(timezone.utc)
        row.recovery_codes = recovery_codes
        row.last_used_code = None
        row.updated_at = row.enabled_at
        await db.flush()
        return row

    @staticmethod
    async def record_totp_use(
        db: AsyncSession,
        row: UserMFA,
        counter: int,
    ) -> None:
        row.last_used_code = f"totp:{counter}"
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()

    @staticmethod
    async def consume_recovery_code(
        db: AsyncSession,
        row: UserMFA,
        code_index: int,
    ) -> None:
        remaining = list(row.recovery_codes or [])
        remaining.pop(code_index)
        row.recovery_codes = remaining
        row.last_used_code = "recovery"
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()

    @staticmethod
    async def delete(db: AsyncSession, row: UserMFA) -> None:
        await db.delete(row)
        await db.flush()

    @staticmethod
    async def delete_pending(db: AsyncSession, user_id: uuid.UUID) -> None:
        """Remove a setup never confirmed; a confirmed row stays."""
        await db.execute(
            delete(UserMFA).where(
                UserMFA.user_id == user_id, UserMFA.enabled_at.is_(None)
            )
        )


class PasswordResetTokenRepo:
    """Sprint 56: admin-minted one-time password reset tokens."""

    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        issued_by_user_id: uuid.UUID | None,
    ) -> PasswordResetToken:
        row = PasswordResetToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            issued_by_user_id=issued_by_user_id,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_hash(
        db: AsyncSession, token_hash: str
    ) -> PasswordResetToken | None:
        stmt = select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_hash
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def mark_used(db: AsyncSession, token_id: uuid.UUID) -> None:
        stmt = (
            update(PasswordResetToken)
            .where(PasswordResetToken.id == token_id)
            .values(used_at=datetime.now(timezone.utc))
        )
        await db.execute(stmt)
        await db.flush()


class OrgInviteRepo:
    """Sprint 56: admin-minted invites to join an organization."""

    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        email: str,
        role: str,
        token_hash: str,
        expires_at: datetime,
        invited_by_user_id: uuid.UUID | None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> OrgInvite:
        row = OrgInvite(
            org_id=org_id,
            email=email.lower().strip(),
            role=role,
            first_name=first_name,
            last_name=last_name,
            token_hash=token_hash,
            expires_at=expires_at,
            invited_by_user_id=invited_by_user_id,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_hash(db: AsyncSession, token_hash: str) -> OrgInvite | None:
        stmt = select(OrgInvite).where(OrgInvite.token_hash == token_hash)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_id(db: AsyncSession, invite_id: uuid.UUID) -> OrgInvite | None:
        return await db.get(OrgInvite, invite_id)

    @staticmethod
    async def list_for_org(db: AsyncSession, org_id: uuid.UUID) -> Sequence[OrgInvite]:
        stmt = (
            select(OrgInvite)
            .where(OrgInvite.org_id == org_id)
            .order_by(OrgInvite.created_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def mark_accepted(
        db: AsyncSession,
        invite_id: uuid.UUID,
        *,
        accepted_by_user_id: uuid.UUID,
    ) -> None:
        stmt = (
            update(OrgInvite)
            .where(OrgInvite.id == invite_id)
            .values(
                accepted_at=datetime.now(timezone.utc),
                accepted_by_user_id=accepted_by_user_id,
            )
        )
        await db.execute(stmt)
        await db.flush()

    @staticmethod
    async def mark_revoked(db: AsyncSession, invite_id: uuid.UUID) -> None:
        stmt = (
            update(OrgInvite)
            .where(OrgInvite.id == invite_id)
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await db.execute(stmt)
        await db.flush()


async def take_turns(db: AsyncSession, key: str) -> None:
    """On PostgreSQL, wait for any other transaction holding ``key`` and hold
    it until this one ends, so work on the same thing runs one at a time.
    On SQLite this does nothing: a single writer still lets two requests read
    before either writes, so alert intake takes its own turn in the process
    instead (``SqliteIntakeTurn``, O-20)."""
    if db.get_bind().dialect.name != "postgresql":
        return
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
    )


class IncidentRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        title: str,
        description: str,
        severity: str | None = None,
        priority: str | None = None,
        response_mode: str | None = None,
        service_id: uuid.UUID | None = None,
        ingestion_model_config_id: uuid.UUID | None = None,
        external_id: str | None = None,
        external_source: str | None = None,
    ) -> Incident:
        incident = Incident(
            org_id=org_id,
            title=title,
            description=description,
            severity=severity,
            priority=priority,
            response_mode=response_mode,
            service_id=service_id,
            ingestion_model_config_id=ingestion_model_config_id,
            external_id=external_id,
            external_source=external_source,
        )
        db.add(incident)
        await db.flush()
        return incident

    @staticmethod
    async def get_by_id(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Incident | None:
        stmt = (
            select(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.id == incident_id, Incident.org_id == org_id)
        )
        if for_update:
            # FOR NO KEY UPDATE on PostgreSQL: serializes every path that
            # changes the incident (two Takes wait on each other) without
            # blocking a step's page record, whose foreign key holds the row
            # in KEY SHARE while it is sent.
            stmt = stmt.with_for_update(key_share=True).execution_options(
                populate_existing=True
            )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def list_priority_status(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, tuple[str | None, str]]:
        """``{id: (priority, status)}`` for these incidents, in one query."""
        if not incident_ids:
            return {}
        rows = await db.execute(
            select(Incident.id, Incident.priority, Incident.status).where(
                Incident.org_id == org_id, Incident.id.in_(list(incident_ids))
            )
        )
        return {row.id: (row.priority, row.status) for row in rows}

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        status: "str | Sequence[str] | None" = None,
        severity: "str | Sequence[str] | None" = None,
        service_id: uuid.UUID | None = None,
        team_id: "uuid.UUID | Sequence[uuid.UUID] | None" = None,
        source: "str | Sequence[str] | None" = None,
        updated_from: datetime | None = None,
        updated_to: datetime | None = None,
        query: str | None = None,
        exclude_statuses: "Sequence[str] | None" = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[Incident]:
        stmt = IncidentRepo._filtered_select(
            org_id,
            status=status,
            severity=severity,
            service_id=service_id,
            team_id=team_id,
            source=source,
            updated_from=updated_from,
            updated_to=updated_to,
            query=query,
            exclude_statuses=exclude_statuses,
        ).order_by(Incident.updated_at.desc(), Incident.created_at.desc())
        stmt = stmt.limit(limit).offset(offset)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    def _filtered_select(
        org_id: uuid.UUID,
        *,
        status: "str | Sequence[str] | None" = None,
        severity: "str | Sequence[str] | None" = None,
        service_id: uuid.UUID | None = None,
        team_id: "uuid.UUID | Sequence[uuid.UUID] | None" = None,
        source: "str | Sequence[str] | None" = None,
        updated_from: datetime | None = None,
        updated_to: datetime | None = None,
        query: str | None = None,
        exclude_statuses: "Sequence[str] | None" = None,
    ):
        # Each categorical filter accepts a scalar (backward compatible) or a
        # list - a list is an OR match (IN). An empty list means "no filter".
        def _as_list(value):
            if value is None:
                return []
            if isinstance(value, (list, tuple, set)):
                return [v for v in value if v is not None]
            return [value]

        statuses = _as_list(status)
        severities = _as_list(severity)
        team_ids = _as_list(team_id)
        sources = {str(s) for s in _as_list(source)}

        stmt = select(Incident).where(Incident.org_id == org_id)
        # Exclude statuses (e.g. "merged") unless explicitly requested via the
        # status filter - merged incidents are folded away by default.
        excluded = [s for s in (exclude_statuses or []) if s not in statuses]
        if excluded:
            stmt = stmt.where(Incident.status.not_in(excluded))
        if team_ids:
            # A reassigned incident belongs to the team it was handed to.
            stmt = stmt.outerjoin(
                Service,
                and_(Service.id == Incident.service_id, Service.org_id == org_id),
            ).where(
                or_(
                    Incident.team_id.in_(team_ids),
                    and_(Incident.team_id.is_(None), Service.team_id.in_(team_ids)),
                )
            )
        if statuses:
            stmt = stmt.where(Incident.status.in_(statuses))
        if severities:
            stmt = stmt.where(Incident.severity.in_(severities))
        if service_id is not None:
            stmt = stmt.where(Incident.service_id == service_id)
        # source: manual = no external source; ingested = has external source.
        # Selecting both (or neither) applies no source filter.
        if "manual" in sources and "ingested" not in sources:
            stmt = stmt.where(Incident.external_source.is_(None))
        elif "ingested" in sources and "manual" not in sources:
            stmt = stmt.where(Incident.external_source.is_not(None))
        if updated_from is not None:
            stmt = stmt.where(Incident.updated_at >= updated_from)
        if updated_to is not None:
            stmt = stmt.where(Incident.updated_at <= updated_to)
        if query:
            pattern = f"%{query.strip()}%"
            stmt = stmt.where(
                or_(
                    Incident.title.ilike(pattern),
                    Incident.description.ilike(pattern),
                    Incident.external_source.ilike(pattern),
                    Incident.external_id.ilike(pattern),
                )
            )
        return stmt

    @staticmethod
    async def count_by_status_and_severity(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID | None = None,
        team_id: "uuid.UUID | Sequence[uuid.UUID] | None" = None,
        source: "str | Sequence[str] | None" = None,
        updated_from: datetime | None = None,
        updated_to: datetime | None = None,
        query: str | None = None,
        exclude_statuses: "Sequence[str] | None" = None,
    ) -> dict[str, dict[str, int]]:
        """``{status: {severity: count}}`` of the incidents ``list_all``
        holds for these filters without a status or severity filter, in one
        grouped COUNT. An incident without a severity is under ``"none"``."""
        stmt = (
            IncidentRepo._filtered_select(
                org_id,
                service_id=service_id,
                team_id=team_id,
                source=source,
                updated_from=updated_from,
                updated_to=updated_to,
                query=query,
                exclude_statuses=exclude_statuses,
            )
            .with_only_columns(Incident.status, Incident.severity, func.count())
            .group_by(Incident.status, Incident.severity)
        )
        counts: dict[str, dict[str, int]] = {}
        for status, severity, count in (await db.execute(stmt)).all():
            by_severity = counts.setdefault(status, {})
            key = severity or "none"
            by_severity[key] = by_severity.get(key, 0) + int(count)
        return counts

    @staticmethod
    async def update_fields(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        status: str | None = None,
        severity: str | None = None,
        service_id: uuid.UUID | None = None,
        service_id_set: bool = False,
    ) -> Incident | None:
        values: dict[str, Any] = {}
        if status is not None:
            values["status"] = status
            values["resolved_at"] = (
                case(
                    (Incident.status != "resolved", datetime.now(timezone.utc)),
                    else_=Incident.resolved_at,
                )
                if status == "resolved"
                else None
            )
        if severity is not None:
            values["severity"] = severity
        if service_id_set:
            values["service_id"] = service_id
        if not values:
            return await IncidentRepo.get_by_id(db, org_id, incident_id)
        if status == "resolved":
            # Lock the chain row before the incident row: every chain
            # transition takes the same order, so they serialize cleanly.
            await IncidentChainStateRepo.get_for_incident(
                db, org_id, incident_id, for_update=True
            )
        values["updated_at"] = datetime.now(timezone.utc)
        stmt = (
            update(Incident)
            .where(Incident.org_id == org_id, Incident.id == incident_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        if status == "resolved":
            await IncidentRepo._stop_paging(db, org_id, incident_id)
        await db.flush()
        return await IncidentRepo.get_by_id(db, org_id, incident_id)

    @staticmethod
    async def _stop_paging(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> None:
        """Closing an incident ends all paging for it: the Escalation Chain
        (running, snoozed, or acknowledged), any staged notifications and any
        pending requests for people to join as responders.

        This is the single chokepoint every resolve and merge path goes
        through, so no close can leave a chain paging behind it.
        """
        from backend.paging import notification_escalation as _ne

        await IncidentChainStateRepo.cancel_live(db, org_id, incident_id)
        await _ne.stop_escalation(
            db, org_id, incident_id=incident_id, status="resolved"
        )
        await IncidentResponderRequestRepo.cancel_pending_for_incident(
            db, org_id, incident_id
        )

    @staticmethod
    async def update_status(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID, status: str
    ) -> None:
        if status == "resolved":
            await IncidentChainStateRepo.get_for_incident(
                db, org_id, incident_id, for_update=True
            )
        stmt = (
            update(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.id == incident_id)
            .values(
                status=status,
                updated_at=datetime.now(timezone.utc),
                resolved_at=(
                    case(
                        (Incident.status != "resolved", datetime.now(timezone.utc)),
                        else_=Incident.resolved_at,
                    )
                    if status == "resolved"
                    else None
                ),
            )
        )
        await db.execute(stmt)
        # Resolving stops the chain and staged notifications (single
        # chokepoint for every resolve path).
        if status == "resolved":
            await IncidentRepo._stop_paging(db, org_id, incident_id)

    @staticmethod
    async def combine_into(
        db: AsyncSession,
        org_id: uuid.UUID,
        secondary_id: uuid.UUID,
        *,
        primary_id: uuid.UUID,
    ) -> None:
        """Fold *secondary_id* into *primary_id*: status→``merged`` + pointer.

        The row is kept (never deleted) so the audit trail and external
        fingerprint survive. Also stops the Escalation Chain and any staged
        notification escalation, the same as resolve.
        """
        await IncidentChainStateRepo.get_for_incident(
            db, org_id, secondary_id, for_update=True
        )
        stmt = (
            update(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.id == secondary_id)
            .values(
                status="merged",
                merged_into_incident_id=primary_id,
                updated_at=datetime.now(timezone.utc),
            )
        )
        await db.execute(stmt)
        await IncidentRepo._stop_paging(db, org_id, secondary_id)

    @staticmethod
    async def list_merged_into(
        db: AsyncSession, org_id: uuid.UUID, primary_id: uuid.UUID
    ) -> Sequence[Incident]:
        """Secondaries folded into *primary_id* (for the combined-from panel)."""
        stmt = (
            select(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.merged_into_incident_id == primary_id)
            .order_by(Incident.created_at)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def set_postmortem(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        postmortem_md: str | None,
    ) -> None:
        """Set or clear the postmortem markdown for an incident.

        Sprint 61 Step 4. Passing ``None`` (or an empty/whitespace string)
        clears the postmortem and its timestamp.
        """
        cleaned = postmortem_md.strip() if postmortem_md is not None else None
        now = datetime.now(timezone.utc) if cleaned else None
        stmt = (
            update(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.id == incident_id)
            .values(
                postmortem_md=cleaned or None,
                postmortem_updated_at=now,
            )
        )
        await db.execute(stmt)

    @staticmethod
    async def get_by_external_fingerprint(
        db: AsyncSession, org_id: uuid.UUID, *, external_source: str, external_id: str
    ) -> Incident | None:
        """Look up an incident by its external fingerprint for dedup.

        When the matched incident was folded into a primary via ``combine``
        (status ``merged``, ``merged_into_incident_id`` set), the merge chain
        is followed so a re-firing alert acts on the surviving primary instead
        of the merged-away secondary. Cyclic/broken pointers fall back to the
        last reachable incident.
        """
        stmt = (
            select(Incident)
            .where(Incident.org_id == org_id)
            .where(
                Incident.external_source == external_source,
                Incident.external_id == external_id,
            )
            .order_by(Incident.created_at.desc())
            .limit(1)
        )
        incident = (await db.execute(stmt)).scalar_one_or_none()
        if incident is None:
            return None
        seen: set[uuid.UUID] = set()
        while incident.merged_into_incident_id is not None and incident.id not in seen:
            seen.add(incident.id)
            primary = await IncidentRepo.get_by_id(
                db, org_id, incident.merged_into_incident_id
            )
            if primary is None:
                break
            incident = primary
        return incident

    @staticmethod
    async def list_merged_tree(
        db: AsyncSession,
        org_id: uuid.UUID,
        primary_ids: Sequence[uuid.UUID],
        *,
        for_update: bool = False,
    ) -> list[Incident]:
        """Incidents combined into any of ``primary_ids``, directly or through
        another merged incident, excluding the primaries themselves."""
        found: dict[uuid.UUID, Incident] = {}
        frontier = set(primary_ids)
        seen = set(primary_ids)
        while frontier:
            stmt = select(Incident).where(
                Incident.org_id == org_id,
                Incident.merged_into_incident_id.in_(frontier),
            )
            if for_update:
                stmt = stmt.with_for_update()
            rows = (await db.execute(stmt)).scalars().all()
            frontier = {row.id for row in rows} - seen
            seen |= frontier
            for row in rows:
                if row.id in frontier:
                    found[row.id] = row
        return sorted(found.values(), key=lambda row: (row.created_at, str(row.id)))

    @staticmethod
    async def list_by_target(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[Incident]:
        """List incidents linked to an SLA target."""
        stmt = (
            select(Incident)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.org_id == org_id)
            .where(Incident.target_id == target_id)
            .order_by(Incident.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def delete_permanently(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
    ) -> bool:
        """Delete an incident and its operational history in one transaction.

        Independent audit/source records are retained with incident/session
        references cleared. The caller owns commit/rollback.
        """
        incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
        if incident is None:
            return False

        session_ids = list(
            (
                await db.execute(
                    select(Session.id).where(
                        Session.org_id == org_id,
                        Session.incident_id == incident_id,
                    )
                )
            ).scalars()
        )

        await db.execute(
            update(IngestLog)
            .where(IngestLog.org_id == org_id, IngestLog.incident_id == incident_id)
            .values(incident_id=None)
        )
        await db.execute(
            update(BotActionAudit)
            .where(
                BotActionAudit.org_id == org_id,
                BotActionAudit.incident_id == incident_id,
            )
            .values(incident_id=None)
        )
        await db.execute(
            update(IncidentMemory)
            .where(
                IncidentMemory.org_id == org_id,
                IncidentMemory.source_incident_id == incident_id,
            )
            .values(source_incident_id=None)
        )

        if session_ids:
            await db.execute(
                update(BotActionAudit)
                .where(
                    BotActionAudit.org_id == org_id,
                    BotActionAudit.session_id.in_(session_ids),
                )
                .values(session_id=None)
            )
            await db.execute(
                delete(IncidentMemoryRecallLog).where(
                    IncidentMemoryRecallLog.session_id.in_(session_ids)
                )
            )
            await db.execute(
                delete(SessionMessage).where(
                    SessionMessage.org_id == org_id,
                    SessionMessage.session_id.in_(session_ids),
                )
            )
            await db.execute(
                delete(ApprovalRequest).where(
                    ApprovalRequest.org_id == org_id,
                    ApprovalRequest.session_id.in_(session_ids),
                )
            )
            # Activity outlives the incident: keep each session's entries,
            # detached from the session row that is about to go (D-031).
            await db.execute(
                update(AuditEntry)
                .where(
                    AuditEntry.org_id == org_id,
                    AuditEntry.session_id.in_(session_ids),
                )
                .values(session_id=None)
            )

        for model in (
            IncidentNotificationReceipt,
            NativeActionInvocation,
            PriorityLLMOverrideLog,
            IncidentComment,
            IncidentAssignment,
            IncidentPage,
            IncidentChainState,
            NotificationEscalation,
        ):
            await db.execute(
                delete(model).where(
                    model.org_id == org_id,
                    model.incident_id == incident_id,
                )
            )

        if session_ids:
            await db.execute(
                delete(Session).where(
                    Session.org_id == org_id,
                    Session.id.in_(session_ids),
                )
            )
        await db.execute(
            delete(Incident).where(
                Incident.org_id == org_id,
                Incident.id == incident_id,
            )
        )
        await db.flush()
        return True


class SessionRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        tier: int,
        incident_id: uuid.UUID | None = None,
        workflow_profile_id: uuid.UUID | None = None,
        model_config_id: uuid.UUID | None = None,
        requested_model_config_id: uuid.UUID | None = None,
        model_provider: str | None = None,
        model_id: str | None = None,
        status: str = "active",
        queued_at: datetime | None = None,
        queue_expires_at: datetime | None = None,
        queue_reason: str | None = None,
        force_started: bool = False,
        force_started_by: uuid.UUID | None = None,
        force_start_occupancy: int | None = None,
        force_start_cap: int | None = None,
        runner_id: uuid.UUID | None = None,
    ) -> Session:
        session = Session(
            org_id=org_id,
            tier=tier,
            incident_id=incident_id,
            workflow_profile_id=workflow_profile_id,
            model_config_id=model_config_id,
            requested_model_config_id=requested_model_config_id,
            model_provider=model_provider,
            model_id=model_id,
            status=status,
            queued_at=queued_at,
            queue_expires_at=queue_expires_at,
            queue_reason=queue_reason,
            force_started=force_started,
            force_started_by=force_started_by,
            force_start_occupancy=force_start_occupancy,
            force_start_cap=force_start_cap,
            runner_id=runner_id,
        )
        db.add(session)
        await db.flush()
        return session

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, session_id: uuid.UUID
    ) -> Session | None:
        return (
            await db.execute(
                select(Session)
                .where(Session.org_id == org_id)
                .where(Session.org_id == org_id)
                .where(Session.org_id == org_id)
                .where(Session.id == session_id, Session.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_id_global_for_update(
        db: AsyncSession, session_id: uuid.UUID
    ) -> Session | None:
        return (
            await db.execute(
                select(Session).where(Session.id == session_id).with_for_update()
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_by_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[Session]:
        stmt = (
            select(Session)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.incident_id == incident_id)
            .order_by(Session.started_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def get_nonterminal_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
    ) -> Session | None:
        return (
            await db.execute(
                select(Session)
                .where(
                    Session.org_id == org_id,
                    Session.incident_id == incident_id,
                    Session.status.in_(("queued", "active", "awaiting_approval")),
                )
                .order_by(Session.started_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_queued_for_drain(
        db: AsyncSession,
        org_id: uuid.UUID | None = None,
        *,
        limit: int = 100,
    ) -> Sequence[Session]:
        priority_order = case(
            (Incident.priority == "P0", 0),
            (Incident.priority == "P1", 1),
            (Incident.priority == "P2", 2),
            else_=3,
        )
        # Admin-ranked sessions drain first (lowest rank), then normal
        # priority→FIFO. NULLs sort last so unranked rows keep default order.
        ranked_first = case((Session.queue_rank.is_(None), 1), else_=0)
        stmt = (
            select(Session)
            .join(Incident, Incident.id == Session.incident_id)
            .where(Session.status == "queued")
            .order_by(
                ranked_first,
                Session.queue_rank,
                priority_order,
                Session.queued_at,
                Session.id,
            )
            .limit(limit)
        )
        if org_id is not None:
            stmt = stmt.where(Session.org_id == org_id)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def purge_queue(db: AsyncSession, org_id: uuid.UUID, *, reason: str) -> int:
        """Cancel every queued session in the org. Returns the count cancelled."""
        result = await db.execute(
            update(Session)
            .where(Session.org_id == org_id, Session.status == "queued")
            .values(
                status="cancelled",
                queue_reason=reason,
                ended_at=datetime.now(timezone.utc),
            )
        )
        return int(result.rowcount or 0)

    @staticmethod
    async def cancel_queued_session(
        db: AsyncSession, org_id: uuid.UUID, session_id: uuid.UUID, *, reason: str
    ) -> bool:
        """Cancel a single queued session (no-op unless it is queued)."""
        result = await db.execute(
            update(Session)
            .where(
                Session.org_id == org_id,
                Session.id == session_id,
                Session.status == "queued",
            )
            .values(
                status="cancelled",
                queue_reason=reason,
                ended_at=datetime.now(timezone.utc),
            )
        )
        return bool(result.rowcount)

    @staticmethod
    async def set_queue_rank(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID | None,
        *,
        rank: int | None,
    ) -> bool:
        """Set/clear the admin reorder rank on a queued session."""
        result = await db.execute(
            update(Session)
            .where(
                Session.org_id == org_id,
                Session.id == session_id,
                Session.status == "queued",
            )
            .values(queue_rank=rank)
        )
        return bool(result.rowcount)

    @staticmethod
    async def queue_rank_bounds(
        db: AsyncSession, org_id: uuid.UUID
    ) -> tuple[int | None, int | None]:
        """Return (min_rank, max_rank) over queued sessions for front/back moves."""
        row = (
            await db.execute(
                select(
                    func.min(Session.queue_rank), func.max(Session.queue_rank)
                ).where(Session.org_id == org_id, Session.status == "queued")
            )
        ).one()
        return row[0], row[1]

    @staticmethod
    async def admit_queued(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID | None,
        *,
        model_config_id: uuid.UUID,
        model_provider: str,
        model_id: str,
        started_at: datetime,
        runner_id: uuid.UUID | None = None,
    ) -> bool:
        result = await db.execute(
            update(Session)
            .where(
                Session.org_id == org_id,
                Session.id == session_id,
                Session.status == "queued",
            )
            .values(
                status="active",
                model_config_id=model_config_id,
                model_provider=model_provider,
                model_id=model_id,
                started_at=started_at,
                queue_reason=None,
                runner_id=runner_id,
            )
        )
        return bool(result.rowcount)

    @staticmethod
    async def cancel_queued_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        reason: str,
    ) -> Sequence[Session]:
        sessions = list(
            (
                await db.execute(
                    select(Session).where(
                        Session.org_id == org_id,
                        Session.incident_id == incident_id,
                        Session.status == "queued",
                    )
                )
            ).scalars()
        )
        if sessions:
            await db.execute(
                update(Session)
                .where(
                    Session.org_id == org_id,
                    Session.incident_id == incident_id,
                    Session.status == "queued",
                )
                .values(
                    status="cancelled",
                    summary=reason,
                    ended_at=datetime.now(timezone.utc),
                )
            )
        return sessions

    @staticmethod
    async def list_for_incidents(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[Session]]:
        """Sessions grouped by incident, newest-first within each incident.

        Used to surface AI-session state on the incidents list without an N+1
        per-incident lookup.
        """
        if not incident_ids:
            return {}
        stmt = (
            select(Session)
            .where(
                Session.org_id == org_id,
                Session.incident_id.in_(incident_ids),
            )
            .order_by(Session.started_at.desc())
        )
        grouped: dict[uuid.UUID, list[Session]] = {}
        for row in (await db.execute(stmt)).scalars().all():
            grouped.setdefault(row.incident_id, []).append(row)
        return grouped

    @staticmethod
    def _list_filter(org_id: uuid.UUID, status: str | None) -> list:
        """The sessions the list holds: the workspace's, of one status when
        one is given. Its rows and its count both read it."""
        conditions = [Session.org_id == org_id]
        if status is not None:
            conditions.append(Session.status == status)
        return conditions

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[Session]:
        stmt = (
            select(Session)
            .where(*SessionRepo._list_filter(org_id, status))
            .order_by(Session.started_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def count_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
    ) -> int:
        """How many sessions ``list_all`` holds for ``status``, whatever its
        limit and offset: one COUNT, no row loaded."""
        stmt = (
            select(func.count())
            .select_from(Session)
            .where(*SessionRepo._list_filter(org_id, status))
        )
        return int(await db.scalar(stmt) or 0)

    @staticmethod
    async def end_session(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        status: str = "completed",
        summary: str | None = None,
    ) -> None:
        stmt = (
            update(Session)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.id == session_id)
            .values(status=status, summary=summary, ended_at=datetime.now(timezone.utc))
        )
        await db.execute(stmt)

    @staticmethod
    async def set_status(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        status: str,
        summary: str | None = None,
        ended_at: datetime | None = None,
        progress: dict | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status}
        if summary is not None:
            values["summary"] = summary
        if ended_at is not None:
            values["ended_at"] = ended_at
        if progress is not None:
            values["progress"] = progress
        stmt = (
            update(Session)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.org_id == org_id)
            .where(Session.id == session_id)
            .values(**values)
        )
        await db.execute(stmt)

    @staticmethod
    async def mark_force_start(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        occupancy: int,
        cap: int,
    ) -> None:
        await db.execute(
            update(Session)
            .where(Session.org_id == org_id, Session.id == session_id)
            .values(
                force_started=True,
                force_started_by=user_id,
                force_start_occupancy=occupancy,
                force_start_cap=cap,
            )
        )

    @staticmethod
    async def active_occupancy_by_model_config(
        db: AsyncSession,
        org_id: uuid.UUID,
    ) -> dict[uuid.UUID, int]:
        """Count running/approval-held incident sessions per saved model config."""
        rows = (
            await db.execute(
                select(Session.model_config_id, func.count(Session.id))
                .where(
                    Session.org_id == org_id,
                    Session.model_config_id.is_not(None),
                    Session.status.in_(("active", "awaiting_approval")),
                )
                .group_by(Session.model_config_id)
            )
        ).all()
        return {model_config_id: int(count) for model_config_id, count in rows}

    @staticmethod
    async def active_occupancy_for_model_config(
        db: AsyncSession,
        org_id: uuid.UUID,
        model_config_id: uuid.UUID,
    ) -> int:
        value = await db.scalar(
            select(func.count(Session.id)).where(
                Session.org_id == org_id,
                Session.model_config_id == model_config_id,
                Session.status.in_(("active", "awaiting_approval")),
            )
        )
        return int(value or 0)

    @staticmethod
    async def list_live_with_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
    ) -> Sequence[tuple[Session, Incident | None]]:
        """Active / awaiting-approval / queued sessions joined to their incident.

        Powers the orchestration overview: running sessions ordered by start
        time, queued sessions ordered by the same priority rule the drainer
        uses (P0 first, then queue-entry time).
        """
        priority_order = case(
            (Incident.priority == "P0", 0),
            (Incident.priority == "P1", 1),
            (Incident.priority == "P2", 2),
            else_=3,
        )
        # queued rows sort first by priority, active rows by recency.
        status_order = case((Session.status == "queued", 0), else_=1)
        stmt = (
            select(Session, Incident)
            .outerjoin(Incident, Incident.id == Session.incident_id)
            .where(
                Session.org_id == org_id,
                Session.status.in_(("active", "awaiting_approval", "queued")),
            )
            .order_by(
                status_order,
                priority_order,
                Session.queued_at,
                Session.started_at.desc(),
            )
        )
        return [(row[0], row[1]) for row in (await db.execute(stmt)).all()]


class AuditEntryRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        session_id: uuid.UUID | None,
        tier: int,
        entry_type: str,
        tool_name: str | None = None,
        tool_parameters: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        permitted: bool = True,
        block_reason: str | None = None,
        duration_ms: int | None = None,
    ) -> AuditEntry:
        entry = AuditEntry(
            org_id=org_id,
            session_id=session_id,
            tier=tier,
            entry_type=entry_type,
            tool_name=tool_name,
            tool_parameters=tool_parameters,
            result=result,
            permitted=permitted,
            block_reason=block_reason,
            duration_ms=duration_ms,
        )
        db.add(entry)
        await db.flush()
        return entry

    @staticmethod
    async def list_by_session(
        db: AsyncSession, org_id: uuid.UUID, session_id: uuid.UUID
    ) -> Sequence[AuditEntry]:
        stmt = (
            select(AuditEntry)
            .where(AuditEntry.org_id == org_id)
            .where(AuditEntry.org_id == org_id)
            .where(AuditEntry.org_id == org_id)
            .where(AuditEntry.session_id == session_id)
            .order_by(AuditEntry.timestamp)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def query(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        session_id: uuid.UUID | None = None,
        tool_name: str | None = None,
        entry_type: str | None = None,
        permitted: bool | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[AuditEntry]:
        stmt = (
            select(AuditEntry)
            .where(AuditEntry.org_id == org_id)
            .where(AuditEntry.org_id == org_id)
            .where(AuditEntry.org_id == org_id)
            .order_by(AuditEntry.timestamp.desc())
        )
        if session_id:
            stmt = stmt.where(AuditEntry.session_id == session_id)
        if tool_name:
            stmt = stmt.where(AuditEntry.tool_name == tool_name)
        if entry_type:
            stmt = stmt.where(AuditEntry.entry_type == entry_type)
        if permitted is not None:
            stmt = stmt.where(AuditEntry.permitted == permitted)
        if start:
            stmt = stmt.where(AuditEntry.timestamp >= start)
        if end:
            stmt = stmt.where(AuditEntry.timestamp <= end)
        stmt = stmt.limit(limit).offset(offset)
        result = await db.execute(stmt)
        return result.scalars().all()


class ApprovalRequestRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        session_id: uuid.UUID,
        action: dict[str, Any],
        justification: str | None = None,
        evidence: dict[str, Any] | None = None,
        expires_at: datetime,
    ) -> ApprovalRequest:
        req = ApprovalRequest(
            org_id=org_id,
            session_id=session_id,
            action=action,
            justification=justification,
            evidence=evidence,
            expires_at=expires_at,
        )
        db.add(req)
        await db.flush()
        return req

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, request_id: uuid.UUID
    ) -> ApprovalRequest | None:
        return (
            await db.execute(
                select(ApprovalRequest)
                .where(ApprovalRequest.org_id == org_id)
                .where(ApprovalRequest.org_id == org_id)
                .where(ApprovalRequest.org_id == org_id)
                .where(
                    ApprovalRequest.id == request_id, ApprovalRequest.org_id == org_id
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_pending(
        db: AsyncSession, org_id: uuid.UUID, *, session_id: uuid.UUID | None = None
    ) -> Sequence[ApprovalRequest]:
        stmt = (
            select(ApprovalRequest)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.status == "pending")
        )
        if session_id is not None:
            stmt = stmt.where(ApprovalRequest.session_id == session_id)
        stmt = stmt.order_by(ApprovalRequest.requested_at)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def extend(
        db: AsyncSession,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        expires_at: datetime,
    ) -> bool:
        result = await db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.org_id == org_id,
                ApprovalRequest.id == request_id,
                ApprovalRequest.status == "pending",
            )
            .values(
                expires_at=expires_at,
                extension_count=ApprovalRequest.extension_count + 1,
                extension_notified_at=None,
            )
        )
        return bool(result.rowcount)

    @staticmethod
    async def mark_extension_notified(
        db: AsyncSession,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        at: datetime,
    ) -> bool:
        result = await db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.org_id == org_id,
                ApprovalRequest.id == request_id,
                ApprovalRequest.status == "pending",
                ApprovalRequest.extension_notified_at.is_(None),
            )
            .values(extension_notified_at=at)
        )
        return bool(result.rowcount)

    @staticmethod
    async def list(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        session_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[ApprovalRequest]:
        stmt = (
            select(ApprovalRequest)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .order_by(ApprovalRequest.requested_at.desc())
        )
        if status is not None:
            stmt = stmt.where(ApprovalRequest.status == status)
        if session_id is not None:
            stmt = stmt.where(ApprovalRequest.session_id == session_id)
        stmt = stmt.limit(limit).offset(offset)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def count_by_status(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        session_id: uuid.UUID | None = None,
    ) -> dict[str, int]:
        """Return ``{status: count}`` across all approval requests for the org
        (optionally one session), independent of any status filter - powers the
        segmented status filter's per-status counts."""
        stmt = (
            select(ApprovalRequest.status, func.count())
            .where(ApprovalRequest.org_id == org_id)
            .group_by(ApprovalRequest.status)
        )
        if session_id is not None:
            stmt = stmt.where(ApprovalRequest.session_id == session_id)
        result = await db.execute(stmt)
        return {status: int(count) for status, count in result.all()}

    @staticmethod
    async def resolve(
        db: AsyncSession,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        status: str,
        resolved_by: uuid.UUID | None = None,
        resolution_note: str | None = None,
    ) -> bool:
        values: dict[str, Any] = {
            "status": status,
            "resolved_at": datetime.now(timezone.utc),
            "resolved_by": resolved_by,
        }
        if resolution_note is not None:
            values["resolution_note"] = resolution_note
        stmt = (
            update(ApprovalRequest)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .where(ApprovalRequest.org_id == org_id)
            .where(
                ApprovalRequest.id == request_id, ApprovalRequest.status == "pending"
            )
            .values(**values)
        )
        result = await db.execute(stmt)
        return bool(result.rowcount)


# The writers below take turns on a workspace's default. One that does not
# (SQL by hand, or an earlier release still running) can add a new config as
# the default at the same moment; the one-default index then refuses the
# choice, and the API and the CLI say this (M1-220).
DEFAULT_CHANGED_MEANWHILE = (
    "The default model config was changed at the same time. Try again."
)


class ModelConfigRepo:
    @staticmethod
    async def _take_default_turn(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[ModelConfig]:
        """Hold the workspace's row until the transaction ends, so writers of
        its default take turns: the next one clears this one's default
        instead of tripping the one-default index (M1-220). Then lock the
        workspace's configs in id order, the order an AI session start locks
        them in, before any of them is written: in another order, a writer
        and a session start that both waited for a row held by a third
        transaction could each then wait for a row the other holds (M1-236).
        FOR NO KEY UPDATE on PostgreSQL, the lock an update of the rows takes
        anyway, which a row naming the workspace or a config by foreign key
        does not wait on; SQLite has one writer at a time and renders no
        lock. Returns the locked configs.
        """
        await db.execute(
            select(Organization.id)
            .where(Organization.id == org_id)
            .with_for_update(key_share=True)
        )
        return await ModelConfigRepo.list_all_for_update(db, org_id, key_share=True)

    @staticmethod
    async def _clear_defaults(
        db: AsyncSession, org_id: uuid.UUID, *, but: uuid.UUID | None = None
    ) -> None:
        """Take the workspace's turn and lock its configs, then clear the flag
        on its configs (all but ``but``), before the caller sets the new
        default. Every config, not only those marked default.

        On PostgreSQL only the configs it locked, so the update waits for no
        other row: one that a writer that does not take turns marks meanwhile
        is locked once that writer commits, and cleared too (a row it inserts
        meanwhile is not, and the index refuses the new default instead).
        SQLite takes no row lock, so the lock is a plain read, and another
        writer can commit between it and the update; there the update covers
        every config of the workspace as it finds them when it writes, as
        before (M1-236).
        """
        locked = await ModelConfigRepo._take_default_turn(db, org_id)
        stmt = update(ModelConfig).where(ModelConfig.org_id == org_id)
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.where(ModelConfig.id.in_([cfg.id for cfg in locked]))
        if but is not None:
            stmt = stmt.where(ModelConfig.id != but)
        await db.execute(stmt.values(is_default=False))

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        provider: str,
        model_id: str,
        api_key_env_var: str | None = None,
        base_url: str | None = None,
        api_version: str | None = None,
        provider_meta: dict[str, str] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        max_concurrent_sessions: int | None = None,
        is_default: bool = False,
    ) -> ModelConfig:
        # One default per workspace: a new default clears the others first.
        if is_default:
            await ModelConfigRepo._clear_defaults(db, org_id)
        cfg = ModelConfig(
            org_id=org_id,
            name=name,
            provider=provider,
            model_id=model_id,
            api_key_env_var=api_key_env_var,
            base_url=base_url,
            api_version=api_version,
            provider_meta=provider_meta,
            max_tokens=max_tokens,
            temperature=temperature,
            max_concurrent_sessions=max_concurrent_sessions,
            is_default=is_default,
        )
        db.add(cfg)
        await db.flush()
        return cfg

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, config_id: uuid.UUID
    ) -> ModelConfig | None:
        return (
            await db.execute(
                select(ModelConfig)
                .where(ModelConfig.org_id == org_id)
                .where(ModelConfig.org_id == org_id)
                .where(ModelConfig.org_id == org_id)
                .where(ModelConfig.id == config_id, ModelConfig.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> ModelConfig | None:
        stmt = (
            select(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_defaults(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[ModelConfig]:
        """The workspace's configs marked default, the one in use first.

        The writers keep one default per workspace, but a database written
        another way can hold more. An enabled config wins, then the earliest
        created, then the lowest id, which PostgreSQL and SQLite order
        alike. A single default is returned even when it is disabled.
        """
        stmt = (
            select(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.is_default)
            .order_by(
                ModelConfig.is_active.desc(), ModelConfig.created_at, ModelConfig.id
            )
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def get_default(db: AsyncSession, org_id: uuid.UUID) -> ModelConfig | None:
        defaults = await ModelConfigRepo.list_defaults(db, org_id)
        return defaults[0] if defaults else None

    @staticmethod
    async def list_all(db: AsyncSession, org_id: uuid.UUID) -> Sequence[ModelConfig]:
        stmt = (
            select(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .order_by(ModelConfig.name)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_all_for_update(
        db: AsyncSession, org_id: uuid.UUID, *, key_share: bool = False
    ) -> Sequence[ModelConfig]:
        """Lock an org's model configs in stable order for capacity allocation.

        The writers of the default lock them in the same order with
        ``key_share`` (FOR NO KEY UPDATE), so the two cannot deadlock
        (M1-236).
        """
        stmt = (
            select(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .order_by(ModelConfig.id)
            .with_for_update(key_share=key_share)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        config_id: uuid.UUID,
        *,
        name: str,
        provider: str,
        model_id: str,
        api_key_env_var: str | None = None,
        base_url: str | None = None,
        api_version: str | None = None,
        provider_meta: dict[str, str] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        max_concurrent_sessions: int | None = None,
    ) -> ModelConfig | None:
        stmt = (
            update(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.id == config_id)
            .values(
                name=name,
                provider=provider,
                model_id=model_id,
                api_key_env_var=api_key_env_var,
                base_url=base_url,
                api_version=api_version,
                provider_meta=provider_meta,
                max_tokens=max_tokens,
                temperature=temperature,
                max_concurrent_sessions=max_concurrent_sessions,
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await ModelConfigRepo.get_by_id(db, org_id, config_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, config_id: uuid.UUID) -> bool:
        cfg = await ModelConfigRepo.get_by_id(db, org_id, config_id)
        if cfg is None:
            return False
        await db.delete(cfg)
        await db.flush()
        return True

    @staticmethod
    async def set_default(
        db: AsyncSession, org_id: uuid.UUID, config_id: uuid.UUID
    ) -> None:
        await ModelConfigRepo._clear_defaults(db, org_id)
        await db.execute(
            update(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.id == config_id)
            .values(is_default=True)
        )

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        provider: str,
        model_id: str,
        api_key_env_var: str | None = None,
        base_url: str | None = None,
        api_version: str | None = None,
        provider_meta: dict[str, str] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        max_concurrent_sessions: int | None = None,
        is_default: bool = False,
    ) -> ModelConfig:
        # It writes is_default either way, so it takes the workspace's turn,
        # and with it the configs' locks in id order, before it changes a
        # row: a caller that then sets a default would otherwise hold this
        # row while it waits for a writer, or a session start, that waits for
        # this row.
        await ModelConfigRepo._take_default_turn(db, org_id)
        existing = await ModelConfigRepo.get_by_name(db, org_id, name)
        if existing is None:
            return await ModelConfigRepo.create(
                db,
                org_id,
                name=name,
                provider=provider,
                model_id=model_id,
                api_key_env_var=api_key_env_var,
                base_url=base_url,
                api_version=api_version,
                provider_meta=provider_meta,
                max_tokens=max_tokens,
                temperature=temperature,
                max_concurrent_sessions=max_concurrent_sessions,
                is_default=is_default,
            )
        if is_default:
            await ModelConfigRepo._clear_defaults(db, org_id, but=existing.id)
        stmt = (
            update(ModelConfig)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.org_id == org_id)
            .where(ModelConfig.id == existing.id)
            .values(
                provider=provider,
                model_id=model_id,
                api_key_env_var=api_key_env_var,
                base_url=base_url,
                api_version=api_version,
                provider_meta=provider_meta,
                max_tokens=max_tokens,
                temperature=temperature,
                max_concurrent_sessions=max_concurrent_sessions,
                is_default=is_default,
            )
        )
        await db.execute(stmt)
        await db.flush()
        refreshed = await ModelConfigRepo.get_by_id(db, org_id, existing.id)
        if refreshed is None:
            raise RuntimeError(f"ModelConfig disappeared during upsert: {existing.id}")
        return refreshed


class MCPServerRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        transport: str,
        command: str | None = None,
        args: list[str] | None = None,
        url: str | None = None,
        token: str | None = None,
        env_vars: dict[str, str] | None = None,
        is_active: bool = True,
        inherit_env: bool = False,
    ) -> MCPServer:
        server = MCPServer(
            org_id=org_id,
            name=name,
            transport=transport,
            command=command,
            args=args,
            url=url,
            token=token,
            env_vars=env_vars,
            is_active=is_active,
            inherit_env=inherit_env,
        )
        db.add(server)
        await db.flush()
        return server

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, server_id: uuid.UUID
    ) -> MCPServer | None:
        return (
            await db.execute(
                select(MCPServer)
                .where(MCPServer.org_id == org_id)
                .where(MCPServer.org_id == org_id)
                .where(MCPServer.org_id == org_id)
                .where(MCPServer.id == server_id, MCPServer.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> MCPServer | None:
        stmt = (
            select(MCPServer)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID, *, active_only: bool = False
    ) -> Sequence[MCPServer]:
        stmt = (
            select(MCPServer)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .order_by(MCPServer.name)
        )
        if active_only:
            stmt = stmt.where(MCPServer.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        server_id: uuid.UUID,
        *,
        name: str,
        transport: str,
        command: str | None = None,
        args: list[str] | None = None,
        url: str | None = None,
        token: str | None = None,
        env_vars: dict[str, str] | None = None,
        is_active: bool = True,
        inherit_env: bool = False,
    ) -> MCPServer | None:
        existing = await MCPServerRepo.get_by_id(db, org_id, server_id)
        if existing is None:
            return None
        # A save lists what the server needs, so it stops inheriting unless
        # the caller (an mcp.json import) says otherwise (M1-64).
        stmt = (
            update(MCPServer)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.id == server_id)
            .values(
                name=name,
                transport=transport,
                command=command,
                args=args,
                url=url,
                # Encrypted, as MCPServer.token and env_vars write them (M1-205).
                **existing.stored_values(token=token, env_vars=env_vars),
                is_active=is_active,
                inherit_env=inherit_env,
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await MCPServerRepo.get_by_id(db, org_id, server_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, server_id: uuid.UUID) -> bool:
        server = await MCPServerRepo.get_by_id(db, org_id, server_id)
        if server is None:
            return False
        await db.delete(server)
        await db.flush()
        return True

    @staticmethod
    async def mark_connection_success(
        db: AsyncSession,
        org_id: uuid.UUID,
        server_id: uuid.UUID,
        *,
        at: datetime | None = None,
    ) -> MCPServer | None:
        stmt = (
            update(MCPServer)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.id == server_id)
            .values(
                last_successful_call_at=at or datetime.now(timezone.utc),
                last_error=None,
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await MCPServerRepo.get_by_id(db, org_id, server_id)

    @staticmethod
    async def mark_connection_failure(
        db: AsyncSession,
        org_id: uuid.UUID,
        server_id: uuid.UUID,
        *,
        error: str,
    ) -> MCPServer | None:
        stmt = (
            update(MCPServer)
            .where(MCPServer.org_id == org_id)
            .where(MCPServer.id == server_id)
            .values(last_error=error)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await MCPServerRepo.get_by_id(db, org_id, server_id)


class MCPServerOAuthTokenRepo:
    """OAuth 2.1 token persistence for HTTP-transport MCP servers (Sprint 42).

    Tokens are encrypted at rest using the project's Fernet helper in
    ``backend/auth/secrets.py`` - callers pass plaintext and read
    plaintext; the repository owns the encrypt/decrypt boundary.

    Refresh-token rotation (OAuth 2.1 §4.3.1) is the common case: every
    successful token-endpoint response carries a *new* refresh_token
    that supersedes the old one. ``rotate`` writes both the new access
    token and the new refresh token in one shot and bumps
    ``last_refreshed_at``.
    """

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        mcp_server_id: uuid.UUID,
        access_token: str,
        refresh_token: str | None,
        expires_at: datetime | None,
        scopes: list[str] | None = None,
        issuer: str | None = None,
        token_type: str = "Bearer",
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> MCPServerOAuthToken:
        """Create the token row, or replace the existing one for this server.

        Used after the initial OAuth code exchange and any later forced
        re-authorization. For routine refresh-token rotation use
        :meth:`rotate` instead.

        ``client_id`` and ``client_secret`` are the OAuth client credentials
        used for the token endpoint. Stored so the refresh path can
        reconstruct ``ClientRegistration`` without re-running DCR.
        """

        from backend.auth.secrets import encrypt_secret

        existing = await MCPServerOAuthTokenRepo.get_for_server(
            db, org_id, mcp_server_id
        )
        if existing is not None:
            existing.access_token_encrypted = encrypt_secret(access_token)
            existing.refresh_token_encrypted = (
                encrypt_secret(refresh_token) if refresh_token else None
            )
            existing.expires_at = expires_at
            existing.scopes = scopes
            existing.issuer = issuer
            existing.token_type = token_type
            existing.client_id = client_id
            existing.client_secret_encrypted = (
                encrypt_secret(client_secret) if client_secret else None
            )
            existing.obtained_at = datetime.now(timezone.utc)
            existing.last_refreshed_at = None
            await db.flush()
            return existing

        row = MCPServerOAuthToken(
            org_id=org_id,
            mcp_server_id=mcp_server_id,
            access_token_encrypted=encrypt_secret(access_token),
            refresh_token_encrypted=(
                encrypt_secret(refresh_token) if refresh_token else None
            ),
            token_type=token_type,
            scopes=scopes,
            expires_at=expires_at,
            issuer=issuer,
            client_id=client_id,
            client_secret_encrypted=(
                encrypt_secret(client_secret) if client_secret else None
            ),
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def rotate(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        mcp_server_id: uuid.UUID,
        access_token: str,
        refresh_token: str | None,
        expires_at: datetime | None,
        scopes: list[str] | None = None,
    ) -> MCPServerOAuthToken | None:
        """Update an existing token row after a successful refresh.

        Per OAuth 2.1 §4.3.1, public-client refresh responses rotate the
        refresh_token - callers MUST pass the new value (or ``None`` if
        the authorization server didn't issue one this round).
        """

        from backend.auth.secrets import encrypt_secret

        row = await MCPServerOAuthTokenRepo.get_for_server(db, org_id, mcp_server_id)
        if row is None:
            return None
        row.access_token_encrypted = encrypt_secret(access_token)
        if refresh_token is not None:
            row.refresh_token_encrypted = encrypt_secret(refresh_token)
        # If the response omitted refresh_token we keep the existing one
        # (the AS opted not to rotate this turn - still valid per spec).
        row.expires_at = expires_at
        if scopes is not None:
            row.scopes = scopes
        row.last_refreshed_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def get_for_server(
        db: AsyncSession,
        org_id: uuid.UUID,
        mcp_server_id: uuid.UUID,
    ) -> MCPServerOAuthToken | None:
        return (
            await db.execute(
                select(MCPServerOAuthToken).where(
                    MCPServerOAuthToken.org_id == org_id,
                    MCPServerOAuthToken.mcp_server_id == mcp_server_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def read_plaintext(
        row: MCPServerOAuthToken,
    ) -> tuple[str, str | None]:
        """Decrypt and return ``(access_token, refresh_token)``.

        Returned as a plain tuple so callers can hand the values
        directly to ``httpx.AsyncClient`` without juggling the model
        instance.
        """

        from backend.auth.secrets import decrypt_secret

        access = decrypt_secret(row.access_token_encrypted)
        refresh = (
            decrypt_secret(row.refresh_token_encrypted)
            if row.refresh_token_encrypted
            else None
        )
        return access, refresh

    @staticmethod
    async def read_client_credentials(
        row: MCPServerOAuthToken,
    ) -> tuple[str | None, str | None]:
        """Decrypt and return ``(client_id, client_secret)``.

        ``client_id`` is stored plaintext; ``client_secret`` is Fernet-
        encrypted. Either may be ``None`` for public clients or when
        credentials were not captured during authorization.
        """

        from backend.auth.secrets import decrypt_secret

        client_id = row.client_id
        client_secret = (
            decrypt_secret(row.client_secret_encrypted)
            if row.client_secret_encrypted
            else None
        )
        return client_id, client_secret

    @staticmethod
    async def map_by_server_id(
        db: AsyncSession,
        org_id: uuid.UUID,
    ) -> dict[uuid.UUID, "MCPServerOAuthToken"]:
        """Return a ``{mcp_server_id: token_row}`` dict for all org tokens.

        Used by the list endpoint to annotate each server with its OAuth
        status in a single query rather than N per-server lookups.
        """

        result = await db.execute(
            select(MCPServerOAuthToken).where(MCPServerOAuthToken.org_id == org_id)
        )
        return {row.mcp_server_id: row for row in result.scalars().all()}

    @staticmethod
    async def list_expiring_before(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        cutoff: datetime,
    ) -> Sequence[MCPServerOAuthToken]:
        """Tokens with ``expires_at <= cutoff`` - the auto-refresh sweep query."""

        stmt = (
            select(MCPServerOAuthToken)
            .where(MCPServerOAuthToken.org_id == org_id)
            .where(MCPServerOAuthToken.expires_at.is_not(None))
            .where(MCPServerOAuthToken.expires_at <= cutoff)
            .order_by(MCPServerOAuthToken.expires_at)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def delete_for_server(
        db: AsyncSession,
        org_id: uuid.UUID,
        mcp_server_id: uuid.UUID,
    ) -> bool:
        """Remove the OAuth row when the operator disconnects the server."""

        row = await MCPServerOAuthTokenRepo.get_for_server(db, org_id, mcp_server_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


class SkillRepo:
    @staticmethod
    def _resolve_assignment(
        assignment: str | None,
        mcp_server_id: uuid.UUID | None,
        integration_connector_id: uuid.UUID | None = None,
    ) -> tuple[str, uuid.UUID | None, uuid.UUID | None]:
        """Normalize assignment and its mutually exclusive source binding.

        When assignment is omitted, infer it from a supplied binding for
        backward compatibility. Global/unassigned skills carry no source id.
        """
        if assignment is None:
            if integration_connector_id is not None:
                assignment = "integration"
            else:
                assignment = "server" if mcp_server_id is not None else "global"
        if assignment == "server":
            return "server", mcp_server_id, None
        if assignment == "integration":
            return "integration", None, integration_connector_id
        return assignment, None, None

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        content_md: str,
        description: str | None = None,
        mcp_server_id: uuid.UUID | None = None,
        integration_connector_id: uuid.UUID | None = None,
        assignment: str | None = None,
    ) -> Skill:
        assignment, mcp_server_id, integration_connector_id = (
            SkillRepo._resolve_assignment(
                assignment, mcp_server_id, integration_connector_id
            )
        )
        skill = Skill(
            org_id=org_id,
            name=name,
            description=description,
            mcp_server_id=mcp_server_id,
            integration_connector_id=integration_connector_id,
            assignment=assignment,
            content_md=content_md,
        )
        db.add(skill)
        await db.flush()
        return skill

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, skill_id: uuid.UUID
    ) -> Skill | None:
        return (
            await db.execute(
                select(Skill)
                .where(Skill.org_id == org_id)
                .where(Skill.org_id == org_id)
                .where(Skill.org_id == org_id)
                .where(Skill.id == skill_id, Skill.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> Skill | None:
        stmt = (
            select(Skill)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .where(Skill.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(db: AsyncSession, org_id: uuid.UUID) -> Sequence[Skill]:
        stmt = (
            select(Skill)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .order_by(Skill.name)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_for_mcp_server(
        db: AsyncSession, org_id: uuid.UUID, mcp_server_id: uuid.UUID
    ) -> Sequence[Skill]:
        stmt = (
            select(Skill)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .where(Skill.org_id == org_id)
            .where(Skill.mcp_server_id == mcp_server_id)
            .order_by(Skill.name)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_for_integration_connector(
        db: AsyncSession, org_id: uuid.UUID, integration_connector_id: uuid.UUID
    ) -> Sequence[Skill]:
        stmt = (
            select(Skill)
            .where(
                Skill.org_id == org_id,
                Skill.integration_connector_id == integration_connector_id,
            )
            .order_by(Skill.name)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def get_for_integration_connector(
        db: AsyncSession, org_id: uuid.UUID, integration_connector_id: uuid.UUID
    ) -> Skill | None:
        stmt = (
            select(Skill)
            .where(
                Skill.org_id == org_id,
                Skill.integration_connector_id == integration_connector_id,
                Skill.assignment == "integration",
            )
            .order_by(Skill.created_at)
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def get_for_mcp_server(
        db: AsyncSession, org_id: uuid.UUID, mcp_server_id: uuid.UUID | None
    ) -> Skill | None:
        """Return the effective skill for a given MCP server.

        Precedence: a server-specific skill (``mcp_server_id`` match) wins;
        otherwise the global-fallback skill (``assignment == 'global'``). A
        skill assigned ``unassigned`` is a draft and is **never** returned -
        it must not be injected into AI sessions. Returns ``None`` if neither
        a server-specific nor a global skill exists.
        """
        if mcp_server_id is not None:
            stmt = (
                select(Skill)
                .where(Skill.org_id == org_id)
                .where(Skill.mcp_server_id == mcp_server_id)
                .where(Skill.assignment != "unassigned")
                .order_by(Skill.created_at)
                .limit(1)
            )
            result = await db.execute(stmt)
            found = result.scalar_one_or_none()
            if found is not None:
                return found
        stmt = (
            select(Skill)
            .where(Skill.org_id == org_id)
            .where(Skill.mcp_server_id.is_(None))
            .where(Skill.assignment == "global")
            .order_by(Skill.created_at)
            .limit(1)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        skill_id: uuid.UUID,
        *,
        name: str,
        content_md: str,
        description: str | None = None,
        mcp_server_id: uuid.UUID | None = None,
        integration_connector_id: uuid.UUID | None = None,
        assignment: str | None = None,
    ) -> Skill | None:
        assignment, mcp_server_id, integration_connector_id = (
            SkillRepo._resolve_assignment(
                assignment, mcp_server_id, integration_connector_id
            )
        )
        stmt = (
            update(Skill)
            .where(Skill.org_id == org_id)
            .where(Skill.id == skill_id)
            .values(
                name=name,
                content_md=content_md,
                description=description,
                mcp_server_id=mcp_server_id,
                integration_connector_id=integration_connector_id,
                assignment=assignment,
                updated_at=datetime.now(timezone.utc),
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await SkillRepo.get_by_id(db, org_id, skill_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, skill_id: uuid.UUID) -> bool:
        skill = await SkillRepo.get_by_id(db, org_id, skill_id)
        if skill is None:
            return False
        await db.delete(skill)
        await db.flush()
        return True


class SessionMessageRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        session_id: uuid.UUID,
        role: str,
        content: str,
        consumed_by_workflow: bool = False,
        node_context: str | None = None,
    ) -> SessionMessage:
        message = SessionMessage(
            org_id=org_id,
            session_id=session_id,
            role=role,
            content=content,
            consumed_by_workflow=consumed_by_workflow,
            node_context=node_context,
        )
        db.add(message)
        await db.flush()
        return message

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, message_id: uuid.UUID
    ) -> SessionMessage | None:
        return (
            await db.execute(
                select(SessionMessage)
                .where(SessionMessage.org_id == org_id)
                .where(SessionMessage.org_id == org_id)
                .where(SessionMessage.org_id == org_id)
                .where(SessionMessage.id == message_id, SessionMessage.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_by_session(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        limit: int = 500,
        offset: int = 0,
    ) -> Sequence[SessionMessage]:
        stmt = (
            select(SessionMessage)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.session_id == session_id)
            .order_by(SessionMessage.created_at)
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_pending_user(
        db: AsyncSession, org_id: uuid.UUID, session_id: uuid.UUID
    ) -> Sequence[SessionMessage]:
        """Unread user messages that the workflow has not yet consumed."""
        stmt = (
            select(SessionMessage)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(
                SessionMessage.session_id == session_id,
                SessionMessage.role == "user",
                SessionMessage.consumed_by_workflow.is_(False),
            )
            .order_by(SessionMessage.created_at)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def mark_consumed(
        db: AsyncSession,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        node_context: str | None = None,
    ) -> int:
        """Mark all unread user messages for a session as consumed.

        Returns the number of messages updated.
        """
        values: dict[str, Any] = {"consumed_by_workflow": True}
        if node_context is not None:
            values["node_context"] = node_context
        stmt = (
            update(SessionMessage)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(SessionMessage.org_id == org_id)
            .where(
                SessionMessage.session_id == session_id,
                SessionMessage.role == "user",
                SessionMessage.consumed_by_workflow.is_(False),
            )
            .values(**values)
        )
        result = await db.execute(stmt)
        return int(result.rowcount or 0)


class RuntimeConfigRepo:
    @staticmethod
    async def get(
        db: AsyncSession, org_id: uuid.UUID, key: str
    ) -> RuntimeConfig | None:
        return (
            await db.execute(
                select(RuntimeConfig).where(
                    RuntimeConfig.org_id == org_id, RuntimeConfig.key == key
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_value(db: AsyncSession, org_id: uuid.UUID, key: str) -> str | None:
        item = await RuntimeConfigRepo.get(db, org_id, key)
        return None if item is None else item.value

    @staticmethod
    async def get_global_value(db: AsyncSession, key: str) -> str | None:
        """Return the most-recently-updated value for *key* across all orgs.

        Used for process-global settings (e.g. ``logging_level``) that are
        stored per-org but applied process-wide. In single-workspace mode
        there is exactly one row; with multiple orgs the newest write wins.
        """
        stmt = (
            select(RuntimeConfig)
            .where(RuntimeConfig.key == key)
            .order_by(RuntimeConfig.updated_at.desc())
            .limit(1)
        )
        item = (await db.execute(stmt)).scalars().first()
        return None if item is None else item.value

    @staticmethod
    async def get_many(
        db: AsyncSession, org_id: uuid.UUID, keys: Sequence[str]
    ) -> dict[str, str]:
        stmt = (
            select(RuntimeConfig)
            .where(RuntimeConfig.org_id == org_id)
            .where(RuntimeConfig.org_id == org_id)
            .where(RuntimeConfig.org_id == org_id)
            .where(RuntimeConfig.key.in_(list(keys)))
        )
        result = await db.execute(stmt)
        return {item.key: item.value for item in result.scalars().all()}

    @staticmethod
    async def list_all(db: AsyncSession, org_id: uuid.UUID) -> Sequence[RuntimeConfig]:
        stmt = (
            select(RuntimeConfig)
            .where(RuntimeConfig.org_id == org_id)
            .where(RuntimeConfig.org_id == org_id)
            .where(RuntimeConfig.org_id == org_id)
            .order_by(RuntimeConfig.key)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def set(
        db: AsyncSession, org_id: uuid.UUID, *, key: str, value: str
    ) -> RuntimeConfig:
        item = await RuntimeConfigRepo.get(db, org_id, key)
        if item is None:
            item = RuntimeConfig(org_id=org_id, key=key, value=value)
            db.add(item)
            await db.flush()
            return item
        item.value = value
        item.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return item

    @staticmethod
    async def take_lease(
        db: AsyncSession,
        org_id: uuid.UUID,
        key: str,
        holder: str,
        *,
        now: datetime,
        seconds: int,
    ) -> bool:
        """Take or renew the lease ``key`` for ``holder`` (M1-97).

        The row's value names the holder and ``updated_at`` its last renewal.
        One UPDATE takes it when this holder already has it or its last
        renewal is older than ``seconds``; without a row, an insert takes it
        and a concurrent insert loses on the primary key. Works the same on
        SQLite and PostgreSQL, so several processes agree on one holder."""
        stale = now - timedelta(seconds=seconds)
        result = await db.execute(
            update(RuntimeConfig)
            .where(
                RuntimeConfig.key == key,
                or_(RuntimeConfig.value == holder, RuntimeConfig.updated_at < stale),
            )
            .values(org_id=org_id, value=holder, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            return True
        found = await db.execute(
            select(RuntimeConfig.key).where(RuntimeConfig.key == key)
        )
        if found.first() is not None:
            return False
        try:
            async with db.begin_nested():
                db.add(
                    RuntimeConfig(org_id=org_id, key=key, value=holder, updated_at=now)
                )
        except IntegrityError:
            return False
        return True

    @staticmethod
    async def release_lease(db: AsyncSession, key: str, holder: str) -> None:
        """Give up the lease ``key`` if ``holder`` still has it."""
        await db.execute(
            delete(RuntimeConfig)
            .where(RuntimeConfig.key == key, RuntimeConfig.value == holder)
            .execution_options(synchronize_session=False)
        )

    @staticmethod
    async def lease_holder(db: AsyncSession, key: str) -> tuple[str, datetime] | None:
        """Who holds the lease ``key`` and when they last renewed it."""
        row = (
            await db.execute(
                select(RuntimeConfig.value, RuntimeConfig.updated_at).where(
                    RuntimeConfig.key == key
                )
            )
        ).first()
        return None if row is None else (row[0], row[1])


class WorkflowProfileRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        description: str | None,
        node_order: list[str],
        workflow_enabled: bool = True,
        is_active: bool = True,
        is_default: bool = False,
    ) -> WorkflowProfile:
        if is_default:
            await db.execute(
                update(WorkflowProfile)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .values(is_default=False)
            )
        profile = WorkflowProfile(
            org_id=org_id,
            name=name,
            description=description,
            node_order=node_order,
            workflow_enabled=workflow_enabled,
            is_active=is_active,
            is_default=is_default,
        )
        db.add(profile)
        await db.flush()
        return profile

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, profile_id: uuid.UUID
    ) -> WorkflowProfile | None:
        return (
            await db.execute(
                select(WorkflowProfile)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .where(
                    WorkflowProfile.id == profile_id, WorkflowProfile.org_id == org_id
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> WorkflowProfile | None:
        stmt = (
            select(WorkflowProfile)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_default(
        db: AsyncSession, org_id: uuid.UUID
    ) -> WorkflowProfile | None:
        stmt = (
            select(WorkflowProfile)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.is_default)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID, *, active_only: bool = False
    ) -> Sequence[WorkflowProfile]:
        stmt = (
            select(WorkflowProfile)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .order_by(WorkflowProfile.is_default.desc(), WorkflowProfile.name)
        )
        if active_only:
            stmt = stmt.where(WorkflowProfile.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        profile_id: uuid.UUID,
        *,
        name: str,
        description: str | None,
        node_order: list[str],
        workflow_enabled: bool,
        is_active: bool,
        is_default: bool,
    ) -> WorkflowProfile | None:
        if is_default:
            await db.execute(
                update(WorkflowProfile)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.org_id == org_id)
                .where(WorkflowProfile.id != profile_id)
                .values(is_default=False)
            )
        stmt = (
            update(WorkflowProfile)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.org_id == org_id)
            .where(WorkflowProfile.id == profile_id)
            .values(
                name=name,
                description=description,
                node_order=node_order,
                workflow_enabled=workflow_enabled,
                is_active=is_active,
                is_default=is_default,
                updated_at=datetime.now(timezone.utc),
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await WorkflowProfileRepo.get_by_id(db, org_id, profile_id)

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, profile_id: uuid.UUID
    ) -> bool:
        profile = await WorkflowProfileRepo.get_by_id(db, org_id, profile_id)
        if profile is None:
            return False
        await db.delete(profile)
        await db.flush()
        return True


class IngestTokenRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        provider: str,
        token_hash: str,
        shape_cache: dict | None = None,
        service_id: uuid.UUID | None = None,
    ) -> IngestToken:
        token = IngestToken(
            org_id=org_id,
            name=name,
            provider=provider,
            token_hash=token_hash,
            shape_cache=shape_cache,
            service_id=service_id,
        )
        db.add(token)
        await db.flush()
        return token

    @staticmethod
    async def update_shape_cache(
        db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID, shape_cache: dict
    ) -> bool:
        """Replace the full shape_cache dict for a token."""
        stmt = (
            update(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.id == token_id)
            .values(shape_cache=shape_cache)
        )
        result = await db.execute(stmt)
        return bool(result.rowcount)

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID
    ) -> IngestToken | None:
        return (
            await db.execute(
                select(IngestToken)
                .where(IngestToken.org_id == org_id)
                .where(IngestToken.org_id == org_id)
                .where(IngestToken.org_id == org_id)
                .where(IngestToken.id == token_id, IngestToken.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> IngestToken | None:
        stmt = (
            select(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_active_for_service(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID
    ) -> IngestToken | None:
        stmt = (
            select(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.service_id == service_id)
            .where(IngestToken.is_active)
            .order_by(IngestToken.created_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().first()

    @staticmethod
    async def get_for_service_token(
        db: AsyncSession,
        org_id: uuid.UUID,
        service_id: uuid.UUID,
        token_hash: str,
    ) -> IngestToken | None:
        """The token row behind a service URL, active or revoked."""
        stmt = (
            select(IngestToken)
            .where(
                IngestToken.org_id == org_id,
                IngestToken.service_id == service_id,
                IngestToken.token_hash == token_hash,
            )
            .order_by(IngestToken.is_active.desc())
        )
        return (await db.execute(stmt)).scalars().first()

    @staticmethod
    async def revoke_for_service_token(
        db: AsyncSession,
        org_id: uuid.UUID,
        service_id: uuid.UUID,
        token_hash: str,
    ) -> None:
        """Revoke the token behind a service URL; the service's other bound
        tokens keep working."""
        await db.execute(
            update(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.service_id == service_id)
            .where(IngestToken.token_hash == token_hash)
            .values(is_active=False)
        )

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID, *, active_only: bool = False
    ) -> Sequence[IngestToken]:
        stmt = (
            select(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .order_by(IngestToken.created_at.desc())
        )
        if active_only:
            stmt = stmt.where(IngestToken.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_all_global(
        db: AsyncSession, *, active_only: bool = False
    ) -> Sequence[IngestToken]:
        stmt = select(IngestToken).order_by(IngestToken.created_at.desc())
        if active_only:
            stmt = stmt.where(IngestToken.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def revoke(db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID) -> bool:
        """Deactivate a token (soft-delete)."""
        stmt = (
            update(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.id == token_id)
            .values(is_active=False)
        )
        result = await db.execute(stmt)
        return bool(result.rowcount)

    @staticmethod
    async def touch(db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID) -> None:
        """Update last_used_at to now."""
        stmt = (
            update(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.id == token_id)
            .values(last_used_at=datetime.now(timezone.utc))
        )
        await db.execute(stmt)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, token_id: uuid.UUID) -> bool:
        tok = await IngestTokenRepo.get_by_id(db, org_id, token_id)
        if tok is None:
            return False
        await db.delete(tok)
        await db.flush()
        return True


class IngestLogRepo:
    @staticmethod
    async def exists_for_token(
        db: AsyncSession, org_id: uuid.UUID, ingest_token_id: uuid.UUID
    ) -> bool:
        """True once a token has received any delivery."""
        stmt = (
            select(IngestLog.id)
            .where(IngestLog.org_id == org_id)
            .where(IngestLog.ingest_token_id == ingest_token_id)
            .limit(1)
        )
        return (await db.execute(stmt)).first() is not None

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        ingest_token_id: uuid.UUID,
        provider: str,
        raw_payload: dict,
        incident_id: uuid.UUID | None = None,
        dedup_action: str | None = None,
        error: str | None = None,
    ) -> IngestLog:
        entry = IngestLog(
            org_id=org_id,
            ingest_token_id=ingest_token_id,
            provider=provider,
            raw_payload=raw_payload,
            incident_id=incident_id,
            dedup_action=dedup_action,
            error=error,
        )
        db.add(entry)
        await db.flush()
        return entry

    @staticmethod
    async def list_recent(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        limit: int = 50,
        offset: int = 0,
        token_id: uuid.UUID | None = None,
    ) -> Sequence[IngestLog]:
        stmt = (
            select(IngestLog)
            .where(IngestLog.org_id == org_id)
            .where(IngestLog.org_id == org_id)
            .where(IngestLog.org_id == org_id)
            .order_by(IngestLog.created_at.desc())
        )
        if token_id is not None:
            stmt = stmt.where(IngestLog.ingest_token_id == token_id)
        stmt = stmt.limit(limit).offset(offset)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IngestLog]:
        stmt = (
            select(IngestLog)
            .where(IngestLog.org_id == org_id)
            .where(IngestLog.incident_id == incident_id)
            .order_by(IngestLog.created_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()


class SLATargetRepo:
    @staticmethod
    async def claim_poll(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        now: datetime,
        interval_seconds: int,
    ) -> bool:
        """Claim this poll of a target for this process: one UPDATE that only
        matches while the target is active and its last claim is older than
        the poll interval (less a tenth, so a process whose tick lands just
        before the interval still gets its turn). Pollers in several
        processes probe each target once per interval between them (M1-68).
        """

        stale = now - timedelta(seconds=interval_seconds * 0.9)
        result = await db.execute(
            update(SLATarget)
            .where(
                SLATarget.org_id == org_id,
                SLATarget.id == target_id,
                SLATarget.is_active.is_(True),
                or_(
                    SLATarget.poll_claimed_at.is_(None),
                    SLATarget.poll_claimed_at <= stale,
                ),
            )
            .values(poll_claimed_at=now)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        kind: str,
        config: dict[str, Any] | None = None,
        owner_team: str | None = None,
        service_id: uuid.UUID | None = None,
        is_active: bool = True,
    ) -> SLATarget:
        target = SLATarget(
            org_id=org_id,
            name=name,
            kind=kind,
            config=config,
            owner_team=owner_team,
            service_id=service_id,
            is_active=is_active,
        )
        db.add(target)
        await db.flush()
        return target

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID, *, active_only: bool = False
    ) -> Sequence[SLATarget]:
        stmt = (
            select(SLATarget)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .order_by(SLATarget.created_at)
        )
        if active_only:
            stmt = stmt.where(SLATarget.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, target_id: uuid.UUID
    ) -> SLATarget | None:
        return (
            await db.execute(
                select(SLATarget)
                .where(SLATarget.org_id == org_id)
                .where(SLATarget.org_id == org_id)
                .where(SLATarget.org_id == org_id)
                .where(SLATarget.id == target_id, SLATarget.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> SLATarget | None:
        stmt = (
            select(SLATarget)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        name: str | None = None,
        kind: str | None = None,
        config: dict[str, Any] | None = None,
        config_provided: bool = False,
        owner_team: str | None = None,
        owner_team_provided: bool = False,
        service_id: uuid.UUID | None = None,
        service_id_provided: bool = False,
        is_active: bool | None = None,
    ) -> SLATarget | None:
        values: dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        if name is not None:
            values["name"] = name
        if kind is not None:
            values["kind"] = kind
        if config_provided:
            values["config"] = config
        if owner_team_provided:
            values["owner_team"] = owner_team
        if service_id_provided:
            values["service_id"] = service_id
        if is_active is not None:
            values["is_active"] = is_active
        stmt = (
            update(SLATarget)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.org_id == org_id)
            .where(SLATarget.id == target_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await SLATargetRepo.get_by_id(db, org_id, target_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, target_id: uuid.UUID) -> bool:
        target = await SLATargetRepo.get_by_id(db, org_id, target_id)
        if target is None:
            return False
        await db.delete(target)
        await db.flush()
        return True


class UptimeSampleRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        target_id: uuid.UUID,
        up: bool,
        latency_ms: int | None = None,
        source: str = "poller",
        suppressed: bool = False,
    ) -> UptimeSample:
        sample = UptimeSample(
            org_id=org_id,
            target_id=target_id,
            up=up,
            latency_ms=latency_ms,
            source=source,
            suppressed=suppressed,
        )
        db.add(sample)
        await db.flush()
        return sample

    @staticmethod
    async def query_window(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        since: datetime,
        until: datetime | None = None,
    ) -> Sequence[UptimeSample]:
        """Return raw samples in [since, until] for a target."""
        until = until or datetime.now(timezone.utc)
        stmt = (
            select(UptimeSample)
            .where(UptimeSample.org_id == org_id)
            .where(UptimeSample.org_id == org_id)
            .where(UptimeSample.org_id == org_id)
            .where(
                UptimeSample.target_id == target_id,
                UptimeSample.observed_at >= since,
                UptimeSample.observed_at <= until,
            )
            .order_by(UptimeSample.observed_at)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def latest_sample(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
    ) -> UptimeSample | None:
        """Most recent sample for a target (drives current status + last check)."""
        stmt = (
            select(UptimeSample)
            .where(UptimeSample.org_id == org_id)
            .where(UptimeSample.target_id == target_id)
            .order_by(UptimeSample.observed_at.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalars().first()

    @staticmethod
    async def query_5m_window(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        since: datetime,
        until: datetime,
    ) -> Sequence[UptimeSample5m]:
        stmt = (
            select(UptimeSample5m)
            .where(
                UptimeSample5m.org_id == org_id,
                UptimeSample5m.target_id == target_id,
                UptimeSample5m.bucket_start >= since,
                UptimeSample5m.bucket_start <= until,
            )
            .order_by(UptimeSample5m.bucket_start)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def query_1h_window(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        since: datetime,
        until: datetime,
    ) -> Sequence[UptimeSample1h]:
        stmt = (
            select(UptimeSample1h)
            .where(
                UptimeSample1h.org_id == org_id,
                UptimeSample1h.target_id == target_id,
                UptimeSample1h.bucket_start >= since,
                UptimeSample1h.bucket_start <= until,
            )
            .order_by(UptimeSample1h.bucket_start)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def compute_uptime(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        since: datetime,
        until: datetime | None = None,
    ) -> dict[str, Any]:
        """Compute aggregate uptime statistics for a target over a window.

        Returns a dict with: uptime_pct, total_samples, up_samples,
        downtime_seconds, suppressed_seconds.
        """
        from backend.sla.metrics import uptime_stats

        until = until or datetime.now(timezone.utc)
        samples = await UptimeSampleRepo.query_window(
            db, org_id, target_id, since=since, until=until
        )
        return uptime_stats(samples)


class SLORepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        target_id: uuid.UUID,
        name: str,
        objective_pct: float,
        window_seconds: int,
        burn_alert_threshold: float | None = None,
        is_active: bool = True,
    ) -> SLO:
        slo = SLO(
            org_id=org_id,
            target_id=target_id,
            name=name,
            objective_pct=objective_pct,
            window_seconds=window_seconds,
            burn_alert_threshold=burn_alert_threshold,
            is_active=is_active,
        )
        db.add(slo)
        await db.flush()
        return slo

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, slo_id: uuid.UUID
    ) -> SLO | None:
        return (
            await db.execute(
                select(SLO)
                .where(SLO.org_id == org_id)
                .where(SLO.org_id == org_id)
                .where(SLO.org_id == org_id)
                .where(SLO.id == slo_id, SLO.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID, *, active_only: bool = False
    ) -> Sequence[SLO]:
        stmt = (
            select(SLO)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .order_by(SLO.created_at)
        )
        if active_only:
            stmt = stmt.where(SLO.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_by_target(
        db: AsyncSession,
        org_id: uuid.UUID,
        target_id: uuid.UUID,
        *,
        active_only: bool = False,
    ) -> Sequence[SLO]:
        stmt = (
            select(SLO)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .where(SLO.target_id == target_id)
            .order_by(SLO.created_at)
        )
        if active_only:
            stmt = stmt.where(SLO.is_active)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        slo_id: uuid.UUID,
        *,
        name: str | None = None,
        objective_pct: float | None = None,
        window_seconds: int | None = None,
        burn_alert_threshold: float | None = None,
        burn_alert_threshold_provided: bool = False,
        is_active: bool | None = None,
    ) -> SLO | None:
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if objective_pct is not None:
            values["objective_pct"] = objective_pct
        if window_seconds is not None:
            values["window_seconds"] = window_seconds
        if burn_alert_threshold_provided:
            values["burn_alert_threshold"] = burn_alert_threshold
        if is_active is not None:
            values["is_active"] = is_active
        if not values:
            return await SLORepo.get_by_id(db, org_id, slo_id)
        stmt = (
            update(SLO)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .where(SLO.org_id == org_id)
            .where(SLO.id == slo_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await SLORepo.get_by_id(db, org_id, slo_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, slo_id: uuid.UUID) -> bool:
        slo = await SLORepo.get_by_id(db, org_id, slo_id)
        if slo is None:
            return False
        await db.delete(slo)
        await db.flush()
        return True


class MaintenanceWindowRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        reason: str | None = None,
        description: str | None = None,
        starts_at: datetime,
        ends_at: datetime,
        rrule: str | None = None,
        target_ids: list[str] | None = None,
        scope_type: str = "global",
        scope_id: uuid.UUID | None = None,
        created_by: uuid.UUID | None = None,
        approved: bool = True,
        approved_by: uuid.UUID | None = None,
        approved_at: datetime | None = None,
    ) -> MaintenanceWindow:
        mw = MaintenanceWindow(
            org_id=org_id,
            name=name,
            reason=reason,
            description=description,
            starts_at=starts_at,
            ends_at=ends_at,
            rrule=rrule,
            target_ids=target_ids or [],
            scope_type=scope_type,
            scope_id=scope_id,
            created_by=created_by,
            approved=approved,
            approved_by=approved_by,
            approved_at=approved_at,
        )
        db.add(mw)
        await db.flush()
        return mw

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, mw_id: uuid.UUID
    ) -> MaintenanceWindow | None:
        return (
            await db.execute(
                select(MaintenanceWindow)
                .where(MaintenanceWindow.org_id == org_id)
                .where(MaintenanceWindow.org_id == org_id)
                .where(MaintenanceWindow.org_id == org_id)
                .where(
                    MaintenanceWindow.id == mw_id, MaintenanceWindow.org_id == org_id
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[MaintenanceWindow]:
        stmt = (
            select(MaintenanceWindow)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.org_id == org_id)
            .order_by(MaintenanceWindow.starts_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def list_active_at(
        db: AsyncSession,
        org_id: uuid.UUID,
        dt: datetime,
        *,
        scope_type: str | None = None,
        scope_id: uuid.UUID | None = None,
    ) -> Sequence[MaintenanceWindow]:
        """Return maintenance windows active exactly at ``dt``, including
        repeats of recurring windows.

        When a scope is provided, global windows are included alongside
        matching scoped ones.
        """
        from sqlalchemy import and_

        from backend.paging.maintenance import window_active_at

        stmt = (
            select(MaintenanceWindow)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.starts_at <= dt)
            .where(
                or_(
                    MaintenanceWindow.ends_at > dt,
                    and_(
                        MaintenanceWindow.rrule.is_not(None),
                        MaintenanceWindow.rrule != "",
                    ),
                )
            )
            # Pending (unapproved) windows do not suppress alerts.
            .where(MaintenanceWindow.approved == True)  # noqa: E712
        )
        if scope_type is not None:
            scoped_match = and_(
                MaintenanceWindow.scope_type == scope_type,
                MaintenanceWindow.scope_id == scope_id,
            )
            stmt = stmt.where(
                or_(MaintenanceWindow.scope_type == "global", scoped_match)
            )
        result = await db.execute(stmt)
        return [w for w in result.scalars().all() if window_active_at(w, dt)]

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        mw_id: uuid.UUID,
        *,
        name: str | None = None,
        reason: str | None = None,
        reason_provided: bool = False,
        description: str | None = None,
        description_provided: bool = False,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        rrule: str | None = None,
        rrule_provided: bool = False,
        target_ids: list[str] | None = None,
        scope_type: str | None = None,
        scope_id: uuid.UUID | None = None,
        scope_id_provided: bool = False,
    ) -> MaintenanceWindow | None:
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if reason_provided:
            values["reason"] = reason
        if description_provided:
            values["description"] = description
        if starts_at is not None:
            values["starts_at"] = starts_at
        if ends_at is not None:
            values["ends_at"] = ends_at
        if rrule_provided:
            values["rrule"] = rrule
        if target_ids is not None:
            values["target_ids"] = target_ids
        if scope_type is not None:
            values["scope_type"] = scope_type
        if scope_id_provided:
            values["scope_id"] = scope_id
        if not values:
            return await MaintenanceWindowRepo.get_by_id(db, org_id, mw_id)
        stmt = (
            update(MaintenanceWindow)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.org_id == org_id)
            .where(MaintenanceWindow.id == mw_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await MaintenanceWindowRepo.get_by_id(db, org_id, mw_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, mw_id: uuid.UUID) -> bool:
        mw = await MaintenanceWindowRepo.get_by_id(db, org_id, mw_id)
        if mw is None:
            return False
        await db.delete(mw)
        await db.flush()
        return True


class UserNotificationPrefRepo:
    @staticmethod
    async def get_for_user(
        db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> UserNotificationPref | None:
        stmt = select(UserNotificationPref).where(
            UserNotificationPref.org_id == org_id,
            UserNotificationPref.user_id == user_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        channels: dict[str, Any] | None = None,
        routing: dict[str, Any] | None = None,
        quiet_hours: dict[str, Any] | None = None,
        quiet_hours_provided: bool = False,
    ) -> UserNotificationPref:
        pref = await UserNotificationPrefRepo.get_for_user(db, org_id, user_id)
        if pref is None:
            pref = UserNotificationPref(
                org_id=org_id,
                user_id=user_id,
                channels=channels or {},
                routing=routing or {},
                quiet_hours=quiet_hours if quiet_hours_provided else None,
            )
            db.add(pref)
            await db.flush()
            return pref

        if channels is not None:
            pref.channels = channels
        if routing is not None:
            pref.routing = routing
        if quiet_hours_provided:
            pref.quiet_hours = quiet_hours
        pref.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return pref


class InAppNotificationRepo:
    """Per-user in-app notifications (the bell / notification center)."""

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        event_type: str,
        category: str,
        title: str,
        body: str | None = None,
        link: str | None = None,
        incident_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
    ) -> InAppNotification:
        notification = InAppNotification(
            org_id=org_id,
            user_id=user_id,
            event_type=event_type,
            category=category,
            title=title if len(title) <= 200 else title[:199] + "…",
            body=body,
            link=link,
            incident_id=incident_id,
            session_id=session_id,
        )
        db.add(notification)
        await db.flush()
        return notification

    @staticmethod
    async def list_for_user(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        unread_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[InAppNotification]:
        stmt = select(InAppNotification).where(
            InAppNotification.org_id == org_id,
            InAppNotification.user_id == user_id,
        )
        if unread_only:
            stmt = stmt.where(InAppNotification.read_at.is_(None))
        stmt = (
            stmt.order_by(InAppNotification.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def count_for_user(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        unread_only: bool = False,
    ) -> int:
        stmt = select(func.count(InAppNotification.id)).where(
            InAppNotification.org_id == org_id,
            InAppNotification.user_id == user_id,
        )
        if unread_only:
            stmt = stmt.where(InAppNotification.read_at.is_(None))
        return int((await db.execute(stmt)).scalar_one())

    @staticmethod
    async def get_by_id(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        notification_id: uuid.UUID,
    ) -> InAppNotification | None:
        stmt = select(InAppNotification).where(
            InAppNotification.org_id == org_id,
            InAppNotification.user_id == user_id,
            InAppNotification.id == notification_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def mark_read(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        notification_id: uuid.UUID,
        *,
        read: bool = True,
    ) -> bool:
        """Mark a single notification (un)read. Returns False if not found."""
        notification = await InAppNotificationRepo.get_by_id(
            db, org_id, user_id, notification_id
        )
        if notification is None:
            return False
        notification.read_at = datetime.now(timezone.utc) if read else None
        await db.flush()
        return True

    @staticmethod
    async def mark_all_read(
        db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> int:
        """Mark every unread notification for a user read. Returns the count."""
        now = datetime.now(timezone.utc)
        stmt = (
            update(InAppNotification)
            .where(
                InAppNotification.org_id == org_id,
                InAppNotification.user_id == user_id,
                InAppNotification.read_at.is_(None),
            )
            .values(read_at=now)
        )
        result = await db.execute(stmt)
        return int(result.rowcount or 0)

    @staticmethod
    async def delete(
        db: AsyncSession,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
        notification_id: uuid.UUID,
    ) -> bool:
        stmt = delete(InAppNotification).where(
            InAppNotification.org_id == org_id,
            InAppNotification.user_id == user_id,
            InAppNotification.id == notification_id,
        )
        result = await db.execute(stmt)
        return bool(result.rowcount or 0)


class BotConnectorRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        platform: str,
        config: dict[str, Any] | None = None,
        credentials: dict[str, Any] | None = None,
        allowed_capabilities: list[str],
        lanes: list[str] | None = None,
        status: str = "not_configured",
        is_enabled: bool = False,
        native_actions_enabled: bool = False,
    ) -> BotConnector:
        connector = BotConnector(
            org_id=org_id,
            name=name,
            platform=platform,
            config=config,
            credentials=credentials,
            allowed_capabilities=allowed_capabilities,
            lanes=lanes or ["respond"],
            status=status,
            is_enabled=is_enabled,
            native_actions_enabled=native_actions_enabled,
        )
        db.add(connector)
        await db.flush()
        return connector

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, connector_id: uuid.UUID
    ) -> BotConnector | None:
        return (
            await db.execute(
                select(BotConnector)
                .where(BotConnector.org_id == org_id)
                .where(BotConnector.org_id == org_id)
                .where(BotConnector.org_id == org_id)
                .where(BotConnector.id == connector_id, BotConnector.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_name(
        db: AsyncSession, org_id: uuid.UUID, name: str
    ) -> BotConnector | None:
        stmt = (
            select(BotConnector)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.name == name)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        enabled_only: bool = False,
        platform: str | None = None,
    ) -> Sequence[BotConnector]:
        stmt = (
            select(BotConnector)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .order_by(BotConnector.name)
        )
        if enabled_only:
            stmt = stmt.where(BotConnector.is_enabled)
        if platform is not None:
            stmt = stmt.where(BotConnector.platform == platform)
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        *,
        name: str,
        platform: str,
        config: dict[str, Any] | None = None,
        credentials: dict[str, Any] | None = None,
        allowed_capabilities: list[str],
        lanes: list[str] | None = None,
        status: str,
        is_enabled: bool,
        native_actions_enabled: bool = False,
    ) -> BotConnector | None:
        stmt = (
            update(BotConnector)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.id == connector_id)
            .values(
                name=name,
                platform=platform,
                config=config,
                credentials=credentials,
                allowed_capabilities=allowed_capabilities,
                lanes=lanes or ["respond"],
                status=status,
                is_enabled=is_enabled,
                native_actions_enabled=native_actions_enabled,
                updated_at=datetime.now(timezone.utc),
            )
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await BotConnectorRepo.get_by_id(db, org_id, connector_id)

    @staticmethod
    async def mark_status(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        *,
        status: str,
        error: str | None = None,
    ) -> None:
        stmt = (
            update(BotConnector)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.org_id == org_id)
            .where(BotConnector.id == connector_id)
            .values(
                status=status,
                last_checked_at=datetime.now(timezone.utc),
                last_error=error,
                updated_at=datetime.now(timezone.utc),
            )
        )
        await db.execute(stmt)

    @staticmethod
    async def mark_callback_verified(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
    ) -> None:
        now = datetime.now(timezone.utc)
        await db.execute(
            update(BotConnector)
            .where(
                BotConnector.id == connector_id,
                BotConnector.org_id == org_id,
            )
            .values(
                callback_status="verified",
                callback_last_verified_at=now,
                callback_last_error=None,
                updated_at=now,
            )
        )

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, connector_id: uuid.UUID
    ) -> bool:
        connector = await BotConnectorRepo.get_by_id(db, org_id, connector_id)
        if connector is None:
            return False
        await db.delete(connector)
        await db.flush()
        return True


class BotUserLinkRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        platform_user_id: str,
        opsmender_user_id: uuid.UUID,
        created_by: uuid.UUID | None = None,
        external_username: str | None = None,
        external_display_name: str | None = None,
        verified: bool = True,
    ) -> BotUserLink:
        link = BotUserLink(
            org_id=org_id,
            connector_id=connector_id,
            platform_user_id=platform_user_id,
            opsmender_user_id=opsmender_user_id,
            created_by=created_by,
            external_username=external_username,
            external_display_name=external_display_name,
            verified=verified,
        )
        db.add(link)
        await db.flush()
        return link

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, link_id: uuid.UUID
    ) -> BotUserLink | None:
        return (
            await db.execute(
                select(BotUserLink)
                .where(BotUserLink.org_id == org_id)
                .where(BotUserLink.org_id == org_id)
                .where(BotUserLink.org_id == org_id)
                .where(BotUserLink.id == link_id, BotUserLink.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_platform_user(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        platform_user_id: str,
    ) -> BotUserLink | None:
        stmt = (
            select(BotUserLink)
            .where(BotUserLink.org_id == org_id)
            .where(BotUserLink.org_id == org_id)
            .where(BotUserLink.org_id == org_id)
            .where(
                BotUserLink.connector_id == connector_id,
                BotUserLink.platform_user_id == platform_user_id,
            )
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_by_connector(
        db: AsyncSession, org_id: uuid.UUID, connector_id: uuid.UUID
    ) -> Sequence[BotUserLink]:
        stmt = (
            select(BotUserLink)
            .where(BotUserLink.org_id == org_id)
            .where(BotUserLink.org_id == org_id)
            .where(BotUserLink.org_id == org_id)
            .where(BotUserLink.connector_id == connector_id)
            .order_by(BotUserLink.created_at.desc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def mark_seen(
        db: AsyncSession,
        org_id: uuid.UUID,
        link_id: uuid.UUID,
        *,
        external_username: str | None = None,
        external_display_name: str | None = None,
    ) -> BotUserLink | None:
        values: dict[str, Any] = {"last_seen_at": datetime.now(timezone.utc)}
        if external_username is not None:
            values["external_username"] = external_username
        if external_display_name is not None:
            values["external_display_name"] = external_display_name
        result = await db.execute(
            update(BotUserLink)
            .where(BotUserLink.org_id == org_id, BotUserLink.id == link_id)
            .values(**values)
        )
        if not result.rowcount:
            return None
        await db.flush()
        return await BotUserLinkRepo.get_by_id(db, org_id, link_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, link_id: uuid.UUID) -> bool:
        link = await BotUserLinkRepo.get_by_id(db, org_id, link_id)
        if link is None:
            return False
        await db.delete(link)
        await db.flush()
        return True


class IncidentNotificationReceiptRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        connector_id: uuid.UUID,
        platform: str,
        lifecycle_event: str,
        external_channel_id: str | None = None,
        external_message_id: str | None = None,
        external_thread_id: str | None = None,
        rendered_status: str | None = None,
        can_update: bool = False,
        session_id: uuid.UUID | None = None,
        delivery_status: str = "delivered",
        update_failed_reason: str | None = None,
        last_updated_at: datetime | None = None,
        event_generated_at: datetime | None = None,
    ) -> IncidentNotificationReceipt:
        row = IncidentNotificationReceipt(
            org_id=org_id,
            incident_id=incident_id,
            connector_id=connector_id,
            session_id=session_id,
            platform=platform,
            external_channel_id=external_channel_id,
            external_message_id=external_message_id,
            external_thread_id=external_thread_id,
            lifecycle_event=lifecycle_event,
            rendered_status=rendered_status,
            can_update=can_update,
            delivery_status=delivery_status,
            update_failed_reason=update_failed_reason,
            last_updated_at=last_updated_at,
            event_generated_at=event_generated_at,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def latest_for_incident_channel(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        connector_id: uuid.UUID,
        external_channel_id: str | None,
        updateable_only: bool = False,
        lifecycle_events: Sequence[str] | None = None,
    ) -> IncidentNotificationReceipt | None:
        """The latest receipt for this incident in one channel. With
        ``lifecycle_events``, only receipts of those events count, so an
        incident card edit never lands on an AI session message posted later
        in the same channel."""
        stmt = (
            select(IncidentNotificationReceipt)
            .where(
                IncidentNotificationReceipt.org_id == org_id,
                IncidentNotificationReceipt.incident_id == incident_id,
                IncidentNotificationReceipt.connector_id == connector_id,
                IncidentNotificationReceipt.external_channel_id == external_channel_id,
            )
            .order_by(IncidentNotificationReceipt.created_at.desc())
            .limit(1)
        )
        if lifecycle_events is not None:
            stmt = stmt.where(
                IncidentNotificationReceipt.lifecycle_event.in_(lifecycle_events)
            )
        if updateable_only:
            stmt = stmt.where(
                IncidentNotificationReceipt.can_update,
                IncidentNotificationReceipt.external_message_id.is_not(None),
            )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def mark_dropped(db: AsyncSession, receipt_id: uuid.UUID) -> bool:
        """Mark a held card as not posted (M1-100), once: only a receipt that
        is still ``held`` changes."""
        result = await db.execute(
            update(IncidentNotificationReceipt)
            .where(
                IncidentNotificationReceipt.id == receipt_id,
                IncidentNotificationReceipt.delivery_status == "held",
            )
            .values(delivery_status="dropped", updated_at=datetime.now(timezone.utc))
        )
        return result.rowcount > 0

    @staticmethod
    async def list_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
    ) -> Sequence[IncidentNotificationReceipt]:
        stmt = (
            select(IncidentNotificationReceipt)
            .where(
                IncidentNotificationReceipt.org_id == org_id,
                IncidentNotificationReceipt.incident_id == incident_id,
            )
            .order_by(IncidentNotificationReceipt.created_at)
        )
        result = await db.execute(stmt)
        return result.scalars().all()


class IncidentTrackPostRepo:
    @staticmethod
    async def get(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        connector_id: uuid.UUID,
    ) -> IncidentTrackPost | None:
        return (
            await db.execute(
                select(IncidentTrackPost).where(
                    IncidentTrackPost.org_id == org_id,
                    IncidentTrackPost.incident_id == incident_id,
                    IncidentTrackPost.connector_id == connector_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        connector_id: uuid.UUID,
        external_message_id: str | None,
        channel_ref: str | None,
    ) -> IncidentTrackPost:
        row = await IncidentTrackPostRepo.get(
            db,
            org_id,
            incident_id=incident_id,
            connector_id=connector_id,
        )
        if row is None:
            row = IncidentTrackPost(
                org_id=org_id,
                incident_id=incident_id,
                connector_id=connector_id,
                external_message_id=external_message_id,
                channel_ref=channel_ref,
            )
            db.add(row)
        else:
            row.external_message_id = external_message_id
            row.channel_ref = channel_ref
            row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row


class BotActionAuditRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        platform: str,
        chat_id: str | None,
        command: str | None,
        status: str,
        detail: str | None = None,
        session_id: uuid.UUID | None = None,
        incident_id: uuid.UUID | None = None,
        actor_user_id: uuid.UUID | None = None,
        external_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> BotActionAudit:
        entry = BotActionAudit(
            org_id=org_id,
            connector_id=connector_id,
            platform=platform,
            chat_id=chat_id,
            command=command,
            status=status,
            detail=detail,
            session_id=session_id,
            incident_id=incident_id,
            actor_user_id=actor_user_id,
            external_user_id=external_user_id,
            idempotency_key=idempotency_key,
        )
        db.add(entry)
        await db.flush()
        return entry

    @staticmethod
    async def list_by_connector(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[BotActionAudit]:
        stmt = (
            select(BotActionAudit)
            .where(BotActionAudit.org_id == org_id)
            .where(BotActionAudit.org_id == org_id)
            .where(BotActionAudit.org_id == org_id)
            .where(BotActionAudit.connector_id == connector_id)
            .order_by(BotActionAudit.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    def _posts(
        org_id: uuid.UUID, connector_id: uuid.UUID, statuses: Sequence[str]
    ) -> tuple:
        """One channel's outbound posts (notifications and live tests) in
        these statuses. Inbound commands and chat-button rows never count."""
        return (
            BotActionAudit.org_id == org_id,
            BotActionAudit.connector_id == connector_id,
            BotActionAudit.status.in_(list(statuses)),
            or_(
                BotActionAudit.command.like("notify:%"),
                BotActionAudit.command == "live_test",
            ),
        )

    @staticmethod
    async def count_posts_since(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        *,
        since: datetime,
        statuses: Sequence[str],
    ) -> int:
        """Committed posts to one channel since ``since`` (UTC-aware)."""
        stmt = (
            select(func.count())
            .select_from(BotActionAudit)
            .where(
                *BotActionAuditRepo._posts(org_id, connector_id, statuses),
                BotActionAudit.created_at >= since,
            )
        )
        return int((await db.execute(stmt)).scalar_one())

    @staticmethod
    async def latest_posts(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        *,
        statuses: Sequence[str],
        limit: int,
    ) -> Sequence[BotActionAudit]:
        """One channel's newest posts in these statuses, newest first."""
        stmt = (
            select(BotActionAudit)
            .where(*BotActionAuditRepo._posts(org_id, connector_id, statuses))
            .order_by(BotActionAudit.created_at.desc())
            .limit(limit)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_holds_since(
        db: AsyncSession,
        *,
        since: datetime,
        platforms: Sequence[str],
    ) -> Sequence[BotActionAudit]:
        """Held and transiently failed incident posts on these platforms since
        ``since`` (UTC-aware), oldest first: the cards a sweep may post."""
        if not platforms:
            return []
        stmt = (
            select(BotActionAudit)
            .where(
                BotActionAudit.status.in_(("held", "transient_failure")),
                BotActionAudit.incident_id.is_not(None),
                BotActionAudit.platform.in_(list(platforms)),
                BotActionAudit.created_at >= since,
            )
            .order_by(BotActionAudit.created_at)
        )
        return (await db.execute(stmt)).scalars().all()


class NativeActionInvocationRepo:
    @staticmethod
    async def get_by_key(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        idempotency_key: str,
    ) -> NativeActionInvocation | None:
        return (
            await db.execute(
                select(NativeActionInvocation).where(
                    NativeActionInvocation.org_id == org_id,
                    NativeActionInvocation.connector_id == connector_id,
                    NativeActionInvocation.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        platform: str,
        idempotency_key: str,
        incident_id: uuid.UUID,
        action: str,
        external_user_id: str,
        callback_received_at: datetime,
    ) -> NativeActionInvocation:
        row = NativeActionInvocation(
            org_id=org_id,
            connector_id=connector_id,
            platform=platform,
            idempotency_key=idempotency_key,
            incident_id=incident_id,
            action=action,
            external_user_id=external_user_id,
            callback_received_at=callback_received_at,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def reserve(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        platform: str,
        idempotency_key: str,
        incident_id: uuid.UUID,
        action: str,
        external_user_id: str,
        callback_received_at: datetime,
    ) -> tuple[NativeActionInvocation, bool]:
        existing = await NativeActionInvocationRepo.get_by_key(
            db, org_id, connector_id, idempotency_key
        )
        if existing is not None:
            return existing, False
        try:
            async with db.begin_nested():
                row = await NativeActionInvocationRepo.create(
                    db,
                    org_id,
                    connector_id=connector_id,
                    platform=platform,
                    idempotency_key=idempotency_key,
                    incident_id=incident_id,
                    action=action,
                    external_user_id=external_user_id,
                    callback_received_at=callback_received_at,
                )
            return row, True
        except IntegrityError:
            existing = await NativeActionInvocationRepo.get_by_key(
                db, org_id, connector_id, idempotency_key
            )
            if existing is None:
                raise
            return existing, False

    @staticmethod
    async def finish(
        db: AsyncSession,
        invocation: NativeActionInvocation,
        *,
        status: str,
        actor_user_id: uuid.UUID | None = None,
        result_status: str | None = None,
        error_code: str | None = None,
        session_id: uuid.UUID | None = None,
    ) -> NativeActionInvocation:
        invocation.status = status
        invocation.actor_user_id = actor_user_id
        invocation.result_status = result_status
        invocation.error_code = error_code
        invocation.session_id = session_id
        invocation.completed_at = datetime.now(timezone.utc)
        invocation.updated_at = invocation.completed_at
        await db.flush()
        return invocation


class OrganizationRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        name: str,
        slug: str | None = None,
        branding: dict | None = None,
    ) -> Organization:
        # One workspace per instance (O-11): the first is the only one.
        if await db.scalar(select(func.count()).select_from(Organization)):
            raise ValueError(
                "OpsMender runs one workspace per instance, and it already exists."
            )
        org = Organization(
            name=name, slug=slug or name.lower().replace(" ", "-"), branding=branding
        )
        db.add(org)
        await db.flush()
        return org

    @staticmethod
    async def get_by_id(db: AsyncSession, org_id: uuid.UUID) -> Organization | None:
        return await db.get(Organization, org_id)

    @staticmethod
    async def get_by_slug(db: AsyncSession, slug: str) -> Organization | None:
        stmt = select(Organization).where(Organization.slug == slug)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def list_all(db: AsyncSession) -> Sequence[Organization]:
        result = await db.execute(select(Organization).order_by(Organization.name))
        return result.scalars().all()

    @staticmethod
    async def count(db: AsyncSession) -> int:
        result = await db.execute(select(func.count()).select_from(Organization))
        return int(result.scalar_one())

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str | None = None,
        slug: str | None = None,
        branding: dict | None = None,
        mfa_required: bool | None = None,
        notification_dedup_window_minutes: int | None = None,
        alert_grouping_default: bool | None = None,
        slack_incident_channels_enabled: bool | None = None,
    ) -> Organization | None:
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if slug is not None:
            values["slug"] = slug
        if branding is not None:
            values["branding"] = branding
        if mfa_required is not None:
            values["mfa_required"] = mfa_required
        if notification_dedup_window_minutes is not None:
            values["notification_dedup_window_minutes"] = (
                notification_dedup_window_minutes
            )
        if alert_grouping_default is not None:
            values["alert_grouping_default"] = alert_grouping_default
        if slack_incident_channels_enabled is not None:
            values["slack_incident_channels_enabled"] = slack_incident_channels_enabled

        if not values:
            return await OrganizationRepo.get_by_id(db, org_id)

        stmt = update(Organization).where(Organization.id == org_id).values(**values)
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await OrganizationRepo.get_by_id(db, org_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID) -> bool:
        org = await OrganizationRepo.get_by_id(db, org_id)
        if org is None:
            return False
        await db.delete(org)
        await db.flush()
        return True


class OrgEmailSettingsRepo:
    @staticmethod
    async def get_for_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> OrgEmailSettings | None:
        return (
            await db.execute(
                select(OrgEmailSettings).where(OrgEmailSettings.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        host: str,
        port: int,
        security: str,
        username: str | None,
        password_encrypted: str | None,
        from_name: str | None,
        from_address: str,
    ) -> OrgEmailSettings:
        row = await OrgEmailSettingsRepo.get_for_org(db, org_id)
        if row is None:
            row = OrgEmailSettings(org_id=org_id)
            db.add(row)
        row.host = host
        row.port = port
        row.security = security
        row.username = username
        if password_encrypted is not None:
            row.password_encrypted = password_encrypted or None
        row.from_name = from_name
        row.from_address = from_address
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID) -> bool:
        row = await OrgEmailSettingsRepo.get_for_org(db, org_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


class OrgVoiceSettingsRepo:
    @staticmethod
    async def get_for_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> OrgVoiceSettings | None:
        return (
            await db.execute(
                select(OrgVoiceSettings).where(OrgVoiceSettings.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        account_sid: str | None,
        auth_token_encrypted: str | None,
        sms_from_number: str | None,
        voice_from_number: str | None,
        enabled: bool,
    ) -> OrgVoiceSettings:
        row = await OrgVoiceSettingsRepo.get_for_org(db, org_id)
        if row is None:
            row = OrgVoiceSettings(org_id=org_id)
            db.add(row)
        row.account_sid = account_sid or None
        if auth_token_encrypted is not None:
            row.auth_token_encrypted = auth_token_encrypted or None
        row.sms_from_number = sms_from_number or None
        row.voice_from_number = voice_from_number or None
        row.enabled = enabled
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID) -> bool:
        row = await OrgVoiceSettingsRepo.get_for_org(db, org_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


class ReportScheduleRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        cadence: str,
        recipients: list[str],
        filters: dict,
        format: str,
        next_run_at: datetime,
        enabled: bool = True,
    ) -> ReportSchedule:
        row = ReportSchedule(
            org_id=org_id,
            name=name,
            cadence=cadence,
            recipients=recipients,
            filters=filters,
            format=format,
            next_run_at=next_run_at,
            enabled=enabled,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, schedule_id: uuid.UUID
    ) -> ReportSchedule | None:
        return (
            await db.execute(
                select(ReportSchedule).where(
                    ReportSchedule.id == schedule_id,
                    ReportSchedule.org_id == org_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_for_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[ReportSchedule]:
        return (
            (
                await db.execute(
                    select(ReportSchedule)
                    .where(ReportSchedule.org_id == org_id)
                    .order_by(ReportSchedule.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

    @staticmethod
    async def list_due(db: AsyncSession, *, now: datetime) -> Sequence[ReportSchedule]:
        return (
            (
                await db.execute(
                    select(ReportSchedule)
                    .where(
                        ReportSchedule.enabled.is_(True),
                        ReportSchedule.next_run_at <= now,
                    )
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )

    @staticmethod
    async def update(
        db: AsyncSession,
        row: ReportSchedule,
        **values,
    ) -> ReportSchedule:
        for key, value in values.items():
            if value is not None:
                setattr(row, key, value)
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, schedule_id: uuid.UUID
    ) -> bool:
        row = await ReportScheduleRepo.get_by_id(db, org_id, schedule_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


AUTH_UNSET = object()

# Real calls in a row whose credential the provider rejects before a
# connector reads error (M1-190). One refusal can be a token rotated while a
# call was in flight, or a sign-in front door's passing refusal; three
# separate calls with no success between them is the credential.
AUTH_FAILURE_LIMIT = 3


class IntegrationConnectorRepo:
    @staticmethod
    def _encrypt_auth(auth: dict[str, Any] | None) -> str | None:
        if not auth:
            return None
        from backend.auth.secrets import encrypt_secret

        return encrypt_secret(json.dumps(auth, sort_keys=True, separators=(",", ":")))

    @staticmethod
    def decrypt_auth(row: IntegrationConnector) -> dict[str, Any]:
        if not row.auth_encrypted:
            return {}
        from backend.auth.secrets import decrypt_secret

        value = json.loads(decrypt_secret(row.auth_encrypted))
        return value if isinstance(value, dict) else {}

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        kind: str,
        name: str,
        base_url: str | None,
        auth_type: str,
        auth: dict[str, Any] | None,
        config: dict[str, Any],
        is_enabled: bool,
    ) -> IntegrationConnector:
        row = IntegrationConnector(
            org_id=org_id,
            kind=kind,
            name=name,
            base_url=base_url,
            auth_type=auth_type,
            auth_encrypted=IntegrationConnectorRepo._encrypt_auth(auth),
            config=config,
            is_enabled=is_enabled,
            status="configured" if is_enabled else "disabled",
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_id(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
    ) -> IntegrationConnector | None:
        return (
            await db.execute(
                select(IntegrationConnector).where(
                    IntegrationConnector.id == connector_id,
                    IntegrationConnector.org_id == org_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_id_unscoped(
        db: AsyncSession,
        connector_id: uuid.UUID,
    ) -> IntegrationConnector | None:
        return await db.get(IntegrationConnector, connector_id)

    @staticmethod
    async def get_by_name(
        db: AsyncSession,
        org_id: uuid.UUID,
        name: str,
    ) -> IntegrationConnector | None:
        return (
            await db.execute(
                select(IntegrationConnector).where(
                    IntegrationConnector.org_id == org_id,
                    IntegrationConnector.name == name,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_for_org(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        enabled_only: bool = False,
        kind: str | None = None,
    ) -> Sequence[IntegrationConnector]:
        stmt = (
            select(IntegrationConnector)
            .where(IntegrationConnector.org_id == org_id)
            .order_by(IntegrationConnector.kind, IntegrationConnector.name)
        )
        if enabled_only:
            stmt = stmt.where(IntegrationConnector.is_enabled.is_(True))
        if kind is not None:
            stmt = stmt.where(IntegrationConnector.kind == kind)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        row: IntegrationConnector,
        *,
        kind: str,
        name: str,
        base_url: str | None,
        auth_type: str,
        auth: dict[str, Any] | None | object = AUTH_UNSET,
        config: dict[str, Any],
        is_enabled: bool,
    ) -> IntegrationConnector:
        row.kind = kind
        row.name = name
        row.base_url = base_url
        row.auth_type = auth_type
        if auth is not AUTH_UNSET:
            row.auth_encrypted = IntegrationConnectorRepo._encrypt_auth(
                auth if isinstance(auth, dict) else None
            )
        row.config = config
        row.is_enabled = is_enabled
        enabled_again = is_enabled and row.status == "disabled"
        row.status = (
            "disabled"
            if not is_enabled
            else "configured"
            if row.status == "disabled"
            else row.status
        )
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        if enabled_again:
            # Not tested since, and what calls counted before it was
            # disabled starts again (M1-190).
            await IntegrationConnectorRepo._write_health(
                db,
                row,
                status="configured",
                last_error=None,
                last_checked_at=None,
                auth_failures=0,
            )
        return row

    @staticmethod
    async def _write_health(
        db: AsyncSession, row: IntegrationConnector, **values: Any
    ) -> None:
        """Store exactly these health values (M1-190), as one UPDATE of
        the stored row rather than as changes to the loaded one: the ORM
        leaves out a column set to the value it was loaded with, and real
        calls may have changed the stored count, status or error since.
        The loaded row is kept in step for the response."""
        await db.flush()
        await db.execute(
            update(IntegrationConnector)
            .where(
                IntegrationConnector.id == row.id,
                IntegrationConnector.org_id == row.org_id,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        for name, value in values.items():
            set_committed_value(row, name, value)

    @staticmethod
    async def mark_status(
        db: AsyncSession,
        row: IntegrationConnector,
        *,
        status: str,
        error: str | None,
    ) -> None:
        now = datetime.now(timezone.utc)
        # A Test judges the connector as it is now; real calls count again
        # from here (M1-190).
        await IntegrationConnectorRepo._write_health(
            db,
            row,
            status=status,
            last_error=error,
            last_checked_at=now,
            updated_at=now,
            auth_failures=0,
        )

    @staticmethod
    async def reset_health(db: AsyncSession, row: IntegrationConnector) -> None:
        """Health no longer known: the connector now signs in somewhere else,
        another way or with other credentials than were tested (M1-190).
        It reads configured, saved but not tested, as a new connector does,
        until its next Test; a disabled one stays so."""
        await IntegrationConnectorRepo._write_health(
            db,
            row,
            status="disabled" if row.status == "disabled" else "configured",
            last_error=None,
            last_checked_at=None,
            auth_failures=0,
        )

    @staticmethod
    async def note_rejected_credential(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        reason: str,
    ) -> None:
        """Count a real call whose credential the provider rejected; at
        ``AUTH_FAILURE_LIMIT`` in a row the connector reads error (M1-190).

        One UPDATE that adds to the stored count, so calls failing at the
        same time each count."""
        from backend.agent.hygiene import redact_value

        model = IntegrationConnector
        count = model.auth_failures + 1
        reached = count >= AUTH_FAILURE_LIMIT
        # The provider wrote the answer: a token it echoes back is masked,
        # as in a tool result, before the text is cut short (M1-150).
        cause = " ".join(redact_value(str(reason or ""))[0].split())[:200]
        cause = cause or "HTTP 401"
        message = (
            literal("The provider rejected the credential in ")
            + cast(count, String)
            + literal(
                f" calls in a row (last: {cause}). Check the credential, "
                "and press Test once it is fixed."
            )
        )
        now = literal(datetime.now(timezone.utc), DateTime(timezone=True))
        await db.execute(
            update(model)
            .where(
                model.id == connector_id,
                model.org_id == org_id,
                model.is_enabled.is_(True),
            )
            .values(
                auth_failures=count,
                status=case((reached, literal("error")), else_=model.status),
                last_error=case((reached, message), else_=model.last_error),
                last_checked_at=case((reached, now), else_=model.last_checked_at),
            )
            .execution_options(synchronize_session=False)
        )

    @staticmethod
    async def note_accepted_credential(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
    ) -> None:
        """A real call succeeded: the count starts again (M1-190). An error
        that rejected calls wrote is cleared to configured, since the provider
        took the credential again but only a Test proves the rest; an error
        a Test wrote stays. A count at the limit means the last error is the
        one rejected calls wrote: a Test, a save that resets health and
        enabling again all set the count to zero when they write theirs."""
        model = IntegrationConnector
        written = model.auth_failures >= AUTH_FAILURE_LIMIT
        ours = and_(written, model.status == "error")
        await db.execute(
            update(model)
            .where(
                model.id == connector_id,
                model.org_id == org_id,
                model.auth_failures > 0,
            )
            .values(
                auth_failures=0,
                status=case((ours, literal("configured")), else_=model.status),
                last_error=case((written, null()), else_=model.last_error),
            )
            .execution_options(synchronize_session=False)
        )

    @staticmethod
    async def delete(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
    ) -> bool:
        row = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


class TicketSyncStateRepo:
    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        connector_id: uuid.UUID,
        incident_id: uuid.UUID,
        external_ticket_id: str,
        external_ticket_url: str | None,
        status_map: dict[str, Any],
        sync_direction: str = "outbound",
    ) -> TicketSyncState:
        row = (
            await db.execute(
                select(TicketSyncState).where(
                    TicketSyncState.org_id == org_id,
                    TicketSyncState.integration_connector_id == connector_id,
                    TicketSyncState.incident_id == incident_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = TicketSyncState(
                org_id=org_id,
                integration_connector_id=connector_id,
                incident_id=incident_id,
                external_ticket_id=external_ticket_id,
                external_ticket_url=external_ticket_url,
                status_map=dict(status_map),
                sync_direction=sync_direction,
            )
            db.add(row)
        else:
            row.external_ticket_id = external_ticket_id
            row.external_ticket_url = external_ticket_url
            row.status_map = dict(status_map)
            row.sync_direction = sync_direction
            row.last_synced_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def list_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
    ) -> Sequence[TicketSyncState]:
        return (
            (
                await db.execute(
                    select(TicketSyncState).where(
                        TicketSyncState.org_id == org_id,
                        TicketSyncState.incident_id == incident_id,
                    )
                )
            )
            .scalars()
            .all()
        )

    @staticmethod
    async def get_by_external_ticket(
        db: AsyncSession,
        org_id: uuid.UUID,
        connector_id: uuid.UUID,
        external_ticket_id: str,
    ) -> TicketSyncState | None:
        return (
            await db.execute(
                select(TicketSyncState).where(
                    TicketSyncState.org_id == org_id,
                    TicketSyncState.integration_connector_id == connector_id,
                    TicketSyncState.external_ticket_id == external_ticket_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def mark_synced(
        db: AsyncSession,
        row: TicketSyncState,
        *,
        direction: str,
        internal_status: str | None = None,
    ) -> None:
        row.sync_direction = direction
        row.last_synced_at = datetime.now(timezone.utc)
        if internal_status is not None:
            row.last_synced_status = internal_status
        await db.flush()

    @staticmethod
    async def update_status_map_for_connector(
        db: AsyncSession,
        connector_id: uuid.UUID,
        status_map: dict[str, Any],
    ) -> None:
        await db.execute(
            update(TicketSyncState)
            .where(TicketSyncState.integration_connector_id == connector_id)
            .values(status_map=dict(status_map))
        )
        await db.flush()


class IncidentIntegrationLinkRepo:
    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        connector_id: uuid.UUID,
        reference_type: str,
        external_id: str,
        url: str,
        title: str | None,
        reference_meta: dict[str, Any] | None = None,
    ) -> IncidentIntegrationLink | None:
        incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
        connector = await IntegrationConnectorRepo.get_by_id(db, org_id, connector_id)
        if incident is None or connector is None:
            return None
        row = (
            await db.execute(
                select(IncidentIntegrationLink).where(
                    IncidentIntegrationLink.org_id == org_id,
                    IncidentIntegrationLink.incident_id == incident_id,
                    IncidentIntegrationLink.connector_id == connector_id,
                    IncidentIntegrationLink.reference_type == reference_type,
                    IncidentIntegrationLink.external_id == external_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = IncidentIntegrationLink(
                org_id=org_id,
                incident_id=incident_id,
                connector_id=connector_id,
                reference_type=reference_type,
                external_id=external_id,
                url=url,
                title=title,
                reference_meta=reference_meta or {},
            )
            db.add(row)
        else:
            row.url = url
            row.title = title
            row.reference_meta = reference_meta or {}
        await db.flush()
        return row

    @staticmethod
    async def list_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
    ) -> Sequence[IncidentIntegrationLink]:
        return (
            (
                await db.execute(
                    select(IncidentIntegrationLink)
                    .where(
                        IncidentIntegrationLink.org_id == org_id,
                        IncidentIntegrationLink.incident_id == incident_id,
                    )
                    .order_by(IncidentIntegrationLink.created_at)
                )
            )
            .scalars()
            .all()
        )


class OrganizationDomainRepo:
    @staticmethod
    def normalize(domain: str) -> str:
        """Strip scheme/port and lowercase. Hostnames are case-insensitive."""
        d = domain.strip().lower()
        # Drop scheme if a full URL was pasted in.
        if "://" in d:
            d = d.split("://", 1)[1]
        # Drop path.
        d = d.split("/", 1)[0]
        # Drop port (Host header may include it; lookups must match the bare host).
        if ":" in d:
            d = d.split(":", 1)[0]
        return d

    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        domain: str,
        is_primary: bool = False,
        verified: bool = True,
    ) -> OrganizationDomain:
        row = OrganizationDomain(
            org_id=org_id,
            domain=OrganizationDomainRepo.normalize(domain),
            is_primary=is_primary,
            verified=verified,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def list_for_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[OrganizationDomain]:
        stmt = (
            select(OrganizationDomain)
            .where(OrganizationDomain.org_id == org_id)
            .order_by(
                OrganizationDomain.is_primary.desc(), OrganizationDomain.created_at
            )
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def get_by_id(
        db: AsyncSession, domain_id: uuid.UUID
    ) -> OrganizationDomain | None:
        return await db.get(OrganizationDomain, domain_id)

    @staticmethod
    async def find_by_host(db: AsyncSession, host: str) -> OrganizationDomain | None:
        normalized = OrganizationDomainRepo.normalize(host)
        if not normalized:
            return None
        stmt = select(OrganizationDomain).where(
            OrganizationDomain.domain == normalized,
            OrganizationDomain.verified.is_(True),
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def delete(db: AsyncSession, domain_id: uuid.UUID) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(OrganizationDomain).where(OrganizationDomain.id == domain_id)
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0

    @staticmethod
    async def set_primary(
        db: AsyncSession, *, org_id: uuid.UUID, domain_id: uuid.UUID
    ) -> OrganizationDomain | None:
        # Clear existing primary, then set the chosen one.
        await db.execute(
            update(OrganizationDomain)
            .where(OrganizationDomain.org_id == org_id)
            .values(is_primary=False)
        )
        result = await db.execute(
            update(OrganizationDomain)
            .where(
                OrganizationDomain.id == domain_id,
                OrganizationDomain.org_id == org_id,
            )
            .values(is_primary=True)
        )
        if not result.rowcount:
            return None
        await db.flush()
        return await OrganizationDomainRepo.get_by_id(db, domain_id)


class OrgSSOConfigRepo:
    @staticmethod
    async def get_for_org(db: AsyncSession, org_id: uuid.UUID) -> OrgSSOConfig | None:
        stmt = select(OrgSSOConfig).where(OrgSSOConfig.org_id == org_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        provider: str,
        discovery_url: str,
        client_id: str,
        client_secret_encrypted: str,
        is_active: bool = True,
        scopes: str = "openid email profile",
        email_claim: str = "email",
        name_claim: str = "name",
        default_role: str = "viewer",
        allowed_email_domains: str | None = None,
    ) -> OrgSSOConfig:
        existing = await OrgSSOConfigRepo.get_for_org(db, org_id)
        if existing is None:
            row = OrgSSOConfig(
                org_id=org_id,
                provider=provider,
                discovery_url=discovery_url,
                client_id=client_id,
                client_secret_encrypted=client_secret_encrypted,
                is_active=is_active,
                scopes=scopes,
                email_claim=email_claim,
                name_claim=name_claim,
                default_role=default_role,
                allowed_email_domains=allowed_email_domains,
            )
            db.add(row)
            await db.flush()
            return row

        existing.provider = provider
        existing.discovery_url = discovery_url
        existing.client_id = client_id
        # Only overwrite the encrypted secret when caller actually passed a new one.
        if client_secret_encrypted:
            existing.client_secret_encrypted = client_secret_encrypted
        existing.is_active = is_active
        existing.scopes = scopes
        existing.email_claim = email_claim
        existing.name_claim = name_claim
        existing.default_role = default_role
        existing.allowed_email_domains = allowed_email_domains
        await db.flush()
        return existing

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(OrgSSOConfig).where(OrgSSOConfig.org_id == org_id)
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0


class OrgSAMLConfigRepo:
    """Per-org SAML 2.0 SP configuration (Sprint 30)."""

    @staticmethod
    async def get_for_org(db: AsyncSession, org_id: uuid.UUID) -> OrgSAMLConfig | None:
        stmt = select(OrgSAMLConfig).where(OrgSAMLConfig.org_id == org_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        idp_metadata_url: str | None = None,
        idp_metadata_xml: str | None = None,
        is_active: bool = True,
        email_attribute: str = (
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress"
        ),
        name_attribute: str = (
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name"
        ),
        default_role: str = "viewer",
        allowed_email_domains: str | None = None,
        want_assertions_signed: bool = True,
        want_response_signed: bool = True,
    ) -> OrgSAMLConfig:
        if bool(idp_metadata_url) == bool(idp_metadata_xml):
            raise ValueError(
                "Provide exactly one of idp_metadata_url or idp_metadata_xml"
            )

        existing = await OrgSAMLConfigRepo.get_for_org(db, org_id)
        if existing is None:
            row = OrgSAMLConfig(
                org_id=org_id,
                idp_metadata_url=idp_metadata_url,
                idp_metadata_xml=idp_metadata_xml,
                is_active=is_active,
                email_attribute=email_attribute,
                name_attribute=name_attribute,
                default_role=default_role,
                allowed_email_domains=allowed_email_domains,
                want_assertions_signed=want_assertions_signed,
                want_response_signed=want_response_signed,
            )
            db.add(row)
            await db.flush()
            return row

        existing.idp_metadata_url = idp_metadata_url
        existing.idp_metadata_xml = idp_metadata_xml
        existing.is_active = is_active
        existing.email_attribute = email_attribute
        existing.name_attribute = name_attribute
        existing.default_role = default_role
        existing.allowed_email_domains = allowed_email_domains
        existing.want_assertions_signed = want_assertions_signed
        existing.want_response_signed = want_response_signed
        await db.flush()
        return existing

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(OrgSAMLConfig).where(OrgSAMLConfig.org_id == org_id)
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0


# ---------------------------------------------------------------------------
# Paging (Sprint 33)
# ---------------------------------------------------------------------------


class TeamRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        slug: str,
        description: str | None = None,
        created_by: uuid.UUID | None = None,
    ) -> Team:
        team = Team(
            org_id=org_id,
            name=name,
            slug=slug,
            description=description,
            created_by=created_by,
        )
        db.add(team)
        await db.flush()
        return team

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID
    ) -> Team | None:
        return (
            await db.execute(
                select(Team).where(Team.id == team_id, Team.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(db: AsyncSession, org_id: uuid.UUID) -> Sequence[Team]:
        stmt = select(Team).where(Team.org_id == org_id).order_by(Team.name)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        team_id: uuid.UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        description_provided: bool = False,
    ) -> Team | None:
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if description_provided:
            values["description"] = description
        if not values:
            return await TeamRepo.get_by_id(db, org_id, team_id)
        stmt = (
            update(Team)
            .where(Team.org_id == org_id, Team.id == team_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await TeamRepo.get_by_id(db, org_id, team_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID) -> bool:
        team = await TeamRepo.get_by_id(db, org_id, team_id)
        if team is None:
            return False
        await db.delete(team)
        await db.flush()
        return True

    @staticmethod
    async def add_member(
        db: AsyncSession,
        org_id: uuid.UUID,
        team_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        role: str = "member",
    ) -> TeamMember:
        member = TeamMember(org_id=org_id, team_id=team_id, user_id=user_id, role=role)
        db.add(member)
        await db.flush()
        return member

    @staticmethod
    async def remove_member(
        db: AsyncSession,
        org_id: uuid.UUID,
        team_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(TeamMember).where(
            TeamMember.org_id == org_id,
            TeamMember.team_id == team_id,
            TeamMember.user_id == user_id,
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0

    @staticmethod
    async def list_members(
        db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID
    ) -> Sequence[TeamMember]:
        stmt = (
            select(TeamMember)
            .where(TeamMember.org_id == org_id, TeamMember.team_id == team_id)
            .order_by(TeamMember.added_at)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def is_member(
        db: AsyncSession,
        org_id: uuid.UUID,
        team_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        """True when ``user_id`` is on ``team_id`` within ``org_id``."""
        stmt = select(TeamMember.id).where(
            TeamMember.org_id == org_id,
            TeamMember.team_id == team_id,
            TeamMember.user_id == user_id,
        )
        return (await db.execute(stmt)).first() is not None

    @staticmethod
    async def team_ids_for_user(
        db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> set[uuid.UUID]:
        stmt = select(TeamMember.team_id).where(
            TeamMember.org_id == org_id,
            TeamMember.user_id == user_id,
        )
        return set((await db.execute(stmt)).scalars().all())


def _intake_secret_columns(raw: str) -> dict[str, str]:
    """What a service keeps of its intake URL's secret: the SHA-256 hash that
    ingest_tokens also uses, and the first eight characters as a hint."""
    return {
        "intake_token_hash": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "intake_token_hint": raw[:8],
    }


class ServiceRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID,
        name: str,
        slug: str,
        description: str | None = None,
        priority: str = "P2",
        alert_grouping: str = "inherit",
        intake_token: str | None = None,
        mcp_server_ids: list[str] | None = None,
        model_config_ids: list[str] | None = None,
        allowed_integration_connector_ids: list[str] | None = None,
        integration_action_overrides: dict | None = None,
        ai_default_tier: int | None = None,
        external_refs: dict | None = None,
        is_active: bool = True,
    ) -> Service:
        service = Service(
            org_id=org_id,
            team_id=team_id,
            name=name,
            slug=slug,
            description=description,
            priority=priority,
            alert_grouping=alert_grouping,
            **(_intake_secret_columns(intake_token) if intake_token else {}),
            mcp_server_ids=mcp_server_ids or [],
            model_config_ids=model_config_ids or [],
            allowed_integration_connector_ids=allowed_integration_connector_ids or [],
            integration_action_overrides=integration_action_overrides or {},
            ai_default_tier=ai_default_tier,
            external_refs=external_refs,
            is_active=is_active,
        )
        db.add(service)
        await db.flush()
        return service

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID
    ) -> Service | None:
        return (
            await db.execute(
                select(Service).where(
                    Service.id == service_id, Service.org_id == org_id
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_slug(
        db: AsyncSession, org_id: uuid.UUID, slug: str
    ) -> Service | None:
        return (
            await db.execute(
                select(Service).where(Service.org_id == org_id, Service.slug == slug)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def get_by_intake_token(
        db: AsyncSession, intake_token: str
    ) -> Service | None:
        """The service whose intake URL carries *intake_token*."""
        token_hash = _intake_secret_columns(intake_token)["intake_token_hash"]
        return (
            await db.execute(
                select(Service).where(Service.intake_token_hash == token_hash)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID | None = None,
    ) -> Sequence[Service]:
        stmt = select(Service).where(Service.org_id == org_id)
        if team_id is not None:
            stmt = stmt.where(Service.team_id == team_id)
        stmt = stmt.order_by(Service.name)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        service_id: uuid.UUID,
        *,
        team_id: uuid.UUID | None = None,
        name: str | None = None,
        description: str | None = None,
        description_provided: bool = False,
        priority: str | None = None,
        alert_grouping: str | None = None,
        intake_token: str | None = None,
        mcp_server_ids: list[str] | None = None,
        mcp_server_ids_provided: bool = False,
        model_config_ids: list[str] | None = None,
        model_config_ids_provided: bool = False,
        allowed_integration_connector_ids: list[str] | None = None,
        allowed_integration_connector_ids_provided: bool = False,
        integration_action_overrides: dict | None = None,
        integration_action_overrides_provided: bool = False,
        ai_default_tier: int | None = None,
        ai_default_tier_provided: bool = False,
        external_refs: dict | None = None,
        external_refs_provided: bool = False,
        is_active: bool | None = None,
    ) -> Service | None:
        values: dict[str, Any] = {}
        if team_id is not None:
            values["team_id"] = team_id
        if name is not None:
            values["name"] = name
        if description_provided:
            values["description"] = description
        if priority is not None:
            values["priority"] = priority
        if alert_grouping is not None:
            values["alert_grouping"] = alert_grouping
        if intake_token is not None:
            values.update(_intake_secret_columns(intake_token))
        if mcp_server_ids_provided:
            values["mcp_server_ids"] = mcp_server_ids or []
        if model_config_ids_provided:
            values["model_config_ids"] = model_config_ids or []
        if allowed_integration_connector_ids_provided:
            values["allowed_integration_connector_ids"] = (
                allowed_integration_connector_ids or []
            )
        if integration_action_overrides_provided:
            values["integration_action_overrides"] = integration_action_overrides or {}
        if ai_default_tier_provided:
            values["ai_default_tier"] = ai_default_tier
        if external_refs_provided:
            values["external_refs"] = external_refs
        if is_active is not None:
            values["is_active"] = is_active
        if not values:
            return await ServiceRepo.get_by_id(db, org_id, service_id)
        stmt = (
            update(Service)
            .where(Service.org_id == org_id, Service.id == service_id)
            .values(**values)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await ServiceRepo.get_by_id(db, org_id, service_id)

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID
    ) -> bool:
        svc = await ServiceRepo.get_by_id(db, org_id, service_id)
        if svc is None:
            return False
        # A deleted service's intake URLs must stop working (KI-044); the
        # tokens stay, revoked, so their delivery logs keep their history.
        await db.execute(
            update(IngestToken)
            .where(IngestToken.org_id == org_id)
            .where(IngestToken.service_id == service_id)
            .values(is_active=False)
        )
        await db.delete(svc)
        await db.flush()
        return True

    @staticmethod
    async def attach_roster(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID,
        roster_id: uuid.UUID,
        level: int = 1,
    ) -> ServiceRoster:
        link = ServiceRoster(
            org_id=org_id,
            service_id=service_id,
            roster_id=roster_id,
            level=level,
        )
        db.add(link)
        await db.flush()
        return link

    @staticmethod
    async def list_rosters_for_service(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID
    ) -> Sequence[ServiceRoster]:
        stmt = (
            select(ServiceRoster)
            .where(
                ServiceRoster.org_id == org_id,
                ServiceRoster.service_id == service_id,
            )
            .order_by(ServiceRoster.level)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def detach_roster(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID,
        roster_id: uuid.UUID,
    ) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(ServiceRoster).where(
            ServiceRoster.org_id == org_id,
            ServiceRoster.service_id == service_id,
            ServiceRoster.roster_id == roster_id,
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0


class RosterRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID,
        name: str,
        anchor_date,
        description: str | None = None,
        time_zone: str = "UTC",
        pattern: str = "weekly",
        pattern_length: int = 7,
        coverage_start_time: str = "09:00",
        coverage_end_time: str = "17:00",
        handoff_time: str = "09:00",
        handoff_day: str | None = None,
        is_active: bool = True,
    ) -> Roster:
        roster = Roster(
            org_id=org_id,
            team_id=team_id,
            name=name,
            description=description,
            time_zone=time_zone,
            pattern=pattern,
            pattern_length=pattern_length,
            coverage_start_time=coverage_start_time,
            coverage_end_time=coverage_end_time,
            handoff_time=handoff_time,
            handoff_day=handoff_day,
            anchor_date=anchor_date,
            is_active=is_active,
        )
        db.add(roster)
        await db.flush()
        return roster

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, roster_id: uuid.UUID
    ) -> Roster | None:
        return (
            await db.execute(
                select(Roster).where(Roster.id == roster_id, Roster.org_id == org_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID | None = None,
    ) -> Sequence[Roster]:
        stmt = select(Roster).where(Roster.org_id == org_id)
        if team_id is not None:
            stmt = stmt.where(Roster.team_id == team_id)
        stmt = stmt.order_by(Roster.name)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        roster_id: uuid.UUID,
        **fields: Any,
    ) -> Roster | None:
        if not fields:
            return await RosterRepo.get_by_id(db, org_id, roster_id)
        stmt = (
            update(Roster)
            .where(Roster.org_id == org_id, Roster.id == roster_id)
            .values(**fields)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await RosterRepo.get_by_id(db, org_id, roster_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, roster_id: uuid.UUID) -> bool:
        roster = await RosterRepo.get_by_id(db, org_id, roster_id)
        if roster is None:
            return False
        await db.delete(roster)
        await db.flush()
        return True

    @staticmethod
    async def add_member(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        roster_id: uuid.UUID,
        user_id: uuid.UUID,
        position_index: int,
    ) -> RosterMember:
        """Add a member. Someone removed earlier gets their old place back;
        a new member's place goes after every existing one, removed places
        included, when ``position_index`` is already taken by one."""
        places = (
            (
                await db.execute(
                    select(RosterMember).where(
                        RosterMember.org_id == org_id,
                        RosterMember.roster_id == roster_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        earlier = next((p for p in places if p.user_id == user_id), None)
        if earlier is not None and earlier.removed_at is not None:
            earlier.removed_at = None
            earlier.added_at = datetime.now(timezone.utc)
            await db.flush()
            return earlier
        if any(p.position_index == position_index and p.removed_at for p in places):
            position_index = max(p.position_index for p in places) + 1
        m = RosterMember(
            org_id=org_id,
            roster_id=roster_id,
            user_id=user_id,
            position_index=position_index,
        )
        db.add(m)
        await db.flush()
        return m

    @staticmethod
    async def remove_user_everywhere(db: AsyncSession, user_id: uuid.UUID) -> int:
        """Take a user off every Roster (deactivation, demotion to Viewer), so
        they stop paging and don't block deletion. Their places stay in the
        rotation (O-03). Returns the number of memberships removed."""
        result = await db.execute(
            update(RosterMember)
            .where(RosterMember.user_id == user_id, RosterMember.removed_at.is_(None))
            .values(removed_at=datetime.now(timezone.utc))
        )
        await db.flush()
        return result.rowcount or 0

    @staticmethod
    async def list_rotation(
        db: AsyncSession, org_id: uuid.UUID, roster_id: uuid.UUID
    ) -> tuple[Sequence[RosterMember], set[uuid.UUID]]:
        """Every place in a Roster's rotation, removed ones included, and the
        people among them who can't be paged: removed, deactivated or deleted."""
        rows = (
            await db.execute(
                select(RosterMember, User.is_active, User.deleted_at)
                .join(User, User.id == RosterMember.user_id)
                .where(
                    RosterMember.org_id == org_id, RosterMember.roster_id == roster_id
                )
                .order_by(RosterMember.position_index)
            )
        ).all()
        unavailable = {
            member.user_id
            for member, is_active, deleted_at in rows
            if member.removed_at is not None or not is_active or deleted_at is not None
        }
        return [row[0] for row in rows], unavailable

    @staticmethod
    async def roster_names_for_user(
        db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, str]]:
        """The Rosters a user is a current member of, by name."""
        rows = await db.execute(
            select(Roster.id, Roster.name)
            .join(RosterMember, RosterMember.roster_id == Roster.id)
            .where(
                Roster.org_id == org_id,
                RosterMember.user_id == user_id,
                RosterMember.removed_at.is_(None),
            )
            .order_by(Roster.name)
        )
        return [(row[0], row[1]) for row in rows]

    @staticmethod
    async def list_members(
        db: AsyncSession,
        org_id: uuid.UUID,
        roster_id: uuid.UUID,
        *,
        active_only: bool = False,
    ) -> Sequence[RosterMember]:
        """List roster members. With ``active_only`` deactivated / soft-deleted
        users are excluded - used for on-call resolution + paging so a disabled
        user never resolves as on-call or gets paged (their membership row is
        preserved for history)."""
        stmt = select(RosterMember).where(
            RosterMember.org_id == org_id,
            RosterMember.roster_id == roster_id,
            RosterMember.removed_at.is_(None),
        )
        if active_only:
            stmt = stmt.join(User, User.id == RosterMember.user_id).where(
                User.is_active.is_(True), User.deleted_at.is_(None)
            )
        stmt = stmt.order_by(RosterMember.position_index)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def remove_member(
        db: AsyncSession,
        org_id: uuid.UUID,
        roster_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        """Take a member off a Roster. Their place stays in the rotation and
        its shifts pass to the next member (O-03)."""
        stmt = (
            update(RosterMember)
            .where(
                RosterMember.org_id == org_id,
                RosterMember.roster_id == roster_id,
                RosterMember.user_id == user_id,
                RosterMember.removed_at.is_(None),
            )
            .values(removed_at=datetime.now(timezone.utc))
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0

    @staticmethod
    async def reorder_members(
        db: AsyncSession,
        org_id: uuid.UUID,
        roster_id: uuid.UUID,
        *,
        ordered_user_ids: list[uuid.UUID],
    ) -> None:
        """Replace position_index for each listed user. Two-phase to avoid
        running afoul of the (roster_id, position_index) UNIQUE constraint.

        A new order starts the rotation afresh, so the places of removed
        members go with it."""
        from sqlalchemy import delete as sql_delete

        await db.execute(
            sql_delete(RosterMember).where(
                RosterMember.org_id == org_id,
                RosterMember.roster_id == roster_id,
                RosterMember.removed_at.is_not(None),
            )
        )
        members = await RosterRepo.list_members(db, org_id, roster_id)
        # Phase 1: move everyone to a temporary offset to free positions.
        offset = len(members) + 1
        for i, m in enumerate(members):
            m.position_index = offset + i
        await db.flush()
        # Phase 2: set the requested positions.
        index_by_user = {uid: i for i, uid in enumerate(ordered_user_ids)}
        for m in members:
            if m.user_id in index_by_user:
                m.position_index = index_by_user[m.user_id]
        await db.flush()


class RosterOverrideRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        roster_id: uuid.UUID,
        covering_user_id: uuid.UUID,
        starts_at: datetime,
        ends_at: datetime,
        reason: str | None = None,
        created_by: uuid.UUID | None = None,
    ) -> RosterOverride:
        ov = RosterOverride(
            org_id=org_id,
            roster_id=roster_id,
            covering_user_id=covering_user_id,
            starts_at=starts_at,
            ends_at=ends_at,
            reason=reason,
            created_by=created_by,
        )
        db.add(ov)
        await db.flush()
        return ov

    @staticmethod
    async def list_for_roster(
        db: AsyncSession, org_id: uuid.UUID, roster_id: uuid.UUID
    ) -> Sequence[RosterOverride]:
        stmt = (
            select(RosterOverride)
            .where(
                RosterOverride.org_id == org_id,
                RosterOverride.roster_id == roster_id,
            )
            .order_by(RosterOverride.starts_at)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, override_id: uuid.UUID
    ) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(RosterOverride).where(
            RosterOverride.org_id == org_id, RosterOverride.id == override_id
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0


class PriorityRuleRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        name: str,
        condition: dict,
        priority: str,
        rule_index: int = 0,
        response_mode: str | None = None,
        is_active: bool = True,
    ) -> PriorityRule:
        rule = PriorityRule(
            org_id=org_id,
            name=name,
            condition=condition,
            priority=priority,
            rule_index=rule_index,
            response_mode=response_mode,
            is_active=is_active,
        )
        db.add(rule)
        await db.flush()
        return rule

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, rule_id: uuid.UUID
    ) -> PriorityRule | None:
        return (
            await db.execute(
                select(PriorityRule).where(
                    PriorityRule.id == rule_id,
                    PriorityRule.org_id == org_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        active_only: bool = False,
    ) -> Sequence[PriorityRule]:
        stmt = select(PriorityRule).where(PriorityRule.org_id == org_id)
        if active_only:
            stmt = stmt.where(PriorityRule.is_active)
        stmt = stmt.order_by(PriorityRule.rule_index)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        rule_id: uuid.UUID,
        **fields: Any,
    ) -> PriorityRule | None:
        if not fields:
            return await PriorityRuleRepo.get_by_id(db, org_id, rule_id)
        stmt = (
            update(PriorityRule)
            .where(PriorityRule.org_id == org_id, PriorityRule.id == rule_id)
            .values(**fields)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await PriorityRuleRepo.get_by_id(db, org_id, rule_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, rule_id: uuid.UUID) -> bool:
        rule = await PriorityRuleRepo.get_by_id(db, org_id, rule_id)
        if rule is None:
            return False
        await db.delete(rule)
        await db.flush()
        return True

    @staticmethod
    async def log_llm_override(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        rule_priority: str,
        llm_priority: str,
        llm_reason: str | None,
    ) -> PriorityLLMOverrideLog:
        row = PriorityLLMOverrideLog(
            org_id=org_id,
            incident_id=incident_id,
            rule_priority=rule_priority,
            llm_priority=llm_priority,
            llm_reason=llm_reason,
        )
        db.add(row)
        await db.flush()
        return row


class IncidentCommentRepo:
    """Operator notes on an incident (v1.2 event/comment UX)."""

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        body: str,
        author_user_id: uuid.UUID | None,
        source: str = "user",
    ) -> IncidentComment:
        row = IncidentComment(
            org_id=org_id,
            incident_id=incident_id,
            body=body,
            author_user_id=author_user_id,
            source=source,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def repoint(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        from_incident_id: uuid.UUID,
        to_incident_id: uuid.UUID,
    ) -> int:
        """Move all comments from one incident to another (incident combine).

        Returns the number of comments moved so the combined timeline reads as
        one coherent story on the primary incident.
        """
        stmt = (
            update(IncidentComment)
            .where(IncidentComment.org_id == org_id)
            .where(IncidentComment.incident_id == from_incident_id)
            .values(incident_id=to_incident_id)
        )
        result = await db.execute(stmt)
        return result.rowcount or 0

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, comment_id: uuid.UUID
    ) -> IncidentComment | None:
        stmt = select(IncidentComment).where(
            IncidentComment.id == comment_id,
            IncidentComment.org_id == org_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def list_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IncidentComment]:
        stmt = (
            select(IncidentComment)
            .where(
                IncidentComment.org_id == org_id,
                IncidentComment.incident_id == incident_id,
            )
            .order_by(IncidentComment.created_at)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def delete(
        db: AsyncSession, org_id: uuid.UUID, comment_id: uuid.UUID
    ) -> bool:
        row = await IncidentCommentRepo.get_by_id(db, org_id, comment_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True


class IncidentAssignmentRepo:
    @staticmethod
    async def get_active(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> IncidentAssignment | None:
        stmt = (
            select(IncidentAssignment)
            .where(
                IncidentAssignment.org_id == org_id,
                IncidentAssignment.incident_id == incident_id,
                IncidentAssignment.released_at.is_(None),
            )
            .order_by(IncidentAssignment.assigned_at.desc())
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await db.execute(stmt)).scalars().first()

    @staticmethod
    async def get_active_for_incidents(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, IncidentAssignment]:
        """Batch variant of ``get_active``: latest active assignment per incident.

        Returns a mapping of incident_id → assignment for the incidents that have
        an active (unreleased) assignment. Rows are ordered newest-first so the
        first row seen for each incident wins.
        """
        if not incident_ids:
            return {}
        stmt = (
            select(IncidentAssignment)
            .where(
                IncidentAssignment.org_id == org_id,
                IncidentAssignment.incident_id.in_(incident_ids),
                IncidentAssignment.released_at.is_(None),
            )
            .order_by(IncidentAssignment.assigned_at.desc())
        )
        result: dict[uuid.UUID, IncidentAssignment] = {}
        for row in (await db.execute(stmt)).scalars().all():
            result.setdefault(row.incident_id, row)
        return result

    @staticmethod
    async def assign(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        assigned_by: str = "manual",
    ) -> IncidentAssignment:
        existing = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
        if existing is not None:
            existing.released_at = datetime.now(timezone.utc)
            await db.flush()
        row = IncidentAssignment(
            org_id=org_id,
            incident_id=incident_id,
            assigned_to=user_id,
            assigned_by=assigned_by,
        )
        db.add(row)
        await db.flush()
        # MTTA: stamp the incident's first-acknowledgment time once. Any
        # assignment (self-ack / chain-ack / takeover) counts as the first
        # human acknowledgment; never overwrite an earlier stamp.
        incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
        if incident is not None and incident.acknowledged_at is None:
            incident.acknowledged_at = row.assigned_at
            await db.flush()
        await SessionRepo.cancel_queued_for_incident(
            db,
            org_id,
            incident_id,
            reason="Incident was acknowledged before AI capacity became available.",
        )
        return row

    @staticmethod
    async def release(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> bool:
        existing = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
        if existing is None:
            return False
        existing.released_at = datetime.now(timezone.utc)
        await db.flush()
        return True

    @staticmethod
    async def list_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IncidentAssignment]:
        stmt = (
            select(IncidentAssignment)
            .where(
                IncidentAssignment.org_id == org_id,
                IncidentAssignment.incident_id == incident_id,
            )
            .order_by(IncidentAssignment.assigned_at.desc())
        )
        return (await db.execute(stmt)).scalars().all()


# ---------------------------------------------------------------------------
# Escalation chains (Sprint 34)
# ---------------------------------------------------------------------------


class IncidentResponderRepo:
    """People asked to help with an incident besides its owner."""

    @staticmethod
    async def list_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IncidentResponder]:
        stmt = (
            select(IncidentResponder)
            .where(
                IncidentResponder.org_id == org_id,
                IncidentResponder.incident_id == incident_id,
            )
            .order_by(IncidentResponder.added_at, IncidentResponder.id)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def add(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        added_by: uuid.UUID | None,
    ) -> IncidentResponder:
        row = IncidentResponder(
            org_id=org_id,
            incident_id=incident_id,
            user_id=user_id,
            added_by=added_by,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def remove(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        result = await db.execute(
            delete(IncidentResponder).where(
                IncidentResponder.org_id == org_id,
                IncidentResponder.incident_id == incident_id,
                IncidentResponder.user_id == user_id,
            )
        )
        return (result.rowcount or 0) > 0


class IncidentResponderRequestRepo:
    """Requests for people outside the handling team to join as responders."""

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        requested_by: uuid.UUID | None,
        expires_at: datetime,
        message: str | None = None,
        created_at: datetime | None = None,
    ) -> IncidentResponderRequest:
        row = IncidentResponderRequest(
            org_id=org_id,
            incident_id=incident_id,
            user_id=user_id,
            requested_by=requested_by,
            status="pending",
            message=message,
            expires_at=expires_at,
        )
        if created_at is not None:
            row.created_at = created_at
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, request_id: uuid.UUID
    ) -> IncidentResponderRequest | None:
        stmt = select(IncidentResponderRequest).where(
            IncidentResponderRequest.org_id == org_id,
            IncidentResponderRequest.id == request_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def list_pending_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IncidentResponderRequest]:
        stmt = (
            select(IncidentResponderRequest)
            .where(
                IncidentResponderRequest.org_id == org_id,
                IncidentResponderRequest.incident_id == incident_id,
                IncidentResponderRequest.status == "pending",
            )
            .order_by(IncidentResponderRequest.created_at, IncidentResponderRequest.id)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_due(
        db: AsyncSession, *, at: datetime, limit: int = 200
    ) -> Sequence[IncidentResponderRequest]:
        """Pending requests past their expiry, across workspaces."""
        stmt = (
            select(IncidentResponderRequest)
            .where(
                IncidentResponderRequest.status == "pending",
                IncidentResponderRequest.expires_at <= at,
            )
            .order_by(IncidentResponderRequest.expires_at, IncidentResponderRequest.id)
            .limit(limit)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def finish(
        db: AsyncSession,
        org_id: uuid.UUID,
        request_id: uuid.UUID,
        *,
        status: str,
        at: datetime,
    ) -> bool:
        """Move a pending request to ``status``. False when it was no longer
        pending, so concurrent answers and expiry decide it only once."""
        result = await db.execute(
            update(IncidentResponderRequest)
            .where(
                IncidentResponderRequest.org_id == org_id,
                IncidentResponderRequest.id == request_id,
                IncidentResponderRequest.status == "pending",
            )
            .values(status=status, decided_at=at)
            .execution_options(synchronize_session="fetch")
        )
        return (result.rowcount or 0) > 0

    @staticmethod
    async def cancel_pending_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> int:
        result = await db.execute(
            update(IncidentResponderRequest)
            .where(
                IncidentResponderRequest.org_id == org_id,
                IncidentResponderRequest.incident_id == incident_id,
                IncidentResponderRequest.status == "pending",
            )
            .values(status="cancelled", decided_at=datetime.now(timezone.utc))
            .execution_options(synchronize_session="fetch")
        )
        return result.rowcount or 0


class EscalationChainRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID,
        name: str,
        description: str | None = None,
        is_active: bool = True,
    ) -> EscalationChain:
        chain = EscalationChain(
            org_id=org_id,
            team_id=team_id,
            name=name,
            description=description,
            is_active=is_active,
        )
        db.add(chain)
        await db.flush()
        return chain

    @staticmethod
    async def get_by_id(
        db: AsyncSession, org_id: uuid.UUID, chain_id: uuid.UUID
    ) -> EscalationChain | None:
        return (
            await db.execute(
                select(EscalationChain).where(
                    EscalationChain.id == chain_id,
                    EscalationChain.org_id == org_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_all(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        team_id: uuid.UUID | None = None,
    ) -> Sequence[EscalationChain]:
        stmt = select(EscalationChain).where(EscalationChain.org_id == org_id)
        if team_id is not None:
            stmt = stmt.where(EscalationChain.team_id == team_id)
        stmt = stmt.order_by(EscalationChain.name)
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def update(
        db: AsyncSession,
        org_id: uuid.UUID,
        chain_id: uuid.UUID,
        **fields: Any,
    ) -> EscalationChain | None:
        if not fields:
            return await EscalationChainRepo.get_by_id(db, org_id, chain_id)
        stmt = (
            update(EscalationChain)
            .where(EscalationChain.org_id == org_id, EscalationChain.id == chain_id)
            .values(**fields)
        )
        result = await db.execute(stmt)
        if not result.rowcount:
            return None
        await db.flush()
        return await EscalationChainRepo.get_by_id(db, org_id, chain_id)

    @staticmethod
    async def delete(db: AsyncSession, org_id: uuid.UUID, chain_id: uuid.UUID) -> bool:
        chain = await EscalationChainRepo.get_by_id(db, org_id, chain_id)
        if chain is None:
            return False
        await db.delete(chain)
        await db.flush()
        return True


class EscalationStepRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        chain_id: uuid.UUID,
        step_index: int,
        target_type: str,
        target_id: uuid.UUID,
        timeout_seconds: int = 180,
        notify_channels: dict | None = None,
    ) -> EscalationStep:
        step = EscalationStep(
            org_id=org_id,
            chain_id=chain_id,
            step_index=step_index,
            target_type=target_type,
            target_id=target_id,
            timeout_seconds=timeout_seconds,
            notify_channels=notify_channels,
        )
        db.add(step)
        await db.flush()
        return step

    @staticmethod
    async def list_for_chain(
        db: AsyncSession, org_id: uuid.UUID, chain_id: uuid.UUID
    ) -> Sequence[EscalationStep]:
        stmt = (
            select(EscalationStep)
            .where(
                EscalationStep.org_id == org_id,
                EscalationStep.chain_id == chain_id,
            )
            .order_by(EscalationStep.step_index)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def delete(
        db: AsyncSession,
        org_id: uuid.UUID,
        step_id: uuid.UUID,
        *,
        chain_id: uuid.UUID | None = None,
    ) -> bool:
        # Chain states are the first lock for every transition. Preserve their
        # cursor when the definition is compacted under an active run.
        step = (
            await db.execute(
                select(EscalationStep).where(
                    EscalationStep.org_id == org_id, EscalationStep.id == step_id
                )
            )
        ).scalar_one_or_none()
        if step is None:
            return False
        if chain_id is not None and step.chain_id != chain_id:
            return False
        states = (
            (
                await db.execute(
                    select(IncidentChainState)
                    .where(
                        IncidentChainState.org_id == org_id,
                        IncidentChainState.chain_id == step.chain_id,
                    )
                    .order_by(IncidentChainState.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            .scalars()
            .all()
        )
        # A concurrent definition edit may have renumbered or removed this
        # step while we waited for the state locks.
        step = (
            await db.execute(
                select(EscalationStep)
                .where(EscalationStep.org_id == org_id, EscalationStep.id == step_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if step is None:
            return False
        for state in states:
            if chain_is_live(state):
                if state.current_step_index >= step.step_index:
                    state.current_step_index -= 1
                state.round += 1
        await db.delete(step)
        await db.flush()
        remaining = await EscalationStepRepo.list_for_chain(db, org_id, step.chain_id)
        # Two passes avoid a transient collision on (chain_id, step_index).
        for offset, item in enumerate(remaining):
            item.step_index = -1 - offset
        await db.flush()
        for index, item in enumerate(remaining):
            item.step_index = index
        await db.flush()
        return True

    @staticmethod
    async def update_fields(
        db: AsyncSession,
        org_id: uuid.UUID,
        step_id: uuid.UUID,
        *,
        timeout_seconds: int | None = None,
        notify_channels: dict | None = None,
        notify_channels_set: bool = False,
    ) -> EscalationStep | None:
        """Partial update of an escalation step. Sprint 49.

        ``notify_channels_set`` lets a caller explicitly null the channels
        map (otherwise omitting the field leaves it untouched).
        """
        from sqlalchemy import update as sql_update

        values: dict = {}
        if timeout_seconds is not None:
            values["timeout_seconds"] = timeout_seconds
        if notify_channels_set:
            values["notify_channels"] = notify_channels
        if not values:
            stmt = select(EscalationStep).where(
                EscalationStep.org_id == org_id,
                EscalationStep.id == step_id,
            )
            return (await db.execute(stmt)).scalar_one_or_none()
        stmt = (
            sql_update(EscalationStep)
            .where(
                EscalationStep.org_id == org_id,
                EscalationStep.id == step_id,
            )
            .values(**values)
            .returning(EscalationStep)
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return row

    @staticmethod
    async def reorder(
        db: AsyncSession,
        org_id: uuid.UUID,
        chain_id: uuid.UUID,
        ordered_step_ids: list[uuid.UUID],
    ) -> Sequence[EscalationStep]:
        """Bulk reindex steps in a chain. Sprint 49.

        Two-pass write to avoid the (chain_id, step_index) unique-index
        collision when reordering: first bump every targeted step into a
        scratch range (negative indices), then assign the final indices.
        """
        from sqlalchemy import update as sql_update

        if not ordered_step_ids:
            return []

        # Phase 1 - park all targeted steps in negative indices keyed by the
        # incoming order, so any subsequent index assignment is collision-free.
        for offset, step_id in enumerate(ordered_step_ids):
            await db.execute(
                sql_update(EscalationStep)
                .where(
                    EscalationStep.org_id == org_id,
                    EscalationStep.chain_id == chain_id,
                    EscalationStep.id == step_id,
                )
                .values(step_index=-1 - offset)
            )

        # Phase 2 - assign final indices.
        for index, step_id in enumerate(ordered_step_ids):
            await db.execute(
                sql_update(EscalationStep)
                .where(
                    EscalationStep.org_id == org_id,
                    EscalationStep.chain_id == chain_id,
                    EscalationStep.id == step_id,
                )
                .values(step_index=index)
            )
        await db.flush()
        return await EscalationStepRepo.list_for_chain(db, org_id, chain_id)


class ServiceEscalationChainRepo:
    @staticmethod
    async def link(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID,
        chain_id: uuid.UUID,
        applies_when: dict | None = None,
    ) -> ServiceEscalationChain:
        row = ServiceEscalationChain(
            org_id=org_id,
            service_id=service_id,
            chain_id=chain_id,
            applies_when=applies_when,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def list_for_service(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID
    ) -> Sequence[ServiceEscalationChain]:
        stmt = (
            select(ServiceEscalationChain)
            .where(
                ServiceEscalationChain.org_id == org_id,
                ServiceEscalationChain.service_id == service_id,
            )
            .order_by(
                ServiceEscalationChain.created_at,
                ServiceEscalationChain.id,
            )
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_for_chain(
        db: AsyncSession, org_id: uuid.UUID, chain_id: uuid.UUID
    ) -> Sequence[ServiceEscalationChain]:
        """Sprint 49 - power the chain editor's "Where used" panel."""
        stmt = select(ServiceEscalationChain).where(
            ServiceEscalationChain.org_id == org_id,
            ServiceEscalationChain.chain_id == chain_id,
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def unlink(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID,
        chain_id: uuid.UUID,
    ) -> bool:
        from sqlalchemy import delete as sql_delete

        stmt = sql_delete(ServiceEscalationChain).where(
            ServiceEscalationChain.org_id == org_id,
            ServiceEscalationChain.service_id == service_id,
            ServiceEscalationChain.chain_id == chain_id,
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount > 0


class IncidentPageRepo:
    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        chain_id: uuid.UUID | None = None,
        step_index: int | None = None,
        round: int = 0,
        channel: str = "recorded",
        delivery_status: str = "recorded",
        delivery_error: str | None = None,
    ) -> IncidentPage:
        page = IncidentPage(
            org_id=org_id,
            incident_id=incident_id,
            user_id=user_id,
            chain_id=chain_id,
            step_index=step_index,
            round=round,
            channel=channel,
            delivery_status=delivery_status,
            delivery_error=delivery_error,
        )
        db.add(page)
        await db.flush()
        return page

    @staticmethod
    async def already_paged(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        step_index: int,
        round: int = 0,
    ) -> bool:
        stmt = (
            select(IncidentPage)
            .where(
                IncidentPage.org_id == org_id,
                IncidentPage.incident_id == incident_id,
                IncidentPage.user_id == user_id,
                IncidentPage.step_index == step_index,
                IncidentPage.round == round,
                IncidentPage.channel == "recorded",
            )
            .limit(1)
        )
        return (await db.execute(stmt)).scalars().first() is not None

    @staticmethod
    async def list_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[IncidentPage]:
        stmt = (
            select(IncidentPage)
            .where(
                IncidentPage.org_id == org_id,
                IncidentPage.incident_id == incident_id,
            )
            .order_by(IncidentPage.sent_at)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_for_incidents(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[IncidentPage]]:
        """Batch variant of ``list_for_incident``: pages grouped by incident.

        Each incident's pages are ordered by ``sent_at`` (oldest-first), matching
        ``list_for_incident`` so ``responder`` resolution sees the latest page last.
        """
        if not incident_ids:
            return {}
        stmt = (
            select(IncidentPage)
            .where(
                IncidentPage.org_id == org_id,
                IncidentPage.incident_id.in_(incident_ids),
            )
            .order_by(IncidentPage.sent_at)
        )
        grouped: dict[uuid.UUID, list[IncidentPage]] = {}
        for row in (await db.execute(stmt)).scalars().all():
            grouped.setdefault(row.incident_id, []).append(row)
        return grouped

    @staticmethod
    async def has_recent_delivery(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        channel: str,
        after: datetime,
        round: int | None = None,
        step_index: int | None = None,
    ) -> bool:
        """Sprint 35 dedup: was this (incident, user, channel) already
        delivered (or attempted with non-skipped status) since ``after``?"""

        stmt = select(IncidentPage).where(
            IncidentPage.org_id == org_id,
            IncidentPage.incident_id == incident_id,
            IncidentPage.user_id == user_id,
            IncidentPage.channel == channel,
            IncidentPage.delivery_status.in_(("sent", "failed")),
            IncidentPage.sent_at >= after,
        )
        if round is not None and step_index is not None:
            stmt = stmt.where(
                IncidentPage.round == round,
                IncidentPage.step_index == step_index,
            )
        return (await db.execute(stmt.limit(1))).scalars().first() is not None

    @staticmethod
    async def ack_all_unacked(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        via: str,
    ) -> int:
        """Stamp ack_at/ack_via on every unacked page for (incident, user).

        Returns the number of rows updated.
        """

        now = datetime.now(timezone.utc)
        stmt = (
            update(IncidentPage)
            .where(
                IncidentPage.org_id == org_id,
                IncidentPage.incident_id == incident_id,
                IncidentPage.user_id == user_id,
                IncidentPage.ack_at.is_(None),
            )
            .values(ack_at=now, ack_via=via)
        )
        result = await db.execute(stmt)
        await db.flush()
        return result.rowcount or 0


LIVE_CHAIN_STATUSES = ("running", "paused", "acked")


def chain_is_live(state: IncidentChainState | None) -> bool:
    """A chain that can still page: running, snoozed, or under a live
    acknowledgement lock. A chain acknowledged before the lock existed kept
    its ``finished_at`` and stays finished."""
    return (
        state is not None
        and state.status in LIVE_CHAIN_STATUSES
        and state.finished_at is None
    )


class IncidentChainStateRepo:
    @staticmethod
    async def get_for_incident(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> IncidentChainState | None:
        """Return the incident's chain state.

        ``for_update`` takes a row lock (Postgres) and refreshes the loaded
        row, so a transition reads the committed state it will change.
        """
        stmt = select(IncidentChainState).where(
            IncidentChainState.org_id == org_id,
            IncidentChainState.incident_id == incident_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def cancel_live(
        db: AsyncSession,
        org_id: uuid.UUID,
        incident_id: uuid.UUID,
        *,
        at: datetime | None = None,
    ) -> bool:
        """End a live chain: no further level fires, and no pending snooze,
        lock or takeover can bring it back. Returns True if one was live."""
        state = await IncidentChainStateRepo.get_for_incident(
            db, org_id, incident_id, for_update=True
        )
        if state is None:
            return False
        was_live = chain_is_live(state)
        if was_live:
            state.status = "cancelled"
            state.finished_at = at or datetime.now(timezone.utc)
        state.next_step_due_at = None
        state.paused_until = None
        state.pending_takeover_user_id = None
        state.pending_takeover_expires_at = None
        await db.flush()
        return was_live

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        chain_id: uuid.UUID,
    ) -> IncidentChainState:
        state = IncidentChainState(
            org_id=org_id, incident_id=incident_id, chain_id=chain_id
        )
        db.add(state)
        await db.flush()
        return state

    @staticmethod
    async def list_due(
        db: AsyncSession, *, now: datetime
    ) -> Sequence[IncidentChainState]:
        """States the scheduler must act on now (any org): a running level
        timeout, a snooze that ended, an acknowledgement lock that expired,
        or a takeover request that expired."""

        from sqlalchemy import and_, or_

        due = and_(
            IncidentChainState.next_step_due_at.is_not(None),
            IncidentChainState.next_step_due_at <= now,
        )
        stmt = (
            select(IncidentChainState)
            .where(
                or_(
                    and_(IncidentChainState.status == "running", due),
                    and_(
                        IncidentChainState.status == "paused",
                        IncidentChainState.paused_until.is_not(None),
                        due,
                    ),
                    and_(
                        IncidentChainState.status == "acked",
                        IncidentChainState.finished_at.is_(None),
                        due,
                    ),
                    and_(
                        IncidentChainState.pending_takeover_expires_at.is_not(None),
                        IncidentChainState.pending_takeover_expires_at <= now,
                    ),
                )
            )
            .order_by(IncidentChainState.id)
            .with_for_update(skip_locked=True)
        )
        return (await db.execute(stmt)).scalars().all()


class NotificationEscalationRepo:
    """Per-(incident, user) staged notification escalation state."""

    @staticmethod
    async def get(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> NotificationEscalation | None:
        return (
            await db.execute(
                select(NotificationEscalation).where(
                    NotificationEscalation.org_id == org_id,
                    NotificationEscalation.incident_id == incident_id,
                    NotificationEscalation.user_id == user_id,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def create(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        incident_id: uuid.UUID,
        user_id: uuid.UUID,
        priority: str | None,
        stages: list,
    ) -> NotificationEscalation:
        state = NotificationEscalation(
            org_id=org_id,
            incident_id=incident_id,
            user_id=user_id,
            priority=priority,
            stages=stages,
        )
        db.add(state)
        await db.flush()
        return state

    @staticmethod
    async def list_due(
        db: AsyncSession, *, now: datetime
    ) -> Sequence[NotificationEscalation]:
        """Running escalations whose next stage is due (any org), locked
        until the caller commits.

        Rows another transaction holds are skipped, so one tick claims each
        due stage, and a stop (ACK, resolve, handoff) waits for the tick that
        is sending the row.
        """
        stmt = (
            select(NotificationEscalation)
            .where(NotificationEscalation.status == "running")
            .where(NotificationEscalation.next_stage_due_at.is_not(None))
            .where(NotificationEscalation.next_stage_due_at <= now)
            .order_by(NotificationEscalation.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_running_for_incident(
        db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
    ) -> Sequence[NotificationEscalation]:
        """Unlocked on purpose: a stop that finds a row a tick is sending
        waits on that row's lock, then writes its own status over the
        tick's, so an ACK during the last step still ends as acked."""
        stmt = (
            select(NotificationEscalation)
            .where(NotificationEscalation.org_id == org_id)
            .where(NotificationEscalation.incident_id == incident_id)
            .where(NotificationEscalation.status == "running")
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def list_running_for_user(
        db: AsyncSession, user_id: uuid.UUID
    ) -> Sequence[NotificationEscalation]:
        """One person's running escalations on every incident, unlocked like
        ``list_running_for_incident``."""
        stmt = (
            select(NotificationEscalation)
            .where(NotificationEscalation.user_id == user_id)
            .where(NotificationEscalation.status == "running")
        )
        return (await db.execute(stmt)).scalars().all()


class IncidentMemoryRepo:
    """Sprint 45 - AI incident memory.

    All methods are org-scoped; callers must pass `org_id` and the repo
    enforces the boundary on every read and write.
    """

    @staticmethod
    async def create(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        title: str,
        summary_md: str,
        service_id: uuid.UUID | None = None,
        source_incident_id: uuid.UUID | None = None,
        tags: list[str] | None = None,
        created_by_user_id: uuid.UUID | None = None,
    ) -> IncidentMemory:
        row = IncidentMemory(
            org_id=org_id,
            service_id=service_id,
            source_incident_id=source_incident_id,
            title=title,
            summary_md=summary_md,
            tags=list(tags or []),
            created_by_user_id=created_by_user_id,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_by_id(
        db: AsyncSession, memory_id: uuid.UUID, org_id: uuid.UUID
    ) -> IncidentMemory | None:
        stmt = (
            select(IncidentMemory)
            .where(IncidentMemory.id == memory_id)
            .where(IncidentMemory.org_id == org_id)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def list_for_org(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        service_id: uuid.UUID | None = None,
        global_only: bool = False,
    ) -> Sequence[IncidentMemory]:
        stmt = select(IncidentMemory).where(IncidentMemory.org_id == org_id)
        if global_only:
            stmt = stmt.where(IncidentMemory.service_id.is_(None))
        elif service_id is not None:
            stmt = stmt.where(IncidentMemory.service_id == service_id)
        stmt = stmt.order_by(IncidentMemory.updated_at.desc())
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def count_for_service(
        db: AsyncSession, org_id: uuid.UUID, service_id: uuid.UUID | None
    ) -> int:
        stmt = (
            select(func.count())
            .select_from(IncidentMemory)
            .where(IncidentMemory.org_id == org_id)
        )
        stmt = (
            stmt.where(IncidentMemory.service_id.is_(None))
            if service_id is None
            else stmt.where(IncidentMemory.service_id == service_id)
        )
        return int((await db.execute(stmt)).scalar() or 0)

    @staticmethod
    async def find_relevant(
        db: AsyncSession,
        *,
        org_id: uuid.UUID,
        service_id: uuid.UUID | None,
        query: str | None,
        tags: list[str] | None,
        limit: int = 5,
    ) -> list[tuple[IncidentMemory, float]]:
        """Return top-K (memory, score) for the given service + free-text query.

        Composite score:
          - 2.0 if service_id matches exactly (or memory has no service)
          - 1.0 * number of tag overlaps
          - 0.5 if query keyword matches title or summary (ILIKE)
        """
        stmt = select(IncidentMemory).where(IncidentMemory.org_id == org_id)
        rows = (await db.execute(stmt)).scalars().all()

        normalized_query = (query or "").strip().lower()
        normalized_tags = {t.lower() for t in (tags or []) if t}

        scored: list[tuple[IncidentMemory, float]] = []
        for row in rows:
            score = 0.0
            if service_id is not None and row.service_id == service_id:
                score += 2.0
            elif row.service_id is None:
                # Global memories (no service binding) get a small lift so they
                # surface for fresh services that have no service-bound memory yet.
                score += 0.5

            if normalized_tags and row.tags:
                row_tags = {str(t).lower() for t in row.tags}
                overlap = len(row_tags & normalized_tags)
                if overlap:
                    score += float(overlap)

            if normalized_query:
                hay = f"{row.title}\n{row.summary_md}".lower()
                if normalized_query in hay:
                    score += 0.5
                else:
                    # Token-level match: any whole word from the query landing
                    # in title/summary counts as a partial hit.
                    tokens = [t for t in normalized_query.split() if len(t) >= 3]
                    if any(t in hay for t in tokens):
                        score += 0.25

            if score > 0:
                scored.append((row, score))

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:limit]

    @staticmethod
    async def touch_last_used(db: AsyncSession, memory_id: uuid.UUID) -> None:
        await db.execute(
            update(IncidentMemory)
            .where(IncidentMemory.id == memory_id)
            .values(last_used_at=datetime.now(timezone.utc))
        )

    @staticmethod
    async def update(
        db: AsyncSession,
        *,
        memory_id: uuid.UUID,
        org_id: uuid.UUID,
        title: str | None = None,
        summary_md: str | None = None,
        tags: list[str] | None = None,
        service_id: uuid.UUID | None = None,
        service_id_set: bool = False,
        pinned: bool | None = None,
    ) -> IncidentMemory | None:
        row = await IncidentMemoryRepo.get_by_id(db, memory_id, org_id)
        if row is None:
            return None
        if title is not None:
            row.title = title
        if summary_md is not None:
            row.summary_md = summary_md
        if tags is not None:
            row.tags = list(tags)
        if service_id_set:
            row.service_id = service_id
        if pinned is not None:
            row.pinned = pinned
        row.updated_at = datetime.now(timezone.utc)
        await db.flush()
        return row

    @staticmethod
    async def delete(
        db: AsyncSession, *, memory_id: uuid.UUID, org_id: uuid.UUID
    ) -> bool:
        row = await IncidentMemoryRepo.get_by_id(db, memory_id, org_id)
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True

    @staticmethod
    async def delete_many(
        db: AsyncSession,
        *,
        memory_ids: list[uuid.UUID],
        org_id: uuid.UUID,
    ) -> int:
        if not memory_ids:
            return 0
        result = await db.execute(
            delete(IncidentMemory).where(
                IncidentMemory.org_id == org_id,
                IncidentMemory.id.in_(memory_ids),
            )
        )
        await db.flush()
        return int(result.rowcount or 0)


class IncidentMemoryRecallLogRepo:
    @staticmethod
    async def record(
        db: AsyncSession,
        *,
        memory_id: uuid.UUID,
        session_id: uuid.UUID,
        score: float | None = None,
    ) -> IncidentMemoryRecallLog:
        row = IncidentMemoryRecallLog(
            memory_id=memory_id,
            session_id=session_id,
            score=score,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def list_for_session(
        db: AsyncSession, session_id: uuid.UUID
    ) -> Sequence[IncidentMemoryRecallLog]:
        stmt = (
            select(IncidentMemoryRecallLog)
            .where(IncidentMemoryRecallLog.session_id == session_id)
            .order_by(IncidentMemoryRecallLog.surfaced_at.asc())
        )
        return (await db.execute(stmt)).scalars().all()


# ---------------------------------------------------------------------------
# Data retention (Sprint 53)
# ---------------------------------------------------------------------------


# Default TTL applied when no per-org row exists. Operators can override
# per-category via the Config → "Storage & retention" UI or disable a category
# entirely by setting ttl_days to NULL.
DEFAULT_RETENTION_TTL_DAYS = 90

RETENTION_CATEGORIES = (
    "audit_entries",
    "ingest_log",
    "incident_memory_recall_log",
    "bot_action_audit",
)


class RetentionConfigRepo:
    """Per-org per-category retention windows for high-volume log tables."""

    @staticmethod
    async def list_for_org(
        db: AsyncSession, org_id: uuid.UUID
    ) -> Sequence[RetentionConfig]:
        stmt = (
            select(RetentionConfig)
            .where(RetentionConfig.org_id == org_id)
            .order_by(RetentionConfig.category.asc())
        )
        return (await db.execute(stmt)).scalars().all()

    @staticmethod
    async def get(
        db: AsyncSession, org_id: uuid.UUID, category: str
    ) -> RetentionConfig | None:
        stmt = select(RetentionConfig).where(
            RetentionConfig.org_id == org_id,
            RetentionConfig.category == category,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def upsert(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        category: str,
        ttl_days: int | None,
        updated_by_user_id: uuid.UUID | None = None,
    ) -> RetentionConfig:
        """Create or update the (org, category) row.

        ``ttl_days = None`` disables the pruner for this category (operator
        explicit opt-out). Otherwise ``ttl_days`` must be >= 1.
        """
        if category not in RETENTION_CATEGORIES:
            raise ValueError(f"Unknown retention category: {category}")
        if ttl_days is not None and ttl_days < 1:
            raise ValueError("ttl_days must be NULL (disabled) or >= 1")

        existing = await RetentionConfigRepo.get(db, org_id, category)
        now = datetime.now(timezone.utc)
        if existing is None:
            row = RetentionConfig(
                org_id=org_id,
                category=category,
                ttl_days=ttl_days,
                updated_by_user_id=updated_by_user_id,
            )
            db.add(row)
            await db.flush()
            return row
        existing.ttl_days = ttl_days
        existing.updated_at = now
        existing.updated_by_user_id = updated_by_user_id
        await db.flush()
        return existing

    @staticmethod
    async def effective_ttl_days(
        db: AsyncSession,
        org_id: uuid.UUID,
        category: str,
        *,
        default_ttl_days: int = DEFAULT_RETENTION_TTL_DAYS,
    ) -> int | None:
        """Resolved TTL for the (org, category) pair.

        Returns the stored TTL when a row exists (which may be NULL =
        disabled). Falls back to ``DEFAULT_RETENTION_TTL_DAYS`` when no row
        exists so a fresh org auto-prunes from day one without operator
        action.
        """
        existing = await RetentionConfigRepo.get(db, org_id, category)
        if existing is None:
            return default_ttl_days
        return existing.ttl_days

    @staticmethod
    async def stamp_run(
        db: AsyncSession,
        org_id: uuid.UUID,
        *,
        category: str,
        deleted_count: int,
        default_ttl_days: int = DEFAULT_RETENTION_TTL_DAYS,
    ) -> None:
        """Record the last pruner outcome. Creates the row if it doesn't
        exist so the operator can see the default applied + last result even
        before they explicitly configure the category."""
        existing = await RetentionConfigRepo.get(db, org_id, category)
        now = datetime.now(timezone.utc)
        if existing is None:
            row = RetentionConfig(
                org_id=org_id,
                category=category,
                ttl_days=default_ttl_days,
                last_pruned_at=now,
                last_pruned_count=deleted_count,
            )
            db.add(row)
            await db.flush()
            return
        existing.last_pruned_at = now
        existing.last_pruned_count = deleted_count
        await db.flush()
