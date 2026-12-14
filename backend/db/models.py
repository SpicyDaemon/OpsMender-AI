"""SQLAlchemy ORM models for OpsMender AI.

Maps the data model from PROMPT_CONTEXT.md to Postgres tables:
- ``users`` - auth users with roles
- ``incidents`` - top-level incident records
- ``sessions`` - incident response sessions (one per ``opsmender run``)
- ``audit_entries`` - every agent action (replaces JSONL backend)
- ``approval_requests`` - Tier 1 human-approval queue
- ``model_configs`` - BYOM provider configurations
- ``mcp_servers`` - persisted MCP connection definitions
- ``runtime_config`` - DB-backed UI overrides for runtime settings
- ``skills`` - operator-owned skill definitions (optionally bound to an MCP server)
- ``session_messages`` - co-pilot chat history (user ↔ assistant), parallel to the workflow
- ``ingest_tokens`` - per-source webhook credentials for external incident ingestion
- ``ingest_log`` - raw payloads from external ingest for replay/debugging
- ``bot_connectors`` - external chat bot connector configurations
- ``integration_connectors`` - external system read/action connector configurations
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.auth.secrets import decrypt_secret, encrypt_secret


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


# Columns the migrations create as JSONB on PostgreSQL; JSON elsewhere, such
# as SQLite in tests (M1-47).
JSONB_ON_POSTGRES = JSON().with_variant(JSONB(), "postgresql")


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Shared base for all ORM models."""

    pass


# ---------------------------------------------------------------------------
# Organizations (Phase 4)
# ---------------------------------------------------------------------------


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    branding: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    priority_llm_escalation_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    notification_dedup_window_minutes: Mapped[int] = mapped_column(
        Integer, default=10, nullable=False
    )
    alert_grouping_default: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    slack_incident_channels_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    mfa_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    users: Mapped[list["UserOrganization"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )
    domains: Mapped[list["OrganizationDomain"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class OrganizationDomain(Base):
    """Host-based tenant routing - maps a hostname to an organization.

    Multiple domains may point at one org (e.g. ``acme.opsmender.example.com`` plus a
    custom CNAME ``incidents.acme.com``). One row per org is flagged primary
    so the UI can render canonical links.
    """

    __tablename__ = "organization_domains"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    organization: Mapped[Organization] = relationship(back_populates="domains")


class OrgSSOConfig(Base):
    """Per-organization SSO / OIDC configuration.

    One row per org (UNIQUE org_id). Drives the ``/auth/sso/{slug}/login``
    flow: OpsMender redirects the user to the IdP described here, validates the
    returned id_token, and JIT-provisions the user into the org.
    """

    __tablename__ = "org_sso_configs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    provider: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # 'oidc' (saml deferred)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    discovery_url: Mapped[str] = mapped_column(Text, nullable=False)
    client_id: Mapped[str] = mapped_column(Text, nullable=False)
    client_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[str] = mapped_column(
        String(255), nullable=False, default="openid email profile"
    )
    email_claim: Mapped[str] = mapped_column(
        String(64), nullable=False, default="email"
    )
    name_claim: Mapped[str] = mapped_column(String(64), nullable=False, default="name")
    default_role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="viewer"
    )
    allowed_email_domains: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class OrgSAMLConfig(Base):
    """Per-organization SAML 2.0 SSO configuration (Sprint 30).

    Sibling to :class:`OrgSSOConfig` - the columns don't meaningfully overlap
    so each protocol gets its own table to keep NOT NULL constraints honest.

    The IdP is described by either a metadata URL (preferred, auto-fetched +
    cached for 10 minutes) or by raw XML pasted by the admin. Exactly one of
    those two columns is set at any given time (enforced at the API layer).

    SP-side keypair lives in env (``OPSMENDER_SAML_SP_CERT`` / ``OPSMENDER_SAML_SP_KEY``)
    and is shared across all tenants - see :class:`SAMLConfig` in
    ``backend/config_loader.py``.
    """

    __tablename__ = "org_saml_configs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    idp_metadata_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    idp_metadata_xml: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_attribute: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    )
    name_attribute: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
    )
    default_role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="viewer"
    )
    allowed_email_domains: Mapped[str | None] = mapped_column(Text, nullable=True)
    want_assertions_signed: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    want_response_signed: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class UserOrganization(Base):
    __tablename__ = "user_organizations"
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="viewer"
    )  # admin | operator | viewer
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    user: Mapped["User"] = relationship(back_populates="organizations")
    organization: Mapped[Organization] = relationship(back_populates="users")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    username: Mapped[str | None] = mapped_column(String(150), nullable=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    auth_source: Mapped[str] = mapped_column(
        String(255), nullable=False, default="local"
    )
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="viewer"
    )  # admin | operator | viewer
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Profile fields (optional). avatar_color is a palette key driving the
    # generated initials avatar - no file storage in v1.
    first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar_color: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Optional E.164-ish phone number for SMS / Voice Call paging. Stored as
    # entered ("+" and digits only); used as the default recipient for the
    # `sms` / `voice` personal-routing channels when no per-channel address is
    # set. Optional - no phone means those channels simply have no recipient.
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Optional uploaded profile picture, normalized server-side to a PNG that
    # fits within 200x200. Stored inline (small after resize); served to the
    # owner as a data URL on /auth/me to avoid <img> auth-header limitations.
    # When unset the generated initials avatar is used.
    avatar_image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    avatar_image_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Forced password change (temp passwords from admin create / temp reset).
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    primary_org_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    # Sprint 56: soft-delete marker. When set, the row stays for FK reference
    # but the user is hidden from active lists and cannot log in. Username is
    # preserved for historical display; email + password_hash are scrubbed.
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    organizations: Mapped[list["UserOrganization"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    mfa: Mapped["UserMFA | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )

    @property
    def has_avatar(self) -> bool:
        """Cheap flag (no bytes loaded) - does the user have an uploaded pic."""
        return self.avatar_image_updated_at is not None

    __table_args__ = (
        Index(
            "ix_users_username_unique_not_null",
            "username",
            unique=True,
            postgresql_where=text("username IS NOT NULL"),
            sqlite_where=text("username IS NOT NULL"),
        ),
    )


class UserMFA(Base):
    """TOTP MFA state for a local user account."""

    __tablename__ = "user_mfa"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    totp_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    recovery_codes: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    last_used_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="mfa")


class OrgInvite(Base):
    """Sprint 56 - admin-initiated invite to join an organization.

    Issued by an admin via ``POST /organizations/{id}/invites``. The
    one-time URL returned to the admin embeds the raw token; only the
    sha256 hash is persisted. Accepting the invite mints the user and
    binds them to the org with the role recorded here.
    """

    __tablename__ = "org_invites"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # admin | operator | viewer
    # Optional names supplied by the admin; prefill the accept page.
    first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    accepted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class PasswordResetToken(Base):
    """Sprint 56 - admin-minted one-time password reset token.

    Issued by an admin via ``POST /auth/users/{id}/reset-password``. Only
    the sha256 hash is persisted; the raw token is returned exactly once
    in the response (and optionally emailed best-effort via SMTP).
    """

    __tablename__ = "password_reset_tokens"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    issued_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ApiToken(Base):
    """Named, revocable bearer token for REST API access."""

    __tablename__ = "api_tokens"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    creator: Mapped[User] = relationship()

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_api_tokens_org_name"),
        Index("ix_api_tokens_token_hash", "token_hash"),
    )


# ---------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------


class Incident(Base):
    __tablename__ = "incidents"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="open"
    )  # open | in_progress | resolved | merged
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Paging surface (Sprint 33). Priority + response mode set at creation
    # time and locked thereafter; service_id ties the incident to its owning
    # service for routing decisions.
    priority: Mapped[str | None] = mapped_column(String(8), nullable=True)
    response_mode: Mapped[str | None] = mapped_column(String(30), nullable=True)
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    # Set when the incident was reassigned to another team; that team then
    # handles it and its Escalation Chain pages. Null means the service's
    # team handles it.
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    ingestion_model_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    suppressed_by_maintenance_window_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("maintenance_windows.id", ondelete="SET NULL"), nullable=True
    )
    # Sprint 36 step 5 - per-incident Slack channel mirror. Populated when
    # the chain starts in ``page`` mode AND the org opt-in is on.
    slack_channel_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    slack_channel_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # External ingestion fingerprint - dedup by (external_source, external_id)
    external_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    external_source: Mapped[str | None] = mapped_column(String(100), nullable=True)
    correlated_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    flapping: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Combine incidents (v1.2): when this incident was merged into another, it
    # gets status="merged" and points at the surviving (primary) incident. Never
    # deleted - the audit trail and external ids survive.
    merged_into_incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    target_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sla_targets.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )
    # First-acknowledgment timestamp (Sprint 59 follow-up - MTTA). Stamped once,
    # the first time the incident gains an assignee (self-ack / chain-ack /
    # takeover); never overwritten. Powers MTTA (created_at → acknowledged_at).
    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Sprint 61 Step 4 - operator-authored postmortem markdown plus its
    # own edit timestamp so the UI can show "last edited" without
    # conflating with the incident's own lifecycle clock.
    postmortem_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    postmortem_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    sessions: Mapped[list[Session]] = relationship(back_populates="incident")

    __table_args__ = (
        # The incident list (M1-255): the first gives its page in update
        # order, the second holds every column of its counts by status and
        # severity.
        Index("ix_incidents_org_updated_created", "org_id", "updated_at", "created_at"),
        Index("ix_incidents_org_status_severity", "org_id", "status", "severity"),
    )


