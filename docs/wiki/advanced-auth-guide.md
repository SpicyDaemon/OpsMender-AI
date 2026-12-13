# Advanced Auth Guide (OIDC and SAML)

This guide covers OpsMender's optional identity-provider setup for the single
workspace: OIDC SSO, SAML 2.0, and custom-domain login behavior.

If you only need email + invite + password reset, use [Auth Guide](auth-guide.md)
and [People Guide](people-guide.md).

---

## Visibility Flag

The setup forms live in **Settings -> Workspace**. A fresh install can expose
them with:

```dotenv
OPSMENDER_ADVANCED_AUTH_ENABLED=true
```

The flag is only a setup visibility hint:

- Runtime routes (`/auth/sso/...`, `/auth/saml/...`) keep working regardless.
- If OIDC or SAML is already configured, Settings keeps showing the forms even
  when the flag is later turned off.
- The app still has one active workspace. There is no org switcher and no
  `/org/<slug>/dashboard/...` URL scope.

---

## Custom Domains

The workspace can register one or more hostnames under
**Settings -> Workspace -> Custom domains**. `GET /tenant/resolve` uses those
domains to show the workspace name, branding, and SSO/SAML login buttons before
the user authenticates.

Custom domains do not switch authenticated API context. Signed-in requests use
the user's `primary_org_id`, which points at the single workspace.

---

## OIDC SSO

OpsMender acts as an OIDC relying party. Common IdPs include Okta, Azure AD,
Google Workspace, Auth0, and Keycloak.

1. Set `OPSMENDER_ADVANCED_AUTH_ENABLED=true` and restart if the forms are not
   already visible.
2. Sign in as admin and open **Settings -> Workspace -> OIDC SSO**.
3. Fill in the discovery URL, client ID, client secret, scopes, claim names,
   default role, allowed email domains, and active toggle.
4. Register this redirect URI in the IdP:

   ```text
   https://{your-host}/auth/sso/{workspace-slug}/callback
   ```

Discovery URL examples:

| IdP | URL |
|-----|-----|
| Okta | `https://{your-domain}.okta.com/.well-known/openid-configuration` |
| Azure AD | `https://login.microsoftonline.com/{tenant-id}/v2.0/.well-known/openid-configuration` |
| Google Workspace | `https://accounts.google.com/.well-known/openid-configuration` |
| Keycloak | `https://{host}/realms/{realm}/.well-known/openid-configuration` |
| Auth0 | `https://{your-tenant}.auth0.com/.well-known/openid-configuration` |

