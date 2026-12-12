# Auth Guide (default, single workspace, email + invite)

This is the default OpsMender auth model: one workspace, email + password, admin-issued invites, three roles (admin / operator / viewer). It's what 95% of self-hosted installs run on, and it's what a fresh `docker run` lands you in.

If you need **SSO (OIDC) or SAML**, those features are still in the product. They live in Settings for the single workspace so the default install stays simple. See [Advanced Auth Guide](advanced-auth-guide.md).

One instance runs one workspace. OpsMender creates it with the first account
and never creates a second. Workspace settings, invites and People actions
work only on your own workspace and its members; any other workspace or
person is "not found". To run several organizations, run several instances.

> **Companion guide:** [People Guide](people-guide.md) covers day-to-day People-page operations (invites, password resets, soft delete, etc.) in detail. This page is the conceptual auth model, who can sign in, how accounts are created, what changes when you opt in to advanced features.

---

## The default flow

1. **First admin** is created during install via two env vars (the "bootstrap admin" pattern). After this, public self-signup is closed.
2. **All other users arrive via invite.** Admins open `/dashboard/people` and create an invite for each user, choosing the role at invite time.
3. **Users accept invites** at a one-time URL, pick a password, and they're signed in.
4. **Admins manage users** from the People page: change role, deactivate, reset password, reset MFA, soft-delete.
5. **Roles gate behavior**: `admin` can do everything, `operator` can run incident response + change runtime state, `viewer` is read-only.

That's the entire default model. No tenant picker, no org switcher in the TopBar.

---

## Bootstrap admin (first-run setup)

On first start, when the users table is empty and both of these env vars are set, OpsMender creates the first admin user automatically:

```dotenv
OPSMENDER_BOOTSTRAP_ADMIN_EMAIL=admin@example.com
OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD=replace-me-on-first-login
```

After this row exists, public self-signup is closed: the only path to a new account is an admin invite.

If you skip the bootstrap env vars, the first user to register via `/register` becomes the admin (legacy escape hatch). Most production installs should set the env vars and never leave self-signup open.
Public registration asks only for email + password; OpsMender derives a
collision-safe username for compatibility with historical attribution.

---

## Roles

OpsMender ships three roles:

| Role | What they can do |
|------|------------------|
| **admin** | Everything: manage users + invites, change runtime config, configure MCP servers + skills, manage paging surfaces, view audit log, approve / reject Tier 1 actions, run incident sessions. |
| **operator** | Run incident sessions, approve / reject Tier 1 actions, change runtime config, manage MCP/skills/paging surfaces. Cannot manage users / invites. |
| **viewer** | Reads the Dashboard, the incident list and a summary of each incident (no timeline or comments), the On Call Schedule, Activity and their Inbox. Can't list or open AI sessions or the Paging, Memories, Reports and Analytics pages, though Activity shows each session's tool calls, the approval list its proposed actions, and a running session's live stream (chat included) and memories-used read answer for them; [What a Viewer sees](people-guide.md#what-a-viewer-sees) has the full list, including what a Viewer reads through the API. Cannot create incidents, run sessions, or change config. Never sees credential values: probe URLs and model endpoints show without user names, passwords or query strings, and MCP servers show only their name, state and variable names. Can't export the Activity log (admins and operators can). |

Role gating happens both in the UI (button visibility) and in the backend (`require_role()` dependency on every mutating route). The UI side is convenience; the backend side is the actual security boundary.

Roles are assigned at **invite time** by the admin. They can be changed later from the per-user detail page (`/dashboard/people/detail?id=…`).

---

## Sign-in surface

The default login page shows:

```text
Email
Password
[Sign in]
```

No SSO/SAML buttons until a provider is configured. No org switcher. No tenant picker.

The Register link only appears when self-signup is still open (i.e. no users exist yet). Once an admin exists, the link is hidden and that route returns 403.

## Sign-in protection

Failed attempts are limited, so passwords, MFA codes and one-time links can't
be guessed at speed:

- **An account from one address:** 5 failed attempts in 15 minutes block that
  address for that account until the oldest attempt is 15 minutes old. The
  person signing in from somewhere else isn't affected, so nobody can lock
  another user out just by knowing their username.
- **One address across accounts:** 100 failed attempts in 15 minutes block
  that address.
- Login and MFA verification count both. Registration conflicts,
  password-reset and invite links, and the SSO and SAML callbacks count per
  address, because no account is known yet.