class SAMLAssertionReplay(Base):
    """Accepted assertion IDs, shared across workers for the assertion lifetime."""

    __tablename__ = "saml_assertion_replays"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    assertion_id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


class Session(Base):
    __tablename__ = "sessions"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id"), nullable=True
    )
    workflow_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("workflow_profiles.id", ondelete="SET NULL"), nullable=True
    )
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("model_configs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    requested_model_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("model_configs.id", ondelete="SET NULL"),
        nullable=True,
    )
    tier: Mapped[int] = mapped_column(Integer, nullable=False)
    model_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # queued | active | awaiting_approval | completed | failed | timed_out | stopped | cancelled
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Resumable progress snapshot (v2 Phase 7): persisted findings/decisions
    # (observations, diagnosis, plan, workflow_result) so a revisitor or takeover
    # gets accumulated context and a postmortem/RCA can be drafted from the trail.
    progress: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    queue_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    queue_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Admin manual reorder override (v2 queue admin): when set, ranked sessions
    # drain before unranked ones, lowest rank first - overriding the P0→P3 +
    # FIFO default. NULL = normal priority/FIFO ordering.
    queue_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    force_started: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    force_started_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    force_start_occupancy: Mapped[int | None] = mapped_column(Integer, nullable=True)
    force_start_cap: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The app process that runs the session, an ``app_processes`` id written
    # as the session becomes active there (M1-270). No foreign key: a process
    # that is gone must stay distinguishable from none recorded (NULL: a row
    # from an earlier release, the demo seed, a distributed deployment).
    runner_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    incident: Mapped[Incident | None] = relationship(back_populates="sessions")
    workflow_profile: Mapped["WorkflowProfile | None"] = relationship()
    model_config: Mapped["ModelConfig | None"] = relationship(
        foreign_keys=[model_config_id]
    )
    audit_entries: Mapped[list[AuditEntry]] = relationship(back_populates="session")
    approval_requests: Mapped[list[ApprovalRequest]] = relationship(
        back_populates="session"
    )


class AppProcess(Base):
    """An app process that runs AI sessions, and when it was last seen
    (M1-270). The process writes ``last_seen_at`` with the database's clock
    every few seconds and deletes its row when it shuts down in order. It
    belongs to no workspace: one process runs every workspace's sessions."""

    __tablename__ = "app_processes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # server | cli
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# ---------------------------------------------------------------------------
# Audit entries
# ---------------------------------------------------------------------------


class AuditEntry(Base):
    __tablename__ = "audit_entries"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sessions.id"), nullable=True
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True
    )
    tier: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_type: Mapped[str] = mapped_column(
        String(30), nullable=False
    )  # tool_call_start | tool_call_end | tool_call_blocked | session_start | session_end
    tool_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tool_parameters: Mapped[dict | None] = mapped_column(
        JSONB_ON_POSTGRES, nullable=True
    )
    result: Mapped[dict | None] = mapped_column(JSONB_ON_POSTGRES, nullable=True)
    permitted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    block_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    session: Mapped[Session | None] = relationship(back_populates="audit_entries")


