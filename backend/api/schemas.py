"""Pydantic request/response schemas for the OpsMender API.

All schemas live in one file to avoid circular imports and make it easy
to see the full API surface at a glance.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, ValidationError, field_validator

# ---------------------------------------------------------------------------
# Shared validators
# ---------------------------------------------------------------------------

_PHONE_RE = re.compile(r"^\+?[0-9]{6,20}$")


def _normalize_optional_phone(value: Optional[str]) -> Optional[str]:
    """Validate an optional phone number - only ``+`` and digits allowed.

    Strips spaces/dashes/parentheses/dots (common formatting) before checking,
    so operators can paste "+1 (415) 555-0100" and we store "+14155550100".
    Empty/blank clears the value (returns ``None``). A leading ``+`` is the only
    non-digit permitted in the stored form.
    """

    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    cleaned = (
        stripped.replace(" ", "")
        .replace("-", "")
        .replace("(", "")
        .replace(")", "")
        .replace(".", "")
    )
    if not _PHONE_RE.match(cleaned):
        raise ValueError(
            "Phone number may contain only digits and an optional leading '+' "
            "(6-20 digits)."
        )
    return cleaned


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    username: Optional[str] = Field(default=None, min_length=3, max_length=150)
    email: str = Field(..., max_length=255)  # EmailStr needs email-validator
    password: str = Field(..., min_length=8)
    role: str = Field(default="viewer", pattern="^(admin|operator|viewer)$")


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LoginResponse(BaseModel):
    access_token: Optional[str] = None
    token_type: str = "bearer"
    mfa_required: bool = False
    mfa_token: Optional[str] = None
    mfa_enrollment_required: bool = False


class MFASetupResponse(BaseModel):
    secret: str
    otpauth_url: str
    qr_data_url: str


class MFAConfirmRequest(BaseModel):
    totp_code: str = Field(..., min_length=6, max_length=8)


class MFAConfirmResponse(BaseModel):
    recovery_codes: list[str]


class MFAVerifyRequest(BaseModel):
    mfa_token: str
    totp_code: Optional[str] = Field(default=None, min_length=6, max_length=8)
    recovery_code: Optional[str] = Field(default=None, min_length=8, max_length=32)


class MFADisableRequest(BaseModel):
    totp_code: Optional[str] = Field(default=None, min_length=6, max_length=8)
    recovery_code: Optional[str] = Field(default=None, min_length=8, max_length=32)


class MFAStatusResponse(BaseModel):
    enabled: bool
    required: bool
    recovery_codes_remaining: int = 0


class OrganizationMFASettingsUpdate(BaseModel):
    mfa_required: bool


class OrganizationMFASettingsResponse(BaseModel):
    org_id: uuid.UUID
    mfa_required: bool


class SSOHintRequest(BaseModel):
    email: str = Field(..., max_length=255)


class SSOHintResponse(BaseModel):
    provider: str = Field(pattern="^(local|oidc|saml)$")
    label: str
    login_path: Optional[str] = None
    org_slug: Optional[str] = None


class UserResponse(BaseModel):
    id: uuid.UUID
    username: Optional[str] = None
    email: str
    auth_source: str = "local"
    role: str
    is_active: bool
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    avatar_color: Optional[str] = None
    phone: Optional[str] = None
    # Uploaded profile picture. ``has_avatar`` is cheap (set from a timestamp
    # column); ``avatar_url`` is a data URL populated only where the image bytes
    # are loaded (e.g. /auth/me), so list responses stay lean.
    has_avatar: bool = False
    avatar_url: Optional[str] = None
    must_change_password: bool = False
    mfa_enabled: bool = False
    mfa_enrollment_required: bool = False
    primary_org_id: Optional[uuid.UUID] = None
    created_at: datetime
    # Sprint 56: soft-delete marker. When set, the user is hidden from
    # active lists; clicking through to a per-user page should render
    # the deleted-state placeholder rather than the editable detail.
    deleted_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class UserListResponse(BaseModel):
    items: list[UserResponse]
    total: int


class ApiTokenCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    role: str = Field(..., pattern="^(admin|operator|viewer)$")


class ApiTokenResponse(BaseModel):
    id: uuid.UUID
    name: str
    token_prefix: str
    role: str
    created_by: uuid.UUID
    created_at: datetime
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ApiTokenListResponse(BaseModel):
    items: list[ApiTokenResponse]
    total: int


class ApiTokenCreateResponse(ApiTokenResponse):
    token: str


class UserCreateRequest(BaseModel):
    """Admin creates a local user directly (no invite link required).

    The password is temporary: by default the user is forced to change it on
    first login (``require_password_change``).
    """

    username: str = Field(..., min_length=3, max_length=150)
    email: str = Field(..., max_length=255)
    role: str = Field(..., pattern="^(admin|operator|viewer)$")
    password: str = Field(..., min_length=8)
    is_active: bool = True
    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)
    require_password_change: bool = True


class TemporaryPasswordResponse(BaseModel):
    """One-time temporary password shown to the admin after a manual reset."""

    user_id: uuid.UUID
    temporary_password: str
    must_change_password: bool = True


# ---------------------------------------------------------------------------
# Sprint 56 - People surface
# ---------------------------------------------------------------------------


class RosterImpactItem(BaseModel):
    roster_id: uuid.UUID
    roster_name: str
    on_current_shift: bool
    # Who takes the current shift once this person leaves, when they hold it.
    current_shift_taken_by: Optional[str] = None


class RosterImpactResponse(BaseModel):
    """The Rosters a person leaves on demotion to Viewer or deactivation."""

    items: list[RosterImpactItem]


class UserUpdateRequest(BaseModel):
    """Admin-only patch of a user's role, active state, and profile fields."""

    role: Optional[str] = Field(default=None, pattern="^(admin|operator|viewer)$")
    is_active: Optional[bool] = None
    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)


class MeUpdateRequest(BaseModel):
    """Self-service profile edit for the current user."""

    username: Optional[str] = Field(default=None, min_length=3, max_length=150)
    email: Optional[str] = Field(default=None, max_length=255)
    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)
    avatar_color: Optional[str] = Field(default=None, max_length=20)
    # Optional phone for SMS / Voice Call paging. "" clears it; otherwise only
    # digits and an optional leading "+" are accepted (normalized on save).
    phone: Optional[str] = Field(default=None, max_length=32)

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_optional_phone(value)


class MePasswordChangeRequest(BaseModel):
    """Self-service password change - verify current, set new."""

    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8)


class PasswordResetMintResponse(BaseModel):
    """Returned to the admin when minting a reset URL.

    The raw URL is shown exactly once. ``email_sent`` is True only when
    SMTP is configured AND the message was successfully handed to the
    server; on any failure the admin still has the copy-paste URL.
    """

    url: str
    expires_at: datetime
    email_sent: bool = False
    email_error: Optional[str] = None


class PasswordResetConsumeRequest(BaseModel):
    """Public - recipient consumes the token by setting a new password."""

    password: str = Field(..., min_length=8)


class SoftDeletePreconditions(BaseModel):
    """Surfaces blockers before the admin commits to the delete."""

    is_active: bool
    roster_memberships: int
    can_delete: bool


# --- Invites (Sprint 56 Step 4) ---


class InviteCreateRequest(BaseModel):
    """Admin mints a new org invite."""

    email: str = Field(..., max_length=255)
    role: str = Field(..., pattern="^(admin|operator|viewer)$")
    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)


class InviteResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    email: str
    role: str
    invited_by_user_id: Optional[uuid.UUID] = None
    expires_at: datetime
    accepted_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    created_at: datetime
    # Derived status the UI groups by: pending | accepted | expired | revoked.
    status: str

    model_config = {"from_attributes": True}


class InviteListResponse(BaseModel):
    items: list[InviteResponse]
    total: int


class InviteCreatedResponse(BaseModel):
    """Admin-facing response after minting a new invite.

    ``url`` is the one-time accept link - shown once. ``email_sent`` is
    True only when SMTP is configured AND the message was successfully
    handed to the server.
    """

    invite: InviteResponse
    url: str
    email_sent: bool = False
    email_error: Optional[str] = None


class InvitePublicResponse(BaseModel):
    """Returned to the recipient when they GET /invites/{token}.

    Deliberately limited: only the fields the accept page needs to
    render (org name, email the invite was sent to, role they'll get,
    expiry). No internal IDs or token data.
    """

    email: str
    role: str
    org_name: str
    expires_at: datetime
    first_name: Optional[str] = None
    last_name: Optional[str] = None


class InviteAcceptRequest(BaseModel):
    """Recipient consumes the token by setting username + password (+ names)."""

    username: str = Field(..., min_length=3, max_length=150)
    password: str = Field(..., min_length=8)
    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)


# ---------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------


class IncidentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    description: str = Field(..., min_length=1)
    severity: Optional[str] = Field(
        default=None, pattern="^(critical|high|medium|low)$"
    )
    service_id: Optional[uuid.UUID] = None
    external_id: Optional[str] = Field(default=None, max_length=500)
    external_source: Optional[str] = Field(default=None, max_length=100)


class IncidentUpdate(BaseModel):
    status: Optional[str] = Field(default=None, pattern="^(open|in_progress|resolved)$")
    severity: Optional[str] = Field(
        default=None, pattern="^(critical|high|medium|low)$"
    )
    service_id: Optional[uuid.UUID] = None
    service_id_set: bool = False
    handoff_reason: Optional[str] = Field(default=None, max_length=500)


class IncidentResponse(BaseModel):
    id: uuid.UUID
    title: str
    description: str
    status: str
    severity: Optional[str]
    service_id: Optional[uuid.UUID] = None
    ingestion_model_config_id: Optional[uuid.UUID] = None
    service_name: Optional[str] = None
    team_id: Optional[uuid.UUID] = None
    team_name: Optional[str] = None
    external_id: Optional[str] = None
    external_source: Optional[str] = None
    correlated_count: int = 0
    flapping: bool = False
    # Combine incidents (v1.2): set on a secondary that was folded into a
    # primary (status then == "merged").
    merged_into_incident_id: Optional[uuid.UUID] = None
    created_at: datetime
    updated_at: datetime
    # First-acknowledgment timestamp (MTTA). Null until someone takes/acks the
    # incident; set once and never overwritten.
    acknowledged_at: Optional[datetime] = None

    # -- Responder / assignment state (Part 6) -----------------------------
    # Computed by the route so the list doesn't infer from detail-only state.
    # responder_state: awaiting | assigned | escalated | unassigned.
    # A *_display_name of null with a non-null *_user_id means the user was
    # deleted (frontend renders "Deleted user <id>").
    responder_user_id: Optional[uuid.UUID] = None
    responder_display_name: Optional[str] = None
    responder_email: Optional[str] = None
    responder_state: str = "unassigned"
    acknowledged_by_user_id: Optional[uuid.UUID] = None
    acknowledged_by_display_name: Optional[str] = None
    escalated_to_user_id: Optional[uuid.UUID] = None
    escalated_to_display_name: Optional[str] = None

    # -- AI session state --------------------------------------------------
    # Computed by the route from the incident's linked sessions so the list can
    # show an "AI in progress" indicator without a detail fetch.
    # ai_session_active is True when a session is `active` or `awaiting_approval`;
    # ai_session_status carries the representative session status (an in-progress
    # session wins, otherwise the latest by start time), or null when the
    # incident has never had a session.
    ai_session_active: bool = False
    ai_session_status: Optional[str] = None

    model_config = {"from_attributes": True}


