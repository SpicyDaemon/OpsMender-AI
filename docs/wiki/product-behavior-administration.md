# Product behavior: signing in, people and administration

This is one of the three parts of the [Product behavior reference](product-behavior.md), which says how to read it. Everything here is written from the code.

## At a glance: accounts, roles and administration objects

This part covers how people get into OpsMender, what each role may do, and
what happens when an admin creates, changes or deletes the objects the rest
of the product runs on: people, API tokens, teams, services, rosters, model
configurations, MCP servers and skills, integrations, notification channels,
maintenance windows, reports, the Activity log, reliability checks,
postmortems and settings.

Words used here:

- **Workspace**: the one organization an instance runs. Every route that
  names a workspace other than the caller's own answers `404` with
  `Organization not found`.
- **Roles**: **Admin**, **Operator** and **Viewer**, one per person.
- **Sign-in**: a signed token the server hands out after a password, MFA,
  invite, OIDC or SAML sign-in. It is not an AI session.
- **API token**: a named bearer token that starts with `omk_` and acts as
  the person who created it.
- **Activity**: the audit log page (`GET /audit`).
- **Inbox**: the bell in the top bar (in-app notifications).

An account moves through these states:

```mermaid
flowchart LR
  Boot["Bootstrap admin<br/>empty database"] --> Active["Active"]
  Reg["Self-registration<br/>first user or development"] --> Active
  Inv["Invite pending<br/>72 hours"] -->|"accepted"| Active
  Inv -->|"revoked or expired"| Dead["Invite unusable"]
  SSO["First OIDC or SAML sign-in<br/>unknown email"] --> Active
  Create["Admin creates user"] --> Temp["Must change password"]
  Create -->|"no password change required"| Active
  Create -->|"created inactive"| Deact["Deactivated"]
  Active -->|"admin sets temporary password"| Temp
  Temp -->|"changes password or uses reset link"| Active
  Active -->|"admin deactivates"| Deact
  Deact -->|"admin reactivates"| Active
  Deact -->|"admin soft deletes"| Deleted["Deleted<br/>no restore"]
```

An admin who creates a user chooses whether a password change is required
and whether the account starts active; created inactive, it starts
Deactivated. A reset link used by someone who must change a temporary
password also clears that state.

## First start

### When the server starts

**Who can do it:** whoever starts the process. What runs depends on the
deployment: a single-process (monolith) server runs everything; in a
distributed deployment the `api` role runs the start-up writes below and the
`scheduler` role runs the background schedulers.

**What happens:**
1. Before anything else, a production start is refused (the process exits
   with the reason in the log) when `OPSMENDER_JWT_SECRET` is still a shipped
   placeholder, when the database URL is not `postgresql+asyncpg://`, when
   both bootstrap variables are set and `OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD`
   is one of a short list of well-known weak values (in any case), or when
   `OPSMENDER_TIER` is not 0, 1 or 2. It only warns when CORS
   allows every origin, when `OPSMENDER_PUBLIC_BASE_URL` is unset, or when the
   API docs are on. None of this applies when `OPSMENDER_ENVIRONMENT` is
   `development`, or when it is unset and the older
   `OPSMENDER_DEPLOYMENT_MODE` is `development`.
   `opsmender serve` on a SQLite database sets the environment to
   `development` for the process.
2. The saved log level from the Config page is applied.
3. **Bootstrap admin** (monolith or `api` role): only when the users table
   is empty.
   - With both `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL` and
     `OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD` set, it creates a workspace named
     `Main` with slug `main` (unless one exists) and an Admin whose username
     is the email's local part, lowercased, with each run of characters
     other than `a-z`, `0-9`, `_` and `-` replaced by one `-`, leading and
     trailing `-` removed (`admin` if nothing is left), cut to 150
     characters. The email is stored as given.
   - Unless both are set, a development environment gets the Admin `admin`
     with email `admin@localhost` and a known development password.
   - Otherwise nothing is created, and the first person to register becomes
     the Admin (see the next flow).
4. **Default model configuration** (monolith or `api` role): when the first
   workspace has no model configuration yet, one named `default-<provider>`
   is created from `OPSMENDER_MODEL_PROVIDER` and `OPSMENDER_MODEL_ID` and
   marked default. These default to `ollama` and `llama3.2` at
   `OLLAMA_BASE_URL` (default `http://localhost:11434`), so a fresh database
   gets that configuration even when nothing was set. This runs at every
   start, so it also happens after every configuration was deleted. An
   `openai_compatible` provider without `OPSMENDER_OPENAI_COMPATIBLE_BASE_URL`
   is skipped. With no workspace yet, it waits for the next start.
5. Saved model configurations whose key setting is not a variable name are
   named in the log (ids only).
6. Stored secrets written before encryption (older Slack notification
   channel credentials, MCP server tokens and environment values) are
   encrypted with this server's key. A failure is logged and does not stop the start.
7. In a monolith, the process first records itself as a running app
   process: a row with its own id, written with the database's clock. If
   that first write fails, the start fails. From then on it rewrites the
   row every 15 seconds, and every AI session it makes active carries its
   id. It then stops the AI sessions no live process runs: `active` or
   `awaiting_approval` sessions whose recorded process has no row, and
   `active` sessions with no process recorded (for example from a version
   before processes were recorded). A session whose process still has a
   row is left, however long ago that row was written. A stopped session's
   pending approvals expire and its incident gets a timeline note;
   the [AI sessions part](product-behavior-ai-sessions.md) has the details. A failure of this
   release is logged and does not stop the start. A distributed
   deployment's app processes record and release nothing; a Tier 1
   `opsmender run` still records its own process.
8. The schedulers start (monolith or `scheduler` role): the reliability
   check loop (unless `OPSMENDER_SLA_POLLER_ENABLED=false`), the uptime
   downsampler, the escalation scheduler, the Activity archive job, the
   retention job, the report scheduler and the AI session queue sweep,
   which runs every `OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS` (default 30).
   In a monolith each sweep first stops the AI sessions of another process
   that deleted its row. It also stops those of a process whose row the
   database's clock says was last written more than 90 seconds ago, but
   only while it may judge staleness: its own row has been written on time
   for the last 90 seconds, and its own last write is within 30 seconds of
   the database's time. While it may judge, it first deletes rows not
   written for a day. The sweep never stops this process's own sessions or
   a session with no process recorded. The same process opens the Socket
   Mode connections of Slack notification channels that use it. A distributed `worker` role instead subscribes to
   new-incident events to start AI sessions.