# ---------------------------------------------------------------------------
# Approval requests (Tier 1)
# ---------------------------------------------------------------------------


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sessions.id"), nullable=False
    )
    action: Mapped[dict] = mapped_column(JSONB_ON_POSTGRES, nullable=False)
    justification: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What a request of a later planning round was written from (M1-166): the
    # calls the session had made when it asked, and the results found to
    # address the assistant. SQL NULL for a request of a first plan.
    evidence: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )  # pending | approved | rejected | redirected | expired
    # Free-text operator note captured at resolution time. Used by the Tier 1
    # "redirect" decision to carry the operator's steering guidance back into
    # the workflow so the plan node can re-plan; may also annotate a reject.
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    extension_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extension_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    session: Mapped[Session] = relationship(back_populates="approval_requests")
    resolver: Mapped[User | None] = relationship()


# ---------------------------------------------------------------------------
# Model configs (BYOM)
# ---------------------------------------------------------------------------


class ModelConfig(Base):
    __tablename__ = "model_configs"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # a ProviderRegistry name (backend/llm/registry.py), e.g. openai, qwen
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    api_key_env_var: Mapped[str | None] = mapped_column(String(100), nullable=True)
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    api_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    provider_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    max_tokens: Mapped[int] = mapped_column(Integer, default=4096, nullable=False)
    temperature: Mapped[float] = mapped_column(default=0.0, nullable=False)
    max_concurrent_sessions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_model_config_name"),
        # At most one default per workspace (M1-220). Writers clear the old
        # default before they set the new one (ModelConfigRepo).
        Index(
            "uq_model_config_default",
            "org_id",
            unique=True,
            postgresql_where=text("is_default"),
            sqlite_where=text("is_default"),
        ),
    )


# ---------------------------------------------------------------------------
# MCP servers
# ---------------------------------------------------------------------------


class MCPServer(Base):
    __tablename__ = "mcp_servers"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    transport: Mapped[str] = mapped_column(String(20), nullable=False)
    command: Mapped[str | None] = mapped_column(String(500), nullable=True)
    args: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # The token and the environment values (one JSON object) are encrypted
    # with the server's secret key in the ``*_encrypted`` columns (M1-205),
    # read and written through ``token`` and ``env_vars`` below. ``token``
    # and ``env_vars`` in the table hold them as entered, from rows saved
    # before that (or by an older server since): a value there is read as it
    # is and wins, being the newer, until the server's start or a key
    # rotation encrypts it (backend/auth/stored_secrets.py). The admin audit
    # leaves these two out: a change shows on the encrypted column.
    token_as_entered: Mapped[str | None] = mapped_column(
        "token", Text, nullable=True, info={"audit": False}
    )
    env_vars_as_entered: Mapped[dict | None] = mapped_column(
        "env_vars", JSON(none_as_null=True), nullable=True, info={"audit": False}
    )
    token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    env_vars_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True only for servers saved before v1.2 and not edited since: they still
    # receive the whole process environment (M1-64).
    inherit_env: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_successful_call_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_mcp_server_name"),)

    @property
    def token(self) -> str | None:
        """The bearer token in plain text. Raises :class:`UnreadableMCPSecret`
        when this server's key cannot open it."""
        if self.token_as_entered is not None:
            return self.token_as_entered
        return self._open(self.token_encrypted, "token") or None

    @token.setter
    def token(self, value: str | None) -> None:
        self.token_encrypted = MCPServer.encrypt_token(value)
        self.token_as_entered = None

    @property
    def env_vars(self) -> dict | None:
        """The environment values in plain text, as :attr:`token` is. What
        opens but is not a JSON object is unreadable too."""
        if self.env_vars_as_entered is not None:
            return self.env_vars_as_entered
        opened = self._open(self.env_vars_encrypted, "environment values")
        if not opened:
            return None
        try:
            env = json.loads(opened)
        except ValueError:
            env = None
        if not isinstance(env, dict):
            raise self._unreadable("environment values")
        return env

    @env_vars.setter
    def env_vars(self, value: dict | None) -> None:
        self.env_vars_encrypted = MCPServer.encrypt_env(value)
        self.env_vars_as_entered = None

    @property
    def has_token(self) -> bool:
        """Whether a token is stored, without opening it."""
        return bool(self.token_as_entered or self.token_encrypted)

    def unreadable_values(self) -> list[str]:
        """What of the stored values this server's key cannot open: "token",
        "environment values", both or neither. Opens them to find out and
        returns no value (M1-211)."""
        found = []
        for what, name in (("token", "token"), ("environment values", "env_vars")):
            try:
                getattr(self, name)
            except UnreadableMCPSecret:
                found.append(what)
        return found

    def unreadable_error(self, found: list[str]) -> UnreadableMCPSecret:
        """The error naming *found* (from :meth:`unreadable_values`)."""
        return self._unreadable(" and ".join(found))

    def stored_values(self, *, token: str | None, env_vars: dict | None) -> dict:
        """The columns to write for saving *token* and *env_vars* over this
        row: encrypted, leaving out a value that is unchanged (encrypting it
        again would differ, and the admin audit would record a change), and
        clearing a column stored as entered."""
        values: dict = {}
        for name, value, as_entered, encrypt in (
            ("token", token or None, self.token_as_entered, self.encrypt_token),
            ("env_vars", env_vars, self.env_vars_as_entered, self.encrypt_env),
        ):
            try:
                same = as_entered is None and getattr(self, name) == value
            except UnreadableMCPSecret:
                same = False
            if same:
                continue
            values[f"{name}_encrypted"] = encrypt(value)
            if as_entered is not None:
                values[f"{name}_as_entered"] = None
        return values

    @staticmethod
    def encrypt_token(value: str | None) -> str | None:
        return encrypt_secret(value) if value else None

    @staticmethod
    def encrypt_env(value: dict | None) -> str | None:
        return None if value is None else encrypt_secret(json.dumps(value))

    def _open(self, stored: str | None, what: str) -> str:
        try:
            return decrypt_secret(stored or "")
        except ValueError as exc:
            raise self._unreadable(what) from exc

    def _unreadable(self, what: str) -> UnreadableMCPSecret:
        them = "them" if what.endswith("s") else "it"
        return UnreadableMCPSecret(
            f"The stored {what} of MCP server {self.name} cannot be read "
            f"with this server's secret key; enter {them} again."
        )