class FireTestIncidentRequest(BaseModel):
    service_id: Optional[uuid.UUID] = None


class FireTestIncidentResponse(BaseModel):
    incident: IncidentResponse
    resolved_tier: int
    auto_start_status: str = Field(pattern="^(queued|skipped|failed)$")
    auto_start_reason: Optional[str] = None
    message: str


class IncidentCreateResponse(IncidentResponse):
    """Manual incident creation result.

    Extends the incident record (so ``id`` etc. stay top-level) with the AI
    auto-start outcome. ``auto_start_status``: ``queued`` (a T0 session was
    scheduled), ``skipped`` (T1/T2 - waits for acknowledgment), or ``failed``
    (e.g. no model configured).
    """

    resolved_tier: int
    auto_start_status: str = Field(pattern="^(queued|skipped|failed)$")
    auto_start_reason: Optional[str] = None
    auto_start_message: str


class IncidentListResponse(BaseModel):
    items: list[IncidentResponse]
    # How many incidents match the list's filters, whatever its limit and
    # offset.
    total: int
    # {status: {severity: count}} of the incidents the list's other filters
    # match, whatever its status and severity filters; an incident without a
    # severity is under "none", and merged incidents are counted only when
    # the status filter names them. Empty in the merged-incidents list.
    status_severity_counts: dict[str, dict[str, int]] = Field(default_factory=dict)


class IncidentCombineRequest(BaseModel):
    """Fold one or more secondary incidents into a primary (incident merge)."""

    secondary_ids: list[uuid.UUID] = Field(..., min_length=1)
    note: Optional[str] = Field(default=None, max_length=2000)


class IncidentCombineResponse(BaseModel):
    primary: IncidentResponse
    merged_incident_ids: list[uuid.UUID]
    moved_comments: int
    stopped_sessions: int


class MergedIncidentLookupRequest(BaseModel):
    # The bulk action's own limit: one lookup covers any selection.
    incident_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)


class MergedIncidentRef(BaseModel):
    id: uuid.UUID
    title: str
    merged_into_incident_id: Optional[uuid.UUID]


class MergedIncidentListResponse(BaseModel):
    """Incidents combined into the given ones: a permanent delete of those
    deletes these too, so the confirmation lists them."""

    items: list[MergedIncidentRef]


# Sprint 61 Step 4 - postmortem authoring surface. The default template
# is returned alongside the stored markdown so a fresh incident's editor
# can prefill the section headings without the frontend hardcoding the
# canonical structure.
DEFAULT_POSTMORTEM_TEMPLATE = """## Summary
Briefly describe what happened and the user-visible impact.

## Impact
Who was affected, for how long, and how badly.

## Timeline
- HH:MM UTC: first signal
- HH:MM UTC: acknowledged
- HH:MM UTC: mitigated
- HH:MM UTC: fully resolved

## Root cause
What was the underlying technical cause.

## Resolution
What you changed to stop the bleeding, and what's still in flight.

## Lessons learned
What worked, what didn't, what to change for next time.

## Memory candidates
Short, durable lessons to save into OpsMender memory so future sessions benefit. One bullet per memory.
"""


class IncidentPostmortemResponse(BaseModel):
    incident_id: uuid.UUID
    postmortem_md: Optional[str]
    postmortem_updated_at: Optional[datetime]
    template: str = DEFAULT_POSTMORTEM_TEMPLATE
    # Admins and the handling team's operators write the postmortem, the same
    # rule as resolving; everyone else reads it.
    can_edit: bool = False


class IncidentPostmortemUpdate(BaseModel):
    postmortem_md: Optional[str] = Field(default=None, max_length=100_000)


class PostmortemDraftResponse(BaseModel):
    """A postmortem draft assembled from the AI session trail (v2 Phase 7)."""

    incident_id: uuid.UUID
    draft: str
    source_session_ids: list[uuid.UUID]


class IncidentCommentCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=5000)