Client secrets are encrypted at rest with Fernet. Set a dedicated
`OPSMENDER_SECRET_KEY` in production so JWT secret rotation does not invalidate
stored SSO secrets. The same key protects connector credentials, OAuth tokens,
MFA seeds and other stored secret material. If no dedicated key is set, OpsMender
derives it from `OPSMENDER_JWT_SECRET`. Keep the encryption key stable and backed
up. Changing the key alone cannot re-encrypt existing ciphertext: change it with
`opsmender rotate-secrets`, as [Rotating the secret key](#rotating-the-secret-key)
describes.

---

## Rotating the secret key

One key encrypts every secret OpsMender stores: connector credentials, sealed
chat channel values (Slack, Teams Workflows, Google Chat, EventBridge), the OIDC
client secret, MFA secrets, MCP server tokens and environment values, MCP OAuth
tokens and client secrets, the SMTP password and the voice provider's auth
token. It is derived from
`OPSMENDER_SECRET_KEY`, or from `OPSMENDER_JWT_SECRET` when
`OPSMENDER_SECRET_KEY` is not set. So a deployment without
`OPSMENDER_SECRET_KEY` changes its encryption key whenever it changes its JWT
secret. Both are read like every setting: from the process environment, then
from the env file, `.env` in the working directory or the file `--config`
names; a variable in the environment wins over the file. Under Docker Compose
the services load the env file into their environment. `--config FILE` applies
to every command, so the server started with `opsmender serve --config FILE`
and `check`, `run`, `doctor` and `rotate-secrets` with `--config FILE` all read
the key from that file, as they read the database address: run them with the
env file the server uses.

`opsmender rotate-secrets --old-key-env NAME` re-encrypts every stored secret
from the old key to the current one. `NAME` is the name of a variable that
holds the old key's text: the earlier value of `OPSMENDER_SECRET_KEY`, or the
earlier `OPSMENDER_JWT_SECRET` where `OPSMENDER_SECRET_KEY` was not in force.
It is looked up in the environment, then in the env file. The key is never an
argument and is never printed.

1. Back up the database.
2. Stop the app: every process of it, every role of a distributed deployment.
3. Set the new key where the app reads it. To move from the JWT secret to a
   dedicated key, set `OPSMENDER_SECRET_KEY` and keep the JWT secret: the old
   key is then the JWT secret.
4. Put the old key in a variable of the shell that runs the command, without
   writing it into the shell's history:
   `read -rs OLD_OPSMENDER_SECRET_KEY && export OLD_OPSMENDER_SECRET_KEY`.
5. Run the command where the app's settings are read, first with `--dry-run`:
   - From source: `uv run opsmender rotate-secrets --old-key-env OLD_OPSMENDER_SECRET_KEY --dry-run`
   - Docker Compose, app stopped and database running:
     `docker compose -f docker/docker-compose.yml run --rm --no-deps -e OLD_OPSMENDER_SECRET_KEY app python -m cli.opsmender rotate-secrets --old-key-env OLD_OPSMENDER_SECRET_KEY --dry-run`
   - Distributed Compose: stop `api`, `worker`, `scheduler` and `dispatcher`
     (`db` and `redis` keep running), then run the same command against
     `docker/docker-compose.distributed.yml` with the `api` service in place
     of `app`; every role reads the same `.env`.
   - Helm: the chart has no job for this. After the pods have restarted on the
     new key, run it in one of the release's pods, which carries the
     Deployment's environment: `kubectl exec -it deploy/<release>-opsmender -- bash`
     (the Deployment is named after the release alone when the release name
     contains `opsmender`), then steps 4 and 5 in that shell with
     `python -m cli.opsmender`. The app keeps running meanwhile, as the last
     paragraph of this section describes.

   The first line names where the current key and the old one came from:
   `OPSMENDER_SECRET_KEY`, `OPSMENDER_SECRET_KEY in <env file>`,
   `OPSMENDER_JWT_SECRET`, `OPSMENDER_JWT_SECRET in <env file>`, or, with no
   secret set anywhere, "the built-in development JWT secret (no
   OPSMENDER_SECRET_KEY or OPSMENDER_JWT_SECRET is set)". When you set
   `OPSMENDER_SECRET_KEY`, it must name it. In production the command
   refuses to rotate onto the built-in secret or the `.env.example`
   placeholder (spaces around it included), as the server refuses to start
   with them. Then come the counts
   per table: rewritten (the old key opens it, or an MCP server value still
   stored as entered, which is encrypted with the current key), already
   current (the current key opens it) and skipped (empty, or a chat channel
   value that is not encrypted).
6. Run it again without `--dry-run`. Everything is rewritten in one
   transaction.
7. Start the app and run `opsmender doctor`: its **Stored credentials** check
   says every stored secret can be read. Unset the old key's variable.

The command is safe to run twice, and after some credentials were entered again
by hand: a value the current key already opens is left as it is. A chat channel
value that is not encrypted (a platform whose values are not sealed) is left as
it is, not encrypted. A value neither key opens, written under a third key or
damaged, fails the whole run before anything is written, naming the table, the
row and the column, never the value: enter that credential again with the app on
the new key, or find the key that wrote it, then run the command again. It is
refused before anything is read when the variable is not set, is empty, is not
valid UTF-8 text or holds the current key, and an argument it cannot read is
refused without being repeated, in case it is the key. `--dry-run` reads,
counts and fails the same way and writes nothing; `--json` prints the counts as
JSON, while a refusal or a failure is still plain text on standard error; the
exit status is 1 on a refusal or a failure. Like every administrative
command-line change (`approvals approve`, `config model set`,
`mcp reload --apply`), the run is not recorded in the audit log.

An app still running on the old key cannot read what the command rewrote, and
anything it saves meanwhile is encrypted with the old key. On PostgreSQL the
command locks the rows it reads until it commits, so the app's write waits
instead of being overwritten, but it is still written with the app's key; a row
added after the command read its table is not in the run. In either case,
restart every process on the new key and run the command again: it rewrites only
what the old key still opens. An app already on the new key, as with Helm,
cannot read the old values until the run commits, and what it saves is already
current. SQLite has no row locks, so stop the app there.