class UnreadableMCPSecret(ValueError):
    """An MCP server's stored token or environment values that this server's
    secret key cannot open. The message names the server, never a value."""

    # The way out besides entering them again, for the commands (M1-211).
    REMEDY = (
        "The secret key that saved the values makes them readable again, and "
        "`opsmender rotate-secrets --old-key-env NAME` moves them to the key "
        "in force; `opsmender doctor` lists every stored value the key "
        "cannot open."
    )


class MCPServerOAuthToken(Base):
    """OAuth 2.1 token bundle for an HTTP-transport MCP server (Sprint 42).

    One row per ``(org_id, mcp_server_id)``. ``access_token`` and
    ``refresh_token`` are encrypted at rest with the project-wide Fernet
    helper in ``backend/auth/secrets.py`` - repo callers pass plaintext;
    encryption happens at the boundary.

    The ``issuer`` column captures the authorization-server issuer
    recorded at authorize-request time, used for RFC 9207 validation
    when redirects come back and on every subsequent refresh.

    The spec says refresh tokens MAY NOT be issued (OAuth 2.1 §4.3 / MCP
    authz §6.4), so ``refresh_token_encrypted`` is nullable. The auto-
    refresh path treats absence as "operator must reauthorize."
    """

    __tablename__ = "mcp_server_oauth_tokens"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    mcp_server_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("mcp_servers.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,  # exactly one OAuth row per MCP server
    )
    access_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="Bearer"
    )
    scopes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    issuer: Mapped[str | None] = mapped_column(Text, nullable=True)
    # OAuth client credentials used for refresh (DCR client_id or pre-registered).
    # client_secret is encrypted; client_id is stored plaintext (it's not sensitive).
    client_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    obtained_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        # Auto-refresh poll uses (org_id, expires_at) to find tokens about
        # to expire across an org's MCP fleet.
        Index(
            "ix_mcp_server_oauth_tokens_org_expires",
            "org_id",
            "expires_at",
        ),
    )


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


class Skill(Base):
    __tablename__ = "skills"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    mcp_server_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("mcp_servers.id", ondelete="SET NULL"), nullable=True
    )
    integration_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("integration_connectors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Assignment: "server" (bound to mcp_server_id) | "integration" (bound to
    # integration_connector_id) | "global" (MCP fallback) | "unassigned"
    # (saved draft, never injected into sessions).
    assignment: Mapped[str] = mapped_column(
        String(20), default="global", nullable=False
    )
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_skill_name"),)


# ---------------------------------------------------------------------------
# Session messages (co-pilot chat)
# ---------------------------------------------------------------------------


class SessionMessage(Base):
    __tablename__ = "session_messages"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # user | assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    consumed_by_workflow: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    node_context: Mapped[str | None] = mapped_column(String(50), nullable=True)


# ---------------------------------------------------------------------------
# Runtime config
# ---------------------------------------------------------------------------


class RuntimeConfig(Base):
    __tablename__ = "runtime_config"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Organization email settings + incident report schedules
# ---------------------------------------------------------------------------


class OrgEmailSettings(Base):
    __tablename__ = "org_email_settings"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=587, nullable=False)
    security: Mapped[str] = mapped_column(
        String(20), default="starttls", nullable=False
    )
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    from_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_address: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class OrgVoiceSettings(Base):
    __tablename__ = "org_voice_settings"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    account_sid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auth_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    sms_from_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    voice_from_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class ReportSchedule(Base):
    __tablename__ = "report_schedules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    cadence: Mapped[str] = mapped_column(String(20), nullable=False)
    recipients: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    filters: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    format: Mapped[str] = mapped_column(String(10), default="pdf", nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # The schedule's day and time are read in this zone; run_day and run_time
    # keep the configured day of the month and local time (R-18).
    time_zone: Mapped[str] = mapped_column(
        String(64), default="UTC", server_default="UTC", nullable=False
    )
    run_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_report_schedule_name"),
        Index(
            "ix_report_schedules_due",
            "enabled",
            "next_run_at",
        ),
    )


# ---------------------------------------------------------------------------
# Integration connectors
# ---------------------------------------------------------------------------


class IntegrationConnector(Base):
    """Tenant-scoped external system connector for read/action integrations."""

    __tablename__ = "integration_connectors"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    auth_type: Mapped[str] = mapped_column(String(30), default="pat", nullable=False)
    auth_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), default="not_configured", nullable=False
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Real calls in a row whose credential the provider rejected (M1-190).
    auth_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_integration_connector_name"),
        Index(
            "ix_integration_connectors_org_kind_enabled",
            "org_id",
            "kind",
            "is_enabled",
        ),
    )


class TicketSyncState(Base):
    """Durable incident-to-ticket synchronization state."""

    __tablename__ = "ticket_sync_state"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    integration_connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integration_connectors.id", ondelete="CASCADE"),
        nullable=False,
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    external_ticket_id: Mapped[str] = mapped_column(String(500), nullable=False)
    external_ticket_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    sync_direction: Mapped[str] = mapped_column(
        String(20), default="outbound", nullable=False
    )
    # The lifecycle status the ticket and the incident last agreed on, in
    # either direction (open/acknowledged/in_progress/resolved; the
    # acknowledgement only from an outbound push). Powers the
    # no-backward-move guardrail and tells an unchanged ticket from a moved
    # one. NULL until the first sync.
    last_synced_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status_map: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "integration_connector_id",
            "incident_id",
            name="uq_ticket_sync_connector_incident",
        ),
        UniqueConstraint(
            "integration_connector_id",
            "external_ticket_id",
            name="uq_ticket_sync_connector_external",
        ),
        Index("ix_ticket_sync_org_incident", "org_id", "incident_id"),
    )