class IncidentCommentResponse(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    body: str
    author_user_id: Optional[uuid.UUID] = None
    author_label: Optional[str] = None
    source: str = "user"
    created_at: datetime
    updated_at: datetime


class IncidentCommentListResponse(BaseModel):
    items: list[IncidentCommentResponse]
    total: int


class PostmortemMemoryCandidate(BaseModel):
    """One memory created (or skipped) from the postmortem's candidates."""

    memory_id: Optional[uuid.UUID] = None
    title: str
    created: bool


class PostmortemMemoryCandidatesResponse(BaseModel):
    """Result of turning a postmortem's Memory-candidates bullets into memories."""

    created: int = 0
    skipped: int = 0
    items: list[PostmortemMemoryCandidate] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


class SessionCreate(BaseModel):
    incident_id: Optional[uuid.UUID] = None
    # AI Autonomy Tier: 0 Autonomous · 1 Approval Required · 2 Advisory Only.
    # When omitted, the resolver applies service → skill → org → Tier 2.
    tier: Optional[int] = Field(default=None, ge=0, le=2)
    model_provider: Optional[str] = None
    model_id: Optional[str] = None
    initial_briefing: Optional[str] = Field(default=None, max_length=10000)
    force: bool = False


class SessionOverrideRequest(BaseModel):
    """Intercept a running session: stop the AI and continue under operator
    control at a less-autonomous tier (Tier 1 Approval Required or Tier 2
    Advisory Only). Cannot override into Tier 0."""

    tier: int = Field(..., ge=1, le=2)


class SessionModelSwitchRequest(BaseModel):
    model_config_id: uuid.UUID


class SessionResponse(BaseModel):
    id: uuid.UUID
    incident_id: Optional[uuid.UUID]
    workflow_profile_id: Optional[uuid.UUID]
    model_config_id: Optional[uuid.UUID]
    allowed_model_config_ids: list[uuid.UUID] = Field(default_factory=list)
    tier: int
    model_provider: Optional[str]
    model_id: Optional[str]
    status: str
    summary: Optional[str]
    queued_at: Optional[datetime]
    queue_expires_at: Optional[datetime]
    queue_reason: Optional[str]
    force_started: bool = False
    capacity_warning: Optional[str] = None
    started_at: datetime
    ended_at: Optional[datetime]
    tier0_max_session_seconds: Optional[int] = None

    model_config = {"from_attributes": True}


class SessionListResponse(BaseModel):
    items: list[SessionResponse]
    # How many sessions match the list's filters, whatever its limit and
    # offset.
    total: int


# -- Session orchestration overview (v2 Phase 3) -----------------------------


class ModelCapacityRow(BaseModel):
    """Per-model concurrency occupancy for the orchestration overview."""

    model_config_id: uuid.UUID
    name: str
    provider: str
    model_id: str
    max_concurrent_sessions: Optional[int] = None  # None / 0 = unlimited
    running: int = 0

    model_config = {"from_attributes": True}


class OrchestrationSession(BaseModel):
    """A live (running / awaiting-approval / queued) session for the overview."""

    session_id: uuid.UUID
    incident_id: Optional[uuid.UUID]
    incident_title: Optional[str] = None
    priority: Optional[str] = None
    status: str
    tier: int
    model_config_id: Optional[uuid.UUID]
    model_name: Optional[str] = None
    queued_at: Optional[datetime] = None
    queue_expires_at: Optional[datetime] = None
    queue_reason: Optional[str] = None
    queue_rank: Optional[int] = None
    force_started: bool = False
    started_at: datetime


class QueueReprioritizeRequest(BaseModel):
    """Move a queued session within the drain order (v2 queue admin)."""

    direction: str = Field(pattern="^(front|back|up|down)$")


class OrchestrationOverview(BaseModel):
    """Running + queued sessions and per-model occupancy."""

    models: list[ModelCapacityRow]
    active_sessions: list[OrchestrationSession]
    queued_sessions: list[OrchestrationSession]
    active_total: int
    queued_total: int


# -- Rollback (Sprint 17) ----------------------------------------------------


class SessionRollbackRequest(BaseModel):
    """Trigger rollback of a session's executed operations.

    ``mcp_server`` names the MCP server to connect to for issuing the
    compensating-inverse calls.  When ``dry_run=true`` the endpoint
    returns the rollback plan without actually invoking any inverse.
    """

    mcp_server: Optional[str] = Field(
        default=None,
        description="MCP server name. Required unless dry_run is true.",
    )
    dry_run: bool = False


class RollbackStepResponse(BaseModel):
    original_tool: str
    inverse_tool: Optional[str]
    parameters: dict[str, Any]
    status: str  # succeeded | failed | skipped_no_inverse | skipped_not_permitted
    error: Optional[str] = None


class SessionRollbackResponse(BaseModel):
    session_id: uuid.UUID
    dry_run: bool
    attempted: int
    succeeded: int
    failed: int
    skipped: int
    steps: list[RollbackStepResponse]


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class AuditEntryResponse(BaseModel):
    id: uuid.UUID
    session_id: Optional[uuid.UUID]
    timestamp: datetime
    tier: int
    entry_type: str
    tool_name: Optional[str]
    tool_parameters: Optional[dict[str, Any]]
    result: Optional[dict[str, Any]]
    permitted: bool
    block_reason: Optional[str]
    duration_ms: Optional[int]

    model_config = {"from_attributes": True}


class AuditListResponse(BaseModel):
    items: list[AuditEntryResponse]
    total: int


class ApprovalRequestResponse(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    session_tier: Optional[int] = None
    action: dict[str, Any]
    justification: Optional[str]
    # Set on a request a session made in a later planning round (M1-166):
    # the calls it had made when it asked. Empty for a first plan's request.
    evidence: Optional[dict[str, Any]] = None
    status: str
    resolution_note: Optional[str] = None
    requested_at: datetime
    resolved_at: Optional[datetime]
    resolved_by: Optional[uuid.UUID]
    expires_at: datetime
    extension_count: int = 0
    extension_notified_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ApprovalRedirectRequest(BaseModel):
    """Tier 1 redirect - free-text steering the AI folds into its next plan."""

    guidance: str = Field(..., min_length=1, max_length=4000)


class ApprovalListResponse(BaseModel):
    items: list[ApprovalRequestResponse]
    # How many requests match the status and session filters, whatever the
    # page's limit and offset.
    total: int
    # {status: count} across the org's requests, or one session's when the
    # list is scoped to it, whatever the status filter: the status filter's
    # per-status counts.
    status_counts: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# In-app notifications (v1.2 - notification center / bell)
# ---------------------------------------------------------------------------


class InAppNotificationResponse(BaseModel):
    id: uuid.UUID
    event_type: str
    category: str
    title: str
    body: Optional[str] = None
    link: Optional[str] = None
    incident_id: Optional[uuid.UUID] = None
    session_id: Optional[uuid.UUID] = None
    read_at: Optional[datetime] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class InAppNotificationListResponse(BaseModel):
    items: list[InAppNotificationResponse]
    total: int
    unread: int


class UnreadCountResponse(BaseModel):
    unread: int


class MarkReadResponse(BaseModel):
    updated: int


def is_clock(value: object) -> bool:
    """``HH:MM`` on a 24-hour clock."""
    try:
        h, m = (int(part) for part in str(value).split(":"))
    except ValueError:
        return False
    return 0 <= h < 24 and 0 <= m < 60


class QuietHours(BaseModel):
    enabled: bool = False
    start: Optional[str] = None  # "HH:MM"
    end: Optional[str] = None  # "HH:MM"
    tz: str = "UTC"

    def well_formed(self) -> bool:
        """Enabled quiet hours need an HH:MM start and end."""
        return not self.enabled or (is_clock(self.start) and is_clock(self.end))


def _inbox_quiet_hours_ok(value: object) -> bool:
    """The Inbox quiet hours under ``routing.in_app`` (M1-59): absent, or a
    well-formed ``QuietHours``."""
    if value is None:
        return True
    try:
        return QuietHours.model_validate(value, strict=True).well_formed()
    except ValidationError:
        return False


class NotificationPreferencesResponse(BaseModel):
    # Categories the user has muted (no in-app notification is created).
    muted_categories: list[str] = Field(default_factory=list)
    quiet_hours: Optional[QuietHours] = None
    # All mutable categories, so the UI can render a toggle per category.
    categories: list[str] = Field(default_factory=list)


class NotificationPreferencesUpdate(BaseModel):
    muted_categories: Optional[list[str]] = None
    quiet_hours: Optional[QuietHours] = None


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class ConfigResponse(BaseModel):
    tier: int
    mcp_servers: list[dict[str, Any]]
    audit_output: str
    logging_level: str
    # Sprint 56: surface the deployment-level booleans the UI needs.
    # Read from env at process start; not editable from the UI.
    smtp_configured: bool = False
    # Sprint 64: visibility flags for the simple-by-default auth UX.
    # ``advanced_auth_enabled`` (env-driven) and the two
    # ``*_configured`` booleans (per-tenant DB lookup) together let the
    # frontend decide whether to render SSO/SAML admin surfaces.
    # Frontend rule: show advanced auth settings when
    # ``advanced_auth_enabled || sso_configured || saml_configured``.
    advanced_auth_enabled: bool = False
    sso_configured: bool = False
    saml_configured: bool = False
    # v1 paging: the absolute base URL the frontend uses to render a
    # service's full alert intake URL. Sourced from
    # ``OPSMENDER_PUBLIC_BASE_URL``; null when unset, in which case the
    # browser falls back to ``window.location.origin``.
    public_base_url: Optional[str] = None
    alert_grouping_default: bool = False


class SetupChecklistResponse(BaseModel):
    """First-run setup checklist state (Sprint 43 P0 #1).

    Each flag indicates whether the org has completed that setup step.
    The frontend renders the checklist when ``all_complete`` is false
    and hides it otherwise. ``paging_service_added`` is marked optional
    so a fresh org with the other four checked off is considered done.
    """

    model_configured: bool
    mcp_server_added: bool
    integration_connected: bool
    skill_defined: bool
    ingest_token_created: bool
    paging_service_added: bool
    all_complete: bool


class ConfigUpdate(BaseModel):
    # Default AI Autonomy Tier: 0 Autonomous · 1 Approval Required · 2 Advisory.
    tier: Optional[int] = Field(default=None, ge=0, le=2)
    logging_level: Optional[str] = Field(
        default=None,
        pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$",
        description=(
            "Python logging level. Higher levels suppress lower-priority records. "
            "DEBUG keeps everything; CRITICAL only keeps fatal events."
        ),
    )
    alert_grouping_default: Optional[bool] = None


class VoiceSettingsResponse(BaseModel):
    configured: bool = False
    enabled: bool = True
    account_sid: str = ""
    auth_token_set: bool = False
    # The stored token cannot be opened with this server's secret key
    # (M1-219): Test fails and a save with calling on needs it entered
    # again. Never a value.
    auth_token_unreadable: bool = False
    sms_from_number: str = ""
    voice_from_number: Optional[str] = None
    source: Optional[str] = None


class VoiceSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    account_sid: Optional[str] = None
    auth_token: Optional[str] = None
    sms_from_number: Optional[str] = None
    voice_from_number: Optional[str] = None


class ChannelAvailabilityResponse(BaseModel):
    sms: bool = False
    voice: bool = False


class VoiceSettingsTestResponse(BaseModel):
    ok: bool
    message: str


class ModelConfigResponse(BaseModel):
    id: uuid.UUID
    name: str
    provider: str
    model_id: str
    api_key_env_var: Optional[str]
    # The saved key setting is not a variable name (most likely a key pasted
    # before such values were refused); it is hidden until the config is edited.
    key_setting_invalid: bool = False
    base_url: Optional[str]
    api_version: Optional[str]
    provider_meta: Optional[dict[str, str]]
    max_tokens: int
    temperature: float
    max_concurrent_sessions: Optional[int]
    is_default: bool
    is_active: bool = True
    created_at: datetime

    model_config = {"from_attributes": True}


class ModelConfigListResponse(BaseModel):
    items: list[ModelConfigResponse]
    total: int


class ModelConfigValidationIssue(BaseModel):
    code: str
    message: str


class ModelConfigSaveResponse(BaseModel):
    config: ModelConfigResponse
    warnings: list[ModelConfigValidationIssue] = Field(default_factory=list)


class ModelBootstrapStatusResponse(BaseModel):
    needs_setup: bool
    has_configs: bool
    has_default: bool
    default_config: Optional[ModelConfigResponse] = None


class ModelConfigTestResponse(BaseModel):
    """Result of a live connection test against a saved model config."""

    ok: bool
    latency_ms: Optional[int] = None
    detail: Optional[str] = None  # short success note (e.g. echoed response head)
    error: Optional[str] = None  # failure reason when ok is False


class ModelConfigUpdate(BaseModel):
    name: Optional[str] = None
    provider: str = Field(
        pattern="^(anthropic|openai|azure_openai|bedrock|vertex_ai|ollama|lmstudio|openai_compatible|qwen|deepseek|kimi)$"
    )
    model_id: str = Field(..., min_length=1, max_length=200)
    api_key_env_var: Optional[str] = Field(default=None, max_length=100)
    base_url: Optional[str] = Field(default=None, max_length=500)
    api_version: Optional[str] = Field(default=None, max_length=50)
    provider_meta: Optional[dict[str, str]] = None
    max_tokens: int = Field(default=4096, ge=1, le=200000)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_concurrent_sessions: Optional[int] = Field(default=None, ge=0, le=10000)


class MCPServerResponse(BaseModel):
    id: uuid.UUID
    name: str
    transport: str
    command: Optional[str]
    args: Optional[list[str]]
    url: Optional[str]
    env_vars: Optional[dict[str, str]]
    # Names of the environment variables. Command, args, URL and environment
    # values carry credentials and go to admins only; everyone else gets the
    # key names (M1-29).
    env_keys: list[str] = Field(default_factory=list)
    # Saved before v1.2 and not edited since: still receives every variable
    # of the app. Saving the server lists what it needs and clears this.
    inherit_env: bool = False
    is_active: bool
    created_at: datetime
    has_token: bool
    # The stored token or environment values cannot be opened with this
    # server's secret key (M1-211): they are entered again, cleared, or read
    # again once the key is restored or rotated. Never a value; shown to
    # everyone who sees the server, as has_token is.
    token_unreadable: bool = False
    env_vars_unreadable: bool = False
    # OAuth 2.1 connection status: "connected" when a valid token row exists;
    # "reconnect_needed" when the token expired with no refresh token; None
    # when no OAuth credentials have been obtained for this server.
    oauth_status: Optional[str] = None


class MCPServerListResponse(BaseModel):
    items: list[MCPServerResponse]
    total: int


class MCPServerStatusResponse(BaseModel):
    server_id: uuid.UUID
    status: str
    last_successful_call_at: Optional[datetime] = None
    last_error: Optional[str] = None


class MCPServerStatusListResponse(BaseModel):
    items: list[MCPServerStatusResponse]
    total: int


class MCPServerUpsert(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    transport: str = Field(pattern="^(stdio|sse|http)$")
    command: Optional[str] = Field(default=None, max_length=500)
    args: Optional[list[str]] = None
    url: Optional[str] = Field(default=None, max_length=1000)
    token: Optional[str] = None
    clear_token: bool = False
    env_vars: Optional[dict[str, str]] = None
    # Clears the stored environment values, as clear_token clears the
    # token: it wins over env_vars sent with it. Needed for values this
    # server's key cannot open, where a save that sends none is refused
    # (M1-205).
    clear_env_vars: bool = False
    is_active: bool = True


class MCPServerTestResponse(BaseModel):
    success: bool
    detail: str
    tool_count: int = 0
    tool_names: list[str] = Field(default_factory=list)


_ASSIGNMENT_PATTERN = "^(unassigned|global|server|integration)$"


class SkillResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: Optional[str]
    mcp_server_id: Optional[uuid.UUID]
    integration_connector_id: Optional[uuid.UUID]
    assignment: str = "global"
    content_md: str
    conversion_notice: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SkillListResponse(BaseModel):
    items: list[SkillResponse]
    total: int


class SkillCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    content_md: str = Field(..., min_length=1)
    description: Optional[str] = None
    mcp_server_id: Optional[uuid.UUID] = None
    integration_connector_id: Optional[uuid.UUID] = None
    assignment: Optional[str] = Field(default=None, pattern=_ASSIGNMENT_PATTERN)


class SkillUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    content_md: str = Field(..., min_length=1)
    description: Optional[str] = None
    mcp_server_id: Optional[uuid.UUID] = None
    integration_connector_id: Optional[uuid.UUID] = None
    assignment: Optional[str] = Field(default=None, pattern=_ASSIGNMENT_PATTERN)


class SkillCloneRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    mcp_server_id: Optional[uuid.UUID] = None
    integration_connector_id: Optional[uuid.UUID] = None
    description: Optional[str] = None
    assignment: Optional[str] = Field(default=None, pattern=_ASSIGNMENT_PATTERN)


class SkillTemplateOption(BaseModel):
    id: str
    label: str
    description: str


class SkillTemplateResponse(BaseModel):
    """A fresh 3-tier MCP Skill template (not yet saved)."""

    name: str
    content_md: str
    template: str = "blank"
    templates: list[SkillTemplateOption] = Field(default_factory=list)


class SkillDiscoverRequest(BaseModel):
    """Discover an MCP server or integration connector tool source."""

    mcp_server_id: Optional[uuid.UUID] = None
    integration_connector_id: Optional[uuid.UUID] = None


class SkillDiscoveredTool(BaseModel):
    """One discovered MCP tool with a heuristic classification suggestion."""

    name: str
    description: Optional[str] = None
    suggested_classification: str  # "safe" | "caution" | "destructive"
    generic: bool = False
    suggested_deny: bool = False
    needs_review: bool = False
    rationale: str = ""


class SkillDiscoverResponse(BaseModel):
    mcp_server_id: Optional[uuid.UUID] = None
    mcp_server_name: Optional[str] = None
    integration_connector_id: Optional[uuid.UUID] = None
    integration_connector_name: Optional[str] = None
    tools: list[SkillDiscoveredTool] = Field(default_factory=list)


class SkillGenerateOperation(BaseModel):
    """An operator-reviewed classification for one tool, fed to the generator."""

    tool: str = Field(..., min_length=1, max_length=200)
    classification: str = Field(default="safe", pattern=r"^(safe|caution|destructive)$")
    deny: bool = False
    allow_generic: bool = False
    reversible: Optional[bool] = None
    # Tool that undoes this one, with the same parameters. Required (together
    # with reversible=true) for a non-``safe`` tool to clear the Tier 0 safety
    # floor - see backend/skills/parser.py::tier0_violation_reason.
    compensating_inverse: Optional[str] = None
    notes: Optional[str] = None


class SkillGenerateRequest(BaseModel):
    """Build (but do not save) an MCP Skill draft from classified tools."""

    name: str = Field(default="New MCP Skill (generated)", min_length=1, max_length=150)
    description: Optional[str] = None
    environment: str = Field(default="your-environment", max_length=120)
    operations: list[SkillGenerateOperation] = Field(default_factory=list)
    tier0_instructions: str = ""
    tier1_instructions: str = ""
    tier2_instructions: str = ""
    integration_connector_id: Optional[uuid.UUID] = None


class SkillGenerateResponse(BaseModel):
    """A generated MCP Skill draft (not yet saved)."""

    name: str
    content_md: str


class SkillValidateRequest(BaseModel):
    content_md: str


class SkillValidationIssue(BaseModel):
    severity: str
    message: str
    line: Optional[int] = None


class SkillOperationSummary(BaseModel):
    tool: str
    classification: str
    tiers: dict[str, str] = Field(default_factory=dict)


class SkillValidateResponse(BaseModel):
    valid: bool
    issues: list[SkillValidationIssue] = Field(default_factory=list)
    operations: list[SkillOperationSummary] = Field(default_factory=list)


class SkillAISuggestToolInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None


class SkillAISuggestRequest(BaseModel):
    """Ask the configured model to classify discovered tools + author prose."""

    intent: str = Field(default="", max_length=4000)
    environment: str = Field(default="your-environment", max_length=120)
    tools: list[SkillAISuggestToolInput] = Field(default_factory=list)


class SkillAISuggestedTool(BaseModel):
    name: str
    classification: str
    deny: bool = False
    allow_generic: bool = False
    reversible: Optional[bool] = None
    compensating_inverse: Optional[str] = None
    generic: bool = False
    needs_review: bool = False
    rationale: str = ""


class SkillAISuggestResponse(BaseModel):
    tools: list[SkillAISuggestedTool] = Field(default_factory=list)
    tier0_instructions: str = ""
    tier1_instructions: str = ""
    tier2_instructions: str = ""
    environment: str = "your-environment"


class ProviderModelsResponse(BaseModel):
    provider: str
    label: str
    default_model_id: str
    default_api_key_env_var: Optional[str]
    # The URL the server uses when a config names none (LM Studio's local
    # address, a vendor's endpoint); the Models page shows it as a hint.
    default_base_url: Optional[str] = None
    requires_api_key: bool
    requires_base_url: bool
    requires_api_version: bool
    available: bool
    models: list[str]
    error: Optional[str]


class ProviderModelsListResponse(BaseModel):
    items: list[ProviderModelsResponse]
    total: int


# ---------------------------------------------------------------------------
# Session messages (co-pilot chat)
# ---------------------------------------------------------------------------


class SessionMessageCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=10000)


class SessionMessageResponse(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    role: str  # user | assistant
    content: str
    created_at: datetime
    consumed_by_workflow: bool
    node_context: Optional[str]

    model_config = {"from_attributes": True}


class SessionMessageListResponse(BaseModel):
    items: list[SessionMessageResponse]
    total: int


# ---------------------------------------------------------------------------
# Organization email settings + incident reports
# ---------------------------------------------------------------------------


class OrgEmailSettingsUpsert(BaseModel):
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(default=587, ge=1, le=65535)
    security: str = Field(default="starttls", pattern="^(starttls|ssl|none)$")
    username: Optional[str] = Field(default=None, max_length=255)
    password: Optional[str] = None
    clear_password: bool = False
    from_name: Optional[str] = Field(default="OpsMender", max_length=255)
    from_address: str = Field(..., min_length=3, max_length=255)


class OrgEmailSettingsResponse(BaseModel):
    org_id: uuid.UUID
    configured: bool = True
    host: str
    port: int
    security: str
    username: Optional[str]
    from_name: Optional[str]
    from_address: str
    has_password: bool
    # The stored password cannot be opened with this server's secret key
    # (M1-219): Test fails and a save needs it entered again. Never a value.
    password_unreadable: bool = False
    source: Optional[str] = "database"


class EmailSettingsTestRequest(BaseModel):
    recipient: str = Field(..., min_length=3, max_length=255)


class EmailSettingsTestResponse(BaseModel):
    success: bool
    detail: str


class ReportScheduleUpsert(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    cadence: str = Field(pattern="^(weekly|monthly|quarterly)$")
    recipients: list[str] = Field(..., min_length=1)
    filters: dict[str, Any] = Field(default_factory=dict)
    format: str = Field(default="pdf", pattern="^(csv|pdf)$")
    next_run_at: datetime
    # Where the day and time of the schedule are read (IANA, e.g.
    # "America/New_York"); the first run sets the day and local time kept.
    time_zone: str = Field(default="UTC", max_length=64)
    enabled: bool = True

    @field_validator("time_zone")
    @classmethod
    def known_time_zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown time zone: {value}") from exc
        return value


class ReportScheduleResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    cadence: str
    recipients: list[str]
    filters: dict[str, Any]
    format: str
    next_run_at: datetime
    time_zone: str = "UTC"
    run_day: Optional[int] = None
    run_time: Optional[str] = None
    enabled: bool
    last_run_at: Optional[datetime]
    last_error: Optional[str]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ReportScheduleListResponse(BaseModel):
    items: list[ReportScheduleResponse]
    total: int


# ---------------------------------------------------------------------------
# Integration connectors
# ---------------------------------------------------------------------------


class IntegrationConnectorUpsert(BaseModel):
    kind: str = Field(..., min_length=1, max_length=50)
    name: str = Field(..., min_length=1, max_length=150)
    base_url: Optional[str] = Field(default=None, max_length=1000)
    auth_type: str = Field(
        default="pat",
        pattern="^(none|pat|oauth|app|api_key|basic|custom)$",
    )
    auth: Optional[dict[str, Any]] = None
    clear_auth: bool = False
    config: dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True


class IntegrationConnectorResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    kind: str
    name: str
    base_url: Optional[str]
    auth_type: str
    auth_keys: list[str]
    has_auth: bool
    # The stored credentials cannot be decrypted with this server's key:
    # they must be entered again (M1-193).
    auth_unreadable: bool = False
    config: dict[str, Any]
    is_enabled: bool
    status: str
    last_checked_at: Optional[datetime]
    last_error: Optional[str]
    created_at: datetime
    updated_at: datetime


class IntegrationConnectorListResponse(BaseModel):
    items: list[IntegrationConnectorResponse]
    total: int


class TicketSyncWebhookResponse(BaseModel):
    incident_id: uuid.UUID
    status: str
    updated: bool
    source: str = "ticket_sync"


class IntegrationCapabilityResponse(BaseModel):
    action: str
    description: str
    classification: str
    mutating: bool
    always_requires_approval: bool


class IntegrationFieldOptionResponse(BaseModel):
    value: str
    label: str


class IntegrationFieldResponse(BaseModel):
    name: str
    label: str
    kind: str
    group: str
    required: bool
    helper: Optional[str] = None
    placeholder: Optional[str] = None
    doc_url: Optional[str] = None
    options: list[IntegrationFieldOptionResponse] = Field(default_factory=list)
    default: Any = None
    # The other names a required credential is taken under (M1-227).
    read_order: list[str] = Field(
        default_factory=list,
        description=(
            "Each name the required-credential check takes alone for this "
            "credential, in the order the kind's adapter reads them, this "
            "field's own name included; empty when only that name counts. "
            "Names taken only together are not listed. The first of these "
            "given a non-empty value is the one judged, so it must hold the "
            "credential: a value of only spaces does not, and request "
            "headers in another credential's place must carry one. A GitHub "
            "App's cached installation token alone is accepted, but it "
            "expires within the hour and is not renewed."
        ),
    )


class IntegrationKindResponse(BaseModel):
    kind: str
    label: str
    supports_base_url: bool
    base_url_helper: Optional[str] = None
    base_url_placeholder: Optional[str] = None
    # Scheme, host and port a blank address stands for, so the form compares
    # addresses the way the server does (M1-157).
    default_origin: Optional[str] = None
    auth_types: list[str]
    adapter_available: bool
    capabilities: list[IntegrationCapabilityResponse]
    credential_fields: dict[str, list[IntegrationFieldResponse]]
    config_fields: list[IntegrationFieldResponse]


class IntegrationKindListResponse(BaseModel):
    items: list[IntegrationKindResponse]
    total: int


class IntegrationTestResponse(BaseModel):
    success: bool
    detail: str
    latency_ms: Optional[int] = None


class IncidentTicketSyncSummary(BaseModel):
    """Where a synced ticket stands, as last agreed with the provider.

    All three are empty until the first sync in either direction.
    """

    ticket_status: Optional[str]
    direction: Optional[str]
    synced_at: Optional[datetime]


class IncidentIntegrationLinkResponse(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    connector_id: uuid.UUID
    reference_type: str
    external_id: str
    url: str
    title: Optional[str]
    reference_meta: dict[str, Any]
    created_at: datetime
    # Set for a ticket that ticket sync keeps in step with the incident.
    ticket_sync: Optional[IncidentTicketSyncSummary] = None

    model_config = {"from_attributes": True}


class IncidentIntegrationLinkListResponse(BaseModel):
    items: list[IncidentIntegrationLinkResponse]
    total: int


# ---------------------------------------------------------------------------
# Workspace session workflow settings
# ---------------------------------------------------------------------------


class WorkflowSettingsResponse(BaseModel):
    workflow_enabled: bool
    node_order: list[str]


class WorkflowSettingsUpdate(BaseModel):
    workflow_enabled: bool
    node_order: list[str] = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# Ingest tokens (Sprint 14)
# ---------------------------------------------------------------------------


class IngestTokenCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    provider: str = Field(
        default="auto",
        pattern=(
            "^(auto|cloudwatch|azure_monitor|gcp_monitoring|oci_monitoring|"
            "sentry|newrelic|splunk|rollbar|bugsnag|elastic_watcher|honeycomb|"
            "dynatrace|appdynamics|loki|generic)$"
        ),
    )
    # Optional sample payload from the source tool - if supplied, the
    # server parses it on create so future payloads with the same shape
    # skip the LLM fallback.
    sample_payload: Optional[dict] = None
    # Optional service to bind this token to. When set, every incident
    # created through this token gets ``service_id`` pre-filled so the
    # paging engine routes to the owning team automatically.
    service_id: Optional[uuid.UUID] = None


class IngestTokenResponse(BaseModel):
    """Returned on list/get - never exposes the raw token."""

    id: uuid.UUID
    name: str
    provider: str
    is_active: bool
    service_id: Optional[uuid.UUID] = None
    created_at: datetime
    last_used_at: Optional[datetime]
    shape_cache_size: int = 0  # number of learned payload shapes

    model_config = {"from_attributes": True}


class IngestTokenCreatedResponse(BaseModel):
    """Returned only on creation - includes the raw token once."""

    id: uuid.UUID
    name: str
    provider: str
    token: str  # raw token - shown once, never stored
    is_active: bool
    created_at: datetime


class IngestTokenLearnShapeRequest(BaseModel):
    payload: dict


class IngestLearnPreview(BaseModel):
    title: str
    description: str
    severity: Optional[str] = None
    external_id: Optional[str] = None
    status: str


class IngestTokenLearnShapeResponse(BaseModel):
    """Result of training a token on a sample payload."""

    shape_hash: str
    paths: dict[str, str]
    cache_hit: bool
    preview: IngestLearnPreview


class IngestTokenListResponse(BaseModel):
    items: list[IngestTokenResponse]
    total: int


class IngestResponse(BaseModel):
    """Response from POST /incidents/ingest webhook."""

    success: bool
    incident_id: Optional[uuid.UUID] = None
    dedup_action: Optional[str] = None  # created | updated | skipped
    error: Optional[str] = None


class IngestProviderResponse(BaseModel):
    key: str
    label: str


class IngestProviderListResponse(BaseModel):
    items: list[IngestProviderResponse]


# ---------------------------------------------------------------------------
# SLA Targets (Sprint 25)
# ---------------------------------------------------------------------------


class SLATargetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    kind: str = Field(..., pattern="^(http|tcp|external)$")
    config: Optional[dict[str, Any]] = None
    owner_team: Optional[str] = Field(default=None, max_length=100)
    service_id: Optional[uuid.UUID] = None
    is_active: bool = True


class SLATargetUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    kind: Optional[str] = Field(None, pattern="^(http|tcp|external)$")
    config: Optional[dict[str, Any]] = None
    owner_team: Optional[str] = Field(default=None, max_length=100)
    service_id: Optional[uuid.UUID] = None
    is_active: Optional[bool] = None


class SLATargetResponse(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    config: Optional[dict[str, Any]]
    owner_team: Optional[str]
    service_id: Optional[uuid.UUID] = None
    is_active: bool
    created_at: datetime
    updated_at: datetime

    # -- Computed convenience fields (Reliability v1) ----------------------
    # Populated by the route; defaulted so model_validate(orm_row) still works.
    url: Optional[str] = None
    monitor_type: Optional[str] = None  # "http" | "https" (derived from URL)
    current_status: str = "unknown"  # "up" | "down" | "unknown"
    last_check_at: Optional[datetime] = None
    uptime_30d_pct: Optional[float] = None
    active_slo_count: int = 0
    # Resolved from service_id (Phase 6) so the UI can show the owning service/team.
    service_name: Optional[str] = None
    team_id: Optional[uuid.UUID] = None
    team_name: Optional[str] = None

    model_config = {"from_attributes": True}


class SLATargetListResponse(BaseModel):
    items: list[SLATargetResponse]
    total: int


class SLASummaryResponse(BaseModel):
    """Org-level rollup for the Reliability page summary row."""

    total_targets: int
    targets_up: int
    targets_down: int
    targets_unknown: int
    avg_uptime_30d_pct: Optional[float] = None
    active_slo_warnings: int = 0


# ---------------------------------------------------------------------------
# SLOs (Sprint 25)
# ---------------------------------------------------------------------------


class SLOCreate(BaseModel):
    target_id: uuid.UUID
    name: str = Field(..., min_length=1, max_length=200)
    objective_pct: float = Field(..., ge=0.0, le=100.0)
    window_seconds: int = Field(..., ge=3600)  # min 1 hour
    burn_alert_threshold: Optional[float] = Field(default=None, ge=0.0)
    is_active: bool = True


class SLOUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    objective_pct: Optional[float] = Field(None, ge=0.0, le=100.0)
    window_seconds: Optional[int] = Field(None, ge=3600)
    burn_alert_threshold: Optional[float] = None
    is_active: Optional[bool] = None


class SLOResponse(BaseModel):
    id: uuid.UUID
    target_id: uuid.UUID
    name: str
    objective_pct: float
    window_seconds: int
    burn_alert_threshold: Optional[float]
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class SLOListResponse(BaseModel):
    items: list[SLOResponse]
    total: int


class SLOStatusResponse(BaseModel):
    """Computed SLO compliance status."""

    slo_id: uuid.UUID
    target_id: uuid.UUID
    name: str
    objective_pct: float
    actual_pct: float
    error_budget_remaining_pct: float
    burn_rate: float
    compliant: bool


class SLORecommendation(BaseModel):
    """An advisory recommendation for a breaching / at-risk SLO.

    Read-only guidance only - recommendations never create incidents or page
    anyone automatically (that stays an operator decision, per ROADMAP).
    """

    slo_id: uuid.UUID
    slo_name: str
    target_id: uuid.UUID
    target_name: str
    severity: str  # "critical" | "warning"
    objective_pct: float
    actual_pct: float
    error_budget_remaining_pct: float
    burn_rate: float
    target_status: str  # "up" | "down" | "unknown"
    # Owning service (when the target is linked) so the recommendation is
    # actionable / routable.
    service_id: Optional[uuid.UUID] = None
    service_name: Optional[str] = None
    team_id: Optional[uuid.UUID] = None
    team_name: Optional[str] = None
    headline: str
    actions: list[str]


class SLORecommendationsResponse(BaseModel):
    items: list[SLORecommendation]
    total: int
    generated_at: datetime


# ---------------------------------------------------------------------------
# Maintenance Windows (Sprint 25)
# ---------------------------------------------------------------------------


class MaintenanceWindowCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    reason: Optional[str] = None
    description: Optional[str] = None
    starts_at: datetime
    ends_at: datetime
    rrule: Optional[str] = None
    target_ids: list[str] = Field(default_factory=list)
    scope_type: str = Field(default="global", pattern="^(global|service|roster|team)$")
    scope_id: Optional[uuid.UUID] = None
    scope_ids: list[uuid.UUID] = Field(default_factory=list)


class MaintenanceWindowUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    reason: Optional[str] = None
    description: Optional[str] = None
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    rrule: Optional[str] = None
    target_ids: Optional[list[str]] = None
    scope_type: Optional[str] = Field(None, pattern="^(global|service|roster|team)$")
    scope_id: Optional[uuid.UUID] = None
    scope_ids: Optional[list[uuid.UUID]] = None


class MaintenanceWindowResponse(BaseModel):
    id: uuid.UUID
    name: str
    reason: Optional[str]
    description: Optional[str]
    starts_at: datetime
    ends_at: datetime
    rrule: Optional[str]
    target_ids: list[str]
    scope_type: str
    scope_id: Optional[uuid.UUID]
    scope_ids: list[uuid.UUID] = Field(default_factory=list)
    created_by: Optional[uuid.UUID]
    created_at: datetime
    approved: bool = True
    approved_by: Optional[uuid.UUID] = None
    approved_at: Optional[datetime] = None
    # When the covered teams and admins were told it started (operator windows).
    start_announced_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class MaintenanceWindowListResponse(BaseModel):
    items: list[MaintenanceWindowResponse]
    total: int


# ---------------------------------------------------------------------------
# User notification preferences (Sprint 35)
# ---------------------------------------------------------------------------


class UserNotificationPrefResponse(BaseModel):
    user_id: uuid.UUID
    org_id: uuid.UUID
    channels: dict
    routing: dict
    quiet_hours: Optional[dict]
    updated_at: datetime

    model_config = {"from_attributes": True}


_CLOCK_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_ROUTING_PRIORITIES = {"P0", "P1", "P2", "P3"}


class UserNotificationPrefUpdate(BaseModel):
    channels: Optional[dict] = None
    routing: Optional[dict] = None
    quiet_hours: Optional[dict] = None

    @field_validator("quiet_hours")
    @classmethod
    def valid_quiet_hours(cls, value: dict | None) -> dict | None:
        """The shape the paging engine reads (KI-041); anything else would
        fail silently at page time."""
        if value is None:
            return value
        allowed = {
            "weekday_start",
            "weekday_end",
            "days",
            "min_priority_to_break",
            "time_zone",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"Unknown quiet_hours fields: {sorted(unknown)}")
        for key in ("weekday_start", "weekday_end"):
            if not isinstance(value.get(key), str) or not _CLOCK_RE.fullmatch(
                value[key]
            ):
                raise ValueError(
                    f"quiet_hours.{key} must be a time from 00:00 to 23:59"
                )
        days = value.get("days")
        if days is not None and (
            not isinstance(days, list)
            or any(isinstance(d, bool) or not isinstance(d, int) for d in days)
            or any(not 0 <= d <= 6 for d in days)
        ):
            raise ValueError(
                "quiet_hours.days must be weekday numbers 0 (Mon) to 6 (Sun)"
            )
        priority = value.get("min_priority_to_break")
        if priority is not None and priority not in _ROUTING_PRIORITIES:
            raise ValueError("quiet_hours.min_priority_to_break must be P0 to P3")
        zone = value.get("time_zone")
        if zone is not None:
            try:
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
                raise ValueError(
                    "quiet_hours.time_zone must be a valid IANA time zone"
                ) from exc
        return value

    @field_validator("routing")
    @classmethod
    def valid_routing(cls, value: dict | None) -> dict | None:
        """Per-priority stages (``{channel_id, delay_seconds}``) or the legacy
        list of channel keys, up to three per priority; plus the Inbox
        ``in_app`` settings."""
        if value is None:
            return value
        for key, entry in value.items():
            if key == "in_app":
                muted = (
                    entry.get("muted_categories") if isinstance(entry, dict) else None
                )
                if (
                    not isinstance(entry, dict)
                    or (
                        muted is not None
                        and (
                            not isinstance(muted, list)
                            or not all(isinstance(c, str) for c in muted)
                        )
                    )
                    or not _inbox_quiet_hours_ok(entry.get("quiet_hours"))
                ):
                    raise ValueError(
                        "routing.in_app must be {muted_categories: [..], "
                        "quiet_hours: {enabled, start, end, tz}}"
                    )
                continue
            if key not in _ROUTING_PRIORITIES:
                raise ValueError(f"routing key {key!r} must be P0 to P3 or in_app")
            if not isinstance(entry, list) or len(entry) > 3:
                raise ValueError(f"routing.{key} must be a list of up to 3 stages")
            for stage in entry:
                if isinstance(stage, str) and stage.strip():
                    continue  # legacy channel key
                if not isinstance(stage, dict) or set(stage) - {
                    "channel_id",
                    "delay_seconds",
                }:
                    raise ValueError(f"routing.{key} has an invalid stage")
                channel_id = stage.get("channel_id")
                delay = stage.get("delay_seconds", 0)
                if (
                    not isinstance(channel_id, str)
                    or not channel_id.strip()
                    or isinstance(delay, bool)
                    or not isinstance(delay, int)
                    or not 0 <= delay <= 86400
                ):
                    raise ValueError(
                        f"routing.{key} stages need a channel_id and a delay of 0-86400 seconds"
                    )
        return value


# ---------------------------------------------------------------------------
# Organization notification settings (Sprint 35)
# ---------------------------------------------------------------------------


class NotificationSettingsResponse(BaseModel):
    org_id: uuid.UUID
    notification_dedup_window_minutes: int
    slack_incident_channels_enabled: bool = False


class NotificationSettingsUpdate(BaseModel):
    notification_dedup_window_minutes: int | None = Field(default=None, ge=0, le=1440)
    slack_incident_channels_enabled: bool | None = None


# ---------------------------------------------------------------------------
# Uptime queries (Sprint 25)
# ---------------------------------------------------------------------------


class UptimeSeriesPoint(BaseModel):
    ts: datetime
    up_pct: float
    status: str = "unknown"  # "up" | "down" | "unknown"


class UptimeEpisode(BaseModel):
    """A discrete outage episode (a run of down probes) for the outage history.

    ``maintenance`` episodes fell inside a maintenance window - shown for
    visibility but excluded from the SLA/SLO uptime math.
    """

    started_at: datetime
    ended_at: Optional[datetime] = None  # None == still ongoing
    duration_seconds: int
    maintenance: bool = False


class UptimeResponse(BaseModel):
    """Aggregated uptime statistics for a target over a window."""

    target_id: uuid.UUID
    uptime_pct: float
    total_samples: int
    up_samples: int
    downtime_seconds: int
    suppressed_seconds: int
    # Reliability v1 additions:
    mtbf_seconds: Optional[float] = None
    down_events: int = 0
    series: list[UptimeSeriesPoint] = Field(default_factory=list)
    # Outage history (v1.2): discrete down episodes for the table.
    episodes: list[UptimeEpisode] = Field(default_factory=list)


class ResponseTimeSeriesPoint(BaseModel):
    ts: datetime
    avg_latency_ms: Optional[float] = None
    min_latency_ms: Optional[int] = None
    max_latency_ms: Optional[int] = None
    samples: int = 0


class ResponseTimeResponse(BaseModel):
    """Latency statistics and fixed-width chart series for an SLA target."""

    target_id: uuid.UUID
    window: str
    avg_latency_ms: Optional[float] = None
    min_latency_ms: Optional[int] = None
    max_latency_ms: Optional[int] = None
    total_samples: int = 0
    series: list[ResponseTimeSeriesPoint] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Bot connectors (Sprint 27)
# ---------------------------------------------------------------------------


class BotConnectorUpsert(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    platform: str = Field(
        pattern="^(telegram|signal|whatsapp|slack|discord|google_chat|teams|teams_workflows|mattermost|matrix|feishu|dingtalk|wecom|weixin|twilio|email|smtp|homeassistant|bluebubbles|eventbridge|custom)$"
    )
    config: Optional[dict] = None
    credentials: Optional[dict] = None
    clear_credentials: bool = False
    allowed_capabilities: list[str] = Field(..., min_length=1)
    lanes: list[str] = Field(default_factory=lambda: ["respond"])
    team_scope: str = Field(default="workspace", pattern="^(workspace|teams)$")
    team_ids: list[uuid.UUID] = Field(default_factory=list)
    status: str = Field(
        default="not_configured",
        pattern="^(not_configured|configured|healthy|error|disabled)$",
    )
    is_enabled: bool = False
    native_actions_enabled: bool = False


class BotConnectorResponse(BaseModel):
    id: uuid.UUID
    name: str
    platform: str
    config: Optional[dict]
    allowed_capabilities: list[str]
    lanes: list[str] = Field(default_factory=lambda: ["respond"])
    status: str
    is_enabled: bool
    created_at: datetime
    updated_at: datetime
    last_checked_at: Optional[datetime]
    last_error: Optional[str]
    credential_keys: list[str] = Field(default_factory=list)
    has_credentials: bool
    # User-friendly platform name (e.g. "Twilio (SMS)") and the honest
    # capability descriptor for this connector's platform.
    platform_label: Optional[str] = None
    platform_capabilities: Optional[dict] = None
    team_scope: str = "workspace"
    team_ids: list[uuid.UUID] = Field(default_factory=list)
    team_names: list[str] = Field(default_factory=list)
    native_actions_enabled: bool = False
    callback_status: str = "not_configured"
    callback_last_verified_at: Optional[datetime] = None
    callback_last_error: Optional[str] = None

    model_config = {"from_attributes": True}


class BotConnectorListResponse(BaseModel):
    items: list[BotConnectorResponse]
    total: int


class BotConnectorRoutingChannel(BaseModel):
    """A chat channel as any member sees it to route a stage to it: these
    four fields only, so nothing added to a connector later can leak here."""

    id: uuid.UUID
    name: str
    platform: str
    is_enabled: bool

    model_config = {"from_attributes": True}


class BotConnectorRoutingChannelList(BaseModel):
    items: list[BotConnectorRoutingChannel]
    total: int


class BotConnectorTestCheck(BaseModel):
    """One structured check in a Notification Channel test result."""

    name: str
    level: str  # "pass" | "warn" | "fail"
    detail: str


class BotConnectorTestRequest(BaseModel):
    """Optional body for the connector test.

    ``live=False`` (default) runs configuration/readiness checks only - no
    network call, no message sent. ``live=True`` additionally verifies the
    provider connection (where the adapter supports it) and **sends a real test
    message** to ``chat_id`` (or the channel's configured destination).
    """

    live: bool = False
    chat_id: Optional[str] = None


class BotConnectorTestResponse(BaseModel):
    success: bool
    detail: str
    status: str
    checks: list[BotConnectorTestCheck] = Field(default_factory=list)
    live_message_sent: bool = False
    target_chat_id: Optional[str] = None


class BotConnectorFieldOption(BaseModel):
    value: str
    label: str


class BotConnectorFieldSchema(BaseModel):
    name: str
    label: str
    kind: str
    group: str
    required: bool
    default: Optional[Any] = None
    helper: Optional[str] = None
    doc_url: Optional[str] = None
    placeholder: Optional[str] = None
    options: list[BotConnectorFieldOption] = Field(default_factory=list)


class BotConnectorPlatformSchema(BaseModel):
    platform: str
    fields: list[BotConnectorFieldSchema]
    oauth_enabled: bool = False
    # User-friendly name + honest capability descriptor (incident_card,
    # interactive_actions, delivery_only, …) for this platform.
    label: Optional[str] = None
    capabilities: Optional[dict] = None


class BotConnectorPlatformListResponse(BaseModel):
    items: list[BotConnectorPlatformSchema]
    total: int


class BotUserLinkCreate(BaseModel):
    platform_user_id: str = Field(..., min_length=1, max_length=120)
    external_username: Optional[str] = Field(default=None, max_length=200)
    external_display_name: Optional[str] = Field(default=None, max_length=200)
    opsmender_user_id: uuid.UUID


class BotUserLinkResponse(BaseModel):
    id: uuid.UUID
    connector_id: uuid.UUID
    platform_user_id: str
    external_username: Optional[str] = None
    external_display_name: Optional[str] = None
    opsmender_user_id: uuid.UUID
    opsmender_username: str
    opsmender_role: str
    created_at: datetime
    last_seen_at: Optional[datetime] = None
    verified: bool = True


class BotUserLinkListResponse(BaseModel):
    items: list[BotUserLinkResponse]
    total: int


# ---------------------------------------------------------------------------
# Workspace settings
# ---------------------------------------------------------------------------


class OrganizationUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    slug: Optional[str] = Field(None, min_length=1, max_length=100)
    branding: Optional[dict] = None


class OrganizationResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    branding: Optional[dict]
    mfa_required: bool = False
    created_at: datetime

    model_config = {"from_attributes": True}


class OrganizationDomainCreate(BaseModel):
    domain: str = Field(..., min_length=1, max_length=255)
    is_primary: bool = False
    verified: bool = True


class OrganizationDomainResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    domain: str
    is_primary: bool
    verified: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class OrganizationDomainListResponse(BaseModel):
    items: list[OrganizationDomainResponse]
    total: int


class TenantContextResponse(BaseModel):
    """Returned by /tenant/resolve so the frontend can show whether the
    current Host pins a tenant."""

    pinned: bool
    org_id: Optional[uuid.UUID] = None
    org_name: Optional[str] = None
    org_slug: Optional[str] = None
    branding: Optional[dict] = None
    host: Optional[str] = None
    sso_enabled: bool = False
    sso_login_path: Optional[str] = None  # e.g. /auth/sso/{slug}/login
    saml_enabled: bool = False
    saml_login_path: Optional[str] = None  # e.g. /auth/saml/{slug}/login


class OrgSSOConfigCreate(BaseModel):
    provider: str = Field(default="oidc", pattern="^(oidc)$")
    discovery_url: str = Field(..., min_length=1)
    client_id: str = Field(..., min_length=1)
    client_secret: Optional[str] = Field(
        default=None,
        description="Plaintext on input. Omit on update to keep the existing secret.",
    )
    is_active: bool = True
    scopes: str = "openid email profile"
    email_claim: str = "email"
    name_claim: str = "name"
    default_role: str = Field(default="viewer", pattern="^(admin|operator|viewer)$")
    allowed_email_domains: Optional[str] = None  # comma-separated


class OrgSSOConfigResponse(BaseModel):
    """SSO config response - never returns the encrypted client secret."""

    configured: bool = True
    id: Optional[uuid.UUID] = None
    org_id: uuid.UUID
    provider: str
    is_active: bool
    discovery_url: str
    client_id: str
    has_client_secret: bool
    # The stored client secret cannot be opened with this server's secret
    # key (M1-219): sign-in fails and a save with SSO on needs it entered
    # again. Never a value.
    client_secret_unreadable: bool = False
    scopes: str
    email_claim: str
    name_claim: str
    default_role: str
    allowed_email_domains: Optional[str]
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class OrgSAMLConfigCreate(BaseModel):
    """Create / update payload for per-tenant SAML SSO (Sprint 30).

    Provide exactly one of ``idp_metadata_url`` (preferred - auto-fetched and
    cached) or ``idp_metadata_xml`` (raw XML pasted into the form).
    """

    is_active: bool = True
    idp_metadata_url: Optional[str] = None
    idp_metadata_xml: Optional[str] = None
    email_attribute: str = (
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress"
    )
    name_attribute: str = "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name"
    default_role: str = Field(default="viewer", pattern="^(admin|operator|viewer)$")
    allowed_email_domains: Optional[str] = None  # comma-separated
    want_assertions_signed: bool = True
    want_response_signed: bool = True


class OrgSAMLConfigResponse(BaseModel):
    """Per-tenant SAML config response."""

    configured: bool = True
    id: Optional[uuid.UUID] = None
    org_id: uuid.UUID
    is_active: bool
    idp_metadata_url: Optional[str]
    has_idp_metadata_xml: bool
    email_attribute: str
    name_attribute: str
    default_role: str
    allowed_email_domains: Optional[str]
    want_assertions_signed: bool
    want_response_signed: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# WebSocket messages
# ---------------------------------------------------------------------------


class WSMessage(BaseModel):
    """Outbound WebSocket message."""

    type: str  # node_transition | tool_call | approval_requested | approval_resolved | chat_message_user | chat_message_assistant | error | session_end
    data: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Paging (Sprint 33) - teams / services / rosters / priority rules / incident
# assignments. See docs/PROMPT_CONTEXT.md (D-021 - Paging Model) for the data model.
# ---------------------------------------------------------------------------


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    slug: str = Field(..., min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")
    description: Optional[str] = None


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None


class TeamResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    description: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class TeamListResponse(BaseModel):
    items: list[TeamResponse]
    total: int


class TeamMemberAdd(BaseModel):
    user_id: uuid.UUID
    role: str = Field(default="member", pattern="^(member|lead)$")


class TeamMemberResponse(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    user_id: uuid.UUID
    role: str
    added_at: datetime

    model_config = {"from_attributes": True}


class TeamMemberListResponse(BaseModel):
    items: list[TeamMemberResponse]
    total: int


class ServiceCreate(BaseModel):
    team_id: uuid.UUID
    name: str = Field(..., min_length=1, max_length=200)
    slug: str = Field(..., min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")
    description: Optional[str] = None
    priority: str = Field(default="P1", pattern="^(P0|P1|P2|P3)$")
    alert_grouping: str = Field(default="inherit", pattern="^(inherit|on|off)$")
    # Strict allowlist; empty means no MCP servers for this service's sessions.
    mcp_server_ids: list[uuid.UUID] = Field(default_factory=list)
    model_config_ids: list[uuid.UUID] = Field(default_factory=list, max_length=3)
    # Strict allowlist - empty means no integrations for this service.
    allowed_integration_connector_ids: list[uuid.UUID] = Field(default_factory=list)
    # Per-connector action overrides, e.g. {"<id>": {"ticket_lifecycle": false}}.
    integration_action_overrides: dict[str, dict[str, Any]] = Field(
        default_factory=dict
    )
    ai_default_tier: Optional[int] = Field(default=None, ge=0, le=2)
    external_refs: Optional[dict[str, Any]] = None
    is_active: bool = True


class ServiceUpdate(BaseModel):
    team_id: Optional[uuid.UUID] = None
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    priority: Optional[str] = Field(None, pattern="^(P0|P1|P2|P3)$")
    alert_grouping: Optional[str] = Field(None, pattern="^(inherit|on|off)$")
    mcp_server_ids: Optional[list[uuid.UUID]] = None
    model_config_ids: Optional[list[uuid.UUID]] = Field(default=None, max_length=3)
    allowed_integration_connector_ids: Optional[list[uuid.UUID]] = None
    integration_action_overrides: Optional[dict[str, dict[str, Any]]] = None
    ai_default_tier: Optional[int] = Field(default=None, ge=0, le=2)
    external_refs: Optional[dict[str, Any]] = None
    is_active: Optional[bool] = None


class ToolSourceOverlapResponse(BaseModel):
    """An MCP server and a native connector on one service that appear to reach
    the same system. Advisory only: it never changes which tools a session
    gets."""

    kind: str
    connector_id: uuid.UUID
    connector_name: str
    mcp_server_id: uuid.UUID
    mcp_server_name: str
    matched_term: str


class ServiceResponse(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    slug: str
    description: Optional[str]
    priority: str
    alert_grouping: str = "inherit"
    mcp_server_ids: list[uuid.UUID] = Field(default_factory=list)
    model_config_ids: list[uuid.UUID] = Field(default_factory=list)
    allowed_integration_connector_ids: list[uuid.UUID] = Field(default_factory=list)
    integration_action_overrides: dict[str, dict[str, Any]] = Field(
        default_factory=dict
    )
    ai_default_tier: Optional[int] = None
    # The full URL appears only in the create and rotate responses (S-108).
    intake_url: Optional[str] = None
    intake_url_hint: Optional[str] = None
    external_refs: Optional[dict[str, Any]]
    is_active: bool
    created_at: datetime
    # Filled for admins and operators only; always empty for viewers.
    tool_source_overlaps: list[ToolSourceOverlapResponse] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class ServiceListResponse(BaseModel):
    items: list[ServiceResponse]
    total: int


class RosterCreate(BaseModel):
    team_id: uuid.UUID
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    time_zone: str = Field(default="UTC", max_length=64)
    pattern: str = Field(default="weekly", pattern="^(weekly|daily|custom_n_days)$")
    pattern_length: int = Field(default=7, ge=1, le=365)
    coverage_start_time: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    coverage_end_time: str = Field(default="17:00", pattern=r"^\d{2}:\d{2}$")
    handoff_time: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    handoff_day: Optional[str] = None
    anchor_date: date
    is_active: bool = True

    @field_validator("time_zone")
    @classmethod
    def valid_time_zone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("time_zone must be a valid IANA time zone") from exc
        return value

    @field_validator("coverage_start_time", "coverage_end_time", "handoff_time")
    @classmethod
    def valid_clock_time(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("time must be between 00:00 and 23:59")
        return value


class RosterUpdate(BaseModel):
    team_id: Optional[uuid.UUID] = None
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    time_zone: Optional[str] = Field(None, max_length=64)
    pattern: Optional[str] = Field(None, pattern="^(weekly|daily|custom_n_days)$")
    pattern_length: Optional[int] = Field(None, ge=1, le=365)
    coverage_start_time: Optional[str] = Field(None, pattern=r"^\d{2}:\d{2}$")
    coverage_end_time: Optional[str] = Field(None, pattern=r"^\d{2}:\d{2}$")
    handoff_time: Optional[str] = Field(None, pattern=r"^\d{2}:\d{2}$")
    handoff_day: Optional[str] = None
    anchor_date: Optional[date] = None
    is_active: Optional[bool] = None

    _valid_time_zone = field_validator("time_zone")(
        RosterCreate.valid_time_zone.__func__
    )
    _valid_clock_time = field_validator(
        "coverage_start_time", "coverage_end_time", "handoff_time"
    )(RosterCreate.valid_clock_time.__func__)


class RosterResponse(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    description: Optional[str]
    time_zone: str
    pattern: str
    pattern_length: int
    coverage_start_time: str
    coverage_end_time: str
    handoff_time: str
    handoff_day: Optional[str]
    anchor_date: date
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class RosterListResponse(BaseModel):
    items: list[RosterResponse]
    total: int


class RosterMemberAdd(BaseModel):
    user_id: uuid.UUID
    position_index: int = Field(..., ge=0)


class RosterMemberResponse(BaseModel):
    id: uuid.UUID
    roster_id: uuid.UUID
    user_id: uuid.UUID
    position_index: int
    added_at: datetime

    model_config = {"from_attributes": True}


class RosterMemberListResponse(BaseModel):
    items: list[RosterMemberResponse]
    total: int


class RosterReorderRequest(BaseModel):
    ordered_user_ids: list[uuid.UUID] = Field(..., min_length=1)


class RosterOverrideCreate(BaseModel):
    covering_user_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    reason: Optional[str] = Field(None, max_length=2000)


class RosterOverrideResponse(BaseModel):
    id: uuid.UUID
    roster_id: uuid.UUID
    covering_user_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    reason: Optional[str]
    created_by: Optional[uuid.UUID]
    created_at: datetime

    model_config = {"from_attributes": True}


class RosterOverrideListResponse(BaseModel):
    items: list[RosterOverrideResponse]
    total: int


class OnCallResolveResponse(BaseModel):
    roster_id: uuid.UUID
    at: datetime
    user_id: Optional[uuid.UUID]


class OnCallRangeItem(BaseModel):
    at: datetime
    user_id: Optional[uuid.UUID]
    is_override: bool = False
    override_id: Optional[uuid.UUID] = None


class OnCallRangeResponse(BaseModel):
    roster_id: uuid.UUID
    from_at: datetime
    to_at: datetime
    step_hours: int
    items: list[OnCallRangeItem]


class PriorityRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    rule_index: int = Field(default=0, ge=0)
    condition: dict[str, Any]
    priority: str = Field(..., pattern="^(P0|P1|P2|P3)$")
    response_mode: Optional[str] = Field(
        None, pattern="^(auto_resolve|notify|page|escalate_immediate)$"
    )
    is_active: bool = True


class PriorityRuleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    rule_index: Optional[int] = Field(None, ge=0)
    condition: Optional[dict[str, Any]] = None
    priority: Optional[str] = Field(None, pattern="^(P0|P1|P2|P3)$")
    response_mode: Optional[str] = Field(
        None, pattern="^(auto_resolve|notify|page|escalate_immediate)$"
    )
    is_active: Optional[bool] = None


class PriorityRuleResponse(BaseModel):
    id: uuid.UUID
    name: str
    rule_index: int
    condition: dict[str, Any]
    priority: str
    response_mode: Optional[str]
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class PriorityRuleListResponse(BaseModel):
    items: list[PriorityRuleResponse]
    total: int


class IncidentAssignmentResponse(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    assigned_to: uuid.UUID
    assigned_by: str
    assigned_at: datetime
    released_at: Optional[datetime]

    model_config = {"from_attributes": True}


class IncidentAssignRequest(BaseModel):
    user_id: Optional[uuid.UUID] = None  # null means self
    # Required when assigning someone else replaces the current owner.
    note: Optional[str] = Field(default=None, max_length=500)


class IncidentBulkActionRequest(BaseModel):
    """Sprint 50 - bulk action on a set of incidents.

    The ``action`` field is the discriminator. ``incident_ids`` is the set
    targeted; the route returns a summary of which ids succeeded and which
    failed, never aborting on the first error.
    """

    action: str = Field(
        ..., pattern="^(acknowledge|resolve|reopen|reassign|handoff|delete)$"
    )
    incident_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)
    # For action="reassign" (also used to set the assignee when acknowledging).
    user_id: Optional[uuid.UUID] = None
    # For action="handoff": the team that handles the incidents next.
    team_id: Optional[uuid.UUID] = None
    # Required for "handoff" (one note on every incident's timeline); for
    # "reassign", or "acknowledge" for someone else, required when the
    # assignment replaces an owner.
    note: Optional[str] = Field(default=None, max_length=500)


class IncidentBulkActionResult(BaseModel):
    incident_id: uuid.UUID
    ok: bool
    error: Optional[str] = None


class IncidentBulkActionResponse(BaseModel):
    action: str
    succeeded: int
    failed: int
    items: list[IncidentBulkActionResult]


class SuppressedByMaintenanceWindow(BaseModel):
    id: uuid.UUID
    name: str
    starts_at: datetime
    ends_at: datetime
    scope_type: str


class PendingTakeoverResponse(BaseModel):
    """Someone asked the owner to hand the incident over (S-112)."""

    user_id: uuid.UUID
    username: str
    expires_at: datetime


class IncidentResponderResponse(BaseModel):
    """A person asked to help with an incident besides its owner."""

    user_id: uuid.UUID
    username: str
    added_by_user_id: Optional[uuid.UUID] = None
    added_by_username: Optional[str] = None
    added_at: datetime


class IncidentResponderListResponse(BaseModel):
    items: list[IncidentResponderResponse]
    limit: int


class IncidentRespondersAddRequest(BaseModel):
    user_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=3)
    message: Optional[str] = Field(default=None, max_length=500)


class IncidentResponderRequestResponse(BaseModel):
    """A request for someone outside the handling team to join as a responder."""

    id: uuid.UUID
    incident_id: uuid.UUID
    user_id: uuid.UUID
    username: str
    requested_by_user_id: Optional[uuid.UUID] = None
    requested_by_username: Optional[str] = None
    # pending | accepted | declined | expired | cancelled
    status: str
    message: Optional[str] = None
    created_at: datetime
    expires_at: datetime
    decided_at: Optional[datetime] = None


class IncidentResponderRequestListResponse(BaseModel):
    items: list[IncidentResponderRequestResponse]
    limit: int


class IncidentReassignRequest(BaseModel):
    team_id: uuid.UUID
    # Required: the receiving team needs to know why it is theirs now.
    note: str = Field(max_length=500)

    @field_validator("note")
    @classmethod
    def _note_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A note for the new team is required.")
        return value


class IncidentReassignOption(BaseModel):
    team_id: uuid.UUID
    team_name: str
    chain_id: Optional[uuid.UUID] = None
    chain_name: Optional[str] = None
    # Why nobody would be paged, or how a P2/P3 team hears about it.
    note: Optional[str] = None


class IncidentReassignOptionsResponse(BaseModel):
    current_team_id: Optional[uuid.UUID] = None
    current_team_name: Optional[str] = None
    # False for P2/P3 incidents, which notify instead of paging (D-3).
    pages: bool
    options: list[IncidentReassignOption]


class IncidentPagingPanelResponse(BaseModel):
    incident_id: uuid.UUID
    priority: Optional[str]
    response_mode: Optional[str]
    service_id: Optional[uuid.UUID]
    assignment: Optional[IncidentAssignmentResponse]
    suppressed_by_maintenance_window: Optional[SuppressedByMaintenanceWindow] = None
    pending_takeover: Optional[PendingTakeoverResponse] = None
    can_take: bool = False
    can_force_take: bool = False
    can_reassign: bool = False
    can_resolve: bool = False
    # The owner and admins start, stop and steer the incident's AI session.
    can_control_session: bool = False
    # The owner, operators of the handling team and admins answer approvals.
    can_approve: bool = False
    can_manage_responders: bool = False
    responders: list[IncidentResponderResponse] = Field(default_factory=list)
    # Pending requests hold responder slots until they are answered.
    responder_requests: list[IncidentResponderRequestResponse] = Field(
        default_factory=list
    )
    responder_limit: int = 3


class IncidentTimelineItemResponse(BaseModel):
    id: str
    happened_at: datetime
    lane: str
    event_type: str
    title: str
    body: Optional[str] = None
    actor_user_id: Optional[uuid.UUID] = None
    actor_label: Optional[str] = None
    status: Optional[str] = None
    session_id: Optional[uuid.UUID] = None
    session_label: Optional[str] = None
    session_tier: Optional[int] = None
    tool_name: Optional[str] = None
    safety_class: Optional[str] = None
    tier_decision: Optional[str] = None
    duration_ms: Optional[int] = None
    metadata: Optional[dict[str, Any]] = None
    json_payload: Optional[dict[str, Any]] = None


class IncidentTimelineResponse(BaseModel):
    items: list[IncidentTimelineItemResponse]
    total: int


# ---------------------------------------------------------------------------
# Escalation chains (Sprint 34)
# ---------------------------------------------------------------------------


class EscalationChainCreate(BaseModel):
    team_id: uuid.UUID
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    is_active: bool = True


class EscalationChainUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    is_active: Optional[bool] = None


class EscalationChainResponse(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    description: Optional[str]
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class EscalationChainListResponse(BaseModel):
    items: list[EscalationChainResponse]
    total: int


class EscalationStepCreate(BaseModel):
    step_index: int = Field(..., ge=0)
    target_type: str = Field(..., pattern="^(roster|user|team)$")
    target_id: uuid.UUID
    timeout_seconds: int = Field(default=180, ge=10, le=86400)
    notify_channels: Optional[dict[str, Any]] = None


class EscalationStepResponse(BaseModel):
    id: uuid.UUID
    chain_id: uuid.UUID
    step_index: int
    target_type: str
    target_id: uuid.UUID
    timeout_seconds: int
    notify_channels: Optional[dict[str, Any]]

    model_config = {"from_attributes": True}


class EscalationStepListResponse(BaseModel):
    items: list[EscalationStepResponse]
    total: int


class ServiceEscalationChainCreate(BaseModel):
    chain_id: uuid.UUID
    applies_when: Optional[dict[str, Any]] = None


class ServiceEscalationChainResponse(BaseModel):
    id: uuid.UUID
    service_id: uuid.UUID
    chain_id: uuid.UUID
    applies_when: Optional[dict[str, Any]]

    model_config = {"from_attributes": True}


class ServiceEscalationChainListResponse(BaseModel):
    items: list[ServiceEscalationChainResponse]
    total: int


class EscalationStepUpdate(BaseModel):
    """Sprint 49 - partial update for an escalation step."""

    timeout_seconds: Optional[int] = Field(default=None, ge=10, le=86400)
    notify_channels: Optional[dict[str, Any]] = None
    # When true, ``notify_channels`` is treated as the new value even if null
    # (lets the operator explicitly clear the channels map). Defaults to false
    # so an omitted field leaves the existing value untouched.
    notify_channels_set: bool = False


class EscalationStepReorderRequest(BaseModel):
    """Sprint 49 - drag-reorder a chain's steps."""

    step_ids: list[uuid.UUID] = Field(..., min_length=1)


class ChainWhereUsedItem(BaseModel):
    service_id: uuid.UUID
    service_name: str
    team_id: Optional[uuid.UUID]
    team_name: Optional[str]
    applies_when: Optional[dict[str, Any]] = None


class ChainWhereUsedResponse(BaseModel):
    chain_id: uuid.UUID
    items: list[ChainWhereUsedItem]
    total: int


class EscalationCalendarLevel(BaseModel):
    level: int
    target_type: str
    target_id: uuid.UUID
    target_name: str
    resolved_user_id: Optional[uuid.UUID] = None
    resolved_user_name: Optional[str] = None
    resolved_user_email: Optional[str] = None
    coverage_start: Optional[str] = None
    coverage_end: Optional[str] = None
    coverage_time_zone: Optional[str] = None
    status: str
    warnings: list[str] = Field(default_factory=list)


class EscalationCalendarDay(BaseModel):
    date: date
    levels: list[EscalationCalendarLevel]


class EscalationCalendarResponse(BaseModel):
    chain_id: uuid.UUID
    chain_name: str
    team_id: uuid.UUID
    team_name: Optional[str] = None
    start: date
    end: date
    range: str
    days: list[EscalationCalendarDay]


# --- Team "On Call Schedule" calendar (all chains + levels per day) ---------


class TeamCalendarChain(BaseModel):
    chain_id: uuid.UUID
    chain_name: str
    levels: list[EscalationCalendarLevel]


class TeamCalendarMaintenance(BaseModel):
    id: uuid.UUID
    name: str
    scope_type: str


class TeamOnCallCalendarDay(BaseModel):
    date: date
    chains: list[TeamCalendarChain]
    maintenance: list[TeamCalendarMaintenance] = Field(default_factory=list)
    # True when a global/team maintenance window suppresses paging this day.
    suppressed: bool = False


class TeamOnCallCalendarResponse(BaseModel):
    team_id: uuid.UUID
    team_name: Optional[str] = None
    start: date
    end: date
    days: list[TeamOnCallCalendarDay]


class IncidentPageResponse(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    user_id: uuid.UUID
    chain_id: Optional[uuid.UUID]
    step_index: Optional[int]
    round: int
    channel: str
    sent_at: datetime
    ack_at: Optional[datetime]
    ack_via: Optional[str]
    delivery_status: str

    model_config = {"from_attributes": True}


class IncidentChainStateResponse(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    chain_id: uuid.UUID
    status: str
    current_step_index: int
    round: int
    # When the level is next checked: its timeout, then, while it waits for
    # the people it paged, when their next step is due or their answer window
    # ends (M1-22).
    next_step_due_at: Optional[datetime]
    # The latest the current level waits for its people (O-02).
    hard_deadline_at: Optional[datetime]
    pending_takeover_user_id: Optional[uuid.UUID]
    pending_takeover_expires_at: Optional[datetime]
    paused_until: Optional[datetime] = None
    last_activity_at: Optional[datetime] = None
    started_at: datetime
    finished_at: Optional[datetime]

    model_config = {"from_attributes": True}


class IncidentChainPanelResponse(BaseModel):
    incident_id: uuid.UUID
    state: Optional[IncidentChainStateResponse]
    pages: list[IncidentPageResponse]
    # AI auto-start outcome triggered by an acknowledgment (T1/T2 start here;
    # T0 already started at incident creation). Optional so other callers of the
    # chain panel are unaffected.
    auto_start_status: Optional[str] = None
    auto_start_reason: Optional[str] = None
    resolved_tier: Optional[int] = None
    auto_start_message: Optional[str] = None


class IncidentAckRequest(BaseModel):
    via: str = Field(
        default="web_ui", pattern="^(button_click|slash_command|web_ui|api)$"
    )


class IncidentTakeRequest(BaseModel):
    confirm: bool = False  # true = confirm a pending soft-takeover
    force: bool = False  # true = force-takeover with a reason
    reason: Optional[str] = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# AI incident memory (Sprint 45 Step 6)
# ---------------------------------------------------------------------------


class IncidentMemoryResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    service_id: Optional[uuid.UUID] = None
    source_incident_id: Optional[uuid.UUID] = None
    title: str
    summary_md: str
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False
    can_edit: bool = False
    can_delete: bool = False
    created_by_user_id: Optional[uuid.UUID] = None
    created_at: datetime
    updated_at: datetime
    last_used_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class IncidentMemoryListResponse(BaseModel):
    items: list[IncidentMemoryResponse]
    total: int
    # Services this person may file memories under; None means any service and
    # Global (admins). Operators get their teams' services; viewers none.
    writable_service_ids: Optional[list[uuid.UUID]] = None


class IncidentMemoryCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    summary_md: str = Field(..., min_length=1, max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=5)
    service_id: Optional[uuid.UUID] = None


class IncidentMemoryUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    summary_md: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    tags: Optional[list[str]] = Field(default=None, max_length=5)
    # Use a sentinel so an operator can clear the service binding (set to null)
    # vs leave it untouched (field omitted from request body).
    service_id: Optional[uuid.UUID] = None
    service_id_set: bool = False
    # v2 Phase 8 - pin/unpin to protect from bounded-growth eviction.
    pinned: Optional[bool] = None


class IncidentMemoryBulkDeleteRequest(BaseModel):
    memory_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=100)


class IncidentMemoryBulkDeleteResponse(BaseModel):
    deleted: int


class SessionMemoriesUsedItem(BaseModel):
    memory: IncidentMemoryResponse
    surfaced_at: datetime
    score: Optional[float] = None


class SessionMemoriesUsedResponse(BaseModel):
    items: list[SessionMemoriesUsedItem]
    total: int


# ---------------------------------------------------------------------------
# Data retention (Sprint 53)
# ---------------------------------------------------------------------------


class RetentionCategoryConfig(BaseModel):
    category: str
    ttl_days: Optional[int] = Field(
        default=None,
        description="NULL disables auto-deletion for this category.",
    )
    last_pruned_at: Optional[datetime] = None
    last_pruned_count: Optional[int] = None
    is_default: bool = Field(
        default=False,
        description="True when the operator hasn't overridden the system default.",
    )


class RetentionCategoryStorage(BaseModel):
    category: str
    row_count: int
    estimated_bytes: int
    avg_bytes_per_row: int
    non_prunable: bool = False


class RetentionStatusResponse(BaseModel):
    default_ttl_days: int
    scheduler_enabled: bool
    last_run_at: Optional[datetime] = None
    configs: list[RetentionCategoryConfig]
    storage: list[RetentionCategoryStorage]


class RetentionUpdateItem(BaseModel):
    category: str
    ttl_days: Optional[int] = Field(
        default=None,
        description="NULL disables auto-deletion. Otherwise must be >= 1.",
    )


class RetentionUpdateRequest(BaseModel):
    configs: list[RetentionUpdateItem] = Field(..., min_length=1, max_length=20)


class RetentionRunReportItem(BaseModel):
    category: str
    ttl_days: Optional[int]
    cutoff: Optional[datetime]
    deleted_count: int
    skipped_reason: Optional[str] = None
    error: Optional[str] = None


class RetentionRunReportResponse(BaseModel):
    started_at: datetime
    finished_at: Optional[datetime]
    total_deleted: int
    total_errors: int
    items: list[RetentionRunReportItem]


class ActionLinkRequest(BaseModel):
    """A signed action link's token (M1-99). It travels in the body, never in
    a URL, so it stays out of access logs."""

    token: str = Field(..., min_length=1, max_length=2048)


class ActionLinkPreviewResponse(BaseModel):
    """What the confirm page shows. ``state`` is ready, used, expired,
    channel_off or invalid; an invalid link names no incident."""

    state: str
    message: Optional[str] = None
    action: Optional[str] = None
    action_label: Optional[str] = None
    incident_id: Optional[uuid.UUID] = None
    incident_title: Optional[str] = None
    incident_status: Optional[str] = None
    incident_severity: Optional[str] = None
    channel_name: Optional[str] = None
    expires_at: Optional[datetime] = None
    can_act: bool = False
    used_at: Optional[datetime] = None
    used_result: Optional[str] = None


class ActionLinkResultResponse(BaseModel):
    action: str
    status: str
    # False when the action changed nothing.
    changed: bool
    message: str
    incident_id: uuid.UUID
    session_id: Optional[uuid.UUID] = None