### Upgrading with `OPSMENDER_SECRET_KEY` only in the env file

Earlier releases read `OPSMENDER_SECRET_KEY` from the process environment only.
An install outside Docker (from source or the binary) that wrote it only in its
env file therefore stored its secrets under the key derived from the JWT secret
(or from the built-in development secret where no JWT secret was set). Now the
file's key is in force. Nothing stored becomes unreadable:

- When the key in force is `OPSMENDER_SECRET_KEY` from the env file and a
  stored value does not open with it, the server and every command try the key
  derived from the JWT secret, the one in force before. New values are always
  written with `OPSMENDER_SECRET_KEY`. There is no such second try when
  `OPSMENDER_SECRET_KEY` is in the process environment (as under Docker
  Compose): that key was already in force there.
- `opsmender doctor`'s **Stored credentials** check counts the values that open
  only with that earlier key, as a warning separate from rows that cannot be
  read, and names the command that moves them.
- Back up the database first. On SQLite, stop the app while the command runs,
  as in [Rotating the secret key](#rotating-the-secret-key); on PostgreSQL it
  locks the rows it rewrites.
- Run it with the same configuration as the server, first with `--dry-run`:
  `opsmender rotate-secrets --old-key-env OPSMENDER_JWT_SECRET`. The command
  finds `OPSMENDER_JWT_SECRET` in the env file when the environment does not
  set it. The values under the earlier key count as rewritten.
- Where no JWT secret was set, the earlier key is derived from the built-in
  development secret, `dev-secret-change-in-production` (the default of
  `OPSMENDER_JWT_SECRET`, not the `change-me-in-production` placeholder of
  `.env.example`). It is public, not a secret. Put it in a variable and give
  that variable's name instead:
  `export OLD_OPSMENDER_SECRET_KEY=dev-secret-change-in-production`, then
  `opsmender rotate-secrets --old-key-env OLD_OPSMENDER_SECRET_KEY`.
- Run the rotation before you change `OPSMENDER_JWT_SECRET`. The earlier key is
  derived from the JWT secret as it is configured now, so a new JWT secret
  makes every value stored before the upgrade unreadable until a rotation is
  run with the old JWT secret's text as the old key.
- If you changed `OPSMENDER_SECRET_KEY` in the file before running it, run the
  rotation with the earlier `OPSMENDER_SECRET_KEY` as the old key: it rewrites
  the values stored under that key and, in the same run, those still under the
  JWT secret's key.
- Afterwards the doctor says every stored secret can be read, and the JWT
  secret's key opens nothing. Until then a value under that key is exactly as
  exposed as before the upgrade: anyone with the JWT secret can open it.
- The second try with the JWT secret's key stays for as long as
  `OPSMENDER_SECRET_KEY` comes from the env file. After the rotation nothing
  stored is under that key, but a value under it would still be read.

### MCP server tokens and environment values

Earlier releases stored an MCP server's token and environment values as
entered. They are now encrypted with the same key as every other stored
secret, in the columns `mcp_servers.token_encrypted` and `env_vars_encrypted`
(migration `5a2e9c1d7b40`). The upgrade needs no key and changes no value:

- The migration only adds the two columns. A value saved before it stays in
  `token` or `env_vars` and is read as it is, so every MCP server keeps
  connecting. Which column a value is in says whether it is encrypted, so a
  token that happens to begin like an encrypted value is never mistaken for
  one.
- When the server starts (the single process, or the `api` role of a
  distributed deployment) it encrypts those values with the key it reads
  with and empties the old columns, in one transaction. A server saved in
  the meantime is left as saved. Where it cannot (no key can be read, or the
  database refuses), it says so in its log and the values keep working as
  they are. A key rotation that meets such a value encrypts it with the
  current key and counts it as rewritten; `opsmender rotate-secrets` refuses
  to run without a real old key, so it helps only during a rotation.
- `opsmender doctor`'s **Stored credentials** check counts values still
  stored as entered, and names an MCP server whose values the key cannot
  open. Such a server is left out of AI sessions and its **Test** says why.
  The MCP Servers page marks it (the API's `token_unreadable` and
  `env_vars_unreadable`). While it is active, `opsmender check` and the
  doctor's MCP probe each name it as failed and exit with 1.
  Saving it, from the page too, asks for the values the key cannot open
  unless you enter them again or remove them (**Remove the stored token**
  and **Remove the stored environment values** in its edit dialog, or the
  API's `clear_token` and `clear_env_vars`), so a save
  made for something else does not lose values that putting the old key
  back would recover. The mcp.json reconcile keeps such a value when the
  file does not set it, leaving the server unchanged and reporting it, and
  replaces it with the file's otherwise, which its log and `opsmender mcp
  reload` report.
- With `OPSMENDER_MCP_JSON_SYNC` on, each save or removal of an MCP server
  writes every server to `mcp.json` as it is stored, except one whose
  environment values cannot be read: that server keeps its entry as the
  file holds it, written when its values could be read, with them in
  plain text, or is left out when the file has no entry for it. The log
  names it each time and says which. A start then applies that entry as
  any other: its environment values replace the unreadable ones, which
  makes the server readable again even when the key that saved them is
  lost, unless its token cannot be read either and the entry sets none.
  While its values cannot be read the server cannot be saved from the page
  or the API without entering or removing them, so its entry falls behind
  only if the file was changed by hand, was not written since the server
  last changed, or, when the mirror is not pinned to one workspace with
  `OPSMENDER_MCP_JSON_ORG_ID`, holds another workspace's server of the
  same name. A server left out is kept as stored by a start. When the
  file cannot be parsed, nothing is written while such a server needs its
  entry. `opsmender mcp export` does the same, names each such server and
  exits with 1; when one has no entry to keep, it writes nothing. A server
  whose token alone cannot be read is written as before; the export never
  writes a token from the database, though a kept entry is copied with
  whatever you wrote into it (the reconcile reads a token from an entry's
  `Authorization` header or `opsmender.token`). `opsmender mcp reload
  --prune` never deletes a server while its stored values cannot be read:
  it names it and exits with 1. Once they can be read again, a server the
  file does not list is pruned like any other, so save any server or run
  `opsmender mcp export` first to write it back into the file. Each write
  of the file, after a save or a removal or by `opsmender mcp export`,
  goes to a temporary file beside it that only its owner can read and
  then replaces it, so the file becomes readable by its owner only and a
  write that fails leaves it as it was. A file mounted on its own, or in
  a folder that refuses a new file, is written in place instead, not
  atomically, and the log says so: it is made readable by its owner only
  first where the system allows (a file another account owns keeps its
  mode, and the log says that too), and a write that fails there can
  leave it truncated, as before. Run `opsmender mcp export` as the
  account the app runs as: a file the command replaces belongs to the
  account that runs it, so one replaced by another account (root in the
  container while the app runs as another user, for example) can no
  longer be read by the app.
- Stop every process of the earlier release, every role of a distributed
  deployment, before the new release's server or `api` role starts. Once it
  has started, a process of the earlier release still running finds no token
  and no environment for each MCP server and connects without them, until it
  is replaced. A token or environment cleared from such a process comes
  back, because the new release then reads the encrypted copy. Do not edit
  MCP servers until every process runs the new release. Helm (a rolling
  update by default) and
  the cloud deployments under `deploy/cloud` (new revisions start beside the
  old) run both releases side by side for the length of the rollout: expect
  MCP servers to connect without their token and environment from the old
  pods or tasks during it. [Upgrading](../../README.md#upgrading) gives
  each deployment's way to stop the earlier release first.
- Without `OPSMENDER_SECRET_KEY`, the key is derived from
  `OPSMENDER_JWT_SECRET`. Changing the JWT secret now makes MCP server tokens
  and environment values unreadable too (before, stored as entered, they were
  not affected). To change it, set the new JWT secret, then run
  `opsmender rotate-secrets --old-key-env NAME` with the old one in the
  variable NAME, as [Rotating the secret key](#rotating-the-secret-key)
  describes.
- `alembic downgrade` to the release before opens every encrypted value with
  the key in force where it runs, as the server reads it, and puts it back
  as entered, where an older server reads it. If that key cannot open one,
  the downgrade stops before changing anything and names the MCP server: run
  it with the server's configuration, or enter that value again first. A
  value cannot be put back without its key. An older server started on the
  upgraded database without the downgrade finds no token or environment for
  any server whose values are encrypted, which after one start of the new
  release is every server, and connects without them. Run the downgrade
  with the new release's image (or code), which holds the migration.

---

## SAML 2.0

OpsMender acts as a SAML SP. IdP metadata can be supplied as a URL or pasted raw
XML.

The assertion consumer stores accepted assertion IDs until they expire. A
second use of the same signed assertion is rejected, including when requests
reach different app workers.

First configure the global SP keypair:

```dotenv
OPSMENDER_SAML_SP_CERT=<base64-encoded PEM cert>
OPSMENDER_SAML_SP_KEY=<base64-encoded PEM private key>
# Optional; defaults to https://{host}/auth/saml/{workspace-slug}/metadata
OPSMENDER_SAML_SP_ENTITY_ID=
```

Generate a self-signed keypair with:

```bash
opsmender saml gen-sp-keys --cn opsmender-sp --days 3650
```

Then open **Settings -> Workspace -> SAML** and configure metadata, attribute
mapping, default role, allowed domains, signature requirements, and active
state.

The IdP admin needs:

- **ACS / Reply URL:** `https://{your-host}/auth/saml/{workspace-slug}/acs`
- **SP metadata:** `https://{your-host}/auth/saml/{workspace-slug}/metadata`

Deferred features:

- SLO (Single Logout)
- Encrypted assertions

---

## Login Flow

When a custom domain resolves to the workspace and a provider is active, the
login page shows the matching **Sign in with {Workspace}** button. On an
unregistered host, the email field can still discover matching OIDC/SAML
providers through `POST /auth/sso-hint`.

Local email/password login remains available for break-glass admins.

### Existing accounts

OIDC and SAML sign-in find the account by the email the provider signs in.
An unknown email gets a new account with the provider's default role. An
account that already signs in through single sign-on (an auth method that
starts with `oidc:` or `saml:`) signs in as before, also through the other
protocol or after the workspace slug changed; its auth method then names
the provider it came through, and no entry is written. A sign-in that goes
ahead, a link or not, also adds an account that isn't a member of the
workspace to it, as before.

Any other account, in practice a local one, is linked to the provider: it
keeps its role and its password, and People shows the provider as its auth
method from then on. One `sso_account_linked` entry in the audit log names
the account by id and records its earlier and new auth method (for example
`local` and `oidc:<workspace-slug>`), in the same transaction as the link.
The user is told in their Inbox, under the Account category; a user who
muted Account gets no notice, and the entry is still written. An MFA setup
the account started and never confirmed is removed by the link, and an
SSO account can't confirm one.

An account with MFA turned on is not linked. The sign-in is refused
(`403`, "This account is protected by MFA, so single sign-on can't link
it.") and nothing about the account changes; otherwise whoever can change
the provider settings could sign in as any user without their second
factor. To make the account linkable, its owner signs in with their
password and turns MFA off under **Profile & Settings**, or an admin
resets its MFA from People
([Resetting a user's MFA](auth-guide.md#resetting-a-users-mfa)), which is
audited and told to the user. The next sign-in through the provider then
links it.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| OIDC/SAML forms are not visible | `OPSMENDER_ADVANCED_AUTH_ENABLED=false` and no provider exists yet | Set it to `true` and restart. |
| Existing provider settings disappeared | Should not happen | Check `/config` for `sso_configured` / `saml_configured` and verify the DB row exists. |
| Login page does not show the provider button | Host is not registered or provider is inactive | Add the host under Custom domains, then verify `GET /tenant/resolve`. |
| SSO callback returns 403 | Email domain is rejected | Check the provider's allowed email domains. |
| OIDC or SAML sign-in returns 403 "This account is protected by MFA" | The account has MFA and doesn't sign in through single sign-on yet | Its owner turns MFA off, or an admin resets its MFA from People; see [Existing accounts](#existing-accounts). |
| SAML validation fails | Clock skew or wrong SP cert | Verify host time and the IdP's configured certificate. |
| Rotating JWT secret broke stored-secret decrypt | Secrets used the old derived key | Run `opsmender rotate-secrets` with the old JWT secret in the variable it names ([Rotating the secret key](#rotating-the-secret-key)); setting a dedicated `OPSMENDER_SECRET_KEY` at the same time keeps the next JWT change from doing this. Without the old key, enter the credentials again and re-enroll MFA. |

---

## Related Guides

- [Auth Guide](auth-guide.md) - default email + invite flow.
- [People Guide](people-guide.md) - invites, password resets, soft delete.
- [Administrator Guide](admin-guide.md) - runtime config, MCP, integrations,
  models.