class IncidentIntegrationLink(Base):
    """Durable relation between an incident and an external provider object."""

    __tablename__ = "incident_integration_links"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integration_connectors.id", ondelete="CASCADE"),
        nullable=False,
    )
    reference_type: Mapped[str] = mapped_column(String(40), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reference_meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "incident_id",
            "connector_id",
            "reference_type",
            "external_id",
            name="uq_incident_integration_reference",
        ),
        Index(
            "ix_incident_integration_links_incident",
            "org_id",
            "incident_id",
            "created_at",
        ),
    )


# ---------------------------------------------------------------------------
# Workflow profiles (custom workflow builder - Phase 3)
# ---------------------------------------------------------------------------


class WorkflowProfile(Base):
    __tablename__ = "workflow_profiles"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    node_order: Mapped[list[str]] = mapped_column(JSONB_ON_POSTGRES, nullable=False)
    workflow_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_workflow_profile_name"),
    )


# ---------------------------------------------------------------------------
# Ingest tokens (external incident ingestion - Sprint 14)
# ---------------------------------------------------------------------------


class IngestToken(Base):
    """Per-source credentials for the ``POST /incidents/ingest`` webhook.

    The raw token is returned **only** on creation.  Subsequent reads
    expose ``token_hash`` metadata but never the secret.

    ``shape_cache`` holds learned field-path mappings keyed by a hash of
    the payload's top-level structure. Populated either by LLM fallback
    on first-sighting of a payload shape, or by operator-supplied sample
    payloads during token creation - the Universal adapter uses it to
    skip heuristics on repeat traffic.
    """

    __tablename__ = "ingest_tokens"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    provider: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # auto | cloudwatch | azure_monitor | gcp_monitoring | oci_monitoring | generic
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    shape_cache: Mapped[dict | None] = mapped_column(JSONB_ON_POSTGRES, nullable=True)
    # When set, every incident created through this token gets ``service_id``
    # pre-filled so the paging engine routes to the owning team automatically
    # (Simplification pass 1, post-Sprint 34).
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_ingest_token_name"),)


# ---------------------------------------------------------------------------
# Ingest log (raw payload audit trail)
# ---------------------------------------------------------------------------


class IngestLog(Base):
    """Every inbound webhook payload stored raw for replay/debugging."""

    __tablename__ = "ingest_log"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    ingest_token_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("ingest_tokens.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    raw_payload: Mapped[dict] = mapped_column(JSONB_ON_POSTGRES, nullable=False)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id"), nullable=True
    )
    dedup_action: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )  # created | updated | skipped
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class AlertFingerprintState(Base):
    """Per-service alert-noise state used by grouping and flapping detection."""

    __tablename__ = "alert_fingerprint_states"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fingerprint: Mapped[str] = mapped_column(String(300), nullable=False)
    occurrences: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    transitions: Mapped[list[dict]] = mapped_column(JSON, default=list, nullable=False)
    flapping_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "service_id",
            "fingerprint",
            name="uq_alert_fingerprint_state_service",
        ),
    )


# ---------------------------------------------------------------------------
# SLA Targets (Sprint 25)
# ---------------------------------------------------------------------------


class SLATarget(Base):
    """Reliability tracking target (HTTP, TCP, or externally ingested)."""

    __tablename__ = "sla_targets"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # http | tcp | external
    config: Mapped[dict | None] = mapped_column(
        JSONB_ON_POSTGRES, nullable=True
    )  # url, method, expected_status, etc.
    owner_team: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Optional link to the owning Service so SLO-breach recommendations can
    # route to the service's team / on-call (v1.2 Phase 6).
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # When a poller process claimed the target's probe; one probe per poll
    # interval across every process (M1-68).
    poll_claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_sla_target_name"),)


# ---------------------------------------------------------------------------
# Uptime Samples (Sprint 25)
# ---------------------------------------------------------------------------


class UptimeSample(Base):
    """Raw availability probes for SLA targets."""

    __tablename__ = "uptime_samples"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    target_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sla_targets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True
    )
    up: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)  # poller | ingest
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class UptimeSample5m(Base):
    """5-minute downsampled availability probes."""

    __tablename__ = "uptime_samples_5m"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    target_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sla_targets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    up_pct: Mapped[float] = mapped_column(
        Numeric(5, 4, asdecimal=False), nullable=False
    )
    total_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    # Response-time rollups (v1.2) - preserved past raw-sample pruning so the
    # response-time history can span up to 365d. Null when no probe in the
    # bucket reported a latency.
    avg_latency_ms: Mapped[float | None] = mapped_column(
        Numeric(10, 2, asdecimal=False), nullable=True
    )
    min_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_samples: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class UptimeSample1h(Base):
    """1-hour downsampled availability probes."""

    __tablename__ = "uptime_samples_1h"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    target_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sla_targets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    up_pct: Mapped[float] = mapped_column(
        Numeric(5, 4, asdecimal=False), nullable=False
    )
    total_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    # Response-time rollups (v1.2) - see UptimeSample5m.
    avg_latency_ms: Mapped[float | None] = mapped_column(
        Numeric(10, 2, asdecimal=False), nullable=True
    )
    min_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_samples: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---------------------------------------------------------------------------
# SLOs (Sprint 25)
# ---------------------------------------------------------------------------