- A blocked attempt gets `429 Too Many Requests` with `Retry-After`, even with
  the right password, and the page says how long to wait. Unknown usernames
  behave the same way, so the limit doesn't reveal which accounts exist.
- Reaching a limit writes one `sign_in_lockout` entry to the audit log
  (endpoint, scope, address and the account tried; never a password).

Settings: `OPSMENDER_SIGNIN_MAX_FAILURES` (5),
`OPSMENDER_SIGNIN_MAX_ADDRESS_FAILURES` (100) and
`OPSMENDER_SIGNIN_WINDOW_SECONDS` (900). `0` turns a limit off.

**Behind a reverse proxy**, set `FORWARDED_ALLOW_IPS` to the proxy's address,
so the app reads each client's address from `X-Forwarded-For`. Otherwise every
user appears to come from the proxy and shares its limits. Counts are kept in
memory on each replica, like the other rate limits: a restart clears them,
and with several replicas each counts separately. Guessing one account from
many addresses is left to strong passwords and MFA.

---

## Multi-factor authentication

Local accounts can enable TOTP from **Profile & Settings → Multi-factor
authentication**:

1. Scan the QR code or enter the manual key in an authenticator app.
2. Enter the current six-digit code.
3. Save the eight recovery codes shown after confirmation. Each works once and
   cannot be displayed again.

Future password logins pause at `/mfa-challenge` until an authenticator or
recovery code is verified. Disabling MFA also requires a current factor.

Admins can enable **Require MFA for this organization** in the same security
panel. Local users without MFA are sent to `/mfa-setup` after password login.
OIDC and SAML users continue to follow their identity provider's MFA policy.

### Resetting a user's MFA