9. With `OPSMENDER_MCP_JSON_SYNC` on, the `mcp.json` file is applied to the
   database (see [the mcp.json mirror](#when-the-mcpjson-mirror-writes-or-reads-the-file)).
10. Skill files under `skills/` are imported (see
    [When skills are imported at startup](#when-skills-are-imported-at-startup)).

**What you should see:** on a production install with the bootstrap
variables, the log line `Bootstrap admin created (username=<name>,
email=<email>, org=<slug>)` and a working sign-in with that email or
username. On a later start nothing is created again.

**When it is refused or does nothing:** a refused production start exits
with `Startup refused:` and the first reason in the log. Bootstrap does
nothing once any user exists, even if the variables change. No `opsmender`
command creates an admin; only the evaluation scripts below add an Admin
named `admin` to a database that has users, and only when no account has
that username.

*In the code:* `backend/api/app.py` (`_lifespan`, `create_app`),
`backend/config_loader.py` (`production_problems`, `check_production_safety`),
`backend/people/bootstrap.py` (`bootstrap_admin`),
`backend/llm/bootstrap.py` (`bootstrap_model_config`,
`report_invalid_key_settings`),
`backend/services/app_processes.py` (`start_runner`, `ProcessHeartbeat`,
`stop_runner`, `HEARTBEAT_SECONDS`, `STALE_SECONDS`, `FORGET_SECONDS`),
`backend/services/session_orchestration.py` (`release_interrupted_sessions`,
`release_sessions_of_gone_processes`, `SessionQueueScheduler`),
`backend/db/migrations/versions/09b7b422d190_app_processes_and_session_runner.py`.

### When the server shuts down

**Who can do it:** whoever stops the process. This runs on an orderly
shutdown only; after a crash the process row stays until other processes
judge it stale (step 8 above).

**What happens:**
1. A distributed `worker` role stops listening for new-incident events.
2. Slack Socket Mode connections are closed.
3. The AI session tasks running in this process are cancelled, and the
   shutdown waits for them to end.
4. In a monolith, the heartbeat stops and the process row is deleted; a
   write in flight and the delete each get at most 5 seconds. Other
   processes at their next sweep, or the next start, then stop the
   sessions that still name this process, without waiting the 90 seconds.
   If the delete fails or takes longer than 5 seconds (logged as
   `app_process.delete_failed`), the row stays and those sessions are
   stopped as after a crash. A session the queue drain admits after the
   delete carries an id that has no row, so it is stopped the same way as
   the others.
5. The background tasks are cancelled, connector health writes get up to
   5 seconds to finish, the schedulers stop, and the database connections
   close.

*In the code:* `backend/api/app.py` (`_lifespan`),
`backend/services/app_processes.py` (`stop_runner`, `ProcessHeartbeat.stop`,
`STOP_WAIT_SECONDS`, `forget_runner`), `backend/integrations/tools.py`
(`settle_health_writes`).

### When someone registers without an invite

**Who can do it:** anyone, but only while self-registration is open: in a
development environment always, otherwise only while the database has no
users. `GET /auth/registration-open` answers `{"open": true|false}` so the
login page can hide the Register link.

**What happens:**
1. The email is lowercased. Without a username, one is made from the
   email's local part, with `-2`, `-3` and so on added until it is free.
2. A username or email that already exists answers `409` and counts as a
   failed attempt against the caller's address (see the sign-in limits).
3. The first user ever becomes an Admin whatever role was asked for; later
   registrations (development only) get the role in the request, `viewer`
   by default, and any of the three roles may be asked for.
4. A workspace `Main` (slug `main`) is created when none exists, and the
   account joins it.

**What you should see:** `201` with the new account. Registration does not
sign the person in; they sign in next.

**When it is refused or does nothing:**
- `403` `Self-registration is closed. Ask an admin to send you an invite from the People page.`
- `409` `Username '<name>' already taken`
- `409` `Email '<email>' already registered`
- `422` for a password under 8 characters or a username under 3.

*In the code:* `backend/api/routes/auth.py` (`register`,
`registration_open`, `_self_registration_open`).

### When someone loads the demo or development seed

Three scripts fill a database for evaluation; the CLI has no seed command.
`python -m backend.db.seed` creates the workspace `Main`, the Admin
`admin`, the Operator `operator` and the Viewer `viewer` with known
passwords, and sample model configurations and incidents; it inserts
without checking, so it is meant for an empty database.
`scripts/dev_server.py` (the README's development backend) creates the
workspace `Main` and the Admin `admin` on every start when missing.
`scripts/seed_demo.py` renames the first workspace to `Acme Corp` (slug
`acme`) and adds the Admin `admin` (with the bootstrap email and password
when those variables are set), the Operators `john` and `dmitri`, the Viewer
`sam` (each only when no account has that username), and sample teams,
services, incidents and configuration. None of the three runs in a normal
server start.

*In the code:* `scripts/dev_server.py` (`bootstrap`),
`scripts/seed_demo.py` (`main`), `backend/db/seed.py` (`seed`).

## Signing in with a password

### When someone signs in with a password

**Who can do it:** anyone with an account. `POST /auth/login` takes
`username` and `password`; the username field also accepts the email.

**What happens:**
1. The account is looked up by username; when not found and the text holds
   `@`, by email, then by the email lowercased.
2. The failed-attempt limits are checked first (next flow). A blocked caller
   gets `429` even with the right password.
3. An unknown account, a deleted account, an account with no password, or a
   wrong password all answer the same `401`, and count as one failure.
4. A deactivated account answers `403` only after the right password. This
   is not counted as a failure.
5. A local account with MFA turned on gets a five-minute MFA challenge
   instead of a sign-in: `{"mfa_required": true, "mfa_token": "..."}` and no
   access token.
6. Otherwise the server returns an access token, valid for
   `OPSMENDER_JWT_EXPIRE_MINUTES` (default 10080, seven days), with
   `mfa_enrollment_required: true` when the account is local, has no MFA,
   and the workspace requires MFA. A success clears that account's failure
   count from that address.

```mermaid
flowchart TD
  A["POST auth login"] --> L{"Address or account<br/>over the limit"}
  L -->|"yes"| R429["429 Too many failed attempts"]
  L -->|"no"| P{"Account found and<br/>password matches"}
  P -->|"no"| R401["401 and one failure counted"]
  P -->|"yes"| D{"Account active"}
  D -->|"no"| R403["403 Account is deactivated"]
  D -->|"yes"| M{"Local account<br/>with MFA on"}
  M -->|"yes"| CH["MFA challenge token<br/>five minutes"]
  M -->|"no"| TOK["Access token"]
  TOK --> E{"Workspace requires MFA<br/>and none set up"}
  E -->|"yes"| SETUP["Web app sends person<br/>to MFA setup"]
  E -->|"no"| IN["Signed in"]
```

**What you should see:** the web app stores the token in the browser and
opens the dashboard. With an MFA challenge it opens `/mfa-challenge`; with
`mfa_enrollment_required` it opens `/mfa-setup`; with a temporary password
it opens `/password-change-required`. The login page shows every refusal
except `429` as "Invalid email or password.", so a deactivated person
never sees the deactivation message there. No Activity entry is written
for a sign-in.

**When it is refused or does nothing:**
- `401` `Invalid username or password`
- `403` `Account is deactivated`
- `429` `Too many failed attempts. Try again in <n> minute(s).` with a
  `Retry-After` header in seconds.

*In the code:* `backend/api/routes/auth.py` (`login`),
`backend/api/auth.py` (`create_access_token`, `create_mfa_token`),
`frontend/context/auth.tsx` (`login`), `frontend/components/AuthGuard.tsx`.

### When failed attempts reach a limit

**Who can do it:** happens to any caller.

**What happens:**
1. Failures are counted in memory on each app process, in a sliding window
   of `OPSMENDER_SIGNIN_WINDOW_SECONDS` (default 900): per account from one
   address (`OPSMENDER_SIGNIN_MAX_FAILURES`, default 5) and per address
   across all accounts (`OPSMENDER_SIGNIN_MAX_ADDRESS_FAILURES`, default 100).
   `0` turns a limit off.
2. The per-account limit applies to password sign-in (the account found,
   or the text typed when none was found) and to the MFA challenge (the
   account the challenge names). The other guarded routes count per address
   only.
3. What counts as a failure: a `401` from sign-in and from the MFA
   challenge; a `409` from registration; a `400` from a password reset link
   and from an invite accept; a `400`, `401` or `403` from the OIDC callback
   and the SAML assertion endpoint.
4. The failure that reaches a limit writes one `sign_in_lockout` Activity
   entry in the first workspace, with the endpoint (`login`, `register`,
   `mfa_verify`, `password_reset`, `invite_accept`, `oidc_callback` or
   `saml_acs`), the scope (`account` or `address`), the address and the
   account tried, never a password.
5. While a limit holds, the guarded route answers `429` before any
   credential is checked.

**What you should see:** `429` with the wait in minutes; one
`sign_in_lockout` entry in Activity per limit reached. A restart clears all
counts; each replica counts on its own. The address is the client address
the server sees, so behind a reverse proxy `FORWARDED_ALLOW_IPS` must name
the proxy.

*In the code:* `backend/auth/signin_throttle.py` (`SignInThrottle`,
`sign_in_attempt`, `_audit_lockout`), `backend/api/app.py` (`create_app`).

### When someone answers the MFA challenge

**Who can do it:** the person holding a challenge token from sign-in.
`POST /auth/mfa/verify` with `mfa_token` and exactly one of `totp_code` (6
to 8 characters) or `recovery_code`.

**What happens:**
1. The challenge token must be a valid, unexpired MFA token.
2. The account must still be active, not deleted, with MFA on, and the
   challenge must not predate the account's last password change.
3. An authenticator code is accepted for the previous, current or next
   30-second step, and the same step cannot be used twice in a row. A
   recovery code is used up on success.
4. A success returns an access token.

**When it is refused or does nothing:**
- `401` `Invalid or expired MFA challenge.`
- `401` `Invalid authenticator or recovery code.` (also when both or
  neither code is sent)
- `503` `Your authenticator secret cannot be read with this server's secret key, so authenticator codes cannot be checked. Use a recovery code, or contact an administrator.`
  (not counted as a failure)
- `429` from the limits above.

*In the code:* `backend/api/routes/mfa.py` (`verify_mfa`, `_verify_factor`),
`backend/auth/mfa.py` (`matching_totp_counter`, `find_recovery_code`).

### When someone sets up, confirms or turns off MFA

**Who can do it:** any signed-in person, through their own web sign-in (API
tokens are refused with `401`). Setting up and confirming need a local
account; turning MFA off and reading the status do not.

**What happens:**
1. **Set up** (`POST /auth/mfa/setup`): a new secret is stored encrypted as a
   pending setup, and the response carries the secret, an `otpauth://` URL
   and a QR image. Starting again replaces a pending setup.
2. **Confirm** (`POST /auth/mfa/confirm` with a current code): MFA turns on
   and eight recovery codes are returned once, each two groups of four
   characters joined by a hyphen. Only their hashes are stored.
3. **Turn off** (`DELETE /auth/mfa` with an authenticator or recovery code):
   the MFA row and its recovery codes are deleted.
4. **Status** (`GET /auth/mfa/status`): whether MFA is on, whether the
   workspace requires it for this account, and how many recovery codes are
   left.

**What you should see:** setting up, confirming and turning off each write
a generic `admin_change` entry for `mfa`, with no secret or code in it.

**When it is refused or does nothing:**
- Set up: `400` `MFA enrollment is available for local accounts only.`;
  `409` `MFA is already enabled.`
- Confirm: `409` `Start MFA setup before confirming.`; `409` `The pending MFA setup cannot be read with this server's secret key. Start MFA setup again.`;
  `400` `Invalid authenticator code.`
- Turn off: `404` `MFA is not enabled.`; `400` `Invalid authenticator or recovery code.`;
  `503` with the unreadable secret message above when an authenticator code
  is sent and the stored secret cannot be opened.

*In the code:* `backend/api/routes/mfa.py` (`setup_mfa`, `confirm_mfa`,
`disable_mfa`, `mfa_status`, `_local_accounts_only`).

### When an admin requires MFA for the workspace

**Who can do it:** Admin. `PATCH /admin/org/settings` with `mfa_required`.

**What happens:** the flag is saved on the workspace. From then on, a
password sign-in of a local account without MFA returns
`mfa_enrollment_required: true` along with a normal access token, and
`GET /auth/me` reports the same. The web app keeps such a person on
`/mfa-setup` until they set MFA up. OIDC and SAML accounts are never asked.
The server itself does not refuse other requests from such a sign-in.

**What you should see:** an `admin_change` entry for the workspace when the
setting changes.

**When it is refused or does nothing:** `403` for a non-admin; `404`
`Organization not found.`

*In the code:* `backend/api/routes/mfa.py` (`update_org_mfa_settings`),
`backend/api/routes/auth.py` (`login`, `me`),
`frontend/components/AuthGuard.tsx`.

### When an admin resets someone's MFA

**Who can do it:** an Admin signed in through the web, never with an API
token, for another person in the workspace.
`POST /auth/users/{id}/reset-mfa`.

**What happens:**
1. The person's MFA row is deleted: the stored secret, readable or not, and
   every recovery code.
2. One `mfa_reset` Activity entry records the admin's and the person's ids,
   whether MFA was on, whether the secret could be read and how many
   recovery codes were removed.
3. The person gets an Inbox notice in the Account category, "Your MFA was
   reset", naming the admin and the time in UTC.
4. Their sign-ins and API tokens are left as they are.

**When it is refused or does nothing:**
- `403` `An MFA reset needs a signed-in admin, not an API token.`
- `404` `User not found` (another workspace, or a deleted account)
- `400` `You can't reset your own MFA. Change it under Profile & Settings, or ask another admin.`
- `409` `<username> has not set up MFA, so there is nothing to reset.` (only
  when there is no MFA row at all; an unconfirmed setup is reset too, and
  the entry records `mfa_enabled: false`)

*In the code:* `backend/api/routes/auth.py` (`reset_user_mfa`).

### When someone must change a temporary password

**Who can do it:** happens to a person an admin created with **Require
password change** on, or gave a temporary password.

**What happens:** every request from that person, by sign-in or by an API
token they made, is refused except `GET /auth/me`, `POST /auth/me/password`
and the `/auth/mfa` routes. Live streams close. Once they change the
password the flag clears.

**What you should see:** `403` with
`{"detail": "Change your temporary password before using OpsMender.", "code": "password_change_required"}`.
A dashboard tab that gets it opens `/password-change-required`.

*In the code:* `backend/api/auth.py` (`PasswordChangeRequired`,
`_refuse_until_password_changed`), `backend/api/app.py` (`create_app`),
`frontend/lib/api.ts` (`request`).

### When someone changes their own password

**Who can do it:** any signed-in person, through their web sign-in.
`POST /auth/me/password` with `current_password` and `new_password` (8
characters or more).

**What happens:**
1. The current password must match.
2. The new password is stored, the temporary-password flag is cleared, and
   the change time is recorded. Every sign-in issued before that second
   stops working, on the API and on the live streams.
3. Every API token the person created is revoked, each with an
   `api_token_change` Activity entry whose reason is `password_changed`.
4. The response carries a fresh access token, so the person stays signed in.

**What you should see:** an `admin_change` entry for the account beside the
token revocation entries.

**When it is refused or does nothing:** `400` `Current password is incorrect.`;
`422` for a short new password. An account created by OIDC or SAML starts
with a random password nobody knows, so this route works for it only after
an admin's reset link or temporary password.

*In the code:* `backend/api/routes/auth.py` (`change_my_password`,
`_set_password`), `backend/api/auth.py` (`issued_before_password_change`).

### When someone edits their own profile or picture

**Who can do it:** any signed-in person, through their own web sign-in (API
tokens are refused with `401`).

**What happens:**
1. `PATCH /auth/me` changes their own username (3 to 150 characters),
   email (lowercased), first and last name, avatar color and phone. No
   password is asked for. Only the fields sent change; a phone sent empty
   is cleared, and a phone is stored as digits with an optional leading
   `+` after spaces, hyphens, dots and parentheses are dropped.
2. `POST /auth/me/avatar` takes a `.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`,
   `.ico`, `.tif` or `.tiff` file up to 5 MB and shrinks it to fit within
   200 by 200 pixels: an animated GIF stays an animated GIF, anything else
   is stored as a PNG. `DELETE /auth/me/avatar` removes it.
3. A changed email also changes which account an OIDC or SAML sign-in finds,
   since those sign-ins look the account up by email.

**What you should see:** the updated profile, and an `admin_change` entry
for the account when a value changes.

**When it is refused or does nothing:**
- `409` `Username '<name>' is taken.` (any other account, a deleted one
  included)
- `409` `Email '<email>' is already in use.` (another account that is not
  deleted)
- `422` for a phone that is not 6 to 20 digits with an optional leading `+`
- `400` with the reason for a picture: empty, larger than the 5 MB limit,
  an unsupported file type or image format, or not a valid image

*In the code:* `backend/api/routes/auth.py` (`update_me`,
`upload_my_avatar`, `delete_my_avatar`), `backend/api/schemas.py`
(`MeUpdateRequest`, `_normalize_optional_phone`), `backend/auth/avatar.py`
(`process_avatar`).

### When someone signs out, and what else ends a sign-in

- The access token is a signed JWT carrying the account id and role. The
  browser keeps it in local storage under `opsmender_token` and sends it as
  `Authorization: Bearer`. No cookie is used.
- Each request reloads the account, so a role change applies on the next
  request and the role inside the token is not what is checked.
- **Sign-out** happens in the browser only: it forgets the token and opens
  `/login`. The server has no sign-out route, so a copied token keeps
  working until it expires or something below ends it.
- A sign-in stops working (`401` `Invalid or expired token`) when it
  expires, when the account is deactivated or deleted, when its password
  changes (own change, temporary password or reset link), or when
  `OPSMENDER_JWT_SECRET` changes. A request without a token answers `401`
  `Not authenticated`.
- The two live streams, an AI session's stream and the notification
  stream, check the sign-in when they open: without a token, with one that
  no longer works, or for someone who must change a temporary password,
  they close with `1008`; an API token closes them with `4401`. An open
  stream rechecks the account every 15 seconds and closes with `4401` when
  it no longer signs in or must change a temporary password.
- The web app treats any `401` as signed out: it forgets the token and opens
  `/login`.

*In the code:* `backend/api/auth.py` (`get_current_user`,
`user_for_session_token`), `backend/api/routes/ws.py` (`_relay`,
`_session_user`), `frontend/lib/api.ts` (`getToken`, `clearToken`,
`request`), `frontend/context/auth.tsx` (`logout`).

## Signing in through OIDC and SAML

### When the login page asks which sign-in method applies

**Who can do it:** anyone. `POST /auth/sso-hint` with an email.

**What happens:** the email's domain is matched first against the
workspace's registered custom domains, then against the allowed email
domains of an active OIDC configuration, then of an active SAML one. A match
with active OIDC answers `oidc` with the label `Continue with <workspace>
SSO`; otherwise active SAML answers `saml` with `Continue with <workspace>
SAML`; otherwise `local` with `Password`. `GET /tenant/resolve` (public)
returns the workspace name, branding, and whether OIDC and SAML are active
with their login paths.

*In the code:* `backend/api/routes/auth.py` (`sso_hint`),
`backend/api/routes/organizations.py` (`resolve_tenant`).

### When an admin configures OIDC or SAML

**Who can do it:** Admin. The OIDC and SAML forms are in the Organization
section of the Config page whatever `OPSMENDER_ADVANCED_AUTH_ENABLED` says;
that setting, or a saved provider, only adds the Auth method column to
People. The routes work either way.

**What happens:**
- **OIDC** (`PUT /organizations/{id}/sso`): discovery URL, client id, client
  secret, scopes (`openid email profile` unless changed), email and name
  claims, default role, allowed email domains (comma-separated) and an on
  or off state. The client secret is required the first time and kept when
  left out later; it is stored encrypted and never returned
  (`has_client_secret`, `client_secret_unreadable`).
- **SAML** (`PUT /organizations/{id}/saml`): exactly one of an identity
  provider metadata URL or metadata XML, the email and name attributes,
  default role, allowed email domains, whether signed assertions and a
  signed response are required, and an on or off state.
- **Default role**: the API uses `viewer` when a request leaves it out. The
  Settings form starts at Operator and always sends its choice, and
  `GET .../sso` and `GET .../saml` report `operator` for a provider not yet
  saved, so a provider saved from the form without touching the field
  gives new accounts the Operator role.
- **Delete** (`DELETE .../sso` or `.../saml`) removes the configuration;
  accounts already linked keep their auth method.
- **What the Settings form does**: it allows one method at a time. Saving
  OIDC deletes any SAML configuration and saving SAML deletes any OIDC
  configuration. It always saves with the provider on. Choosing Disabled
  asks "Disable single sign-on? Members will sign in with email +
  password." and then deletes both configurations, a stored client secret
  included; it does not turn them off.
- Each save that changes a stored value, and each delete, writes an
  `admin_change` Activity entry, without the secret.

**When it is refused or does nothing:**
- `400` `client_secret is required when creating a new SSO config.`
- `400` when a save turns OIDC on while keeping a stored client secret this
  server's key cannot open.
- `400` `Provide exactly one of idp_metadata_url or idp_metadata_xml.`
- `404` `No SSO config for this organization`, `No SAML config for this organization` (delete)

*In the code:* `backend/api/routes/organizations.py`
(`upsert_organization_sso`, `upsert_organization_saml`,
`delete_organization_sso`, `delete_organization_saml`, `_sso_to_response`,
`check_kept_secret`, `get_organization_sso`, `get_organization_saml`),
`frontend/components/OrganizationSettingsSection.tsx` (`saveOidc`,
`saveSaml`, `disableSso`), `frontend/app/dashboard/people/page.tsx`.

### When someone signs in through OIDC

**Who can do it:** anyone the identity provider signs in, when the
workspace has an active OIDC configuration.

**What happens:**
1. `GET /auth/sso/{slug}/login` redirects to the provider with a state
   value signed by the server, valid for five minutes.
2. The provider returns to `GET /auth/sso/{slug}/callback`. Failed callbacks
   count against the caller's address.
3. The state and code are checked, the code is exchanged, and the email is
   read from the configured claim, else `email`, and lowercased.
4. When the configuration lists allowed email domains, the email must end in
   one of them.
5. The account is found by email:
   - **Deactivated**: refused before anything changes.
   - **None**: a new account is created with auth method `oidc:<slug>`, the
     configuration's default role, a random password, and a username from
     the email's local part (with `2`, `3` and so on added until free).
   - **Local (or any method that is not OIDC or SAML)**: linked, see below.
   - **Already OIDC or SAML**: its auth method is set to `oidc:<slug>` if it
     differs; no entry is written.
6. An account that is not a member of the workspace is added with the
   default role, and an account with no primary workspace gets this one.
   An existing account keeps its own role.
7. The browser is redirected to `/login#sso_token=<token>`; the token rides
   in the fragment so it does not reach server logs, and the web app stores
   it.

**Linking an existing account:** an account with MFA turned on is never
linked; the sign-in is refused and nothing changes. Otherwise a pending MFA
setup is removed, the auth method becomes `oidc:<slug>`, one
`sso_account_linked` Activity entry records the earlier and new auth method,
and the person gets an Inbox notice (Account category), "Your account was
linked to single sign-on". The account keeps its role and its password.

```mermaid
flowchart TD
  A["Provider returns to callback"] --> S{"State and code valid"}
  S -->|"no"| R400["400 and one failure counted"]
  S -->|"yes"| D{"Email domain allowed"}
  D -->|"no"| R403D["403 Email domain not allowed"]
  D -->|"yes"| F{"Account with this email"}
  F -->|"none"| NEW["Create account<br/>default role"]
  F -->|"deactivated"| R403A["403 account deactivated"]
  F -->|"already OIDC or SAML"| SAME["Sign in as before"]
  F -->|"local"| M{"MFA on"}
  M -->|"yes"| R403M["403 protected by MFA"]
  M -->|"no"| LINK["Link account<br/>Activity entry and Inbox notice"]
  NEW --> OK["Redirect to login<br/>with token in fragment"]
  SAME --> OK
  LINK --> OK
```

**What you should see:** the dashboard opens signed in. A refusal is shown
by the browser as the API's JSON error on the callback URL.

**When it is refused or does nothing:**
- `404` `Organization not found` (unknown slug)
- `400` `SSO is not enabled for this organization.`
- `503` `Single sign-on is not available. Contact an administrator.` (the
  stored client secret cannot be opened with this server's key; not counted)
- `502` `OIDC discovery failed: <reason>` (login only)
- `400` `Missing code or state`, `Invalid state: <reason>`,
  `State not for SSO`, `State org mismatch`, `SSO failed: <reason>`,
  `IdP did not return an email claim.`
- `403` `Email domain not allowed for this organization.`
- `403` `This account is deactivated. Ask an admin to reactivate it.`
- `403` `This account is protected by MFA, so single sign-on can't link it. Sign in with your password and turn MFA off under Profile & Settings, or ask an admin to reset your MFA from People, then use single sign-on again.`
- `429` once the address limit is reached.

*In the code:* `backend/api/routes/sso.py` (`sso_login`, `sso_callback`,
`_sso_callback`, `link_existing_account`, `is_sso_source`).

### When someone signs in through SAML

**Who can do it:** as for OIDC, with an active SAML configuration and the
server's SAML key pair set (`OPSMENDER_SAML_SP_CERT` and
`OPSMENDER_SAML_SP_KEY`).

**What happens:** `GET /auth/saml/{slug}/login` redirects to the identity
provider; the provider posts to `POST /auth/saml/{slug}/acs`. The response
is validated, then the assertion must not have expired and must not have
been used before (its id is remembered until it expires, across all app
processes). The email comes from the configured attribute, else `email`,
`Email` or `mail`. From there it is the OIDC flow with `saml:<slug>` as the
auth method: the same domain check, deactivated refusal, new account, link
rules, membership and redirect to `/login#sso_token=<token>`.
`GET /auth/saml/{slug}/metadata` serves the service provider metadata for
the identity provider's admin. It needs the key pair (`503` without it)
and an active SAML configuration (`400` until SAML is saved on), and it
fetches the identity provider's metadata first (`502` when that fails), so
the metadata cannot be handed to the identity provider before SAML is
turned on.

**When it is refused or does nothing:**
- `503` `SAML SP keypair is not configured. Set OPSMENDER_SAML_SP_CERT and OPSMENDER_SAML_SP_KEY in the environment.`
- `404` `Organization not found`; `400` `SAML SSO is not enabled for this organization.`
- `502` with the metadata error text
- `400` with the validation error text; `400` `SAML assertion has expired`;
  `400` `SAML assertion was already used`;
  `400` `IdP response did not include an email attribute.`
- The same three `403` answers as OIDC, and `429` from the address limit.

*In the code:* `backend/api/routes/saml.py` (`saml_login`, `saml_acs`,
`_saml_acs`, `saml_metadata`, `_sp_keypair_or_503`).

### When an SSO sign-in ends: what it leaves behind

| Case | Account change | Activity | Inbox |
|---|---|---|---|
| Unknown email | New account, provider's default role, auth method `oidc:<slug>` or `saml:<slug>` | none | none |
| Local account, no MFA | Auth method set to the provider's; role and password kept | `sso_account_linked` | "Your account was linked to single sign-on" (unless Account is muted) |
| Local account with MFA | Refused, nothing changes | none (a failure is counted) | none |
| Already OIDC or SAML | Auth method set to the provider it came through | none | none |
| Not a workspace member | Added with the provider's default role | none | none |

Password sign-in is not closed for any of these accounts: a linked account
keeps its old password, and an admin's reset link or temporary password
works for an SSO account too. See also the
[Advanced Auth Guide](advanced-auth-guide.md).

## People

### When a request is checked against the three roles

A request acts with the person's role. A request made with an API token acts
with the lower of the token's role and its creator's current role. Every row
below needs a sign-in or a token; the last row lists the routes that need
neither. The table is built from each route's role check; "conditions"
points to further rules inside the route.

| Area | Action | Admin | Operator | Viewer |
|---|---|---|---|---|
| Own account | Read and edit own profile, picture, own password, MFA, Inbox and its preferences, own notification routing | yes, web sign-in only | yes, web sign-in only | yes, web sign-in only |
| People | List people, open a person | yes | yes | no |
| People | Create a user, change role or active state, roster impact, delete checks, soft delete, reset link, temporary password, MFA reset | yes | no | no |
| Invites | Create, resend, list, revoke | yes | no | no |
| API tokens | List, create, revoke | all tokens, any role | list and revoke their own Operator or Viewer tokens; create Operator tokens only, and only while signed in | no |
| Workspace | Read the workspace's name and branding | yes | yes | yes |
| Workspace | Rename, notification settings, SMTP, custom domains, OIDC, SAML, require MFA | yes | no | no |
| Incidents | List, open, paging panel, chain, merged list, integration links, read postmortem | yes | yes | yes |
| Incidents | Create, fire a test incident, delete, merged-into lookup | yes | no | no |
| Incidents | Edit, timeline, comments, assign, take, release, acknowledge, reassign and its options, responders, accept or decline a responder request, bulk actions, combine | yes | yes, with conditions | no |
| Incidents | Delete a comment | yes | author only | no |
| Postmortems | Draft | yes | yes | no |
| Postmortems | Write, save memory candidates | yes | with conditions | no |
| AI sessions | Start, list, open, messages, stop, override, switch model, cancel a queued one, an incident's session list, the orchestration overview | yes | yes, with conditions | no |
| AI sessions | Start without an incident, purge the queue, reprioritize, force start, roll back | yes | no | no |
| AI sessions | Memories a session used; live stream | yes (stream with web sign-in) | yes (stream with web sign-in) | yes (stream with web sign-in, tool results hidden) |
| Approvals | List | yes | yes | yes |
| Approvals | Approve, reject, redirect, extend | yes | yes, with conditions | no |
| Models | List provider models with the server's settings, list configurations, first-run status | yes | yes | yes (base URLs without credentials) |
| Models | Send connection settings to model discovery | yes | no | no |
| Models | Test a configuration | yes | yes | no |
| Models | Create, edit, delete, set default, enable or disable | yes | no | no |
| MCP servers | List and status | yes, with launch details | names, state and variable names | names, state and variable names |
| MCP servers | Create, edit, delete, test, connect OAuth | yes | no | no |
| Skills | List, open, download | yes | yes | yes |
| Skills | Create, edit, delete, clone, import, discover tools, generate, AI suggest, validate, template | yes | no | no |
| Integrations | Every route, listing included | yes | no | no |
| Notification channels | List routing channels | yes | yes | yes |
| Notification channels | Everything else, user links included | yes | no | no |
| Voice and SMS | Read, save, test | yes | no | no |
| Voice and SMS | Channel availability | yes | yes | yes |
| Teams, services, rosters | List and read, members, overrides, on-call lookups | yes | yes | yes |
| Teams, services, rosters | Create, edit, delete, members, reorder, rotate intake URL, link chains | yes | no | no |
| Rosters | Create or delete an override | yes | yes | no |
| Escalation chains, priority rules | List and read | yes | yes | yes |
| Escalation chains, priority rules | Create, edit, delete, steps | yes | no | no |
| On-call calendars | Team calendar | yes | yes | yes |
| On-call calendars | Escalation chain calendar | yes | yes | no |
| Alert intake | Intake tokens | yes | no | no |
| Alert intake | List intake providers | yes | yes | yes |
| Memories | List and open | all | Global and their teams' services only | all |
| Memories | Create, edit, delete, bulk delete | yes | their teams' services only | no |
| Maintenance windows | List | yes | yes | yes |
| Maintenance windows | Create, edit, end, delete | yes | with conditions | no |
| Maintenance windows | Approve, reject | yes | no | no |
| Reliability | Targets, uptime, response time, summary, SLOs, SLO status, recommendations | yes | yes | yes (probe URLs without credentials) |
| Reliability | Target incidents | yes | yes | yes |
| Reliability | Probe now | yes | yes | no |
| Reliability | Create, edit, delete targets and SLOs | yes | no | no |
| Reports and analytics | Export incident report, analytics | yes | yes | no |
| Reports and analytics | Report schedules | yes | no | no |
| Activity | Read | yes | yes | yes (results hidden) |
| Activity | Export CSV | yes | yes | no |
| Config | Read settings | yes | yes (MCP launch details hidden) | no |
| Config | Setup checklist | yes | yes | yes |
| Config | Save settings, set default model by `PUT /config/model`, workflow settings | yes | no | no |
| Retention | Read | yes | yes | no |
| Retention | Change, run now | yes | no | no |
| Action links | Preview | yes | yes | yes |
| Action links | Confirm an action | yes | yes | no |
| No sign-in needed | Sign-in, MFA challenge, registration and its open check, sign-in method hint, invite view and accept, reset link, OIDC and SAML routes, MCP and chat connector OAuth callbacks, `GET /tenant/resolve`, health checks, alert intake, chat platform webhooks, voice acknowledgement, ticket sync webhooks | anyone | anyone | anyone |

A role check that fails answers `403` with
`Role '<role>' not in allowed roles: ('admin', 'operator')` (the tuple lists
the roles the route allows). The conditions on incidents, AI sessions and
approvals are described in the [alerts, incidents and paging part](product-behavior-incidents.md) and the [AI sessions part](product-behavior-ai-sessions.md);
for approvals from an incident's AI session, an Operator answers only as
the incident's owner or as an operator of the team handling it (any
operator when it has no team), and anyone else gets `403`
`Only the incident's owner, an operator of the team handling it or an admin can answer this approval.`

*In the code:* `backend/api/auth.py` (`require_role`, `get_current_user`,
`reject_api_tokens`), `backend/auth/roles.py` (`request_role`,
`lower_role`), the `require_role(...)` dependencies in each module under
`backend/api/routes/`.

### When an admin invites someone

**Who can do it:** Admin.
`POST /organizations/{org_id}/invites` with `email`, `role` and optional
first and last name.

**What happens:**
1. The email is lowercased. An email that belongs to a member of the
   workspace (deactivated included, deleted not) is refused.
2. An invite is stored with only a hash of its token; it expires after 72
   hours.
3. The response carries the invite and its one-time URL,
   `<base>/invite?token=<token>`. The base is `OPSMENDER_PUBLIC_BASE_URL`,
   else the request's forwarded or own scheme and host.
4. When the workspace's SMTP settings (or the `OPSMENDER_SMTP_*` variables)
   are set, the URL is emailed with the subject
   `You're invited to <workspace> on OpsMender`. A failed email does not undo
   the invite.

Invite states are derived when read: `revoked`, else `accepted`, else
`expired` once past its expiry, else `pending`.

- **Resend** (`POST .../invites/{id}/resend`): only a pending invite; it is
  revoked and a new invite with the same email, role and names is created
  with a fresh token and 72 hours, and emailed again.
- **Revoke** (`POST .../invites/{id}/revoke`): marks it revoked. Revoking an
  already revoked invite returns it unchanged.

**What you should see:** the URL shown once, and `email_sent` with
`email_error` saying whether the email went out (the web app says the email
was also sent, that delivery failed with the error, or that SMTP is not
configured). Creating and revoking each write an `admin_change` entry;
resending writes two (the old invite revoked, the new one created);
revoking an invite already revoked writes none.

**When it is refused or does nothing:**
- `409` `<email> is already a member of this organization.`
- Resend: `404` `Invite not found`; `409` `Only pending invites can be resent.`
- Revoke: `404` `Invite not found`; `409` `Invite has already been accepted.`
- `404` `Organization not found` for another workspace.

*In the code:* `backend/api/routes/invites.py` (`create_invite`,
`resend_invite`, `revoke_invite`, `list_invites`, `_derive_status`,
`_send_invite_email`).

### When someone accepts an invite

**Who can do it:** anyone holding the URL.
`GET /invites/{token}` shows the email, role, workspace name and expiry;
`POST /invites/{token}/accept` takes a username (3 to 150 characters), a
password (8 or more) and optional names.

**What happens:**
1. The token must match an invite that is not accepted, revoked or expired.
   A bad token counts as a failed attempt against the address.
2. The username must be free, and no account other than a deleted one may
   have the invite's email.
3. A local account is created with the invite's email and role, joined to
   the workspace, and the invite is marked accepted.
4. The response is an access token: the person is signed in.

**When it is refused or does nothing:**
- `400` `Invite is invalid or no longer active.` (from `GET /invites/{token}`
  too, where it is not counted as a failed attempt)
- `409` `Username '<name>' is taken.`
- `409` `A user with this email already exists. Ask the admin to add you to the org directly.`

*In the code:* `backend/api/routes/invites.py` (`get_invite`,
`accept_invite`, `_consumable`).

### When an admin creates a user directly

**Who can do it:** Admin. `POST /auth/users` with username, email, role, a
password of 8 or more characters, optional names, `is_active` (default on)
and `require_password_change` (default on).

**What happens:** a local account is created in the admin's workspace with
that password and role. With `require_password_change` on, the person must
change it before doing anything else. With `is_active` off, the account
starts deactivated. Nothing is emailed.

**What you should see:** the new person in People, and `admin_change`
entries for the account and its membership.

**When it is refused or does nothing:** `409` `Username '<name>' is taken.`;
`409` `A user with email '<email>' already exists.`

*In the code:* `backend/api/routes/auth.py` (`create_user`).

### When an admin changes someone's role or deactivates them

**Who can do it:** Admin, for anyone in the workspace. On their own account
an admin may change only the name fields (sending their current role is
accepted); changing their own role or deactivating themselves is refused.
`PATCH /auth/users/{id}` with any of `role`, `is_active`, `first_name`,
`last_name`.

**What happens:**
1. The fields sent are saved.
2. A role change sends the person an Inbox notice titled
   `Your role is now “<role>”` with "An administrator updated your access
   level." The new role applies on their next request; API tokens they made
   drop to it too.
3. **Deactivation** or a change **to Viewer** takes the person off every
   roster (their places stay in the rotation, so the others keep their
   shifts) and stops their running notification steps at once. Promoting
   them later or reactivating them does not put them back on rosters.
   `GET /auth/users/{id}/roster-impact` lists the rosters they would leave
   and, where they hold the current shift, who takes it.
4. A deactivated person's sign-ins and API tokens stop working at once
   (`401`). The tokens are not revoked: reactivation makes them work again.

**What you should see:** the updated person, an `admin_change` Activity
entry when a value changes, and the Inbox notice for a role change. Deactivation sends no notice.

**When it is refused or does nothing:**
- `400` `You can't change your own role or deactivate your own account. Ask another admin.`
  (also through the admin's own API tokens)
- `400` `Provide at least one of: role, is_active, first_name, last_name`
- `404` `User not found`

*In the code:* `backend/api/routes/auth.py` (`update_user`,
`get_roster_impact`), `backend/db/repos.py` (`RosterRepo.remove_user_everywhere`),
`backend/paging/notification_escalation.py` (`stop_for_user`).

### When an admin sends a password reset link

**Who can do it:** Admin. `POST /auth/users/{id}/reset-password`.

**What happens:**
1. A reset token valid for 24 hours is stored as a hash. Earlier unused
   links for the same person stay valid until they expire or are used.
2. The response carries `<base>/password-reset?token=<token>` once, with its
   expiry.
3. When SMTP is set, the link is emailed with the subject
   `OpsMender password reset`. `email_sent` and `email_error` say how it went.
4. Nothing changes for the person until the link is used: their password,
   sign-ins, tokens and MFA stay as they are. The request writes one
   `admin_change` entry.

The link works for any account, OIDC and SAML ones included, and gives that
account a working password.

**When it is refused or does nothing:** `404` `User not found`.

*In the code:* `backend/api/routes/auth.py` (`mint_password_reset`,
`_resolve_public_base_url`), `backend/people/tokens.py` (`mint`).

### When someone uses a password reset link

**Who can do it:** anyone holding the link. `POST /auth/password-reset/{token}`
with a new password of 8 or more characters.

**What happens:** the password is set, the temporary-password flag is
cleared, earlier sign-ins stop working, every API token the person created
is revoked (reason `password_reset`), and the link is marked used.

**What you should see:** `204`. The person then signs in with the new
password; MFA, when on, is still asked.

**When it is refused or does nothing:**
- `400` `Invalid or expired token.` (unknown, used or expired; counts as a
  failed attempt against the address)
- `400` `Account is unavailable.` (deactivated or deleted)

*In the code:* `backend/api/routes/auth.py` (`consume_password_reset`,
`_set_password`).

### When an admin sets a temporary password

**Who can do it:** Admin. `POST /auth/users/{id}/set-temporary-password`.

**What happens:** a random 12-character password is set and returned once
for the admin to pass on; the person must change it before doing anything
else; their earlier sign-ins stop working and every API token they created is
revoked (reason `temporary_password`). Nothing is emailed. The route does not
refuse the admin's own account. An `admin_change` entry records the account
change beside the token revocation entries.

**When it is refused or does nothing:** `404` `User not found`.

*In the code:* `backend/api/routes/auth.py` (`set_temporary_password`,
`_set_password`).

### When an admin deletes someone

**Who can do it:** Admin, for another person who is already deactivated and
on no roster. `GET /auth/users/{id}/delete-preconditions` answers
`is_active`, `roster_memberships` and `can_delete`.
`POST /auth/users/{id}/soft-delete` deletes.

**What happens:** the account row stays, so past incidents and Activity
still show the username. It is marked deleted and inactive, its email is
replaced with `deleted-<id>@deleted.opsmender.local` (so the address can be
invited again), and its password is emptied. The username stays taken.
Deleted people leave the People list; opening one still works
(`GET /auth/users/{id}` returns deleted accounts). There is no route that
restores a deleted account. The delete writes an `admin_change` entry.

**When it is refused or does nothing:**
- `400` `Cannot delete your own account.`
- `409` `Deactivate the user first (set is_active=false).`
- `409` `Remove the user from <n> roster(s) before deletion.` (singular for one)
- `404` `User not found` (also for an account already deleted)

*In the code:* `backend/api/routes/auth.py` (`soft_delete_user`,
`get_delete_preconditions`), `backend/db/repos.py` (`UserRepo.soft_delete`).

### When a change would leave no admin

There is no count of admins. The only rule is that nobody changes their own
role, deactivates themselves or deletes themselves, through the web or their
own API tokens. A single request therefore never removes the admin making
it. Nothing counts or locks admins, so two admins who demote or deactivate
each other at the same moment could both succeed and leave no active
admin. An admin who loses every way in (password, MFA and recovery codes,
with no other admin and no admin API token) has no way back through the
app: the bootstrap variables act only on an empty users table, and the CLI
has no user or MFA command. Only the evaluation scripts in
[the demo and development seed flow](#when-someone-loads-the-demo-or-development-seed)
add an Admin named `admin`, and only when no account has that username.

*In the code:* `backend/api/routes/auth.py` (`update_user`,
`soft_delete_user`, `reset_user_mfa`), `backend/people/bootstrap.py`
(`bootstrap_admin`).

## API tokens

### When someone creates an API token

**Who can do it:** Admins create Admin, Operator or Viewer tokens, signed in
or with an Admin token. Operators create Operator tokens only, and only
while signed in through the web. `POST /api/v1/api-tokens` with `name` (1 to
150 characters) and `role`.

**What happens:** the secret `omk_<random>` is returned once; only its SHA-256
hash and its first 12 characters are stored. One `api_token_change` Activity
entry (`api_token_create`) records the actor (`api-token:<name>` when a token
made the request), the token's id, name, role and prefix; an `admin_change`
entry for the token row is written beside it. Names are unique in
the workspace, revoked tokens included. Tokens have no expiry.

**When it is refused or does nothing:**
- `401` `API tokens are not accepted for this endpoint` (a token acting as
  an Operator, an admin's Operator token included)
- `422` `Operators can create only Operator tokens.`
- `422` `Token name cannot be blank`
- `409` `A token named "<name>" already exists in this workspace, possibly someone else's or a revoked one. Choose another name.`

*In the code:* `backend/api/routes/api_tokens.py` (`create_api_token`,
`_audit_token_change`), `backend/auth/api_tokens.py` (`mint_api_token`).

### When a request uses an API token

**Who can do it:** any caller with the secret, as
`Authorization: Bearer omk_...`.

**What happens:** the token must exist and not be revoked; its creator must
be active and not deleted; a creator who must change a temporary password
gets the `403` `password_change_required` answer. The request acts as the
creator with the lower of the token's role and the creator's current role.
Its last use time is updated at most once a minute.

**When it is refused or does nothing:** `401` `Invalid or expired token`.

*In the code:* `backend/api/auth.py` (`get_current_user`),
`backend/auth/roles.py` (`lower_role`).

### When a token is revoked or stops working

- **Revoke** (`DELETE /api/v1/api-tokens/{id}`): Admins revoke any token;
  others only tokens they created whose role is no higher than the role
  they act with now. Others' tokens answer `404` `API token not found`.
  Revoking writes an `api_token_change` Activity entry (`api_token_revoke`)
  and an `admin_change` entry; revoking an already revoked token changes
  nothing and writes nothing.
- **Revoked by a password change**: the person's own change, a temporary
  password or a reset link revokes every token they created, each with its
  own entry naming the reason.
- **Stops without being revoked**: while the creator is deactivated or
  deleted. When the creator drops to a lower role, the token keeps working
  at the lower of its role and the creator's new one.

*In the code:* `backend/api/routes/api_tokens.py` (`revoke_api_token`,
`list_api_tokens`, `_manages`), `backend/db/repos.py`
(`ApiTokenRepo.revoke_for_creator`).

### When a token tries what it may never do

- Open the person's own profile, picture or password routes, MFA routes,
  Inbox or notification preferences: `401`
  `API tokens are not accepted for this endpoint`.
- Open a live stream: the socket closes with code `4401`.
- Reset someone's MFA: `403` `An MFA reset needs a signed-in admin, not an API token.`
- Create a token while acting as an Operator: `401`.
- Act above its creator's current role, or survive its creator's password
  change.

*In the code:* `backend/api/auth.py` (`reject_api_tokens`),
`backend/api/routes/ws.py`, `backend/api/routes/auth.py` (`reset_user_mfa`),
`backend/api/routes/api_tokens.py` (`create_api_token`).

## Teams, services and rosters as administration objects

Paging behavior itself is in the [alerts, incidents and paging part](product-behavior-incidents.md). Here only the
objects are created, changed and removed. All of these changes are Admin
only, except roster overrides (Admin and Operator). Each change writes an
`admin_change` entry for the rows the request changes (see
[When something is written to Activity](#when-something-is-written-to-activity)).

### When an admin creates or edits a team, service or roster

- **Team**: name and a slug of `a-z`, `0-9` and `-`. `409`
  `Team slug already exists`; `404` `Team not found` on an edit or when
  adding a member, `404` `Member not found` when removing one. Members are added with role `member` or `lead`; `409`
  `User already a member`, which is also what an unknown user id gets on
  PostgreSQL (the database refuses the missing account). Adding a member
  does not check the person's role or state.
- **Service**: owning team, name, slug, priority `P0` to `P3` (default `P1`),
  alert grouping `inherit`, `on` or `off`, at most one MCP server, at most
  three models (enabled ones; a disabled one already on the service may
  stay), allowed integrations, and an AI default tier 0 to 2. Creating a
  service returns its intake URL once; only a hash is kept.
  `POST /services/{id}/intake-url` makes a new URL and the old one stops at
  once. Changing the owning team moves its live incidents' channel cards to
  the new team (one notice in the old team's channels, nobody paged).
  Refusals: `400` `Owning team not found`; `409` `Service slug already exists`;
  `400` `MCP server not found`;
  `422` `A service can use one MCP server for now. Pick one.`;
  `422` from request validation for more than three models
  (`List should have at most 3 items after validation, not <n>`);
  `400` `Models cannot contain duplicates`; `400` `Model not found`;
  `400` `Model must be enabled`; `400` `Allowed integration not found`;
  `404` `Service not found`.
- **Roster**: owning team, name, time zone, pattern `weekly`, `daily` or
  `custom_n_days`, coverage times and anchor date. A member or override
  person must be an active, not deleted Admin or Operator of the workspace
  and a member of the roster's team. Moving a roster to another team is
  refused unless every member is eligible there. Refusals: `400`
  `Owning team not found`; `400` `User not found`;
  `400` `User <name> is not active.`;
  `400` `User <name> is a viewer; only Admin or Operator users can be added to an on-call roster.`;
  `400` `Roster members must belong to the selected team. User <name> is not a member of team <team>.`
  (`Roster override users` for an override); `409`
  `User already a roster member or position taken`; `400`
  `ends_at must be > starts_at`; `404` `Roster not found`,
  `Member not found`, `Override not found`.

Removing someone from a team does not take them off that team's rosters.
Roster overrides have no team check on the person acting: any Operator may
add or delete an override on any team's roster. Deleting an override looks
it up by its id alone, so any override of the workspace can be deleted
through any roster's path.

*In the code:* `backend/api/routes/paging.py` (`create_team`, `update_team`,
`add_team_member`, `create_service`, `update_service`,
`rotate_service_intake_url`, `create_roster`, `update_roster`,
`add_roster_member`, `create_roster_override`, `delete_roster_override`,
`_validate_mcp_servers`, `_validate_roster_eligible_user`,
`_validate_service_models`), `backend/api/schemas.py` (`ServiceCreate`,
`ServiceUpdate`), `backend/db/repos.py` (`RosterOverrideRepo.delete`).

### When an admin deletes a team, service or roster

Deletes are permanent and ask nothing. What goes with them is decided by the
database's foreign keys, which PostgreSQL (required in production) enforces;
a local SQLite database does not enforce them, so there the related rows
stay behind.

| Deleted | Removed with it | Kept, with the link cleared | Left pointing at nothing |
|---|---|---|---|
| Service | Its roster and escalation chain links, its alert grouping state | Incidents (service cleared), reliability targets (service cleared), memories (service cleared, so they become Global memories that every service's sessions can recall), its intake tokens (made inactive first, kept for their delivery history) | Maintenance windows scoped to it |
| Team | Its members, services, rosters (with their members and overrides), escalation chains (with their steps, service links and the escalation state of incidents running on them) | Incidents handled by the team (team cleared), and its services' incidents, reliability targets and memories (service cleared; the memories become Global) | Escalation steps on other chains that target the team or its rosters, maintenance windows scoped to it, notification channel team scopes |
| Roster | Its members, overrides and service links | | Escalation steps that target it: they resolve to nobody and the chain moves on |

A deleted team's services are removed by the database, not by the service
delete above, so their intake tokens are not made inactive. Their intake
URLs answer `404`, but each URL's secret, sent as a header token
(`Authorization: Bearer` or `X-OpsMender-Token`), is still accepted at
`POST /incidents/ingest` and opens incidents with no service. The deleted
row gets an `admin_change` entry, and a service delete also writes one for
each intake token it makes inactive; rows the database removes with it are
not recorded.

*In the code:* `backend/api/routes/paging.py` (`delete_team`,
`delete_service`, `delete_roster`), `backend/db/repos.py`
(`TeamRepo.delete`, `ServiceRepo.delete`, `RosterRepo.delete`),
`backend/db/models.py` (`Service`, `Roster`, `EscalationChain`,
`EscalationStep`, `Incident`, `IngestToken`, `IncidentMemory`),
`backend/paging/escalation.py` (target resolution for a roster step),
`backend/ingest/service.py` (`authenticate_token`), `backend/db/repos.py`
(`IncidentMemoryRepo.find_relevant`).

## Model configurations

### When an admin adds or edits a model configuration

**Who can do it:** Admin. `POST /models/configs` or `PUT /models/configs/{id}`
with provider, model id, key variable name, base URL, API version, provider
settings, max tokens (default 4096), temperature (default 0) and
`max_concurrent_sessions`.

**What happens:** the settings are validated (warnings come back with the
saved configuration; a hard error is refused). A new configuration is not
the default. The name defaults to `<provider>:<model id>`. An edit that
changes the provider, model, key, base URL, API version, provider settings,
max tokens or temperature is refused while an AI session using the
configuration is active or waiting for approval; renaming and changing the
cap are allowed then.

`PUT /config/model` (Admin) saves a configuration by name, creating or
updating it, and makes it the default. Every save that changes a stored
value writes an `admin_change` entry.

**When it is refused or does nothing:** `400` with the validation reason;
`409` `Model config name already exists`; `404` `Model config not found`;
`409` `Cannot change an occupied model config's provider or runtime settings. Wait for its active sessions to finish.`

*In the code:* `backend/api/routes/models.py` (`create_model_config`,
`update_model_config`), `backend/api/routes/config.py`
(`update_model_config`).

### When someone tests a model configuration

**Who can do it:** Admin or Operator. `POST /models/configs/{id}/test`.

**What happens:** the provider is built from the stored settings and sent
the prompt `ping` with a 16-token limit, waiting at most 20 seconds. Nothing
is saved.

**What you should see:** `ok: true` with the latency and the start of the
reply, or `ok: false` with the provider's error, or
`No response within 20s. The provider endpoint may be unreachable or overloaded.`

*In the code:* `backend/api/routes/models.py` (`test_model_config`).

### When an admin sets a default, enables, disables or deletes a configuration

**Who can do it:** Admin.

**What happens:**
- **Set default**: the workspace's other configurations lose the flag and
  this one gets it. Two admins doing it at once: one gets `409`
  `The default model config was changed at the same time. Try again.`
- **Disable or enable** (`toggle-active`): disabling is refused while
  sessions use it, and refused for the default when no other configuration
  is enabled; enabling is never refused. A disabled default stays the
  default but is skipped when a model is picked.
- **Delete**: refused while sessions use it. Past AI sessions and incidents
  that named it keep their records with the link cleared. Deleting the
  default leaves the workspace without one; an incident's AI session then
  takes the service's models or any other enabled configuration. Services
  that listed it keep its id, which model selection skips. Deleting the last
  configuration means the next start creates `default-<provider>` again from
  `OPSMENDER_MODEL_PROVIDER` and `OPSMENDER_MODEL_ID`.
- Each of these writes an `admin_change` entry when it changes a stored
  value.

"Uses it" means AI sessions with status active or awaiting approval; queued
sessions do not count. A session whose app process is gone keeps counting
until a monolith process stops it, at its start or in its periodic check;
a distributed deployment stops none
(see the [AI sessions part](product-behavior-ai-sessions.md)).

**When it is refused or does nothing:**
- `409` `Cannot disable a model config while it has active sessions.`
- `400` `Cannot disable the only active model config. Enable another config first.`
- `409` `Cannot delete a model config while it has active sessions.`
- `404` `Model config not found`

*In the code:* `backend/api/routes/models.py` (`set_default_model_config`,
`toggle_model_config_active`, `delete_model_config`), `backend/db/repos.py`
(`SessionRepo.active_occupancy_for_model_config`).

### When a model configuration is full

`max_concurrent_sessions` empty or `0` means no cap. Otherwise a
configuration takes a new incident AI session only while fewer than that
many sessions using it are active or awaiting approval. When a model is
picked for an incident session, the order is: the model the alert intake
chose, the service's models in order, the workspace default, then any other
enabled configuration; the first with room wins. When none has room, the
session waits in the queue (see the [AI sessions part](product-behavior-ai-sessions.md)). Alert classification
does not use these slots.

*In the code:* `backend/llm/selection.py` (`choose_model_for_incident_service`,
`choose_model_config_by_identity`).

### When someone reads model configurations

Every role lists configurations and the provider's models. A Viewer sees
base URLs without user names, passwords, query or fragment. A key setting
saved before key names were enforced is hidden from everyone until the
configuration is edited. Only an Admin may pass connection settings (base
URL, key variable, API version, region, profile, project, location) to
`GET /models`; anyone else gets `403`
`Only an admin can send connection settings to model discovery`.

*In the code:* `backend/api/routes/models.py` (`list_models`,
`list_model_configs`, `_model_config_for`).

## MCP servers and skills

### When an admin adds, edits, enables or disables an MCP server

**Who can do it:** Admin. `POST /mcp-servers` and `PUT /mcp-servers/{id}`
with name, transport (`stdio`, `sse` or `http`), command and arguments, URL,
token, environment values and `is_active` (default on).

**What happens:**
1. A `stdio` server needs a command; `sse` and `http` need a URL.
2. The token and environment values are stored encrypted with the server's
   secret key. A save without a token keeps the stored one; `clear_token`
   removes it. Environment values the key cannot open must be entered again
   or cleared with `clear_env_vars`.
3. An edit replaces the whole server: arguments and environment values left
   out are cleared, and `is_active` left out turns it on. A save through the
   API also turns off `inherit_env`, so a `stdio` server saved before v1.2
   stops receiving the whole process environment and gets only PATH, the
   basic OS variables and its listed values.
4. With the `mcp.json` mirror on, the file is rewritten after the save.
5. A disabled server is left out of new AI sessions at once (every lookup
   reads the database). A session that already opened its connection keeps
   it until the session ends. A server whose stored token or environment
   values this server's key cannot open is also left out, with a warning in
   the log.

**What you should see:** Admins see command, arguments, URL and environment
values; everyone else sees name, transport, state and the environment
variable names. The token is never returned, only `has_token`. Status shows
`healthy` when the last successful call was under 5 minutes ago, `stale` up
to 60 minutes, else `error`; only Admins see the last error text. Each
save that changes a stored value writes an `admin_change` entry.

**When it is refused or does nothing:** `400` with the reason (for example
`MCP server '<name>': stdio transport requires 'command'`, or the unreadable
values message); `409` `MCP server name already exists`; `404`
`MCP server not found`.

*In the code:* `backend/api/routes/mcp_servers.py` (`create_mcp_server`,
`update_mcp_server`, `list_mcp_servers`, `list_mcp_server_statuses`,
`_to_response`, `_resolve_token`, `_resolve_env`, `_status_from_server`),
`backend/mcp/pool.py` (`MCPServerPool.list_servers`).

### When an admin tests or deletes an MCP server

- **Test** (`POST /mcp-servers/{id}/test`): connects and lists the tools.
  Success records the time; failure records the error. The answer is
  `success`, a detail, and the tool names. Recording a result that changes
  the server row writes an `admin_change` entry for it; a success always
  does (it records the time), and a Test that fails again with the same
  error writes none.
- **Delete**: the server row goes; its OAuth tokens go with it; a skill bound
  to it loses the link and is no longer used for any server; a service that
  allowed it keeps the stale id, and its AI sessions get no MCP tools. The
  mirror file is rewritten.

*In the code:* `backend/api/routes/mcp_servers.py` (`test_mcp_server`,
`delete_mcp_server`), `backend/api/session_runner.py` (server and skill
selection for a session).

### When an admin connects an MCP server through OAuth

**Who can do it:** Admin starts it; the authorization server's redirect comes
back to a route that needs no sign-in.

**What happens:**
1. `GET /mcp-servers/oauth/start?id=<server>` works only for an `http` or
   `sse` server with a URL. It reads the server's protected resource
   metadata, then the authorization server's metadata. It uses the client
   id and secret from the server's environment values
   `OPSMENDER_MCP_OAUTH_CLIENT_ID` and `OPSMENDER_MCP_OAUTH_CLIENT_SECRET`
   when set, else registers a client dynamically, and asks for the scopes
   in `OPSMENDER_MCP_OAUTH_SCOPES`. It answers `{"authorize_url": ...}`.
2. The request is remembered in the app's memory for 10 minutes under a
   random state, with the PKCE verifier and any client secret, which never
   leave the server. A restart in between means starting again.
3. `GET /mcp-servers/oauth/callback` uses the state once, checks the
   issuer, exchanges the code, and stores the access and refresh tokens
   encrypted. It then redirects to `/dashboard/mcp-servers` with
   `mcp_oauth=ok` and `OAuth connected for MCP server <name>.`, or with
   `mcp_oauth=error` and the reason.
4. Later calls refresh the token shortly before it expires. The server
   shows `connected`, or `reconnect_needed` once the token has expired with
   no refresh token.

**What you should see:** the MCP servers page with the result. The callback
has no signed-in actor, so it writes no Activity entry.

**When it is refused or does nothing:**
- Start: `404` `MCP server not found`; `400`
  `OAuth is only available for URL-based MCP servers.`; `400` with the
  OAuth discovery or registration error.
- Callback, as `mcp_oauth=error` with: the provider's error;
  `Missing OAuth code or state.`; `Invalid OAuth callback: <reason>` (an
  unknown, used or expired state, or a redirect whose `iss` is missing or
  names another issuer);
  `MCP server no longer exists.`; `Code exchange failed: <reason>`.

*In the code:* `backend/api/routes/mcp_servers.py` (`start_mcp_oauth`,
`mcp_oauth_callback`, `_env_client_registration`, `_scopes_from_server`,
`_oauth_status_from_token`), `backend/mcp/oauth.py` (`sign_state`,
`verify_state`, `STATE_TTL_SECONDS`), `backend/mcp/client.py`
(`resolve_oauth_access_token`).

### When the AI calls an MCP tool: how its tier is decided

An incident's AI session is offered only the MCP server its service allows,
and only while that server is enabled; a session without a service gets no
MCP server. Each MCP tool is judged against a **skill**: the skill bound to
the server, else the workspace's global fallback skill (the oldest one),
else the file named by `OPSMENDER_SKILL_DEFINITION` (default
`./examples/SKILL.md`). A service whose MCP allowlist leaves no usable
server gets an empty MCP skill (no operations, default tier 2): its
sessions have no MCP tools, and only its allowed integrations' tools
remain, each under its own policy, because the operations of the service's
allowed integrations are added to every session's skill. A skill marked
unassigned is never used.

The gate decides in a fixed order:

```mermaid
flowchart TD
  A["Tool the AI wants to call"] --> D{"Any matching skill entry<br/>says deny"}
  D -->|"yes"| XD["Blocked at every tier"]
  D -->|"no"| G{"Generic command tool<br/>without allow_generic"}
  G -->|"yes, tier 1"| AP["Needs operator approval"]
  G -->|"yes, tier 0 or 2"| X["Not run"]
  G -->|"no"| P{"Explicit policy<br/>for this tier"}
  P -->|"none"| X
  P -->|"blocked or advisory"| X
  P -->|"approval or autonomous"| F{"Tier 0"}
  F -->|"yes"| R{"Reversible, and has an inverse<br/>when it is not safe"}
  R -->|"no"| X
  R -->|"yes"| K{"Policy says approval"}
  F -->|"no"| K
  K -->|"yes"| AP
  K -->|"no"| RUN["Runs"]
```

The deny list wins wherever an entry appears, exact name or pattern. Only an
exact entry with `allow_generic: true` takes a generic command tool out of
the generic rule. At tier 0 the floor can be turned off per operation with
`require_reversible: false`. The floor applies to an operation whose policy
asks for approval as well as to an autonomous one; a safe operation counts
as reversible unless the skill says otherwise. A session's tier is the one
asked for, else the
service's AI default tier, else the default tier of the skill for the
service's MCP server (or of the global fallback skill), else the workspace
default (Config page, else `OPSMENDER_TIER`, default 2). See the
[MCP Skills guide](mcp-skills.md) for skill syntax.

*In the code:* `backend/tiers/enforcement.py` (`check`, `normalize_tier`),
`backend/tiers/generic_tools.py` (`is_generic_execution_tool`),
`backend/skills/parser.py` (`is_denied`, `allows_generic`, `tier_policy`,
`tier0_violation_reason`, `effective_reversible`,
`requires_compensating_inverse`), `backend/db/repos.py`
(`SkillRepo.get_for_mcp_server`), `backend/tiers/resolution.py`
(`resolve_session_tier`), `backend/api/session_runner.py`
(`_resolve_mcp_context`), `backend/integrations/tools.py`
(`merge_integration_skill`).

### When the mcp.json mirror writes or reads the file

**Who can do it:** the server operator turns it on with
`OPSMENDER_MCP_JSON_SYNC=true` (default off). The file is
`OPSMENDER_MCP_CONFIG_PATH`, else `~/.opsmender/mcp.json`.
`OPSMENDER_MCP_JSON_ORG_ID` pins it to one workspace.

**What happens:**
1. **After each create, edit or delete through the API**, the workspace's
   servers are written to the file: per server its type, command,
   arguments and environment values (or URL and environment values), and
   `opsmender.is_active: false` or `opsmender.inherit_env: true` when they
   apply. The static token is never written. Environment values are written
   in plain text.
2. The write goes to a temporary file beside the target, created readable by
   its owner only, flushed to disk and renamed over the target, so a file
   others could read becomes owner-only and a failed write leaves the old
   file. A symlink is followed. When a temporary file cannot be created or
   renamed there (a folder the process may not write, a file mounted on its
   own), an existing file is made owner-only and written in place, with a
   warning in the log. A path that is not a regular file (a pipe,
   `/dev/stdout`) is written to as it is and never created.
3. A server whose stored environment values the key cannot open keeps its
   earlier entry from the file, or is left out, with a warning. When the
   file cannot be read to find those entries, nothing is written.
4. A failed write is logged; the API save still succeeds.
5. **At start** (monolith or `api` role), the file is applied to each
   workspace (or the pinned one): a server only in the file is created; a
   server in both is replaced by the file's fields, keeping the stored token
   when the file sets none (a token comes from an
   `Authorization: Bearer` header or `opsmender.token`); a server only in the
   database is kept and named in the log. A server whose stored token or
   environment values the key cannot open is left unchanged, with an error
   in the log, when the file does not set them. Invalid JSON stops the
   reconcile with a warning. These start-up changes write no Activity entry.

`opsmender mcp export` writes the file on demand; `opsmender mcp reload`
shows what the file would change, `--apply` applies it and `--prune` also
deletes servers missing from the file (never one whose stored values cannot
be read). Both commands work whether or not `OPSMENDER_MCP_JSON_SYNC` is on.
`export` writes nothing and exits 1 when a server with unreadable values
has no entry in the file to keep. Changes made by `reload --apply` write no
Activity entry.

*In the code:* `backend/mcp/mcp_json.py` (`MCPJSONSyncer.export_org`,
`MCPJSONSyncer.reconcile_on_startup`, `_write_owner_only`, `_write_in_place`,
`_write_plain`, `server_to_entry`, `entry_to_kwargs`),
`backend/api/routes/mcp_servers.py` (`_maybe_sync_mcp_json`),
`backend/api/app.py` (`_lifespan`), `cli/opsmender.py` (`mcp` commands).

### When skills are imported at startup

**Who can do it:** happens at each start of a monolith or `api` role.

**What happens:** every `*.md` file under `skills/` (relative to the working
directory, searched in subfolders) is read. Its name is the file name
without `.md`, or the folder name for a `SKILL.md` in a subfolder. A name the
first workspace already has is skipped. A file that does not parse is
skipped with a warning. Older skill text is converted to explicit tier
policies (logged as "upgraded"). Each imported skill is unbound, which makes
it a **global fallback** skill for that workspace. A failure is logged and
does not stop the start.

*In the code:* `backend/skills/importer.py` (`auto_import`,
`_resolve_skill_name`), `backend/db/repos.py`
(`SkillRepo._resolve_assignment`).

### When an admin manages skills

Admins create, edit, clone, import, delete and bind skills to one MCP server
or one integration, or leave them global or unassigned. Content that does
not parse is refused (`400` `Skill content could not be parsed: <reason>`);
names are unique (`409` `Skill name already exists`). Every role can list,
open and download skills. Each save that changes a stored value, and each
clone, import or delete, writes an `admin_change` entry. See the [Skills guide](skills-guide.md).

*In the code:* `backend/api/routes/skills.py` (`create_skill`,
`update_skill`, `delete_skill`, `import_skill`, `_validate_content`).

## Integrations and notification channels

### When an admin creates, tests, disables or deletes an integration

**Who can do it:** Admin, for every integration route, listing included.

**What happens:**
1. **Create** (`POST /integrations`): the kind must be a known one and the
   sign-in method one it supports; settings and addresses are checked;
   required settings and credentials must be present. Credentials are
   stored encrypted.
2. **Edit**: a change of address origin, kind, sign-in method, or a
   credential that holds an address, drops the stored credentials: they must
   be entered again in the same save. New credentials or a new address set
   the health back to configured until the next Test.
3. **Test** (`POST /integrations/{id}/test`): runs the connector's
   connection test and records `healthy` or `error` with the error text;
   recording it writes an `admin_change` entry for the connector row.
4. **Disable** (`is_enabled: false`): the connector's tools leave AI
   sessions; it stays configured.
5. **Delete**: the connector goes, with its ticket sync state and the
   incident links (commits, pull requests) it recorded; skills bound to it
   lose the link; services that allowed it keep its id.

**What you should see:** the connector with `auth_keys` (credential names),
`has_auth` and `auth_unreadable`, never a credential value, and an
`admin_change` entry for each save that changes a stored value and each
delete.

**When it is refused or does nothing:**
- `400` `Unsupported integration kind: <kind>`
- `400` `Authentication type '<type>' is not supported for <label>`
- `400` `Provide auth or clear_auth, not both`
- `400` `<label> needs these settings: <names>.`
- `400` `<label> needs these credentials: <names>.`
- `400` `This change <what>, so its stored credentials are not kept. Enter them again: <names>.`
- `409` `Integration connector name already exists`; `404` `Integration connector not found`
- Test with unreadable credentials: `success: false` and
  `The stored credentials cannot be read with this server's secret key (the key changed, or another server saved them). Enter them again.`

See the [Integrations Guide](integrations-guide.md) for each kind.

*In the code:* `backend/api/routes/integrations.py`
(`create_integration_connector`, `update_integration_connector`,
`test_integration_connector`, `delete_integration_connector`,
`_validate_body`, `_move`, `_reentered_auth`, `_require_credentials`),
`backend/integrations/tools.py` (enabled connectors only).

### When an admin manages a notification channel

**Who can do it:** Admin (`/bot-connectors`). Every role can list routing
channels.

**What happens:** a channel has a platform, settings, credentials, allowed
capabilities (`incident_lookup`, `session_status`, `approvals`,
`copilot_chat`, `notifications`, at least one), delivery lanes (at least
one) and a team scope (workspace-wide or listed teams). A save without
credentials keeps the stored ones; `clear_credentials` removes them.
Credentials are sealed with the server's key only for Slack, Microsoft Teams
(Workflows), Google Chat and EventBridge; other platforms store them as
entered. Responses list credential names only, never values. A disabled
channel is skipped by notifications and paging. Deleting a channel removes
its user links, its chat action log, its delivery records, its posts on the
Track lane and its native action records; stages of people's personal
routing that name it stay saved (a later routing save keeps them). Each
save that changes a stored value, and each delete, writes an
`admin_change` entry.

**When it is refused or does nothing:** `400`
`At least one capability is required`; `400`
`Unsupported capabilities: <names>. Allowed: <list>`; `400`
`Unsupported lanes: <names>`; `400` `Select at least one delivery lane.`;
`400`
`Track lane currently supports Slack, Discord, Google Chat, and AWS EventBridge.`;
`400`
`Select at least one team or use workspace-wide scope.`; `400`
`Team scope contains an unknown team.`; `409`
`Bot connector name already exists`; `404` `Bot connector not found`.

*In the code:* `backend/api/routes/bot_connectors.py`
(`create_bot_connector`, `update_bot_connector`, `delete_bot_connector`,
`_resolve_credentials`, `_encrypt_platform_credentials`, `_to_response`,
`_validate_capabilities`, `_validate_platform_lanes`),
`backend/bots/connectors/credentials.py` (`SEALED_PLATFORMS`),
`backend/api/routes/paging.py` (`_refuse_unroutable_channels`).

### When an admin saves SMTP or Voice and SMS settings

- **SMTP** (Admin, `/organizations/{id}/email-settings`): host, port,
  security, user, password, sender. The password is stored encrypted and
  never returned (`has_password`, `password_unreadable`). With no saved
  settings, the `OPSMENDER_SMTP_*` variables are used. The same settings
  send invites, reset links, responder requests, test emails and scheduled
  reports. Email pages never use them: they use the `OPSMENDER_SMTP_*`
  variables from the process environment only. Test sends
  `OpsMender SMTP test` to a given address and answers `SMTP not configured`
  when there is nothing to send with. A save that would keep a password the
  key cannot open is refused with `400`; deleting settings that do not exist
  answers `404` `SMTP settings not found`. Each save that changes a stored
  value, and each delete, writes an `admin_change` entry.
- **Voice and SMS** (Admin, `/api/v1/voice-settings`): account id, auth
  token (stored encrypted, never returned), sender numbers, on or off. Each
  save writes a `voice_settings_update` Activity entry that records which
  fields are set, never their values, and an `admin_change` entry when it
  changes a stored value. A save
  with calling on that would keep a stored token the key cannot open is
  refused with `400`. Test checks the credentials in effect (saved, else
  the process environment).

*In the code:* `backend/api/routes/organizations.py`
(`upsert_email_settings`, `get_email_settings`, `test_email_settings`,
`delete_email_settings`, `check_kept_secret`), `backend/reports/email.py`
(`resolve_email_settings`), `backend/paging/channel_factory.py`
(`build_channel_factory`), `backend/api/routes/voice_settings.py`
(`put_voice_settings`, `test_voice_settings`),
`backend/paging/voice_settings.py` (`resolve_voice_settings`).

### When a secret is saved: where it is kept

| Secret | Stored | Returned |
|---|---|---|
| OIDC client secret | Encrypted | `has_client_secret`, `client_secret_unreadable` |
| MFA secret, recovery codes | Secret encrypted, codes hashed | Never |
| Integration credentials | Encrypted, except request headers a Custom HTTP connector kept in its settings before headers became credentials, which stay in the plain settings until entered again or cleared | Credential names only |
| MCP server token and environment values | Encrypted; environment values also written in plain text to `mcp.json` when the mirror is on | Token never; values to Admins only |
| MCP OAuth tokens | Encrypted | Never |
| SMTP password | Encrypted | `has_password` |
| Voice and SMS auth token | Encrypted | `auth_token_set` |
| Notification channel credentials | Encrypted for four platforms, as entered for the others | Credential names only |
| API token, invite, reset link, service intake URL, alert intake token | SHA-256 hash | Once, at creation |
| SAML key pair, archive storage keys | Environment only | Never |

The encryption key comes from `OPSMENDER_SECRET_KEY`, else from
`OPSMENDER_JWT_SECRET`. `opsmender rotate-secrets --old-key-env NAME` moves
stored secrets to the key in force; see the
[Advanced Auth Guide](advanced-auth-guide.md).

*In the code:* `backend/auth/secrets.py` (`secret_keys`, `encrypt_secret`,
`decrypt_secret`), `backend/auth/stored_secrets.py` (`rotate`).

## Maintenance windows as an administration object

What a window does to alerts and pages is in the [alerts, incidents and paging part](product-behavior-incidents.md):
while active and approved, alerts it covers are dropped and its pages held.

### When someone creates a maintenance window

**Who can do it:** Admin or Operator. `POST /maintenance-windows` with name,
reason, description, start, end, an optional iCalendar recurrence rule, and
a scope: `global`, `service`, `team` or `roster` with the ids it covers.

**What happens:**
1. The end must be after the start; an Operator's window may last at most
   24 hours; the recurrence rule must parse; a global window may only use
   `*` as its target; every service, team or roster named must exist.
2. An Admin's window is approved at once. An Operator's window is approved at
   once only when every target is one of their own teams, or a service one
   of their teams owns; anything else (global, rosters, other teams'
   services, a mix) waits as a request until an Admin approves it.
3. An Operator's window, once approved and active, sends one Inbox notice
   (Reliability category), "Maintenance window started: <name>", to the
   active people recorded as admins when they joined the workspace (a later
   role change does not update this record) and the active members of the
   covered teams, but not to its creator. It goes at once when the window is already active, else
   when its start comes (the escalation scheduler sends it).
4. Creating, ending, approving, rejecting or deleting a window writes an
   `admin_change` entry, and so does an edit that changes a stored value.

```mermaid
flowchart TD
  A["Create window"] --> V{"Checks pass"}
  V -->|"no"| R["400 or 422"]
  V -->|"yes"| W{"Who creates it"}
  W -->|"admin"| OK["Approved at once"]
  W -->|"operator"| O{"Only own teams<br/>or their services"}
  O -->|"yes"| OK2["Approved at once<br/>notice when active"]
  O -->|"no"| P["Pending request"]
  P -->|"admin approves"| OK2
  P -->|"admin rejects"| DEL["Deleted"]
```

**When it is refused or does nothing:**
- `400` `ends_at must be after starts_at`
- `422` `An operator's maintenance window can last up to 24 hours. Ask an admin for a longer one.`
- `422` `Recurrence rule is not valid (<reason>). Use iCalendar RRULE format, for example FREQ=WEEKLY;BYDAY=SU.`
- `422` `A global Maintenance Window may only use '*' as its target. Choose service scope for specific targets.`
- `422` `Each target_id must reference an SLA target in this workspace, or '*'.`
- `422` `Each <scope> in a Maintenance Window must exist in this workspace.`

*In the code:* `backend/api/routes/sla.py` (`create_maintenance_window`,
`_operator_owns_scope`, `_check_rrule`, `_check_maintenance_targets`,
`_check_scope_ids`), `backend/paging/window_notice.py` (`announce`,
`announce_started`, `_recipients`).

### When someone edits, ends, deletes, approves or rejects a window

- **Edit** (`PUT`): an Admin edits any window; an Operator only their own,
  without changing what it covers and within 24 hours. An edit does not
  check that the end is after the start.
- **End early** (`POST .../end`): its creator or an Admin; the end becomes
  now and the recurrence is removed, so no repeat follows.
- **Delete**: its creator or an Admin.
- **Approve** and **reject**: Admin only, for a pending request; reject
  deletes it. Approval sends the start notice when the window is active.

**When it is refused or does nothing:**
- `403` `Only the operator who created this maintenance window, or an admin, can change it.`
- `422` `Only an admin can change what a maintenance window covers.`
- `409` `This window hasn't started yet. Delete it instead.` (end early)
- `409` `Maintenance window is already approved`;
  `409` `Cannot reject an already-approved window`
- `404` `Maintenance window not found`

*In the code:* `backend/api/routes/sla.py` (`update_maintenance_window`,
`end_maintenance_window`, `delete_maintenance_window`,
`approve_maintenance_window`, `reject_maintenance_window`, `_owned_window`).

## Reports and exports

### When someone exports an incident report

**Who can do it:** Admin or Operator. `GET /reports/incidents` with format
`csv` or `pdf`, a date range (default the last 30 days) and optional status,
severity, priority, service and team filters.

**What happens:** incidents created in the range are listed with their
service and team (the reassigned team when there is one), with MTTA and MTTR,
and returned as a download named
`opsmender-incidents-<from>-<to>.<format>`.

**When it is refused or does nothing:** `400` `'from' must be before 'to'`.

*In the code:* `backend/api/routes/reports.py` (`export_incident_report`),
`backend/reports/service.py` (`build_incident_report`, `render_report`).

### When a scheduled report runs

**Who can do it:** Admins create, edit and delete schedules
(`/reports/schedules`): name, cadence `weekly`, `monthly` or `quarterly`,
one or more recipient addresses, filters, format (default `pdf`), first run
time, time zone, on or off.

**What happens:**
1. The first run time fixes the day of month and local time the schedule
   keeps; monthly and quarterly runs use the last day of a shorter month and
   return to the set day after.
2. The report scheduler (monolith or `scheduler` role) checks every 60
   seconds for enabled schedules whose next run has come. Each due schedule
   is taken by one process only.
3. It builds the report for the cadence period that ends at the scheduled
   time and emails it as an attachment to each recipient, with the subject
   `OpsMender incident report: <name>`.
4. It records the run time and any error (`SMTP not configured`, or each
   failed recipient), then moves the next run forward past now. After a
   pause, one report is sent and the missed periods are skipped.

**What you should see:** each create or delete of a schedule, and each
edit that changes a stored value, writes an `admin_change` entry; a run
writes none.

**When it is refused or does nothing:** `409`
`Report schedule name already exists` on create; renaming a schedule to a
name another schedule has is not caught and fails with `500`; `404`
`Report schedule not found`; `422` `Unknown time zone: <zone>`.

*In the code:* `backend/api/routes/reports.py` (`create_report_schedule`,
`update_report_schedule`), `backend/reports/scheduler.py`
(`ReportScheduler.tick`, `advance_cadence`, `local_anchor`),
`backend/db/repos.py` (`ReportScheduleRepo.list_due`).

### When someone reads or exports reports: what each role gets

| Read or export | Admin | Operator | Viewer |
|---|---|---|---|
| Incident report download | yes | yes | no |
| Report schedules | yes | no | no |
| Analytics (noise, response) | yes | yes | no |
| Activity | yes | yes | yes, the result of every entry hidden |
| Activity CSV (up to 100,000 rows) | yes | yes | no |

See the [Reports & Analytics Guide](reports-guide.md).

*In the code:* `backend/api/routes/reports.py`,
`backend/api/routes/analytics.py`, `backend/api/routes/audit.py`
(`list_audit_entries`, `export_audit_csv`).

## Activity (the audit log)

### When something is written to Activity

- **Administration changes** (`admin_change`): a request made with a
  sign-in or an API token that creates, changes or deletes a row of an
  administration table writes one entry per row, whatever the route:
  workspace and its settings, domains, OIDC and SAML, people, invites,
  memberships, API tokens, model configurations, MCP servers and their OAuth
  tokens, skills, runtime config, SMTP, voice, report schedules,
  integrations, workflow settings, intake tokens, memories, reliability
  targets and SLOs, maintenance windows, notification preferences,
  notification channels and user links, teams and members, services,
  rosters, members and overrides, service roster links, priority rules,
  escalation chains, their steps and service links, retention. So a
  profile edit, an own password change, a Test that records an MCP
  server's or an integration's health, and memories saved from a
  postmortem write one too. A row whose stored values do not change gets
  no entry, so a save that changes nothing writes none. A request to
  one of the administration routes (a `POST`, `PUT`, `PATCH` or `DELETE`
  that is not a test, validate, discover, generate, AI suggest, probe or
  run route) that changed only other rows and wrote no entry of its own
  gets one generic entry for the route's object, with the state `absent`
  or `existing` before and after; MFA setup, confirm and turn-off (object
  `mfa`) and a reset link (object `users`) are such cases.
- **How an `admin_change` entry reads**: the tool name is the method and
  the route; the parameters name the actor's account id (a token's creator
  for a token request), the route, the method, the table, the row's id and
  the operation (`created`, `updated` or `deleted`); the result lists at
  most 12 changed fields, sorted by name, with their before and after
  values. A row removed by a delete statement (for example an OIDC or SAML
  configuration, a custom domain, a team member or a roster override)
  lists no fields: its result is `state` `existing` before and `absent`
  after. Null values, booleans and fields named `role`, `status`,
  `priority`, `tier`, `step_index`, `kind`, `auth_type` or `auth_failures`
  show as they are; a `base_url` shows only its scheme, host and port; a
  list or object shows as its number of items; every other value shows as
  `<set>`. The fields `id`, `org_id`, `created_at`, `updated_at`,
  `last_used_at` and `last_login_at` are left out. A row changed several times in
  one request gets one entry from its first to its last value. The entry is
  saved in the same transaction as the change. Rows the database removes
  by cascade with a deleted row are not recorded.
- **Dedicated entries**: `api_token_change`, `mfa_reset`,
  `sso_account_linked`, `sign_in_lockout`, `voice_settings_update`,
  `workflow_settings_update`, and the AI session, approval and incident
  entries described in the other parts of this reference.
- **Not recorded**: password and MFA sign-ins, OIDC and SAML sign-ins that
  do not link (a new SSO account included), invite acceptance and the MCP
  OAuth callback (none carries a signed-in actor), and changes made outside
  a request: start-up writes (bootstrap, the default model configuration,
  the `mcp.json` reconcile, skill import), the schedulers, and the
  `opsmender mcp reload` command. Using a reset link writes only the
  revocation entries of the person's API tokens.

*In the code:* `backend/audit/admin_changes.py` (`set_audit_actor`,
`_CONFIG_TABLES`, `_CONFIG_PREFIXES`, `is_config_mutation`, `_summary`,
`_row_entry`, `_fold_row`, `_audit_config_flush`, `_audit_commit`,
`_route_entry`).

### When someone reads Activity

Every role reads Activity (`GET /audit`, newest first, 50 a page, up to 500,
filtered by session, tool, type, permitted and time). The `total` it
returns stops counting at 10,000. For a Viewer the result of every entry is
hidden, the before and after values of `admin_change` entries included;
parameters are shown. Tool results stored by earlier versions are passed
through the product's protection when read. Admins and Operators export
CSV, up to 100,000 rows with the same filters.

*In the code:* `backend/api/routes/audit.py` (`list_audit_entries`, `_visible_result`,
`export_audit_csv`), `backend/audit/tool_results.py`
(`protect_tool_result`).

### When Activity entries expire or are archived

**Who can do it:** the archive job runs by itself; Admins change the
workspace's retention or run it now.

**What happens:**
1. Every day at 02:00 UTC (monolith or `scheduler` role), entries older than
   the workspace's `audit_entries` retention are taken. The retention is the
   workspace's setting under Storage & retention, else
   `AUDIT_RETENTION_DAYS` (default 90, at least 1). A workspace that turned
   the category off is skipped.
2. With `AUDIT_ARCHIVE_ENABLED` off, they are deleted.
3. With it on, they are grouped by UTC day and written as gzip-compressed
   JSON lines to `AUDIT_ARCHIVE_S3_BUCKET` under
   `<AUDIT_ARCHIVE_S3_PREFIX><YYYY-MM-DD>.jsonl.gz` (merged with an existing
   object for that day). Only a day whose upload succeeded is deleted; a
   failed day stays and is retried at the next run.
4. A run that deletes entries stamps the workspace's retention row with
   the time and count; a run with nothing to delete leaves the stamp as it
   was.

`POST /retention/run` (Admin) runs the same archive and prune for the
workspace at once, together with the other categories below, and returns
what was deleted per category.

*In the code:* `backend/services/audit_archiver.py` (`AuditArchiver`,
`AuditArchiveScheduler`, `seconds_until_next_0200`),
`backend/api/routes/retention.py` (`run_retention_now`).

### When other log data is pruned

The retention job (monolith or `scheduler` role) runs once at start and then
every six hours, unless `OPSMENDER_RETENTION_ENABLED=false`. For each
workspace it deletes rows older than the category's retention from the
alert intake log, the memory recall log and the chat action log, default 90
days each, at most 50,000 rows per category per run. A category set to off
(`ttl_days: null`) is skipped. Memories, incidents and their postmortems are
never pruned. Admins set retention with `PUT /retention`, which writes an
`admin_change` entry when it changes a stored value; Admins and Operators
read it with `GET /retention`.

**When it is refused or does nothing:** `400`
`Unknown retention category: <name>`; `400`
`ttl_days must be NULL (disabled) or >= 1`.

*In the code:* `backend/retention/scheduler.py` (`RetentionScheduler`,
`retention_enabled_from_env`), `backend/retention/pruner.py` (`prune_org`,
`MAX_DELETES_PER_CATEGORY`), `backend/db/repos.py` (`RETENTION_CATEGORIES`,
`RetentionConfigRepo.effective_ttl_days`), `backend/api/routes/retention.py`.

## Reliability checks (uptime targets)

### When an admin creates a reliability target or an SLO

**Who can do it:** Admin. Targets: `POST /sla-targets` with name, kind
`http`, `tcp` or `external`, settings (URL, method, timeout, expected
statuses for `http`; host, port, timeout for `tcp`), an optional owning
service and an on or off state. SLOs: `POST /slos` with a target, objective
percentage 0 to 100, a window of at least 3600 seconds and an optional burn
alert threshold.

**What happens:** the target is saved and the check loop picks it up at its
next pass. Deleting a target deletes its samples, rollups and SLOs; incidents
linked to it keep their record with the link cleared. Each create or
delete of a target or an SLO, and each edit that changes a stored value,
writes an `admin_change` entry.

**What you should see:** every role lists targets; a Viewer gets the probe
URL without user name, password or query, and only the probe settings that
never carry a credential (no headers, bodies or sign-in settings).

**When it is refused or does nothing:** `400` with the expected-status error;
`400` `Service <id> not found`; `409` `SLA target name already exists`;
`404` `SLA target not found`; SLO: `400` `SLA target <id> not found`.

*In the code:* `backend/api/routes/sla.py` (`create_sla_target`,
`update_sla_target`, `delete_sla_target`, `create_slo`).

### When the check loop probes a target

**What happens:**
1. Every `OPSMENDER_SLA_POLL_INTERVAL_DEFAULT` seconds (default 300) the
   poller (monolith or `scheduler` role; off with
   `OPSMENDER_SLA_POLLER_ENABLED=false`) walks every active target. Each
   target is claimed by one process per interval.
2. `http`: the request (default `GET`, 10 second timeout) is up when the
   status matches the expected statuses. `tcp`: up when the connection opens
   in time. `external`: not probed, and the result is recorded as down. An
   alert matched to a target by name also records a sample.
3. Each probe writes an uptime sample with its latency, marked suppressed
   when an active approved maintenance window covers the target (global,
   service or team scope; roster windows do not cover probes).
4. **Probe now** (`POST /sla-targets/{id}/probe`, Admin or Operator) records
   one manual sample, never marked suppressed, even inside a maintenance
   window. A process without the poller answers `503`
   `SLA poller not initialised`.

*In the code:* `backend/sla/poller.py` (`SLAPoller._tick`,
`_probe_and_record`, `_probe_target`, `_target_in_maintenance`),
`backend/db/repos.py` (`SLATargetRepo.claim_poll`),
`backend/api/routes/sla.py` (`probe_sla_target`),
`backend/ingest/service.py` (`_record_availability`).

### When an outage opens and closes

An outage is not stored. The target page computes it from the samples: a
run of down samples is one outage, starting at the first down sample and
ending at the next up sample, flagged as maintenance when every down sample
in it was suppressed. Suppressed samples count as up in uptime
percentages. An outage alone opens no incident.

*In the code:* `backend/sla/metrics.py` (`downtime_episodes`,
`uptime_stats`), `backend/api/routes/sla.py` (`get_target_uptime`).

### When an SLO opens an incident

**What happens:** on each pass, for every active SLO with a burn alert
threshold, the burn rate over its window is computed: the share of the
error budget used, that is 100 minus the uptime percentage, divided by 100
minus the objective. When it is above the
threshold, the target is not in maintenance, and no unresolved incident from
that SLO exists, an incident is created: title `SLO Violation: <name>`,
severity `high`, status `open`, priority set by the rules, paged as a new
incident, and an AI session started when the workspace's auto-start policy
says so. Nothing resolves it when the burn falls again.

```mermaid
flowchart TD
  A["Poller pass"] --> T{"SLO has a<br/>burn threshold"}
  T -->|"no"| N["Nothing"]
  T -->|"yes"| B{"Burn rate above it"}
  B -->|"no"| N
  B -->|"yes"| M{"Target in maintenance"}
  M -->|"yes"| N
  M -->|"no"| O{"Open incident<br/>from this SLO"}
  O -->|"yes"| N
  O -->|"no"| I["Create incident<br/>severity high"]
  I --> P["Page and maybe<br/>start AI session"]
```

*In the code:* `backend/sla/poller.py` (`SLAPoller._check_slos`,
`_target_in_maintenance`), `backend/paging/service.py`
(`apply_priority_to_incident`, `page_new_incident`).

### When the downsampler runs

Once an hour (monolith or `scheduler` role) raw samples are rolled into
5-minute and 1-hour buckets with counts and average, minimum and maximum
latency, and raw samples older than 30 days are deleted. Response time for
7 and 30 days reads the 5-minute buckets, 90 and 365 days the hourly ones.
Uptime figures read raw samples only, so every uptime window sees at most
the last 30 days. Downtime and outage durations count each down sample as
60 seconds.

*In the code:* `backend/sla/downsampler.py` (`UptimeDownsampler`),
`backend/api/routes/sla.py` (`get_target_response_time`,
`get_target_uptime`), `backend/sla/metrics.py` (`SAMPLE_INTERVAL_SECONDS`).

## Postmortems

### When someone reads, drafts or writes a postmortem

**Who can do it:**
- Read (`GET /incidents/{id}/postmortem`): every role. The answer says
  whether the reader may edit (`can_edit`) and carries the seven-section
  template.
- Draft (`POST .../postmortem/draft`): Admin or Operator. It assembles a
  draft from the incident and its AI sessions' saved progress, without a
  model call, and saves nothing.
- Write (`PUT .../postmortem`): Admins, and Operators on the team handling
  the incident (any Operator when it has no team), the same rule as resolving.

**What happens:** the Markdown is saved trimmed with the edit time; an empty
or blank text clears both. Any incident status is accepted. Saving or
clearing the postmortem text writes no timeline or Activity entry.

**When it is refused or does nothing:** `403` for a Viewer;
`403` `Only an admin or a member of this incident's team can write its postmortem. Ask one of them.`;
`404` `Incident not found`.

*In the code:* `backend/api/routes/incidents.py` (`get_incident_postmortem`,
`draft_incident_postmortem`, `put_incident_postmortem`),
`backend/paging/reassign.py` (`can_resolve`, `can_reassign`),
`backend/db/repos.py` (`IncidentRepo.set_postmortem`),
`backend/services/postmortem_draft.py` (`draft_postmortem`).

### When someone saves memory candidates

**Who can do it:** Admin; an Operator only when the incident's service is
owned by one of their teams. An incident without a service files Global
memories, which need an Admin.
`POST /incidents/{id}/postmortem/memory-candidates`.

**What happens:**
1. The saved postmortem must not be empty.
2. Each bullet under a heading named `Memory candidates` (any level, up to
   the next heading) is taken; template placeholders and repeated bullets
   are skipped.
3. A bullet whose title (its text, cut to 200 characters) matches an existing
   memory of the same service, ignoring case, is skipped.
4. Each other bullet becomes a memory on the incident's service, linked to
   the incident and tagged with its severity. It is recallable at once;
   there is no review step.

**What you should see:** `{created, skipped, items}`, and an
`admin_change` entry for each memory created.

**When it is refused or does nothing:**
`400` `Save the postmortem before extracting memory candidates.`;
`403` `Global memories require an Admin.`;
`403` `Operators can assign memories only to services owned by their teams.`;
`404` `Incident not found`.

*In the code:* `backend/api/routes/incidents.py`
(`create_postmortem_memory_candidates`), `backend/api/routes/memories.py`
(`_require_operator_service_access`), `backend/memory/candidates.py`
(`extract_memory_candidates`, `candidate_title`). See the
[Postmortems guide](postmortem-guide.md).

## Settings that change behavior

Settings are read from the process environment, which wins, then from the
env file (`.env` in the working directory, or the file
`opsmender serve --config FILE` names). There is no other configuration
file. A few are read from the process environment only, never from the env
file: `OPSMENDER_RETENTION_ENABLED`, `OPSMENDER_MCP_JSON_SYNC`,
`OPSMENDER_MCP_JSON_ORG_ID`, `OPSMENDER_MCP_CONFIG_PATH`, the
`OPSMENDER_SMTP_*` variables where email pages use them, the
`OPSMENDER_TWILIO_*` variables (the Voice and SMS fallback),
`OPSMENDER_SLACK_BOT_TOKEN`, and `OPSMENDER_ENVIRONMENT` where it opens
self-registration and creates the development admin (the production start
checks read it from the env file too). Docker Compose loads the env
file into the environment, so there all of them work from `.env`. The ones
that change what this part describes:

| Setting | Default | Effect |
|---|---|---|
| `OPSMENDER_ENVIRONMENT` | `production` | `development` skips the production start checks, keeps self-registration open and creates the development admin on an empty database |
| `OPSMENDER_JWT_SECRET` | placeholder (refused in production) | Signs sign-ins; changing it ends every sign-in, and stored secrets too when no `OPSMENDER_SECRET_KEY` is set |
| `OPSMENDER_SECRET_KEY` | unset | Key for stored secrets |
| `OPSMENDER_JWT_EXPIRE_MINUTES` | 10080 | Sign-in lifetime |
| `OPSMENDER_SIGNIN_MAX_FAILURES`, `_MAX_ADDRESS_FAILURES`, `_WINDOW_SECONDS` | 5, 100, 900 | Failed-attempt limits |
| `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL`, `_PASSWORD` | unset | First admin on an empty database |
| `OPSMENDER_PUBLIC_BASE_URL` | unset | Base of invite and reset links |
| `OPSMENDER_SMTP_*` | unset | Email for invites, reset links, responder requests, tests and scheduled reports when the workspace has no saved SMTP settings; email pages always use these, from the process environment only |
| `OPSMENDER_ADVANCED_AUTH_ENABLED` | false | Adds the Auth method column to People (a saved provider adds it too); the OIDC and SAML forms and sign-in work either way |
| `OPSMENDER_ENABLE_API_DOCS` | false | Serves `/docs`, `/redoc` and `/openapi.json` in production; development always serves them |
| `OPSMENDER_SAML_SP_CERT`, `_SP_KEY`, `_SP_ENTITY_ID` | unset | SAML service provider key pair; SAML answers `503` without it |
| `OPSMENDER_MODEL_PROVIDER`, `OPSMENDER_MODEL_ID` | `ollama`, `llama3.2` | Default model configuration, created at start whenever the first workspace has none |
| `OPSMENDER_TIER` | 2 | Workspace default AI tier when the Config page has not set one |
| `OPSMENDER_SKILL_DEFINITION` | `./examples/SKILL.md` | Skill file used when no skill applies |
| `OPSMENDER_MCP_JSON_SYNC`, `OPSMENDER_MCP_CONFIG_PATH`, `OPSMENDER_MCP_JSON_ORG_ID` | off, `~/.opsmender/mcp.json`, unset | The `mcp.json` mirror |
| `OPSMENDER_MCP_SERVERS_JSON` | `[]` | Fallback MCP servers, used only when servers cannot be read from the database |
| `AUDIT_RETENTION_DAYS`, `AUDIT_ARCHIVE_*` | 90, archive off | Activity retention and archive |
| `OPSMENDER_RETENTION_ENABLED` | true | The six-hourly retention job |
| `OPSMENDER_SLA_POLLER_ENABLED`, `OPSMENDER_SLA_POLL_INTERVAL_DEFAULT` | true, 300 | The reliability check loop |
| `OPSMENDER_DEPLOYMENT_MODE`, `OPSMENDER_SERVICE_ROLE` | `monolith`, `api` when distributed | Which process runs start-up writes and schedulers; in a distributed deployment no app process records itself or stops AI sessions whose process is gone (a Tier 1 `opsmender run` still records its own process) |
| `OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS` | 30 | How often the AI session queue sweep runs, and with it a monolith's check for sessions whose process is gone |

Settings saved in the app:

| Where | Who | What it changes |
|---|---|---|
| Config page (`PUT /config`) | Admin | Workspace default AI tier, log level (applied at once and again at each start), alert grouping default |
| Workflow settings (`/api/v1/workflow-settings`) | Admin | Whether the AI session workflow runs and its node order; each save writes a `workflow_settings_update` entry, and an `admin_change` entry when it changes a value |
| Workspace notification settings | Admin | Notification de-duplication window, Slack incident channels |
| Security (`PATCH /admin/org/settings`) | Admin | Require MFA for local accounts |
| Storage & retention (`PUT /retention`) | Admin | Retention per category, or off |
| Workspace (`PUT /organizations/{id}`) | Admin | Name, slug and branding; a new slug changes the OIDC and SAML login and callback paths |

Every save in this table that changes a stored value writes an
`admin_change` entry.

*In the code:* `backend/config_loader.py` (`AppConfig.load`,
`resolve_deployment_config`), `backend/api/routes/config.py`
(`update_config`, `get_config`), `backend/api/routes/workflow_profiles.py`,
`backend/api/routes/organizations.py` (`update_notification_settings`,
`update_organization`).

## License and edition gates

There are none. No route, setting or page checks a license, plan or
edition; every feature described here is available in every install.
Settings switch a few things on or off, none of them a license check:
`OPSMENDER_ADVANCED_AUTH_ENABLED` only adds the Auth method column to
People, `OPSMENDER_ENABLE_API_DOCS` serves the API docs pages in
production, and `OPSMENDER_ENVIRONMENT` decides whether self-registration
stays open.
