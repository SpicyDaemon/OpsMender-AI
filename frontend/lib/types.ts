// TypeScript types matching backend Pydantic schemas exactly.

export interface TokenResponse {
  access_token: string;
  token_type: string;
}

export interface LoginResponse {
  access_token?: string | null;
  token_type: string;
  mfa_required: boolean;
  mfa_token?: string | null;
  mfa_enrollment_required: boolean;
}

export interface UserResponse {
  id: string;
  username: string;
  email: string;
  auth_source: string;
  role: "admin" | "operator" | "viewer";
  is_active: boolean;
  first_name?: string | null;
  last_name?: string | null;
  avatar_color?: string | null;
  phone?: string | null;
  /** Whether an uploaded profile picture exists (cheap flag). */
  has_avatar?: boolean;
  /** Data URL of the uploaded picture; present on /auth/me, null in lists. */
  avatar_url?: string | null;
  must_change_password?: boolean;
  mfa_enabled?: boolean;
  mfa_enrollment_required?: boolean;
  primary_org_id: string | null;
  created_at: string;
  // Sprint 56: soft-delete marker. When set, the user is hidden from
  // active lists; per-user pages render the deleted-state placeholder.
  deleted_at?: string | null;
}

export interface MFAStatusResponse {
  enabled: boolean;
  required: boolean;
  recovery_codes_remaining: number;
}

export interface MFASetupResponse {
  secret: string;
  otpauth_url: string;
  qr_data_url: string;
}

export interface MFAConfirmResponse {
  recovery_codes: string[];
}

export interface OrganizationMFASettingsResponse {
  org_id: string;
  mfa_required: boolean;
}

export interface SSOHintResponse {
  provider: "local" | "oidc" | "saml";
  label: string;
  login_path?: string | null;
  org_slug?: string | null;
}

export interface UserListResponse {
  items: UserResponse[];
  total: number;
}

export type ApiTokenRole = "admin" | "operator" | "viewer";