Turning MFA off needs a current factor. Someone who lost their
authenticator, or whose MFA secret the server's key can no longer read
([troubleshooting](troubleshooting.md#8-stored-secrets-cannot-be-read-after-a-key-change)),
and has fewer than two unused recovery codes can't do it themselves. An
admin opens their page under **People** (**Manage**) and clicks **Reset
MFA**, shown while their MFA is on; the confirmation names them. Through
the API it is `POST /auth/users/{id}/reset-mfa`, sent with a signed-in
admin's session: an API token is refused (`403`), whatever its role.

- The stored secret, readable or not, and every recovery code are cleared.
  The user's password alone signs them in, and they can set MFA up again.
  Their old recovery codes never work again. Where MFA is required, the
  web app sends them to `/mfa-setup` at their next sign-in, as it does
  anyone without MFA.
- It doesn't sign them out or revoke their API tokens. If their sessions
  should end, also set a temporary password, which ends them at once (a
  password reset link ends them when it is used).
- The user is told in their Inbox (the bell), under the Account category:
  "Your MFA was reset", with the admin's username and the time in UTC.
  That is the only channel; no email is sent. A user who muted Account
  gets no notice, and Inbox quiet hours hold back only the live alert.
- One `mfa_reset` entry in the audit log names the admin and the user by
  id and records whether MFA was on, whether the secret could be read and
  how many unused recovery codes were removed. It never holds a secret, a
  recovery code or the stored value.
- Only a signed-in admin can reset (`403` for anyone else, team leads and
  API tokens included), only for someone in their workspace (`404`
  otherwise, and for a deleted account). Someone without MFA gets `409`
  and nothing changes.
- A reset followed by a temporary password lets an admin sign in as any
  other user, another admin included. Both steps are in the audit log, the
  user is told of the reset, and the temporary password stops their own
  password working.
- An admin can't reset their own MFA here (`400`); another admin can. An
  admin who lost their authenticator and has no recovery code left can
  still get back in:
  - from a session of theirs that hasn't expired
    (`OPSMENDER_JWT_EXPIRE_MINUTES`, 7 days by default), or with an admin
    API token they made: either can make someone else an admin, who signs
    in and resets theirs;
  - when only the key changed, by putting the old key back, or rotating
    the secrets with it.

  With one recovery code left they can sign in with it and do the same.
  OIDC or SAML sign-in is no way around it: it doesn't link an account
  with MFA ([Existing accounts](advanced-auth-guide.md#existing-accounts)).
  Without any of these there is no way back in through OpsMender: the
  bootstrap admin variables act only on an empty database, and the CLI
  has no command for MFA or users. Keep a second admin account, or your
  recovery codes.

---

## Inviting users

Default-mode invite flow (full details in [People Guide §4](people-guide.md)):

1. Sign in as admin → open `/dashboard/people` → click **Invites** tab.
2. **New invite** for one person, or **Bulk import** for a list.
3. Enter the recipient email + the role to grant on accept.
4. OpsMender returns a **one-time invite URL**. If SMTP is configured (see below), OpsMender also tries to email it; if not, copy the URL and deliver it however you want (chat, your own email, etc.).
5. The recipient opens the URL, picks a username + password, and is signed into OpsMender as the role you chose.

Invites are single-use and expire after **72 hours**. Lost or expired? Use the
**resend** action on a pending row. It revokes the old token and mints a fresh
one.

After sign-in, dashboard links use plain `/dashboard/...` paths. The instance
has one active workspace, so there is no org slug in dashboard URLs.

---

## Password resets

Admins reset other users' passwords from the per-user detail page:

1. `/dashboard/people` → click a user → **Reset password**.
2. OpsMender mints a one-time reset URL. If SMTP is configured the user gets an email; if not, copy the URL and send it manually.
3. The recipient opens the URL, picks a new password, and signs in.

Users cannot self-trigger a password reset in v1. It goes through an admin. This is the same "single break-glass channel" pattern as invites and matches the simple-by-default posture.

Changing or resetting a password signs out every earlier session: tokens
issued before the change stop working on the API and on the live incident and
notification streams. Someone who changes their own password from their
profile stays signed in, because the change hands them a fresh token.

---

## Optional SMTP delivery

SMTP is purely a delivery convenience. **The product works without it** because the one-time invite + reset URLs are always returned to the admin in the UI for manual delivery.

If you do want automatic email delivery:

```dotenv
OPSMENDER_SMTP_HOST=smtp.example.com
OPSMENDER_SMTP_PORT=587
OPSMENDER_SMTP_USER=opsmender
OPSMENDER_SMTP_PASSWORD=...
OPSMENDER_SMTP_FROM=opsmender@example.com
OPSMENDER_SMTP_USE_TLS=true
```

Also set this so links in emails point at the right host:

```dotenv
OPSMENDER_PUBLIC_BASE_URL=https://opsmender.example.com
```

The invite-created and reset-mint modals always tell you which delivery path happened: **Sent** / **Failed** / **Not configured**. SMTP failure is logged but never blocks the operation: the URL is always available.

---

## Soft delete vs deactivate

| Action | When to use | Reversible? |
|--------|-------------|-------------|
| **Deactivate** | User is on leave, has been suspended, or shouldn't be able to sign in right now. Their history stays clickable; they keep showing up in user pickers as inactive. | Yes: reactivate from the per-user page. |
| **Soft delete** | User has left the org. Login is blocked, sensitive fields are scrubbed, but historical attribution (audit entries, incident assignments, etc.) is preserved. | No. |

Soft delete has prerequisites that the People page walks you through (deactivated + zero roster memberships). The detail walkthrough is in [People Guide §6](people-guide.md).

---

## Optional SSO and SAML

OpsMender ships one env flag that exposes the optional SSO/SAML setup surface in
a fresh install:

```dotenv
OPSMENDER_ADVANCED_AUTH_ENABLED=false    # default
```

| Flag | When `true` |
|------|-------------|
| `OPSMENDER_ADVANCED_AUTH_ENABLED` | Settings surfaces the workspace **OIDC SSO** and **SAML** forms so an admin can wire up an IdP. |

The flag is a **visibility hint only**:

- The SSO/SAML runtime routes (`/auth/sso/...`, `/auth/saml/...`) work regardless of the flag.
- **An org with an already-configured SSO or SAML provider keeps its admin settings visible even when `advanced_auth_enabled=false`.** Settings never silently disappear when you flip a flag off. That's the explicit D-027 rule.

Set up details and operator flow live in [Advanced Auth Guide](advanced-auth-guide.md).

---

## Related guides

- [People Guide](people-guide.md): day-to-day People-page operations: invites, password resets, soft delete, troubleshooting matrix.
- [Advanced Auth Guide](advanced-auth-guide.md): SSO (OIDC), SAML, and custom-domain login behavior.
- [Getting Started](getting-started.md): first local boot and first login.
- [Administrator Guide](admin-guide.md): everything else: runtime config, MCP, integrations, models.