class SLO(Base):
    """Service Level Objectives linked to an SLA Target."""

    __tablename__ = "slos"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    target_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("sla_targets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Percentage 0-100 with up to 3 decimal places (e.g. 99.999). Numeric(6,3)
    # holds 100.000 and 99.999; the old Numeric(5,4) capped at 9.9999 and would
    # overflow on Postgres for any realistic SLA objective.
    objective_pct: Mapped[float] = mapped_column(
        Numeric(6, 3, asdecimal=False), nullable=False
    )
    window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    burn_alert_threshold: Mapped[float | None] = mapped_column(
        Numeric(10, 4, asdecimal=False), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Maintenance Windows (Sprint 25 + Sprint 35)
# ---------------------------------------------------------------------------


class MaintenanceWindow(Base):
    """Scheduled downtime suppressing SLA hits and paging fan-out."""

    __tablename__ = "maintenance_windows"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    rrule: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_ids: Mapped[list[str]] = mapped_column(
        JSONB_ON_POSTGRES, default=list, nullable=False
    )  # UUIDs as strings
    scope_type: Mapped[str] = mapped_column(
        String(20), default="global", nullable=False
    )  # global | service | roster | team
    scope_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    # Approval workflow: operator-requested windows start unapproved and do
    # not suppress alerts until an admin explicitly approves them.  Admin-created
    # windows default to approved=True and are immediately effective.
    approved: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # An operator's window tells the covered teams and admins once, when it
    # becomes active (O-05).
    announce_on_start: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    start_announced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_maintenance_windows_org_range", "org_id", "starts_at", "ends_at"),
        Index("ix_maintenance_windows_scope", "org_id", "scope_type", "scope_id"),
    )

    @property
    def scope_ids(self) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        if self.scope_id is not None:
            ids.append(self.scope_id)
        for raw in self.target_ids or []:
            try:
                value = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
            except (TypeError, ValueError):
                continue
            if value not in ids:
                ids.append(value)
        return ids


class UserNotificationPref(Base):
    """Per-user, per-org paging delivery preferences."""

    __tablename__ = "user_notification_prefs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    channels: Mapped[dict] = mapped_column(
        JSONB_ON_POSTGRES, default=dict, nullable=False
    )
    routing: Mapped[dict] = mapped_column(
        JSONB_ON_POSTGRES, default=dict, nullable=False
    )
    quiet_hours: Mapped[dict | None] = mapped_column(JSONB_ON_POSTGRES, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("user_id", "org_id", name="uq_user_notification_pref"),
        Index("ix_user_notification_prefs_org_user", "org_id", "user_id"),
    )


# ---------------------------------------------------------------------------
# In-app notifications (v1.2 - per-user notification center / bell)
# ---------------------------------------------------------------------------


class InAppNotification(Base):
    """A single per-user in-app notification surfaced by the bell / center.

    Persists the same lifecycle events OpsMender already pushes to external
    chat connectors (assignment, paging, approvals, incident state changes,
    AI-session lifecycle, @mentions, reliability) so an operator can catch up
    in-product. Scoped per (org, user); ``read_at`` drives the unread badge.
    """

    __tablename__ = "in_app_notifications"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Fine-grained event key, e.g. "incident.assigned", "approval.requested".
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    # Coarse grouping the user mutes against:
    # incident | approval | session | mention | reliability | account
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # In-app deep link, e.g. "/dashboard/incidents/<id>".
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (
        Index(
            "ix_in_app_notifications_user_created",
            "org_id",
            "user_id",
            "created_at",
        ),
        Index(
            "ix_in_app_notifications_user_unread",
            "org_id",
            "user_id",
            "read_at",
        ),
    )


# ---------------------------------------------------------------------------
# Bot connectors (Sprint 27)
# ---------------------------------------------------------------------------


class BotConnector(Base):
    """External chat bot connector configuration."""

    __tablename__ = "bot_connectors"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(150), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(
        String(30), nullable=False
    )  # telegram | signal | whatsapp | custom
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    credentials: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    allowed_capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    lanes: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=lambda: ["respond"]
    )
    status: Mapped[str] = mapped_column(
        String(30), default="not_configured", nullable=False
    )  # not_configured | configured | healthy | error | disabled
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    native_actions_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    callback_status: Mapped[str] = mapped_column(
        String(30), default="not_configured", nullable=False
    )
    callback_last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    callback_last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class BotUserLink(Base):
    """Map an external chat platform user to an OpsMender user account."""

    __tablename__ = "bot_user_links"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("bot_connectors.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_user_id: Mapped[str] = mapped_column(String(120), nullable=False)
    external_username: Mapped[str | None] = mapped_column(String(200), nullable=True)
    external_display_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    opsmender_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verified: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "connector_id",
            "platform_user_id",
            name="uq_bot_user_links_connector_platform_user",
        ),
    )


class BotActionAudit(Base):
    """Audit log entry for an inbound bot connector action."""

    __tablename__ = "bot_action_audit"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("bot_connectors.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    platform: Mapped[str] = mapped_column(String(30), nullable=False)
    chat_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    command: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    external_user_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True
    )


class IncidentNotificationReceipt(Base):
    """Provider receipt for an incident/session lifecycle notification.

    Rows are intentionally scoped to org + connector + channel so future
    adapters can decide whether to edit a prior message or post a follow-up.
    v1 adapters store receipts but do not advertise in-place updates.
    """

    __tablename__ = "incident_notification_receipts"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
    )
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("bot_connectors.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(30), nullable=False)
    external_channel_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    external_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    external_thread_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    lifecycle_event: Mapped[str] = mapped_column(String(80), nullable=False)
    rendered_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    event_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    can_update: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delivery_status: Mapped[str] = mapped_column(
        String(30), default="delivered", nullable=False
    )
    update_failed_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        Index(
            "ix_incident_notification_receipts_incident_connector",
            "org_id",
            "incident_id",
            "connector_id",
            "external_channel_id",
        ),
        Index(
            "ix_incident_notification_receipts_session",
            "org_id",
            "session_id",
        ),
    )


class IncidentTrackPost(Base):
    """Durable update-in-place pointer for a Track-lane status post."""

    __tablename__ = "incident_track_posts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("bot_connectors.id", ondelete="CASCADE"), nullable=False
    )
    external_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    channel_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "incident_id",
            "connector_id",
            name="uq_incident_track_posts_incident_connector",
        ),
        Index(
            "ix_incident_track_posts_org_incident",
            "org_id",
            "incident_id",
        ),
    )


class NativeActionInvocation(Base):
    """Idempotency and outcome record for a verified native chat action."""

    __tablename__ = "native_action_invocations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("bot_connectors.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(String(30), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    external_user_id: Mapped[str] = mapped_column(String(200), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(30), default="processing", nullable=False
    )
    result_status: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    callback_received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "connector_id",
            "idempotency_key",
            name="uq_native_action_invocation_key",
        ),
        Index(
            "ix_native_action_invocations_incident",
            "org_id",
            "incident_id",
        ),
    )


# ---------------------------------------------------------------------------
# Paging (Sprint 33) - teams, services, rosters, priority rules, assignments.
# Full data model lives in docs/PROMPT_CONTEXT.md (D-021 - Paging Model).
# ---------------------------------------------------------------------------