export interface ApiTokenResponse {
  id: string;
  name: string;
  token_prefix: string;
  role: ApiTokenRole;
  created_by: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface ApiTokenListResponse {
  items: ApiTokenResponse[];
  total: number;
}

export interface ApiTokenCreateRequest {
  name: string;
  role: ApiTokenRole;
}

export interface ApiTokenCreateResponse extends ApiTokenResponse {
  token: string;
}

// ---------------------------------------------------------------------------
// Incidents
// ---------------------------------------------------------------------------

export type Severity = "critical" | "high" | "medium" | "low";
export type IncidentStatus = "open" | "in_progress" | "resolved" | "merged";
export type AlertGroupingMode = "inherit" | "on" | "off";

export interface IncidentResponse {
  id: string;
  title: string;
  description: string;
  status: IncidentStatus;
  severity: Severity | null;
  service_id: string | null;
  ingestion_model_config_id?: string | null;
  service_name?: string | null;
  team_id?: string | null;
  team_name?: string | null;
  external_id: string | null;
  external_source: string | null;
  correlated_count: number;
  flapping: boolean;
  merged_into_incident_id?: string | null;
  created_at: string;
  updated_at: string;
  // First-acknowledgment timestamp (MTTA). Null until taken/acked.
  acknowledged_at?: string | null;
  // Responder / assignment state (Part 6)
  responder_user_id?: string | null;
  responder_display_name?: string | null;
  responder_email?: string | null;
  responder_state?: "awaiting" | "assigned" | "escalated" | "unassigned";
  acknowledged_by_user_id?: string | null;
  acknowledged_by_display_name?: string | null;
  escalated_to_user_id?: string | null;
  escalated_to_display_name?: string | null;
  // AI session state - computed by the list/detail route so the table can show
  // an "AI in progress" indicator without a per-incident fetch.
  ai_session_active?: boolean;
  ai_session_status?: SessionStatus | null;
}

export interface IncidentListResponse {
  items: IncidentResponse[];
  total: number;
  // {status: {severity: count}} whatever the status and severity filters;
  // no severity is "none" (M1-181).
  status_severity_counts?: Partial<Record<string, Partial<Record<string, number>>>>;
}

export interface RosterImpactItem {
  roster_id: string;
  roster_name: string;
  on_current_shift: boolean;
  /** Who takes the current shift once this person leaves, when they hold it. */
  current_shift_taken_by: string | null;
}

/** The Rosters a person leaves on demotion to Viewer or deactivation. */
export interface RosterImpactResponse {
  items: RosterImpactItem[];
}

export interface IncidentCombineResponse {
  primary: IncidentResponse;
  merged_incident_ids: string[];
  moved_comments: number;
  stopped_sessions: number;
}

export interface MergedIncidentRef {
  id: string;
  title: string;
  merged_into_incident_id: string | null;
}

/** Incidents combined into the given ones: a permanent delete takes them too. */
export interface MergedIncidentListResponse {
  items: MergedIncidentRef[];
}

export interface IncidentCreate {
  title: string;
  description: string;
  severity?: Severity;
  service_id?: string;
  external_id?: string;
  external_source?: string;
}

export interface FireTestIncidentRequest {
  service_id?: string;
}

export interface FireTestIncidentResponse {
  incident: IncidentResponse;
  resolved_tier: number;
  auto_start_status: "queued" | "skipped" | "failed";
  auto_start_reason: string | null;
  message: string;
}

export interface IncidentCreateResponse extends IncidentResponse {
  resolved_tier: number;
  auto_start_status: "queued" | "skipped" | "failed";
  auto_start_reason: string | null;
  auto_start_message: string;
}

export interface IncidentUpdate {
  status?: IncidentStatus;
  severity?: Severity;
  service_id?: string | null;
  service_id_set?: boolean;
  handoff_reason?: string;
}

export interface IncidentTimelineItemResponse {
  id: string;
  happened_at: string;
  lane: "response" | "tool" | "evidence" | string;
  event_type: string;
  title: string;
  body: string | null;
  actor_user_id: string | null;
  actor_label: string | null;
  status: string | null;
  session_id: string | null;
  session_label: string | null;
  session_tier: number | null;
  tool_name: string | null;
  safety_class: string | null;
  tier_decision: string | null;
  duration_ms: number | null;
  metadata: Record<string, unknown> | null;
  json_payload: Record<string, unknown> | null;
}

export interface IncidentTimelineResponse {
  items: IncidentTimelineItemResponse[];
  total: number;
}

// Sprint 61 Step 4 - postmortem authoring.
export interface IncidentPostmortemResponse {
  incident_id: string;
  postmortem_md: string | null;
  postmortem_updated_at: string | null;
  template: string;
  /** Admins and the handling team's operators write it; others read. */
  can_edit?: boolean;
}

export interface IncidentPostmortemUpdate {
  postmortem_md: string | null;
}

export interface PostmortemDraftResponse {
  incident_id: string;
  draft: string;
  source_session_ids: string[];
}

export interface IncidentCommentResponse {
  id: string;
  incident_id: string;
  body: string;
  author_user_id: string | null;
  author_label: string | null;
  source?: string;
  created_at: string;
  updated_at: string;
}

export interface IncidentCommentListResponse {
  items: IncidentCommentResponse[];
  total: number;
}

export interface PostmortemMemoryCandidate {
  memory_id: string | null;
  title: string;
  created: boolean;
}

export interface PostmortemMemoryCandidatesResponse {
  created: number;
  skipped: number;
  items: PostmortemMemoryCandidate[];
}

// ---------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------

export type SessionStatus =
  | "queued"
  | "active"
  | "awaiting_approval"
  | "completed"
  | "failed"
  | "timed_out"
  | "stopped"
  | "cancelled";

export interface SessionResponse {
  id: string;
  incident_id: string | null;
  workflow_profile_id: string | null;
  model_config_id: string | null;
  allowed_model_config_ids: string[];
  tier: number;
  model_provider: string | null;
  model_id: string | null;
  status: SessionStatus;
  summary: string | null;
  queued_at: string | null;
  queue_expires_at: string | null;
  queue_reason: string | null;
  force_started: boolean;
  capacity_warning: string | null;
  started_at: string;
  ended_at: string | null;
  tier0_max_session_seconds: number | null;
}

export interface SessionListResponse {
  items: SessionResponse[];
  total: number;
}

// v2 Phase 3 - session orchestration overview
export interface ModelCapacityRow {
  model_config_id: string;
  name: string;
  provider: string;
  model_id: string;
  max_concurrent_sessions: number | null;
  running: number;
}

export interface OrchestrationSession {
  session_id: string;
  incident_id: string | null;
  incident_title: string | null;
  priority: string | null;
  status: SessionStatus;
  tier: number;
  model_config_id: string | null;
  model_name: string | null;
  queued_at: string | null;
  queue_expires_at: string | null;
  queue_reason: string | null;
  queue_rank: number | null;
  force_started: boolean;
  started_at: string;
}

export interface OrchestrationOverview {
  models: ModelCapacityRow[];
  active_sessions: OrchestrationSession[];
  queued_sessions: OrchestrationSession[];
  active_total: number;
  queued_total: number;
}

export interface SessionCreate {
  incident_id?: string;
  tier?: number;
  model_provider?: string;
  model_id?: string;
  initial_briefing?: string;
  force?: boolean;
}

export interface SessionOverrideRequest {
  // Target tier for an intercept-override: 1 (Approval Required) or 2 (Advisory).
  tier: number;
}

// ---------------------------------------------------------------------------
// Session messages (co-pilot chat)
// ---------------------------------------------------------------------------

export type SessionMessageRole = "user" | "assistant";

export interface SessionMessageResponse {
  id: string;
  session_id: string;
  role: SessionMessageRole;
  content: string;
  created_at: string;
  consumed_by_workflow: boolean;
  node_context: string | null;
}

export interface SessionMessageListResponse {
  items: SessionMessageResponse[];
  total: number;
}

export interface SessionMessageCreate {
  content: string;
}

export interface SessionRollbackRequest {
  mcp_server?: string;
  dry_run?: boolean;
}

export interface RollbackStepResponse {
  original_tool: string;
  inverse_tool: string | null;
  parameters: Record<string, unknown>;
  status: string;
  error: string | null;
}

export interface SessionRollbackResponse {
  session_id: string;
  dry_run: boolean;
  attempted: number;
  succeeded: number;
  failed: number;
  skipped: number;
  steps: RollbackStepResponse[];
}

// ---------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------

export interface AuditEntryResponse {
  id: string;
  session_id: string | null;
  timestamp: string;
  tier: number;
  entry_type: string;
  tool_name: string | null;
  tool_parameters: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  permitted: boolean;
  block_reason: string | null;
  duration_ms: number | null;
}

export interface AuditListResponse {
  items: AuditEntryResponse[];
  total: number;
}

// ---------------------------------------------------------------------------
// Approvals
// ---------------------------------------------------------------------------

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "redirected"
  | "expired";

// What an approval request of a later planning round was written from
// (M1-166): the session's latest calls with their recorded outcome, and the
// results found to address the assistant.
export interface ApprovalEvidence {
  source: string;
  round: number;
  calls: {
    tool_name: string;
    tool_parameters?: Record<string, unknown>;
    outcome: string;
    round: number;
  }[];
  calls_not_shown: number;
  addressed: { tool_name: string; phrases: string[] }[];
  // Requests an operator rejected earlier in the same session.
  rejected?: { tool_name: string; tool_parameters?: Record<string, unknown> }[];
}

export interface ApprovalRequestResponse {
  id: string;
  session_id: string;
  session_tier: number | null;
  action: Record<string, unknown>;
  justification: string | null;
  evidence?: ApprovalEvidence | null;
  status: ApprovalStatus;
  resolution_note: string | null;
  requested_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  expires_at: string;
  extension_count: number;
  extension_notified_at: string | null;
}

export interface ApprovalListResponse {
  items: ApprovalRequestResponse[];
  total: number;
  status_counts: Partial<Record<ApprovalStatus, number>>;
}

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------

// Sprint 56 - admin People-surface request/response types
export interface UserUpdateRequest {
  role?: "admin" | "operator" | "viewer";
  is_active?: boolean;
}

export interface UserCreateRequest {
  username: string;
  email: string;
  role: "admin" | "operator" | "viewer";
  password: string;
  is_active?: boolean;
  first_name?: string | null;
  last_name?: string | null;
}

export interface MeUpdateRequest {
  username?: string;
  email?: string;
  first_name?: string | null;
  last_name?: string | null;
  avatar_color?: string | null;
  phone?: string | null;
}

export interface MePasswordChangeRequest {
  current_password: string;
  new_password: string;
}

export interface PasswordResetMintResponse {
  url: string;
  expires_at: string;
  email_sent: boolean;
  email_error: string | null;
}

export interface SoftDeletePreconditions {
  is_active: boolean;
  roster_memberships: number;
  can_delete: boolean;
}

// --- Invites (Sprint 56 Step 4) ---
export type InviteStatus = "pending" | "accepted" | "expired" | "revoked";

export interface InviteResponse {
  id: string;
  org_id: string;
  email: string;
  role: "admin" | "operator" | "viewer";
  invited_by_user_id: string | null;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  created_at: string;
  status: InviteStatus;
}

export interface InviteListResponse {
  items: InviteResponse[];
  total: number;
}

export interface InviteCreateRequest {
  email: string;
  role: "admin" | "operator" | "viewer";
  first_name?: string | null;
  last_name?: string | null;
}

export interface InviteCreatedResponse {
  invite: InviteResponse;
  url: string;
  email_sent: boolean;
  email_error: string | null;
}

export interface InvitePublicResponse {
  email: string;
  role: "admin" | "operator" | "viewer";
  org_name: string;
  expires_at: string;
  first_name?: string | null;
  last_name?: string | null;
}

export interface InviteAcceptRequest {
  username: string;
  password: string;
  first_name?: string | null;
  last_name?: string | null;
}

export interface ConfigResponse {
  tier: number;
  mcp_servers: Record<string, unknown>[];
  audit_output: string;
  logging_level: string;
  // Sprint 56: deployment-level flag the People surface reads to decide
  // whether to advertise SMTP delivery alongside the copy-paste invite URLs.
  smtp_configured?: boolean;
  // Sprint 64: simple-by-default auth visibility flags.
  // `advanced_auth_enabled` is env-driven; the two `*_configured`
  // booleans are per-tenant DB lookups. Frontend rule for surfacing
  // SSO/SAML admin settings:
  //   advanced_auth_enabled || sso_configured || saml_configured.
  advanced_auth_enabled?: boolean;
  sso_configured?: boolean;
  saml_configured?: boolean;
  // v1 paging: absolute base URL used to render a service's full alert
  // intake URL. Null/undefined when unset; the browser then falls back to
  // window.location.origin.
  public_base_url?: string | null;
  alert_grouping_default?: boolean;
}

export interface ConfigUpdate {
  tier?: number;
  logging_level?: string;
  alert_grouping_default?: boolean;
}

export interface SetupChecklistResponse {
  model_configured: boolean;
  mcp_server_added: boolean;
  integration_connected: boolean;
  skill_defined: boolean;
  ingest_token_created: boolean;
  paging_service_added: boolean;
  all_complete: boolean;
}

// ---------------------------------------------------------------------------
// Models / Providers
// ---------------------------------------------------------------------------

export interface ModelConfigResponse {
  id: string;
  name: string;
  provider: string;
  model_id: string;
  api_key_env_var: string | null;
  /** The saved key setting is not a variable name; hidden until the config is edited. */
  key_setting_invalid?: boolean;
  base_url: string | null;
  api_version: string | null;
  provider_meta: Record<string, string> | null;
  max_tokens: number;
  temperature: number;
  max_concurrent_sessions: number | null;
  is_default: boolean;
  is_active: boolean;
  created_at: string;
}

export interface ModelConfigListResponse {
  items: ModelConfigResponse[];
  total: number;
}

export interface ModelConfigValidationIssue {
  code: string;
  message: string;
}

export interface ModelConfigSaveResponse {
  config: ModelConfigResponse;
  warnings: ModelConfigValidationIssue[];
}

export interface ModelConfigTestResponse {
  ok: boolean;
  latency_ms: number | null;
  detail: string | null;
  error: string | null;
}

export interface ModelBootstrapStatusResponse {
  needs_setup: boolean;
  has_configs: boolean;
  has_default: boolean;
  default_config: ModelConfigResponse | null;
}

export interface ModelConfigUpdate {
  name?: string;
  provider: string;
  model_id: string;
  api_key_env_var?: string;
  base_url?: string;
  api_version?: string;
  provider_meta?: Record<string, string>;
  max_tokens?: number;
  temperature?: number;
  max_concurrent_sessions?: number | null;
}

export interface ProviderModelsResponse {
  provider: string;
  label: string;
  default_model_id: string;
  default_api_key_env_var: string | null;
  /** The URL the server uses when a config names none. */
  default_base_url: string | null;
  requires_api_key: boolean;
  requires_base_url: boolean;
  requires_api_version: boolean;
  available: boolean;
  models: string[];
  error: string | null;
}

export interface ProviderModelsListResponse {
  items: ProviderModelsResponse[];
  total: number;
}

// ---------------------------------------------------------------------------
// MCP Servers
// ---------------------------------------------------------------------------

export type MCPTransport = "stdio" | "sse" | "http";

export interface MCPServerResponse {
  id: string;
  name: string;
  transport: MCPTransport;
  command: string | null;
  args: string[] | null;
  url: string | null;
  env_vars: Record<string, string> | null;
  /** Environment variable names; command, args, URL and values are for admins only. */
  env_keys?: string[];
  /** Saved before v1.2 and not edited since: still receives every variable of the app. */
  inherit_env?: boolean;
  is_active: boolean;
  created_at: string;
  has_token: boolean;
  /** The stored token cannot be read with this server's secret key. */
  token_unreadable?: boolean;
  /** The stored environment values cannot be read with this server's secret key. */
  env_vars_unreadable?: boolean;
  /** "connected" | "reconnect_needed" | null */
  oauth_status: string | null;
}

export interface MCPServerListResponse {
  items: MCPServerResponse[];
  total: number;
}

export type MCPServerConnectionStatus = "healthy" | "stale" | "error";

export interface MCPServerStatusResponse {
  server_id: string;
  status: MCPServerConnectionStatus;
  last_successful_call_at: string | null;
  last_error: string | null;
}

export interface MCPServerStatusListResponse {
  items: MCPServerStatusResponse[];
  total: number;
}

export interface MCPServerUpsert {
  name: string;
  transport: MCPTransport;
  command?: string | null;
  args?: string[] | null;
  url?: string | null;
  token?: string | null;
  clear_token?: boolean;
  env_vars?: Record<string, string> | null;
  /** Clears the stored environment values; wins over env_vars. */
  clear_env_vars?: boolean;
  is_active?: boolean;
}

export interface MCPServerTestResponse {
  success: boolean;
  detail: string;
  tool_count: number;
  tool_names: string[];
}

export interface MCPOAuthStartResponse {
  authorize_url: string;
}

// ---------------------------------------------------------------------------
// Integration connectors
// ---------------------------------------------------------------------------

export type IntegrationAuthType =
  | "none"
  | "pat"
  | "oauth"
  | "app"
  | "api_key"
  | "basic"
  | "custom";

export interface IntegrationCapability {
  action: string;
  description: string;
  classification: "safe" | "caution" | "destructive";
  mutating: boolean;
  always_requires_approval: boolean;
}

export type IntegrationFieldKind =
  | "text"
  | "secret"
  | "url"
  | "number"
  | "select"
  | "textarea";

export interface IntegrationField {
  name: string;
  label: string;
  kind: IntegrationFieldKind;
  group: "credentials" | "config";
  required: boolean;
  helper: string | null;
  placeholder: string | null;
  doc_url: string | null;
  options: Array<{ value: string; label: string }>;
  default: unknown;
  /**
   * Each name the server's required-credential check takes alone for this
   * credential, in the order its adapter reads them, this field's own name
   * included; empty when only that name counts. Names taken only together
   * (Ansible's username and password) are not in it. Absent from a server
   * older than this field.
   */
  read_order?: string[];
}

export interface IntegrationKind {
  kind: string;
  label: string;
  supports_base_url: boolean;
  base_url_helper: string | null;
  base_url_placeholder: string | null;
  /** Scheme, host and port a blank base URL stands for, when it has one. */
  default_origin?: string | null;
  auth_types: IntegrationAuthType[];
  adapter_available: boolean;
  capabilities: IntegrationCapability[];
  credential_fields: Partial<
    Record<IntegrationAuthType, IntegrationField[]>
  >;
  config_fields: IntegrationField[];
}

export interface IntegrationKindListResponse {
  items: IntegrationKind[];
  total: number;
}

export interface IntegrationConnectorResponse {
  id: string;
  org_id: string;
  kind: string;
  name: string;
  base_url: string | null;
  auth_type: IntegrationAuthType;
  auth_keys: string[];
  has_auth: boolean;
  /** The stored credentials cannot be decrypted with the server's key. */
  auth_unreadable?: boolean;
  config: Record<string, unknown>;
  is_enabled: boolean;
  status: "not_configured" | "configured" | "healthy" | "error" | "disabled";
  last_checked_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface IntegrationConnectorListResponse {
  items: IntegrationConnectorResponse[];
  total: number;
}

export interface IntegrationConnectorUpsert {
  kind: string;
  name: string;
  base_url?: string | null;
  auth_type: IntegrationAuthType;
  auth?: Record<string, unknown> | null;
  clear_auth?: boolean;
  config?: Record<string, unknown>;
  is_enabled?: boolean;
}

export interface IntegrationTestResponse {
  success: boolean;
  detail: string;
  latency_ms: number | null;
}

// ---------------------------------------------------------------------------
// Legacy chat connector API
// ---------------------------------------------------------------------------

export type BotConnectorPlatform =
  | "telegram"
  | "signal"
  | "whatsapp"
  | "slack"
  | "discord"
  | "google_chat"
  | "teams"
  | "teams_workflows"
  | "mattermost"
  | "matrix"
  | "feishu"
  | "dingtalk"
  | "wecom"
  | "weixin"
  | "twilio"
  | "email"
  | "smtp"
  | "homeassistant"
  | "bluebubbles"
  | "eventbridge"
  | "custom";

export type BotConnectorCapability =
  | "incident_lookup"
  | "session_status"
  | "approvals"
  | "copilot_chat"
  | "notifications";

export type BotConnectorStatus =
  | "not_configured"
  | "configured"
  | "healthy"
  | "error"
  | "disabled";

export type NotificationTeamScope = "workspace" | "teams";
export type BotConnectorLane = "respond" | "track";

// Honest per-platform capability descriptor (see backend bots/capabilities.py).
// Drives what the Notification Channels UI advertises - it never offers an
// action a platform cannot securely support.
export interface PlatformCapabilities {
  platform: string;
  display_name: string;
  delivery: boolean;
  incident_card: boolean;
  incident_updates: boolean;
  interactive_actions: boolean;
  direct_message: boolean;
  shared_channel: boolean;
  ai_session_link: boolean;
  message_update: boolean;
  /** The card's buttons are signed links to OpsMender's confirm page
   *  (M1-100: Microsoft Teams (Workflows)); nothing acts inside the chat. */
  link_actions?: boolean;
  interaction_route: string | null;
  delivery_only: boolean;
  /** Set when OpsMender sends nothing to the platform at all (M1-96:
   *  Microsoft Teams is being rebuilt). Null or absent for every other one. */
  unavailable_reason?: string | null;
}

export interface BotConnectorResponse {
  id: string;
  name: string;
  platform: BotConnectorPlatform;
  config: Record<string, unknown> | null;
  allowed_capabilities: BotConnectorCapability[];
  lanes: BotConnectorLane[];
  status: BotConnectorStatus;
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
  last_checked_at: string | null;
  last_error: string | null;
  credential_keys: string[];
  has_credentials: boolean;
  team_scope: NotificationTeamScope;
  team_ids: string[];
  team_names: string[];
  native_actions_enabled?: boolean;
  callback_status?: string;
  callback_last_verified_at?: string | null;
  callback_last_error?: string | null;
  platform_label: string | null;
  platform_capabilities: PlatformCapabilities | null;
}

export interface BotConnectorListResponse {
  items: BotConnectorResponse[];
  total: number;
}

/** A chat channel as any member sees it to route a stage to it: these four
 *  fields only (GET /bot-connectors/routing-channels). */
export interface RoutingChannel {
  id: string;
  name: string;
  platform: BotConnectorPlatform;
  is_enabled: boolean;
}

export interface RoutingChannelListResponse {
  items: RoutingChannel[];
  total: number;
}

export interface BotConnectorUpsert {
  name: string;
  platform: BotConnectorPlatform;
  config?: Record<string, unknown> | null;
  credentials?: Record<string, string> | null;
  clear_credentials?: boolean;
  allowed_capabilities: BotConnectorCapability[];
  lanes?: BotConnectorLane[];
  team_scope?: NotificationTeamScope;
  team_ids?: string[];
  status?: BotConnectorStatus;
  is_enabled?: boolean;
  native_actions_enabled?: boolean;
}

export type BotConnectorTestCheckLevel = "pass" | "warn" | "fail";

export interface BotConnectorTestCheck {
  name: string;
  level: BotConnectorTestCheckLevel;
  detail: string;
}

export interface BotConnectorTestResponse {
  success: boolean;
  detail: string;
  status: BotConnectorStatus;
  checks: BotConnectorTestCheck[];
  live_message_sent: boolean;
  target_chat_id: string | null;
}

export interface BotConnectorTestRequest {
  live?: boolean;
  chat_id?: string;
}

export type BotConnectorFieldKind =
  | "text"
  | "secret"
  | "select"
  | "textarea"
  | "url";

export type BotConnectorFieldGroup = "config" | "credentials";

export interface BotConnectorFieldOption {
  value: string;
  label: string;
}

export interface BotConnectorFieldSchema {
  name: string;
  label: string;
  kind: BotConnectorFieldKind;
  group: BotConnectorFieldGroup;
  required: boolean;
  default: unknown | null;
  helper: string | null;
  doc_url: string | null;
  placeholder: string | null;
  options: BotConnectorFieldOption[];
}

export interface BotConnectorPlatformSchema {
  platform: string;
  fields: BotConnectorFieldSchema[];
  oauth_enabled: boolean;
  label: string | null;
  capabilities: PlatformCapabilities | null;
}

export interface BotConnectorPlatformListResponse {
  items: BotConnectorPlatformSchema[];
  total: number;
}

// ---------------------------------------------------------------------------
// Workflow Profiles
// ---------------------------------------------------------------------------

export type WorkflowNode =
  | "recall"
  | "observe"
  | "diagnose"
  | "plan"
  | "tier_gate"
  | "execute"
  | "verify"
  | "summarize"
  | "remember";

export interface WorkflowSettingsResponse {
  workflow_enabled: boolean;
  node_order: WorkflowNode[];
}

export interface WorkflowSettingsUpdate {
  workflow_enabled: boolean;
  node_order: WorkflowNode[];
}

// ---------------------------------------------------------------------------
// Skills
// ---------------------------------------------------------------------------

export type SkillAssignment =
  | "unassigned"
  | "global"
  | "server"
  | "integration";

export interface SkillResponse {
  id: string;
  name: string;
  description: string | null;
  mcp_server_id: string | null;
  integration_connector_id: string | null;
  assignment: SkillAssignment;
  content_md: string;
  conversion_notice?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SkillListResponse {
  items: SkillResponse[];
  total: number;
}

export interface SkillCreate {
  name: string;
  content_md: string;
  description?: string | null;
  mcp_server_id?: string | null;
  integration_connector_id?: string | null;
  assignment?: SkillAssignment;
}

export interface SkillUpdate {
  name: string;
  content_md: string;
  description?: string | null;
  mcp_server_id?: string | null;
  integration_connector_id?: string | null;
  assignment?: SkillAssignment;
}

export interface SkillTemplateResponse {
  name: string;
  content_md: string;
  template: string;
  templates: SkillTemplateOption[];
}

export interface SkillCloneRequest {
  name: string;
  mcp_server_id?: string | null;
  integration_connector_id?: string | null;
  description?: string | null;
  assignment?: SkillAssignment;
}

export interface SkillTemplateOption {
  id: string;
  label: string;
  description: string;
}

export type SkillClassification = "safe" | "caution" | "destructive";

export interface SkillDiscoveredTool {
  name: string;
  description: string | null;
  suggested_classification: SkillClassification;
  generic: boolean;
  suggested_deny: boolean;
  needs_review: boolean;
  rationale: string;
}

export interface SkillDiscoverResponse {
  mcp_server_id?: string | null;
  mcp_server_name?: string | null;
  integration_connector_id?: string | null;
  integration_connector_name?: string | null;
  tools: SkillDiscoveredTool[];
}

export interface SkillGenerateOperation {
  tool: string;
  classification: SkillClassification;
  deny?: boolean;
  allow_generic?: boolean;
  reversible?: boolean | null;
  notes?: string | null;
}

export interface SkillGenerateRequest {
  name: string;
  description?: string | null;
  environment?: string;
  operations: SkillGenerateOperation[];
  tier0_instructions?: string;
  tier1_instructions?: string;
  tier2_instructions?: string;
  integration_connector_id?: string | null;
}

export interface SkillGenerateResponse {
  name: string;
  content_md: string;
}

export interface SkillValidationIssue {
  severity: "error" | "warning";
  message: string;
  line: number | null;
}

export interface SkillOperationSummary {
  tool: string;
  classification: SkillClassification;
  tiers: Record<"T0" | "T1" | "T2", string>;
}

export interface SkillValidateResponse {
  valid: boolean;
  issues: SkillValidationIssue[];
  operations: SkillOperationSummary[];
}

export interface SkillAISuggestRequest {
  intent?: string;
  environment?: string;
  tools: { name: string; description?: string | null }[];
}

export interface SkillAISuggestedTool {
  name: string;
  classification: SkillClassification;
  deny: boolean;
  allow_generic: boolean;
  reversible: boolean | null;
  compensating_inverse: string | null;
  generic: boolean;
  needs_review: boolean;
  rationale: string;
}

export interface SkillAISuggestResponse {
  tools: SkillAISuggestedTool[];
  tier0_instructions: string;
  tier1_instructions: string;
  tier2_instructions: string;
  environment: string;
}

// ---------------------------------------------------------------------------
// Legacy intake token API
// ---------------------------------------------------------------------------

export type IngestProvider =
  | "auto"
  | "cloudwatch"
  | "azure_monitor"
  | "gcp_monitoring"
  | "oci_monitoring"
  | "sentry"
  | "newrelic"
  | "splunk"
  | "rollbar"
  | "bugsnag"
  | "elastic_watcher"
  | "honeycomb"
  | "dynatrace"
  | "appdynamics"
  | "loki"
  | "generic";

export interface IngestTokenResponse {
  id: string;
  name: string;
  provider: IngestProvider;
  is_active: boolean;
  created_at: string;
  last_used_at: string | null;
  shape_cache_size: number;
}

export interface IngestTokenCreatedResponse {
  id: string;
  name: string;
  provider: IngestProvider;
  token: string;
  is_active: boolean;
  created_at: string;
}

export interface IngestTokenListResponse {
  items: IngestTokenResponse[];
  total: number;
}

export interface IngestTokenCreate {
  name: string;
  provider: IngestProvider;
  sample_payload?: Record<string, unknown> | null;
}

export interface IngestProviderItem {
  key: string;
  label: string;
}

export interface IngestProviderListResponse {
  items: IngestProviderItem[];
}

export interface IngestLearnPreview {
  title: string;
  description: string;
  severity: string | null;
  external_id: string | null;
  status: string;
}

export interface IngestTokenLearnShapeResponse {
  shape_hash: string;
  paths: Record<string, string>;
  cache_hit: boolean;
  preview: IngestLearnPreview;
}

// ---------------------------------------------------------------------------
// WebSocket messages
// ---------------------------------------------------------------------------

export type WSMessageType =
  | "node_transition"
  | "tool_call"
  | "approval_requested"
  | "approval_resolved"
  | "chat_message_user"
  | "chat_message_assistant"
  | "error"
  | "session_end"
  | "session_overridden";

export interface WSMessage {
  type: WSMessageType;
  data: Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// Reliability (Sprint 25)
// ---------------------------------------------------------------------------

export type SLATargetKind = "http" | "tcp" | "external";

export type UptimeStatus = "up" | "down" | "unknown";

export interface SLATargetResponse {
  id: string;
  name: string;
  kind: SLATargetKind;
  config: Record<string, unknown> | null;
  owner_team: string | null;
  service_id: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  // Computed convenience fields (Reliability v1)
  url: string | null;
  monitor_type: string | null; // "http" | "https"
  current_status: UptimeStatus;
  last_check_at: string | null;
  uptime_30d_pct: number | null;
  active_slo_count: number;
  // Resolved from service_id (Phase 6)
  service_name: string | null;
  team_id: string | null;
  team_name: string | null;
}

export interface SLORecommendation {
  slo_id: string;
  slo_name: string;
  target_id: string;
  target_name: string;
  severity: "critical" | "warning";
  objective_pct: number;
  actual_pct: number;
  error_budget_remaining_pct: number;
  burn_rate: number;
  target_status: UptimeStatus;
  service_id: string | null;
  service_name: string | null;
  team_id: string | null;
  team_name: string | null;
  headline: string;
  actions: string[];
}

export interface SLORecommendationsResponse {
  items: SLORecommendation[];
  total: number;
  generated_at: string;
}

export interface SLASummaryResponse {
  total_targets: number;
  targets_up: number;
  targets_down: number;
  targets_unknown: number;
  avg_uptime_30d_pct: number | null;
  active_slo_warnings: number;
}

export interface SLATargetListResponse {
  items: SLATargetResponse[];
  total: number;
}

export interface SLATargetCreate {
  name: string;
  kind: SLATargetKind;
  config?: Record<string, unknown> | null;
  owner_team?: string | null;
  is_active?: boolean;
}

export interface SLATargetUpdate {
  name?: string;
  kind?: SLATargetKind;
  config?: Record<string, unknown> | null;
  owner_team?: string | null;
  is_active?: boolean;
}

export interface SLOResponse {
  id: string;
  target_id: string;
  name: string;
  objective_pct: number;
  window_seconds: number;
  burn_alert_threshold: number | null;
  is_active: boolean;
  created_at: string;
}

export interface SLOListResponse {
  items: SLOResponse[];
  total: number;
}

export type MaintenanceWindowScopeType =
  | "global"
  | "service"
  | "roster"
  | "team";

export type NotificationChannelKey =
  | "slack_dm"
  | "teams_dm"
  | "email"
  | "sms"
  | "voice";

/**
 * One ordered notification escalation stage for a priority. `channel_id` is a
 * configured Notification Channel id (BotConnector) or a legacy delivery key.
 * `delay_seconds` gates the *next* stage if the incident stays unacknowledged.
 */
export interface RoutingStage {
  channel_id: string;
  delay_seconds: number;
}

export interface QuietHoursWindow {
  start: string;
  end: string;
}

export interface QuietHoursConfig {
  // Flat window shape read by the dispatcher (backend/paging/dispatch.py).
  weekday_start?: string | null;
  weekday_end?: string | null;
  // Optional days-of-week restriction; Python weekday ints (Mon=0 .. Sun=6).
  days?: number[] | null;
  min_priority_to_break?: Priority | null;
  time_zone?: string | null;
  // Legacy nested shape kept for backward-compatible reads.
  weekday?: QuietHoursWindow | null;
  weekend?: QuietHoursWindow | null;
}

export interface UserNotificationPrefResponse {
  user_id: string;
  org_id: string;
  channels: Record<string, Record<string, string>>;
  // New shape: ordered stages per priority. Legacy rows may still be a flat
  // list of channel-key strings; the UI normalizes both on load.
  routing: Record<string, (RoutingStage | string)[]>;
  quiet_hours: QuietHoursConfig | null;
  updated_at: string;
}

export interface NotificationSettingsResponse {
  org_id: string;
  notification_dedup_window_minutes: number;
}

export interface VoiceSettingsResponse {
  configured: boolean;
  enabled: boolean;
  account_sid: string;
  auth_token_set: boolean;
  /** The stored token cannot be read with this server's secret key. */
  auth_token_unreadable?: boolean;
  sms_from_number: string;
  voice_from_number: string | null;
  source: "database" | "environment" | null;
}

export interface VoiceSettingsUpdate {
  enabled?: boolean;
  account_sid?: string | null;
  auth_token?: string | null;
  sms_from_number?: string | null;
  voice_from_number?: string | null;
}

export interface ChannelAvailabilityResponse {
  sms: boolean;
  voice: boolean;
}

export interface VoiceSettingsTestResponse {
  ok: boolean;
  message: string;
}

export interface MaintenanceWindowResponse {
  /** When the covered teams and admins were told an operator's window started. */
  start_announced_at?: string | null;
  id: string;
  name: string;
  reason: string | null;
  description: string | null;
  starts_at: string;
  ends_at: string;
  rrule: string | null;
  target_ids: string[];
  scope_type: MaintenanceWindowScopeType;
  scope_id: string | null;
  scope_ids: string[];
  created_by: string | null;
  created_at: string;
  approved: boolean;
  approved_by: string | null;
  approved_at: string | null;
}

export interface MaintenanceWindowListResponse {
  items: MaintenanceWindowResponse[];
  total: number;
}

export interface UptimeSeriesPoint {
  ts: string;
  up_pct: number;
  status: UptimeStatus;
}

export interface UptimeEpisode {
  started_at: string;
  ended_at: string | null; // null == ongoing
  duration_seconds: number;
  maintenance: boolean;
}

export interface SLATargetUptimeResponse {
  uptime_pct: number;
  total_samples: number;
  up_samples: number;
  downtime_seconds: number;
  suppressed_seconds: number;
  mtbf_seconds: number | null;
  down_events: number;
  series: UptimeSeriesPoint[];
  episodes: UptimeEpisode[];
}

export interface ResponseTimeSeriesPoint {
  ts: string;
  avg_latency_ms: number | null;
  min_latency_ms: number | null;
  max_latency_ms: number | null;
  samples: number;
}

export interface ResponseTimeResponse {
  target_id: string;
  window: string;
  avg_latency_ms: number | null;
  min_latency_ms: number | null;
  max_latency_ms: number | null;
  total_samples: number;
  series: ResponseTimeSeriesPoint[];
}

export interface SLOStatusResponse {
  objective_pct: number;
  actual_pct: number;
  error_budget_remaining_pct: number;
  burn_rate: number;
  compliant: boolean;
}
// ---------------------------------------------------------------------------
// Bot User Links (Sprint 27)
// ---------------------------------------------------------------------------

export interface BotUserLinkResponse {
  id: string;
  connector_id: string;
  platform_user_id: string;
  external_username?: string | null;
  external_display_name?: string | null;
  opsmender_user_id: string;
  opsmender_username: string;
  opsmender_role: string;
  created_at: string;
  last_seen_at?: string | null;
  verified?: boolean;
}

export interface BotUserLinkListResponse {
  items: BotUserLinkResponse[];
  total: number;
}

export interface BotUserLinkCreate {
  platform_user_id: string;
  external_username?: string | null;
  external_display_name?: string | null;
  opsmender_user_id: string;
}

// ---------------------------------------------------------------------------
// Workspace settings
// ---------------------------------------------------------------------------

export interface BrandingConfig {
  company_name?: string;
  logo_url?: string;
  primary_color?: string; // Hex code
  secondary_color?: string; // Hex code
  favicon_url?: string;
}

export interface OrganizationResponse {
  id: string;
  name: string;
  slug: string;
  branding: BrandingConfig | null;
  mfa_required: boolean;
  created_at: string;
}

export interface OrganizationUpdate {
  name?: string;
  slug?: string;
  branding?: BrandingConfig;
}

export interface OrganizationDomainResponse {
  id: string;
  org_id: string;
  domain: string;
  is_primary: boolean;
  verified: boolean;
  created_at: string;
}

export interface OrganizationDomainListResponse {
  items: OrganizationDomainResponse[];
  total: number;
}

export interface OrganizationDomainCreate {
  domain: string;
  is_primary?: boolean;
  verified?: boolean;
}

export interface TenantContextResponse {
  pinned: boolean;
  org_id?: string | null;
  org_name?: string | null;
  org_slug?: string | null;
  branding?: BrandingConfig | null;
  host?: string | null;
  sso_enabled?: boolean;
  sso_login_path?: string | null;
  saml_enabled?: boolean;
  saml_login_path?: string | null;
}

export interface OrgSSOConfigResponse {
  configured: boolean;
  id: string | null;
  org_id: string;
  provider: "oidc";
  is_active: boolean;
  discovery_url: string;
  client_id: string;
  has_client_secret: boolean;
  /** The stored client secret cannot be read with this server's secret key. */
  client_secret_unreadable?: boolean;
  scopes: string;
  email_claim: string;
  name_claim: string;
  default_role: "admin" | "operator" | "viewer";
  allowed_email_domains: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface OrgSSOConfigCreate {
  provider?: "oidc";
  discovery_url: string;
  client_id: string;
  client_secret?: string | null;
  is_active?: boolean;
  scopes?: string;
  email_claim?: string;
  name_claim?: string;
  default_role?: "admin" | "operator" | "viewer";
  allowed_email_domains?: string | null;
}

export interface OrgSAMLConfigResponse {
  configured: boolean;
  id: string | null;
  org_id: string;
  is_active: boolean;
  idp_metadata_url: string | null;
  has_idp_metadata_xml: boolean;
  email_attribute: string;
  name_attribute: string;
  default_role: "admin" | "operator" | "viewer";
  allowed_email_domains: string | null;
  want_assertions_signed: boolean;
  want_response_signed: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface OrgSAMLConfigCreate {
  is_active?: boolean;
  idp_metadata_url?: string | null;
  idp_metadata_xml?: string | null;
  email_attribute?: string;
  name_attribute?: string;
  default_role?: "admin" | "operator" | "viewer";
  allowed_email_domains?: string | null;
  want_assertions_signed?: boolean;
  want_response_signed?: boolean;
}

// ---------------------------------------------------------------------------
// Paging (Sprint 33)
// ---------------------------------------------------------------------------

export type Priority = "P0" | "P1" | "P2" | "P3";
export type ResponseMode =
  | "auto_resolve"
  | "notify"
  | "page"
  | "escalate_immediate";
export type RosterPattern = "weekly" | "daily" | "custom_n_days";

export interface TeamResponse {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
}

export interface TeamListResponse {
  items: TeamResponse[];
  total: number;
}

export interface TeamCreate {
  name: string;
  slug: string;
  description?: string;
}

export interface TeamUpdate {
  name?: string;
  description?: string;
}

export interface TeamMemberResponse {
  id: string;
  team_id: string;
  user_id: string;
  role: "member" | "lead";
  added_at: string;
}

export interface TeamMemberListResponse {
  items: TeamMemberResponse[];
  total: number;
}

export interface ServiceResponse {
  id: string;
  team_id: string;
  name: string;
  slug: string;
  description: string | null;
  priority: Priority;
  alert_grouping: AlertGroupingMode;
  mcp_server_ids: string[];
  model_config_ids: string[];
  allowed_integration_connector_ids: string[];
  integration_action_overrides: Record<string, Record<string, boolean>>;
  ai_default_tier?: number | null;
  /** Full URL: only in the create and rotate responses (shown once). */
  intake_url: string | null;
  /** Masked, e.g. "/api/v1/intake/svc_F8Gn…"; admins and operators only. */
  intake_url_hint?: string | null;
  external_refs: Record<string, unknown> | null;
  is_active: boolean;
  created_at: string;
  /** Advisory only; filled for admins and operators, empty for viewers. */
  tool_source_overlaps?: ToolSourceOverlap[];
}

/** An MCP server and a native connector on one service that appear to reach
 * the same system. The model sees both and picks by description; only the
 * native connector links tickets to the incident. */
export interface ToolSourceOverlap {
  kind: string;
  connector_id: string;
  connector_name: string;
  mcp_server_id: string;
  mcp_server_name: string;
  matched_term: string;
}

export interface ServiceListResponse {
  items: ServiceResponse[];
  total: number;
}

export interface ServiceCreate {
  team_id: string;
  name: string;
  slug: string;
  description?: string;
  priority?: Priority;
  alert_grouping?: AlertGroupingMode;
  mcp_server_ids?: string[];
  model_config_ids?: string[];
  allowed_integration_connector_ids?: string[];
  integration_action_overrides?: Record<string, Record<string, boolean>>;
  ai_default_tier?: number | null;
  external_refs?: Record<string, unknown>;
  is_active?: boolean;
}

export interface ServiceUpdate {
  team_id?: string;
  name?: string;
  description?: string;
  priority?: Priority;
  alert_grouping?: AlertGroupingMode;
  mcp_server_ids?: string[];
  model_config_ids?: string[];
  allowed_integration_connector_ids?: string[];
  integration_action_overrides?: Record<string, Record<string, boolean>>;
  ai_default_tier?: number | null;
  external_refs?: Record<string, unknown>;
  is_active?: boolean;
}

export interface RosterResponse {
  id: string;
  team_id: string;
  name: string;
  description: string | null;
  time_zone: string;
  pattern: RosterPattern;
  pattern_length: number;
  coverage_start_time: string;
  coverage_end_time: string;
  handoff_time: string;
  handoff_day: string | null;
  anchor_date: string;
  is_active: boolean;
  created_at: string;
}

export interface RosterListResponse {
  items: RosterResponse[];
  total: number;
}

export interface RosterCreate {
  team_id: string;
  name: string;
  description?: string;
  time_zone?: string;
  pattern?: RosterPattern;
  pattern_length?: number;
  coverage_start_time?: string;
  coverage_end_time?: string;
  handoff_time?: string;
  handoff_day?: string;
  anchor_date: string;
  is_active?: boolean;
}

export interface RosterMemberResponse {
  id: string;
  roster_id: string;
  user_id: string;
  position_index: number;
  added_at: string;
}

export interface RosterMemberListResponse {
  items: RosterMemberResponse[];
  total: number;
}

export interface RosterOverrideResponse {
  id: string;
  roster_id: string;
  covering_user_id: string;
  starts_at: string;
  ends_at: string;
  reason: string | null;
  created_by: string | null;
  created_at: string;
}

export interface PriorityRuleResponse {
  id: string;
  name: string;
  rule_index: number;
  condition: Record<string, unknown>;
  priority: Priority;
  response_mode: ResponseMode | null;
  is_active: boolean;
  created_at: string;
}

export interface PriorityRuleListResponse {
  items: PriorityRuleResponse[];
  total: number;
}

export interface PriorityRuleCreate {
  name: string;
  rule_index?: number;
  condition: Record<string, unknown>;
  priority: Priority;
  response_mode?: ResponseMode;
  is_active?: boolean;
}

export interface IncidentAssignmentResponse {
  id: string;
  incident_id: string;
  assigned_to: string;
  assigned_by: "escalation_chain" | "manual" | "self_ack" | "admin_force";
  assigned_at: string;
  released_at: string | null;
}

export interface SuppressedByMaintenanceWindow {
  id: string;
  name: string;
  starts_at: string;
  ends_at: string;
  scope_type: MaintenanceWindowScopeType;
}

export interface IncidentPagingPanelResponse {
  incident_id: string;
  priority: Priority | null;
  response_mode: ResponseMode | null;
  service_id: string | null;
  assignment: IncidentAssignmentResponse | null;
  suppressed_by_maintenance_window: SuppressedByMaintenanceWindow | null;
  /** Someone asked the owner to hand the incident over. */
  pending_takeover?: PendingTakeover | null;
  /** Admins, the handling team's operators and people its Escalation Chain paged now. */
  can_take?: boolean;
  can_force_take?: boolean;
  /** Admins and operators on the incident's team can hand it to another team. */
  can_reassign?: boolean;
  /** Admins and operators on the incident's team can resolve or reopen it. */
  can_resolve?: boolean;
  /** The owner and admins start, stop and steer the incident's AI session. */
  can_control_session?: boolean;
  /** The owner, operators of the handling team and admins answer approvals. */
  can_approve?: boolean;
  /** Admins, the owner, and operators on the incident's team. */
  can_manage_responders?: boolean;
  /** People asked to help besides the owner, oldest first. */
  responders?: IncidentResponderResponse[];
  /** Pending requests to people from other teams; each holds a slot. */
  responder_requests?: IncidentResponderRequestResponse[];
  responder_limit?: number;
}

export interface IncidentResponderResponse {
  user_id: string;
  username: string;
  added_by_user_id: string | null;
  added_by_username: string | null;
  added_at: string;
}

export interface IncidentResponderListResponse {
  items: IncidentResponderResponse[];
  limit: number;
}

/** A request for someone outside the handling team to join as a responder. */
export interface IncidentResponderRequestResponse {
  id: string;
  incident_id: string;
  user_id: string;
  username: string;
  requested_by_user_id?: string | null;
  requested_by_username?: string | null;
  status: "pending" | "accepted" | "declined" | "expired" | "cancelled";
  message?: string | null;
  created_at: string;
  expires_at: string;
  decided_at?: string | null;
}

export interface IncidentResponderRequestListResponse {
  items: IncidentResponderRequestResponse[];
  limit: number;
}

export interface IncidentReassignOption {
  team_id: string;
  team_name: string;
  chain_id: string | null;
  chain_name: string | null;
  /** Why nobody would be paged, or how a P2/P3 team hears about it. */
  note: string | null;
}

export interface IncidentReassignOptionsResponse {
  current_team_id: string | null;
  current_team_name: string | null;
  /** False for P2/P3 incidents, which notify instead of paging. */
  pages: boolean;
  options: IncidentReassignOption[];
}

export interface PendingTakeover {
  user_id: string;
  username: string;
  expires_at: string;
}

export interface OnCallResolveResponse {
  roster_id: string;
  at: string;
  user_id: string | null;
}

export interface OnCallRangeItem {
  at: string;
  user_id: string | null;
  is_override: boolean;
  override_id: string | null;
}

export interface OnCallRangeResponse {
  roster_id: string;
  from_at: string;
  to_at: string;
  step_hours: number;
  items: OnCallRangeItem[];
}

// ---------------------------------------------------------------------------
// Escalation chains (Sprint 34)
// ---------------------------------------------------------------------------

export type EscalationTargetType = "roster" | "user" | "team";

export type ChainStatus =
  | "running"
  | "paused"
  | "acked"
  | "exhausted"
  | "resolved"
  | "cancelled";

export interface EscalationChainResponse {
  id: string;
  team_id: string;
  name: string;
  description: string | null;
  is_active: boolean;
  created_at: string;
}

export interface EscalationChainListResponse {
  items: EscalationChainResponse[];
  total: number;
}

export interface EscalationChainCreate {
  team_id: string;
  name: string;
  description?: string;
  is_active?: boolean;
}

export interface EscalationStepResponse {
  id: string;
  chain_id: string;
  step_index: number;
  target_type: EscalationTargetType;
  target_id: string;
  timeout_seconds: number;
  notify_channels: Record<string, unknown> | null;
}

export interface EscalationStepListResponse {
  items: EscalationStepResponse[];
  total: number;
}

export interface EscalationStepCreate {
  step_index: number;
  target_type: EscalationTargetType;
  target_id: string;
  timeout_seconds?: number;
  notify_channels?: Record<string, unknown>;
}

export interface ChainWhereUsedItem {
  service_id: string;
  service_name: string;
  team_id: string | null;
  team_name: string | null;
  applies_when: Record<string, unknown> | null;
}

export interface ChainWhereUsedResponse {
  chain_id: string;
  items: ChainWhereUsedItem[];
  total: number;
}

export type EscalationCalendarStatus =
  | "covered"
  | "unassigned"
  | "outside_coverage"
  | "disabled_roster"
  | "empty_roster"
  | "inactive_user"
  | "deleted_user"
  | "maintenance"
  | "unknown";

export interface EscalationCalendarLevel {
  level: number;
  target_type: EscalationTargetType;
  target_id: string;
  target_name: string;
  resolved_user_id: string | null;
  resolved_user_name: string | null;
  resolved_user_email: string | null;
  coverage_start: string | null;
  coverage_end: string | null;
  coverage_time_zone: string | null;
  status: EscalationCalendarStatus;
  warnings: string[];
}

export interface EscalationCalendarDay {
  date: string;
  levels: EscalationCalendarLevel[];
}

export interface EscalationCalendarResponse {
  chain_id: string;
  chain_name: string;
  team_id: string;
  team_name: string | null;
  start: string;
  end: string;
  range: "today" | "7d" | "30d" | "90d";
  days: EscalationCalendarDay[];
}

// Team "On Call Schedule" calendar (all chains + levels per day).
export interface TeamCalendarChain {
  chain_id: string;
  chain_name: string;
  levels: EscalationCalendarLevel[];
}

export interface TeamCalendarMaintenance {
  id: string;
  name: string;
  scope_type: string;
}

export interface TeamOnCallCalendarDay {
  date: string;
  chains: TeamCalendarChain[];
  maintenance: TeamCalendarMaintenance[];
  suppressed: boolean;
}

export interface TeamOnCallCalendarResponse {
  team_id: string;
  team_name: string | null;
  start: string;
  end: string;
  days: TeamOnCallCalendarDay[];
}

export interface IncidentPageRecord {
  id: string;
  incident_id: string;
  user_id: string;
  chain_id: string | null;
  step_index: number | null;
  channel: string;
  sent_at: string;
  ack_at: string | null;
  ack_via: string | null;
  delivery_status: string;
}

export interface IncidentChainStateRecord {
  id: string;
  incident_id: string;
  chain_id: string;
  status: ChainStatus;
  current_step_index: number;
  // The level's next check: its timeout, then, while it waits for the people
  // it paged, their next step or the end of their answer window.
  next_step_due_at: string | null;
  // The latest the current level waits for its people (O-02).
  hard_deadline_at: string | null;
  pending_takeover_user_id: string | null;
  pending_takeover_expires_at: string | null;
  paused_until?: string | null;
  last_activity_at?: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface IncidentChainPanelResponse {
  incident_id: string;
  state: IncidentChainStateRecord | null;
  pages: IncidentPageRecord[];
  auto_start_status?: "queued" | "skipped" | "failed" | null;
  auto_start_reason?: string | null;
  resolved_tier?: number | null;
  auto_start_message?: string | null;
}

// ---------------------------------------------------------------------------
// AI incident memory (Sprint 45)
// ---------------------------------------------------------------------------

export interface IncidentMemoryResponse {
  id: string;
  org_id: string;
  service_id: string | null;
  source_incident_id: string | null;
  title: string;
  summary_md: string;
  tags: string[];
  can_edit: boolean;
  can_delete: boolean;
  created_by_user_id: string | null;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

export interface IncidentMemoryListResponse {
  items: IncidentMemoryResponse[];
  total: number;
  /** Services this person may file memories under; null means any and Global. */
  writable_service_ids?: string[] | null;
}

export interface OrgEmailSettingsResponse {
  org_id: string;
  configured: boolean;
  host: string;
  port: number;
  security: "starttls" | "ssl" | "none";
  username: string | null;
  from_name: string | null;
  from_address: string;
  has_password: boolean;
  /** The stored password cannot be read with this server's secret key. */
  password_unreadable?: boolean;
  source: "database" | "environment" | null;
}

export interface OrgEmailSettingsUpsert {
  host: string;
  port: number;
  security: "starttls" | "ssl" | "none";
  username?: string | null;
  password?: string | null;
  clear_password?: boolean;
  from_name?: string | null;
  from_address: string;
}

export interface ReportScheduleResponse {
  id: string;
  org_id: string;
  name: string;
  cadence: "weekly" | "monthly" | "quarterly";
  recipients: string[];
  filters: Record<string, unknown>;
  format: "csv" | "pdf";
  next_run_at: string;
  /** Where the schedule's day and time are read (IANA). */
  time_zone?: string;
  run_day?: number | null;
  run_time?: string | null;
  enabled: boolean;
  last_run_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReportScheduleUpsert {
  name: string;
  cadence: "weekly" | "monthly" | "quarterly";
  recipients: string[];
  filters?: Record<string, unknown>;
  format: "csv" | "pdf";
  next_run_at: string;
  /** Defaults to UTC; the first run sets the day and local time kept. */
  time_zone?: string;
  enabled?: boolean;
}

export interface ReportScheduleListResponse {
  items: ReportScheduleResponse[];
  total: number;
}

export interface IncidentMemoryBulkDeleteResponse {
  deleted: number;
}

export interface IncidentMemoryCreate {
  title: string;
  summary_md: string;
  tags?: string[];
  service_id?: string | null;
}

export interface IncidentMemoryUpdate {
  title?: string;
  summary_md?: string;
  tags?: string[];
  service_id?: string | null;
  service_id_set?: boolean;
}

export interface SessionMemoriesUsedItem {
  memory: IncidentMemoryResponse;
  surfaced_at: string;
  score: number | null;
}

export interface SessionMemoriesUsedResponse {
  items: SessionMemoriesUsedItem[];
  total: number;
}

// ---------------------------------------------------------------------------
// Analytics
// ---------------------------------------------------------------------------

export interface AnalyticsRangeParams {
  from?: string;
  to?: string;
  service_id?: string;
}

export interface NoiseDedupBreakdown {
  created: number;
  updated: number;
  skipped: number;
}

export interface TopNoisyService {
  service_id: string | null;
  service_name: string;
  inbound_alerts: number;
  incidents_created: number;
  alerts_per_created_incident: number;
}

export interface AlertsByHourPoint {
  hour: number;
  alerts: number;
}

export interface NoiseAnalyticsResponse {
  from_at: string;
  to_at: string;
  service_id: string | null;
  definitions: Record<string, string>;
  inbound_alerts: number;
  incidents_created: number;
  dedup_breakdown: NoiseDedupBreakdown;
  noise_reduction_ratio: number;
  grouped_alert_savings: number;
  flapping_incident_count: number;
  top_noisy_services: TopNoisyService[];
  alerts_by_hour_utc: AlertsByHourPoint[];
  hour_display_caveat: string;
}

export interface ResponseMetricSummary {
  incident_count: number;
  acknowledged_count: number;
  resolved_count: number;
  mtta_seconds: number | null;
  mttr_seconds: number | null;
}

export interface ResponseServiceSummary extends ResponseMetricSummary {
  service_id: string | null;
  service_name: string;
}

export interface ResponsePrioritySummary extends ResponseMetricSummary {
  priority: string;
}

export interface ResponseWeeklyTrendPoint extends ResponseMetricSummary {
  week_start: string;
}

export interface ResponseAnalyticsResponse {
  from_at: string;
  to_at: string;
  service_id: string | null;
  definitions: Record<string, string>;
  overall: ResponseMetricSummary;
  per_service: ResponseServiceSummary[];
  per_priority: ResponsePrioritySummary[];
  weekly_trend: ResponseWeeklyTrendPoint[];
}

// ---------------------------------------------------------------------------
// Data retention (Sprint 53)
// ---------------------------------------------------------------------------

export type RetentionCategory =
  | "audit_entries"
  | "ingest_log"
  | "incident_memory_recall_log"
  | "bot_action_audit";

export interface RetentionCategoryConfig {
  category: string;
  ttl_days: number | null;
  last_pruned_at: string | null;
  last_pruned_count: number | null;
  is_default: boolean;
}

export interface RetentionCategoryStorage {
  category: string;
  row_count: number;
  estimated_bytes: number;
  avg_bytes_per_row: number;
  non_prunable: boolean;
}

export interface RetentionStatusResponse {
  default_ttl_days: number;
  scheduler_enabled: boolean;
  last_run_at: string | null;
  configs: RetentionCategoryConfig[];
  storage: RetentionCategoryStorage[];
}

export interface RetentionUpdateRequest {
  configs: Array<{ category: string; ttl_days: number | null }>;
}

export interface RetentionRunReportItem {
  category: string;
  ttl_days: number | null;
  cutoff: string | null;
  deleted_count: number;
  skipped_reason: string | null;
  error: string | null;
}

export interface RetentionRunReportResponse {
  started_at: string;
  finished_at: string | null;
  total_deleted: number;
  total_errors: number;
  items: RetentionRunReportItem[];
}

/** A signed action link's state for the confirm page (M1-99). */
export interface ActionLinkPreview {
  state: "ready" | "used" | "expired" | "channel_off" | "invalid";
  message: string | null;
  action: string | null;
  action_label: string | null;
  incident_id: string | null;
  incident_title: string | null;
  incident_status: string | null;
  incident_severity: string | null;
  channel_name: string | null;
  expires_at: string | null;
  can_act: boolean;
  used_at: string | null;
  used_result: string | null;
}

export interface ActionLinkResult {
  action: string;
  status: string;
  /** False when the action changed nothing. */
  changed: boolean;
  message: string;
  incident_id: string;
  session_id: string | null;
}