class Team(Base):
    __tablename__ = "teams"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("org_id", "slug", name="uq_team_slug"),)


class TeamMember(Base):
    __tablename__ = "team_members"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(20), default="member", nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("team_id", "user_id", name="uq_team_member"),)


class Service(Base):
    __tablename__ = "services"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(String(8), default="P2", nullable=False)
    alert_grouping: Mapped[str] = mapped_column(
        String(10), default="inherit", nullable=False
    )
    # Only a hash of the intake URL's secret is kept (S-108); the full URL is
    # shown once, on create and on rotate. The hint is the token's first
    # characters, so an admin can tell which URL a monitor uses.
    intake_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    intake_token_hint: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Strict allowlist of MCP server ids this service's sessions may use. Empty
    # means no MCP tools are available for sessions attached to the service.
    mcp_server_ids: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    model_config_ids: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    # Strict allowlist of integration connector ids this service may use. Empty
    # means NO integrations are available for the service (the owner chose
    # strict allowlist semantics). Existing services are backfilled with every
    # connector in their org by the migration so behavior is preserved; new
    # services start empty and must be granted explicitly.
    allowed_integration_connector_ids: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    # Per-service, per-connector action overrides keyed by connector id, e.g.
    # ``{"<connector_id>": {"ticket_lifecycle": false}}``. Only an explicit
    # ``false`` disables an action for this service; absent/true keeps the
    # connector's default behavior - so existing services are unaffected. Lets a
    # service keep an integration available to the agent while opting out of its
    # automatic ticket lifecycle (open/sync).
    integration_action_overrides: Mapped[dict] = mapped_column(
        JSON, default=dict, nullable=False
    )
    ai_default_tier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    external_refs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (UniqueConstraint("org_id", "slug", name="uq_service_slug"),)

    @property
    def intake_url_hint(self) -> str | None:
        if not self.intake_token_hint:
            return None
        return f"/api/v1/intake/{self.intake_token_hint}…"


class Roster(Base):
    __tablename__ = "rosters"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    time_zone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    pattern: Mapped[str] = mapped_column(String(20), default="weekly", nullable=False)
    pattern_length: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    coverage_start_time: Mapped[str] = mapped_column(
        String(8), default="09:00", nullable=False
    )
    coverage_end_time: Mapped[str] = mapped_column(
        String(8), default="17:00", nullable=False
    )
    handoff_time: Mapped[str] = mapped_column(
        String(8), default="09:00", nullable=False
    )
    handoff_day: Mapped[str | None] = mapped_column(String(12), nullable=True)
    anchor_date: Mapped[datetime] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class RosterMember(Base):
    __tablename__ = "roster_members"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    roster_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("rosters.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    position_index: Mapped[int] = mapped_column(Integer, nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    # Set when the member is taken off the Roster (removed, deactivated or
    # demoted to Viewer). The row keeps its place in the rotation, so the
    # others keep their shifts and this one's pass to the next (O-03).
    removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("roster_id", "user_id", name="uq_roster_member_user"),
        UniqueConstraint(
            "roster_id", "position_index", name="uq_roster_member_position"
        ),
    )


class RosterOverride(Base):
    __tablename__ = "roster_overrides"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    roster_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("rosters.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    covering_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ServiceRoster(Base):
    __tablename__ = "service_rosters"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    roster_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("rosters.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    __table_args__ = (
        UniqueConstraint("service_id", "roster_id", name="uq_service_roster"),
    )


class PriorityRule(Base):
    __tablename__ = "priority_rules"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    rule_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    condition: Mapped[dict] = mapped_column(JSON, nullable=False)
    priority: Mapped[str] = mapped_column(String(8), nullable=False)
    response_mode: Mapped[str | None] = mapped_column(String(30), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (Index("ix_priority_rules_org_index", "org_id", "rule_index"),)


class PriorityLLMOverrideLog(Base):
    __tablename__ = "priority_llm_override_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    rule_priority: Mapped[str] = mapped_column(String(8), nullable=False)
    llm_priority: Mapped[str] = mapped_column(String(8), nullable=False)
    llm_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class IncidentComment(Base):
    """An operator note on an incident (v1.2 - event/comment UX).

    Comments are human notes that surface on the incident command timeline. They
    are advisory context only - they never affect enforcement or the AI workflow.
    """

    __tablename__ = "incident_comments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(50), default="user", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_incident_comments_org_incident", "org_id", "incident_id"),
    )


class IncidentAssignment(Base):
    __tablename__ = "incident_assignments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assigned_to: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    assigned_by: Mapped[str] = mapped_column(String(30), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_incident_assignments_active",
            "incident_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
            sqlite_where=text("released_at IS NULL"),
        ),
    )


class IncidentResponder(Base):
    """A person asked to help with an incident besides its owner."""

    __tablename__ = "incident_responders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("incident_id", "user_id", name="uq_incident_responder"),
    )


class IncidentResponderRequest(Base):
    """A request for someone outside the handling team to join as a responder.

    Only the requested person accepts or declines. While pending it holds one
    of the incident's responder slots; it expires after 30 minutes and is
    cancelled when the incident closes.
    """

    __tablename__ = "incident_responder_requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # pending | accepted | declined | expired | cancelled
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_incident_responder_requests_pending",
            "incident_id",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("ix_incident_responder_requests_due", "status", "expires_at"),
    )


# ---------------------------------------------------------------------------
# Escalation chains (Sprint 34) - additive paging engine. State machine lives
# in backend/paging/escalation.py; the tables here only persist the chain
# definition + per-incident page log.
# ---------------------------------------------------------------------------


class EscalationChain(Base):
    __tablename__ = "escalation_chains"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class EscalationStep(Base):
    __tablename__ = "escalation_steps"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    chain_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("escalation_chains.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    target_type: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # roster | user | team
    target_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    # O-01: a new level waits 3 minutes before the next one pages.
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=180, nullable=False)
    notify_channels: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        UniqueConstraint("chain_id", "step_index", name="uq_escalation_step_index"),
    )


class ServiceEscalationChain(Base):
    __tablename__ = "service_escalation_chains"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    chain_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("escalation_chains.id", ondelete="CASCADE"), nullable=False
    )
    applies_when: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("service_id", "chain_id", name="uq_service_escalation_chain"),
    )


class IncidentPage(Base):
    """One row per page attempt - used as the audit log for the chain engine
    in Sprint 34. Sprint 35 will wire ``channel`` to real delivery surfaces."""

    __tablename__ = "incident_pages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    chain_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("escalation_chains.id", ondelete="SET NULL"), nullable=True
    )
    step_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    channel: Mapped[str] = mapped_column(String(40), default="recorded", nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True
    )
    ack_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ack_via: Mapped[str | None] = mapped_column(String(20), nullable=True)
    delivery_status: Mapped[str] = mapped_column(
        String(20), default="recorded", nullable=False
    )
    delivery_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index(
            "uq_incident_pages_recorded_round",
            "incident_id",
            "user_id",
            "step_index",
            "round",
            unique=True,
            postgresql_where=text("channel = 'recorded' AND step_index IS NOT NULL"),
            sqlite_where=text("channel = 'recorded' AND step_index IS NOT NULL"),
        ),
    )


# ---------------------------------------------------------------------------
# Per-incident chain run state (Sprint 34) - tracks current step, next
# deadline, soft-takeover window, etc. Separate from the chain *definition*.
# ---------------------------------------------------------------------------


class IncidentChainState(Base):
    __tablename__ = "incident_chain_states"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    chain_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("escalation_chains.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="running", nullable=False
    )  # running | paused | acked | exhausted | resolved | cancelled
    current_step_index: Mapped[int] = mapped_column(Integer, default=-1, nullable=False)
    round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    exhaustion_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_step_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    hard_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pending_takeover_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    pending_takeover_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # D-021 acknowledgement lock and snooze. While a chain is live
    # (running, paused, or acked with no finished_at), next_step_due_at is
    # when the next level fires unless someone intervenes: the level timeout
    # (running), the snooze end (paused), or the inactivity deadline (acked).
    paused_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_activity_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class NotificationEscalation(Base):
    """Per-(incident, user) staged notification escalation.

    Drives the priority's ordered routing stages: stage 0 fires immediately,
    each later stage fires after the prior stage's ``delay_seconds`` if the
    incident is still unacknowledged. Acknowledgement or resolution stops it.
    Independent of the chain engine (which escalates across people).
    """

    __tablename__ = "notification_escalations"
    __table_args__ = (
        UniqueConstraint(
            "incident_id", "user_id", name="uq_notification_escalation_incident_user"
        ),
        Index(
            "ix_notification_escalations_due", "org_id", "status", "next_stage_due_at"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    priority: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Ordered stages: [{"channel_id": str, "delay_seconds": int}, ...]
    stages: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="running", nullable=False
    )  # running | acked | resolved | exhausted | cancelled
    current_stage: Mapped[int] = mapped_column(Integer, default=-1, nullable=False)
    next_stage_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------------------------------------------------------------------
# AI incident memory (Sprint 45 - D-025)
# ---------------------------------------------------------------------------


class IncidentMemory(Base):
    """A short markdown lesson distilled from a successfully resolved incident.

    The agent reads matching memories at session start (advisory context) and
    writes a new one after `summarize` on resolved sessions. Operators can also
    author and edit memories by hand. Memory cannot bypass tier or skill
    enforcement - it is context only.
    """

    __tablename__ = "incident_memories"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    source_incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary_md: Mapped[str] = mapped_column(Text, nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # Feedback counts are no longer read or written; the columns stay.
    helpful_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unhelpful_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # v2 Phase 8 - operator-pinned memories are protected from bounded-growth
    # eviction. Never auto-deleted.
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_incident_memories_org_service", "org_id", "service_id"),
    )


class IncidentMemoryRecallLog(Base):
    """One row per (memory, session) surfacing event.

    Used for analytics, audit ("which memories shaped this session?"), and for
    populating the "Memories used" panel on the session detail page.
    """

    __tablename__ = "incident_memory_recall_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    memory_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("incident_memories.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    surfaced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    score: Mapped[float | None] = mapped_column(Numeric(6, 3), nullable=True)

    __table_args__ = (
        Index("ix_incident_memory_recall_session", "session_id", "surfaced_at"),
    )


# ---------------------------------------------------------------------------
# Data retention (Sprint 53)
# ---------------------------------------------------------------------------


class RetentionConfig(Base):
    """Per-org per-category TTL for high-volume log tables (Sprint 53).

    Categories under retention control:
        - audit_entries
        - ingest_log
        - incident_memory_recall_log
        - bot_action_audit

    ``ttl_days`` semantics:
        - NULL => retention disabled for this category (never auto-delete).
        - integer >= 1 => rows older than (now - ttl_days) are pruned by the
          nightly RetentionScheduler.

    When no row exists for an (org, category) pair, the pruner falls back to
    the system default of 90 days (Sprint 53 D-026).
    """

    __tablename__ = "retention_configs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    ttl_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_pruned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_pruned_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("org_id", "category", name="uq_retention_org_category"),
    )


# ---------------------------------------------------------------------------
# Indexes the migrations create, declared so the models describe the same
# schema (M1-47).
# ---------------------------------------------------------------------------

Index("ix_audit_entries_session_id", AuditEntry.session_id)
Index(
    "ix_incidents_external_fingerprint", Incident.external_source, Incident.external_id
)
Index("ix_ingest_log_token_id", IngestLog.ingest_token_id)
Index("ix_ingest_log_created_at", IngestLog.created_at)
Index("ix_org_invites_org_id", OrgInvite.org_id)
Index("ix_org_invites_email", OrgInvite.email)
Index("ix_password_reset_tokens_user_id", PasswordResetToken.user_id)
Index("ix_saml_assertion_replays_expires_at", SAMLAssertionReplay.expires_at)
Index("ix_services_intake_token_hash", Service.intake_token_hash, unique=True)
Index("ix_session_messages_session_id", SessionMessage.session_id)
Index(
    "ix_sessions_org_model_config_status",
    Session.org_id,
    Session.model_config_id,
    Session.status,
)
Index(
    "ix_sessions_org_status_queued", Session.org_id, Session.status, Session.queued_at
)
