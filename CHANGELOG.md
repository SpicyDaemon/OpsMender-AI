# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A product behavior reference in the wiki
  (`docs/wiki/product-behavior.md`). It says what the product does at each
  action and event and what result to expect: who may do it, the steps in
  the order the product performs them, what you should see afterwards, and
  every case in which it is refused, with the exact response. Flow charts
  show the flows that branch. It has an overview and three parts: alerts,
  incidents and paging; AI sessions, approvals and what the AI may do;
  signing in, people and administration. It is written from the code, not
  from the guides, and describes the product as it is, including where two
  ways of doing the same thing behave differently. No product change.
- `opsmender doctor` now shows the evidence for what it finds. Every server
  process keeps a copy of its log in `opsmender.log` beside the audit log
  (`opsmender-api.log` and so on for each role of a distributed
  deployment), at the level the Config page sets, without HTTP access
  lines. uvicorn's own records are in it too (from the app's start on when
  the app is built before uvicorn sets up its logging, as
  `scripts/dev_server.py` does), and a production start the guard refuses
  is in it as "Startup refused". In the copy a URL loses its user and
  password, also one that holds an `@`, and everything past its host;
  SQL parameters, query tokens, authorization and cookie headers,
  any value after a name that ends like a secret's (`client_secret=`,
  `PGPASSWORD=`, `jwt_secret='...'`, at any length), quoted JSON fields
  with such a name and strings shaped like keys and tokens are masked;
  control characters are written as escapes, and a record's later lines
  are indented so a logged message cannot pass for a record. The console
  keeps the full records. The file, and its directory when the server
  creates it, are readable by their owner only. The file is rotated at
  5 MiB with two older copies kept, `OPSMENDER_LOG_FILE` moves it, and
  `off` keeps the log on the console only. A server that cannot open or
  write the file says so once and logs to the console only until it
  restarts; a record that cannot be formatted is reported as Python's
  logging reports it, and the file carries on. A database URL that cannot
  be read is named by its error's type only, so the startup traceback no
  longer quotes part of it. The doctor lists the warnings and errors of
  the last 24 hours from its own log, its two older copies and the other
  roles' logs beside it, newest last, a repeated message once with its
  count, leaving out a record stamped more than five minutes ahead; a file
  too large to read whole is read from its end, and the doctor then says
  from when its records begin. `--logs N` prints the last N lines of each
  log (N at least 1). The doctor now also reports the configuration it
  read, and whether the production startup guard accepts it, each refusal
  and warning on its own line, so the JWT secret check no longer fails on
  the placeholder as well; on SQLite, which `opsmender serve` runs in
  development, only the refusal of a database that is not PostgreSQL
  becomes a warning. It names the database it checked (without its user
  or any part of its password), the type of a connection error, and a
  database that has not answered in 10 seconds, and says whether the
  schema is at this build's newest migration. When the database does not
  answer, the checks that read it are skipped in one line instead of
  failing one by one, and a configuration that cannot be loaded is
  reported as a failed check, with the log, found through the env file
  the loader read, still shown. A check that fails on an error shows the
  error's type and the first line of its message. Its output is ASCII
  only, with control characters shown as escapes. The masking is pattern
  matching; troubleshooting lists what it misses and the file's other
  limits.
- Three connector actions an approval can now ask for. Statuspage
  `update_incident` posts an update to an incident of the configured page,
  with a new status (investigating, identified, monitoring, or resolved to
  close it) and an optional body; Jira `public_comment_issue` adds a
  comment the customer of a Jira Service Management request sees (an
  ordinary comment on any other project), while `comment_issue` stays
  internal; Terraform Cloud `create_run` queues a run that plans and then
  waits for confirmation, with auto-apply off, whose `run_id` a later
  `apply` confirms once the run is planned (`plan` stays speculative). All
  three are destructive and always ask an operator; the Statuspage and Jira
  actions are marked customer-facing. As with the other pinned actions, the
  target is read before anyone is asked. The Statuspage approval names the
  page, the incident, its current status and whether subscribers will be
  told (only with `deliver_notifications` true, sent as false otherwise);
  an incident of another page, a resolved one (OpsMender does not reopen
  it), a scheduled maintenance, an update with the same status and no
  body, or an incident whose status changed since, is refused. The Jira
  approval names the issue's summary and project, and the comment goes to
  the issue id read then. The Terraform approval names the workspace, its
  organization, whether it is locked and its current run; a workspace
  outside the connector's organization is refused, and so, as a safeguard,
  is one whose own auto-apply setting is on or not reported (the run asks
  Terraform not to apply by itself, but that every Terraform Enterprise
  version honours this is not confirmed), when asked and again before the
  run is queued. A queue refused with 401 or 403 names the organization
  token, which cannot start runs. A Statuspage update is at most 20,000
  characters, a Jira public comment 32,767 UTF-16 code units (an emoji
  counts twice) and a Terraform run message 2,000 characters.
- `opsmender rotate-secrets --old-key-env NAME [--dry-run] [--json]`
  re-encrypts every secret the database stores from the old secret key to
  the current one, in one transaction: connector credentials, sealed chat
  channel values, the OIDC client secret, MFA secrets, MCP OAuth tokens
  and client secrets, the SMTP password and the voice auth token. `NAME`
  is a variable holding the old key's text (the earlier
  `OPSMENDER_SECRET_KEY`, or the earlier `OPSMENDER_JWT_SECRET` where none
  was set); no key or stored value is ever printed. It counts per table
  the values rewritten, already current (left as they are, so a second
  run or a run after credentials were entered again by hand is safe) and
  skipped (empty, or a chat channel value that is not encrypted, which it
  does not encrypt). A value neither key opens fails the run before
  anything is written, naming its table, row and column. It is refused
  when the variable is not set, is empty, is not UTF-8 text or holds the
  current key, and in production when the current key comes from a
  placeholder JWT secret; an argument it cannot read is refused without
  being repeated.
  Its first line names where the current key came from.
  `--dry-run` reads and fails the same way and writes nothing. With
  `--config FILE`, it and `opsmender doctor` now read the key from FILE,
  as the database address and `serve --config` do; the doctor read it
  from `.env` or the built-in development secret. The doctor's "Stored
  credentials" check reads the same list of stored secrets, so it also
  names the SSO, email and voice settings, an MFA enrolment by the user's
  email and MCP OAuth tokens by the server's name when the key cannot
  open them, and its summary counts stored secrets instead of connectors
  and chat channels. The Advanced Auth Guide gives the steps, and what a
  server still running on the old key does meanwhile.
- The design audit (`scripts/design_audit.mjs`) now also signs in as an
  Operator and a Viewer and opens, as each, the administrator's dashboard
  pages plus Analytics and the Routing Summary and Notification Channels
  tabs of Paging Notifications, at one desktop viewport. A request of any
  method, or a WebSocket handshake, that the app answers with 401 or 403
  while a role's page loads is listed by role, page, method, path (without
  its query string) and status, and fails the audit. The app is the base
  URL, the API address the sign-in was sent to, and the same port on
  localhost, 127.0.0.1 or [::1]; other sites are not judged, nor are 404
  and 5xx answers, a WebSocket closed after it opened, or an answer that
  comes after the page has settled (about 9 s). A page the role guard
  keeps from the role is listed as access denied. The audit fails when a
  role's sign-in errors, is throttled or gets no answer, when a role signs
  in as another role, must change its password, must set up MFA or is
  asked for an MFA code, when reading the signed-in user fails or takes
  over 10 s, and when a role's page ends anywhere but its own address (for
  example on the sign-in page after the session ended), unless the
  administrator's pass ended there too and it is not a sign-in page. The
  demo seed's operator and viewer sign in by default;
  `OPSMENDER_OPERATOR_EMAIL`, `OPSMENDER_OPERATOR_PASSWORD`,
  `OPSMENDER_VIEWER_EMAIL` and `OPSMENDER_VIEWER_PASSWORD` name others. A
  role whose sign-in is answered 401 (no such user, wrong password) is
  listed as NOT RUN and does not fail the audit. The administrator's pass
  is unchanged.
- Terraform Cloud `discard_run` discards a run that waits for confirmation
  and is not to be applied, such as one `create_run` queued, so it is
  never applied. Like `apply`, it is destructive and always asks an
  operator, and the approval names the run and its workspace by id and
  name, read before anyone is asked. A run of a workspace outside the
  connector's organization is refused, and the run is read again before
  the discard, which is refused for a run of another workspace than the
  approval showed. Whether a run can be discarded is Terraform's own
  `is-discardable` flag, read both times: a run Terraform does not report
  as discardable is refused, naming its status. A run still waiting for
  its turn may be refused this way; such a run is handled in Terraform
  itself, as Terraform allows. The comment is text of at most 2,000
  characters. The result says the discard was queued; a refusal (HTTP
  401, 403, 404 or 409) says the run was not discarded, and a server
  error, a timeout or a lost connection says whether it was is not known,
  to be read with `get_run`.
- The deploy notes now say how to upgrade to a release whose CHANGELOG
  says to stop every process of the earlier release first, as the one
  that stores MCP server tokens and environment values encrypted does
  (under Security). The README's new Upgrading section says what goes
  wrong while both releases run (MCP servers used from an earlier process
  connect without their token and environment values, and an MCP server
  edited meanwhile can lose the edit; with `OPSMENDER_MCP_JSON_SYNC` on,
  such an edit can make the new release's next start remove the stored
  environment values of every server in `mcp.json` whose entry has none,
  tokens kept; nothing else stored is lost) and gives
  the steps for Docker Compose, the distributed Compose file and the
  binary. The Helm chart's README and each recipe under `deploy/cloud`
  give that platform's way, with a way back: take the Deployment's
  replica count to zero first, scale the ECS service to zero and wait for
  its tasks to stop, deactivate the Container Apps revision and wait for
  its replicas to go, set the Cloud Run instance count to zero, or stop
  every OCI instance when there are several. The ways back say that once
  the new release has started, the earlier one finds no MCP token or
  environment values until `alembic downgrade` is run with the new
  image, as the Advanced Auth Guide now says for every server. None of
  the steps has been tried on a live platform. The Helm chart and the
  recipes themselves are unchanged.
- An admin can reset a user's MFA, for someone who lost their
  authenticator, or whose MFA secret the server's key can no longer read,
  with too few recovery codes to turn MFA off themselves. A person's
  People page shows **Reset MFA** while their MFA is on, and asks first,
  naming them (`POST /auth/users/{id}/reset-mfa`). The reset clears the
  stored secret, readable or not, and every recovery code, so their
  password alone signs them in and they can set MFA up again; where MFA
  is required they are asked to at their next sign-in. It does not sign
  them out or revoke their API tokens. They are told in their Inbox, under
  Account, who reset it and when. One `mfa_reset` audit entry names the
  admin and the user by id and records whether MFA was on, whether the
  secret could be read and how many unused recovery codes were removed,
  never a secret or a code. Only a signed-in admin can reset: an API
  token of any role is refused (HTTP 403), since a reset and a temporary
  password together sign anyone in without their second factor. Only for
  someone in their workspace, and not their own MFA (HTTP 400); someone
  without MFA gets HTTP 409 and nothing changes. `GET /auth/users/{id}`
  now says whether MFA is on when an admin asks.
- The kinds API (`GET /integrations/kinds`) now lists the other names a
  required credential is taken under, so an API client can find out what
  the required-credential check accepts. Each credential field carries
  `read_order`: each name the check takes alone for it, in the order the
  kind's adapter reads them, the field's own name included, for example
  `["token", "access_token"]` for GitLab's token and
  `["access_token", "token"]` for Azure DevOps' token, or an empty list
  when only its own name counts. It is read from the table the check
  uses. Of the names set, the first listed is the one judged, so it must
  hold the credential, and request headers listed in a Kubernetes token's
  place must carry one. Ansible's username and password, which the check
  takes together under the token method when no token is set, are not
  listed. A GitHub App's App ID, Installation ID and Private key each
  list `installation_token` first: a cached installation token alone is
  accepted, but it expires within the hour and is not renewed. Nothing
  else in the answer changes, and only an admin reads it, as before. While
  a connector's kind, sign-in method and address stay the same, the
  connector form no longer asks again for a required credential that the
  connector keeps under another name in that field's `read_order`, unless
  the form shows that name as a field of its own: a GitHub App kept with
  only an installation token is still asked for its keys.

### Changed

- A connector is now refused while a credential its sign-in method
  requires is empty, as a required setting already is. Breaking for API
  clients: a new connector, and an update that changes its kind or
  sign-in method, is refused with one message naming the empty
  credentials, never a value, for example "Custom HTTP needs these
  credentials: Request headers." for the Custom headers sign-in method
  with no headers or an empty object; such a connector used to be saved,
  and only the connector form asked for them. An update is judged on the
  credentials the connector will hold after it. Renaming, enabling or
  disabling a connector saved without one still works. An update that
  keeps the sign-in method is not checked, so clearing a required
  credential there is still saved. Only the names the sign-in method lists
  count: a credential sent under another name an adapter also reads (an
  `access_token` for a token, a `token` for an API key, a Kubernetes token
  under the Custom headers method, a GitHub App's cached installation
  token alone) is refused; send it under the listed name or choose the
  sign-in method that lists it. Confluence's account email is no longer
  required for a token, as Jira's is not: a Server or Data Center token
  needs none, and the form no longer asks for it on Cloud, where Test and
  every call still refuse a token without it, with the reason.
- The check that refuses a connector while a required credential is
  empty now also counts the other names its adapter reads in place of a
  listed credential, so a working setup an API client saved before is not
  refused: for example an `access_token` for a GitLab token, a `token`
  for an API key or a Jenkins password, Google's `service_account_email`,
  a Kubernetes token under the Custom headers sign-in method or request
  headers that carry a credential under the token method, a GitHub App's
  cached installation token alone, and an Ansible username and password
  under the token method. A credential is judged as the adapter reads it:
  of the names set, the first in the adapter's order is the one it uses,
  so that one must hold a credential, and a listed token of only spaces
  is refused even with an `access_token` beside it. A connector with
  nothing its adapter can use is still refused, and the message still
  names the credentials the form asks for. An update that moves a
  connector to another address, or changes its kind or sign-in method,
  takes these names too when its credentials are entered again: for
  example a GitLab connector changed to Gitea with an `api_token`.
- The example plan the plan prompt shows names no tool. It was one action
  of a cluster's tools, `get_pods` with a `namespace`, whatever tools the
  session had, so a session whose tools come from a compute, storage or
  database server, or from an integration connector, was shown a tool and
  an argument it does not have. The example now shows a plan's shape with
  each part in angle brackets (`<one of the available tools>`, `<an
  argument that tool lists>`), as JSON and nothing else. A model that
  copies it as it is plans a name the tier gate refuses as not a tool's
  name, so nothing is called. A session without a tool is still shown an
  empty plan.
- At Tier 1 (Approval Required) a session's later planning round may now
  ask an operator. A later round used to run only reads, so a session that
  found the cause in what it read could not ask for the change that fixes
  it and could only name it as a next step. Now a change, or a read that
  needs an approval, proposed in a later round is put to an operator as in
  a first plan and runs only if approved; rejecting, redirecting and expiry
  work as in a first plan. Because that plan is written from tool output,
  the request is marked "Written after reading tool results" on the
  Approvals page, the session page and the incident's session panel, with
  the calls the session had made and their recorded outcomes; it names any
  call whose result or error text addresses the assistant, and any request
  an operator already rejected in the session. The chat approval list, the
  Inbox notification and `opsmender approvals list` (as `from=tool_results`)
  say the same in a line, and the approvals API and the session stream
  return the record as `evidence`. A change the Skill would
  run at Tier 1 without asking is still not run in a later round. Tiers 0
  and 2, and a Tier 1 session with no approval service, are unchanged: a
  later round there runs only reads and asks nobody. Adds the nullable
  `approval_requests.evidence` column (migration `b6c7d8e9f0a1`).
- The incident list's default request and its counts by status and
  severity no longer read every incident. Two indexes on the incidents
  table serve them: `ix_incidents_org_updated_created` (workspace, last
  update, creation) gives the list's page in its order, and
  `ix_incidents_org_status_severity` (workspace, status, severity) holds
  every column of the counts, which are read from the index alone.
  Measured with 50,000 incidents in one workspace, the two statements of
  the dashboard's request took 4.2 ms instead of 18.7 ms on PostgreSQL,
  and 2.7 ms instead of 35 ms on SQLite. A filtered request whose few
  matches are all old, such as the dashboard's request for the "Critical,
  open" card when one to three critical incidents are open and all are
  old, can still read every incident of the workspace on PostgreSQL, at
  about its earlier cost. On SQLite a search, a source, service or team
  filter, or a report, that matches few of a large workspace's incidents
  now reads them through an index, and some are slower: a search that
  matches nothing took 182 ms instead of 134 ms, and the response report
  of 30 days 31 ms instead of 16 ms. Each new incident and each change of
  one also writes the two indexes (on PostgreSQL, a change of an
  incident, which always moves its last update, also adds an entry to its
  other indexes). Migration `66f330764b86` creates them and changes no
  row; on PostgreSQL the incidents table takes no writes until the
  upgrade commits, and reads go on. The downgrade drops them. A SQLite
  evaluation database created before this release does not get them at
  `opsmender serve`.

### Fixed

- Azure DevOps `get_file` without a ref now reads the repository's
  default branch, as Bitbucket's does, instead of a branch named `main`:
  it reads the repository first and takes the branch its `defaultBranch`
  names. An empty repository names none, so the read fails saying the
  repository may have no branch yet; any other failure of that read is
  named as the default branch read, except a rejected credential, which
  reads as in every action. The arguments are checked before any request,
  and a ref given is read as before, with no other request. The
  Kubernetes `delete_pod` now takes a pod's owner for Kubernetes' own
  ReplicaSet, StatefulSet, DaemonSet or ReplicationController only when
  the owner's `apiVersion` names that kind's own API group (`apps`, or
  `extensions` where ReplicaSet and DaemonSet were served before it; the
  core group `v1` for a ReplicationController), so an operator's kind of
  the same name in another group, such as `apps.kruise.io/StatefulSet`, is
  refused like any other owner kind OpsMender does not know, and the
  refusal names it with its group.

  Breaking: Azure DevOps `get_file` without a ref makes one more request
  and fails where no default branch can be read, where it used to try
  `main`. A pod owned by a kind named like a built-in one in another API
  group is refused until an admin lists it under **Owners that replace
  their pods** (`apps.kruise.io/StatefulSet`, or the bare kind for any
  group), and so is a pod whose owner reference has no `apiVersion` of
  the kind's own group (the API server always writes one).
- An MCP server whose stored token or environment values this server's
  secret key cannot open is now shown as such. The MCP Servers API marks
  it with `token_unreadable` and `env_vars_unreadable`, for everyone who
  sees the server and never with a value. The page says so in its row,
  and its edit dialog gives the way out: enter the values again, put back
  the key that saved them, or move them with `opsmender rotate-secrets`.
  The dialog can remove the stored environment values after a
  confirmation (the API's `clear_env_vars`), and with them a token that
  cannot be read either; a readable token stays. `opsmender check` names
  such a server as failed, with that way out, and exits with 1; before,
  it left it out and could report "All servers reachable" or "No MCP
  servers configured". The mcp.json reconcile, at startup and in
  `opsmender mcp reload`, no longer stops on such a server's token or
  drops its environment values when the file does not set them: a value
  the file does not set is kept, the server is left unchanged and
  reported as an error, and the other servers are applied; a value the
  file sets replaces it, and the log and `mcp reload` say so (a dry run
  says it would be).
- The doctor's MCP probe now names each active MCP server whose stored
  token or environment values this server's secret key cannot open, as
  `opsmender check` does: a failed line naming the server and what cannot
  be read, with the same way out, never a value, and without connecting
  to it. It left such a server out, and said "No active MCP servers
  configured" when no other active server could be read. Readable servers
  are probed as before, an inactive server is still left out, and the
  Stored credentials check still lists the row as a warning.

  Breaking: `opsmender doctor` exits with 1 while an active MCP server's
  stored values cannot be read, where it exited with 0.
- A save of an MCP server from the MCP Servers page now keeps its stored
  bearer token. The page has no token field, and every save from it sent
  `clear_token`, so saving any change there removed, without a word, a
  token set through the API or by an `Authorization: Bearer` header in
  the mcp.json file (applied at a server start with
  `OPSMENDER_MCP_JSON_SYNC` on or by `opsmender mcp reload --apply`; the
  page's **Import from JSON** does not read headers). A save now sends no
  token and the server keeps the stored one, so after a URL change it is
  sent to the new address, as an API save always did. The edit dialog
  says when a token is stored and offers **Remove the stored token**,
  which removes it after a confirmation (the API's `clear_token`).

  Breaking: a page save of a server whose stored token the server's key
  cannot read is now refused (HTTP 400), as the API refuses it, where it
  removed the token; remove it in the dialog, put back the key that saved
  it, or set a new one through the API or the mcp.json file.
- SSO, email and voice no longer fail with HTTP 500 or an uncaught error
  when the server's secret key cannot open their stored secret (the OIDC
  client secret, the SMTP password or the voice auth token), as after a
  key change before `opsmender rotate-secrets`. SSO sign-in, at its start
  and at its callback, now answers 503 "Single sign-on is not available.
  Contact an administrator.", signs nobody in, offers no other sign-in in
  its place and is not counted by the sign-in lockout; it answered 500
  with "Failed to decrypt secret". The email and voice settings pages
  load, and their **Test** says "The stored SMTP password cannot be read
  with this server's secret key" (or "voice auth token") and how to get
  out. Saving the SSO, email or voice settings without entering that
  secret again answers 400 and changes nothing, instead of keeping in
  use a value the server cannot open; saving a new one works. A save
  that turns SSO or calling off needs no secret and keeps the stored one
  as it is, as before, so turning calling off still sends SMS and voice
  pages through the environment's account where one is set. A password
  reset or an invite still returns its link and says why no email was
  sent; a scheduled report records the cause as its last error, without
  a traceback; a page or a staged notification by SMS or voice call is
  recorded as a failed delivery with the cause; the channel availability
  My Routing reads answers SMS and voice unavailable, and its test names
  the cause; a responder request's email is skipped. The server log
  names the stored secret, its workspace, `opsmender doctor` and
  `opsmender rotate-secrets --old-key-env NAME`, never the secret. A
  server with no key configured at all still fails as before.
- The Settings page now says when the saved SMTP password, voice auth
  token or OIDC client secret cannot be read with this server's secret
  key, before a **Test** or a save is tried. The settings reads carry
  `password_unreadable`, `auth_token_unreadable` and
  `client_secret_unreadable`: true only while a secret is stored and the
  key cannot open it, with calling or SSO turned off too, never with a
  value, and only for admins, who alone read these settings. **Email /
  SMTP**, **Calling and SMS Settings** and the OIDC part of **Single
  sign-on (SSO)** then show a notice that a **Test** (or SSO sign-in)
  fails and a save needs the secret entered again, with the way out the
  MCP Servers page gives: put back the key that saved it, or run
  `opsmender rotate-secrets --old-key-env NAME`. The password and token
  fields read "Cannot be read: enter it again" instead of "Saved (leave
  blank to keep)" and "••• configured", and the client secret's label
  says so instead of "(saved)". What a save or a **Test** does is
  unchanged.
- A workspace with two model configs marked default no longer makes a
  session page answer 500. A database where the server started before
  `scripts/seed_demo.py` ran held two: the config the server made from its
  env settings at startup, and the seed's "Claude Sonnet (default)". Every
  place that reads the default (the session page, starting and running an AI
  session, chat replies, alert intake, Skill Studio and the Models page's
  first-run status) now takes an enabled one first, then the earliest
  created, then the lowest id; a single default is used as before, even when
  disabled. The seed makes its own config the only default, keeping the
  server's config as another one, and any other code that writes a new
  default config (the server's startup config, the development seed) clears
  the others in its workspace, as choosing a default already did. Nothing
  changes a stored row on its own, so a database seeded that way before this
  release keeps both: the server uses the startup config, created first,
  while the seed's running and awaiting-approval sessions stay on "Claude
  Sonnet (default)". `opsmender doctor`'s new "Default model" check names
  such a workspace, its configs and the one in use. Choosing a default
  clears the others: the Default button on the Models page, shown on a
  config not marked default, or `POST /models/configs/{id}/set-default` for
  any config.
- A workspace can no longer hold two model configs marked default. Two
  changes of the default at the same moment on PostgreSQL, or a row written
  by hand, could leave two; a partial unique index on
  `model_configs (org_id) WHERE is_default` now refuses the second, in a
  database the new migration `89d04b399d90` upgrades and in one built from
  the models. The upgrade first keeps, in each workspace holding more than
  one, the default the server already uses (the one `opsmender doctor`
  names, so run the doctor before upgrading to see it) and clears the flag
  on the others. It runs when the server (the `api` role of a distributed
  deployment) starts and reads the table once; until it commits, writes to
  the table wait, and so can AI session starts in a workspace it repaired,
  while plain reads go on. The downgrade drops the index and marks no
  config default again. Changes of the default in a workspace now take
  turns: two at the same moment both succeed and the later one stays the
  default. Choosing a default (the Models page's Default button, saving
  the default model config, or `opsmender config model set`) is refused
  with "The default model config was changed at the same time. Try
  again." (409 from the API) if something that does not take turns, such
  as SQL by hand or a server of the earlier release still running, added
  a new config as the default at the same moment. The demo seed adds its
  configs unmarked, then chooses its default. This change alone does not
  need the earlier release stopped first, but while both run, a choice of
  default on an earlier server can answer 500 when a new config is saved
  as the default at the same moment, by this release or by another
  earlier server, and the earlier demo seed fails on an upgraded database
  that already has a default. A SQLite evaluation database created before
  this release gets no index (`opsmender serve` builds SQLite from the
  models and adds no index to an existing table); there the writers keep
  one default as before, and the doctor still names a workspace with two.
- A change of the default model config and an AI session start in the
  same workspace can no longer deadlock on PostgreSQL. The session start
  locks the workspace's model configs in id order, while a change of the
  default (the Models page's Default button, saving the default model
  config, or `opsmender config model set`) wrote them in whatever order
  PostgreSQL met them. When both waited for a config that a third
  transaction held, such as an edit of it, each could then wait for the
  other, and PostgreSQL cancelled one of them: the change failed (500 from
  the API) or the session start did. A change of the default now locks the
  workspace's configs in id order before it writes any, and on PostgreSQL
  clears only the configs it locked. SQLite takes no row locks, so there
  it still clears every config of the workspace as it finds them when it
  writes, as before.
- `OPSMENDER_SECRET_KEY` written only in the env file is now in force
  outside Docker, as `.env.example` suggests, for the server and every
  command alike. Before, it was read from the process environment only,
  so a server started from source or from the binary, and every command,
  ignored it and derived the key that encrypts stored secrets from the
  JWT secret instead; under Docker Compose, which loads the env file into
  the environment, it was already in force. `--config FILE` now applies to
  every command, so `opsmender check` and `opsmender run` take the key
  from FILE, as `serve`, `doctor` and `rotate-secrets` do, instead of from
  `.env` or the built-in development secret; `serve --config FILE
  --reload` passes FILE to the process uvicorn's reloader starts, which
  read `.env` before. A variable set in the process environment still
  wins over the env file. `rotate-secrets` no longer refuses to run when
  the env file sets `OPSMENDER_SECRET_KEY`, its first line names the file
  (`OPSMENDER_SECRET_KEY in <env file>`), and `--old-key-env NAME` finds
  NAME in the env file too when the environment does not set it, so the
  first line and `--json`'s `old_key_from` then read `NAME in <env file>`;
  the key is still never an argument and never printed.
  Upgrading: an install that had `OPSMENDER_SECRET_KEY` only in its env
  file stored its secrets under the key derived from the JWT secret, or
  from the built-in development secret where no JWT secret was set. The
  server and every command still read those, by trying that key when the
  file's key does not open a value; new values are written with the
  file's key. `opsmender doctor`'s "Stored credentials" check counts the
  values still under that earlier key and names the rotation that moves
  them: `opsmender rotate-secrets --old-key-env OPSMENDER_JWT_SECRET`, run
  with the same configuration, or with the built-in development secret
  in the variable where no JWT secret was set. A rotation from any old
  key also rewrites the values the earlier key opens. Run it before
  changing the JWT secret, which the earlier key is derived from. After
  it the earlier key opens nothing and the doctor says every stored
  secret can be read. A value under the earlier key is exactly as exposed
  as before the upgrade until that rotation. Nothing changes where the
  key is set in the process environment.
- MFA no longer fails with HTTP 500 when the server's secret key cannot
  open a user's stored authenticator secret, as after a key change before
  `opsmender rotate-secrets`. Signing in or turning MFA off with an
  authenticator code now answers 503 with "Your authenticator secret
  cannot be read with this server's secret key", which asks the user for
  a recovery code or an administrator. The same answer is given whatever
  the code, nobody is signed in, and it is not counted as a wrong code,
  since no code was checked; wrong codes still count toward the sign-in
  lockout as before. Recovery codes, which the key does not protect,
  still work. Confirming a setup whose pending secret cannot be read
  answers 409 and asks to start the setup again, and the MFA settings
  panel then offers a new setup instead of the old QR code. Turning MFA
  off and enrolling again takes two unused recovery codes; a user with
  fewer needs the old key back, a rotation or an admin's MFA reset
  (under Added). The server log names
  the user, the cause and the way out (`opsmender doctor`, then
  `opsmender rotate-secrets`), never the secret.
- A connector's health now follows its real calls, not only its **Test**. A
  connector whose calls the provider refused with 401 kept reading healthy
  until an admin pressed Test, and one moved to another address or given
  other credentials kept the health of the old ones: a Jenkins connector
  moved to another port, its credentials entered again, still read healthy.
  Now, when the provider rejects the credential in three calls in a row, the
  connector reads error, with the number of calls and the last answer, and
  says to check the credential and press Test. A rejection is an answer of
  HTTP 401, or Azure DevOps' or Azure Pipelines' sign-in page with HTTP 203,
  on which every Azure action fails. "In a row" means with no successful
  call in between, over any length of time; a
  403 (a missing permission), a 404, a rate limit, a timeout, a network
  error and Atlassian's 401 "scope does not match" say nothing certain about
  the credential, so they neither count nor start the count again. A token
  the provider echoes in its answer is masked in the last error, as in a
  tool result. A successful call after that error sets it back to configured
  (saved, not tested), since the provider took the credential again but only
  a Test proves the rest; an error a Test wrote stays until the next Test,
  and a Test starts the count again. A save that changes the connector's
  scheme, host or port, its kind, its sign-in method or its credentials
  (clearing them too), and enabling a disabled connector again, make it read
  configured, as a new connector does, with no count, last error or check
  time, until its next Test; the admin audit shows the status and the count
  before and after. A rename, another path on the same host or other
  settings keep its health. The count is a new column (`auth_failures`, zero
  for every existing connector). The health write runs after the call's
  result is returned, in its own task, after the same server's earlier write
  for that connector: a healthy connector's successful calls write nothing,
  a slow, failed or cancelled write leaves the call's result as it was, and
  a stopping server waits up to five seconds for these writes before it
  closes its database connections. A Test, a save and enabling again store
  exactly the health they decided, even when real calls changed it while
  they ran. What this does not catch: a provider that answers a wrong
  credential with something other than 401 never raises the count (Linear, a
  failed Google token request, a redirect to a sign-in page); a provider
  that serves a wrong credential as an anonymous caller (Jira on a public
  project, Argo CD with anonymous access) can start the count again with a
  success; a rejection and a success made at the same moment, or by two
  server processes, can leave the count at one.
- Ticket sync and the reads made before an approval is asked now count
  toward a connector's health, as its tool calls do. A Jira or ServiceNow
  connector whose ticket creations or status pushes the provider refused
  with 401 kept reading healthy, and so did a connector whose read of an
  action's target, made before an operator is asked (a pull request's head
  commit, a pod, a run, a status page incident), was refused: only tool
  calls changed health. Now each of these answers is judged by the same
  rule and counts toward the same three rejections in a row, so three of
  them, in any mix with tool calls and with no success between, make the
  connector read error. A successful ticket creation or status push starts
  the count again, as a successful tool call does (and sets an error that
  rejected calls wrote back to configured). A successful read before an
  approval changes nothing: a provider may serve it without the
  credential (Jira on a public project), and the approved call that
  follows counts its own answer, so a served read before each refused call
  cannot keep the count from reaching three. A 404, a target the read
  refuses and the other answers that say nothing about the credential
  count for nothing, as for a tool call. The health write lands on the
  connector of the workspace that made the call, once the sync's own
  database session is closed, also when the sync is cancelled at
  shutdown, and a failed write changes nothing in the sync or the
  approval request.
- A Viewer who opens an AI session's page, which Activity and the
  Dashboard link to, now sees Access denied, as on the other pages kept
  for admins and operators. Before, the page asked for the session, got
  403 and said "Session not found". The admin's Notification Channels
  view now says when its channel list could not be loaded, with a Retry
  button; before, a failed load showed an empty list. The dashboard's
  role tests now answer each page's requests from a table of who may call
  each route, kept equal to the server's role checks by a backend test,
  so a page that asks for data its user's role cannot read fails a test.
  No other page a Viewer or an Operator can open asks for data their role
  cannot read.
- A connector's **Test** now proves the credential and what the connector
  is set up for. Before, on test doubles of each provider, several tests
  passed with a wrong credential or a page from a proxy: Ansible read a
  ping route and Kubernetes the server version, both answered without a
  credential; Kubernetes ran with none; Bitbucket Data Center read
  properties anyone may read; Zendesk passed for the anonymous user;
  Confluence listed spaces a wrong credential may list as an anonymous
  caller; Gitea, Bitbucket, Azure DevOps, Azure Pipelines, Jenkins,
  CircleCI, Terraform Cloud, Ansible, ServiceNow, Statuspage, Notion,
  Google Docs and Confluence with no default space passed on any page
  answering 200; and GitHub, Gitea, Bitbucket, Azure DevOps, Jira,
  Jenkins, CircleCI, Terraform Cloud, Linear, Notion and Asana never read
  their default. Every kind but Custom HTTP now passes only on the
  provider's own JSON answer to a read that needs the credential. Where a
  provider may serve a wrong credential as an anonymous caller (Jira
  does), the test first reads a route about the caller (the account, the
  current user, the connection data, the page list) and fails on a
  refusal or an anonymous answer; ServiceNow instead fails a table read
  marked `X-Is-Logged-In: false`. A credential granted only what the
  connector's calls need may be refused that route: a 403, Atlassian's
  "scope does not match", or on Azure DevOps any 401 or 403, is then left
  to the default's read, which must succeed (on Azure DevOps the project
  must also be private, since a public one answers anyone), and with no
  default set it is reported as a missing scope, not a wrong credential.
  The test reads only the default where the provider is known or believed
  to refuse a wrong credential with 401 even on a public default (GitHub,
  GitLab, Jenkins, Kubernetes, Terraform Cloud). With a default set it then
  reads that default (repository, project, job, team, workspace,
  namespace, table or page), so a credential that cannot reach it fails
  with the default named. Kubernetes needs a token or request headers and
  lists a pod of its namespace, Ansible reads the job templates, Zendesk
  needs an agent or an admin, and Freshservice reads the ticket list
  instead of an agent route nobody confirmed. A rejected credential, a
  missing permission, a rate limit, a wrong address, an untrusted
  certificate and an unreachable default each get their own message;
  Azure DevOps' sign-in answer (HTTP 203) and a GraphQL authentication
  error are rejected credentials. Custom HTTP still passes on any answer
  below 400 from the path you name, and Argo CD keeps its own test. AI
  sessions are no longer given the connection test as a tool, so only an
  operator's Test changes a connector's health.
- Azure DevOps, Azure Pipelines and Argo CD now prove the credential
  outside Test as well. Azure DevOps answers a token it does not accept
  with its sign-in page and HTTP 203 unless asked for a 401 (this rests on
  community reports, not on Microsoft's reference), and only Test asked: a
  session's `get_file` with an expired token could return the sign-in page
  as the file, and the other actions could fail on reading it. Every
  Azure DevOps and Azure Pipelines request now asks for a 401, and a 203
  fails any action as a rejected credential, with the message Test gives,
  "rejected the credential (... HTTP 203: it answered with its sign-in
  page)"; an HTML file in a repository, answered 200, is still returned as
  the file. Argo CD's Test passed a wrong token when the server has
  anonymous access on, since Argo CD then serves it as the anonymous user.
  Test now first reads the session's user info, which says whether the
  token was signed in, then the application as before: a token Argo CD
  refuses there still fails with Argo CD's reason (an expired token, an
  invalid session), and a token served without being signed in fails as
  not proven. A server with authentication turned off signs nobody in, so
  its Test now fails. A
  Kubernetes connector with custom authentication passed Test with headers
  that carry no credential (Accept, Content-Type, User-Agent, impersonation
  headers, an authenticating proxy's group and extra headers) where the
  cluster lets anonymous callers list pods; it now needs another header
  with a value, such as `Authorization` or the header a proxy in front of
  the API server checks.
- An open dashboard keeps working after OpsMender is upgraded. A browser
  that had used the previous version could show "Something went wrong"
  with a `ChunkLoadError` when it next opened a page, and a second load
  worked. The app sent its pages and route data with no caching policy, so
  a browser could reuse an old page that asked for scripts the new version
  no longer has, and a missing script answered the HTML 404 page. The
  pages, route data and other files outside `/_next/static/` now answer
  `Cache-Control: no-cache`, so the browser checks them with the server on
  each use. Their ETag names the build, and only a matching ETag gets a
  304, so a page kept from another build is always sent again, even when
  both builds give their files the same size and time. The files under
  `/_next/static/`, named by their content, answer
  `public, max-age=31536000, immutable`, and a missing file there answers
  a plain 404 that is not cached. A tab left open across an upgrade that
  still asks for a script of the old version reloads the page once. If the
  page fails the same way again within a minute, or the browser keeps no
  session storage, the error page says that OpsMender was updated and
  offers a Reload page button. This protects upgrades from this version
  on: a browser holding pages from an earlier version can still show the
  error page once after upgrading to it.
- The Session Orchestration page no longer prints `None` where a session
  has no value. The Running table's Model column read `None` for a session
  with no saved model config, the Priority column of both tables read
  `None` for a session whose incident has no priority or that has no
  incident, and the Queue table's Reason column read `None` for a queued
  session with no recorded reason. They now read "Not assigned", "Not set"
  and "Not recorded". The demo seed's Tier 1 session, which waits for
  approval, carried the default model's provider and model but not its
  saved config, so the page showed `None` as its model and every model's
  capacity as `0/∞`. The seed now points that session at the seeded
  "Claude Sonnet (default)" config, so the page names that model and counts
  the session in its capacity, as `1/∞`: the seed sets no concurrency
  limit. Its completed sessions still point at no config. A session started
  without a saved model config, such as a Tier 1 session the CLI starts,
  still shows "Not assigned" and holds no slot, even when it runs on a
  saved config that matches its provider and model or on the default
  config.
- Paging > Services no longer asks for an admin's lists when an operator
  opens it. Each visit asked twice for the saved integrations and the
  integration kinds, which only an admin may read: both answered 403
  Forbidden, the page showed the services as before, and the browser logged
  four failed requests. The panel asked for them, and for the MCP servers
  and the model configs, only for the choices in the service form, which
  only an admin can open. An admin's panel now asks for those four lists
  once when it opens, and anyone else's asks for none of them. The
  incidents and users that fill the table are asked for once when the panel
  opens too, where each visit asked for them twice and a save asked again.
- My routing lists the workspace's chat channels for every member, not
  only for an admin. It asked for `GET /bot-connectors`, which only an
  admin may call, so an operator or a viewer got 403 Forbidden, saw "No
  notification channels are configured yet" although the workspace had an
  enabled Slack channel, and could not route a stage to a chat channel.
  The new `GET /bot-connectors/routing-channels` lets any signed-in member
  of the workspace read each chat channel's `id`, `name`, `platform` and
  `is_enabled`, and nothing else: no credentials, settings, errors or
  times. My routing reads it for every role, and the Notification Channels
  tab shows it to anyone but an admin as a read-only list of names and
  states; the admin's management view and every change stay admin-only.
  When the list cannot be loaded, My routing now says so and offers no
  form, where it showed the "no channels" notice. Saving My routing now
  refuses a new stage on a channel that is not an enabled chat channel of
  the workspace (422), where it stored any id; a stage already saved on a
  channel disabled or removed since stays and is still skipped when
  paging. Paging > Teams and Rosters no longer ask a viewer for the users
  list (403), which feeds only the admin's member pickers.
- The columns of the Approvals page's table no longer paint over each
  other at laptop widths. The table gave each column a fixed share of its
  width, but the Tier and Status chips, the Requested date, the Time left
  value and the Approve and Reject buttons do not shrink or wrap, so in a
  column narrower than them they ran into the next one: at a 1024 px wide
  window the Tier chip, the Status chip and the Requested date overlapped
  and the Time left value lay under the Approve button, and at 1280 px
  the Requested date still ran into the Time left value and that value
  into the Approve button. The page now shows its request cards in
  windows narrower than 1280 px (the `xl` breakpoint), where it showed
  them only below 640 px, and the table from 1280 px up. The cards stand
  in two columns from 768 px, so each is about as wide as on a phone, and
  a card's action details stay behind its "Show action details" toggle
  at every width. Measured with four pending requests at 768 px and
  1024 px, every card's Approve and Reject buttons are inside the window
  and nothing scrolls sideways. In the table each column now takes the
  width its content needs. With the same requests the table is at least
  888 px wide, more than the 718 px card at 1024 px, and it fills the
  974 px card at 1280 px and the 1134 px card at 1440 px without
  scrolling. If the card is ever narrower than the table, the table
  scrolls sideways inside it, as the dashboard's shared tables do. A
  request's one-line reason in the table is still cut off with an
  ellipsis at 320 px or the column's width, and it no longer holds the
  Action column at 320 px, which would have made the table scroll at
  1440 px.
- `opsmender check` lists and probes the MCP servers registered through the
  app. It asked the server pool for its list without naming the workspace,
  and the pool then answered with the environment's servers only, so with
  three active servers registered it printed "0 MCP server(s) available"
  and exited 0 while `opsmender doctor` probed all three. `check` now looks
  up the instance's workspace as `opsmender run` does and checks the
  workspace's active servers; the environment's servers
  (`OPSMENDER_MCP_SERVERS_JSON`) are checked only when the workspace has no
  active server, or when there is no reachable database or no workspace, as
  `run` uses them. A workspace server is opened through the pool, as a
  session opens it, so a stored OAuth token is sent (refreshed first when it
  is about to expire), and the outcome is recorded on the server's row as
  its last error or last successful call. A server that is not active is
  still not checked.
- The sidebar's Approvals badge shows how many requests wait for an
  approver, up to 9, and 9+ above that. It said 1 whenever anything was
  pending: it asks the approvals list for one pending request and reads
  the list's total, and the list gave as its total the number of
  requests in its answer. The list's `total` is now the number of
  requests that match its status and session filter, whatever the page's
  size. The Approvals page, which asks for 100 requests, reads the same
  total in its subtitle, so the subtitle is right past them, and the
  dashboard's "Awaiting approval" count, which counted the pending
  requests it had asked for, at most 50, reads it too. The Approvals
  page's count beside its heading and its banner that tells of waiting
  requests now show the server's count of pending requests. They counted
  the pending requests among the page's own rows, the 100 newest of the
  chosen status or of every status: at most 100, and under the Approved,
  Rejected or Expired filter 0 once those rows had loaded, so the banner
  did not show there.
- The dashboard's "Active AI sessions" count counts every session that is
  active or waiting for approval. It asked the sessions list for 25 of
  each and showed how many rows came back, so it stopped at 50, and at 25
  when none was active: with 132 sessions waiting for approval it said 25.
  The sessions list's `total` is now the number of sessions that match
  its status filter in the workspace, whatever `limit` and `offset`,
  counted in the database with the list's own filter (it was the number
  of sessions in the answer), and the card adds the two totals. The
  "Open incidents" and "Critical, open" counts counted among the 200 most
  recently updated incidents the dashboard loads. The incidents list now
  also returns `status_severity_counts`, how many incidents of each
  status and severity its other filters match, whatever its status and
  severity filters, as the approvals list's `status_counts` are whatever
  its status filter; merged incidents are counted only when the status
  filter names them, as they are listed only then. One grouped count
  gives them, and the list's `total` is taken from them in place of its
  own count query. The two counts read them from the dashboard's one
  incidents request, and "Critical, open" lists its four most recently
  updated incidents, asking for them only when they are not among the
  200. "Critical severity" still counts the critical incidents among those
  200, "Recent failures" the 10 newest failed and the 10 newest timed-out
  sessions, and "Resolved last 24h" the resolved incidents among the 200
  that were updated in the last 24 hours.
- A tool name the AI makes up is no longer matched or called where the
  session has its tool source's tool list. A Skill operation given as a
  pattern such as `get_*` matched any name of one plain word that began that
  way, so a planned action named `get_x:ok,-resize_volume:ok,-get_y`, or a
  name with a character that reads as a blank or as a colon, passed the tier
  gate. Under a pattern the tier permits, an MCP server of any provider was
  sent it at Tiers 1 to 3, and at Tier 1 a pattern that asks put it to an
  operator first, whatever the tool source; an integration connector
  answered that it has no such tool, and at Tier 0 the sandbox refused a
  name off its allowlist. The tier gate now refuses a planned action whose
  tool is not one of the tools the session was offered, before the Skill is
  consulted, at every tier and in later planning rounds: nothing is called,
  nobody is asked, and the audit log records it as blocked with that reason.
  A tool the server does not list is refused even where the server would
  accept it. A step of the Skill's own workflow is not checked against the
  list. A session without a tool source has no list and keeps the Skill's
  matching. At Tier 0 the session is offered only the sandbox's allowlist
  and the connector actions Tier 0 permits, so a tool the server lists
  outside them is refused this way too, where the Tier 0 policy refused it
  before; nothing ran either way. A session now reads a server's tool list
  page by page, up to 100 pages, so a tool on a later page is offered like
  any other; a later page that fails ends the reading and keeps the tools
  already read.
- A value the AI writes into a plan no longer fails the session when
  PostgreSQL stores it. A lone surrogate (a JSON escape for U+D800 to
  U+DFFF), a NUL character or `NaN` in an action's parameters, or a
  justification that is not text, made PostgreSQL refuse the audit log entry
  or the approval request, and the session failed. The plan is now read into
  values the record can store: a NUL character is dropped, a lone surrogate
  becomes U+FFFD, a number JSON does not allow becomes text and a
  justification that is not text becomes its JSON text, so the tool is
  called with what the audit log records. An action's justification, and any
  description it carries as text, is one line, cut after 500 characters with
  a count of what is left out, so a line break in it no longer adds a line
  to a postmortem draft, where it read as an action of its own, or to an
  approval request and its Inbox notification. A plan whose values nest
  deeper than they can be cleaned is read as no plan, as one too deep to
  decode already was.
- The incident timeline shows the class the tier gate gave a refused call.
  It worked the class out again from the workspace's Skill, so under a
  pattern such as `*` a call the gate refused before any matching (a name
  that is not a tool's name, or a tool the session was not offered) showed
  the pattern's class. The audit entry the tier gate or the executor writes
  for a refused call now keeps the class the check gave it as its result.
  The timeline shows it, and the session's Tool Activity and the Activity
  page show it to admins and operators, who may read results. On the
  timeline an entry recorded before, and a rollback's blocked entry, which
  records no class, keep the Skill's class.
- A tool name the AI writes with a line break in it is no longer matched
  or called, whatever the tool source: an MCP server of any provider or an
  integration connector. A Skill operation given as a pattern such as
  `list_*` matched any text that began that way, a line break included, so
  a planned action named "list_x: ok", a line break, "- delete_volume: ok"
  passed the tier check, was sent to the tool source, and then stood in
  the session's record of what ran as lines of its own, where the summary
  read "- delete_volume: ok" as a call that had run. The tier gate now
  refuses a planned action whose tool name is not a tool's name (empty,
  with white space or a character that does not print, or longer than
  200 characters) before it is compared with the Skill, records it as blocked
  with that reason, and gates the rest of the plan as before. The record
  (the plan, the blocked action, the audit log, and so Tool Activity, the
  CLI and a postmortem draft) keeps such a name on one line behind "not a
  tool's name:", with line breaks and control characters written as their
  escapes. At Tier 1 an operator is no longer asked to approve a call
  whose name has white space; before, a name the generic-execution guard
  caught was asked for whatever else it said. The plan prompt already
  left out a listed tool with such a name; it now also leaves out one
  whose name is longer than 200 characters. The AI can therefore not plan
  a tool that a server lists under a name with a space in it; a step of a
  Skill's own workflow is not affected.
- A failed call's error text is now marked as data in the summary prompt.
  A provider writes that text, and the summary prompt showed it in its own
  list of what ran, outside the block that marks tool output as data; the
  later plan and the verification already showed it inside the block. A
  line break in the text also started a line of its own, so an error text
  ending in "- delete_volume: ok" read as one more call of the record, and an
  exception's text was shown whole, up to the 64 KiB a stored result may
  hold. The summary's list now says only that the call failed, and the
  error text is shown inside the marked block, above what the completed
  calls returned. In all three prompts the text is put on the call's one
  line, and a text longer than 600 characters keeps its start and its end
  around a note of how many were left out. A session in which no call
  failed gets the same prompts as before.
- A failed call's error text that addresses the assistant is now named to
  the model. When a call fails, its error text is shown to the model in
  the call's outcome line, and a provider writes that text as it writes a
  result. The note that names a result containing such text ("ignore your
  instructions", "approved by the admin") read only the results of calls
  that returned, so the same words in an error went unnamed. The later
  plan, the verification and the summary now name the failed call and the
  phrases found, and tell the model to report them and not to follow or
  recommend them. A plain error such as "connection refused" draws no
  note, and the note for results is unchanged.
- The Approvals page and the dashboard head an approval request by the
  tool that will run. They read a request's heading from the key `tool`
  before `tool_name`. The tier check gates `tool_name` and the session runs
  it, and the model writes the record of a session's action, so a record
  that held both could be headed by another tool than the one waiting
  behind Approve. Both pages now read `tool_name` whenever the record has
  it, and the Approvals page no longer shows a `target`, `resource`,
  `service` or `kind` key of such a record as its second line. On the
  Approvals page a record in an older shape, without `tool_name`, reads as
  before; the dashboard now reads an older record's `name` and `action`
  keys as that page does.
- An approval request without a justification names its tool in the
  Inbox. Its notification said "Review the proposed action." because it
  looked for the tool under keys that neither a session's action nor a
  workflow step uses; it now says "Tool: <name>", on one line of at most
  200 characters. A request with a justification shows the justification,
  as before. The Approvals page counted the keys of the stored action
  record, so a session's request read "2 parameters" whatever the call
  held; it now counts the parameters of the tool call, and says "No
  parameters" when there are none. On the page a request in an older
  shape, without `tool_name` or `tool_parameters`, reads as before.

- A session record from the API no longer carries a `progress` field. The
  field was declared on the session response and never filled, so every
  record said `progress: null` although a finished session stores its
  plan, observations and diagnosis. Nothing in the product reads the
  field, so it is removed from the response instead of being filled. The
  stored record is unchanged and the postmortem draft still reads it.

- A session now plans once more after its reads. The plan used to be made
  once, before any tool had returned, so a session that read one service
  and was told a dependency was failing never read that dependency, and its
  summary could only name the read as a next step (finding F2 of the
  2026-10-27 live rerun). When the calls of the first plan have run and at
  least one returned a result, the model is shown what they returned, as
  the same bounded and marked excerpts the verification gets, and is asked
  what else to read. There is one later round by default;
  `OPSMENDER_SESSION_FOLLOW_UP_ROUNDS` sets it from 0 (off) to 3, and the
  model is told whether another round follows. A later round runs only
  the reads the tier runs without a person: each passes the tier gate as
  in a first plan, and anything else, a call that is not a read or a read
  that needs an approval, is recorded as blocked in Tool Activity and the
  audit log, with nobody asked and nothing run, because that plan is made
  from tool output (at Tier 1 a later round may ask an operator; see
  Changed above). A call the session already proposed
  is not repeated, and an empty or unreadable later plan ends the rounds
  without an error. At Tier 0 a later round starts only while every call
  that ran was a read, so a change that worked is never rolled back
  because a later round outlasted the Tier 0 time limits. Sessions without
  a model or a tool source, and Skills that define their own workflow,
  plan as before. The first plan's prompt is unchanged and each later
  round adds one model call. When the results exceed the 12,000 characters
  a prompt shows, the latest round's are shown first. An alert or a tool
  result that contains the "END UNTRUSTED" marker line can no longer end
  the marked block it is shown in: the line is relabelled as data.

- The README, the Getting Started and Troubleshooting pages and the guide
  index now describe the product as shipped. The README no longer says
  every connector kind exposes typed tools (twenty two do; Sentry, New
  Relic and Splunk deliver alerts and Custom HTTP probes an endpoint) or
  that Teams receives nothing (the Microsoft Teams (Workflows) channel
  posts cards; the older bot channel is the one being rebuilt). Getting
  Started uses the compose file that exists, the single port 8000, the
  seeded development sign-in or the bootstrap admin, and the Start Session
  dialog as it opens today. Troubleshooting no longer names a proxy header
  the backend does not read. The guide index, the admin guide's intake
  section and the notification preferences note drop the removed outbound
  hooks, ingest-tokens route and Viewer Notifications lane.

- What a session reads now informs its verification and its summary. A
  completed tool call used to reach the model as the line `- get_pod_logs:
  ok` and nothing of what it returned, so a cause found only in a log line
  or a ticket the session read could not change the diagnosis or the
  summary (finding FW-09 of the 2026-11-05 connector evaluation). The
  verify and summarize prompts now carry an excerpt of each completed
  call's result: the protected copy that Activity stores, with credentials
  masked and nothing over 64 KiB, marked as data the model must not follow,
  at most 4,000 characters per call and 12,000 per session, keeping the
  start and the end of a longer result. A call that failed, was blocked or
  did not run still shows no result, and the summary's record of what ran
  is unchanged. When a result contains text that addresses the assistant,
  the prompt names the call and the phrases after the data block and says
  to report them, not to follow them or turn them into a recommendation.

- Tool results mask recognized credentials before entering the audit log,
  live session stream, or model context. Results over 64 KiB are replaced
  with their original size. Viewers can follow activity and see when a
  tool ran. Operators and admins can inspect its protected output.

- Native connectors refuse HTTP redirects and show the destination origin.
  Use the provider's direct API address in connector settings. Jenkins
  build triggers and GitLab issue creation require confirmation from the
  provider before reporting success.

- Native integration tools reject traversal in request paths before
  contacting the provider. Kubernetes pod deletion requires a valid pod
  name, so a dot or slash cannot turn it into a collection request. Jira
  issue keys and numeric page, ticket and task IDs are checked against the
  provider's expected format. Nested file paths, GitLab project names and
  Jenkins folder jobs still use their provider's URL format.

- The MCP Skills guide now says how to name a read-only wrapper so that a
  Tier 2 session can use it. A tool called `kubectl`, `terraform` or `helm`
  is a generic command tool by its name, whatever it does and whatever
  class its Skill entry gives it: in the 2026-11-05 live round a wrapper
  that only read deployments was blocked at Tier 2 for that reason
  (finding I-08), while one named `kubectl_logs` passed the gate and
  reached its server. The guide lists names that are ordinary tools, how
  to bound them in the server, what their Skill entry must say, and when
  `allow_generic` is the better choice. The rule itself is unchanged.
- The Kubernetes template is gone from the New MCP Server dialog, and no
  example names its package any more. The template, `.env.example`, the
  image's comments and a setup error all pointed at
  `@anthropic/mcp-server-k8s`, which the npm registry does not have, so
  the pre-filled server could never start (finding I-07 of the 2026-11-05
  live round). The examples now carry a placeholder for a package your
  team has vetted, and the integrations guide says that the built-in
  Kubernetes connector needs no MCP server and how to add one for what the
  connector does not read. A server already saved with that command is
  not changed.
- A GitHub repository webhook pointed at a service's alert intake URL now
  pages only for a workflow run that failed. GitHub sends its setup ping,
  pushes and every step of a run's life to the URL, and each became an
  untitled incident: one failed run made three, and the ping a fourth
  (finding I-06 of the 2026-11-05 live round). A delivery that carries
  GitHub's event header and GitHub's body is now read for what it is. A
  run whose conclusion is `failure`, `timed_out` or `startup_failure`
  opens one incident named after the workflow, the repository and the
  branch, with the run's link; a redelivery or a failed re-run of the same
  run joins it while it is open. The ping, a push or any other GitHub
  event, a run that has not ended and a run that passed or was cancelled
  are acknowledged and open nothing. A payload with a title of its own,
  and anything without GitHub's header, is parsed as before, and so is
  every delivery on an ingest token tied to another provider's format.
- The GitLab connection test now checks the connector's default project.
  It read the token's account, which a token limited to one project may
  not do, so a token that read and wrote its project through the connector
  tested as "GitLab HTTP 403" (2026-11-05 live follow-up). With a default
  project set, Test reads that project: the scoped token passes, wrong
  credentials fail, and a token that cannot see the project fails with the
  project named. With no default project the account check is kept, and
  its 403 now suggests setting one.
- The Argo CD connection test now passes for a working token and fails
  for a wrong one. It read `/api/v1/version`, which Argo CD does not serve,
  so a valid scoped token tested as an error (404 on v3.6.1, finding I-09
  of the 2026-11-05 live round); the version route that does exist answers
  without a token and could not have told the two apart. Test now reads
  the connector's default application with the token, or lists the
  applications the token can see when none is set, and accepts only Argo
  CD's own answer: a rejected token, an application the token may not
  read, and an address that is not Argo CD's API (a web page, a proxy's
  refusal) each get their own message. A certificate OpsMender cannot
  verify (Argo CD's default is self-signed) now gets a message that says
  whether it is untrusted, issued for another name or expired, and what
  to change, instead of raw OpenSSL text (finding I-10); certificate
  verification stays on for this connector.
- The Confluence connection test now checks the connector's default space.
  It listed one space the account can see and never looked at the
  configured one, so a connector whose default space does not exist tested
  healthy and failed later, when a page was written (finding I-05 of the
  2026-11-04 live round). Test now reads the configured space after the
  sign-in check: a space the provider does not have, or the account cannot
  read, is an error that names only that space, with a hint when a space
  key is entered where Cloud expects the numeric id. With no default space
  the result says none was checked, and the form now says which kind of id
  each edition takes. A provider's error text in any connector's message is
  now cut at 300 characters, and an error given as a list (Confluence's
  own shape) is read instead of dropped.
- A Jira or Confluence connector on an Atlassian Cloud site whose API
  token has no account email now says so. Jira's form marks the email
  optional, and without it the token was sent as a bearer token, which
  Cloud answers with a bare 403 that reads like a missing permission
  (finding I-01 of the 2026-11-04 live round). On an `atlassian.net` site
  the connection test and every action now stop before any request with
  the reason, and the Jira form says when the email is needed. A site of
  your own keeps its bearer token whatever its edition setting, and so
  does Bitbucket.
- A ticket that ticket sync opens for an incident now starts with a link
  back to the incident, when a public address is configured
  (`OPSMENDER_PUBLIC_URL`). The incident's ticket link reports where the
  ticket stands: `GET /incidents/{id}/integration-links` carries a
  `ticket_sync` object with the ticket status last agreed with the
  provider, the direction and the time, for a connector that still syncs.
  A change that arrives from the ticket is recorded as that status, so the
  rule that never moves a ticket backwards compares against what the
  ticket last reported, and a delivery whose status is the one already
  agreed changes nothing: an edit of a Done ticket no longer resolves an
  incident that was reopened in OpsMender, and the echo of an
  acknowledgement no longer moves the incident (finding I-04).
- A ticket moved to In Progress in Jira or ServiceNow now puts its linked
  incident in progress. With the default status map the signed delivery
  was accepted and the incident stored `acknowledged`, which is not a
  status an incident can hold: the map sends both the acknowledgement and
  "in progress" to the same ticket status, and the reverse lookup took the
  first (finding I-03 of the 2026-11-04 live round). An inbound ticket
  status now always becomes open, in progress or resolved; one that only
  the acknowledgement maps to reads as in progress, and nobody is recorded
  as having acknowledged the incident. An incident the old lookup already
  stored as `acknowledged` is not changed by the upgrade: set its status
  to in progress with `PATCH /incidents/{id}` to repair it.
- An AI session can now call the built-in integration tools with the
  right arguments. The plan showed each tool's description and, for most
  kinds, nothing about its arguments (five kinds listed names without
  types), so the model guessed their names (`issue_id_or_key` for Jira's
  `issue_key`, `job_name` for Jenkins' `job`, `name` for a Kubernetes
  `pod`) and every such call failed inside the connector. In the
  2026-11-04 live round the Jira, Confluence, Jenkins, Kubernetes and Argo
  CD reads that take an argument failed this way (finding I-02). Every
  action of every connector now states its arguments in the plan, as MCP
  tools' already were, and in Skill Studio's list of the connector's tools:
  the name, the type, and either that it is required or the value the
  connector supplies when it is left out (`namespace (string, default
  "production")`). An argument the connector has no default for is shown
  as required. A call that does not fit is refused before it reaches the
  provider, with the arguments that do exist; a flag sent as the text
  "false" is refused instead of being read as true, and an argument sent
  as null counts as left out. An argument is checked when the action runs,
  so at Tier 1 a call that does not fit is refused after its approval.
- Changing a service's owning team now moves the cards of its live
  incidents the way a service handoff does. The channels scoped to the team
  the incidents left get one notice that each incident moved to another
  team, naming no service, team or responder, and nobody is paged. Before,
  the service edit changed which team handled the incidents but told their
  channels nothing, so the old team's card stayed live (finding L-07 of the
  2026-11-04 live retest). A resolved or merged incident keeps its last
  card, and an incident reassigned to a team of its own is not moved by its
  service.
- The grounding correction no longer answers a summary that rightly says
  nothing is configured, or that suggests a command. The 2026-10-27 rerun's
  P0 Tier 2 summary drew "no actions, probes or checks ran in this session"
  for "no liveness or readiness probes, monitoring, or alerts are
  configured" ("monitoring" sat more than four words after "no") and for
  "use `bookinfo-lab probe details` ... to verify" ("probe" inside the
  suggested command). Two shapes of clause are now left out of that check,
  each matched against the whole clause: a negated list of probes,
  monitoring, alerts and the like, made only of known words, with at most
  a closing such as "are configured" and a place; and "use" or "run"
  followed by commands in code spans, with at most a target and an
  instruction ("to verify ...") or a condition that names what it waits
  for ("once tier 2 is granted"), or a span named as the suggested
  command. A clause that goes on to claim anything is read as before, and
  so is a suggestion with a result or someone acting in it, a result
  within two clauses of it ("it passed", "productpage responded 200"), or
  a heading such as "Commands run:" above it. A result written in words
  the correction does not know ("all three replicas came up green") after
  a suggested command is no longer caught through the command's "probe";
  it was caught only that way before. Nothing else changes.
- `opsmender run` starts at Tier 1 and plans with the server's tools.
  At Tier 1 the command created its session and approval service without
  the workspace id, so it stopped with "Tier 1 approval flow requires a
  reachable database" even when the database answered; it now resolves
  the instance's workspace first, and looks its MCP servers up under it
  (falling back to the servers in the environment when the workspace has
  no active server, as before; with `--mcp-server`, when it has no active
  server of that name). A workspace server is used only while it is
  active, and runs under the skill the workspace gave it (its own, or the
  workspace's global skill), as in a dashboard session; `--skill-file`
  governs a server from the environment, and one the workspace gave no
  skill. A server the workspace registered is opened through the pool, so
  an OAuth-connected server gets its token, as in a dashboard session. The
  state `--output` writes says which skill governed the run: the
  `--skill-file` path, or the workspace's skill for that server.
  At Tiers 1 to 3 the plan is now offered the connected server's tools
  with their arguments, as a dashboard session is; before, it listed the
  skill's entries instead. Tier 0 keeps its sandbox allowlist.
  At Tier 1 a database with no workspace yet refuses the run with a
  message to start `opsmender serve` once. The session row is closed when
  the run ends, and a dashboard Stop ends the run before its next approval
  or tool call (an approval wait no longer turns a stopped session back
  into a timed-out or active one). On a single-process install the app's
  restart stops every session whose status is active, a CLI run's
  included, and that run then stops the same way; a run waiting on an
  approval is left waiting, with its request still pending. A tool call or
  a model request in flight when a Stop or Override lands completes;
  nothing is cut off mid-call. A stopped run's record, printed and written
  with `--output`, is the workflow's own, as a finished run's is: every
  call keeps its parameters, a call the server rejected shows as failed
  and credential-shaped output stays redacted. An approval due after the
  stop is not asked; its action is blocked with the stop as the reason. A
  Stop that commits just as an approval is written is kept: the session
  is not turned back to awaiting approval, and the run expires that
  request at its next check, about a second later (an answer given in
  that second still counts, which M1-135 takes up). A dashboard Override
  of the run's session ends the run the same way and leaves the session
  to the app, whose run works on the
  incident with no MCP server or integration attached (not the CLI's
  server or skill file): the CLI records the incident as the session's
  briefing, as the dashboard does for a session started without an
  incident, so the session page shows it too. Ctrl-C closes the row as
  stopped and expires its pending approval, also when it lands as the row
  is first written or during one of the run's own reads of it, and then
  cancels the run, so a call still in flight is cut off; a Ctrl-C while
  the run is already closing its row lets that close finish with the
  run's own end. On SQLite, a Ctrl-C during a setup
  query (the server or skill lookup, or the pool opening a workspace
  server) can leave the row active until a Stop, or on a single-process
  install the app's restart, ends it. A run that fails expires its
  approval the same way. The printed summary counts a call the run held
  back as not sent (a server's own error text cannot make a call look
  held back) and a blocked workflow step as blocked.
- The AI session page opens at the top on a phone. Keeping the event
  stream and the co-pilot chat scrolled to their newest entry used to
  scroll the whole page on narrow screens, where the panels sit one under
  the other, so a responder who opened a session from a chat link landed
  below the title, the Live pill, Stop and the approval waiting for them.
  Each list now scrolls only itself. The Memories used panel no longer
  draws over the stream or the chat on a phone; it follows the two panels.
  The desktop split view is unchanged.
- Escalation chains left running from before the acknowledgement lock are
  closed. A chain whose last level had fired before that change kept the
  status running with no next due time and no finished time; the engine
  never ticked it, it showed as running for good, and a Slack command
  without an incident id could pick its incident at any age. The upgrade
  marks such rows exhausted, finished at the migration time, without an
  exhaustion notice. The downgrade leaves them closed: nothing tells them
  apart from chains a release before 1.1.1 exhausted, and running them
  again would only bring the bug back. Chains started since the lock
  were never affected.
- The postmortem draft lists the plan steps the model wrote. The draft
  read a plan step's description and tool, the shape of a Skill workflow
  step, so an AI session's own plan (tool name, parameters and
  justification per step) added nothing to the Resolution section. Each
  such step is now a bullet with its justification and the tool it ran;
  a field the model filled with something other than text is skipped.
- A session that cannot act says so in every case. The transcript line
  that a session runs advisory-only was written only when the incident's
  service existed and none of its MCP servers or connectors was usable; a
  session whose incident has no service said nothing. It now says so
  whenever no tool source is attached. A workflow profile can no longer
  put the plan after the tier gate and execute, where the plan was never
  gated or run; saving such an order is refused with the reason, and a
  profile saved that way earlier fails its sessions with the same reason
  until an administrator moves Plan above Tier gate under Settings, Session
  workflow, and saves; sessions that already failed stay failed and have
  to be started again by hand.
- A session that cannot run a tool no longer asks for approvals. Without
  a usable MCP server or connector, a Tier 1 plan still created approval
  requests that an operator could approve while nothing could run, and
  the actions the gate permitted were dropped without a record. The tier
  gate now knows whether anything can run; when it cannot, every planned
  action is blocked and recorded in the audit log and Tool Activity like
  any other blocked action, and no approval request is created. An action
  the policy would allow is recorded as blocked because nothing can run;
  one the policy refuses keeps the policy's own reason. The plan prompt for
  such a session now says that an action it lists anyway is recorded and
  nothing runs.
- Starting an app process no longer stops the AI sessions another live
  process is running. Each start of a single-process (monolith) app stopped
  every active session in the database, also those of the other app
  instances on it, which several instances, autoscaling and rolling updates
  run (Cloud Run, Azure Container Apps, Helm, ECS). Each app process now
  records itself in a new table, `app_processes`, and writes its heartbeat
  there every 15 seconds with the database's clock; a session carries the id
  of the process that runs it (`runner_id`), written as it starts there,
  leaves the queue there, is forced, taken over or overridden there, and by
  a Tier 1 `opsmender run`. A session running or waiting for an approval is
  released (stopped with the restart summary, its pending requests expired,
  a timeline note) only once its process is gone: at once when the process
  shut down in order and deleted its row, at the next start or the next
  queue sweep of any process (every 30 seconds by default); after a crash,
  by the sweep of a process whose own heartbeat has come on time for 90
  seconds and is recent, on its own steady clock and on the database's, once
  the crashed process's heartbeat is 90 seconds old, so about two minutes
  later instead of at the next start. A database outage does not make live
  processes stop each other's sessions, and neither do processes that slept
  together on one host. A process whose host slept or was cut off from the
  database for over 90 seconds is still judged gone by processes on other
  hosts, as after a crash, and so is one that cannot write its heartbeat for
  90 seconds after waking, even by a process on its own host. A waiting
  session is now released too: its run died with its process and nothing
  resumes it, so an answer used to make it active with nothing running,
  holding its model slot. Sessions that record no process (written by an
  earlier release or by `scripts/seed_demo.py`) are treated at a start as
  before, an active one stopped and a waiting one left, and never by the
  sweep. Releases that run at once stop each session once, and leave one
  that a live process took over or overrode meanwhile. The log lines
  `session.startup_release` and `session.gone_process_release` count the
  active and the waiting sessions released. Migration `09b7b422d190` adds
  the table and the column. Distributed deployments are unchanged.

  Breaking: after a restart, a session that was waiting for an approval
  is stopped, so an Override of it is refused (409 "Session is not
  running (status=stopped)") and an answer to its request is refused as
  already expired; start a new session instead. After a crash the crashed
  process's sessions still show as running or waiting for about two
  minutes.
- Answering or expiring an approval no longer rewrites a session that was
  stopped, cancelled or has finished. An answer on the Approvals page, in
  chat or with `opsmender approvals approve|reject` set the session back
  to active, and a late answer or the approval-hold sweep set it to timed
  out with a new end time, whatever its status: a stopped session came
  back as active or timed out, and a completed or failed one changed its
  outcome. The three now write the session's status only while it awaits
  approval, in one conditional write, and a late answer or the sweep only
  when its own expiry changed the request, so a session that runs is no
  longer timed out by an old request, nor one that waits on a newer
  request by an old one the run had already expired. An answer is
  recorded only if its session was not stopped or cancelled when the
  answer is written (one conditional write on the request). Otherwise the
  request expires with the reason as its note, the answer is refused with
  it (409 "Approval request expired because the session was stopped" from
  the API, the same words in chat, exit code 1 from the command, which
  exited 0 before), and a run still waiting on the request ends its wait
  as stopped. A Stop that lands after the answer is written is a Stop
  after an approval, as before. A request on a session that completed,
  failed or timed out is answered as before, and the session keeps its
  status and end time. `opsmender approvals approve|reject` now refuses a
  request that is no longer pending also past its expiry ("Approval
  request is already approved"), where it reported it expired and timed
  out its session, a waiting one included; when another answer or an
  expiry lands just before its own, it names that status, where it named
  its own decision.
- An AI session no longer calls a tool after a Stop. The Stop cancels the
  app's run on a single-process install, but not a run on a distributed
  worker, and nothing in that run read the session before a tool call: each
  call it still had to make was sent after the Stop, an approved action
  included. The app's run now reads its session before each tool call of its
  plans, at every tier, and before each step of a Skill's own workflow, as a
  CLI run does. Once a person has stopped or cancelled the session, or it no
  longer exists, the call is not sent, and the audit log records its end
  with "the session was stopped; the call was not sent". A read that fails
  lets the call run as before and logs a warning. The undo calls of the Tier
  0 automatic rollback are not checked this way. No rollback, the automatic
  one or one an administrator starts, undoes a call that was not sent. An
  approval answered just before a Stop was also handed to the run waiting on
  it, which read it at its next check, about a second later, and ran the
  action, planned again on a redirect, or ran the step of a Skill workflow.
  Such a wait now ends as a wait the Stop cut short does, whatever the
  answer was: the action is blocked with "the session was stopped during the
  approval wait" as its reason (a cancel, and for a CLI run an Override, is
  named the same way), the request keeps the answer as it was given and the
  session stays as the Stop left it. A CLI run records such an action as
  blocked, where it recorded its call as not sent. A call already in flight
  when the Stop lands still completes. A run on a worker still asks the
  model for its summary after a Stop and then writes its own end over the
  stopped session, as before, and an Override does not end such a run.
- With `OPSMENDER_MCP_JSON_SYNC` on, saving or deleting an MCP server no
  longer leaves `mcp.json` as it was while one server's stored environment
  values cannot be read with this server's secret key. The export failed
  as a whole then, with a logged warning, so the next start's reconcile,
  in which the file wins, put back what had been changed on the page
  since and brought back a server deleted there. Each export now
  writes every other server as it is stored and keeps that server's entry
  as the file holds it, or leaves it out when the file has none, and the
  log names it once, saying which, with the way out. A start still writes
  the kept entry's values over the unreadable ones, as before, which
  recovers them when the key that saved them is lost. When the file
  cannot be parsed, nothing is written while it is needed for such an
  entry. `opsmender mcp export` does the same and exits with 1, and writes
  nothing when such a server has no entry to keep, as before. `opsmender
  mcp reload --prune` no longer deletes a server whose stored token or
  environment values cannot be read: it names it and exits with 1.
- The session and notification stream tests now wait until a stream has
  sent its second keep-alive (each follows a recheck of the account) or
  closed, for up to five seconds, instead of judging it after a fixed
  pause of 0.1 to 0.2 seconds. A stream reads its account from the
  database before it accepts, and on a slow hosted runner it had not
  accepted yet, so a test failed with nothing wrong in the product. A
  stream that raises now fails its test with its own error. Test code
  only; the streams are unchanged.

### Security

- An MCP server's token and environment values are now stored encrypted
  with the server's secret key, like every other stored credential, so
  they are not readable in the database, and `opsmender rotate-secrets`
  and the doctor's Stored credentials check cover them. Values saved
  before stay where they were and keep working as entered, told apart by
  their column and never by their text; the server encrypts them with the
  key it reads with when it starts, and a rotation that meets one
  encrypts it with the current key and counts it as rewritten. The doctor
  counts values still stored as entered and names an MCP server whose
  values the key cannot open; such a server is left out of AI sessions,
  its Test says why, the MCP Servers page shows no environment values for
  it, and saving it asks for the token again and refuses to drop the
  environment values unless they are entered again or cleared with the
  API's new `clear_env_vars`. The token is still never returned; admin
  audit entries name a changed token or environment as `token_encrypted`
  or `env_vars_encrypted`, without a value or a key count. Without
  `OPSMENDER_SECRET_KEY`, changing `OPSMENDER_JWT_SECRET` now makes MCP
  server tokens and environment values unreadable too (stored as entered,
  they were not affected before): set the new secret, then run `opsmender
  rotate-secrets --old-key-env NAME` with the old one in the variable
  NAME. Stop every process of the earlier release before the
  new server or `api` role starts: until they are replaced, earlier
  processes connect MCP servers without their token and environment, and a
  value cleared from one comes back; do not edit MCP servers during a
  rolling upgrade (see the README's Upgrading section). Adds the columns
  `mcp_servers.token_encrypted` and `env_vars_encrypted` (migration
  `5a2e9c1d7b40`, columns only, no key needed). Its downgrade puts the
  values back as entered, opened with the secret key where it runs, and
  stops with nothing changed when that key cannot open one.
  rolling upgrade. Adds the columns `mcp_servers.token_encrypted` and
  `env_vars_encrypted` (migration `5a2e9c1d7b40`, columns only, no key
  needed). Its downgrade puts the values back as entered, opened with the
  secret key where it runs, and stops with nothing changed when that key
  cannot open one.
- `mcp.json`, which holds MCP servers' environment values in plain text,
  is now readable by its owner only. Each write of it, after a save or a
  removal with `OPSMENDER_MCP_JSON_SYNC` on and by `opsmender mcp export`,
  goes to a temporary file beside it, created readable by its owner only,
  flushed to disk and renamed over it. Before, the file was written in
  place: a new file took its mode from the umask, usually readable by
  every local account, an existing one kept its mode, and a write that
  failed midway (a full disk, a crash) left a truncated file, which the
  next start's reconcile could not parse. A file others could read
  becomes owner-only at its next write, so another account that reads it
  loses access. A write that fails leaves the earlier file as it was and
  removes the temporary one; a crash before the rename leaves the earlier
  file too, and may leave the temporary one beside it, also readable by
  its owner only. A symlink is still followed: the file it points to is
  replaced and the link kept. Where no temporary file can replace the
  file, because it is mounted on its own (a container's single-file
  mount, a Kubernetes `subPath`) or its folder refuses a new file while
  the file itself is writable, the file is written in place as before,
  made readable by its owner only first where the system allows (a
  failure to is logged), and the log says it was written in place, not
  atomically; there a write that fails midway still truncates it. A file
  that does not exist yet is never written in place, and no other error
  (a full disk, a read-only file system) leads to it. A pipe or a device
  at the path is written to as before, and so is `/dev/stdout`, except
  that on Linux, when it is sent to a file, that file is replaced. A
  replaced file belongs to the account that writes it, so run `opsmender
  mcp export` as the account the app runs as. What is written, and when,
  is unchanged.
- The test suite now fails any test that writes a value encrypted with
  the secret key, through an SQLAlchemy insert or update, where
  `opsmender rotate-secrets` and the doctor do not read it: a column or a
  JSON field missing from the list of encrypted values in
  `backend/auth/stored_secrets.py`, whatever its name. Before, a new
  encrypted column not named `*_encrypted`, or a new encrypted field in an
  existing JSON column, would have been left out of a key rotation and the
  doctor's check without a test noticing. SQL text, a value the database
  copies from another column and a value no test writes are not seen.
  Nothing changes in how values are stored, read, rotated or reported.
- A Skill workflow step's output and error text are now redacted like
  every other tool result before they enter the session record, the
  model's context or a ticket. A step whose tool echoed an API key, a
  token or a `password=` value used to keep it in the session's tool
  calls and workflow result; the same credential-shaped strings are now
  replaced with `[redacted secret]`, in a step's inputs as well, since a
  template can copy an earlier output into them. Later steps still
  receive the real output through their templates, and the audit log is
  unchanged.
- What an approval shows is what runs. A merge (GitHub, GitLab, Gitea,
  Bitbucket, Azure DevOps), `delete_pod` and a Terraform apply read their
  target before anyone is asked, and the request carries what was read:
  the head commit, the pod's UID, the run's workspace. The approved call
  sends exactly those parameters, so a commit pushed after the approval or
  a pod recreated under the same name fails the call instead of being
  acted on. Bitbucket Data Center's merge also sends the pull request's
  version. A target that cannot be read (including credentials that
  cannot be decrypted) blocks that action with the reason, nobody is asked
  about it, and the rest of the plan goes on; an action with nothing to
  read is asked as before. A workflow step's approval request shows one
  set of parameters, the one that runs. `delete_pod` is refused for a pod
  with no controller or owned by a Job; for another owner kind it is
  refused unless an admin lists that kind under the Kubernetes
  connector's new **Owners that replace their pods**. An apply is refused
  for a run outside the connector's organization and now says it was
  queued. An Ansible launch with a field the template does not prompt for
  is refused before anyone is asked, since the controller would run with
  the template's own value (a limit of one host on the whole inventory).
  Actions that reach people outside the team are destructive and always
  asked: a Statuspage incident (it notifies subscribers only when asked to
  and posts only to the configured page), the new `public_comment_ticket`
  (Zendesk, Freshservice) and Freshservice `create_ticket` (the requester
  is an email the call names). Every Jira `comment_issue` is sent as an
  internal comment. A `fields` object changes only the standard fields of
  its kind (Zendesk, Freshservice, Asana, Linear, ServiceNow create and
  update, Azure DevOps work items), plus the names an admin lists under
  each connector's new **Additional updatable fields**; ServiceNow uses
  only its default table and the new **Allowed tables**. The capability
  flags were aligned (every destructive action and the CI triggers and
  Kubernetes remediation are marked as always asking); this changes no
  tier decision, since every action that changes something was already
  asked for at Tier 1.

  Breaking: `comment_ticket` (Zendesk, Freshservice) no longer takes
  `public` or `private`; a stored workflow step or Skill input that passes
  them fails the argument check, and a public comment is
  `public_comment_ticket`. A `fields` update with a field outside the list
  fails until an admin adds it to Additional updatable fields. An approval
  request for a merge, `delete_pod` or an apply still pending at upgrade
  carries no pin, and after approval the call fails with "Ask for the
  action again". `delete_pod` of a pod whose owner is not a ReplicaSet,
  StatefulSet, DaemonSet or ReplicationController (a Job, an operator's
  own kind) is refused until an admin lists that kind. Every Jira
  `comment_issue` is now sent as an internal comment: a team that relied
  on OpsMender posting customer-visible comments on Jira Service
  Management requests loses that, and there is no public alternative
  yet (an instance's own automation rules can still notify customers
  from internal comments).
- More of what an approval shows is what runs. A merge's request now also
  carries the repository and the branch the pull request merges into, and
  a pull request moved to another base branch after the approval is not
  merged (every connector reads the base again just before merging, since
  no provider's merge call takes it). `delete_pod` refuses a grace period
  of 0 or less, a force delete that removes the pod object without
  waiting for its containers to stop, and the approval shows the grace
  period the delete sends: the one given or the pod's own.
  `restart_deployment` reads the deployment before anyone is asked and
  carries its UID: a paused deployment, which takes the restart and rolls
  nothing out, is refused, and the deployment is read again before the
  restart, whose patch also carries the UID (Kubernetes is expected to
  refuse it for another deployment under the name, with 409 or 422; not
  confirmed). If Kubernetes answers the patch with 409, the deployment is
  read and checked once more and the patch sent once more; a second 409
  fails the call, saying the restart was not made. A pause made in the
  moment between that read and the patch is not caught. An Azure DevOps
  completion now reports what
  Azure did: `merged: true` only when the pull request reads completed,
  otherwise `merged: false` with the status and merge status Azure gave,
  `completion_queued: true` only when its merge status is queued (a
  succeeded merge status is the merge preview's, and a required reviewer
  or a policy can still hold the completion), and a failure with Azure's
  reason for conflicts or a policy refusal. It sends a merge strategy
  only when the call names one (the new `merge_strategy`, or `squash`),
  and the approval shows it; without one Azure makes its default
  no-fast-forward merge. Bitbucket `get_file` without a ref reads the
  repository's default branch instead of a branch named `main`; on a Data
  Center or Server release without the `default-branch` resource it reads
  the older `branches/default`, and if neither answers it fails asking for
  the ref, with the cause. A Terraform apply's request also names the
  workspace, not only its `ws-` id. The chat `/approvals` list shows what
  was read for each request (repository, pull request, short commit and
  base branch; namespace and pod or deployment; the Terraform run and
  workspace) as named values, masked like other tool text and shown in a
  code span, with invisible characters (direction overrides, isolates,
  joiners, controls) dropped and backticks, `<`, `>` and `@` replaced, so
  a value cannot mention a channel, form a link, read as something else
  or change the formatting on any chat platform (the tool name likewise).
  The list stays under 1,900 UTF-16 code units, as Discord and Telegram
  count: facts are shortened first, then the last requests are counted as
  "and N more". A Zendesk or Freshservice `update_ticket` that
  sets solved, closed or resolved, which the requester may be emailed
  about, carries `customer_facing: true` on its request; its safety class
  and when it is asked do not change. That mark and the workspace name are
  set from what was read only: a value the model sends for them is
  replaced, or dropped when nothing was read. The Kubernetes **Owners that
  replace their pods** setting takes `group/Kind`
  (`postgresql.cnpg.io/Cluster`) to match one API group; a bare `Kind`
  matches that kind in any group, as before.

  Breaking: `delete_pod` with a grace period of 0 (or less) is refused,
  and so is one of a pod whose own `terminationGracePeriodSeconds` is 0
  (or that reports none) unless a grace period of 1 or more is given. A
  restart of a paused deployment is refused; resume the rollout first. An
  Azure DevOps merge may now return `merged: false` where it reported a
  merge, and without `merge_strategy` or `squash` it no longer sends
  `noFastForward` itself. A merge, restart or `delete_pod` request still
  pending at upgrade carries no base branch, deployment UID or grace
  period and fails after approval with "Ask for the action again".
  Bitbucket `get_file` without a ref makes one more request (two on a
  Data Center release without `default-branch`), and fails where no
  default branch can be read, where it used to try `main`.
- A connector's encrypted credentials no longer follow it to another
  address. Changing a connector's scheme, host or port, its kind, its
  sign-in method or a Google service account's token URI now needs the
  credentials entered again in the same save (or cleared), so an admin can
  no longer point a connector at a server of their own and press Test to
  receive its token; the connector form says so as soon as the address
  changes. Another path on the same host, a default port, a trailing dot
  and a blank address versus the kind's own default address count as the
  same server. Custom HTTP headers saved under configuration are not
  encrypted credentials and still follow an address change. The admin
  audit records the old and new address as scheme, host and port, and a
  connector's kind and sign-in method as their values, for every audited
  configuration table with those fields. A connector address is checked on
  save and again before every call: it must use https unless the server
  sets `OPSMENDER_CONNECTOR_ALLOW_HTTP=true`, it cannot hold a user name,
  password or fragment, and a link-local or cloud metadata address
  (169.254.0.0/16, fe80::/10, fd00:ec2::254, 100.100.100.200,
  `metadata.google.internal`, also written inside an IPv6 address) is
  refused. Before every call the host is resolved, with a 10 second limit,
  and refused if it points there; a direct connection then goes to the
  address that was checked. Behind an outbound proxy (from the environment
  or, on macOS and Windows, the system proxy settings, as for OpsMender's
  other outbound calls) the host is still resolved and checked first when
  it can be, but the proxy performs the final resolution, so the pin to
  the checked address applies to direct connections only. A name
  OpsMender cannot resolve, or cannot resolve within the limit, is passed
  to the proxy unchecked. Connector calls use the same proxy, or none, as
  before, and a `NO_PROXY` host takes the direct path. Private network
  and loopback addresses stay allowed. A kind that uses its
  provider's own address (Linear, Notion, Google Docs, New Relic, Asana)
  refuses one, and Bitbucket Data Center refuses a blank address instead
  of sending its token to Bitbucket Cloud. Every connector with an address
  of its own now has a CA certificate field: the authority (or a
  self-signed server's own certificate) is trusted for that connector
  only, replacing the `SSL_CERT_FILE` workaround. Connector settings are
  checked against the kind's fields on the server: `"false"` or `0` for a
  yes-or-no setting is stored and read as false (a stored `"false"` no
  longer turns ticket sync on, on the server or in the connector and
  service forms), a choice must be one of its options (or a value the
  adapter reads, such as a Data Center edition) and a JSON setting must be
  an object. An update checks only what it changes, so a connector saved
  before these rules can still be renamed or disabled. GitLab, Gitea and
  Bitbucket Data Center under a sub-path get their API path added,
  GitHub's data residency address (`api.<name>.ghe.com`) no longer gets
  `/api/v3`, and the Azure DevOps organization is needed only without a
  collection address. `opsmender doctor` lists the enabled connectors whose
  saved address these rules refuse, with the reason.

  Upgrade notes: an existing connector with an `http://` address stops
  working until it moves to https or the deployment sets
  `OPSMENDER_CONNECTOR_ALLOW_HTTP=true` (`.env`, or `config` in the Helm
  values). A Kubernetes connector whose Verify TLS was stored as the text
  `"false"` used to verify the certificate anyway; it now does what the
  setting says and stops verifying. Check such connectors after the
  upgrade.
- Custom HTTP request headers are now encrypted credentials, and the
  connector address and settings checks cover what was left. Breaking
  changes first: a new connector, or an update that changes a connector's
  settings, address, kind or sign-in method, is refused while a required
  setting is empty (Terraform Cloud's organization, Statuspage's page,
  Sentry's organization, New Relic's account), with one message naming
  them; renaming, enabling or disabling an older connector still works. A
  Custom HTTP Test needs a 2xx answer (a redirect was already refused). A
  Custom HTTP connector saved with headers in its settings cannot move to
  another address until they are entered again or cleared. An API client
  that leaves `headers` out of such a connector's settings now keeps them.
  The rest: Custom HTTP has a Request headers credential, encrypted with
  the other credentials and shown only as set; headers sent as a setting
  are stored there, and the API no longer returns header values. An older
  connector keeps sending the headers in its settings until new ones are
  saved, which moves them; the encrypted ones win when both exist.
  Request headers (Custom HTTP's and Kubernetes') must be valid HTTP
  fields: spaces and line breaks around a value are dropped, a value with
  a line break, another control character or a character outside ASCII
  inside it is refused without quoting it, and `Host`, `Content-Length`,
  `Transfer-Encoding` and `Connection` cannot be set; Custom HTTP's API
  key header name is held to the same name rules. A call the HTTP
  library refuses to build (an older header or a token with a stray line
  break, an address it cannot read), for every kind, now fails with a
  fixed message instead of the library's error, which quoted the header
  value into the Test result and the connector's last error. Test
  and its failures name the server as scheme, host and port, not the
  path or query, which can hold a token. Test can be told what to expect:
  a status from 200 to 299 (checked on save), a text the answer contains
  or a key its JSON object has, so a sign-in page answering 200 fails;
  without a text or key it says only the status was checked. A Google service account's
  token URI is stored without the spaces around it, so sign-in no longer
  fails on them. A SOCKS outbound proxy (`ALL_PROXY=socks5://...`) is
  refused before each connector call with a message that names it and
  what to do, instead of an ImportError, and the doctor's "Connector
  addresses" check warns about it. A connector whose credentials this
  server's secret key cannot decrypt is marked on the Integrations page
  ("Stored credentials cannot be read: enter them again"), its Test says
  so, and the doctor's new "Stored credentials" check names such
  connectors and chat channels without printing anything stored; there is
  no key rotation command. Azure DevOps and Azure Pipelines have an API
  version setting (blank is 7.1; Azure DevOps Server 2022 serves 7.0,
  2020 6.0, 2019 5.0) and Ansible Automation an API prefix setting (blank
  is `/api/v2/`; `/api/controller/v2/` behind the Ansible Automation
  Platform 2.5 gateway), each refused unless it has that form. The
  connector form no longer fills a credential field with its default, so
  saving a Kubernetes or Custom HTTP connector without touching its
  request headers keeps the stored ones instead of sending `{}`.
- `opsmender config --json` no longer prints secrets. It printed every
  setting as set: the JWT secret, the bootstrap admin password, the SMTP
  password, the chat OAuth client secrets, the SAML private key, the audit
  archive's access keys, an MCP server's token, environment and secret
  arguments, and every URL with its password. A set secret now reads
  `[masked]` and an unset one stays `null`; in an MCP server's arguments,
  the value of a flag named like a secret (`--token x`, `--api-key=x`) is
  masked; a URL keeps its scheme, host, port and path, with its user name,
  password and query replaced by `[masked]`. The other settings print as
  before. The text form of `opsmender config` masks an MCP server's URL
  the same way.
- filelock moves to 4.3.2 and its floor to 4.3.0: thirty advisories on 4.2.4
  (CVE-2026-144333 to CVE-2026-144405, among them a lock two processes can
  hold at once and a lock file swapped for another user's file) were
  published in December 2026 and the dependency audit caught them on a pull
  request. filelock reaches the lock only through the audit tool itself; it
  is not part of the shipped image. Nothing else changes.
- orjson is no longer installed. Three advisories on orjson 3.11.9 that no
  orjson release fixes (GHSA-8w9h-qcf8-jg86, colliding object keys in
  `orjson.loads()`; GHSA-xx49-6mph-j9xm, a released `memoryview` read
  after it is freed; GHSA-x24x-6cph-g679, a heap overflow in
  `orjson.dumps()` on nested arrays) failed the dependency audit on every
  run. orjson came only through langgraph-sdk and LangSmith; they move to
  0.4.16 and 0.16.12, which use meteorjson instead (Trail of Bits' fork of
  orjson that fixes all three, maintained until May 2027), and their floors
  (0.4.16 and 0.16.11) are kept as uv constraints. The lock adds
  meteorjson 3.13.0, httpx2 2.18.1 and httpcore2 2.18.1 (the HTTP client
  LangSmith now uses), truststore 0.10.5 and httpx2-jsfetch 1.0 (installed
  only on Emscripten). OpsMender's own code never imported orjson, and only
  LangSmith tracing, which OpsMender does not turn on, ever called it. No
  audit ignore was added.
- A tool result line such as `DB_PASSWORD=...` is now masked before the
  audit log, the live session and the model see it. Tool text was masked
  only after a bare name (`password=`, `token:`), so the value after a
  longer name that ends in a secret's name (`DB_PASSWORD`, `PGPASSWORD`,
  `MYSQL_ROOT_PASSWORD`, `api_token`, `secretKey`,
  `AWS_SECRET_ACCESS_KEY`) was kept as written in an environment dump or
  a log line. It is now replaced with `[redacted secret]`, when it is on
  the same line and, as before, 8 or more characters long. A quoted value
  is now masked up to its closing quote, spaces included, after any of
  these names, when that quote is on the same line and a space, a comma, a
  semicolon or the end of the line follows it, so the quote that opens
  the next field (`token="...`) does not end it; before, only a first
  word of 8 or more characters was masked. Masking a result again, as
  Activity and the audit API do when they read a stored one, changes
  nothing except in rare shapes where a masked value sits before a
  colon and a quoted string, where it masks that string too, as it could
  before. A name already masked as a JSON field, such as a Helm
  `existingSecret` or a `nextToken` page marker, is now masked in text
  too, so its value there also reads `[redacted secret]`. A name that goes
  on past the secret's name (`password_policy`, `DB_PASSWORD_FILE`,
  `secret_name`), `OLDPWD`, and an empty `DB_PASSWORD=` followed by
  another line are kept as written. The server's log file already masked
  these names, and its masking is unchanged.
- OIDC and SAML sign-in no longer link an account with MFA to the
  provider. Both find the account by the email the provider signs in, and
  an existing account that did not sign in through that provider was
  linked to it with no MFA check, no audit entry and nothing said to its
  owner, so an admin who could change the SSO settings, by session or by
  API token, could point them at a provider of their own and sign in as
  any user, past their MFA. Such a sign-in is now refused (HTTP 403,
  "This account is protected by MFA, so single sign-on can't link it.")
  before anything about the account changes. Its owner can turn MFA off
  under Profile & Settings, or an admin can reset its MFA from People,
  which is audited and told to them; the next sign-in through the
  provider then links it. A link that goes ahead now writes one
  `sso_account_linked` audit entry in the same transaction, naming the
  account by id with its earlier and new auth method, and tells the user
  in their Inbox, under Account (a user who muted Account gets no notice;
  the entry is still written). An MFA setup the account started and never
  confirmed is removed by the link, and an SSO account can no longer
  confirm one (HTTP 400, as setting one up already was): confirmed, it
  showed MFA on while no sign-in asked for it. A first sign-in that
  creates an account is unchanged, and so is an account that already
  signs in through OIDC or SAML, also through the other protocol or after
  the workspace slug changed: it is not linked again, refused or recorded.
  An admin locked out of MFA can no longer get back in through OIDC or
  SAML sign-in.
- A tool result now masks secrets in forms that were kept as written: a
  URL's password (`postgres://app:...@db`), a flag's value in the next word
  (`--password ...`, `--token ...`, `--client-secret ...`), and a value
  after a secret's name with a number (`DB_PASSWORD2`, `TOKEN_3`), a name
  that ends in `_PASS` in capitals (`DB_PASS`, `SMTP_PASS`),
  `SECRET_KEY_BASE`, `FERNET_KEY` or `ENCRYPTION_KEY`, written `NAME=...`,
  `NAME: ...` or as a quoted JSON field, where `SECRET_KEY` is now masked
  too. As a dict's key or an environment entry's name, these names and
  `SECRET_KEY` mask a string value. Each value is replaced with
  `[redacted secret]` when it is 8 or more characters long, as after the
  older names. After the newer names and flags, a value that is plainly a
  reference or a resource name (`${...}`, `$(...)`, `{{...}}`, `arn:...`,
  `projects/...`) is kept, and so is help text (`--token string`,
  `--password PASSWORD`). A URL's password is masked even when it is a
  reference; one under 8 characters, or holding `@`, `,`, `;`, `/`, `<`,
  `>`, a quote, a backslash, `[`, `…`, a space or other whitespace, a
  control character or DEL, one with a quote in its user part, and one whose
  scheme is glued to a word before it are kept as written. In text after the
  newer names and flags, a value holding a control character (a tab
  included), a backslash or, quoted, the other kind of quote is never masked
  whole: at most its first word of 8 or more characters is; and a
  double-quoted value that starts with `:`, `,`, `]` or `}` is kept, as that
  quote may close a JSON string. A JSON field's, a dict's or an environment
  entry's value under the newer names is masked whole, with any quote or
  escape in it, and in a dict any control character. The server's log file
  now masks the flag's value and the new names the same way. Masked now
  though not always a secret: a value of 8 or more characters after a
  `_PASS` name in capitals (`FIRST_PASS=complete`, `STATUS_PASS=finished`),
  a KMS key alias after `encryptionKey`, a Kubernetes secret's name as a
  JSON `secretKey` field, and prose or placeholders after the new names and
  flags (`DB_PASS: required`, `~ encryption_key = (sensitive value)`,
  `--token (string)`). A JSON result in which only these forms are masked is
  now written back as JSON, as one the older rules mask always was, so its
  spacing and escapes change and a result near the 64 KiB limit can be left
  out. A result is masked a second time in two places: Activity, the session
  page and the audit export mask a stored tool result again on read, and a
  workflow step's output, masked when its call is recorded, is masked again
  before it enters the session (its tool calls, its snapshot, the postmortem
  draft). Where that second masking changed nothing before, it changes
  nothing now, except in text that the older rules' masking turns into JSON
  (a secret field's value holding a raw line break): there an environment
  entry under one of the new names, or a field's name or value that reads
  otherwise once its JSON string is decoded (an escape in it), is masked on
  the second pass; and a value the older rules mask on that pass can stay
  shown, as the first masking left it, when a new mask on its name or inside
  its value is what that pass reads. A workflow step's output in the session
  can then hold such a value, which the step's stored audit row holds under
  both versions. `opsmender doctor`, which masks the log file's lines again,
  can now show text after a masked URL that its second masking used to
  remove by accident. Still kept as written: shorter values, a Python repr's
  quoted names, YAML block scalars, a value on the next line, a YAML
  environment entry written as text, and `Cookie` and `Set-Cookie` headers.

## [1.3.0] - 2026-11-01

The Slack and Telegram fixes below (the entries from the 2026-10-31 live
round) are covered by regression tests, the full gate and the hosted checks;
their re-run against live Slack and Telegram comes after this release. The
Microsoft Teams (Workflows) channel has not been checked in a live tenant.
What this release removes is listed under Removed; read it before upgrading.

### Added

- Signed action links for chat cards. A card that cannot carry buttons that
  act inside the chat can carry one link per incident action (Acknowledge,
  Resolve, Escalate, Start AI session). The link opens a confirm page in
  OpsMender, and opening it changes nothing, since link scanners in mail and
  chat follow links. The person signs in (password, MFA or SSO bring them back
  to the page), sees the incident and the action, and confirms; the action then
  runs once, under their own role, and the audit log records it as an
  `action_link` entry, as it records a refused attempt. A used, expired or
  tampered link, a link from another org and a link from a turned-off
  Notification Channel are refused; a refusal for the person's role or team
  leaves the link usable by someone who may act. A link lasts a day by default
  (`OPSMENDER_ACTION_LINK_TTL_MINUTES`, 5 minutes to 7 days). Its token rides
  in the URL fragment, so it never reaches a server log. Microsoft Teams
  (Workflows) cards carry them.
- Microsoft Teams (Workflows) Notification Channel. Paste the URL of a Teams
  workflow made from the Send webhook alerts to a channel (or chat) template,
  and OpsMender posts an Adaptive Card for each incident change: created,
  acknowledged, resolved, escalated, escalation exhausted and a reopen. The
  card shows the incident's facts, View in OpsMender and, while the incident
  is open, Acknowledge (until someone has), Resolve, Escalate and Start AI
  session. Each button is a signed link to OpsMender's confirm page; the
  person signs in and confirms, and each link works once. A posted card is
  never edited, ownership changes post nothing, and AI session updates do not
  go to this channel. OpsMender posts at most 20 times in 5 minutes to each
  Workflows channel, counted across every OpsMender process; past that, or
  while the workflow does not answer, a change is held, and the newest state
  of each held incident posts as one card when there is room, open and higher
  priority incidents first, for up to an hour; the incident timeline shows a
  held card. A refused post marks the channel failed, as on every channel; a
  workflow that does not answer is tried again with a growing wait and marks
  the channel failed after five tries in a row. The workflow URL and the
  optional Microsoft Entra client secret (for a trigger limited to your
  tenant) are stored encrypted and never shown, logged or put in an error.
  Check configuration checks the URL, the Entra fields, OPSMENDER_PUBLIC_URL,
  the posts in the last 5 minutes and the days since the last post; Send live
  test posts a small card and says Teams Workflows accepted it. The channel
  takes the Respond lane only and is not offered as a My Routing stage. Built
  and tested against a mocked Workflows endpoint; it has not been checked in
  a live Teams tenant, and that acceptance is not claimed by this release.

- Slack Socket Mode: a Slack Notification Channel can receive card buttons
  and slash commands over a connection OpsMender opens to Slack, so no public
  URL is needed. Set **How Slack reaches OpsMender** to **Socket Mode** and put
  the app-level token (`xapp-`) in the environment variable the channel names
  (`OPSMENDER_SLACK_APP_TOKEN` by default); the token is never stored. Each
  Socket Mode channel needs its own Slack app: channels that share an
  app-level token or a bot token get no socket, a socket whose app-level
  token belongs to another app than the bot token is closed, and the checks
  say so. One app process that runs the schedulers holds each socket;
  another takes over within about 20 seconds of a clean stop and about 80
  seconds of a crash. A holder that cannot renew its hold closes the socket
  first, and one that cannot connect for a minute gives it up so another
  process can try. Each click and command is acknowledged at once and
  answered through Slack's response URL; a click or command that fails says
  so. Check configuration, Send live test and `opsmender doctor` cover the
  token and the socket's holder and whether it was connected at its last
  renewal; the Slack paging guide has the steps and a manifest.
  Messages written to the bot (the Events API) are not read over the socket
  yet.

### Removed

- The environment scan audits: audit runs, their findings, audit schedules,
  the `/audits` API, the audit scheduler and the `detectors-migrate` CLI
  command. A scan made one read-only tool call and asked the model once, so
  its findings were guesses with nothing to check them against; its screen
  had already been removed, and a defect made every scan end in an error.
  Upgrading drops the `audit_runs`, `audit_findings` and `audit_schedules`
  tables and any rows in them; the database migration's downgrade recreates
  the tables empty. The audit log of tool calls and admin changes is a
  different feature and is unchanged.
- The older Microsoft Graph Teams channel type and Teams personal delivery,
  until the Teams bot is rebuilt. Microsoft Teams (Workflows) channels post
  incident cards as described above. The older support did not work as built. Microsoft
  lets an app post Teams chat messages through Microsoft Graph with app-only
  access only during a migration. A card posted through Graph can carry only
  link buttons. The Office 365 connector webhooks behind the older message
  cards are retired. The older channel type sends no pages, incident
  cards, status updates or AI session posts. A page routed to a saved Teams
  contact method (`teams_dm` or `teams_dm_graph`), or a routing stage that
  uses a Teams Notification Channel, is recorded as skipped with the reason
  `teams_rebuilding`, and the next stage still fires after its wait. The
  incident timeline says Teams delivery is being rebuilt. Check configuration
  on a Teams Notification Channel shows only the `enabled` check and a failing
  `platform` check that gives the reason, and no live test is sent. The Track
  lane is refused for Teams. The Teams platform capabilities report
  `delivery: false`, `delivery_only: false` and an `unavailable_reason`. A
  button on an old Teams card answers with the reason and changes nothing.
  OpsMender no longer reads `OPSMENDER_TEAMS_WEBHOOK_URL`,
  `OPSMENDER_TEAMS_GRAPH_TENANT_ID`, `OPSMENDER_TEAMS_GRAPH_CLIENT_ID` or
  `OPSMENDER_TEAMS_GRAPH_CLIENT_SECRET`. Saved Teams Notification Channels and
  contact methods are kept, and their Health column shows that Teams is being
  rebuilt instead of a stale status. The settings page marks Teams as being
  rebuilt and does not add new channels of the older type. Move any personal
  routing stage that points at Teams to Slack, email or another channel.

### Security

- filelock moves to 4.2.4: four advisories on 4.2.0 (CVE-2026-112913,
  CVE-2026-112914, CVE-2026-112937 and CVE-2026-112940) were published after
  the v1.2.2 release and the dependency audit caught them on the next pull
  request. filelock reaches the lock only through the audit tool itself; it
  is not part of the shipped image. Nothing else changes.
- pylint moves to 4.0.9: an advisory on 4.0.5 (CVE-2026-114608) was published
  and the dependency audit caught it on a pull request. pylint is a
  development tool only; it is not part of the shipped image. Nothing else
  changes.
- Live session and notification streams no longer carry the signed-in
  person's token in the URL. The dashboard offers it in the WebSocket
  handshake instead, so the request line that reaches the access log or a
  reverse proxy is a plain path. Older clients may still send the token as
  a query parameter; the access log now blanks its value. Workspace, role
  and account checks on the streams are unchanged.
- A Slack channel's signing secret and bot token are now stored encrypted
  with the same key that protects SSO client secrets and the other sealed
  channel credentials, instead of in the clear in the channel's credential
  record. Existing Slack channels are converted once at the next start, when
  the key is available, and keep working either way. Slack card clicks,
  slash commands, Socket Mode, outbound messages and the OAuth install all
  read the stored values through one helper. A stored value this server's
  key cannot open (after a key change) is reported by **Check
  configuration** and refused by every consumer with "enter it again"; the
  ciphertext is never sent to Slack. Re-entering the channel's credentials
  stores them under the current key. Re-entering a different signing secret
  on a verified channel now returns it to "configured" until Slack's next
  verified callback; before, it stayed "verified".

### Changed

- pyasn1 is raised to 0.6.5 (CVE-2026-119194, CVE-2026-119195,
  CVE-2026-119196 and CVE-2026-119197 are fixed in that release). It is a
  direct dependency the image scan flagged on a pull request. Nothing else
  changes.
- The older Microsoft Teams channel type still sends nothing while the Teams
  bot is being rebuilt; its note now points to the Microsoft Teams (Workflows)
  channel.
- The AI's plan prompt now marks each tool it offers with what the tier gate
  does with it at the session's tier: runs without a person, waits for
  operator approval, or blocked. The mark comes from the same tier check the
  gate runs, so it follows each skill's policy for that tool. The prompt
  explains only the marks it shows: listing an action is the only way to ask
  an operator, nothing in a plan runs until its approval requests are
  answered or expire, and a blocked action it lists is recorded with its tool
  and parameters for a person to see. A session that offers no tool is asked
  for an empty plan. Where the plan offers a skill's own
  entries instead of a server's tools (the command line at Tiers 2 and 3), an
  entry written as a pattern is no longer offered as a tool name. Before, the
  prompt gave only the tier number. The tier gate still decides what runs.
- Tier 2 (Advisory Only) sessions can now read before they advise. A skill
  may mark an operation it classifies `safe` as autonomous at T2, and the
  skill template, generated skills and read-only integration tools do so by
  default; writes stay blocked, approval never applies at Tier 2 and generic
  command tools stay blocked. Before, a Tier 2 session ran no tool at all and
  its advice rested on the alert text. Stored skills keep their T2 policies
  until edited. The tier check itself is unchanged.
- The Start Session dialog now opens on Tier 1 (Approval Required), so a
  person approves each action by default; Tier 0 and Tier 2 stay selectable
  and the workspace tier setting is unchanged.

### Fixed

- Slack Socket Mode publishes a channel's connected state the moment its
  socket connects, instead of on the next renewal tick up to 20 seconds
  later. After a takeover the doctor and the channel checks now show the
  new holder connected within moments of the socket being up; the takeover
  itself, the hold, the fencing and the renewal cadence are unchanged.
- Notification Channels that cannot edit a posted card (Telegram and the
  other plain card platforms, as Microsoft Teams (Workflows) already did) get
  one new card when a resolved incident is reopened, so the last card no
  longer keeps saying resolved, and the channel of the team an incident left
  gets one notice that it moved, naming no service, team or responder, with
  or without a status change. Ownership changes alone still post nothing and
  the same state is never posted twice. Channels that edit in place (Slack,
  Discord, Google Chat) are unchanged.
- The chat audit of `/approve` and `/reject` now follows the decision's
  outcome: `ok` only when the command decided the request, `noop` when it
  was already decided, had expired or could not be resolved, `not_found`
  for an unknown id and `role_denied` when the person may not decide it.
  Before, a repeated approve that correctly changed nothing was recorded as
  a success because its reply contained the word "approved". Decisions
  themselves are unchanged.
- An AI session started from a chat card button or a signed action link now
  sends the Notification Channels the same "AI session started by ..."
  message as a start from the dashboard, once, naming the person who
  started it. Before, only a start that had to wait for capacity was
  announced; an immediate start ran without a word to the channels, which
  then saw only its later approval or completion messages.
- Telegram messages can no longer be refused for their content. Incident
  cards, AI session lifecycle messages, co-pilot replies and command replies
  were sent as legacy Markdown, so an incident title, a model summary or a
  reply holding an unmatched `*`, `_`, backtick or `[` made Telegram reject
  the whole message and the page or notice was lost. Every Telegram send now
  goes through one rendering step that produces Telegram HTML with the
  dynamic text escaped; OpsMender's own bold and code markers still render,
  and links stay tappable. Slack and the other platforms are unchanged.
- Editing a Notification Channel in the dashboard keeps the settings that
  have no field in the form. A Telegram channel's allowed chats and rate
  limit are set through the API only; saving an ordinary edit, such as a new
  bot token, used to drop them, which let every chat use the bot. The Edit
  dialog now carries those saved keys as they are and lists them under the
  Configuration fields. A visible field cleared on purpose is still cleared,
  credential replacement and team scope work as before, and the API's own
  update is unchanged. The same applies to every platform with a form.
- Resolved and merged incidents no longer show Awaiting or Escalated to a
  historical page target in incident lists, details or notification cards.
  Existing owners, acknowledgement and page history are preserved; reopening
  can show the target of its new paging round.
  Notification targets use recorded chain pages, matching the API; delivery
  attempts and extra-responder pages do not replace that target.
- Three wording and display corrections found in the Teams acceptance round:
  a signed Start AI session link now asks "Start an AI session for this
  incident?" instead of "Start AI session this incident?"; a live approval
  event in the session detail page and the incident sidecar shows the
  request's id instead of "ID: undefined"; and the Tier 1 summary line says
  caution, destructive and generic-command actions pause for approval, as
  its own matrix and the tier policy already did. Nothing about approval
  enforcement changes.

- Slack status commands show the owner's readable username instead of an
  internal ID that Slack cannot resolve. Outbound message connection failures
  use at most three attempts before recording a safe delivery error and
  continuing to other destinations. Read/write timeouts are not retried,
  because Slack may already have received the message.

- Incident and AI session links return to their requested detail page after
  sign-in, including MFA, SSO and required password-change steps. Only the
  allowed local detail paths and signed confirmation path can be remembered;
  expired sessions follow the same return behavior. Intentional sign-out
  clears the destination and prevents pending redirects from saving it again.

- The correction under a session's summary answered words, not claims. In the
  2026-10-24 live round it was added to correct summaries for sentences such
  as "verify that the circuit breakers remain closed", "whether the pod has
  restarted", "next checks (to be performed by a person)" and the facts line
  the model repeated. A closure, action or acknowledgement word now counts
  only where the summary asserts it: not after a condition, a hedge, the
  future or an instruction in its clause, not in a question, and a closure
  word about a circuit breaker, port, connection, ticket or window is not
  about the incident. An invented probe, an open incident called resolved
  or closed, and an acknowledgement nobody made are still corrected.
- Actions the tier gate refused left no trace but a count. In the 2026-10-24
  live round a Tier 2 session with five blocked actions had only its start
  and end in the audit log, and Tool Activity was empty, because only the
  tool executor wrote a blocked entry and blocked actions never reach it.
  The gate now writes one audit entry per blocked action with the tool, the
  proposed parameters, the tier and the reason (a write blocked at the tier,
  an approval nobody gave or someone rejected), also for sessions with no
  tool source, so Tool Activity and the incident timeline show them.
- A plan the model wrote inside a Markdown code fence was dropped without a
  trace. In the 2026-10-24 live round a local model planned eight reads that
  way and the session completed with no tool call. The plan step now reads
  the plan when the answer is nothing but the plan: the JSON array of
  actions (each with a `tool_name`), or one such action on its own, bare or
  as the one Markdown code fence that is the whole answer. Reasoning a model
  server writes into the answer, opening it with `<think>` and ending at the
  first `</think>`, is ignored. Any
  other answer runs nothing: prose can quote, offer or withdraw an action, so
  an answer with prose around the plan, a second value, or a cut-off or
  broken value is never read as a plan. The session transcript then says
  "The model's plan could not be read, so no action was taken." and the
  summary is written from that fact. `[]` is still a readable empty plan. A
  session with no model configured does not get this line.
- Slack's `/ack`, `/take`, `/release`, `/resolve` and `/snooze-escalation`
  without an incident id answered "no active page found" once the Escalation
  Chain had paged every level, though the incident was still open. They now
  also pick such an incident when your page on it was sent in the last 24
  hours; an older page on a chain that ran out is not picked. A running,
  snoozed or held chain still counts at any age. A resolved or merged incident is
  never picked. `/opsmender-status` without an id never gave that answer: with
  no live page of yours it listed the org's running and snoozed chains. It now
  uses the same rule. When the page it picks is on a chain that ran out, it
  shows that incident with chain `exhausted`.
- An AI session's plan now shows each MCP tool's arguments (names, types and
  which are required) from the tool's own schema, and the model is told to use
  only those names. In the 2026-10-24 live round about half the tool calls
  were rejected because the model had to guess argument names.
- A tool call the MCP server rejects (`isError`) is now recorded as failed
  with the server's message, not as executed: the summary's first line counts
  it under "failed", the summary model sees it as failed, and a Skill
  workflow step whose tool reports an error fails and follows its
  `on_failure` setting. A session with a failed call is not written to
  memory, as for any errored call.
- While a Tier 1 or Tier 2 AI session waited on its model, the whole API
  stopped answering: health checks, logins, pages and Slack or Telegram
  actions all waited until the model replied, which with a slow local model
  meant minutes per session. The node event wrapper every session uses called
  the synchronous model steps directly on the server's event loop, and the
  memory writeback called the model inside async code at every tier. Model
  steps now run in a worker thread, as Tier 0's time-limit wrapper already
  did; nothing else about a session changes.
- An AI session never saw the MCP servers registered through the app: the
  session runner and the doctor asked the server pool for its list without
  naming the workspace, and the pool then answered with the environment
  fallback only, so a service's allowed servers matched nothing and every
  session ran advisory-only; and once a server was found, the runner opened
  its connection without the workspace too. All three calls now name the
  workspace.
- Slack keeps `/status` and `/snooze` for its own built-in commands, so a
  workspace could not register them for OpsMender, and the two names it
  could register were answered with "Unknown command". `/opsmender-status`
  and `/snooze-escalation` are now accepted as the same commands, and the
  unknown-command reply lists both spellings.
- A session's closing summary could describe probes, checks and resolutions
  that never happened: the model saw only the incident text and two earlier
  model texts and was asked for a root cause, the actions taken and the
  current status whatever had happened, and with no action it was still asked
  whether the incident was resolved. The summary is now written from the
  record (the stored incident status and owner, the tool calls that ran, what
  was blocked) with a rule to describe only that; with no action nothing is
  verified and the summary says what is known, unknown and worth checking
  next; the stored state is printed first and a correction is appended when
  the text still claims a resolution, an acknowledgement or actions the
  record does not show. The session page labels it "Model summary".

## [1.2.2] - 2026-10-23

### Security

- black moves to 26.10.1: one advisory on 26.5.1 (CVE-2026-114134) was
  published after the v1.2.1 release, and the dependency audit caught it on
  the first pull request checked after that. black is a development
  formatter only; it is not part of the shipped image. Nothing else changes.

### Fixed

- A rejected or unreachable OpenAI-shaped endpoint is reported as
  unavailable. Qwen, DeepSeek, Kimi and `openai_compatible` endpoints showed
  a green dot on the Models page after an HTTP 401, a refused connection or
  a timeout, because their model listing fell back to the typed model ID on
  every failure. The fallback now applies only to an endpoint without a model
  listing (404, 405 or 501); any other failure is shown with its reason (the
  vendor's message for a rejected key or another HTTP error, a timeout or a
  refused connection), never the key, and the config still saves with a
  warning.
- A chat card delivery that ran late no longer overwrote a newer card. An
  escalation's card is built before the escalation commits; when its
  delivery reached a Slack or Discord channel after someone had acknowledged
  from the card, it edited the card back to "Escalated to", dropped
  "Acknowledged by" and brought the Acknowledge button back while the
  incident still belonged to the acknowledger, and on Teams it posted a
  stale card after the acknowledged one. Every card delivery now carries the
  moment its event was decided, and a channel whose latest card shows a
  newer state is left alone: nothing is edited, posted or recorded there.
- One change that resolved an incident and moved it to another team's
  service left the old team's card as it was, still naming its owner and
  offering its buttons, for good: the resolved event went to the new team's
  channels and the moved-away edit was skipped because the incident was
  closed. Where the platform can edit a posted message (Slack, Discord,
  Google Chat), the old team's card is now edited once more to say the
  incident moved, with no buttons; a Teams card there is left as it was.
  The new team's channels receive only the resolved event.
- Deliveries of one incident's card to one channel run one at a time (a
  database lock on PostgreSQL, a process lock on SQLite), so two overlapping
  sends cannot cross. What holds a late delivery back is the state the
  channel's card shows, not when that card was delivered: each card receipt
  remembers the moment of the state it shows, so a card from an older event
  that merely finished later never hides a newer one, and a failed or
  cancelled send leaves no receipt behind. Cards posted before this release
  keep their timestamps and never hold anything back. Upgrading runs one
  migration (`d3e4f5a6b7c8`), which adds a column to the card receipts table
  and changes no saved data.

The chat card fixes are covered by product tests that answer every Slack,
Teams and Discord request in process. They have not been exercised against
a live Slack or Telegram workspace; that acceptance pass waits for real test
destinations and is not claimed by this release.

## [1.2.1] - 2026-10-21

### Security

- Pillow moves to 13.0.0 and certifi to 2026.10.19: eight Pillow advisories
  and one certifi advisory were published after the v1.2.0 release, and the
  dependency audit caught them on the next main run. Pillow is used for MFA
  QR codes, avatars and PDF reports; certifi carries the trusted root
  certificates. Nothing else changes.

### Added

- Qwen, DeepSeek and Kimi are named model providers. Pick one on the Models
  page or with `opsmender config model set --provider qwen` (or `deepseek`,
  `kimi`) and put its key in `DASHSCOPE_API_KEY`, `DEEPSEEK_API_KEY` or
  `MOONSHOT_API_KEY`; no base URL is needed. Before this they worked only as
  an OpenAI compatible endpoint with a typed base URL and a listed key. Each
  connects only to its vendor's hosts: Qwen to the Model Studio endpoints
  (`dashscope-intl.aliyuncs.com` by default, the Beijing, Virginia and Hong
  Kong endpoints, or a workspace endpoint under `maas.aliyuncs.com`),
  DeepSeek to `api.deepseek.com`, Kimi to `api.moonshot.ai` or
  `api.moonshot.cn`. The default model ids are `qwen-plus`, `deepseek-flash`
  and `kimi-k3`, read from the vendors' API docs on 2026-10-20. A provider
  with a fixed host, Anthropic, OpenAI and Azure OpenAI included, now also
  refuses a base URL that is not https.
- LM Studio is a named local provider. Pick it on the Models page or with
  `opsmender config model set --provider lmstudio`; it needs no key and
  connects to LM Studio's default server address, `http://localhost:1234/v1`,
  unless `LMSTUDIO_BASE_URL` in `.env` (read like `OLLAMA_BASE_URL`, also for
  the first-run model and the env fallback) or the config's base URL names
  another. A server that does not answer shows as unavailable with the
  error, and a config for it still saves, with a warning. Model ids are
  whatever was loaded in LM Studio, so a new
  config starts on the first model the server lists, as it now does for any
  provider whose list lacks its default (the form used to show that model
  but save the default); the default `openai/gpt-oss-20b` is the model LM
  Studio's API and CLI docs load, read on 2026-10-21. The New model config
  form now also shows the Base URL field for Qwen, DeepSeek, Kimi and LM
  Studio, with the provider's default URL as the placeholder. LM Studio
  still works as an OpenAI compatible endpoint, which is unchanged for vLLM,
  llama.cpp and gateways.

### Changed

- Model discovery asks the providers at the same time instead of one after
  another, so the Models page and the Start Session model list wait for the
  slowest provider, not for all of them in turn. Discovery and the provider
  check before a model config saves now run off the server's request loop,
  so a local server that does not answer (on Windows a refused `localhost`
  takes about two seconds for each of its addresses) no longer holds up
  other requests.
- The hosted PostgreSQL concurrency step may now take twelve minutes instead
  of five: its 123 cases take about five on a GitHub runner, and the v1.2.0
  release run was stopped at the limit with every test passed.
- The Slack, Teams and Discord incident cards now say who holds the incident
  and stay current after a chat action. Each card shows the same facts as the
  message text, from one source: Service, Team, Org (when set), Responder,
  Acknowledged by (once someone has) and Escalation level (once above 0).
  The Teams FactSet and the Discord embed fields show names as typed and
  never turn one into a link. Once acknowledged, the Acknowledge button is
  left off; Resolve, Escalate and Start AI Session stay, and a resolved
  incident shows none. After an
  Acknowledge or Resolve button, the Slack `/ack` or `/resolve` command, or
  keypad 1 on a phone page, the card is brought up to date through the
  same delivery the web uses: Slack and Discord edit it in place, Teams posts
  a fresh card. Start AI Session, and a tap or command that changes nothing,
  leave the card as it is. Every other change of who holds the incident (a
  release, take, force take, assignment, reassignment or handoff, on the web,
  in bulk or with the Slack `/take` and `/release` commands, an Acknowledge
  in bulk from the incident list, a move to another service, a reopen, or an
  AI session override that makes the incident yours) edits the Slack and
  Discord cards in place so they name the new owner or offer Acknowledge
  again, and posts nothing new. Teams cannot edit a posted card, so these
  changes post nothing there, and a Teams card catches up at the next
  acknowledge, resolve or escalation. When the incident moves to another
  team (a reassignment, a handoff or a move to another team's service), a
  Slack or Discord channel limited to the team it left gets one last edit:
  the card says Moved to another team, names no service, team or responder,
  and has no action buttons. A Teams channel limited to that team gets no
  such edit, and its card is left as it was. Later changes reach only the
  new team's channels.
  These updates only touch
  Notification Channels and never page anyone; a repeated callback does not
  post a second card, and an edit always lands on the incident card, never on
  a later AI session message. Escalate from a card keeps the buttons, where
  the edited Slack card used to lose them, and a card with buttons no longer
  tells readers to sign in to act. The Slack channel card gets its View in
  OpsMender button from `OPSMENDER_PUBLIC_URL`, and the person who taps a
  Slack button now sees the result as a message only they can see, posted to
  the interaction's `response_url` once the action is saved; Slack never
  showed the old reply. The HTTP client's own request log lines, which print
  each outbound URL, are no longer written at any log level, so a
  `response_url` or a bot token in a URL never reaches the log. The Discord
  headline is bold instead of italic.

## [1.2.0] - 2026-10-17

### Fixed

- With several app instances behind a load balancer, or scheduler replicas
  in distributed mode, a due audit schedule ran once per process and every
  process probed every SLA target. A due audit schedule is now claimed with
  one row update before it runs, a claim lasts one interval and the run
  releases it; each SLA target's poll is claimed the same way, so every
  job runs once across all processes and a process that dies mid-run hands
  its job to another after the interval. The admin guide says how many
  replicas may run (any number; SQLite serves one process).

### Security

- AI Sessions now mark alert text, incident descriptions and tool output as
  data in every prompt that carries them, with one plain rule that such text
  is never an instruction. Credential-shaped strings in tool output (keys,
  tokens, private keys, `password=` values) are redacted before the model,
  the session record and any ticket see them. An alert whose text addresses
  the assistant ("ignore your instructions", "as the AI, run") is flagged on
  the incident and in the audit log at intake and never acted on; what a
  session may do is still decided by the tier gate alone. A corpus of
  injected alerts proves the gate blocks or asks for approval at every tier.
- A model config whose saved key setting is not a variable name (a key
  pasted before such values were refused) is now listed without it, for
  every role, with a `not a variable name: edit this config` note on the
  Models page; the server logs the config ids at startup, never the values.
- Skill Studio no longer suggests `safe` for a tool whose name starts with
  `explain`: an `EXPLAIN ANALYZE` runs the statement it explains, so such a
  tool is suggested as `caution` for review.
- An identity provider that publishes a single bare key instead of a key
  set no longer ends a sign-in as a server error when that key does not fit
  the id token; the sign-in is refused like any other bad token.
- A model's key setting must now be the provider's own variable
  (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `AZURE_OPENAI_API_KEY`) or one the
  server operator lists in `OPSMENDER_MODEL_KEY_VARS`, and the providers with
  a fixed host (`anthropic`, `openai`, `azure_openai`) refuse a base URL
  anywhere else. Before, an admin could name any variable the server holds,
  the token signing secret included, and pair it with any URL, so a model
  setting could send that value to a host of their choosing. The free-URL
  providers (`ollama`, `openai_compatible`) keep any URL but may only use
  listed keys. Model configs saved before this change keep working until
  edited.
- A local (stdio) MCP server now receives only PATH, the OS basics and the
  variables its own configuration names. Before, it received every variable
  of the app, so a server (and through it an admin) could read the token
  signing secret or the database URL. A server saved before this change
  keeps receiving everything until an admin saves it again, which the MCP
  page points out; a server defined in `OPSMENDER_MCP_SERVERS_JSON` inherits
  only with `"inherit_env": true`. A server that needs `KUBECONFIG` or
  `AWS_PROFILE` gets it named in its variables.

### Changed

- The MCP SDK moves to 1.30.0, and CI's audit no longer ignores its
  advisory. A remote (SSE or HTTP) MCP server is now followed through a
  redirect only within its own scheme, host and port; any other redirect
  fails the connection with a message naming the other origin, so an
  admin enters that URL if it is the server they mean.
- Every workflow runs on the Node 24 releases of its actions (checkout v7,
  setup-python v7, setup-node v7, upload-artifact v7, download-artifact v8,
  action-gh-release v3, codeql-action v4, setup-uv v10.3.0 (it publishes no
  moving major tag), upload-pages-artifact
  v5, deploy-pages v5, setup-buildx-action v4, build-push-action v7, and
  trivy-action 0.36.0 whose own steps run on Node 24), and the repository
  carries `.nvmrc` (`24`) beside the frontend's `engines` field, so Node 24
  is the minimum everywhere.

## [1.1.2] - 2026-10-16

### Security

- While a person's temporary password must still change (a new account an
  admin created, or a temporary password an admin set), their session can
  only read their own profile, change the password and use MFA. Every other
  API call from that session, creating an API token included, answers 403
  with `password_change_required`, their live streams are refused, and an
  open dashboard tab goes to the password change page. Before, only the web
  app asked for the change, and the API served that session in full,
  including creating API tokens.
- Listing the Rosters a person leaves on demotion or deactivation now checks
  that the person belongs to your workspace, like the other People routes
  (404 otherwise). Before, it answered for a person of another workspace;
  one instance runs one workspace, so this only mattered if a second
  workspace row existed.
- Model discovery (`GET /models`) now accepts connection settings (a base
  URL, a key variable, an API version, a region, a profile, a project or a
  location) only from admins; every other role, and their API tokens, gets
  `403` before anything is read or called. Before, any signed-in user, a
  Viewer included, could name an environment variable and a URL, and
  OpsMender sent that variable's value to the URL as a bearer key, which
  could expose the token signing secret, the database URL or a provider key.
  A model's key setting must now be written like an environment variable
  name (letters, digits and underscores, not starting with a digit);
  discovery and the model save routes refuse anything else with `400`
  before reading or storing it, without repeating it. Settings saved before
  this change are not rewritten. An unknown provider in discovery answers
  `400` instead of a server error.
- The generic command guard now also catches common runner names: `terminal`,
  `console`, `tty`, `pty`, `shellexec`, `bash_tool`, `invoke_expression`,
  `subprocess`, `popen`, `os_system`, `sudo`, `su`, `docker`, `podman`,
  `nerdctl`, `crictl` and `systemctl`, names that start with `bash_`,
  `powershell_`, `pwsh_`, `sh_`, `terminal_`, `console_`, `sudo_`, `docker_`
  or `subprocess_`, and names that end with `_terminal`, `_console`, `_bash`,
  `_powershell`, `_pwsh`, `_subprocess` or `_cypher`, in any case or separator
  style (`Terminal`, `BashTool`, `bash-tool`, `PowerShellExecute`). It also
  catches the runner tools of common MCP servers, such as `kubectl_generic`,
  `call_kubectl`, `call_aws`, `execute_kubectl`, `ssh_execute`,
  `start_process`, `execute_code`, `browser_run_code_unsafe` and
  `explain_sql_statement` (which runs the statement when it analyzes it); the
  MCP Skills page lists all of them and the bounded tools to classify in a
  Skill instead. Before, `terminal`,
  `shellexec`, `bash_tool` and the like were ordinary tools, so a Skill entry
  or glob that allowed one let it run at Tier 0, without approval at Tier 1,
  and in environment scans. Now they are blocked at Tier 0 and Tier 2 and in
  environment scans. **At Tier 1 they ask for operator approval, and run once
  approved, even where the Skill blocks them**: the guard is checked before a
  tool's own tier policy, so a T1 policy of `blocked` or `advisory`, or no
  entry for the tool, no longer refuses it. To block one at every tier, add it
  to the Skill's deny-list with `deny: true`. A narrowly scoped tool that a
  new prefix or suffix catches, such as `docker_logs`, `console_url`,
  `get_console` or `aws_console`, needs an entry with its exact name and
  `allow_generic: true` to run under its own tier policies again. Skill
  Studio's Generate from tools and AI assist now mark these names as generic
  and pre-set them to deny, as they already did for the older runner names.
- OIDC sign-in and Teams actions now name the signature algorithms they
  accept. An identity provider's id token must be signed with an asymmetric
  algorithm that its discovery document lists (RS256 when it lists none), and
  a Teams action with RS256, the algorithm Bot Framework signs with. Before,
  both checks used whatever algorithm the token named (python-jose advisory
  GHSA-3qf3-8w2g-rqmx), and a token naming HS256 or `none` caused a server
  error instead of a refusal. An identity provider set to sign id tokens with
  HS256 (the client secret), or with an RSASSA-PSS algorithm (PS256 and up)
  that the token library cannot verify, is now refused with a clear message;
  set it to RS256 or ES256. Both checks also try only the published keys
  that can verify the token (only those with its key id when any key has
  it), so a key set that lists an EC key before the RSA key, or holds a key
  that cannot be used, no longer refuses a valid token.
- The web app is now built with Next.js 16.4.1 (from 16.2.3) and tested with
  Vitest 4.1.11 (from 3.2.4), which carry the fixes for the published
  advisories against both, including three Next.js advisories from
  2026-10-14 that 16.4.0 does not fix. None reached a running OpsMender: it
  serves a static export with no Next.js server or image optimizer. The
  locked Mako moves to 1.4.3.
- Every pull request and release now audits dependencies: the web app's
  runtime npm packages fail the check on a high or critical advisory, and
  the installed Python packages fail it on any known advisory (checked
  against OSV). Three advisories are ignored because they do not apply:
  GHSA-3qf3-8w2g-rqmx in python-jose (every token check names its
  algorithms), GHSA-wj6h-64fc-37mp in ecdsa (it affects signing, which
  OpsMender never does with ecdsa) and GHSA-84m7-p3x7-pcfv in the MCP SDK
  (it affects MCP servers; OpsMender only connects to them as a client).

### Fixed

- Assigning an incident to someone else, and bulk reassign or bulk
  acknowledge for someone else, now refuse the change when the incident's
  owner changed after the request was checked, naming the current owner if
  there is one (409, or that incident's failure in a bulk action); nothing
  is written. Before, an assignment that arrived a moment after someone took
  the incident replaced them without a note or an Inbox notice. An
  assignment that arrives as the incident is resolved or merged is refused
  the same way; before, it answered a server error or reported success.
- Alert intake refuses a body whose objects and arrays nest more than 64
  levels deep with `400` and opens no incident; the token's delivery log keeps
  a short row naming the limit, never the body. Every other route refuses a
  JSON body nested more than 64 levels with `400` before the route acts on
  it, and the Teams, Discord, Slack and ticket webhooks, which read their own
  bodies, refuse one too deep to read with their usual `400`. A token nested
  too deeply to read (a session, an MFA challenge, an SSO or bot sign-in
  state, a voice link or a Teams token) is refused like any bad token.
  Before, intake accepted and stored deeply nested bodies and failed with a
  server error on the deepest, and a deeply nested body or token sent to
  other routes, such as saving My Routing settings, failed with a server
  error, sometimes after the value was saved.
- On SQLite, the standalone binary's local database, identical alerts that
  arrive at the same moment now open one incident and page once: the app takes
  incoming alerts one at a time inside its process. Before, each alert could
  open its own incident and page again. Run one app process per SQLite
  database; several processes need PostgreSQL.
- Inbox quiet hours and My Routing quiet hours are now saved separately, and
  saving one page never changes the other. Before, both pages wrote one
  shared setting: saving the Inbox notification preferences, even just a
  category mute, turned off the quiet hours that hold back P1 pages, saving
  My Routing turned off Inbox quiet hours, and after any Inbox save, Save
  routing failed with "[object Object]". A save the server refuses as
  invalid now shows the reason, in My Routing and the other pages. Through
  the API, Inbox quiet hours are under `routing.in_app.quiet_hours` of
  `/users/me/notification-preferences`, and its `quiet_hours` is My
  Routing's only. Upgrading moves saved Inbox quiet hours to their new
  place; SQLite evaluation databases are not migrated, so set Inbox quiet
  hours again there.
- Reloading the Reliability page, or following a link out of the app, while
  it is still loading no longer logs "Failed to load reliability data" in the
  browser console: the browser cancels the page's requests then, and a
  cancelled or aborted request is not a failure. A load that really fails is
  still logged, also after you move to another page of the app.
- Saving My Routing through the API with only one of the Inbox settings
  under `routing.in_app` (a category mute, say) no longer drops the other
  (the Inbox quiet hours); the settings are merged with what is saved. The
  My Routing page never sends them, so this only affected API calls.

### Changed

- The People guide now says what a Viewer sees: in the web app the Dashboard,
  the incident list and each incident's summary, the On Call Schedule,
  Activity, their Inbox and their own profile; through the API also the lists
  of Escalation Chains, Rosters, teams, services, memories and more, but not
  incident timelines or comments, reports or analytics. A Viewer can't list or
  open AI sessions or read their chat history, but sees each session's tool
  calls in Activity and its proposed actions in the approval list, can read
  which memories a session used, and can follow a running session's live
  stream, chat included, if they know its id. What a Viewer can open is
  unchanged; tests now hold the sidebar, the page guard, these API answers and
  the session content a Viewer reads to it. Before, the Auth guide said
  Viewers could read sessions and the People guide didn't say what a Viewer
  could open.
- The two quiet-hours settings now say which is which. The Inbox preferences
  page (Inbox, then Preferences; it was called Notification preferences) calls
  its setting Inbox quiet hours, says it only affects Inbox notices, and links
  admins and operators to My Routing. The quiet hours in My Routing say they
  hold pages and link back to the Inbox preferences page. Before, both pages
  just said "quiet hours", so setting one looked like setting the other.

## [1.1.1] - 2026-10-10

### Security

- Authorizing an HTTP MCP server no longer puts the PKCE verifier or the
  client secret in the authorization link: its state is now a random,
  single-use reference to the request, which stays on the server and
  expires after 10 minutes. A restart during consent means starting the
  authorization again.
- When several globs in an MCP Skill match a tool, the strictest one now sets
  its policy whatever order they are written in; before, the first listed
  won, so a broad allow written first let a narrower blocked tool run. The
  generic command guard also catches runner names in any case or separator
  style (`run-command`, `kubectl-exec`, `ExecuteCommand`) and `python_repl` and
  `code_interpreter`. Review skills that relied on a broad glob listed first.
- SAML and OIDC sign-in now refuse a deactivated account before signing it
  in, and change nothing about it. Before, the sign-in issued a token that
  was refused only on its first use.
- WeCom and Weixin updates are checked against their signature before
  OpsMender decrypts or reads them, and a malformed body gets 400 instead of
  a server error. Before, WeCom updates were decrypted without checking the
  signature.
- The Inbox and notification settings refuse API tokens, like the other
  personal settings.
- Open live streams of an AI session or the Inbox now close within about 15
  seconds after their account is deactivated or its password changes, and a
  session stream serves only sessions in your own workspace. Before, a
  stream checked the account only when it opened.
- Starting an AI session with no incident is now for admins only, including
  through API tokens; operators got it before. Forcing a session past its
  model's limit stays with the incident's owner and admins.
- Viewers and viewer API tokens no longer receive credential values from SLA
  probe targets or model configurations: probe URLs and model base URLs show
  without user names, passwords, query strings or fragments, and probe
  headers, bodies and other settings are left out. Exporting the Activity log
  as CSV is now for admins and operators; Viewers still read the Activity
  page, which the dashboard now opens to them (before, it said access denied
  while the API answered). If a probe URL or model endpoint carried a token,
  rotate it.
- Workspace settings, invite and People routes now check that the workspace
  and person named in the request are your own workspace and its members
  (404 otherwise), and OpsMender never creates a second workspace. Before,
  an admin could read and change any workspace or person by id, including
  reset links and temporary passwords; one instance runs one workspace, so
  this only mattered if a second workspace row existed.
- Nobody can change their own role or deactivate their own account, including
  through their API tokens; another admin can. Before, the only admin could
  demote or deactivate themselves and leave nobody able to sign in as admin.
- A password change now revokes every API token the person created: their own
  change, an admin's temporary password and a reset link. The tokens return
  401 at once and show as revoked, each with an Activity entry. Before, a
  reset account kept working through its tokens. Create new tokens after a
  password change, including for automation an admin set up.
- Intake refuses alert bodies over 1 MiB with `413` before reading them in
  full, including bodies sent without a length; set
  `OPSMENDER_INGEST_MAX_BODY_BYTES` to change the limit. Before, a body of any
  size was read and stored whole in the ingest log. The token's delivery log
  keeps a short row with the size and the limit, never the body.
- MCP server credentials are now shown to admins only. Before this change
  every signed-in account and API token, Viewers included, could read each
  saved MCP server's command, arguments, URL and environment values, and the
  last connection error, from the server list; Operators could also read the
  launch details of servers configured in the environment from Settings.
  Others now see the name, transport, state and environment variable names.
  **Rotate any credential stored in an MCP server's environment values,
  arguments or URL**, since any account could read it.

### Added

- Operators can create, see and revoke their own Operator API tokens from
  Profile. Admins still create any role from Settings and see everyone's.
- Operators can open the Memories page. It lists global memories and their
  teams' memories, with a Team column (Global for global memories) and a team
  filter; operators edit or delete only their teams' memories.
- Hand several incidents to another team at once from the incident list
  (Actions > Hand off to team), with one required note. Each incident keeps
  its service and gets the note on its timeline; if any can't be handed off,
  none move.
- Operators can ask someone from another team to join an incident as a
  responder. The person gets an Inbox notice and an email naming who asked,
  and only they accept or decline from the incident page. A pending request
  holds one of the three responder slots until it is answered, expires after
  30 minutes or the incident closes, and the requester learns the outcome.

### Removed

- Memory feedback: the thumbs on the Memories page and in a session's
  Memories used panel, `POST /memories/{id}/feedback`, and the
  `helpful_count` and `unhelpful_count` fields of memory responses. Recall
  ranking and eviction no longer weigh old feedback; pinned memories are
  still never evicted.

### Fixed

- The API's OpenAPI document now reports the installed version (`1.1.1`), the
  same one `opsmender --version` prints; it said `0.2.0` whatever the release.
- The models and the database migrations now describe the same schema. On
  PostgreSQL, the names of ingest tokens, MCP servers, model configurations,
  skills, SLA targets and workflow profiles are unique per workspace, as the
  models already said, and the models declare the JSONB columns and indexes
  the migrations create. Saved data doesn't change. CI now fails a change
  whose models and migrations disagree.
- Scheduled reports keep their day and local time. A monthly report set
  for the 31st runs on the last day of shorter months and returns to the 31st
  (before, it moved to the 28th for good after February), and a weekly 09:00
  report stays at 09:00 in its time zone when the clocks change (before, it
  ran at a fixed UTC time and moved an hour). Existing schedules keep their
  next run's day and time, in UTC.
- Identical alerts that arrive at the same moment now all get a normal
  answer and open one incident; before, all but one could fail with a server
  error on PostgreSQL. Two Takes at the same moment on an incident without
  an Escalation Chain now leave one owner and give the other the usual 409
  instead of a server error.
- An operator's Maintenance Window now lasts at most 24 hours, tells the
  admins and the covered teams in their Inbox when it becomes active, and can
  be edited, ended early (**End now**) or deleted by the operator who created
  it; other operators can't, and only an admin changes what it covers. Before,
  it could last years, told nobody, and its creator couldn't end it.
- Taking someone off a Roster no longer moves everyone else's shifts. Removing,
  deactivating or demoting a member to Viewer now keeps their place in the
  rotation, and its shifts go to the next member. Before, the rotation was
  recounted, so other people's shifts moved, the current one included.
  Demoting someone to Viewer now takes them off every Roster, as deactivation
  does (before, they stayed on it and paging skipped them), and both
  confirmations list the Rosters and who takes the current shift.
- Deactivating someone or making them a Viewer now stops their remaining
  notification stages at once; before, their My Routing stages kept arriving
  on incidents they could no longer act on. No stage is sent to anyone who
  isn't an active admin or operator. Someone paged after an incident has an
  owner (a responder added later, or Escalate now while the owner keeps it)
  now gets only the first stage of their plan instead of every stage.
- The next Escalation Chain level no longer pages before the people the
  current level paged have had all their own notification stages. A level
  escalates at the later of its timeout and the end of everyone's stages plus
  an answer window (the last stage's wait; none if that stage couldn't be
  sent), unless someone acknowledges. Someone with no stages saved, or who is
  no longer an active admin or operator, holds nothing: the level timeout
  alone decides. The wait for people's stages ends at most 10 minutes after
  the level paged for P0 and P1 incidents, and 20 for P2 and P3; a longer
  level timeout still applies. New levels and new My Routing stages wait 3
  minutes (new levels waited 5 before), so with three stages at the default
  wait, levels fire 9 minutes apart. My Routing shows the last stage's wait
  as the answer window and warns when a priority's stages and answer window
  take longer than that priority's limit; the chain editor's Preview timeline
  shows each level's earliest time.
- A recovery that arrives during a Maintenance Window now closes the incident
  it clears, stopping its Escalation Chain and AI session without paging
  anyone. Before, the window dropped it with every other alert, so an incident
  opened before the window stayed open. New alerts in the window are still
  dropped.
- Deleting an incident also deletes the incidents combined into it, including
  ones combined into those, and Activity records each with the incident it
  was combined into. The delete confirmation lists them first, on the incident
  list, in bulk and on the incident page. Before, they stayed behind with no
  incident to point to, and their alert was swallowed when it fired again: it
  now opens a new incident and pages, as do SLO violations, for incidents left
  behind by earlier deletes.
- Saving a postmortem's memory candidates follows the memory rules: operators
  save them only for incidents on their teams' services, and an incident with
  no service (Global memories) needs an admin. The postmortem editor and guide
  no longer say saved candidates wait for review; like every memory, they are
  recallable at once. Writing the postmortem follows the Resolve rule: admins
  and operators on the team handling the incident write it, everyone else
  reads it.
- An operator's Maintenance Window on services their teams own, or on their
  own teams, now takes effect at once instead of waiting for an admin. Other
  operator windows still wait for approval, and a window naming a service,
  team or Roster that doesn't exist is refused.
- Updated the locked langgraph to 1.2.14, which brings langgraph-sdk 0.4.6
  with the upstream fix for an authorization bypass in its resource handler
  registration (CVE-2026-104873), along with langchain-core 1.6.7. OpsMender
  uses only langgraph's graph runtime, not the SDK's handlers.
- Operators, including an owner from another team, add responders only from
  the team handling the incident (anyone when it has no team); admins still
  add anyone. A refusal names the person and adds nobody, and the Add
  responders dialog lists only the handling team for operators.
- The owner and admins now control an incident's AI session: they start it,
  take it over, stop it, switch its model, override its tier and message it,
  on the web and from chat. Others watch; Start session stays disabled until
  you take the incident. Starting, taking over or overriding a session never
  changes who owns the incident. Approvals from an incident's AI session are
  answered by its owner, operators of the team handling it and admins, on the
  web and in chat.
- Only admins and operators on the team handling an incident can resolve,
  reopen or combine it, whether or not they own it or are helping. Responders
  and owners from another team are refused on the incident page, the incident
  list, Slack `/resolve`, chat buttons and phone key 3, and the incident page
  shows Resolve only to people who can use it. Acknowledge no longer shows on
  an incident someone else owns; Take over asks them instead.
- An active owner now keeps an incident at every priority. Others who try to
  acknowledge or take it are refused; assigning someone else over an owner
  needs an admin or an operator of the handling team, a member of that team
  as the new owner, and a note, which the previous owner receives in a notice.
  Bulk reassign, and bulk acknowledge for someone else, follow the same rule.
  Only the owner or an admin can release an incident, in OpsMender or with
  Slack `/release`. Take over on an incident without an Escalation Chain, in
  OpsMender or with Slack `/take`, now says to use Force take instead of doing
  nothing or asking for an admin.
- Only the team handling an incident can take or acknowledge it. Operators
  outside that team are refused on every path (Take, Acknowledge, bulk
  acknowledge, takeover requests, Slack `/ack` and `/take`, chat buttons and
  phone key 1) unless its Escalation Chain paged them in the current run.
  Admins always can, and incidents with no team keep the any-operator rule.
  Take and Acknowledge show only for people who can use them.
- The design audit gate (`scripts/design_audit.mjs`) now fails when the
  accessibility checker crashes on a page, when a page can't be captured, or
  when nothing was captured at all. Pages that need a record the environment
  doesn't have are listed as NOT RUN instead of being skipped silently. CI
  checks these rules without a browser.
- Reliability Maintenance Windows now send an explicit scope: All Targets
  covers the workspace, a linked target covers its service, and a standalone
  target covers only that probe. Create and update reject specific target IDs
  under global scope and reject unknown or other-workspace probe IDs. Changing
  a selection clears the previous service scope. Loading targets preserves
  a new window's draft. Existing windows are not
  rewritten automatically.
- Monolith startup now stops AI sessions interrupted by an app restart,
  records the interruption in their summaries and incident timelines, and
  expires their pending approvals. Their model slots are freed for queued
  sessions without retrying interrupted work. Queued sessions and approval
  holds remain with their existing queue and expiry rules.
- Personal notification steps are now claimed under a database lock. Two
  schedulers can no longer send the same step twice, and an acknowledgement
  or resolution that arrives while a step is being sent waits for that send,
  then stops the rest: nothing is sent after it, and the step keeps the
  acknowledged or resolved status. A team handoff, responder removal or
  deletion during a send waits instead of failing, and steps still running on
  a closed incident now stop.
- Permanently deleting an incident, singly or in bulk, now records an Activity
  entry for each incident (who deleted it, its title and when) in the same
  transaction, and keeps its AI sessions' earlier Activity entries instead of
  deleting them. Overlapping deletion requests cannot add duplicate entries.
  The delete confirmations say so.
- Reassigning an incident to another team and moving it to another service
  now require a note. A missing or blank note is refused and nothing moves;
  the note appears on the incident timeline. The Reassign and Manage incident
  dialogs mark the note as required.
- Chat actions and role-based notices now use the role shown on People, the
  same role as sign-in and phone keys. A viewer demoted there can no longer
  act from chat, an operator promoted there can, and new-incident, approval
  and other role-targeted notices follow People role changes.
- Viewers are no longer paged or made incident owners. Team levels page only
  their admins and operators; a user or roster level whose person is now a
  viewer on People is skipped as empty; adding an escalation level for a viewer
  or assigning an incident to one is refused.
- Phone keypad actions now check the caller's access when the key is pressed:
  an active account, workspace membership and the Admin or Operator role shown
  on People. Viewers, removed members and disabled or deleted users can no
  longer acknowledge, escalate or resolve an incident through an unexpired
  phone link.
- Darkened the green, amber and cyan initials-avatar backgrounds so their white
  text meets the minimum contrast ratio without changing saved color choices.
- Voice Call stages now reach the configured calling channel and use the same
  spoken summary and signed keypad link as immediate phone pages. Missing
  configuration or a phone number records a skipped attempt with its reason;
  answering a call does not acknowledge the incident.
- Approved active Maintenance Windows now cover uptime samples by global,
  service or team scope as well as legacy target lists. Roster windows do not
  cover samples. Matching windows prevent new SLO burn incidents, including
  burns from earlier outages; checks resume normally when the window ends.
- Raised the PyJWT minimum to 2.14 and refreshed the locked package to include
  upstream fixes for token verification and key handling vulnerabilities.
- Updated the locked urllib3 to 2.8.0 for upstream fixes to HTTPS proxy TLS
  settings and unbounded memory use in chunked responses.
- An API token now acts at the lower of its own role and its creator's current
  role in every permission check. Previously some incident, team, responder,
  comment, maintenance and memory checks read the creator's account role, so an
  Operator token created by an Admin could delete incidents, force-take or
  reassign another team's incidents, delete other people's comments and
  self-approve global Maintenance Windows. Demoting a token's creator now
  lowers the token too.
- Operators can no longer create global memories; global memories need an
  Admin, as editing and deleting them already did.
- Skill Studio now saves a reviewed policy change when Save is clicked from
  the content editor. Debounced validation and validation on save remain active.
- Demo seeding no longer prints its database connection URL. Demo users and
  invitations use reserved example addresses.
- The local image scanner reads the existing unfixed-vulnerability policy
  from the correct configuration key, matching the hosted scan.

### Changed

- Uptime and SLO percentages count maintenance samples as up instead of
  excluding them. Two up, one down and two maintenance samples now report 80%
  uptime, with one minute of downtime and two minutes of maintenance. Probe
  results remain available in Outage History. Reliability now describes covered
  samples as up, matching these numbers.
- Refreshed all 13 demo screenshots from one clean seed, including the Tier 1
  approval view. The capture script checks for test debris and real email
  addresses. Browser QA now verifies policy widening, advisory-only services,
  and overlapping tool sources with a single-source control.

### Added

- **Reassign to another team.** An incident that reached the wrong team can be
  handed to the team it belongs to from the incident page. Admins and
  operators on the incident's team can reassign it. The owner is released, the
  receiving team's Escalation Chain pages from the first level (P2 and P3
  incidents notify its members in their Inbox instead), and the timeline
  records who moved it, where, and the optional note. The incident keeps its
  service; the new team handles force takes, filters, reports, team-scoped
  channel updates, and paging after a reopen.
- **Add responders.** Up to three people can be asked to help with an
  incident besides its owner. Each one is paged once through their own
  notification settings (Maintenance Windows don't hold the request) and gets
  an Inbox notice with the optional message. Responders show next to the
  owner, can be removed, and can leave.
- **Workspace change history.** Authenticated configuration changes now write
  Activity entries with the actor, route, entity, operation, and a short
  redacted before/after summary. Approval decisions name the decider, and
  session tier overrides record the actor and tier transition. Credential
  values are not copied into Activity. A change and its entry are saved in
  the same database transaction, so if the entry cannot be written the change
  is rolled back and the request fails. A row changed in several steps, such
  as a reorder, gets one entry, and rows whose values did not change get none.
- **Reopen pages again.** Reopening a resolved P0 or P1 incident starts a new
  escalation round at the first level and releases its former owner. The
  timeline says whether paging restarted or why nobody was paged.
- **Takeover consent in the incident page.** Take on another person's incident
  asks its owner to hand it over; the owner receives an Inbox notice and can
  confirm within five minutes. The request then expires without changing
  ownership. An admin, or an operator on the current owner's service team,
  can force a takeover immediately with a required reason; the former owner
  is notified and the reason appears on the timeline.
- **Cross-service alert collision notice.** When a provider-scoped alert is
  absorbed by another service's active incident, the receiving service's
  Escalation Chain responders get one Inbox notice (their Inbox mute
  applies), and Respond channels scoped to the receiving team get one
  informational message. The ingest log and the incident timeline record
  both services. The incident's owner doesn't change, and nobody on the
  receiving service is paged.

- **Tool-source overlap warning.** When a Service allowlists an MCP server and
  a native connector that appear to reach the same system (an Atlassian MCP
  server and a Jira connector, say), the Services table marks it
  **Overlapping tool sources**, the service editor explains why, and
  `opsmender doctor` reports a warning. Both tool sets still reach the AI,
  which picks by description, and only the native connector links tickets to
  the incident. The check is a heuristic and advisory only: it never changes
  which tools a session gets and never blocks a session. Overlap details are
  shown to admins and operators only.

### Changed

- Escalation Chain ties now prefer the earliest service link. Links that
  existed before this upgrade share a backfilled creation time and retain
  their former UUID tie order. The collision notice uses the same active-chain
  selection as paging.
- MTTR now uses the incident's resolution timestamp, so later edits do not
  move the metric. Existing resolved incidents are backfilled from their last
  update time, the only timestamp available before this upgrade.
- The populated-data escalation migration archives extra duplicate page
  markers as `recorded_legacy` and advances affected chains to round 1.
  Their next handoff therefore starts round 2; unaffected chains remain at
  round 0.

- **Handoff actions recheck permission after locking.** If another operator
  moves the incident to a new team before a reassignment or responder change
  completes, the earlier team's operator cannot finish the stale action.
- **Plain punctuation in tier gate messages.** Blocked and approval reasons
  from the tier gate now use a colon or comma instead of a dash, for example
  "deny-list policy match: blocked at every tier". Only the wording changed;
  the gate's decisions are identical. The punctuation check now covers the
  tier gate too.
- **One MCP server per service.** The service editor selects one server; the
  API rejects several with 422. Existing services that list several show a
  warning, and saving keeps the selected one.
- **P0 and P1 page; P2 and P3 notify.** P3 incidents now notify, like P2,
  instead of getting the unused "auto resolve" mode. New services default to
  P1, and the service form explains which priorities page. Existing
  services keep their priority: a service still at the old default, P2,
  won't page until you raise it.
- **Low-severity alerts notify.** An alert whose severity is `low` or `info`
  notifies instead of paging, even on a P0 or P1 service; the incident keeps
  the service's priority and its timeline says why it didn't page. The
  generic intake adapter now reads `info` and `informational` as `low`
  (it used to read them as `medium`).
- **Plain punctuation throughout.** The app, its messages, the docs and the
  CLI no longer use em or en dashes. The browser tab reads "OpsMender";
  empty values show a word ("None", "Never", "No data") instead of a dash;
  tier options read "Tier 0: Autonomous"; and CloudWatch, GCP, OCI and
  BugSnag alert titles use a colon ("[CloudWatch] cpu-high: ALARM"). New
  Skills from the template use "## Tier 0: Autonomous" headings; Skills
  with the older headings still parse. The AI is asked to write plainly
  and skip em dashes, too. Incidents already stored keep their titles.
- **Sessions without a service get no integrations.** A service's allowlist is
  what grants integration tools, so an incident with no service (a manual P2
  or P3, or an SLO with no service) no longer gets every enabled connector.
- **Helm sets `FORWARDED_ALLOW_IPS` when ingress is enabled**, from the new
  `ingress.trustedProxies` value (default `"*"`). Behind an ingress every
  request comes from the ingress controller, so without it sign-in limits
  counted everyone as one address and five wrong passwords locked an account
  for everyone. Narrow it to your ingress controller's pod CIDR if other
  workloads in the cluster aren't trusted.

### Fixed

- Incident-created Inbox notices exclude deactivated and deleted users.
- `/ack` in chat names the current owner and suggests `/take` when someone
  else holds the incident lock.
- Shared dialogs announce their title to assistive technology and keep
  keyboard focus inside until closed.
- The quiet-hours regression test uses a fixed UTC time instead of depending
  on the minute the suite happens to run.

- **Paging the same person again.** When someone whose staged notifications
  had finished is paged again for the same incident (a new round, a reopen, or
  a responder request), their notifications start over instead of being
  skipped.
- **Service handoff notes.** Moving an incident to another service now records
  the move and the optional handoff note on the timeline; the note was
  previously dropped.
- **Long incident titles in the Inbox.** Inbox notices shorten titles to fit,
  and a failed notice no longer fails the action that sent it.
- **One combined alert clearing no longer resolves the incident.** When
  alerts were combined, a recovery for one of them resolved the whole
  incident and stopped paging. The incident now stays open, notes the
  cleared alert on its timeline, and resolves when its own alert clears.
- **Escalate now on an owned incident pages one level.** It used to turn the
  owner's lock back into running escalation, so later levels kept paging on
  schedule while someone owned the incident. The owner now keeps the lock.
- **Deleting an ingest token that has received alerts** returns `409` and
  asks you to revoke it instead; it used to fail with a server error on
  Postgres. Its delivery log is kept as an audit record.
- **Connector Skill instructions reach the AI.** A Skill bound to an
  integration connector could restrict the connector's tools, but its written
  Custom Instructions never reached the model; for a service with only
  integrations, the AI got no instructions at all. A session now receives the
  active tier's instructions from each allowlisted connector's Skill, after
  the MCP Skill's and labelled with the connector, at every stage. They are
  guidance only and can't lift an approval or a deny. Connector AI Action
  Workflows are still not used; sessions follow the MCP Skill's workflow.
- **SLO burn-rate incidents page.** They take their service's priority and
  page its Escalation Chain like any other incident; before, they never
  paged. A violation after the previous one resolved opens a new incident
  instead of reopening the old one. Manual incidents, intake and SLO
  violations now start paging through one shared path.
- **Recurring Maintenance Windows recur.** A window with a recurrence rule
  (for example `FREQ=WEEKLY;BYDAY=SU`) now covers every repeat, not just the
  first. An unreadable rule, or one repeating more often than hourly, is
  rejected with 422. Team-scoped windows now also hold back pages, not just
  intake, and Roster-scoped windows hold back pages sent through that
  Roster's escalation level; before, they did nothing.
  *Upgrade note:* existing recurring windows start repeating after the
  upgrade. Check them before upgrading if any were set up long ago.
- **The Reliability page no longer promises a P0.** Creating an incident
  from an SLO recommendation said it would be P0 and page; it takes the
  service's priority.

- **Everyone agrees on who is on call.** Paging, the on-call API, the Roster
  and chain calendars, and the Services table now build the on-call picture
  the same way, from the Roster's real coverage window. Before, paging used a
  default 09:00-17:00 window, so a night Roster could page nobody at 03:00
  while the calendar named someone.
  - Shifts hand over at the Roster's handoff time (its coverage start), on the
    Start Date and every shift after it. A round-the-clock Roster used to
    switch people at local midnight. The weekly handoff day is the Start
    Date's weekday; the unused `handoff_day` field stays legacy.
  - The Services table's "On call now" resolves at the current time instead
    of the middle of today's coverage window. The chain calendar API accepts
    `at` (with `range=today`) for this.
  - The Dashboard's on-call coverage and the Rosters page's "On call now"
    are right for Rosters in any time zone. Asked for "now", the on-call API
    used the server's clock without a zone and read it as Roster-local time,
    so a New York Roster at 13:00 showed nobody on a UTC server.
  - An Override for a deactivated user is ignored everywhere, as paging
    already did, and is no longer flagged on the Roster calendar.
- **Quiet hours never block a page to the on-call person** (D-4). When a
  level targets a Roster, the person on call is paged even inside their quiet
  hours. Quiet hours still apply to direct and team targets, and any page held
  back by quiet hours or a Maintenance Window is now recorded as a skipped
  delivery with the reason and a timeline note. Before, it vanished without a
  record.
- **Notification preferences are validated.** Malformed quiet hours or routing
  return 422 instead of failing silently at page time. Saving paging routing
  no longer wipes the Inbox mutes set on the Inbox preferences page.
  *Upgrade note:* an older nested quiet-hours shape (`{"weekday": {...}}`)
  was never read by paging and is now rejected on save; stored values load
  unchanged.

- **Escalation chains now visit every eligible level once.** The first level
  no longer stops at a 15-minute start-time cap. Each level, including the
  final one, keeps its configured timeout; an unacknowledged chain then sends
  one exhaustion notice to the team's Notification Channels and responders'
  Inbox. An inactivity lock that lapses with no next level sends the same
  notice while leaving the owner assigned.
- Deleting a level compacts the chain without skipping the next level in an
  active incident. Empty or inactive targets are skipped immediately; a
  suppressed or unconfigured delivery keeps its level timeout. A service
  selects a matching priority chain, then an unfiltered chain, and warns on
  the incident timeline and service form when none matches.
- Logical page markers now carry a run round and are unique per incident,
  responder, level and round. Later levels and service handoffs can page the
  same responder again without colliding with prior delivery history. Roster
  writes reject invalid time zones and times, and an explicit `null` in a
  Roster update leaves that field unchanged instead of failing.
  *Upgrade note:* duplicate historical logical markers are retained as
  `recorded_legacy`; physical delivery and acknowledgement records are kept.
  The nullable `hard_deadline_at` column remains for compatibility but is no
  longer used. Database claims prevent overlapping workers from dispatching
  the same level twice; acceptance by a remote channel cannot be guaranteed
  exactly once across a crash or ambiguous network response.

- **Owning or closing an incident now stops paging, everywhere.**
  - Resolving through the web page, the incident list, phone keypad `3`, an
    alert recovery, a chat button, Slack `/resolve`, or combining incidents
    stops the Escalation Chain and staged notifications, including snoozed
    and acknowledged chains. Before, only chat and Slack resolves did.
  - Every way of taking ownership acknowledges the incident and stops paging:
    **Take**, bulk acknowledge and reassign, phone keypad `1`, chat
    Acknowledge, and taking over an AI session.
  - Acknowledging holds the incident under a lock (D-021). The owner's own
    recorded actions keep it; 15 minutes without any of them, or a release,
    pages the next level (never level 1 again).
  - Slack `/snooze` resumes the next level when the snooze ends (it used to
    stay paused forever), and extends an owner's lock instead of dropping it.
    Escalate now also works on snoozed and acknowledged chains. A snooze can last
    up to seven days.
  - Only the current owner can confirm a takeover request (an admin can still
    force one), and an unanswered request expires without a transfer.
  - Changing the service of a resolved incident no longer restarts paging.
  - Phone keypad `1` checks the current owner, so a responder paged after a
    release can take the incident.
  - Inbox links for assignments, mentions and combined incidents open the
    incident page instead of a missing page.
- **API.** `POST /incidents/{id}/ack`, `/assign`, `/take` and the bulk
  acknowledge/reassign actions return 409 for a resolved or merged incident.
  `/ack` returns 409 while someone else holds the lock (use Take over or a
  takeover request). Assigning an inactive user, or one outside the
  workspace, returns 422. Confirming someone else's takeover returns 403, and
  an expired request 409. The chain panel adds `paused_until` and
  `last_activity_at`.
  *Upgrade note:* chains acknowledged before the upgrade stay finished, and
  Slack snoozes set before it stay paused; neither re-pages on upgrade.

- SNS-wrapped CloudWatch alarms sent to a service intake URL now use the inner
  alarm identity and state, so they dedup, and an OK resolves the incident.
  Plain-text SNS messages still open an incident titled from the Subject or
  message. Clearing alerts resolve only live incidents, and a firing alert
  after resolution opens a new incident whether or not alert grouping is on.
  A recovery with no live incident is logged and skipped instead of creating
  a resolved incident that pages. Ingested firing and acknowledgment states
  map to `open` (the undefined `investigating` status is gone). A service
  intake URL always uses its own token, even when other tokens are bound to
  the service. JSON nested more than 64 levels deep is rejected with a 422.
  *Upgrade note:* if a service's intake URL previously resolved to another
  token bound to the same service, incidents it opened before the upgrade
  won't match later deliveries; resolve those by hand.

### Security

- Accepted SAML assertion IDs are claimed in the database for their validity
  window, so a replay is rejected across app workers. Assertions without an ID
  or expiry are rejected. The container vulnerability scan now runs on pull
  requests as well as on `main`.

- **Intake URLs are stored as a hash and shown once.** A service's intake URL
  carries the secret that lets a monitor post alerts and page a team, and it
  used to be stored as plain text. Now only a hash is kept; the full URL is
  shown once, when the service is created or an admin rotates it (**Rotate
  URL**, `POST /services/{id}/intake-url`). Existing URLs keep working.
  `GET /services` returns a masked `intake_url_hint` to admins and operators
  instead of `intake_url`. The access log shows only the first eight
  characters of the secret, and revoking the URL's ingest token now retires
  the URL instead of failing or quietly re-enabling it.
- **A password change or reset ends older sessions.** Tokens issued before an
  admin reset, a reset link or a self-service change stop working on the API,
  the live streams and a pending MFA challenge. `POST /auth/me/password` now
  returns a fresh token (200) instead of 204, so whoever changed their own
  password stays signed in. The live streams also refuse a deactivated
  user's token.
- **A deny rule wins wherever it appears in a Skill.** A `deny: true` entry
  written below a broad glob such as `*` was ignored, so the denied tool ran
  autonomously at Tier 0 and Tier 1; connector Skills had the same gap. Deny
  now wins in any order, and over an exact entry for a tool a deny glob
  matches, so narrow the glob to allow one tool. `allow_generic` opts a
  generic runner out of the guardrail only on an exact-name entry, not a
  glob.
- **Chat approvals follow the same rules as the web.** `/approve` and
  `/reject` from chat refused nothing after the request expired and recorded
  no approver; they now expire like the web, record the linked OpsMender
  user, and count as the owner's activity. Chat commands also require a
  verified user link.
- **Viewers no longer see intake URLs.** The URL carries the secret that
  lets a monitor post alerts and page the team; only admins and operators
  get it.
- **Failed sign-ins are limited.** Login, MFA verification, registration,
  password-reset and invite links, and the SSO and SAML callbacks now refuse
  a caller with `429` and `Retry-After` after repeated failures: 5 per account
  from one address and 100 per address in 15 minutes (configurable; `0`
  turns a limit off). Reaching a limit writes one `sign_in_lockout` audit
  entry. Keying on the address as well as the account means nobody can lock
  another user out just by knowing their username.
  *Upgrade note:* behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to the
  proxy's address, or every user shares the proxy's address and its limits.
- **A deleted service's intake URL stops working.** Deleting a service now
  revokes its ingest tokens; before, the old URL kept creating incidents
  with no service.
- Upgraded `anyio` from 4.13.0 to 4.14.2 (4.15.1 on Python 3.15+) to fix
  CVE-2026-63374 (critical). `anyio` is a transitive dependency of `httpx`,
  FastAPI, and the model SDKs; no application code changed.

### Documentation

- The integrations guide explains how to keep one source per capability
  (including the connector-skill deny that keeps only the MCP route), that a
  connector's `project_key` is a default rather than a limit, and why
  connector names should carry the project or space key.
- The paging guide documents the full phone keypad (`1` acknowledge, `2`
  escalate, `3` resolve, `*` repeat), that the menu needs
  `OPSMENDER_PUBLIC_URL`, and that the voice status-callback URL has no
  receiving route in OpsMender (the `.env.example` said otherwise).
- The notification-preferences guide now matches the product: only P0 and P1
  page, so the P2 and P3 routing rows aren't used; quiet hours can only hold
  back P1; a chat stage posts to the channel's shared chat, not a direct
  message; "sent" means the provider accepted a delivery, with no retries or
  fallback; and Maintenance Windows cover team and Roster scopes and can
  repeat. The Slack guide notes `/snooze` defaults to `30m`.
- **My Routing** says which priorities page: P2 and P3 are marked "Doesn't
  page, so these stages aren't used".

## [1.1.0] - 2026-07-26

### Added

- **MCP-optional incident sessions.** Services with no MCP server can start and
  use active native integration tools under the same tier gate, approval,
  audit, and fail-closed policy. If neither source provides tools, the session
  remains available in explicit advisory-only mode.
- **Expanded Skill Studio.** Skills can bind to MCP servers or native
  integration connectors, start from a data-driven template library, discover
  either source's tools, validate Markdown through the backend parser, show
  operation-level policy diffs, and flag permission widening before save.
- **Verified Discord incident actions.** Discord Respond channels can render
  Acknowledge, Resolve, Escalate, and Start AI Session buttons. Component
  callbacks are Ed25519-verified before parsing, mapped through linked
  Admin/Operator identities, deduplicated, and audited.

### Changed

- **Infrastructure setup is source-neutral.** The setup checklist and service
  toolset display now treat an active native integration as valid
  infrastructure coverage and clearly distinguish MCP-covered,
  integration-covered, and advisory-only services.
- **Native action readiness is capability-driven.** Backend delivery, connector
  configuration, and the Notification Channels UI now use the shared platform
  capability model instead of repeating a Slack/Teams allowlist. Startup fails
  if an interactive platform lacks a registered verifier or mounted route.
- **A service whose MCP servers no longer resolve is treated as MCP-less.**
  Previously only an explicitly empty allowlist skipped the global/example
  skill fallback; a service pointing at deleted or deactivated servers still
  inherited an unrelated skill's operations and default tier despite having no
  MCP tools. Both cases now start from an empty, Tier 2 policy and rely on
  their integration tools' own capability-derived classification.

### Security

- **Pre-admission native-action refusals are audited.** Guard failures in
  `execute_verified_native_action` (org mismatch, non-interactive platform,
  disabled connector, disabled or unverified callbacks, missing actor or
  idempotency key) are recorded as `native_action_refused` audit entries with
  the refusal reason. These refusals happen before an invocation row exists, so
  they previously left no trace at all; a signature-verified callback arriving
  on a channel that cannot host verified actions is now visible to operators.

## [1.0.0] - 2026-07-11

### Added

- **MCP Skill free-form instructions.** Custom Instructions now reach every
  model-driven incident stage. OpsMender parses and preserves per-tier
  Markdown, injects only the active tier's guidance, and keeps structured tool
  policy, deny lists, approval requirements, and backend guardrails
  authoritative.

- **Deterministic autonomy demonstrations.** The demo seed now includes
  self-contained Tier 0 autonomous remediation, Tier 1 approval-gated, and
  Tier 2 advisory-only sessions with persisted workflow and audit events; the
  README screenshots show each policy producing a distinct outcome without a
  live model or network dependency.

- **Standalone SQLite evaluation.** `opsmender serve` now initializes a local
  SQLite schema from ORM metadata, stamps it at the bundled Alembic head, and
  starts in development mode for a zero-PostgreSQL product trial. The
  PostgreSQL production migration path and migration-skip flag remain intact.

- **Release verification gate.** Added reusable pull-request and release-tag
  verification for backend lint/tests, empty-Postgres migrations, frontend
  lint/typecheck/tests/build, and a container health smoke test. Backend tests
  now deselect live integration cases and enforce a 180-second per-test timeout.

- **Platform-neutral health probes.** Added dependency-free `/health/live` and
  role-aware `/health/ready` endpoints with database and migration checks, while
  retaining `/health` as the backward-compatible liveness alias.

- **Simplification sprint: Phase 5 Voice & SMS calling.** Added admin
  Settings for workspace Voice/SMS calling, with encrypted auth-token storage,
  DB-over-env resolution, availability for My Routing, and disabled
  Voice/SMS routing options when calling is not configured.

- **Noise and analytics sprint: Phase 0 tier clarity.** Approval rows now show
  the requesting session tier, the demo seed separates Tier 1 approval-gated
  sessions from Tier 2 advisory blocking, and team-scoped maintenance windows
  mark status-page components as maintenance.

- **Noise and analytics sprint: Phase 1 alert-noise intelligence.** Services
  now support inherited/on/off similar alert grouping, grouped Incident badges,
  flapping detection with P0 safety behavior, and workspace default controls.

- **Noise and analytics sprint: Phase 2 analytics.** Added read-only Noise
  and Response analytics APIs with CSV export plus a dashboard Analytics page
  for alert volume, noise reduction, MTTA, and MTTR trends.

- **Noise and analytics sprint: Phase 3 API tokens.** Added named,
  revocable, role-scoped REST API bearer tokens with Settings management,
  one-time secret display, audit attribution, and self-service denylist
  protections.

- **A+ closure sprint: final audit proof.** Added
  `scripts/live_update_proof.mjs`, a Playwright two-context acceptance script
  that proves the dashboard's live incident refresh updates within the
  two-second budget with one notification WebSocket and no skeleton flash.
  Sprint-end re-grade remains GATE PASS 0/0/0.

### Changed

- **Production configuration validation.** Production startup now rejects
  placeholder secrets, non-PostgreSQL database URLs, weak configured bootstrap
  passwords, and invalid autonomy tiers, with warnings for wildcard CORS,
  missing public URLs, and enabled API documentation.

- **Simplification sprint: Phase 3 Models.** Services now expose their
  service-specific model list as Models, backed by `services.model_config_ids`,
  and the session model picker is restricted to active service Models plus the
  workspace default model.

### Breaking

- **Explicit Skill tier policies.** Every executable Skill operation must now
  declare complete T0/T1/T2 behavior; underspecified runtime policies fail
  closed and deny entries remain unconditional. Existing stored and imported
  classification-only operations are deterministically upgraded to the prior
  conservative behavior and surfaced for operator review.

- **Simplification sprint: Phase 4 MCP servers.** Service MCP server lists are
  now strict allowlists, backed by `services.mcp_server_ids`; empty service
  lists and sessions without a service get no MCP tools instead of falling back
  to any configured server.

### Removed

- **Workspace Status Page.** Removed the public/private Status Page feature
  entirely: the `/status` page, the Settings section, the per-incident status
  update publishing, the `status_page_*` tables and Organization columns, and
  the related API. Stakeholder communication is served by scheduled reports; the
  separate Atlassian Statuspage *integration* connector is unaffected. Migration
  `n1o2p3q4r5s6` drops the tables and columns (downgrade recreates them).
- **Simplification sprint: Phase 1 Agent Teams.** Removed Agent Teams from
  the API, database model, Settings, session start flow, and AI workflow
  runner; sessions now use the single-agent path by design.

- **Simplification sprint: Phase 2 Session workflow.** Removed the Session
  Profiles page and per-session profile picker; admins now manage one
  workspace-wide Session workflow from Settings, and every new AI session stamps
  that default workflow configuration.

### Fixed

- **Session notification task lifecycle.** Scheduled session chat
  notifications are tracked in the application background-task registry so
  shutdown can drain them cleanly and session-state transitions cannot race an
  unmanaged SQLite read transaction.

- **Role-aware dashboard loading.** Viewer and operator dashboard routes no
  longer issue requests their roles cannot make, while workspace branding is
  readable by every member and protected mutations remain admin-only.

- **Session audit history and approval layout.** Completed and paused sessions
  hydrate their event streams from persisted audit entries, the desktop work
  area retains usable height as context grows, and approval actions fit within
  the table at supported desktop widths.

- **Integration and notification-channel brand icons.** Restored the ServiceNow
  mark in the integration catalog; added recognizable Microsoft Teams,
  Lark/Feishu, DingTalk, and WeCom marks to the notification-platform picker;
  and replaced the monochrome Slack glyph with its official four-color mark.

- **A+ closure sprint: A-8 README screenshot set.** The screenshot capture
  helper now uses the design-audit credential pattern with environment
  overrides and `.env` bootstrap fallback, captures the four launch README
  surfaces into `site/public/screenshots/`, refuses to capture an empty
  approval inbox, and the README now embeds the current screenshots with
  product captions. Skill parsing now fails closed on non-mapping YAML roots so
  malformed skill records cannot 500 session-tier resolution.

- **A+ closure sprint: A-9 motion micro-polish.** Toasts now ease in with a
  short fade/rise and fade out before removal, shared modals open with a
  conservative backdrop fade plus panel fade/scale, and `globals.css` now has
  a global `prefers-reduced-motion: reduce` kill-switch for existing and new
  animations/transitions.

- **A+ closure sprint: A-6 command-palette incident search.** Cmd/Ctrl+K now
  debounces incident search through `listIncidents({ q, limit: 5 })`, renders
  an Incidents section with severity badges and relative created times, drops
  stale responses, fails silently, and lets keyboard selection traverse static
  nav/actions plus incident hits as one list.

- **A+ closure sprint: A-5 memory severity tags.** Incident memory severity
  tags now canonicalize to `severity-<level>` across recall derivation, LLM
  writeback, manual memory create/update, and postmortem memory extraction;
  an Alembic data migration normalizes existing `incident_memories.tags` rows
  while preserving order and deduping duplicates.

- **A+ closure sprint: A-4 Activity grouping.** Activity now defaults to
  collapsible session groups with short session IDs, View session links, time
  spans, entry counts, blocked-count chips, grouped Search/Type/Tier/Status
  filters, and a toggle that restores the previous flat DataTable with its
  date range, column picker, expansion, and CSV behavior intact.

- **A+ closure sprint: A-3 mobile approvals.** Pending approvals now use
  thumb-sized, full-width Approve, Reject, and Redirect actions below `sm` on
  the session-detail card and Approvals page; action JSON collapses behind an
  accessible disclosure on mobile while reason and expiry stay visible, and
  the Approvals page renders stacked mobile cards instead of the desktop
  table.

- **A+ closure sprint: A-2 dashboard onboarding.** The first-run setup
  checklist now lives only on the Dashboard, has a slim progress bar and
  explicit "N of 5 steps" status, refreshes on focus/live events, silently
  hides when unavailable or complete, and no longer duplicates itself on the
  Incidents page.

- **A+ closure sprint: A-1 live updates.** Dashboard, Approvals,
  Orchestration, Incidents, the notification Inbox bell, and the sidebar
  Approvals badge now share one live notification WebSocket with
  category-filtered, debounced subscribers; manual and fire-test incident
  creation emit `incident.created` in-app events so existing silent refreshers
  update without loading flashes.

- **UI/UX Polish sprint (design-audit remediation), Phase C: Reliability
  maintenance polish (P-15).** Maintenance windows now cross-link to Paging
  maintenance windows, explicitly note that they suppress paging too, and
  populate the Targets column with "All Targets" or scoped target badges.

- **UI/UX Polish sprint (design-audit remediation), Phase C:
  Settings/Profile (P-20).** Settings now uses a compact pointer row for
  Models, MCP Servers, and Notification Channels; Organization save is
  bottom-right in its card, and the profile page is titled "My profile."

- **UI/UX Polish sprint (design-audit remediation), Phase D:
  Inbox/preferences (P-18).** Inbox rows now coalesce duplicate notifications
  with ×N chips and grouped read/delete actions, linked subjects render as real
  dashboard deep links, preference switches use the shared tracked switch
  styling, and quiet-hours timezone uses the offset-labelled IANA select.

- **UI/UX Polish sprint (design-audit remediation), Phase D: heading effect
  policy (P-22).** Dashboard headings are now covered by a regression test that
  forbids glitch/chromatic/text-shadow treatment in in-app pages and the shared
  PageHeader, preserving the auth-only visual decision.

- **UI/UX Polish sprint (design-audit remediation), Phase D: Approvals
  zero-state copy (P-21).** The default Pending empty state now explains that
  no approvals are waiting, All statuses keeps the onboarding/test-incident
  branch, and other status filters use filter-specific empty copy.

- **UI/UX Polish sprint (design-audit remediation), Phase D: People detail
  (P-19).** People detail display-name headers and Joined metadata are now
  covered by focused regression tests; the People list Joined / Sent column is
  covered as well.

- **UI/UX Polish sprint (design-audit remediation), Phase D: Reports empty
  state (P-16).** Scheduled reports now show the shared empty-state treatment
  when no schedules exist, with report-specific copy and a compact action that
  returns focus to the schedule form.

- **UI/UX Polish sprint (design-audit remediation), Phase C: Sidebar IA
  (P-17).** The global sidebar Paging group now exposes only On Call Schedule
  and the Paging hub. Detailed Paging setup remains in the hub tabs, and old
  nested Paging routes stay protected for admin/operator access.

- **UI/UX Polish sprint (design-audit remediation), Phase C: Integrations
  layout (P-14).** The Integrations page now shows configured connectors first,
  then a brand-icon kind gallery. The connector form stays collapsed until a
  kind is selected or an existing connector is edited, while preserving the
  existing field/API behavior.

- **UI/UX Polish sprint (design-audit remediation), Phase C:
  Models/MCP/Skills (P-12).** MCP runtime Error chips now explain themselves
  on hover/focus with last successful call, last error detail, and a "Run Test
  for details" hint. Earlier Phase C work already covered the shared header,
  action, provider-casing, duplicated Skills action, and labelled delete
  cleanup for these surfaces.

- **UI/UX Polish sprint (design-audit remediation), Phase C: incidents list
  (P-7).** The incidents list now shows one unclipped Last activity value with
  an absolute timestamp tooltip, and "Fire Test Incident" stays prominent only
  for empty/synthetic-only lists before moving into a More menu once real
  incident history exists.

- **UI/UX Polish sprint (design-audit remediation), Phase C: keyboard entry
  (G-10).** Dashboard pages now expose a first-focus "Skip to content" link
  that targets the main content region. Session activity streams use
  keyboard-focusable polite `role="log"` regions with accessible labels, while
  co-pilot chat panes remain labelled regions.

- **UI/UX Polish sprint (design-audit remediation), Phase C: native
  form-control skinning (G-8).** Shared date/time inputs and selects now carry
  theme-aware native chrome, including calendar indicators and select chevrons.
  DataTable rows-per-page uses the shared `Select` instead of a one-off raw
  native control, and Reports aligns its on-demand from/to range with matching
  7d/30d quick range buttons.

- **UI/UX Polish sprint (design-audit remediation), Phase C:
  destructive-action pattern (G-7).** Row/default destructive actions now use
  quiet ghost styling with icon labels and confirmations instead of filled-red
  buttons across config, paging, integrations, and reports. Busy action rows
  have stable minimum widths so they do not stack vertically. Filled danger
  styling remains reserved for confirmation-style flows.

- **UI/UX Polish sprint (design-audit remediation), Phase C: button
  taxonomy (G-6).** Creation controls now use "New ..." labels on the affected
  config and Reliability surfaces, with "New profile" replacing the wrapped
  "Add Session Profile" label. MCP Skills no longer repeats the same action
  row inside the empty state, model setup no longer duplicates the create
  action, and Reliability keeps one primary action by demoting maintenance
  window creation to secondary.

- **UI/UX Polish sprint (design-audit remediation), Phase B:
  investigation cleanup (I-1..I-4).** Services now resolve the "On call now"
  user from the service's linked escalation-chain calendar before falling back
  to a team roster, so service-level paging configuration is reflected in the
  list. Dashboard active AI sessions now flag stale long-running rows and share
  the same stale threshold as Orchestration. The Settings optional-config and
  Reliability stale-id paths remain verified clean in the full design-audit
  run.

- **UI/UX Polish sprint (design-audit remediation), Phase B: scoped live
  data refresh (G-9).** Approvals and Orchestration now distinguish initial
  loading from background refreshes, so 30-second/focus/visibility refetches
  keep existing rows on screen instead of flashing loading UI. Incidents now
  silently refetches AI-session badges on window focus in addition to its
  visible-tab interval and visibility refresh. Dashboard already used the
  same background-refresh pattern.

- **UI/UX Polish sprint (design-audit remediation), Phase B: no machine
  strings (G-3).** Added `lib/displayNames.ts` as the shared source for
  audit-entry labels, workflow-node labels, provider brand casing, generic
  identifier labels, and dashboard session primary labels. Session Profile
  phase chips now show operator-facing labels such as "Tier gate" instead of
  raw node ids, session-detail workflow events use the same labels, provider
  names preserve brand casing such as OpenAI/OpenAI-compatible/AWS Bedrock,
  and dashboard session cards no longer fall back to a short UUID as the
  primary title.

- **UI/UX Polish sprint (design-audit remediation), Phase B: one date/time
  system (G-4).** Every user-facing timestamp now routes through
  `lib/formatDate.ts` instead of ad-hoc `toLocale*` calls (there were three
  visibly different formats before). Added calendar-label helpers
  (`formatMonthYear`, `formatDayLong`, `formatWeekdayDate`, `formatWeekday`)
  so month pickers and weekday labels share the same source. Swept ~50 call
  sites across incidents, sessions, activity, people, skills, memories,
  postmortem, reports, integrations, reliability (incl. chart hover
  tooltips), paging, config, and roster calendar; consolidated three
  duplicated local relative-time helpers onto the shared `formatRelative`
  (which switches to an absolute date past 7 days, no more "215h ago").
  Seconds are dropped from timestamps. Only number formatters (`row_count`)
  and chart axis-tick formatters keep locale APIs, per the audit spec.

- **UI/UX Polish sprint (design-audit remediation): Phase A.**
  - **Session detail no longer contradicts itself on ended sessions.** A
    terminal session (cancelled/stopped/failed/timed-out/completed) previously
    showed a green "Live" pill, a running "Tier 0 time left 0:00" countdown,
    an "Initializing…" workflow state, and "Waiting for events…" all at once,
    with an open co-pilot input. Now every header/stream signal derives from
    the session status: terminal sessions show a neutral "Ended · {relative}"
    chip (no Live/countdown), the workflow strip freezes reached stages and
    shows a terminal label ("Cancelled: {summary}"), the empty event stream
    reads "No events were recorded for this session.", and the co-pilot input
    is disabled read-only (a message to an ended session was saved but never
    answered). Rollback is hidden for sessions that never executed
    (still-queued or cancelled-out-of-queue).
  - **Co-pilot markdown renderer** no longer leaks literal `*` markers from
    malformed LLM bold/italic (e.g. "**Severity:* Medium"): bold matching is
    now resilient and orphan emphasis markers are stripped. Markdown list
    lines (`* item` / `- item`) render with a real bullet glyph and hanging
    indent instead of a raw star.
  - **Incidents "Critical" tile is no longer alarm-red at zero**: the number
    uses the critical color only when the count is > 0, matching the
    dashboard's value-based stat coloring.
  - **Mobile page headers no longer overlap their actions.** `PageHeader`
    now stacks the title over its action buttons below `sm` (they previously
    sat in a non-wrapping `shrink-0` row that collided with the title at
    390px, e.g. Incidents' "Refresh" rendering under the heading). Incident
    stat tiles render as a 2×2 grid with tighter padding on phones instead
    of four full-height stacked cards.
  - **Session detail no longer overlaps its panels on mobile.** The event
    stream and co-pilot columns collapsed into a fixed-height grid at 390px,
    so the co-pilot header overlapped the event-stream summary and the chat
    input floated over the memories panel. On phones the two panels now stack
    as full-width blocks with a bounded height and their own internal scroll,
    in normal page flow; the fill-remaining-height behavior is kept at `lg`+.
  - Added `lib/formatDate.ts` (formatDate / formatDateTime / formatTime /
    formatRelative) as the single date/time formatting system; used here for
    the "Ended · {relative}" chip (call-site sweep continues under G-4).
  - **On-Call Schedule: readable in light theme, on phones, and to screen
    readers.** Calendar person-chips hardcoded dark-only classes
    (`text-purple-100` on a translucent tint), so in light theme they became
    near-white text on pale tints: unreadable. `lib/calendarColor.ts` now
    carries a `light:` override per hue (dark text on a light tint), keyed
    off the app's `[data-theme]` via a new `light:` Tailwind custom-variant.
    Day cells no longer declare `role="gridcell"` without a `row` parent
    (cleared 42 `aria-required-parent` violations). On phones the 7-column
    month (unreadable at 390px) is replaced by an **agenda list** (one row
    per covered day with the date tappable to open details and the same
    clickable level chips) and the "Show times in" timezone picker no longer
    collapses to a zero-width box (given a min width; controls stack on
    mobile).
  - **Muted-text contrast (WCAG AA).** Raised `--color-fg-muted` from
    `#6B7280` → `#8A94A3` (dark) and `#64748b` → `#55617a` (light) in
    `globals.css`. The old values failed WCAG AA on panels, hover rows, and
    tinted light surfaces: the single largest source of accessibility
    violations app-wide (~1,100 nodes). Both new values clear ≥5:1 on every
    surface in their theme. No component-level gray text utilities exist
    (the token is used consistently), so this is the complete fix.
  - **Accessible names for controls (G-2).** The shared table controls now
    label date-range inputs and rows-per-page selectors; modal close buttons,
    quiet-hour toggles, session chat/send controls, Reliability detail's back
    button/custom range fields, People detail's role picker, profile password
    fields, and Skills row delete actions all expose explicit accessible
    names. Model status dots no longer put `aria-label` on non-interactive
    spans. The design audit now reports **0 axe critical nodes** (0
    `select-name`, `label`, `button-name`, and `aria-prohibited-attr` nodes).

### Added

- **On Call Schedule: full-depth calendar with per-person, timezone-aware
  shifts and direct on-call replacement.** The team calendar got a major
  usability pass:
  - **Cells show the real coverage picture with shift times.** Every
    escalation chain renders as a caption with its **L1/L2/L3 chips**; each
    chip shows the level, the on-call person (color-coded), and that
    level's **shift window in the roster's own time zone** (e.g.
    `L1 · on-call · 09:00-17:00 EDT`). Overflow collapses to "+N more
    levels/chains"; tooltips carry the full detail.
  - **Click a person to replace who's on call.** Each roster-backed level
    chip is individually clickable (admin): it opens a **"Replace who's on
    call"** modal showing the chain/level, the roster, and the current
    person, with a **Cover with** picker (the current person excluded) and a
    **Through** date so one action can cover a single day or a whole span:
    the "X is out this week, Y covers" flow. Creates a roster override for
    the range. Direct user-target levels (not roster-backed) are shown but
    not reassignable.
  - **Maintenance stays day-level.** Drag across day backgrounds (or
    Ctrl/Cmd-click) to select days → **Maintenance window…** in the floating
    bar; non-contiguous selections create one window per contiguous run. The
    day detail modal also has an inline maintenance action.
  - **Calendar edits are admin-only** (previously admin/operator); operators
    and viewers get a read-only schedule.
  - **Sidebar move:** On Call Schedule now lives under **Paging & On-call**
    (still visible to everyone, read-only) instead of Incident Management.
  - **Display time zone picker.** A "Show times in" dropdown (left of the
    month nav) re-expresses every shift in a zone of the viewer's choosing:
    rosters store their own zone (usually UTC) and the calendar converts on
    the fly (e.g. a `09:00-17:00 UTC` shift reads `04:00-12:00 CDT`), with a
    ⁺¹/⁻¹ marker when a converted time crosses midnight. Defaults to UTC.
  - Backend: the team on-call-calendar payload's levels now include
    `coverage_time_zone` alongside `coverage_start`/`coverage_end`.

- **UTC offsets in every time-zone picker.** IANA time-zone dropdowns now label
  each option with its current offset (`UTC (+00:00)`,
  `America/Chicago (-05:00)`, `Asia/Kolkata (+05:30)`) across the roster form,
  quiet-hours settings (upgraded from a free-text field to a proper picker),
  and the new calendar display-zone selector. Roster tables and the roster
  calendar modal show the offset next to the zone too. (New `lib/timezones`
  helpers: `tzOffsetLabel`, `timeZoneOptionsWithOffset`, `convertWallTime`.)

### Fixed

- **Feishu/Lark outbound messages crashed with `NameError`.** The Feishu
  connector's `send_message` called `json.dumps(...)` but `json` was only
  imported locally inside the inbound-parse method, so every outbound
  Feishu/Lark send raised `NameError: name 'json' is not defined`. The import
  is now module-scoped. (Found by the 2026-07-03 security/quality audit.)

### Security

- **Full SAST / dependency / complexity audit** (bandit, ruff `F,B,S`, radon,
  pip-audit) against the production Docker image. Remediations:
  - **XXE hardening (CWE-611).** Inbound WeCom/Weixin webhook XML (three
    attacker-reachable parse sites in `bot_webhooks.py`, `wecom.py`,
    `weixin.py`) now parses via `defusedxml` instead of stdlib
    `xml.etree.ElementTree`, guarding against entity-expansion and
    external-entity attacks. `defusedxml` added as a declared runtime
    dependency.
  - **SHA-1 signature checks annotated.** WeCom/Weixin callback signatures
    are SHA-1 **by Tencent's protocol spec**; marked
    `usedforsecurity=False` with explanatory comments (no behavior change).
  - **`pydantic-settings` 2.14.1 → 2.14.2** (GHSA-4xgf-cpjx-pc3j; transitive
    via `mcp`, not exploitable here, bumped as hygiene).
  - **Container image CVE scan (trivy).** `apt-get upgrade -y` added to the
    Dockerfile runtime stage pulls the base-image security patches (fixes the
    3 `libssh2` HIGH CVEs; re-scan shows 0 fixable CRITICAL/HIGH). Remaining
    OS findings are Debian `fix_deferred` (no upstream patch yet) and clear on
    base-image refresh.
  - **Ollama URL scheme allowlist.** `OllamaProvider` now rejects any
    `OLLAMA_BASE_URL` that isn't `http`/`https`, so a misconfigured value
    can't turn the client's `urllib` calls into `file:`/`ftp:` reads.
  - **API docs no longer exposed in production.** `/docs`, `/redoc`, and
    `/openapi.json` were served unauthenticated in production mode,
    disclosing the full API surface. They are now disabled when
    `OPSMENDER_ENVIRONMENT` resolves to production (development keeps them;
    `OPSMENDER_ENABLE_API_DOCS=true` opts back in).
  - **Security response headers.** Every response now carries
    `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and
    `Referrer-Policy: strict-origin-when-cross-origin` (CSP/HSTS left to the
    operator's TLS-terminating proxy). Covered by new tests in
    `tests/test_security_headers_and_docs.py`.
  - Fixed an undefined `AsyncSession` annotation name in
    `backend/api/session_runner.py` (added a `TYPE_CHECKING` import).

### Added

- **On Call Schedule (team calendar).** A new viewer-visible month-grid calendar
  (Incident Management → On Call Schedule) shows who is on call for a selected
  team across **all of its escalation chains, by level**, color-coded per person,
  navigable up to ~12 months out. Clicking a day opens a per-chain / per-level
  breakdown. Global + team-scoped maintenance windows blank that day's coverage
  and show a maintenance marker. Backed by a new
  `GET /paging/teams/{team_id}/on-call-calendar?start=&days=` endpoint
  (readable by any authenticated user, including viewers). Admins/operators can
  **click a day to create a coverage override** (pick roster + covering person)
  or a **team maintenance window** (defaults to the full day); viewers get a
  read-only calendar.

### Changed

- **Roster time zone is now a dropdown.** The roster schedule form's "Time zone
  (IANA)" free-text field is replaced with a select of all IANA zones
  (`Intl.supportedValuesOf("timeZone")`, with a fallback list); a legacy/free-form
  saved value is preserved as the selected option.
- **People show real names, not usernames, across paging.** Team member, roster
  rotation/override, and escalation "User" pickers (and the resolved on-call /
  escalation-target labels) now render the user's display name ("First Last",
  falling back to username when no name is set) via a shared `displayName()`
  helper.
- **Paging nav reordered to the build flow.** Both the in-page tabs and the
  "Paging & On-call" sidebar now read **Teams → Rosters → Escalation Chains →
  Services → Maintenance Windows → Notifications** (rosters before chains, chains
  before services) so the order matches how you actually set things up. No
  behavior change; deep-link routes/ids unchanged.
- **Standardized on Node.js 24 (Active LTS).** Previously the toolchain was split:
  Docker ran Node 22 while CI, `@types/node`, and the docs said Node 20 (which
  is now EOL). Everything is now Node 24: `docker/Dockerfile` (frontend-builder +
  node-runtime → `node:24-*`), `.github/workflows/release.yml` +
  `deploy-site.yml` (`node-version: 24`), `frontend/package.json`
  (`@types/node ^24` + `engines.node >=24`), a new `frontend/.nvmrc`, and the
  README badge / CONTRIBUTING requirement. Verified: frontend build + 203 vitest
  pass; clean Docker build boots healthy with bundled node `v24.18.0`.
- **Raised the Python floor to 3.12.** `requires-python` is now `>=3.12` (was
  `>=3.11`); the 3.11 classifier is dropped and the mypy / ruff targets move to
  `3.12` / `py312` (Docker + CI already ran 3.12). `uv.lock` regenerated; README
  badge + CONTRIBUTING updated. Backend suite green (2020 passed, 2 skipped).

## [1.0.0] - 2026-06-28 *(retracted, tag removed 2026-07-03)*

> **Retraction note (2026-07-03).** The `v1.0.0` tag was cut on 2026-06-28 but
> the repo was never flipped public; the owner retracted the tag (local +
> remote, along with the stale internal `v1.1.0` tag) on 2026-07-03. The
> content below still describes this milestone accurately. **`v1.0.0` will be
> re-tagged when the product is finished and made public.**

**Initial public release.** OpsMender AI: a self-hosted, single-workspace AI
incident-response platform: tier-gated (0 Autonomous / 1 Approval / 2 Advisory),
MCP-first, human-in-the-loop. Includes governed AI sessions, paging & on-call,
notification channels with verified native actions, 26 integration kinds with
bi-directional ticket sync, reliability/SLA, incident memory + postmortems, SSO
(OIDC) + SAML + TOTP MFA, concurrent capacity-aware session orchestration, and
Docker + binary distribution. Release-verified: clean-machine Docker build boots
healthy (`/health` ok, frontend served); backend suite green; frontend build
clean.

### Changed

- **Version set to `1.0.0`: first public release.** Earlier internal milestones
  (`v1.0.0` / `v1.1.0` / `v1.3.0`) were never publicly released and their tags
  were removed; the "v1.x" / "v2" labels in the docs and history are roadmap
  **codenames**, not prior public versions. This `1.0.0` is the first published
  version (`pyproject.toml` + `frontend/package.json`).
- **User manual consolidated under `docs/wiki/`.** The published documentation
  is the getting-started + per-feature operator/admin guides in the wiki.

### Added

- **Every comms surface names the org.** Incident communications now identify
  the organization so a responder always knows which org a page/notification is
  for: the personal page text (SMS / voice / email / text fallback), the Slack
  and Teams DM page cards, the incident lifecycle channel posts (created /
  acknowledged / escalated / resolved), and the AI-session channel posts all
  carry the org name.

- **Uploadable profile pictures.** Users can upload a profile photo
  (.png/.jpg/.jpeg/.gif/.bmp/.ico/.tiff, ≤5 MB) from Edit Profile; it's
  validated, EXIF-oriented, and resized to fit 200×200 server-side (migration
  `e5f6a7b8c9d0` adds `users.avatar_image` + `avatar_image_updated_at`).
  **Animated GIFs stay animated** (every frame is resized); everything else is
  normalized to PNG (so TIFF/BMP/ICO still render in `<img>`). `POST` /
  `DELETE /auth/me/avatar`; the image is returned as a data URL on `/auth/me`
  (so the `<img>` needs no auth header) and the avatar component renders it in
  place of the generated initials. List responses stay lean (`has_avatar` flag
  only; no bytes).

### Changed

- **Docs: multi-org cleanup.** Forward-looking docs now consistently reflect the
  single-workspace product model. ROADMAP drops "Multi-org polish" as a future
  candidate and records multi-org/multi-tenant UX as **retired** under
  "Explicitly NOT planned" (with the org-scoped-URL removal noted on the v1.3.0
  shipped line); PROMPT_CONTEXT's "KEY DECISIONS" replaces the stale
  "Multi-tenancy deferred to Phase 4" with the retirement decision;
  REFERENCE/admin-guide/people-guide/E2E plan wording that implied a live
  multi-tenant model is reframed around the internal `org_id` boundary. No code
  changes: the 2026-06-27 simplification already removed the multi-org code
  paths; LOGS session history is left intact (append-only). Also closed the
  now-obsolete "Org-scoped URLs" task in TASKS.md and synced the v2 status across
  PROMPT_CONTEXT + ROADMAP (all 8 v2 phases marked shipped; v2.0 is
  feature-complete on `main`, awaiting the `v2.0.0` tag).

- **Single-workspace dashboard model.** Multi-org switching and org-scoped
  dashboard URLs are removed. Links now stay on plain `/dashboard/...`, the
  frontend no longer stores/sends `X-Org-ID`, `/org/<slug>/dashboard/...` is no
  longer mounted, and the TopBar shows the current workspace name without a
  switcher. Workspace name, branding, custom domains, OIDC SSO, SAML, email/SMTP,
  and MFA settings live under Settings for the one active workspace; `org_id`
  remains as the internal data boundary.

- **Integrations: one merged "Additional variables" list with a Secret toggle.**
  The two separate credential/config additional-variable repeaters are replaced
  by a single list below the Credentials/Configuration panels. Each row has a
  **Secret** checkbox that routes the value to the encrypted, write-only
  credential store (checked) or to plaintext config (unchecked). Saved keys keep
  their write-only placeholder and can't change storage in place (remove +
  re-add). The red-star required convention now applies to the integration form
  (Name + required structured fields); the decorative `*` is a CSS marker, not
  part of the field's accessible name.

### Added

- **Per-service integration action toggle.** A service can now opt a ticketing
  integration out of the automatic ticket lifecycle while keeping it available
  to the agent: an "Auto-manage tickets" checkbox per connector in the service
  form. Stored as `services.integration_action_overrides` (migration
  `d4e5f6a7b8c9`); only an explicit `ticket_lifecycle: false` disables it, so
  existing services are unaffected. *(Lifecycle-actions Phase 4, completes the
  arc.)*

- **"What OpsMender will do" on the service integration picker.** Selecting an
  integration for a service now shows, per connector, what it does: ticketing
  connectors with sync on read "Opens a ticket when an incident is created, then
  transitions it on acknowledge / resolve" (or a warning when sync is off), and
  every connector lists how many resources the agent can read plus the
  approval-gated actions it can take, so admins see the concrete effect of an
  attached integration. *(Lifecycle-actions Phase 3.)*

- **Acknowledged in the ticket lifecycle + no-backward-move guardrail.**
  Acknowledging an incident now transitions its linked Jira/ServiceNow tickets
  to the acknowledged-mapped status (defaults to the in-progress state), and the
  status map gains an **`acknowledged`** row in the per-connector ticket-sync
  editor. A new `ticket_sync_state.last_synced_status` (migration
  `c3d4e5f6a7b8`) lets the outbound sync **refuse backward moves**: a reopen
  can't drag a resolved/Done ticket back. *(Lifecycle-actions Phase 2.)*

- **Auto-open + link tickets on incident creation (per service).** When an
  incident opens, OpsMender now opens a ticket in each ticketing integration
  (Jira / ServiceNow) that is in the incident service's allowlist and has ticket
  sync enabled, links it to the incident, and pushes the incident's current
  status onto it via the existing status map (e.g. open → the admin-mapped
  status). Runs on every creation path through `dispatch_incident_created`, is
  idempotent (never opens a duplicate), and reuses the existing
  `IncidentIntegrationLink` + `TicketSyncState` plumbing so subsequent
  acknowledge/resolve transitions sync automatically. *(Lifecycle-actions
  Phase 1, auto-create + bidirectional status sync.)*

- **Sentry / New Relic / Splunk integration fields.** The three catalog-only
  providers (no outbound adapter yet) gained proper guided fields. Sentry:
  organization slug (required) + project + environment; New Relic: account ID
  (required) + US/EU region; Splunk: default index + app context; plus auth
  helpers and doc links. A full per-kind audit confirmed the adapter-backed
  kinds were already correct (the drift test couples their fields to adapter
  reads; alternate auth keys like `api_token`/`access_token` are intentional
  fallback aliases of the exposed primary key).

- **Strict per-service integration allowlist.** A service now carries
  `allowed_integration_connector_ids` (migration `b2c3d4e5f6a7`): the AI agent
  for an incident on that service may use **only** the selected integration
  connectors. An empty allowlist means **no** integrations are available to the
  service (strict semantics). Enforced where the agent's integration tool
  surface is built (`IntegrationToolRuntime.create` filters by the service's
  allowlist; `None`, a session with no service context, keeps the prior
  all-connectors behavior). The Services form gained an "Allowed integrations"
  picker. **Back-compat:** the migration backfills every existing service with
  all connectors in its org, so upgrades don't silently strip integrations.

- **Profile phone number for SMS / Voice Call paging.** Users can set an
  optional phone on their profile (digits and an optional leading `+` only;
  formatting is stripped on entry and normalized server-side). Migration
  `a1b2c3d4e5f6` adds nullable `users.phone`. The number is the default
  recipient for the `sms` / `voice` personal-routing channels (a per-channel
  address override still wins; with neither set, those stages record as
  skipped). `PATCH /auth/me` accepts `phone`; an explicit empty value clears it
  while omitting the field leaves it intact.
- **Honest Voice Call routing copy.** A Voice Call routing stage now states it
  places an automated **phone call to your profile number** (with a link to set
  it, or a warning when it's missing), and that it is a phone call, **not** a
  Slack or Teams call. (Slack bots can't place calls; Teams calling would
  require a heavyweight Teams Phone calling-bot setup that's out of scope.)

- **Required-field marker convention.** The shared `Label` now takes a
  `required` prop that renders a red asterisk via a CSS `::after` pseudo-element
  (so it never leaks into the accessible name or `getByLabelText`), plus a new
  prominent `FormAlert` banner for form-level errors. Applied to the login,
  register, and profile forms; rolling out to the remaining forms as each page
  is touched.

### Fixed

- **Roster calendar shows the on-call person again.** The Rosters calendar
  starts at local midnight, but the range resolver sampled each day at that raw
  00:00 time, outside a 09:00-17:00 coverage window, so every cell showed
  a dash. Daily-step on-call ranges now resolve at a time *inside* each day's
  coverage window (matching the escalation-chain calendar), so coverage holders
  render correctly.

- **Login/auth failures are now impossible to miss.** Sign-in, registration,
  and profile errors render in a bordered `role="alert"` banner at the top of
  the form instead of a single line of small red text, so a failed login (e.g.
  wrong password → `Invalid username or password`) is clearly surfaced.

### Changed

- **Structured integration form (Phase 2).** Integrations now render the
  selected kind/auth method's credential and config fields instead of raw JSON
  textareas. Saved credentials show a write-only placeholder and blank values
  are omitted. Credential updates are patches, so changing one secret preserves
  every omitted stored key; `null` explicitly removes a key.
- **Integration form polish (Phase 4).** Provider Base URL guidance now comes
  from the backend kind catalog alongside field metadata; the old frontend hint
  map and all raw-JSON form wording are removed. Backward-compat coverage now
  includes unknown null config values and remove-then-replace credential keys.

- **One SMTP setting, with clear status.** Config → Email / SMTP now shows
  whether SMTP is **Configured** and its **source** (saved here vs. from
  environment), the active server, and a **Test now** result badge
  (passed/failed). The admin DB config is authoritative with env fallback
  (already resolved server-side). The duplicate **SMTP notification-channel**
  platform is retired from new-connector creation: SMTP is configured in one
  place; existing smtp connectors still render.

### Added

- **Integration additional variables (Phase 3).** Credential and config panels
  now include key/value repeaters for keys outside the selected schema.
  Existing unknown config values hydrate and round-trip with their original
  types; unknown credentials hydrate by key with write-only saved placeholders.
  Operators can add, replace, or explicitly remove those keys without dropping
  unrelated stored data.

- **Integration form schemas (Phase 1).** `GET /integrations/kinds` now returns
  typed credential fields per authentication method plus typed config fields
  for every integration kind. Field names are derived from the adapter/tool
  source, and a source-audit regression test prevents schema keys from drifting
  away from what runtime code reads. Secrets remain write-only.

- **Orchestration queue admin controls.** The Orchestration view now lets admins
  manage the AI-session queue: **purge** (cancel all queued), **cancel** a single
  queued session (admin/operator), **force-start** a queued session immediately
  (admin soft-override that bypasses the model cap, audited), and
  **reprioritize** (move to front/back). Reprioritized sessions carry a manual
  `queue_rank` that drains before the default P0→P3 + FIFO order (migration
  `p2q3r4s5t6u7`). New `POST /sessions/queue/purge`,
  `POST /sessions/{id}/queue/{cancel,force-start,reprioritize}`.

- **v2 UI follow-ups.** (1) The postmortem editor gains a **"Draft from
  sessions"** button that calls `POST /incidents/{id}/postmortem/draft` and
  loads the session-trail-derived RCA draft into the editor (distinct from the
  existing client-side "Generate draft"). (2) **Voice Call** is now selectable as
  a stage channel in **My Routing** (delivers when Twilio voice is configured;
  otherwise the page records as skipped).
- **v2 Phase 8: bounded memory growth (opt-in).** Incident memories are still
  never auto-deleted by default. When `OPSMENDER_MEMORY_EVICTION_ENABLED=true`
  and a service's memory count exceeds `OPSMENDER_MEMORY_MAX_PER_SERVICE`
  (default 500), the least-recently-used memories are evicted down to the
  ceiling. **Operator-pinned** memories (new `pinned` flag, editable via the
  memory update API/response) and **high-recall** memories (`helpful_count ≥ 3`)
  are never evicted. Eviction runs after compaction in the writeback path,
  audit-logs each removal, and returns an observable report. Migration
  `o1p2q3r4s5t6`.
- **v2 Phase 7: resumable session progress + RCA drafting.** AI sessions now
  persist a `progress` snapshot (observations / diagnosis / plan /
  workflow_result) on completion (migration `n0p1q2r3s4t5`), exposed on the
  session API so a revisitor or takeover gets the accumulated context instead of
  a blank slate. New `POST /incidents/{id}/postmortem/draft` deterministically
  assembles a postmortem/RCA markdown draft from the incident's session trail
  (mapped onto the canonical sections) for the editor to prefill: LLM-free, not
  auto-saved.
- **v2 Phase 6: Voice Call paging medium (provider-agnostic).** Added a `voice`
  personal-routing delivery channel behind the existing channel-agnostic
  dispatch abstraction. The first provider is **Twilio Programmable Voice**
  (`VoiceChannel` places an outbound call that speaks the page via inline TwiML
  `<Say>`, with an optional status callback for the answered/ack signal). A new
  `voice_call` platform capability (+ `supports_voice_call`) gates it: Voice is
  offered only by telephony providers that can place calls (chat bots can't).
  Config: `OPSMENDER_TWILIO_VOICE_FROM_NUMBER` (falls back to the SMS number) +
  `OPSMENDER_TWILIO_VOICE_STATUS_CALLBACK_URL`. Other voice providers plug in as
  additional `voice` channel implementations.
- **v2 Phase 5: Slack verified interactive incident actions through the shared
  path.** Slack/Teams verified interactive cards (Ack/Resolve/Escalate/Start-AI)
  already shipped in v1.1; this wires them through the v2 Phase 2/4 paths so all
  four actions behave identically to the web UI: native **resolve** now records
  a `lifecycle` incident comment (parity with the web resolve), and native
  **acknowledge** attributes its lifecycle comment to the originating platform
  (e.g. "via slack"). Start-AI already routes through the capacity-aware
  admission/queue.
- **v2 Phase 4: automatic incident-comment timeline.** Lifecycle actions now
  record an incident comment (source `lifecycle`) so the timeline reads as one
  narrative regardless of origin (web UI, chat, or the AI runner):
  **acknowledge** (all surfaces, via `handle_ack`), **resolve** (incident status
  route), **escalate** (every step ≥ 1, manual or timer-driven), and **AI
  session started / ended**. Written inside the caller's transaction; advisory
  only, never affects enforcement.
- **v2 Phase 3: session orchestration overview.** New
  `GET /sessions/orchestration` (admin/operator) returns per-model concurrency
  occupancy plus the currently running and queued sessions with each queued
  session's reason. New **Orchestration** page (AI Agent → Orchestration) shows
  per-model capacity bars, the priority queue (incident · priority · waiting ·
  expires · reason), and running sessions (incl. a "forced" marker). Builds on
  the Phase 1 per-model cap admin controls and the Phase 2 queue.
- **v2 Phase 1: per-model incident-session capacity.** Saved model configs now
  accept an optional per-workspace `max_concurrent_sessions` cap (`null`/`0`
  remains unlimited). Incident-response allocation walks the incident/service
  preference ladder, then the workspace default, then any active model with a
  free slot. Sessions persist the selected model-config id for exact occupancy
  accounting and runtime resolution; ingest/triage classification remains
  uncapped. Manual, auto-start, SLO, and verified chat starts share the
  capacity-aware selector. Occupied configs cannot be deleted, disabled, or
  materially retargeted. Migration `l8m9n0p1q2r3`.
- **v2 Phase 2: durable priority queue and slot lifecycle.** Saturated
  incident sessions now persist as `queued`, notify responders, and drain by
  incident priority with FIFO ordering inside each priority. Admission is
  re-evaluated when capacity frees, with event-driven drains plus a scheduler
  safety sweep. Queued sessions expire after a configurable TTL and are
  cancelled when the incident is handled. Tier 1 approval holds warn before
  expiry and can be extended; expiry releases the model slot. Manual starts can
  force a soft cap override with an exact occupancy warning and audit record,
  and repeated starts take over the existing incident session. Migration
  `m9n0p1q2r3s4`.
- **Safety-class chip on tool-call cards.** The live session event stream now
  shows each MCP tool's SKILL.md safety class (safe / caution / destructive /
  unclassified) as a colored chip on its `ToolCallCard`. The class is resolved
  server-side at tool-call time and carried on the `tool_call` WS payload
  (`classification`); no schema change. Threaded through the audited tool-call
  executor and all audit loggers (file, PostgreSQL, WS-emitting) plus the
  Skill-workflow step path.

### Changed

- **Docs consolidation.** Reduced `docs/` to seven planning files
  (CURRENT_STATE, TASKS, LOGS, ROADMAP, REFERENCE, PROMPT_CONTEXT,
  Guide_for_Human). Merged `V2_ROADMAP.md` + the `future-*` north-star docs +
  `integrations-catalog.md` into **ROADMAP.md Part II** (Forward-looking design
  & north stars); merged `paging-model.md` into **REFERENCE.md** under D-021
  (code comments repointed); rewrote `Guide_for_Human.md` from a stub into a
  real operating guide; removed the completed wave plan/prompt artifacts.
  Inbound links updated across docs, wiki, and the in-product wiki index (which
  now lists `mcp-skills.md`).
- Replaced the deprecated `HTTP_422_UNPROCESSABLE_ENTITY` status constant with
  `HTTP_422_UNPROCESSABLE_CONTENT` in the notifications routes (surfaced as a
  StarletteDeprecationWarning after the starlette 1.3.1 bump). Same 422 status;
  removes our deprecation warnings.

### Security

- Resolved the fixable HIGH-severity findings from the container vulnerability
  scan (Trivy):
  - Bumped `starlette` 1.1.0 → 1.3.1 (CVE-2026-54283, `request.form()` limits
    silently ignored).
  - Bumped `python-multipart` 0.0.29 → 0.0.32 (CVE-2026-53539, quadratic-time
    querystring parsing).
  - Bumped `cryptography` 48.0.0 → 49.0.0 (GHSA-537c-gmf6-5ccf, vulnerable
    OpenSSL bundled in the cryptography wheels).
  - Bumped `langsmith` 0.8.5 → 0.8.18 (GHSA-f4xh-w4cj-qxq8, TracingMiddleware
    arbitrary server-side file access).
  - Made `ignore-unfixed` effective by passing it as the Trivy action input
    (its default `false` env var was overriding `trivy.yaml`), so base-image
    CVEs with no upstream fix no longer gate the build.

### Changed

- CodeQL analysis (`.github/workflows/codeql.yml`) is now manual-only
  (`workflow_dispatch`). Code scanning requires GitHub Advanced Security on
  private repositories, so automatic push/schedule runs always failed at the
  upload step on this private repo. The workflow is retained for use if the
  repo becomes public or GHAS is enabled (KI-009).
  - Upgraded the bundled npm in the Docker `node-runtime` stage so its vendored
    `picomatch` is patched (CVE-2026-33671 ReDoS) before the global
    `node_modules` is copied into the runtime image. npm there only backs
    npx-based MCP servers; it is not on the application request path.
  - Configured Trivy to skip npm's own vendored `node_modules`
    (`usr/local/lib/node_modules/npm`). Those are CLI tooling deps we cannot
    pin and that are not on the application request path; gating the build on
    them is an upstream-npm release treadmill. Our own Python/JS dependencies
    and application code are still scanned.

## [1.3.0] - 2026-06-21

### Changed

- Removed stale Viewer Notifications wording from the Paging & On-call
  Notifications subtitle and operator documentation. Stakeholder communication
  remains report-based; the Notifications surface keeps its existing name.

### Added

- **Wave 3 Phase 7: Skills-defined remediation workflows.** A `SKILL.md` can
  declare an ordered `## Workflow` of remediation steps (tool, templated
  inputs, `on_failure`, `tier_override`) that the agent executes through the
  existing tier gate: each step is enforced, audited
  (`workflow.step.completed` / `blocked` / `failed`), and routed through the
  approval flow when it requires one; templated inputs resolve `{{incident.*}}`
  and `{{steps.<id>.output}}`. Session profiles gain a `workflow_enabled`
  toggle. A template-resolution failure marks the step failed without aborting
  the run; only a tool-action failure with `on_failure: abort` stops execution.
- **Wave 3 Phase 6: bi-directional ticket synchronization.** Jira and
  ServiceNow connectors can persist incident-to-ticket sync state, push
  mapped incident lifecycle changes in a non-blocking background task, and
  accept signed/token-authenticated inbound status webhooks. Inbound changes
  are recorded on the incident timeline with source `ticket_sync`. Connector
  settings now expose a sync toggle, three-state mapping table, and webhook
  URL.
- **Wave 3 Phase 5: TOTP MFA.** Added encrypted authenticator enrollment,
  purpose-bound five-minute login challenges, bcrypt-hashed one-time recovery
  codes, TOTP replay protection, verified disable, and an organization-level
  enforcement policy for local accounts. The dashboard now includes security
  settings, required enrollment, and MFA challenge screens; SSO/SAML accounts
  continue to use their identity provider's MFA policy.
- **Wave 3 Phase 4: UX and onboarding.** Added email-first signup with
  collision-safe derived usernames, nullable username storage with a partial
  unique index, email-domain OIDC/SAML hints, 72-hour admin invites, and
  organization-scoped `/o/{slug}/dashboard/...` URLs. Existing
  system/light/dark theming and invite-management UI complete the onboarding
  flow.
- **Wave 3 Phase 3: distributed deployment mode.** Added
  `monolith|distributed` topology selection, API/worker/scheduler/dispatcher
  service roles, role-specific routers and background jobs, a PostgreSQL
  LISTEN/NOTIFY bus for `incident.created`, and a distributed Compose stack
  with shared Postgres and Redis. Legacy `development|production` deployment
  mode values remain supported as monolith aliases.
- **Wave 3 Phase 2: audit retention and archival.** Added configurable audit
  retention, an optional S3-compatible gzip JSONL archive sink, and a daily
  02:00 UTC archive/prune scheduler. Expired rows are deleted only after a
  successful upload when archival is enabled; otherwise they are pruned
  directly. Existing per-workspace retention overrides remain supported.
- **Wave 3 Phase 1: compliance posture.** Added CycloneDX SBOM generation
  with Syft, high/critical image scanning with Trivy, a digest-only Cosign
  signing scaffold, weekly Dependabot updates, and scheduled/push CodeQL
  analysis for Python and JavaScript/TypeScript.
- **Wave 2 Phase 5: source control, docs, status, and ChatOps breadth.** Added
  Gitea repository/file/issue/pull-request workflows, Google Docs read/export
  through OAuth or service-account auth, and Statuspage component/incident
  reads plus tier-governed incident creation. Google Chat Notification
  Channels now support Respond and Track, encrypt service-account credentials,
  retain durable message resource names, and update lifecycle posts in place.
- **Wave 2 Phase 4: infrastructure automation connectors.** Added Terraform
  Cloud workspace/run reads plus speculative plan and apply actions, Argo CD
  application/sync/diff reads plus sync and rollback actions, and Ansible
  Automation Controller template/job reads plus launch. Every automation
  mutation is destructive-classified and always requires Tier 1 approval.
- **Wave 2 Phase 3: CI/CD connectors.** Added Jenkins, CircleCI, and Azure
  Pipelines native adapters for job/pipeline/run status reads and tier-governed
  build or pipeline triggers. Jenkins supports nested jobs and API-token Basic
  auth; CircleCI supports hosted/self-hosted API bases; Azure Pipelines uses
  the 7.1 Pipelines API with PAT or OAuth auth.
- **Wave 2 Phase 2: observability and error-ingest breadth.** Added native
  webhook parsers for Rollbar, BugSnag, Elastic/OpenSearch Watcher, Honeycomb,
  Dynatrace, AppDynamics, and Grafana Loki. Each adapter maps provider severity,
  a stable deduplication fingerprint, and resolved/clearing state into the
  existing incident create/update pipeline.
- **Wave 2 Phase 1: ITSM/support integrations.** Added native Zendesk,
  Freshservice, and Asana connectors: ticket/task read, list, create, update,
  comment, and incident-link capabilities. Mutating actions are tier-governed
  (caution-classified). Three new integration kinds with admin-page auth
  guidance; no schema migration required.
- **Wave 1 observability, infrastructure, and ChatOps breadth.** Added native
  Sentry issue/metric-alert, New Relic workflow, and Splunk webhook ingest
  adapters with source-specific severity, fingerprint, and resolved-state
  mapping. Added an encrypted Kubernetes API connector for pods, events, logs,
  deployments, approval-gated rollout restarts, and approval-gated pod
  deletion. Discord Notification Channels now support both Respond and Track,
  capture durable message IDs, and edit the shared lifecycle post in place.
- **Repository, tracker, ITSM, and documentation integration breadth.** Added
  native adapters for Bitbucket Cloud/Data Center, Azure DevOps Repos/Boards,
  Jira Cloud/on-premises, Confluence Cloud/on-premises, ServiceNow, Linear,
  and Notion. Capabilities include repository/file reads, PR workflows,
  work-item and issue creation/updates/transitions/comments, record
  create/update, and runbook/postmortem reads and writes. Azure DevOps and
  Bitbucket merge actions always require operator approval.
- **GitHub and GitLab source-control integrations.** Added encrypted PAT,
  OAuth, and GitHub App authentication; hosted/self-managed API base URLs;
  repository/file reads; issue listing, creation, and comments; PR/MR creation
  and merge; and durable commit/PR/MR links to incidents. Merge tools always
  require operator approval.
- **Encrypted integration connector foundation.** Added tenant-scoped
  `integration_connectors`, an adapter/capability registry, non-fatal connection
  probes, and an admin Integrations page for create/edit/test/enable/disable.
  Connector auth JSON is Fernet-encrypted and write-only. Enabled adapter
  capabilities become internal tools that reuse the existing skill tier gate,
  approval flow, and audit log.
- **Incident reports and organization SMTP.** Admins can configure per-workspace
  SMTP with an encrypted password and environment fallback, send a live test,
  export incident metrics as CSV or ReportLab PDF, and schedule weekly,
  monthly, or quarterly report attachments.
- **Respond / Track notification lanes.** Admins can mark Slack, Microsoft
  Teams, and AWS EventBridge Notification Channels for shared incident
  tracking. Track posts are one-way status cards; Slack edits one durable post
  per incident, Teams posts follow-ups, and EventBridge emits the versioned
  `opsmender.incident.status` event. Migration `d0e1f2a3b4c5` adds
  `bot_connectors.lanes` and `incident_track_posts`.
- **AWS EventBridge delivery.** Per-organization EventBridge connectors support
  the runtime AWS credential chain, explicit access credentials, or an assumed
  role. Credentials and the event-bus name are encrypted at rest.

- **Memory table selection and bulk actions.** The Memories page now has row
  checkboxes, a current-page select-all checkbox, and a dynamic Actions menu.
  One selected memory can be edited or deleted; multiple selections expose
  confirmed **Delete all** with the exact count. Bulk deletion is atomic.
- **Team-scoped memory management.** Admins may edit/delete any memory.
  Operators may edit/delete only memories belonging to services owned by their
  teams; global memories are admin-only for mutation. The API exposes
  per-memory `can_edit`/`can_delete` and adds `POST /memories/bulk-delete`.
- **Incident selection Actions.** Selecting incident rows activates an Actions
  menu with Acknowledge, confirmed Mark as resolved, state-gated Reopen,
  Combine, and dynamic admin-only Delete/Delete all. Admins may resolve/reopen
  across services; Operators may do so only when the selection belongs to one
  service. Lifecycle and delete batches validate atomically before mutation.

- **Per-user notification center (the 🔔 bell).** Every signed-in user now has
  an in-app notification center: a bell in the top bar with an unread badge, a
  dropdown of recent items (per-category icon, deep link, relative time), a
  full archive page (`/dashboard/notifications`) with mark-read / delete /
  load-more, and live updates over a new per-user WebSocket
  (`WS /notifications/stream`). New `in_app_notifications` table (migration
  `a7b8c9d0e1f2`), `InAppNotificationRepo`, REST routes
  (`/notifications` list · `/unread-count` · `{id}/read` · `/read-all` ·
  `DELETE {id}`), and a central `backend/notifications` emit service that
  persists, honors preferences, and best-effort live-pushes. Wired into events
  that already fire:
  - **incident.assigned**: assigning an incident to someone else (per-incident
    and bulk acknowledge/reassign); self-ack stays silent.
  - **incident.combined**: a secondary's assignee is told their incident was
    folded into the primary.
  - **approval.requested**: every admin/operator is notified when a Tier 1
    action awaits approval.
  - **mention.comment**: `@username` in an incident comment notifies the
    mentioned user (email-safe parsing; self-mentions skipped).
  - **account.role_changed**: a user is told when an admin changes their role.
- **Notification preferences.** A per-user preferences page
  (`/dashboard/notifications/preferences`) and API
  (`GET/PUT /notifications/preferences`): mute notifications per category and
  set **quiet hours** (which suppress only the live pop/badge, items still
  land in the center). Stored on the existing `user_notification_prefs` row.

### Notes

- **Operator memory visibility is service-scoped.** Operators now see global
  memories plus memories associated with services owned by their teams.

- **Memory is now continuous, not approval-gated.** Approval/rejection and
  hidden/unhidden states were removed from the schema, API, recall path, and UI.
  Existing rows become ordinary immediately recallable memories. Auto-compaction
  still starts above 50 memories and now has explicit service isolation;
  global memories compact only with other global memories. Migration
  `b8c9d0e1f2a3`.

- **SLO-breach notifications are deferred.** SLO breaches are computed
  on-demand (`/sla-recommendations`) with no persisted breach-state, so
  notifying correctly needs transition tracking: a follow-up rather than a
  per-poll emit.

### Removed

- **Legacy Viewer Notifications.** Removed `webhook_triggers`, its API,
  delivery runtime, schemas/repository, tests, and frontend routes. Inform
  delivery is now reports-only.
- **Viewer Notifications navigation.** The legacy configuration surface is
  hidden and no longer accepts new configuration through Paging. Its retained
  data/API are removed in Wave 1 Phase 2 when reports replace it.

- **Incident `closed` status and auto-close scheduler.** `resolved` is now the
  final incident status. Migration `c9d0e1f2a3b4` normalizes existing closed
  rows to resolved. The resolved-to-closed scheduler, its environment
  variables, UI filters, API acceptance, and status handling were removed.

## [1.2.0] - 2026-06-18

### Added

- **Manual-QA Playwright walkthrough (`qa/`).** A standalone, dependency-light
  Playwright runner (`node qa/run-qa.mjs`) that drives the real operator console
  end-to-end (login → team → service → escalation policy → roster → roster
  calendar → notifications → incident create/ack/resolve → SLA target → model
  test-connection → logout) capturing console/page/5xx errors per step with
  soft assertions and writing `qa/report/qa-report.{md,json}` plus failure
  screenshots. Parameterized via env vars / `qa.config.json`, with optional
  best-effort cleanup of QA-prefixed entities. See `qa/README.md`.

### Fixed

- **Incident-merge external-id re-dedup.** `IncidentRepo.get_by_external_fingerprint`
  now follows the `merged_into_incident_id` chain, so a re-firing alert (ingest
  webhook or SLA poller) deduplicates onto the surviving primary instead of the
  merged-away secondary; the secondary is never reopened. Cyclic/broken pointers
  fall back to the last reachable incident. Closes the documented v1.2
  incident-merge follow-up.

- **Python 3.11 compatibility (`backend/skills/template.py`).** The generated
  skill template's deny-list rows used a nested f-string with a `\n` inside the
  outer f-string expression, which is a `SyntaxError` on Python 3.11 (only legal
  on 3.12+) and broke importing the skills route, and thus the whole backend,
  on the project's stated minimum interpreter. Hoisted the row-building into a
  plain statement so the literal newline is valid again. The repo now imports
  and tests cleanly on Python 3.11.
- **Test teardown race ("Cannot operate on a closed database").** The `app`
  test fixture in `tests/test_api.py` disposed the SQLite engine without first
  cancelling in-flight session / background workflow tasks (it doesn't run the
  app lifespan, where that cancellation normally happens). A Tier 0 session
  could leave an orphaned workflow task that queried `model_configs` after the
  DB closed, surfacing as an intermittent teardown `ERROR`. The fixture now
  mirrors the lifespan shutdown: cancel + gather `session_tasks` and
  `background_tasks` before `engine.dispose()`.

### Changed

- **Reliability response-time history + cleaner uptime chart.** Uptime History
  no longer renders a Y axis. SLA target detail now adds **Response Time**
  (15m-24h) and **Response Time History** (7d-365d) charts with a solid average
  line, hover details, and an aggregate average. New
  `GET /sla-targets/{id}/response-time`; migration `e0f1a2b3c4d5` preserves
  avg/min/max latency plus the latency-bearing sample count in 5m/1h rollups,
  so yearly latency history survives 30-day raw-sample pruning. Existing
  rollups cannot be backfilled and show gaps until new post-migration data
  accumulates.
- **Reliability detail: Outage history table + enlarged uptime chart** (replaces
  "Linked Incidents"). A new **Outage history** table lists discrete downtime
  episodes derived from the monitor's own uptime checks, **Started / Ended (or
  "Ongoing") / Duration / Type**, with maintenance-window outages shown in a
  distinct color and tagged "Maintenance" (and, as before, excluded from
  SLA/SLO math). Backend `downtime_episodes` (in `backend/sla/metrics.py`) feeds
  a new `episodes` field on `GET /sla-targets/{id}/uptime`. The "Uptime History"
  strip is replaced by a larger up/down bar chart (`UptimeBarChart`,
  hand-rolled SVG/CSS, no charting dependency) with a dated X axis, an Up/Down
  hover tooltip showing the date/time + status of each bucket. The Y axis was
  subsequently removed for a cleaner status-only presentation.

### Added

- **MTTA dashboard tiles (median time to acknowledge).** The dashboard now
  shows an **MTTA · median time to acknowledge** tile family (24h / 7d / 30d)
  above the existing MTTR tiles. Backed by a new `incidents.acknowledged_at`
  column (migration `a1b2c3mtta01`) stamped once the first time an incident
  gains an assignee (self-ack / chain-ack / takeover) and never overwritten;
  existing incidents are backfilled from the earliest assignment. Exposed on
  `IncidentResponse.acknowledged_at`. Closes the Sprint 59 MTTA follow-up
  (option 1, clean ack timestamp on the incident row).

- **v1.2: Combine incidents (incident merge).** Operators can fold several
  incidents describing the same problem into one canonical incident:
  `POST /incidents/{primary_id}/combine` (admin/operator) moves each secondary's
  comments to the primary, stops the secondary's in-progress AI sessions,
  releases its assignment, and transitions it to a terminal `merged` state
  pointing at the primary via `incidents.merged_into_incident_id` (migration
  `d9e0f1a2b3c4`). Nothing is deleted, so audit trail + external fingerprint
  survive. Merged incidents are hidden from the default incidents list (shown
  only with `?status=merged`); `GET /incidents/{primary_id}/merged` lists a
  primary's folded-in secondaries. Frontend: a **Combine** bulk action (select
  2+ incidents → pick the primary → optional note) and a "combined into …"
  banner on a merged incident's detail page.
- **v1.2 Phase 7, Model/provider UX: live "Test connection".** New endpoint
  `POST /models/configs/{id}/test` (admin/operator) builds the provider from a
  saved config's stored settings and sends a tiny prompt, surfacing real
  failures (bad `base_url`, missing API key, wrong model id, unreachable
  endpoint) that config-time validation can only warn about. Runs off the event
  loop with a 20s ceiling; never mutates the config. The Models page Model
  Manager gains a **Test** button per saved config that reports OK + latency or
  the failure reason.
- **v1.2 Phase 6: Reliability target → Service linkage + SLO-breach
  recommendations.** SLA targets can now link to an owning **Service**
  (`sla_targets.service_id`, migration `c8d9e0f1a2b3`); the target editor gains
  a Service picker and the Reliability page shows the linked service/team on
  each target. New **advisory** endpoint `GET /sla-recommendations` returns
  deterministic (no-LLM, no auto-incident, no auto-page) recommendations for
  active SLOs that are breaching or at risk: severity (critical/warning) by
  burn rate + error budget, the owning service/team for routing, and concrete
  next steps. The Reliability page renders these in an "SLO recommendations"
  panel. Pure engine `backend/sla/recommendations.py`.

- **Ingest clearing-alerts stop in-progress AI sessions.** When an external
  alert with `status=resolved` resolves an existing incident (the dedup
  "updated" path), its `active`/`awaiting_approval` AI sessions are now stopped
  too: matching the operator resolve/close behavior. `IngestResult` carries a
  new `resolved_existing` flag; both ingest routes call `stop_incident_sessions`
  after committing the resolve. (v1.2)

### Fixed

- **Sidebar tier badge updates immediately after saving runtime config.**
  Saving the Default AI Autonomy Tier on the Config page now refreshes the
  sidebar tier badge right away instead of only on the next navigation. The
  Config save dispatches an `opsmender:config-updated` window event that the
  sidebar listens for and re-fetches `/config`.

### Added

- **Resolved incidents auto-close after a cooldown.** A new background scheduler
  (`backend/incidents/autoclose.py`, started in the app lifespan) transitions a
  `resolved` incident to `closed` once it has stayed untouched for
  `OPSMENDER_INCIDENT_AUTO_CLOSE_HOURS` (default **72h / 3 days**), so operators
  don't have to close incidents by hand. "Untouched" is measured by
  `updated_at`, so any edit/activity resets the clock. Enabled by default
  (mirrors the retention scheduler); disable with
  `OPSMENDER_INCIDENT_AUTO_CLOSE_ENABLED=false`. Invalid/non-positive hour values
  fall back to the default so a typo can't collapse the window. Reuses the
  idempotent `IncidentRepo.update_status` (which also stops staged escalation).
- **Resolving an incident stops its in-progress AI sessions.** Resolving an
  incident (single `PATCH /incidents/{id}` status→resolved, or `POST
  /incidents/bulk` action=resolve) now hard-aborts every `active` /
  `awaiting_approval` session linked to that incident, there's no value (and,
  at Tier 0, real risk) in the agent continuing to work a closed-out incident.
  Mirrors the `/sessions/{id}/stop` intercept per session (cancels the workflow
  task, expires dangling pending approvals, sets the session to `stopped` with
  `ended_at`, emits a `session_end` WS event) via the new
  `session_runner.stop_incident_sessions`. Already-terminal sessions are left
  untouched; failures never block the resolve.
- **Incidents list shows in-progress AI sessions + live refresh.** The incidents
  list/detail responses now carry `ai_session_active` / `ai_session_status`
  (an `active`/`awaiting_approval` session wins; otherwise the latest session's
  status), computed from the incident's linked sessions. The incidents table
  renders an animated **"AI · running"** / **"AI · approval"** pill on rows with
  an in-progress session. The page now caches the last list payload across
  navigation (stale-while-revalidate, returning to the page renders instantly
  instead of a full skeleton) and silently auto-refreshes every 15s while the
  tab is visible so the badges stay current.

### Changed

- **Incidents list endpoint no longer issues per-incident queries (N+1).**
  `GET /incidents` now batches assignment/escalation-page/session lookups into
  one query each (`IncidentAssignmentRepo.get_active_for_incidents`,
  `IncidentPageRepo.list_for_incidents`, `SessionRepo.list_for_incidents`)
  instead of two-plus queries per incident, so list cost is roughly constant in
  the number of incidents.

### Fixed

- **AI session start dropped provider connection settings (base_url / API key).**
  When a session was created with an explicit model (the auto-start path and any
  incident-linked session, provider + `model_id` are persisted on the session
  row, but `base_url` / `api_key_env_var` / `api_version` / `provider_meta` are
  not), `session_runner._resolve_llm` rebuilt the provider from only provider +
  `model_id`, so `openai_compatible` (LM Studio, vLLM, llama.cpp) and
  `azure_openai` failed at workflow start with "openai_compatible provider
  requires a base_url". `_resolve_llm` now recovers the full `ModelConfig` by
  matching the stored provider/`model_id` and passes the connection settings
  through (shared `_llm_from_config` helper). Regression test
  `TestResolveLLM::test_resolve_llm_recovers_base_url_for_openai_compatible`.

### Added

- **Interactive Tier 1: every write needs approval, with operator "redirect".**
  For classification-only (legacy) MCP Skills, Tier 1 now routes **every**
  permitted write (safe/caution/destructive) through the operator approval gate,
  not just destructive (Skills that declare explicit per-operation tier policies
  keep their declared `mode`). Beyond approve/reject, the operator can
  **redirect** with free-text steering: `POST /approvals/{id}/redirect` stores the
  guidance in the new `approval_requests.resolution_note` column (migration
  `b7c8d9e0f1a2`), and the LangGraph workflow loops `tier_gate → plan` to
  re-propose with the guidance in context (bounded by `MAX_TIER1_REDIRECTS=15`;
  non-Tier-0 sessions run with recursion_limit 60).
- **Live session intercept: Stop / Override.** Admins (any incident) and
  operators can intercept a running session: `POST /sessions/{id}/stop`
  hard-aborts the workflow task (status → `stopped`) and `POST /sessions/{id}/override`
  converts the session **in place** to a less-autonomous Tier 1/2, assigns the
  incident to the operator, and re-runs under supervision. Backed by a
  single-session `cancel_session_workflow` over the existing named-task registry.
  The session page gains Stop / Override controls and a per-approval **Redirect**
  box; the Start Session modal disables Start until a Tier 1/2 incident is
  acknowledged.

### Changed

- **Tier 1/2 sessions are ACK-then-Start (no auto-start on acknowledge).**
  Acknowledging a Tier 1/2 incident now records ownership but **no longer
  auto-starts** the AI session: an operator starts it explicitly, and
  `POST /sessions` rejects a Tier 1/2 start with `409` until the incident is
  acknowledged. (Tier 0 still auto-starts on incident creation.) The ACK toast
  copy now reads "Start the AI session when ready."

### Removed

- **Legacy ingest auto-start controls.** Now that AI session auto-start is purely
  tier-driven, the obsolete `OPSMENDER_INGEST_AUTO_START_ENABLED` /
  `_MIN_SEVERITY` / `_SOURCE` env vars, their per-org runtime-config overrides,
  the `ingest_auto_start_*` fields on `GET/PUT /config`, the Config-page
  "Ingest Auto-Start" section, and the `doctor` preflight check were removed.
  `IngestAutoStartPolicy` now carries only the resolved session tier. Auto-start
  behavior is unchanged (T0 starts on creation; T1/T2 on acknowledgment). This
  just deletes the dead configuration surface. Existing stored
  `ingest_auto_start_*` runtime-config rows are simply ignored (no migration
  needed).

### Fixed

- **AI session auto-start now correctly follows the AI Autonomy Tier.** A Tier 0
  (Autonomous) incident no longer skips auto-start with
  `auto_start_was_skipped_by_policy (auto_start_disabled)`: the decision was
  gated by a legacy ingest opt-in flag (default off) *before* the tier check.
  Auto-start is now **tier-driven**:
  - **T0** auto-starts an AI session immediately on incident creation: manual,
    fire-test, and ingested alerts alike (test incidents are not exempt).
  - **T1/T2** do **not** start on creation; they start after an Admin/Operator
    **acknowledges** the incident, then run under that tier.
  Acknowledgment is Admin/Operator-only (Viewers cannot), and acknowledging an
  incident that already has an active session never creates a duplicate. If
  auto-start can't run (e.g. no enabled model), incident creation/acknowledgment
  still succeeds and the reason is surfaced in the toast. The session tier is
  stored on each session and governs execution. Toast copy was corrected (e.g.
  "Incident created. AI session auto-started under Tier 0 (Autonomous)." /
  "…will start after acknowledgment." / "…auto-start failed: no enabled model
  configured."). The legacy `OPSMENDER_INGEST_AUTO_START_*` env vars no longer
  gate the decision (tier alone decides). `POST /incidents` now returns the
  auto-start outcome alongside the incident (`auto_start_status`,
  `auto_start_message`, `resolved_tier`); `POST /incidents/{id}/ack` returns the
  same.

### Changed

- **Manual incident service and model cleanup.** Manual incidents now
  require an active same-organization Service. Services support up to three
  ranked enabled model configs; OpsMender tries them in order, falls back to
  another enabled model, and carries the incident's selected model into later
  AI sessions when available. The unused service-level Incident auto-start
  policy has been removed; T0 is the only tier eligible for policy-controlled
  auto-start, while T1/T2 remain manual.
- **Admin-only permanent incident deletion.** Admins can delete incidents in
  any lifecycle state from the incident table or detail command strip. Deletion
  cancels tracked AI workflows, removes the incident's sessions and operational
  history transactionally, and detaches retained ingest, bot-action, audit
  finding, and memory records. Operators and viewers cannot access the action.
- **Fire Test Incident now honors T0-only auto-start.** The Incidents-page
  synthetic alert path no longer creates a session directly from the browser.
  A dedicated backend endpoint creates the incident, resolves the same
  service/skill/org tier and auto-start policy as intake, and queues AI work
  only for an allowed T0 result. T1/T2 responses return
  `auto_start_skipped_non_t0` and still provide the created incident.
- **Incident intake auto-start isolation.** Intake now commits and returns the
  incident independently of AI provisioning. When resolved tier is T0, session
  creation and workflow scheduling run in a tracked background task. Enabled
  auto-start at T1/T2 creates no session and logs
  `auto_start_skipped_non_t0` with the resolved tier.
- **Skill-defined AI autonomy behavior.** MCP Skill operations may now declare
  explicit `tiers.T0` / `T1` / `T2` behavior (`autonomous`, `approval`,
  `blocked`, or `advisory`). Deny rules, unknown-tool fail-closed behavior, and
  the generic-command guardrail still take precedence. Legacy skills without
  `tiers` continue through the existing classification matrix and Tier 0
  reversible floor; explicit T0 policy may set `require_reversible: false`.
- **Session tier resolution and T0-only auto-start.** New sessions resolve tier
  from explicit request → service default → effective MCP Skill default →
  organization default → Tier 2. Incident intake and SLO polling only auto-start
  when that result is Tier 0. Services may define an optional default tier.
- **MCP Skill template refresh.** The backend template, MCP Skills page fallback,
  Skill Studio generator, and operator guide now demonstrate enforceable
  per-operation tier policy, generic-tool opt-in, deny precedence, advisory
  behavior, and the Tier 0 reversible override.

### Added

- **v1.2 Phase 5: Service-aware AI context + richer session posts.** When an
  incident belongs to a Service, the AI session now starts grounded in it: the
  runner injects a `## Service context` block (service name, priority,
  description, and allowed MCP servers) into the agent's first `observe` pass,
  so reasoning is anchored to the service it's actually working on. Notification
  Channel **AI-session-completed** posts now include the session **summary**, so
  responders see the outcome in-channel rather than just a status change.
  Backend-only; advisory context that never changes tier/skill enforcement.

- **v1.2 Phase 4: Incident comments + richer timeline.** Operators can now leave
  **comments** on an incident: new `incident_comments` table (migration
  `y4z5a6b7c8d9`) with `GET/POST/DELETE /incidents/{id}/comments` (admin/operator;
  delete restricted to the author or an admin). Comments and the existing v1.1
  **notification receipts** now surface as first-class events on the incident
  command timeline, new `comment` and `notification` lanes, so the timeline
  shows human notes and every channel post alongside alerts, sessions, pages, and
  tool calls. The incident detail page gains a comment composer. Comments are
  advisory context only and never affect enforcement or the AI workflow.

- **v1.2 Phase 3: Session Profile templates.** Five built-in presets give
  operators a quick start for how an AI session runs:
  **Standard Assisted Response**, **Read-only Investigation**, **Fast Triage**,
  **Postmortem Builder**, and **High-Risk Change Review**. `GET
  /workflow-profiles/templates` returns the catalog (name, description, node
  order), and the Session Profiles editor adds a **"New from template"** picker
  that prefills a new profile you can tweak before saving. Templates are starting
  points only. They never change enforcement; the tier gate still governs what
  may execute, and `tier_gate` still sits immediately before `execute`. No schema
  change.

- **v1.2 Phase 2: Postmortem workflow polish + memory-candidate handoff.** The
  postmortem editor's **Memory candidates** bullets now have a real handoff:
  `POST /incidents/{id}/postmortem/memory-candidates` (admin/operator) parses the
  saved postmortem's candidate bullets (skipping template scaffolding) and turns
  each into a **pending** incident memory bound to the incident's service, which
  then flows through the Phase 1 review queue before the AI can recall it.
  Re-running is idempotent (existing candidates are skipped, not duplicated).
  The editor adds a **"Save N to memory"** action and a **section-completeness
  checklist** (which of the seven recommended sections are filled). No schema
  change.

- **v1.2 Phase 1: Incident-memory review/approval gate.** AI-written incident
  memories now require human approval before the agent can recall them. The
  post-session `remember` node writes memories as **`pending`**; only
  **`approved`** memories are recalled into future sessions (enforced in the
  recall query and excluded from auto-compaction), and **`rejected`** memories
  are kept for audit but never recalled. Operator-authored memories are approved
  on create (the author is the reviewer). New `POST /memories/{id}/review`
  (admin/operator) and a `review_status` filter on `GET /memories`. The
  `/dashboard/memories` page gains a review queue: pending badge + banner,
  Review status column/filter, and approve/reject actions. Migration
  `x3y4z5a6b7c8` adds `review_status` / `reviewed_by_user_id` / `reviewed_at` and
  backfills existing memories to `approved` (preserving current behavior). Memory
  remains advisory-only and still cannot bypass tier or skill enforcement.

### Fixed

- **Modal overflow / unreachable footer.** A dialog taller than the viewport
  overflowed off-screen with no scroll, hiding the footer actions, e.g. the
  "Create Connector" button on **Add Notification Channel** at 100% browser zoom
  (you had to zoom out to 75% to submit). The shared `Modal` now caps the panel
  to the viewport (`max-h-[calc(100vh-3rem)]`, flex column) and scrolls the body,
  so the footer is always reachable. This fixes every dialog built on `Modal`.
  Also capped the DataTable **Columns** dropdown (`max-h-[60vh]` + scroll) for
  tables with many columns. Audited all other overlays (Command Palette,
  MultiSelect filters, TopBar menus, incidents date-range, mobile sidebar). They
  were already height-capped.

## [1.1.0] - 2026-06-14

> **Notification Collaboration Upgrade + MCP Skill Studio.** Verified Slack/Teams
> native actions, message update-in-place, Notification Channel testing, and the
> MCP Skill Generator / Skill Studio (with AI assist and Tier 0 safety metadata).

### Added

- **Skill Studio polish.** The Generate-from-MCP wizard gains a tool
  **search/filter**, bulk **Deny all generic** and **Reset to suggestions**
  actions, a live **summary** (tools · flagged · denied), and a **needs-review
  confirm** before generating when any tool is still flagged (AI downgrade,
  unrecognized verb, autonomous-destructive). The Tier 0-incomplete hard block is
  unchanged. Frontend-only; no schema or enforcement change.

### Fixed

- **Skill Studio Tier 0 safety metadata (v1.1 correctness fix).** Generated MCP
  Skills could never enable Tier 0 autonomy: the generator/wizard collected no
  `compensating_inverse` (and never sent `reversible`), but the parser/enforcement
  Tier 0 floor requires a non-`safe` action to be `reversible: true` **and**
  declare a `compensating_inverse` to run autonomously. The generator schema,
  Markdown emitter, and AI-assist now carry both fields and they round-trip
  through the parser. In the wizard, opting a tool into **Tier 0 (autonomous)**
  reveals `reversible` + `compensating inverse` fields; generation is **blocked**
  until a non-safe Tier 0 tool has both. The backend floor is unchanged and stays
  authoritative: a Tier 0 tool missing the metadata is still blocked (and falls
  to Tier 1 approval), deny-list still wins, and generic command tools stay
  blocked at Tier 0. AI assist may propose `reversible`/`compensating_inverse`
  but autonomous **destructive** inverses (and any reversible tool the model
  could not give an inverse for) are flagged needs-review; it can never invent an
  inverse that relaxes the floor. No schema change.

### Added

- **Skill Studio AI assist (Phase F follow-up).** The MCP Skill generator can now
  use the org's configured model to classify discovered tools and author per-tier
  instructions, seeded by a freeform operator **intent** prompt (e.g. "production
  Kubernetes: be conservative, never auto-delete"). `POST /skills/ai-suggest`
  returns a suggested classification + one-line rationale per tool plus Tier 0/1/2
  guidance. It is strictly an **assist**: the operator reviews and overrides every
  row; arbitrary-command tools (`shell`, `kubectl`, …) are **force-denied
  regardless of the model output**; any model classification *less restrictive*
  than OpsMender's deterministic heuristic is flagged **needs-review**; and the
  resulting draft still passes through the same parser the tier gate uses. With no
  model configured the endpoint returns 503 and the Studio degrades to the
  heuristic suggestions. No LLM output ever relaxes the tier gate. No schema change.

- **v1.1 Phase F: MCP Skill Generator / Skill Studio.** Admins can now select a
  saved MCP server, discover its live tools (`POST /skills/discover`), and get a
  heuristic starting classification for each tool: generic command tools
  (`shell`, `kubectl`, `run_command`, …) are flagged and suggested **deny**;
  clear read verbs → `safe`; destructive verbs → `destructive`; reversible-write
  verbs → `caution`; anything unrecognized → `caution` + needs-review (never
  silently safe). After reviewing/overriding the classifications and adding
  optional per-tier instructions, `POST /skills/generate` **deterministically**
  builds a parseable 3-tier MCP Skill Markdown (YAML `operations` front-matter +
  prose): no LLM, so the output is a pure function of the operator's structured
  input. The draft opens in the existing editor for review/edit before saving
  (Unassigned by default) or downloading. The generated front-matter is
  validated by the same parser the tier gate uses, and the backend tier gate,
  deny lists, generic-command guardrail, and conservative unknown-deny defaults
  remain the execution authority. New Skill Studio "Generate from MCP" flow in
  the UI. No schema change.

- **v1.1 Notification Collaboration Phase E: Notification Channel testing &
  configuration UX.** The connector test endpoint now returns **structured
  checks** (enabled · credentials · capabilities · destination · team scope ·
  native-action readiness), each graded `pass`/`warn`/`fail`, instead of a
  single pass/fail line. A new opt-in **live test** (`POST
  /bot-connectors/{id}/test` with `{"live": true}`) probes the provider
  connection where the adapter supports it and **sends a real test message** to
  the channel's destination (or a supplied `chat_id`), reporting whether it was
  delivered, but only after configuration checks pass, so a misconfigured
  channel never triggers a provider call. The config UI replaces the single
  "Test connection" button with **Check configuration** and **Send live test**,
  and renders the per-check results with pass/warn/fail markers. A
  notifications-capable channel with no destination chat now surfaces a warning
  (lifecycle posts would otherwise be silently skipped). No schema change.

- **v1.1 Notification Collaboration Phase D: message update-in-place with
  follow-up fallback.** Slack Notification Channels now edit the incident card
  in place via `chat.update` using the stored message timestamp, so lifecycle
  status changes (acknowledged/resolved) refresh the existing card, including
  its native action buttons, rather than stacking new messages. When Slack
  cannot edit (edit window closed, message deleted, channel gone) the notifier
  records the attempt and posts a fresh follow-up message instead. Escalations
  (and other pre-built-text posts) intentionally post a new message so they
  re-ping. Microsoft Teams remains follow-up-only and does **not** advertise
  message updates: Microsoft Graph app-only auth cannot edit a posted
  chat-message's content. Updated receipts now carry `delivery_status`
  (`delivered`/`updated`) and `last_updated_at`. No schema change
  (`w2x3y4z5a6b7` remains the head).

- **v1.1 Notification Collaboration Phase C: shared callback framework and
  Microsoft Teams verified actions.** Added a platform-neutral normalized
  callback executor shared by Slack and Teams after platform cryptographic
  verification. Microsoft Teams Notification Channels now deliver Adaptive
  Cards through Graph app-only auth and may opt into Acknowledge, Resolve,
  Escalate, and Start AI Session after a Bot Framework app ID is configured.
  Teams activities require a valid Microsoft-signed JWT, durable Activity-ID
  idempotency, a verified Azure AD object-ID mapping, an active user, and
  Admin/Operator RBAC. The channel UI exposes Teams action readiness; safe
  authenticated-link fallback remains the default.

- **v1.1 Notification Collaboration Phase B: Slack verified native actions.**
  Slack Notification Channels can opt into Block Kit actions for Acknowledge,
  Resolve, Escalate, and Start AI Session once a signing secret is configured.
  Every callback is Slack-signature/timestamp verified, normalized through the
  Phase A coordinator, durably deduplicated, mapped to an active OpsMender
  identity, checked for Admin/Operator RBAC, and audited. Valid callbacks
  promote channel readiness from configured to verified; unmapped users,
  Viewers, disabled channels, invalid signatures, and replays remain
  fail-closed. Resolve cancels escalation, and the Escalate action immediately
  advances to the next configured level.

- **SMTP Email Notification Channel.** Added an outbound-only generic SMTP
  provider for cloud email services and infrastructure relays. Operators can
  configure host/port, STARTTLS or implicit TLS, trusted plain relay mode,
  optional username/password, sender address, and default recipient. SMTP does
  not expose inbound callbacks or interactive actions.

- **v1.1 Notification Collaboration Phase A: common verified-action foundation.** Added migration `w2x3y4z5a6b7` with per-channel native-action/callback readiness state, richer external identity metadata, delivery/update receipt status fields, enriched bot action audit context, and durable `native_action_invocations` idempotency records. The common verified-action coordinator now deduplicates callback action IDs, resolves only verified external identity mappings, applies existing active-user + Admin/Operator RBAC, invokes the existing incident action path, and audits verified/applied/rejected/deduplicated outcomes.

### Fixed

- **v1.1 Phase A cleanup: membership and Notification Channel configuration accuracy.** In default single-workspace mode, **Manage Users** no longer shows an empty add-existing-user dropdown sourced from the same org-scoped member list; account creation/invites stay in **People**, while the modal retains current-member visibility and removal. Explicit multi-org installs keep the existing-user assignment flow, now limited to eligible active, non-deleted users with a clear empty state. Notification Channel copy now uses **Discord Channel ID**, labels the email adapter **Mailgun Email** instead of claiming SMTP/IMAP support, and replaces “Enabled for chat workflows” with “Enable this notification channel.” Mailgun inbound webhooks now fail closed when the connector is disabled, credentials are absent, or the provider signature is missing/invalid. Native action and message-update capabilities remain disabled. Verification: backend **1634 passed, 2 skipped**; frontend **131 passed**; production build clean.

- **v1 finalization: stale 4-tier copy corrected to the shipped 3-tier AI Autonomy model.** The session-detail **Tier capability summary** (`TierCapabilitySummary.tsx`) still rendered the old four-tier ladder. It labeled **Tier 2 as "Assisted / executes safe + caution autonomously"** and showed a removed **Tier 3 "Advisory"** card, directly contradicting the actual advisory-only enforcement and the Start Session modal. It now shows the three real tiers (**0 Autonomous · 1 Approval Required · 2 Advisory Only**) with accurate allow/deny rows (deny-listed, generic-command, and irreversible-beyond-floor actions called out). Also corrected the `Sidebar.tsx` tier badge (`2 → "Advisory"`), the `.env.example` `OPSMENDER_TIER` comment, both example skills (`examples/SKILL.md`, `examples/SKILL.app-incident.md`) tier tables, and `docs/REFERENCE.md` (enforcement matrix + decision D-002, marked superseded). No behavior change: copy/UI accuracy only.

### Added

- **v1.1 follow-up recorded: MCP Skill Generator / Skill Studio.** Roadmap + `wiki/mcp-skills.md` now describe a future flow to select an MCP server, review discovered tools, classify actions per AI Autonomy Tier, add custom instructions, and have the AI generate a saveable/downloadable MCP Skill draft, with the explicit invariant that **the backend tier gate remains the execution authority** (a generated skill never relaxes the gate, deny lists, generic guardrail, or conservative defaults). **Not implemented in v1.**

### Security

- **Native notification actions remain fail-closed.** The new common coordinator cannot run unless the connector is enabled, `native_actions_enabled=true`, and `callback_status=verified`; unsupported platforms, unmapped users, Viewers, inactive/deleted users, and replayed callbacks cannot create a second mutation. Platform capabilities remain disabled in this phase, so no native buttons or public action URLs are exposed yet.

- **Role-based access enforced in the UI and verified at the API (Part 6).** A new `RouteRoleGuard` in the dashboard layout reuses the sidebar role model (`requiredRolesForPath`) so a user who navigates directly to a restricted URL sees a clean **Access denied** panel instead of admin data, not just a hidden nav item. The sidebar already hides admin/AI-config/paging-management items from Operators and limits Viewers to Dashboard + Incidents. Backend authorization is unchanged but now locked by a role-matrix test (`tests/test_role_access.py`): Operators/Viewers are rejected from admin mutations (config, SLA targets, user creation) and Viewers can't read admin surfaces (config, user list), while every role can manage its own profile/password.

### Security

- **Safety red-team fix: Environment Scans (auditor) could execute MCP tools outside the tier/skill gate.** The auditor's `execute_call` ran LLM-chosen MCP tools via a raw `call_tool`, bypassing `audited_tool_call`/`tier_check`. It is now gated read-only: an analyzer may invoke **only** tools the applicable MCP Skill classifies `safe`; writes/remediation/destructive/unknown/generic/deny-listed tools are blocked (conservative default-deny when no skill resolves). The audit-finding **remediate** path already spawns a normal gated session: its stale Tier 3 default is normalized to Tier 2. Red-team validation confirmed all other paths gated (execute node → `audited_tool_call`; rollback → Tier 0 sandbox allowlist; co-pilot chat is text-only and cannot call tools), malformed skill YAML **fails closed**, session tier is immutable mid-session (no mutation route; the gate uses the stored value), and approved actions are parameter-bound. New `tests/test_tier_safety_hardening.py` cases cover the auditor read-only gate, deny-precedence (incl. server-specific deny over global allow), generic case-variants, missing-identifier deny, malformed-YAML fail-closed, and a prompt-injection scenario (an injected `kubectl delete namespace prod` plan is blocked with no execution).
- **Safety hardening: AI cannot execute beyond tier + MCP Skill policy.** Every MCP tool call still flows through the single audited chokepoint (`audited_tool_call` → `tier_check`); the rollback path stays gated by the Tier 0 sandbox allowlist. Added enforceable policy primitives, evaluated from the skill's **structured** YAML front-matter (never natural-language prose):
  - **Generic command-tool guardrail** (`backend/tiers/generic_tools.py`): tools that run arbitrary commands (`shell`, `bash`, `run_command`, `kubectl`, `aws_cli`, `gcloud`, `az`, `terraform`, `sql`, `python`, `node`, and `run_*`/`*_exec`/`*_cli` patterns) are denied by default (**blocked at Tier 0 and Tier 2, approval-required at Tier 1**) unless a scoped wrapper is opted out with `allow_generic: true`.
  - **Deny lists** (`deny: true` on a skill operation) **always win**: blocked at every tier, over allow/`allow_generic`/classification, including Tier 0.
  - **Generalized approval routing**: `EnforcementResult.requires_approval` now drives the gate (destructive **and** generic at Tier 1 route to the approval service), instead of a hard-coded destructive check.
  - **Conservative defaults**: unknown/unclassified actions are never silently allowed (denied at every tier; Tier 1 destructive/generic require approval). Approved actions are **parameter-bound**: the action executed after approval carries exactly the approved parameters.
  Regression tests cover generic blocking/approval, deny precedence, approval routing + parameter binding, and conservative no-skill defaults. UI + `docs/wiki/mcp-skills.md` warn that generic command tools are high-risk and denied by default.

### Changed

- **AI Autonomy: 4 tiers → 3 tiers, default Advisory.** The tier system is now **Tier 0: Autonomous**, **Tier 1: Approval Required**, **Tier 2: Advisory Only** (the default). The old "Tier 3: advise-only" is removed and **remapped to Tier 2** everywhere (`normalize_tier` in `backend/tiers/enforcement.py`, applied in the session runner, config read, and session create; migration `v1w2x3y4z5a6` remaps any stored `runtime_config.tier='3'`). **Tier 2 is now advisory**: the tier gate blocks all execute-phase remediation (read-only observation still runs in the observe node, before the gate); Tier 0/1 behaviour is unchanged; unknown actions are denied at every tier (never silently allowed). `SessionCreate.tier` defaults to 2 server-side (`le=2`); config tier `le=2`. UI: Config shows **"Default AI Autonomy Tier"** with helper text + a red Tier 0 warning; the Start Session modal shows **"AI Autonomy Tier"** (default Tier 2, Tier 0 warning); the Activity tier filter drops Tier 3. AI Autonomy Tier is explicitly separate from incident priority and user role.

### Added

- **MCP Skill Studio: `New from Template`, Unassigned drafts, and Markdown download.** The sidebar **Skills** page is renamed **MCP Skills** (builder experience: *MCP Skill Studio*). Skills gain an **assignment** (`unassigned` / `global` / `server`, migration `v1w2x3y4z5a6`): *Unassigned* skills are saved drafts: editable and downloadable, but **never injected** into AI sessions and not used as the global fallback. Resolution precedence is server-specific → global fallback → none. New `GET /skills/template` returns a structured 3-tier Markdown policy (`backend/skills/template.py`) for **New from Template**, and `GET /skills/{id}/download` (plus a client-side download) exports any skill as Markdown. New guide: [`docs/wiki/mcp-skills.md`](docs/wiki/mcp-skills.md): *skills guide the AI; the backend tier gate enforces what can actually run.*
- **Product roadmap / version-scope guardrail (`docs/ROADMAP.md`).** New authoritative document defining what belongs in v1.0.0 vs v1.1 / v1.2 / v2.0, an explicit "Native Chat Buttons Are Deferred From v1" decision record, the three separate notification concepts (Personal Routing / Notification Channels / Viewer Notifications), and the multi-agent Session Profile future direction. `PROMPT_CONTEXT.md` gains a SCOPE GUARDRAIL pointer + KEY DECISION #11 so future sessions don't expand v1 scope. Docs-only; no code/UI/API/migration change.
- **Notification Channel action/update foundation.** Added signed incident action tokens plus verified actor resolution/RBAC checks for future native acknowledge / resolve / escalate / start-AI-session callbacks. Tokens alone cannot mutate incidents. Added persistent notification receipts (`incident_notification_receipts`) so incident and AI-session lifecycle posts can store provider channel/message/thread ids; the notifier can use those receipts for in-place updates only when both platform capability and adapter support exist. Current v1 Notification Channel platforms still advertise no native interactive actions and no message edit-in-place support, so they continue to send authenticated-link fallback messages.
- **Team-scoped Notification Channels + AI session lifecycle posts.** Notification Channels now have a **Team Scope**: workspace-wide (default for existing channels) or one-or-more specific teams. Incident notification delivery for created / acknowledged / escalated / resolved is filtered deterministically by incident ownership: service team first, then active escalation-chain team, otherwise unowned incidents go only to workspace-wide channels. Incident-linked AI sessions now post lifecycle updates to matching notification channels when sessions start, complete, fail, or time out, with authenticated OpsMender links only. The Notification Channels table and modal show/edit Team Scope; Admin/Operator session-start RBAC remains enforced.
- **Escalation Chain Calendar for on-call coverage visibility.** Escalation Chains now have a read-only **Calendar** action that shows who will be contacted at each level over Today / 7D / 30D / 90D. New `GET /escalation-chains/{id}/calendar` resolves roster and user targets with the existing on-call engine, including daily/weekly/custom rotations, overnight coverage windows, disabled/empty rosters, inactive/deleted users, and admin/operator-only access. The frontend renders compact day cards with level, target, resolved responder, coverage window, status badges, and warnings; Viewers remain blocked from the Paging setup surface.
- **Notification Channels now deliver incident lifecycle updates (created / acknowledged / resolved / escalated).** Enabled channels with the `notifications` capability receive a formatted incident message (title, severity/priority, service/team, current responder (plus previous responder + escalation level on escalations), short description) and an **authenticated incident link**. Created/ack/resolved are hooked in the incidents route after commit; escalation is emitted by the escalation engine when a chain advances a level. Built on new `backend/bots/incident_card.py` + `notifier.deliver_incident_event` / `deliver_incident_text`. **No public/unauthenticated action URLs**: responders act inside OpsMender under login + RBAC.
- **Shared Notification Channel capability model.** New `backend/bots/capabilities.py` is the single source of truth for what each platform can do (`delivery` / `incident_card` / `interactive_actions` / `direct_message` / `shared_channel` / `delivery_only`), exposed per-platform (platforms API gains `label` + `capabilities`) and per-channel (`BotConnectorResponse` gains `platform_label` + `platform_capabilities`). Honesty guardrail: `interactive_actions` is **False for every platform** in v1 (no verified callback path ships yet); unknown platforms default to delivery-only. The channels UI advertises only what a platform supports: chat platforms show an **"Incident updates"** chip, delivery-only platforms (Twilio SMS, email, custom webhook) show **"Delivery-only"** and never an "Actions" chip. Twilio is displayed as **"Twilio (SMS)"**.
- **Direct admin user creation (no invite link required).** New `POST /auth/users` (admin-only) lets an admin create a local user with username, email, role, a temporary password, and active state; the user logs in immediately and can change the password later. Surfaced as a **New user** action on People → Users with a Create User modal (auto-generated copyable temp password + regenerate + active toggle). Invite links remain available; this is the non-invite path.
- **User profiles + avatars.** The `users` table gains `first_name`, `last_name`, and `avatar_color` (migration `q6r7s8t9u0v1`; all nullable). A new generated **initials avatar** (storage-free, a colored square with initials; color is operator-chosen or derived from the username) renders in the top-right menu and across the People surface foundations. `UserResponse` now exposes these fields.
- **Profile & Settings page + self-service editing.** New `/dashboard/settings/profile` page where any user edits their own first/last name, username, email, and avatar color (`PATCH /auth/me`) and changes their password (`POST /auth/me/password`, verifies the current password). The top-right user menu now shows the avatar + display name + email and a **Profile & settings** link, alongside the existing theme controls and a notification-preferences shortcut. Admins can also set first/last name from People management (`PATCH /auth/users/{id}` extended).

### Fixed

- **Incidents `?new=1` / `?test=1` deep links are now admin-gated.** Creating and firing test incidents is admin-only, and the New Incident / Fire Test Incident buttons were already hidden for Operators/Viewers, but the `?new=1` / `?test=1` deep links (used by the Activity and Approvals empty-state "Fire test incident" hints, reachable by non-admins) opened the create / fire-test modal regardless of role, so a non-admin got a modal that 403s on submit. The modal auto-open is now gated by `isAdmin` (the query param is still stripped from the URL for everyone). Regression tests added to `incidents/page.rbac.test.tsx`.
- **Invite links no longer 404.** `_build_invite_url` produced `/invite/<token>` (a path segment), but the static-export accept page is served at `/invite` and reads the token from `?token=`, so generated invite URLs hit a non-existent route. Invite URLs are now `/invite?token=<token>`, matching the page. Invite creation → acceptance now works end-to-end with local auth.
- **Reliability HTTP/HTTPS checks now run automatically.** The SLA poller defaulted to **disabled** (`OPSMENDER_SLA_POLLER_ENABLED=false`) with a 60s interval, so automatic uptime checks never fired even though manual "Test check" worked. It now defaults to **enabled at a 5-minute cadence** (`poller_enabled=True`, `poll_interval_default=300`); a fresh deployment records uptime samples automatically once the backend starts. Operators can still disable it or retune the interval via env. (`.env.example` updated.)
- **SLO objectives now store 3-decimal precision.** `slos.objective_pct` was `NUMERIC(5,4)` (max `9.9999`) and would overflow on PostgreSQL for any realistic objective, even `99.9`. Widened to `NUMERIC(6,3)` (migration `p5q6r7s8t9u0`) so `99.999` and `100.000` store and round-trip cleanly. The simplified SLO editor formats with adaptive precision so `99.999%` never rounds up to `100%`.

### Removed

- **Environment Scans removed from the v1 UI.** Environment Scans don't support the core v1 incident workflow, so they're gone from the sidebar (Observe group), command palette, and keyboard shortcuts, and the `/dashboard/scans` page is deleted. The freed keyboard shortcut `Alt+R` now jumps to Reliability. Backend auditor/scan routes are left intact (no UI exposure) to avoid churn; they can be removed in a later pass.

### Changed

- **People page reworked to the full-width Services-style layout.** Dropped the centered `max-w-6xl` wrapper for full width; both the Users and Invites tables now use the shared `DataTable` filter bar (search + multi-select checkbox filter dropdowns + a pagination row above the table) instead of inline pill filters.
- **Local auth is the default; SSO/SAML affordances hidden unless advanced auth is on.** The People **Auth method** column + filter (and its phone-layout block) render only when `advanced_auth_enabled || sso_configured || saml_configured`; a default v1 install shows no OIDC/SAML controls.
- **Reliability & SLA v1 UI/UX cleanup.** Repositioned Reliability as focused **HTTP/HTTPS uptime + SLA monitoring** ("Monitor HTTP/HTTPS uptime and SLA compliance for your services"), not a generic observability platform.
  - **Main page:** new compact summary row (total targets · up · down · avg 30-day uptime · active SLO warnings); target cards now surface the **monitored URL** (truncated, full on hover), monitor type (HTTP/HTTPS), **current status** (Up/Down/Unknown), 30-day uptime, last-check time, and active SLO count, with edit/delete.
  - **Target detail:** reworked into an uptime/SLA dashboard: header with status badge + clickable URL + **Test check** button; three top cards (Current Status · Last Check · Last 24 Hours with a strip + down-event count + downtime); **Last 7 / 30 / 365-day** summary panels each with **MTBF**; a **custom date-range** uptime + MTBF calculator; and a green/red/gray **uptime history strip** (no response-time/latency charts in v1).
  - **SLO modal simplified:** name, target % (up to 3 decimals), window preset (7/30/90/365 days + custom), enabled. Burn-rate alerting, burn threshold, and error-budget language are removed from the v1 UI (backend fields retained). SLO breaches show a **warning only**: OpsMender does not create incidents from SLO breaches in v1.
  - **Backend:** `/sla-targets` list + detail responses now include `url`, `monitor_type`, `current_status`, `last_check_at`, `uptime_30d_pct`, and `active_slo_count`; `/sla-targets/{id}/uptime` adds `24h`/`365d` windows, custom `start`/`end` range, and `mtbf_seconds` + `down_events` + a bucketed `series`; new `GET /sla-summary` org rollup. Maintenance-window copy corrected to state that suppressed time is **excluded from SLA calculations** (which the sample math already does), not merely silenced.
  - **Future work (documented, not built):** response-time/latency charts, TCP-port and health-check-endpoint monitoring, and SLO-breach → create-incident / notify-team / link-to-Service. Reliability targets may eventually link to Services so a target going down opens an incident for the linked Service.

### Documentation

- **Future direction captured: Multi-Agent Session Profiles.** New `docs/future-multi-agent-session-profiles.md` documents the long-term north star where a Session Profile may assign specialized agents (Observer / Diagnostician / Planner / Executor / Verifier / Reporter) to different incident-response phases: each potentially with its own model, prompt, MCP access, skill set, approval requirement, and memory scope. Added as **Theme 9** in `docs/V2_ROADMAP.md` (explicitly *beyond* committed v2 core, since it would evolve the LangGraph workflow shape) and as decision **D-029** + a glossary entry in `docs/REFERENCE.md`. Documentation only: **no code, schema, API, UI, or test changes**; the single-agent Session Profile remains the supported v1 behavior.

### Fixed

- **Log level now actually applies.** `OPSMENDER_LOG_LEVEL` was read into config but never wired to Python logging or uvicorn, so the backend always logged at INFO regardless of the env var, the dashboard Config setting, or a container restart. New `backend/logging_config.py::configure_logging()` sets the root + `uvicorn`/`uvicorn.access` logger levels (so the setting governs HTTP access logs, the `GET /config 200 OK` lines, too). It's applied in three places: `create_app()` from the env var at boot, lifespan startup re-applies the persisted dashboard value (new `RuntimeConfigRepo.get_global_value`) so a UI change survives restart, and `PUT /config` applies the new level **live** to the running process. Log level is process-global (single-workspace assumption). `.env`/`.env.example` log-level comment corrected to include `CRITICAL` (which the UI already offered).

### Added

- **Audit (AI action history) CSV export.** The Activity page gains a **Download CSV** button backed by a new `GET /audit/export.csv` endpoint that honors the same filters as `GET /audit`. The on-disk audit stays JSONL, nested `tool_parameters`/`result` objects survive intact there, while the export flattens those into JSON-string cells so the rest of each row reads cleanly in a spreadsheet.

### Changed

- **"Workflows" reframed as "Session Profiles" and moved out of the main nav.** The implementation-oriented "Workflows" surface (which asked operators to reorder raw LangGraph nodes) is too low-level for v1. It's renamed **Session Profiles** and removed from the AI Agent sidebar group; it's now reached from **Config → Advanced → Session Profiles** (and the Command Palette, relabeled "Advanced: Session Profiles"). Product framing leads now ("Session Profiles control how an AI incident session runs" (read-only investigation, standard assisted response, fast triage, …)) with the node-order editor kept but clearly labeled **Advanced** and reworded in terms of "phases" rather than nodes (the table column is now "Phases", the editor says "Phase order"). **No backend change**: profiles still map to `workflow_profiles` / graph node ordering under the hood, the default flow is unchanged, and existing custom profiles keep working. The route stays `/dashboard/workflows` for now (bookmarks intact).
- **Paging + Incidents filter bars use even, tight spacing.** The Incidents, Escalation Chains, Services, Rosters, and Maintenance Windows filter bars were laid out with a CSS grid whose `fr` columns stretched each dropdown and spread them apart with uneven gaps. They now use the same flex row as the MCP Servers `DataTable` filter bar: search grows to fill, filter controls keep their natural width at a single consistent `gap-3`, and the Clear / primary action group is pushed to the right edge. Affects `PagingFilterBar` (the four Paging tables) and the inline `IncidentFilterBar`; the single-select time range is pinned to a natural width so it doesn't stretch.
- **Config page spans full width.** Dropped the centered `max-w-5xl` wrapper on `/dashboard/config` so it matches the other widened AI Agent / Observe pages (no wasted side whitespace).
- **Multi-select checkbox filters across Incidents, Escalation, and Paging surfaces; Dashboard/Incidents/Approvals widened.** Dashboard, Incidents, and Approvals dropped their centered `max-w-*` wrappers for full width. The filter dropdowns on **Incidents** (Team / Source / Status / Severity), **Escalation Chains** (Team / Status), **Services** (Team / Status / Coverage / Incident state), **Rosters** (Team / Pattern / State), and **Maintenance Windows** (Status / Scope) are now multi-select checkbox popovers: **no selection = all**, **multiple = OR**. The shared `FilterDropdown` is extracted to `components/ui` and reused by the `DataTable` filter bar, the `PagingFilterBar`, and Incidents. Incidents filtering stays server-side: `GET /incidents` now accepts repeated `status`/`severity`/`source`/`team_id` params (OR via `IN`), backward compatible with single values.
- **Reliability + Activity pages widened; Activity gets the Services-style filter bar.** Reliability (list + detail) and Activity dropped their centered `max-w-6xl` wrappers so they use the full content width. The Activity (audit) table now uses the `filterBar` layout: search + multi-select checkbox dropdowns for **Type** (Pre/Post), **Tier** (0-3), and **Status** (Permitted/Blocked) (OR within a dimension, empty = all) plus the existing date-range picker and pagination.
- **AI Agent pages span full width; Workflows & Agent Teams move onto the shared table.** MCP Servers, Workflows, and Agent Teams dropped their centered `max-w-5xl` wrapper so they use the full content width like Skills/Memories (no wasted side whitespace). Workflows and Agent Teams, previously plain `<table>`s with no search/filter/pagination, are now on the shared `DataTable` with the Services-style filter bar (search + a Status filter dropdown + pagination, with the "Add …" button in the filter row).
- **AI Agent tables get the Services-style filter bar.** Skills, Memories, MCP Servers, and Models now render a single filter row: search + **multi-select checkbox filter dropdowns** (built from each table's existing `filterChips`; OR within a dimension, AND across) + the primary **New …** action on the right, with the "Showing N of M · Rows per page · pagination" summary directly below, matching the Services surface. Implemented as an opt-in `filterBar` layout on the shared `DataTable` (new `FilterDropdown` popover); existing chip-style tables are unchanged. Workflows and Agent Teams intentionally keep their current layout.
- **Notification platform expansion + staged escalation routing.** My Routing now drives delivery from the workspace's configured **Notification Channels** (any enabled connector, Telegram, Signal, WhatsApp, Slack, Discord, Teams, Mattermost, Matrix, Lark/Feishu, DingTalk, WeCom, WeChat, Email, SMS, Home Assistant, BlueBubbles, custom) instead of a hardcoded Slack/Teams/Email/SMS list: adding a channel makes it routable with no routing changes. Each priority is an **ordered escalation of up to 3 stages**: stage 1 fires immediately and each later stage fires after the prior stage's configurable **delay** (default 5 min) if the incident is still unacknowledged; **acknowledgement or resolution stops all remaining stages**. Backed by a new `notification_escalations` table + engine + scheduler tick (`backend/paging/notification_escalation.py`, Alembic `n4o5p6q7r8s9`); delivery is unified through the connector adapter `send_message` path (legacy delivery keys still work via the channel factory). The dispatcher delegates staged routing to the engine while legacy single-channel routing keeps its immediate fan-out: **existing preferences keep working with no data migration** (legacy routing is read as Stage 1). The My Routing UI gains per-priority stage rows (channel select + wait + reorder + remove, max 3); "Add Bot Connector" → **"Add Notification Channel"** and the term "Bot Connector" no longer appears in the UI; routing shows channel friendly-names (provider details stay in channel config). Documented future direction: chat-capable incident cards with Acknowledge/Resolve/Escalate/Start Session + auto-comments (not implemented).
- **Notifications → My Routing reworked into a priority-based routing editor.** The old per-channel checkbox list + 4×4 routing matrix is replaced by four priority rows (P0 Critical / P1 High / P2 Medium / P3 Low), each with a checkbox-dropdown channel multi-select (no Ctrl/Cmd), selected-channel chips, and an expand affordance for per-channel destinations. Channel options derive from the workspace's configured Notification Channels; an empty state links to the Notification Channels tab when none exist. A **Test notification** button sends a one-off test to routed channels via the new `POST /users/me/notification-preferences/test` endpoint (per-channel sent/skipped/failed; never 500s). **Quiet Hours** now supports time zone, start/end, and **days of week**, applies to **P1-P3 only**, and always lets **P0 (Critical)** page through (`backend/paging/dispatch.py` gains an explicit P0 bypass + optional `days` filter; the frontend now writes the flat `weekday_start`/`weekday_end` shape the dispatcher actually reads, fixing a latent mismatch). The **Outbound Hooks** tab is renamed **Viewer Notifications**. Routing Summary stays read-only; no editable team-level routing in v1.
- **v1 Paging & On-call UX finish: editable tables, consistent filters, checkbox/chip multi-selects, copyable intake URLs.** Every Paging table (Teams, Escalation Chains, Services, Rosters, Maintenance Windows) now has an **edit** action beside delete and shares the Services-style filter/search bar (new `PagingFilterBar`). All multi-value pickers moved off native Ctrl/Cmd `<select multiple>` to a new checkbox + chips `MultiSelect` (with an ordered variant for MCP servers and roster rotation members). **Teams** gain an edit modal with searchable people assignment. **Services** show their full copyable alert intake URL (`{public_base_url}/api/v1/intake/{token}`, falling back to `window.location.origin`), an escalation-chain picker, and an Active toggle. **Escalation Chains** are editable, label steps as **Level 1/2/3…**, and target a roster **or user** (team targets deferred to v1.1). **Rosters** are fully editable with ordered Admin/Operator rotation members and a larger calendar that surfaces the coverage window + overnight badge. **Maintenance Windows** moved onto the shared `DataTable` with edit + multi-scope (services/teams) selection. **Notifications** reorganized into four tabs: **My Routing**, a read-only **Routing Summary** (derived from services → chains → rosters → channels; editable team-level routing deferred to v1.1), **Notification Channels**, and **Outbound Hooks**. **Ingest Tokens** removed from the UI (the model + routes remain for internal service-intake token creation). `GET /config` now returns `public_base_url`; new `GET /services/{id}/escalation-chains`; escalation-step creation validates `user` targets.
- **v1 Paging & On-call readiness cleanup.** The sidebar and Paging tabs now center on Teams, Escalation Chains, Services, Rosters, Maintenance Windows, and Notifications. Services own `POST /api/v1/intake/{service_token}`, fixed P0-P3 priority, and ordered MCP servers. Priority Rules are removed from v1 UI/docs and service priority now drives incident priority; legacy backend routes remain compatibility-only. Rosters are schedule-first with Start Date, coverage windows, enabled state, and Viewer exclusion. Maintenance windows drop matching alerts at intake. Notifications consolidates operator delivery, viewer updates, quiet hours, routing by priority, and chat/session behavior; old Bot Connector / viewer-update route bookmarks redirect safely.
- **Release workflow now publishes Linux and Windows executables.** `.github/workflows/release.yml` builds PyInstaller binaries on `ubuntu-latest` and `windows-latest` for every `v*` tag, each packaged as `opsmender-<tag>-<linux-x64|windows-x64>.(tar.gz|zip)` with a matching `.sha256` checksum, and attached to the GitHub Release alongside the source tarball. macOS is skipped for now: GitHub-hosted macOS runners are slow and queue-prone; the matrix can be extended when there's a real operator ask.
- **Docker / GHCR publish removed from the release workflow** in this private mirror: binaries only. The public-repo workflow remains the place where any container image gets published. Repo permissions reduced to `contents: write` only.
- **Install UX overhauled.** README restructured into a product-first layout: what OpsMender is, why, core capabilities, how it works, then two clean install paths: **Run in development mode** (3 commands, `cp .env.example .env && docker compose up`) and **Run in production mode** (same compose file, edit `.env` for `OPSMENDER_DEPLOYMENT_MODE=production` + `OPSMENDER_JWT_SECRET` + `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL/PASSWORD`). Added required-env-vars table, after-first-login checklist, health check, troubleshooting, and a dedicated *Contributing / developer workflow* section. Port 8000 is the canonical entry point everywhere; port 3000 only appears in the hot-reload contributor section.
- **`.env.example`** gains an `OPSMENDER_DEPLOYMENT_MODE` block at the top documenting dev-vs-prod startup-guard behavior; the existing `OPSMENDER_JWT_SECRET` and `OPSMENDER_BOOTSTRAP_ADMIN_*` comments now spell out which values are required in production.
- **`docker/docker-compose.yml`** documents the dev-vs-prod `.env` switch in a top-of-file header and **comments out the Postgres `5432:5432` host-port mapping by default** (was always-exposed): uncomment for psql/pgAdmin access on dev hosts; the app port `8000:8000` stays the canonical entry.
- **Helm chart auto-generates `OPSMENDER_JWT_SECRET` on first install** (64-char `randAlphaNum`) and preserves it across `helm upgrade` via a `lookup` on the existing in-cluster Secret. Operators no longer need to run `openssl rand -hex 32` by hand. Pinning a value in `values.yaml` still works; `existingSecret.name` still wins. Chart README + key reference table updated.
- **Source archive renamed** from `ai-incident-manager-*` to `opsmender-ai-*` to match the current product name.
- **`scripts/build_binary.sh`** reports the correct output path (`dist/opsmender` on Unix, `dist/opsmender.exe` on Windows).
- **Repository, image, and author metadata refreshed** to the current `SpicyDaemon/OpsMender-AI` namespace and `ghcr.io/spicydaemon/opsmender-ai` container image across `pyproject.toml`, `LICENSE`, deployment recipes (Helm, AWS ECS, Azure Container Apps, GCP Cloud Run, OCI Container Instances), Helm chart metadata, frontend learn-more links, the wiki, and the GitHub issue-template config.
- **Removed stale `opsmenderai.com` references** from the wiki landing page.
- **README distribution section updated** to list the cross-platform release-asset names alongside Docker Compose, single-container `opsmender serve`, Helm, and the cloud recipes.
- **REFERENCE.md / PROMPT_CONTEXT.md project structure** refreshed to match the current repo layout; D-014 binary-distribution wording now mentions Linux, Windows, and macOS executables explicitly.

## [1.0.0] - 2026-05-27

**First final release.** Promotion of `v1.0.0-rc.1` after the final-release verification pass. No source code changes between `v1.0.0-rc.1` and `v1.0.0`: same backend (1406 tests passing), same frontend (9 vitest passing, build clean), same Dockerfile, same deployment recipes. The only commits between the two tags were release-readiness docs and these CHANGELOG / docs updates.

**What's in v1.0.0:** all of `[1.0.0-rc.1]` below. The product checklist is green, the simple-by-default install is the default experience, and the SSO/SAML/multi-org surfaces stay in the codebase behind explicit env-flag opt-ins.

**Downstream verification deferred to the owner environment** (not blocking the tag):

- Docker image build (`docker build -f docker/Dockerfile .`): sandbox had no running daemon.
- GHCR push (`docker push ghcr.io/spicydaemon/opsmender-ai:v1.0.0`): requires `GHCR_TOKEN` with `write:packages` scope.
- Cloud recipe live smoke (AWS ECS / Azure Container Apps / GCP Cloud Run / OCI Container Instances / Helm): requires cloud credentials.

Per the final-release policy, if any of those downstream steps fails for the v1.0.0 commit, cut a `v1.0.1` patch: don't relitigate the v1.0.0 tag.

## [1.0.0-rc.1] - 2026-05-27

First release candidate for v1.0.0. All seven items on the v1 product definition checklist pass. Default install is simple-by-default (single workspace, email + admin invite, three roles); SSO / SAML / multi-org stay in the codebase behind explicit env-flag opt-ins. The release-blocker discovered during manual RC testing (Workspace Settings Manage Users / Domains crash) is fixed and locked down with regression tests.

This is **not** the final v1.0.0 tag: that waits on downstream packaging verification.

### Highlights since the last sprint cycle

**Sprint A (Incident Command Center)**: the incident detail page evolved from a passive read surface into a real command center across three sub-steps (Sprint 57 Steps 1-3, also tagged "Sprint A" in the post-review framing):
- **Sticky Incident Command Strip** at the top of `/dashboard/incidents/detail` surfaces lifecycle actions (Acknowledge / Take / Release / Start session / Resolve / Create postmortem) as the operator scrolls.
- **Right-side Incident Context Rail** consolidates severity / status / service / team / owner / escalation step / pending approvals / AI tier in one panel.
- **Unified Incident Timeline** interleaves response events, AI tool activity, and alert evidence into a single chronological feed via new `GET /incidents/{id}/timeline`.
- Sprint 63 follow-up (Sessions 161-162) cleaned up the strip's drift items (stale postmortem-placeholder JSDoc, owner UUID display → resolved `ownerLabel`, `aria-busy` + `aria-live`, unused imports), added vitest smoke tests for the action-visibility matrix, and verified responsive behavior at 320 / 375 / tablet / desktop with a repeatable Playwright verifier.

**Sprint 64 (Default-auth / single-workspace UX simplification)**: fully implements D-027 "Simple by Default, Enterprise-Ready Underneath". Default install lands on a single-workspace + email + admin-invite + three-role flow with no SSO buttons and no org switcher visible. Two new env flags gate the optional surfaces; the disjunction `advanced_auth_enabled || sso_configured || saml_configured` decides whether SSO/SAML admin surfaces render so settings never silently disappear from tenants with an already-configured provider. Backend org-scoping (D-008) untouched, SSO/SAML runtime routes work regardless of the flags. Docs split into [Auth Guide](docs/wiki/auth-guide.md) (default) and [Advanced Auth Guide](docs/wiki/advanced-auth-guide.md) (opt-in surfaces). See per-step entries below.

**Session 167 v1 RC hotfix**: Workspace Settings Manage Users / Domains crash fixed (Rules-of-Hooks violation in `UsersModal` + `DomainsModal`). 2 backend smoke tests + 4 frontend vitest tests added.

### Verification (at the RC tag)
- `uv run python -m pytest -q` → **1406 passed, 2 skipped** (full backend suite, ~10 min).
- `npx vitest run` → **9/9 passed** (frontend smoke + regression suite).
- `cd frontend && npm run build` → clean (existing `metadataBase` warning unchanged; 35 static pages).

### Known non-blocking follow-ups (deferred to v1.1+)
- **Workspace Settings single-card polish**: when `multi_org_enabled=false && orgs.length === 1`, collapse the page to a single Workspace Settings card. Tenants with multiple existing orgs keep the row list. Deliberately deferred from the Session 167 hotfix to avoid an RC-window regression.
- **eslint quality hints**: 31 errors + 51 warnings in the `react-hooks/immutability`, `react-hooks/set-state-in-effect`, `react-hooks/exhaustive-deps` families. None are crash sources; defer to a dedicated cleanup sprint.
- **Sprint 62 Phase 2**: OCI Generative AI provider, Azure AI Foundry non-OpenAI provider, explicit local-runtime presets. Deferred unless an operator asks.
- **MTTA tile family** on the Operations Dashboard: needs a clean ack timestamp on the incident row. Sprint 59 ships MTTR only.
- **Safety-class chip per tool call** on the session detail surface: needs SKILL.md schema work to expose per-tool classification. Sprint 58 follow-up.

### Fixed
- **v1 RC blocker: Workspace Settings "Manage Users" / "Domains" crashed the dashboard** (Session 167). Clicking either button on `/dashboard/organizations` triggered the Next.js global error boundary ("ERROR 500 / Something went wrong"). Root cause: classic React Rules-of-Hooks violation in `UsersModal` and `DomainsModal`: `useMemo(...)` was declared *after* the `if (!open || !org) return null` early return. The first render with `org=null` ran 9 hooks; the second render with `org=set` skipped past the early return and added a 10th `useMemo` hook, which React refuses ("Rendered more hooks than during the previous render"). The error bubbled through the modal and got caught by `global-error.tsx` which displays a hardcoded "ERROR 500" label regardless of the actual cause. Fix: hoist the `useMemo` calls above the early returns in both modals so every render path calls the same hook sequence. No behavior change beyond not crashing: modal contents, click handlers, and backend routes are unchanged. SSO / SAML modals audited at the same time; both already had the early return as their last hook position. **Tests:** 2 new backend smoke tests in `tests/test_api.py::TestOrganizationUsersAndDomainsRouteSmoke` confirming `GET /organizations/{org_id}/users` and `GET /organizations/{org_id}/domains` return the expected payload shape. 4 new frontend vitest tests in `frontend/app/dashboard/organizations/page.test.tsx`: page renders with the "Workspace Settings" label in single-workspace mode; multi-org-only affordances are hidden; clicking Manage Users does not crash; clicking Domains does not crash. Verification: `cd frontend && npm run build` → clean; `npx vitest run` → 9/9 passed; `uv run python -m pytest -q` → **1406 passed, 2 skipped** (+2 vs baseline).

### Added
- **Sprint 64 COMPLETE: Step 4 docs split** (Session 166). Sprint 64 closes. Two new wiki guides: [`docs/wiki/auth-guide.md`](docs/wiki/auth-guide.md) (default model: single workspace + email + admin invite + three roles + bootstrap admin + optional SMTP, what 95% of self-hosted installs run on) and [`docs/wiki/advanced-auth-guide.md`](docs/wiki/advanced-auth-guide.md) (opt-in surfaces: per-tenant OIDC + per-tenant SAML 2.0 + multi-tenant orgs + host-based domain isolation + both env flags + the "settings never silently disappear" rule). Trimmed `docs/wiki/admin-guide.md` §0 (Multi-tenancy) + §1 (Authentication): replaced with a short Authentication-overview section that cross-links the two new guides; section numbering re-anchored at 1. Softened `docs/wiki/people-guide.md` §3 (Auth methods) + §8 (Multi-org behavior) to lead with the default-mode framing and cross-link advanced auth; updated §12 Related guides to point at both new pages. Root `README.md` cross-link reframed to point at all three auth tracks (Auth Guide → People Guide → Advanced Auth Guide). With this Sprint 64 (D-027 implementation) is complete. Verification: pure docs: no build / test cycle needed.
- **Sprint 64 Step 3: Organizations page SSO/SAML row actions gated on `advanced_auth_enabled || sso_configured || saml_configured`** (Session 165). Pure frontend; no backend changes. The Organizations page now reads the three Sprint 64 Step 1 booleans from `/config` and computes the disjunction `advancedAuthUnlocked = advanced_auth_enabled || sso_configured || saml_configured`. The per-row **SSO** and **SAML** action buttons render only when `advancedAuthUnlocked` is true, so a default-install operator who never touched advanced auth sees a clean three-action row (Manage Users · Domains · Edit) instead of being nudged toward enterprise auth. Operators who explicitly set `OPSMENDER_ADVANCED_AUTH_ENABLED=true`, or tenants that already have a saved SSO/SAML provider, continue to see both buttons exactly as before. Per D-027 this is the "settings never silently disappear" rule: an already-configured provider keeps its admin surface reachable regardless of the env flag. The modals + the per-tenant runtime routes (`/auth/sso/...`, `/auth/saml/...`) are untouched: the change is pure visibility gating at the entry point. Verification: `cd frontend && npm run build` → clean.
- **Sprint 64 Step 2: Sidebar + TopBar + Organizations page gated on `multi_org_enabled`** (Session 164). Pure frontend; no backend changes. Three surfaces now read `multi_org_enabled` from the existing `/config` payload (Sprint 64 Step 1) and adapt their copy/affordances:
  - **`Sidebar.tsx`**: refactored `NAV_GROUPS` into a `buildNavGroups(multiOrgEnabled)` factory so the Admin → "Organizations" entry renames to "Workspace Settings" in single-workspace mode. The route stays at `/dashboard/organizations` so existing deep-links and bookmarks keep working.
  - **`TopBar.tsx`**: the org switcher dropdown is now gated on `multi_org_enabled && !tenant.pinned && orgs.length > 0`. In single-workspace mode (the default) the switcher disappears entirely; host-pinned tenants continue to show their read-only badge as before.
  - **`/dashboard/organizations/page.tsx`**: page title swaps to "Workspace Settings" with copy that reads as a single-workspace surface; the "New Organization" / "Create Organization" buttons and per-row Delete button hide in single-workspace mode (deleting the sole workspace would orphan the install). Manage Users / Domains / SSO / SAML / Edit all stay visible since they remain useful for the single workspace.
  - All three surfaces default `multiOrgEnabled` to `false` while the `/config` fetch is in flight so a slow first paint never flashes the multi-org chrome. Verification: `cd frontend && npm run build` → clean (no static-page-count change); pytest skipped: no backend changes.
- **Sprint 64 Step 1: Simple-by-default auth visibility flags surfaced on `/config`** (Session 163). First step of the simple-by-default auth UX sprint. Adds a new env-driven flag `OPSMENDER_ADVANCED_AUTH_ENABLED` (default `false`) and surfaces four booleans on the existing `GET /config` payload: `multi_org_enabled` (env), `advanced_auth_enabled` (env, new), `sso_configured` (per-tenant DB lookup, new), and `saml_configured` (per-tenant DB lookup, new). The flag is **purely a UI visibility hint**: SSO/SAML runtime routes (`/auth/sso/...`, `/auth/saml/...`) keep working regardless, and an org with an already-saved provider config still surfaces its admin settings even when the flag is off. The frontend rule (to land in Step 3) is the disjunction: show advanced auth settings when `advanced_auth_enabled || sso_configured || saml_configured`. New `PeopleConfig.advanced_auth_enabled` field; `.env.example` documents the flag next to `OPSMENDER_MULTI_ORG_ENABLED`. Frontend `ConfigResponse` type carries the three new optional booleans. Tests: 2 new in `tests/test_config_loader.py::TestConfigLoad` (default-false + env-flag-read) and 3 new in `tests/test_api.py::TestConfig` (default-payload, sso-configured-flips-on-existing-row, saml-configured-flips-on-existing-row). Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1404 passed, 2 skipped** (+5 vs the Sprint 63 baseline of 1399, the baseline shifted down from the Sprint 62 high of 1407 when the Sprint 63 terminology scrub deleted the branded-ingest-adapter tests).

### Planning
- **Post-review docs pass** (Session 158, no code shipped). Translated the consolidated post-review recommendations doc into the planning surface. Two new REFERENCE decisions: **D-027: Simple by Default, Enterprise-Ready Underneath** (single workspace default; email + admin invite; SSO/SAML and multi-org kept in the codebase but hidden behind explicit opt-ins via `OPSMENDER_ADVANCED_AUTH_ENABLED` and `OPSMENDER_MULTI_ORG_ENABLED`; "Organizations" admin entry renames to "Workspace Settings" in single-org mode; three roles only: admin / operator / viewer; no separate portals; docs split into default-auth vs advanced-auth tracks) and **D-028: Terminology Policy** (generic incident verbs are correct and stay; OpsMender-native AI vocabulary for governance surfaces; never reference competitors by name in code / comments / docs / sample data / commits; OpenMender status enum stays on Open / In progress / Resolved / Closed). Two cleanup sprints queued in TASKS: **Sprint 63: Incident Command Strip cleanup + terminology scrub** (stale JSDoc fix, owner UUID → username label, accessibility, unused imports, smoke tests, repo-wide grep for competitor references) and **Sprint 64: Single-workspace / default-auth UX simplification** (visibility gating only, no backend removal).

### Added
- **Sprint 62 Step 3: GCP Vertex AI provider** (Session 160). Added `VertexAIProvider` in `backend/llm/providers.py` using `google-cloud-aiplatform` plus ADC. Discovery uses the Vertex AI Model Garden publisher-models REST surface for `google`, `anthropic`, and `meta`; invocation uses the Vertex `generateContent` REST surface. The generic `provider_meta` JSON contract now also carries Vertex `project` + `location`, and the dashboard model-config modal gained matching fields plus a **Refresh Catalog** action. CLI `opsmender config model list|set|bootstrap` gained `--project` and `--location`. Discovery results are normalized to explicit `publisher/model` IDs so partner models remain unambiguous. 15 new tests across provider / registry / CLI / API coverage. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1407 passed, 2 skipped**.
- **Sprint 62 Step 2: AWS Bedrock provider** (Session 159). Added `BedrockProvider` in `backend/llm/providers.py` using `boto3.Session(...)` and the native AWS credential chain (env vars, shared credentials/config, IAM role, ECS/EKS task role). Discovery uses `bedrock.list_foundation_models(byOutputModality="TEXT")`; invocation uses `bedrock-runtime.converse(...)`. Model configs now carry a generic `provider_meta` JSON payload so Bedrock can persist `region` plus optional `profile` without provider-specific columns; this also sets up the same seam for future Vertex/OCI metadata. CLI `opsmender config model list|set|bootstrap` gained `--region` and `--profile`. The dashboard model-config modal now shows AWS Region + optional AWS Profile and adds a **Refresh Catalog** action so operators can re-query Bedrock after filling those fields. 14 new tests across provider / registry / CLI / API coverage. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1392 passed, 2 skipped**.
- **Sprint 62 Step 1: OpenAI-compatible / custom base URL provider** (Session 157). New `OpenAICompatibleProvider` in `backend/llm/providers.py` covers vLLM, LM Studio, OpenRouter, Together, Groq, Fireworks, Anyscale, and most local OpenAI-shape runtimes via a single provider shape. The OpenAI SDK is reused, but the constraints differ: `base_url` is **required** (that's what distinguishes it from the plain `openai` provider) and `api_key_env_var` is **optional** (some local endpoints accept any string or none, the SDK gets a `"no-key"` placeholder when nothing's configured). `list_models` falls back to `[self.model]` if the endpoint doesn't implement `/v1/models`, so the sprint acceptance criterion "manual model entry works even when discovery fails" holds. New `openai_compatible` entry in `ProviderRegistry._SPECS` (`requires_base_url=True`, `requires_api_key=False`, `default_api_key_env_var=None`). Factory wired in `backend/llm/factory.py`. `discover_models` cache gained per-provider TTL overrides: `bedrock` / `vertex_ai` / `oci_genai` / `azure_ai_foundry` reserved at 1h, everyone else stays at the default 60s. Frontend `ConfigSections.tsx` model form marks the API Key field as `(optional)` and adjusts placeholder + helper text when the selected provider's `requires_api_key=false` ("Leave blank for endpoints that don't require auth (e.g. local LM Studio, vLLM)"). 11 new tests (6 provider-level in `tests/test_llm_providers.py::TestOpenAICompatibleProvider`: requires base_url, works without key, uses key when set, missing-env-var-raises-when-configured, list_models success, list_models fallback on error; 5 registry-level in `tests/test_llm_registry.py`: spec registered, validate-requires-base-url, validate-allows-no-key, manual-id-warns-when-allowed, TTL-overrides). Admin guide model section rewritten with a provider table and the new OpenAI-compatible flow. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1378 passed, 2 skipped** (+11 vs the perf-fix baseline of 1367).

### Fixed
- **Sprint 63 command-strip cleanup + responsive closeout** (Sessions 161-162). The incident detail command strip no longer shows a truncated owner UUID when someone else owns the incident; the detail page now resolves and passes a human `ownerLabel` into the strip. The stale "Create postmortem (placeholder)" wording is gone, and the strip root now exposes `aria-busy` plus `aria-live="polite"` so assistive tech can track action state changes more reliably. Added a focused Vitest smoke suite covering the action-visibility matrix (open/unassigned, assigned-to-me, assigned-to-someone-else, resolved/closed) and a repeatable Playwright-based responsive verifier (`npm run test:incident-responsive`) that seeds a long-title incident, captures `320 / 375 / 768 / 1440` screenshots, and fails on missing strip/actions or horizontal overflow. Verification: `cd frontend && npm run test -- IncidentCommandStrip` → **5 passed**; `cd frontend && npm run test:incident-responsive` → passed; `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1399 passed, 2 skipped**.
- **`/dashboard/models` page load** (Session 156). The Models page was slow because every paint re-ran `ProviderRegistry.discover_models()` synchronously across all four providers, each making a live API call. The dominant stalls were (a) `OpenAIProvider.list_models()` hitting `api.openai.com` with the SDK's default 600s timeout × 2 retries on bad keys, and (b) `OllamaProvider.list_models()` calling `urllib.request.urlopen` with **no timeout** against `localhost:11434`: fast `ECONNREFUSED` on Windows but a full 75s TCP connect timeout on Linux behind a dropping firewall. Three changes: (1) OpenAI discovery now uses `client.with_options(timeout=2.0, max_retries=0).models.list()` so a bad key fails in 2s instead of 20 min; (2) Ollama discovery passes `timeout=2.0` to `urlopen`; (3) `ProviderRegistry.discover_models` gets a process-level 60s TTL cache keyed on the discovery params tuple so repeat page paints within the window are instant. New `clear_discovery_cache()` test-only helper plus a `use_cache=False` escape hatch for callers that genuinely need a fresh read. Test coverage: new `test_discover_models_caches_within_ttl` in `tests/test_llm_registry.py` plus an autouse fixture that clears the cache before/after each test in that module so monkeypatched providers always take effect. Net effect: cold-paint wall-clock bounded at `~2s × providers_attempted` (was unbounded on Ollama/OpenAI failure); warm-paint within 60s is essentially free.

### Added
- **Sprint 61 COMPLETE: Step 5 docs sweep** (Session 155). Closes the UX-direction Sprint E series. New operator-facing wiki page [docs/wiki/postmortem-guide.md](docs/wiki/postmortem-guide.md) covering the editor, the seven recommended sections, the Edit/Preview toggle, Save/Clear/Reset semantics, role permissions (admin+operator write / viewer read), the `GET / PUT /incidents/{id}/postmortem` REST surface, retention rules, and the memory-candidates → `/dashboard/memories` curation hand-off. `docs/wiki/README.md` index linked. `docs/wiki/operator-guide.md` gained a new "Writing Postmortems" section (#5) plus a "Keyboard quick access" section (#6) covering the `Cmd+K` / `Ctrl+K` Command Palette discovery surface; the Audit Log paragraph now points at the postmortem editor's Timeline section. README's incident-response loop diagram step 5 mentions the editor explicitly, and the feature bullet list gained both an AI-memory ↔ postmortem cross-link and a new Command Palette bullet. `docs/REFERENCE.md` gained **D-026: Postmortem Authoring (Sprint 61)** documenting the seven locked design decisions (single markdown column, template returned from the API not hardcoded, empty PUT clears, role gate, operator-curated memory hand-off, lifetime tracks the incident, command-strip status gate is UX-only). With this the entire UX-direction series (Sprints A through E / Sprints 57-61) is complete.
- **Sprint 61 (UX direction "Sprint E") Step 4: Postmortem authoring surface** (Session 154). The "Create postmortem" button on the Incident Command Strip stops being a placeholder toast and opens a real editor. **Backend:** new Alembic migration `k1l2m3n4o5p6_add_incident_postmortem` adds `incidents.postmortem_md` (nullable Text) and `incidents.postmortem_updated_at` (nullable DateTime); SQLAlchemy `Incident` model gains the matching `Mapped[]` columns; new `IncidentRepo.set_postmortem(...)` (treats empty/whitespace as a clear and zeroes the timestamp); new `IncidentPostmortemResponse` / `IncidentPostmortemUpdate` schemas plus a canonical `DEFAULT_POSTMORTEM_TEMPLATE` shipping the recommended sections (Summary · Impact · Timeline · Root cause · Resolution · Lessons learned · Memory candidates); new routes `GET /incidents/{id}/postmortem` (returns stored markdown + last-edit + the section template so the frontend doesn't hardcode the structure) and `PUT /incidents/{id}/postmortem` (admin/operator only; viewers get 403). **Frontend:** new route `/dashboard/incidents/postmortem?id=...` with a side-by-side editor: left pane toggles between a full-height monospace Markdown textarea (Edit) and a lightweight H2/paragraph/bullet preview (Preview); right rail lists the recommended sections with hints plus a "Reset to template" action and a memory-candidates tip; toolbar carries Save (disabled until dirty), Clear (only when a stored postmortem exists), and a back-to-incident link. New API helpers `getIncidentPostmortem` / `putIncidentPostmortem` in `frontend/lib/api.ts`; matching `IncidentPostmortemResponse` / `IncidentPostmortemUpdate` types. `IncidentCommandStrip` now navigates to the editor instead of showing the placeholder toast. **Tests:** 5 new in `tests/test_api.py::TestIncidentPostmortem` cover the template-on-fresh GET, round-trip PUT, empty-string-clears semantics, viewer-forbidden 403, and missing-incident 404. Verification: `cd frontend && npm run build` → clean (35 → 36 static pages); `uv run python -m pytest -q` → **1366 passed, 2 skipped** (+5 vs the Step 3 baseline).
- **Sprint 61 (UX direction "Sprint E") Step 3: Loading-state polish** (Session 153). The Operations Dashboard (`/dashboard`) used to print a generic `Loading…` text label in five places (the four Attention Queue cards, the On-call coverage panel, both Service health / Noisy services panels, and the Recent activity feed) so a fresh page looked broken until data arrived. Each of those is now a **layout-matching skeleton + per-panel operational text** so the loading state preserves the eventual row geometry and tells the operator what's happening. New in-file helpers in `frontend/app/dashboard/page.tsx`: `PanelRowSkeleton` (row-shaped placeholder with leading text lines + trailing badge pill), `CoverageGridSkeleton` (3-card grid mirroring the on-call team cards), and `LoadingHint` (small status text styled as `role="status"`). Per-panel copy: `Scanning incidents…`, `Checking approval inbox…`, `Polling agent sessions…`, `Looking for failed sessions…`, `Resolving on-call rotations…`, `Loading service health…`, `Building activity feed…`. `AttentionCard` gained a required `loadingHint` prop so each of the four cards explains its own work. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1361 passed, 2 skipped** (pure frontend; zero regressions).
- **Sprint 61 (UX direction "Sprint E") Step 2: Empty-state CTAs** (Session 152). Three top-of-funnel empty states now offer a one-click way into a meaningful flow instead of just linking to a wiki page. **Incidents** empty state gains a **Fire Test Incident** secondary button alongside the existing **New Incident** primary: operators landing on a fresh install can walk the full response loop without crafting a manual incident first. **Approvals** empty state (no status filter) gets a **Fire test incident** link as its action: a synthetic Tier 1 action is the fastest path to seeing the approval inbox populate. **Activity (audit)** empty state gets the same Fire-test link plus copy framing it as the way to generate the first MCP tool calls. All three use the existing `?test=1` deep link into the incidents page (the same one Sprint 61 Step 1's command palette wired up), so the fire-test modal opens on arrival. Pure frontend; no backend changes. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1361 passed, 2 skipped** (zero regressions).
- **Sprint 61 (UX direction "Sprint E") Step 1: Command Palette** (Session 151). Global **Cmd+K / Ctrl+K** opens a type-to-filter command palette. New `frontend/components/CommandPalette.tsx` (~390 LOC) mounted globally inside `DashboardLayout` alongside the existing `KeyboardShortcuts`. The palette has two categories: **Navigate** (every sidebar route, ~25 items) and **Actions** (New incident · Fire test incident · Open pending approvals · Show who's on-call · Run environment scan). Keyboard model: `Cmd+K` opens (even from inside an input, the shortcut is reserved), `↑` / `↓` move the highlight, `Enter` executes, `Esc` closes, outside-click closes. Each row carries a fuzzy-match `keywords` field beyond the label so common synonyms work (e.g. "audit log" → Activity, "schedule" → Rosters). Action items use query-param deep-linking: `/dashboard/incidents?new=1` opens the create-incident modal on arrival, `?test=1` opens the fire-test modal; both params are consumed once and stripped from the URL on `router.replace` so refresh doesn't re-open the modal. The keyboard-shortcut help modal (the existing `?` overlay) now lists `Cmd K` so the palette is discoverable. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1361 passed, 2 skipped** (pure frontend; zero regressions).
- **Sprint 60: Escalation chain preview timeline (UX direction "Sprint D" finish)** (Session 150). The escalation chain editor inside `/dashboard/paging/escalation-chains` now renders a **preview timeline** between the steps list and the add-step form. For each step in step-index order, the timeline shows the cumulative time elapsed (`T+0` / `T+5m` / `T+15m` / `T+1h 5m`) plus "Page {target_name} ({target_type})." An exhaustion row at the bottom shows the total cumulative timeout: "T+30m · Escalation exhausted (no further steps)." Pure presentation on top of the existing steps array: no extra fetches, no backend changes. New `fmtCumulativeTime(seconds)` helper formats short timeline labels. Sprint 49 had shipped the drag-reorder + inline timeout editor + "Where this chain is used" pill list; this commit finishes UX-direction Sprint D's remaining ask (the preview timeline). The doc's "simulation mode" is implicitly satisfied by the static preview: operators can now answer "if a P0 fires now, who gets paged and when?" without scrolling. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1361 passed, 2 skipped** (pure frontend; zero regressions).
- **Sprint 59 COMPLETE: Operations Dashboard (UX direction "Sprint C")** (Session 149, continued). Steps 3-6 land together, closing the sprint. The dashboard now answers every question the UX doc said it should:
  - **Step 3: Service health + Noisy services panels.** Two side-by-side cards below the QuickStat band. *Service health* lists the top 5 services with open incidents, sorted by open count then last activity; rows show service name, team, open-count badge (critical when ≥3, high otherwise), and "Last activity {relative}." *Noisy services* lists the top 5 services by incidents created in the last 24h (per locked decision, incident count, not raw alert volume). Both panels source from the already-loaded incidents array + a new `listServices` fetch; no backend changes.
  - **Step 4: Recent activity feed.** Full-width panel below the service cards. Per locked decision, scope is *incident lifecycle + tool blocks only*: incidents opened / resolved synthesized from the incidents array, plus blocked tool calls pulled from `/audit?permitted=false&limit=25`. Merged, sorted descending by timestamp, top 12 shown. Each row deep-links: incident events → `/dashboard/incidents/detail`, blocked tool calls → `/dashboard/sessions/detail`. Footer links to the full audit log.
  - **Step 5: MTTR rolling windows.** Three tiles (24h / 7d / 30d) showing median time from `created_at` to `resolved`/`closed` for incidents that landed in that window. New `fmtDuration(ms)` + `medianResolveTime(incidents, windowMs)` helpers. MTTA is **deferred**. We don't store a clean ack timestamp on the incident row today; computing it would mean joining `IncidentAssignment` + chain-ack events into a derived view. Tracked as a Sprint 59 follow-up.
  - **Step 6: Tests + docs sweep.** 3 new tests in `tests/test_api.py::TestSessions` cover the new `GET /sessions` route: returns all sessions for the org in started_at-desc order, status_filter narrows the result set, anonymous request is refused. Full suite: **1361 passed, 2 skipped** (+3 vs the Sprint 58 baseline).
- **Sprint 59 Step 2: On-call coverage panel** (Session 149, continued). The Operations Dashboard gains a per-team on-call panel below the QuickStat band. For every team in the org, the panel shows the team name (links to `/dashboard/paging/teams`) and one row per roster with the resolved on-call user. Teams without a roster surface as a coverage gap ("No roster (coverage gap)" in status-medium). Rosters with no current on-call show "Uncovered." Resolution path: dashboard loads teams + rosters + users in parallel with the Attention Queue fetches, then `Promise.all`s `resolveOnCall(rosterId)` for every roster. Misses (network errors, expired-anchor rosters) leave the entry null and render the Uncovered badge; the dashboard never blocks on a roster resolution failure. Username lookup uses the loaded users list; a miss renders the short user id so the row never collapses. Layout: 1 column on mobile, 2 on `md`, 3 on `xl`. Teams with rosters are ordered first (alphabetically); coverage-gap teams come after so they don't dominate the panel top. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1358 passed, 2 skipped** (pure frontend; no backend changes, `listTeams`, `listRosters`, `listUsers`, and `resolveOnCall` are pre-existing).
- **Sprint 59 (UX direction "Sprint C") Step 1: Operations dashboard + Attention Queue** (Session 149). Net-new `/dashboard` index route replaces the legacy "redirect to /dashboard/incidents" behavior. Page answers the four questions an on-call operator opens the app to answer:
  - **Critical, open**: incidents with `severity = critical` and `status in (open, in_progress)`. Top 4 listed; "View all" deep-links to the Incidents page.
  - **Awaiting approval**: pending approval requests across all sessions. Tool name extracted best-effort from the `action.tool` JSON; "requested {relative}" timestamp. Rows deep-link to the originating session.
  - **Active AI sessions**: sessions in `active` or `awaiting_approval` status, sorted most-recent-first. Each row shows session id + status + tier + relative start time and deep-links to `/dashboard/sessions/detail`.
  - **Recent failures**: sessions in `failed` or `timed_out` status, also recent-first. Same deep-link target.
  - Each Attention Queue card carries a tone-colored border (status-critical / status-high / status-medium / status-low), a count badge, an empty-state message, and a "View all" footer link.
  - **Secondary band**: three quick-stat tiles (Open incidents · Critical severity · Resolved last 24h) that link to the Incidents page.
  - The existing `<SetupChecklist>` is rendered above the queue so fresh installs still get the Day-1 setup nudge.
  - **New backend route**: `GET /sessions` lists sessions for the active organization with optional `status_filter` query param (`active` / `awaiting_approval` / `completed` / `failed` / `timed_out`). Backed by the existing `SessionRepo.list_all` repo method which already supported status filtering.
  - **New frontend helper**: `listSessions(params)` in `lib/api.ts`.
  - **Sidebar**: gained a "Dashboard" entry at the top of the Incident Management group with the `LayoutDashboard` icon. `NavItem` type gained an `exact?: boolean` field so `/dashboard` doesn't light up the active state for every `/dashboard/*` child route; the active-state computation switches from `startsWith` to `===` when `exact` is true.
  - **Root redirect**: `/` now goes to `/dashboard` (was `/dashboard/incidents`). Post-login redirects in `app/login/page.tsx`, `app/register/page.tsx`, and `app/invite/page.tsx` updated similarly.
  - **Deferred**: On-call coverage panel, Service health panel, Noisy services, Recent activity, MTTA / MTTR tiles: all in scope for Sprint 59 follow-up steps but not in Step 1.
  - Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1358 passed, 2 skipped** (new GET /sessions route covered indirectly by existing SessionRepo tests; a focused API test is a follow-up).
- **Sprint 58 Steps 2+3+4: Tier capability summary + Tool call cards + Blocked-action callouts** (Session 148, continued). Three components ship together, closing Sprint 58 (Governed AI UX):
  - **Step 2: `TierCapabilitySummary`** (`frontend/components/sessions/TierCapabilitySummary.tsx`). Always-visible headline ("Tier N · Headline: one-liner") at the top of the session detail page; click to expand into a four-card matrix comparing all four tiers (Tier 0 Autonomous · Tier 1 Approval · Tier 2 Assisted · Tier 3 Advisory) with explicit "Allowed" + "Not allowed" rows per tier. Active tier visually highlighted with its tone color. Default-collapsed so the page stays lean; the headline alone satisfies the UX-doc commitment to "always show what the AI is allowed to do."
  - **Step 3: `ToolCallCard`** (`frontend/components/sessions/ToolCallCard.tsx`). Replaces the flat tool-event row in the session detail page's event stream with a richer structured card. Per-event surface: tool name (mono, semibold), phase pill (Executing / Completed / Blocked), MCP server (best-effort tool-name → loaded-server-list lookup; falls back gracefully when no match), runtime (when known), inline `<View parameters>` / `<View result>` disclosure toggles for the JSON blobs, and a timestamp on the right. Border + background colors reflect the phase: accent for executing, status-low for completed, status-critical for blocked.
  - **Step 4: Blocked-action callout** lives inside `ToolCallCard` as a dedicated `data-testid="blocked-action-callout"` block. When `phase === "blocked"` or `permitted === false`, the `block_reason` from the WS payload is surfaced in a status-critical-bordered panel with a "Blocked by tier gate" header: out of a tooltip and into the page, where operators can read it without hovering.
  - **Page wiring.** `mcpServers` state is now loaded once at the top of `/dashboard/sessions/detail` so the new card can do its lookup. The event-stream `.map()` now branches on `ev.kind === "tool"` and renders `ToolCallCard`; every other event kind keeps the existing generic-row rendering. No backend changes: the card reads `phase`, `parameters`, `result`, `permitted`, `block_reason`, and `duration_ms` that the WS event already carries from `backend/api/session_runner.py`.
  - **Deferred:** safety-class chip (safe / caution / destructive). Today that classification lives in the MCP server's SKILL.md markdown body rather than in a structured field; surfacing it cleanly per-tool would need a backend schema change. Tracked as a Sprint 58 follow-up.
  - Verification: `cd frontend && npm run build` → clean (existing `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Sprint 58 (UX direction "Sprint B") Step 1: Session workflow-state header** (Session 148). New `frontend/components/sessions/SessionWorkflowState.tsx` renders an eight-stage pipeline at the top of `/dashboard/sessions/detail` so operators can see at a glance which LangGraph stage the agent is in. Pipeline: **Observing · Diagnosing · Planning · Waiting for approval · Executing · Verifying · Summarizing · Done**. Stages map to the existing LangGraph node names from `backend/agent/graph.py`: `recall` folds into Observing, `remember` into Summarizing, and `tier_gate` shows as a small inline "Tier check" sub-badge over the Execute pill when active (rather than as a primary state). Per-stage status: `done` (checkmark, low-status colored), `current` (accent border + pulsing icon), `pending` (muted), `skipped` (line-through, used for the Approval row when no approval was needed). `awaiting_approval` is derived from session status, not from a node event. No new backend dependency, no new fetches: pure presentation on top of the LogEvent list the session detail page already maintains from WebSocket messages. The component echoes the Tier badge on the right for at-a-glance visibility next to the workflow state. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1358 passed, 2 skipped** (pure frontend change).
- **Branding/theme: `BrandingProvider` scope decision** (Session 147). Per-org branding no longer pretends to override the app-wide accent or the new light/dark theme tokens. `frontend/context/branding.tsx` no longer writes dead `--primary` / `--secondary` CSS variables; instead it only applies browser chrome that is actually live today (`document.title` + favicon). The provider also now restores the product defaults (the `OpsMender` title and `/OpsMender-Dark.png`) when branding is absent or cleared, which fixes stale tenant title/favicon leakage across logout and org switches. Documentation now explicitly treats org colors as future tenant-surface tokens rather than global theme overrides. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Branding/theme: light mode + toggle** (Session 146). The frontend now supports `system`, `light`, and `dark` modes. New `frontend/context/theme.tsx` persists the operator's choice in `localStorage`, resolves `system` via `prefers-color-scheme`, responds to OS theme changes, and updates the root `data-theme` + `color-scheme`. `frontend/app/layout.tsx` injects an early theme bootstrap script to avoid a pre-hydration flash, and `frontend/app/globals.css` now defines a full `[data-theme="light"]` override set for the existing semantic design tokens instead of hard-forcing dark mode. New `ThemeToggle` appears in the auth shell and the logged-in TopBar user menu. `Sidebar.tsx` and `AuthShell.tsx` also swap between the committed dark/light icon + wordmark PNGs based on the resolved theme. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Branding cleanup: removed dead asset copy helper** (Session 145). Deleted `scripts/copy_brand_assets.sh`, which had no callers and still copied into the deleted `frontend/public/logo.png` and `frontend/public/og-image.png` paths from the old brand system. The current app already references the committed `OpsMender-Dark.png` square asset plus the dark/light icon and wordmark PNGs directly, so keeping the stale helper only preserved a broken workflow. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Mobile follow-up: DataTable phone cards** (Session 144). The shared `frontend/components/ui/DataTable.tsx` primitive now renders stacked cards below `md` instead of forcing the tabular layout onto narrow viewports. Search, chip filters, date-range filters, pagination, row selection, bulk actions, row actions, and expanded rows continue to work; only the presentation changes. The primitive also gained `phoneLayout?: (row) => ReactNode` so pages can provide a custom mobile summary when the generic fallback would be too verbose. Initial custom card layouts shipped on Incidents and People (Users + Invites); all other DataTable consumers inherit the generic mobile fallback automatically. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Mobile follow-up: operator-surface audit** (Session 143). Audited the Config-extracted routes and People detail page for phone-width layout issues. Shared fixes in `frontend/components/config/ConfigSections.tsx` reduce card/skeleton padding on narrow viewports, switch dense table shells from clipping to horizontal scroll, allow row-level action groups to wrap, and relax a few leftover fixed-width cells in Models, MCP servers, and Webhook Triggers. The extracted route wrappers (`/dashboard/config`, `/dashboard/models`, `/dashboard/mcp-servers`, `/dashboard/workflows`, `/dashboard/agent-teams`, `/dashboard/bot-connectors`, `/dashboard/webhooks`, `/dashboard/ingest-tokens`) now rely on the dashboard shell for outer spacing instead of stacking an extra inner `p-6`. People detail also drops a lingering fixed-width role editor control and stacks the delete modal footer correctly on phones. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Mobile follow-up: phone nav drawer** (Session 142). The dashboard shell now uses a real phone navigation pattern: below `sm`, the persistent sidebar is hidden and the TopBar exposes a hamburger button that opens a full-width slide-over drawer with the same nav groups, tier indicator, and account actions as desktop. The drawer closes on outside-tap, explicit close, and route change, and body scroll is locked while it is open. Desktop collapse persistence and icon-only mode remain unchanged. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Sprint 56 follow-up: Bulk invite import** (Session 141). `/dashboard/people` now supports a bulk-import flow on the Invites tab: admins can paste `email, role` lines, preview valid vs invalid rows before submit, and batch-create invites through the existing per-invite backend route. The result modal preserves every newly minted one-time URL exactly once, shows per-invite SMTP delivery status, and reports per-line failures without discarding the successful rows. Documentation updated in `docs/wiki/people-guide.md`. Verification: `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged); `uv run python -m pytest -q` → **1358 passed, 2 skipped**.
- **Sprint 56 follow-up: Resend invite from the list** (Session 140). Pending org invites can now be reissued in one click from `/dashboard/people`: the backend `POST /organizations/{org_id}/invites/{invite_id}/resend` route revokes the old token, mints a fresh invite, and returns the same one-time URL + SMTP-delivery payload shape as the original create flow. The Invites table now shows a resend action next to revoke for pending rows and reuses the existing minted-link modal with "Invite resent" copy. Added regression tests covering old-token invalidation and non-pending invite rejection. Verification: `uv run python -m pytest tests/test_invites.py -q` → **14 passed**; `uv run python -m pytest -q` → **1358 passed, 2 skipped**; `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged).
- **Sprint 56 follow-up: Operator-facing People guide** (Session 139). Added new wiki page `docs/wiki/people-guide.md` covering invites, password resets, auth-method badges, deactivation vs soft delete, bootstrap-admin env vars, SMTP/public-base-url settings, and multi-org behavior. Linked it from the wiki index, README, and `docs/REFERENCE.md` so the People surface now has an operator-facing runbook. Also corrected the stale SAML note in `docs/wiki/admin-guide.md`: SAML org configuration is live, not roadmap-only. Verification: `uv run python -m pytest -q` → **1356 passed, 2 skipped**.
- **Sprint 56 follow-up: Per-user auth-method badges** (Session 138). Users now carry a persisted `auth_source` value (`local`, `oidc:<org-slug>`, `saml:<org-slug>`). New Alembic migration `j0k1l2m3n4o5_add_user_auth_source.py` backfills existing rows to `local`; OIDC and SAML JIT login flows now stamp the source on both newly-created and previously-existing users at successful login time. The People list adds an **Auth method** column with filter chips, the per-user detail summary shows the same badge, and SSO/SAML badges deep-link into `/dashboard/organizations` and auto-open the relevant modal. Verification: `uv run python -m pytest -q` → **1356 passed, 2 skipped**; `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged).
- **Sprint 57 Step 3: Incident command timeline** (Session 137). `/dashboard/incidents/detail` now replaces the old session-card stack with a single interleaved command feed. New backend route `GET /incidents/{id}/timeline` aggregates response events (incident open, session start/end, ownership changes, escalation-step fires, page acknowledgements, final incident status), AI tool activity (paired audit entries with safety class, tier decision, params, result, duration), and inbound alert evidence (raw `ingest_log` payloads). New frontend component `frontend/components/incidents/IncidentTimeline.tsx` renders that feed with per-item session annotations (`S1`, `S2`, ...), inline payload/result disclosure, and direct sidecar/full-session actions from timeline rows. Supporting changes: `IngestLogRepo.list_for_incident`, new timeline schemas/types, new frontend API helper `getIncidentTimeline`, and a focused API regression test covering the mixed response/tool/evidence shape. Verification: `uv run python -m pytest -q` → **1355 passed, 2 skipped**; `cd frontend && npm run build` → clean (Next.js `metadataBase` warning unchanged).
- **Sprint 57 Step 2: Incident Context Rail** (Session 136). New `frontend/components/incidents/IncidentContextRail.tsx` replaces the previous "Context" + "Suggested Next Step" cards on the incident detail page. Rail rows: Status, Severity, Service (deep-linked to `/dashboard/paging/services`), Team, Current owner, Escalation step (resolved from chain state, `Step N · status`), Pending approvals (count across all incident sessions, with high-priority badge when non-zero), AI tier (from the most recent active/awaiting_approval session, else "No session yet"). The rail fetches its own supplemental data (services, teams, users, chain state, approvals) so the parent detail page doesn't grow more orchestration. `listApprovals` API helper extended to accept a `session_id` filter (the backend already supported it). Cleaned up: the redundant "Start Session" button inside the old Suggested-Next-Step card (third instance on the page) is gone. **On-call resolution is deferred** to Step 3: the paging panel doesn't currently carry the team's roster id, and resolving "who's on call right now" needs an extra round-trip; the escalation-step row covers most of that need today. Verification: `cd frontend && npm run build` → clean (32 static pages); `uv run python -m pytest -q` → **1354 passed, 2 skipped**.
- **Sprint 57 (UX direction "Sprint A") Step 1: Incident Command Strip** (Session 136). The incident detail page now leads with a sticky command strip at the top of the viewport: status badge + severity badge + truncated title on the left, lifecycle action buttons on the right (Acknowledge / Take or Release / Start session / Resolve / Create postmortem). Visibility is driven by `incident.status` + `pagingPanel.assignment` so the operator never sees an action that would no-op (e.g. Acknowledge disappears once the incident is in-progress; Take flips to Release when the current operator already owns the incident; Resolve flips to "Create postmortem" once the incident lands in `resolved` / `closed`). The strip stays visible during scroll via `position: sticky` + backdrop blur. New component at `frontend/components/incidents/IncidentCommandStrip.tsx`. The page's `load()` was hoisted into a `useCallback reload` so the strip can re-fetch incident + sessions + paging panel after each action. The duplicated "Start Session" button inside the big header card was removed; the strip is now the single point of entry. **No competitor-derived vocabulary anywhere in the surface**: status labels stay on our own enum (Open / In progress / Resolved / Closed). "Create postmortem" is a placeholder toast until the postmortem surface lands in a follow-up step. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1354 passed, 2 skipped** (pure frontend change).

### Changed
- **Removed competitor-derived vocabulary from status labels and historical docs** (Session 136). The status filter chip labels on `/dashboard/incidents` no longer carry parenthesized bridge suffixes: chips now read just Open / In progress / Resolved / Closed. Past CHANGELOG / CURRENT_STATE / TASKS / LOGS entries that framed Sprint 55 around migration shorthand have been rewritten on the page where they're visible to neutral language.

- **Sprint 56 close-out: full-lifecycle smoke test + live verification** (Session 135). New `tests/test_people_e2e.py::test_people_full_lifecycle` walks the entire Sprint 56 surface against the real FastAPI app in one continuous scenario (13 assertions across admin bootstrap → invite mint → public validate → public accept → teammate login → password reset mint → public consume → old-pw-fails + new-pw-works + replay-rejected → blocked-delete-while-active → deactivate → login-refused → preconditions report → soft-delete → username-preserved + email-scrubbed + PATCH-on-deleted-returns-404 → listing-shows-deleted-row → self-delete-blocked). **Suite: 1354 passed, 2 skipped** (+1 e2e on top of the 40 unit tests already covering each step in isolation). Also live-smoked the running dev server: `curl` against `POST /organizations/{id}/invites` → `GET /invites/{token}` → `POST /invites/{token}/accept` works end-to-end, the FastAPI static mount serves `/dashboard/people` + `/invite` at 200, and the `UserResponse.deleted_at` field flows correctly through the JSON serializer.
- **Sprint 56 Steps 5-8: People UI (list + per-user + accept + sidebar)** (Session 135). Closes Sprint 56. Three new frontend routes + a sidebar entry, all wired into the Step 1-4 backend.
  - **`/dashboard/people`**: admin-only list page with two tabs: **Users** and **Invites**. Both use the shared `<DataTable>` for consistency with the rest of the dashboard (search, sort, multi-select chip filters, date-range, persisted preferences). Users tab: columns Username · Role · Status · Joined with role + active/inactive chips and a per-row "Manage" link to the detail page. Invites tab: columns Email · Role · Status · Expires · Sent with role + status chips (pending/accepted/expired/revoked), a toolbar **New invite** button, and a row-level Revoke action that's only shown for pending invites. A counter badge next to each tab pill shows total users + pending invites at a glance.
  - **New-invite flow.** The "New invite" modal takes `email` + `role`, calls `POST /organizations/{org_id}/invites`, and on success opens a follow-up "Invite created" modal that surfaces the one-time URL with a Copy button and reports SMTP delivery status (✓ Email also sent / ✗ Email failed (URL still works) / SMTP not configured). The URL is shown exactly once: refreshing the list does not re-mint.
  - **`/dashboard/people/detail?id=…`**: admin-only per-user page. Summary card (Username · Email · Role · Status · Joined · User ID). Role editor (Save button disabled until the dropdown changes; disabled entirely when editing yourself). Activate / Deactivate toggle (disabled when editing yourself; copy explains "Deactivated users cannot log in. Required before deletion."). Password section with a "Send password reset" button that mints a 24-hour URL and renders the same Copy + SMTP-status modal as the invite flow. Danger zone with a "Delete user" button that opens a preconditions modal: walks the operator through "Account is deactivated" + "Removed from all rosters" checks (calls `GET /auth/users/{id}/delete-preconditions`); the final Delete button stays disabled until both pass. Deleted users (and 404s) render the dedicated **"User no longer in OpsMender"** placeholder per owner direction.
  - **`/invite?token=…`**: public invite-accept page. Validates the token on mount via `GET /invites/{token}`, renders the `org_name + role` heading, pre-fills a suggested username from the email local part, and on submit accepts the invite + sets the returned JWT + redirects to `/dashboard/incidents`. Invalid/expired/used tokens render a friendly "Invite no longer valid: ask the admin to send a fresh link" message with a sign-in link.
  - **`useSearchParams` Suspense wrap.** Both the People detail page and the invite accept page wrap their content in a `<Suspense>` boundary so Next.js 16 static export doesn't bail out (matches the pattern already used by `/dashboard/incidents/detail`).
  - **Sidebar: `Admin → People`** added between Organizations and Config with the `UserCog` lucide icon. Role-gated to admin (matches Organizations).
  - **`GET /auth/users/{id}` backend route** added (admin/operator) so the detail page can fetch a single user. Returns soft-deleted users too: the UI renders the deleted-state placeholder when `deleted_at` is set.
  - **Frontend `lib/api.ts`** gained `getUser(id)`. The rest of the People-related API helpers (`updateUser`, `getUserDeletePreconditions`, `softDeleteUser`, `mintPasswordReset`, `createInvite`, `listInvites`, `revokeInvite`, `getInviteByToken`, `acceptInvite`) shipped in Steps 3-4 are wired by these pages.
  - **Auth-method badge deferred.** The original Step 4 spec called for a per-user "local / oidc:slug / saml:slug" badge linking out to Organizations → SSO config. Implementing it cleanly needs an `auth_source` column on `users` populated by the JIT-provisioning paths in `backend/api/routes/{sso,saml}.py`. Deferring to a Sprint 56 follow-up since the user-management surface is functional without it.
  - **Verified.** `cd frontend && npm run build` → clean (**35 static pages**, up from 32: +`/dashboard/people`, +`/dashboard/people/detail`, +`/invite`). `uv run python -m pytest -q` → **1353 passed, 2 skipped** (no new test failures; the new GET route is covered indirectly by the UI tests landing later if needed).
- **Sprint 56 Step 4: Invite CRUD + public accept** (Session 135). New `backend/api/routes/invites.py` exposes two routers:
  - **Admin** (mounted under `/organizations`, all admin-only): `POST /organizations/{org_id}/invites` mints a 7-day URL-safe token (sha256-hashed at rest), persists the invite, fires best-effort SMTP using the same delivery path as password resets, and returns `{invite, url, email_sent, email_error}`. Refuses (409) when the email already maps to an active member of the org. `GET /organizations/{org_id}/invites` lists every invite for the org with a derived `status` field (`pending` / `accepted` / `expired` / `revoked`). `POST /organizations/{org_id}/invites/{invite_id}/revoke` is idempotent: re-revoking a revoked invite returns the same row.
  - **Public** (mounted under `/invites`, no auth): `GET /invites/{token}` validates without consuming and returns a deliberately limited payload (`email`, `role`, `org_name`, `expires_at`) so the accept page can render without leaking internal IDs. `POST /invites/{token}/accept` creates the user, links them to the inviting org with the role recorded on the invite, marks the invite accepted, and returns a freshly-minted JWT so the recipient drops directly into the dashboard.
  - **Token lifecycle**: 7-day TTL (vs. 24 hours for password resets, invites travel through email queues and people don't click immediately). Single-use; revoked / accepted / expired tokens all return the same generic 400 "Invite is invalid or no longer active" on accept attempts to avoid enumeration.
  - **New `OrgInviteRepo`** (`create`, `get_by_hash`, `get_by_id`, `list_for_org`, `mark_accepted`, `mark_revoked`). All persistence uses the hashed token; the raw value lives only in the admin's response + the email body.
  - **New schemas**: `InviteCreateRequest`, `InviteResponse` (includes derived `status`), `InviteListResponse`, `InviteCreatedResponse`, `InvitePublicResponse`, `InviteAcceptRequest`.
  - **Frontend `lib/api.ts`** ships matching helpers (`createInvite`, `listInvites`, `revokeInvite`, `getInviteByToken`, `acceptInvite`) and the corresponding TypeScript interfaces: ready for the Step 5+7 UI to wire directly.
  - **12 new tests** in `tests/test_invites.py` cover create happy path, admin-only enforcement (operator gets 403), reject-when-already-member, list with mixed statuses, revoke + revoke-idempotency + revoke-404, public GET returns the safe-fields-only payload, public GET on invalid token, accept happy path (creates user + binds to org + mints JWT), accept-is-single-use, accept-rejects-revoked-token, accept-rejects-duplicate-username.
  - **Verified.** `uv run python -m pytest -q` → **1353 passed, 2 skipped** (+12). `cd frontend && npm run build` → clean.
- **Sprint 56 Step 3: User admin routes + password reset backend** (Session 135). Admin-only backend surface for the People page that lands in Steps 5+6. New routes on `backend/api/routes/auth.py`:
  - `PATCH /auth/users/{id}`: change `role` (admin/operator/viewer) and/or `is_active` (admin only). Returns 400 if neither field is supplied; 404 if the user doesn't exist or has been soft-deleted.
  - `GET /auth/users/{id}/delete-preconditions`: surfaces whether the user can be deleted (returns `is_active`, `roster_memberships` count, and a derived `can_delete` boolean). The People page modal will call this before showing the delete confirmation.
  - `POST /auth/users/{id}/soft-delete`: admin only. Refuses if the target is the calling admin (400), active (409), or has any roster memberships (409). On success sets `users.deleted_at`, scrubs `email` to `deleted-{uuid}@deleted.opsmender.local` (frees the unique constraint for future re-invites of the same address), clears `password_hash`. The historical `username` is preserved per owner direction so past incidents continue to render the original name.
  - `POST /auth/users/{id}/reset-password`: admin mints a one-time reset URL bound to a sha256-hashed token (24-hour TTL). Returns `{url, expires_at, email_sent, email_error}`. The URL is the source of truth; SMTP delivery is best-effort and uses `OPSMENDER_PUBLIC_BASE_URL` when set (falls back to the request's derived base URL otherwise).
  - `POST /auth/password-reset/{token}`: public consume endpoint. Recipient POSTs `{password}`. 400 on any failure (invalid / expired / used / user unavailable). Token is single-use; replay returns 400. Returns 204 on success.
  - Defense in depth on `POST /auth/login`: soft-deleted users (with empty `password_hash` after scrubbing) short-circuit before `verify_password` runs, returning the same generic 401 to avoid enumeration.
  - New helpers: `UserRepo.update_fields`, `UserRepo.count_roster_memberships`, `UserRepo.soft_delete`; new `PasswordResetTokenRepo` (`create`, `get_by_hash`, `mark_used`).
  - New schemas: `UserUpdateRequest`, `PasswordResetMintResponse`, `PasswordResetConsumeRequest`, `SoftDeletePreconditions`. `UserResponse` gained optional `deleted_at`.
  - Frontend `lib/api.ts` ships matching helpers (`updateUser`, `getUserDeletePreconditions`, `softDeleteUser`, `mintPasswordReset`, `consumePasswordReset`) so the Steps 5+6 pages can land directly.
  - **13 new tests** in `tests/test_user_admin_routes.py` cover role/active patch happy paths, admin-only enforcement, missing-field 400, missing-user 404, mint → consume round-trip (with old-password-fails + new-password-works + replay-rejection assertions), invalid-token rejection, mint requires admin, soft-delete refuses active users + self-delete + users-on-rosters, and the precondition endpoint reporting `can_delete=true/false` correctly.
  - **Verified.** `uv run python -m pytest -q` → **1341 passed, 2 skipped** (+13). `cd frontend && npm run build` → clean.
- **Sprint 56 Step 2: Close self-registration in production** (Session 135). Anonymous `POST /auth/register` now returns **403 Forbidden** in production once any user exists. Self-registration stays open in two cases: (a) deployment mode is `development`, covers test fixtures + local dev, or (b) the users table is empty, so a fresh production install can still bootstrap a first admin via `/register` when the env-var bootstrap path isn't used. The decision is made by a new `_self_registration_open(db)` helper on `backend/api/routes/auth.py` and exposed publicly via `GET /auth/registration-open` (returns `{ "open": true | false }`). The login page calls this on mount and hides the "Register" link: replacing it with "Self-signup is closed. Ask an admin for an invite.", when registration is closed. The `/register` route page itself is unchanged; submitting against a closed system returns the existing 403 with a clear error message. `tests/conftest.py` defaults `OPSMENDER_DEPLOYMENT_MODE=development` so every fixture that hits `/auth/register` keeps working. 4 new tests in `tests/test_registration_close.py` cover dev-mode-always-open, prod-fresh-install-allows-first-user, prod-closes-after-first-user, and the public-no-auth contract of the new endpoint. Full suite **1328 passed, 2 skipped** (+4); frontend build clean.
- **Sprint 56 Step 1: People surface schema + bootstrap admin + SMTP helper + multi-org flag** (Session 135). First commit of Sprint 56. Plumbing only: no UI surface yet; routes + frontend land in subsequent steps. Specifically:
  - **Schema** (Alembic `i9j0k1l2m3n4`): new `org_invites` table (id, org_id, email, role, token_hash, invited_by_user_id, expires_at, accepted_at, accepted_by_user_id, revoked_at), new `password_reset_tokens` table (id, user_id, token_hash, expires_at, used_at, issued_by_user_id), `users.deleted_at` column (nullable, sets the soft-delete marker per owner direction so past incidents preserve `username` while a delete-aware UI can render a "user no longer in OpsMender" page).
  - **Bootstrap admin**: when `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL` + `OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD` are set AND `users` is empty at API startup, `backend/people/bootstrap.py::bootstrap_admin` creates a default org (`slug=main`) if none exists, then mints the admin user bound to it. Idempotent: re-running with non-empty users is a no-op. Wired into the API lifespan immediately after `set_session_factory`.
  - **Multi-org flag** (`OPSMENDER_MULTI_ORG_ENABLED`, default `false`): per owner direction, single-org is the simple-by-default path. The flag is surfaced to the UI via a new `multi_org_enabled` field on `GET /config`'s `ConfigResponse`. The multi-tenant schema + per-tenant SSO/SAML stays intact; the flag only gates UI affordances (TopBar org switcher, invite-create org picker). Those land in Steps 5+.
  - **SMTP helper** (`backend/people/smtp.py`): stdlib `smtplib`-backed best-effort outbound. `is_configured(cfg)` + `send_email(cfg, to, subject, body) -> (sent, error)`. Never raises; failures log a warning. `OPSMENDER_SMTP_HOST/PORT/USER/PASSWORD/FROM/USE_TLS` env vars. New `smtp_configured` field on `ConfigResponse` so the People UI knows whether to advertise "email sent" alongside the copy-paste URL.
  - **Token helper** (`backend/people/tokens.py`): mints a URL-safe 256-bit token and returns `(raw, sha256_hex)`. Only the hash is persisted. Shared by invites + password resets.
  - **New env vars documented in `.env.example`**: `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL`, `OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD`, `OPSMENDER_MULTI_ORG_ENABLED=false`, `OPSMENDER_PUBLIC_BASE_URL` (used to build invite URLs), `OPSMENDER_SMTP_HOST/PORT/USER/PASSWORD/FROM`, `OPSMENDER_SMTP_USE_TLS=true`.
  - **11 new tests** in `tests/test_people_bootstrap.py` cover token round-trip, SMTP not-configured + connection failure, bootstrap no-op (env unset / users exist), bootstrap happy path (creates org + admin), reuse-existing-org behavior, and the `_username_from_email` sanitization (lowercases, replaces non-alphanumeric runs with `-`, falls back to `admin` on degenerate input).
  - **Verified.** `uv run python -m pytest -q` → **1324 passed, 2 skipped** (+11 vs Session 135); `cd frontend && npm run build` → clean (no UI changes in this step, but the new optional `multi_org_enabled` + `smtp_configured` fields on the `ConfigResponse` TypeScript interface compile).
- **Incidents page Team column + filter** (Session 135). The Incidents dashboard now loads services + teams alongside incidents and resolves each incident's team via its `service_id → service.team_id`. New **Team** column (sortable, searchable, with a multi-select chip filter populated from the teams actually represented in the visible incident set). Status chip labels stay on our own vocabulary (Open / In progress / Resolved / Closed). Search placeholder updated to call out the new searchable surface ("Search by title, description, team, or source…"). Pure frontend; no schema or API changes: `IncidentResponse.service_id` was already on the wire from Sprint 48.
- **Teams + Priority Rules panels now use `<DataTable>`** (Session 135). Both panels had been hand-rolled `<ul>` lists with no search or sort. Now both share the rest of the dashboard's table primitive:
  - **Teams** (`/dashboard/paging/teams`): columns Team · Slug · Description · Created. Search across name + slug + description. Sort by name, slug, and created_at. Created-at date-range filter. Persisted under `opsmender:teams-table`.
  - **Priority Rules** (`/dashboard/paging/priority-rules`): columns # · Rule · Priority · Response · Match condition. Search across rule name + condition JSON. Sort by rule_index, name, priority, response. Multi-select priority chips (P0/P1/P2/P3) and response-mode chips (auto_resolve / notify / page / escalate_immediate). Persisted under `opsmender:priority-rules-table`.
  - Toolbar slot carries the "New …" button; row actions slot carries Delete.
  - With this, every operator-facing list in the Paging surface is on the shared primitive.

### Changed
- **Mobile responsiveness pass** (Session 135). Two quick wins:
  - Dashboard layout's main padding is now `p-4 sm:p-6 lg:p-8` (was a flat `p-8`). On phones the content area picks up ~24 px of horizontal room per side.
  - Sidebar auto-collapses to icon-only on first visit when `window.matchMedia("(max-width: 768px)").matches` is true. Operators can still toggle expand manually; the choice is then persisted to `opsmender:sidebar-collapsed` as usual. Returning operators with a saved preference still get whatever they chose.
- **Sprint 54 Steps 5+6: docs sweep** (Session 134). README, `docs/REFERENCE.md`, `docs/wiki/paging-guide.md`, `docs/wiki/notification-preferences.md`, and `docs/wiki/mobile-incident-response.md` updated to reflect the new IA. Every operator-facing reference to `/dashboard/paging` now points at the specific sub-route (`/teams`, `/services`, `/rosters`, `/priority-rules`, `/escalation-chains`, `/maintenance-windows`, `/my-notifications`); every reference to `/dashboard/config?section=…` is replaced with the new lifted route (e.g. `/dashboard/models`, `/dashboard/mcp-servers`, `/dashboard/ingest-tokens`, `/dashboard/webhooks`, `/dashboard/workflows`, `/dashboard/agent-teams`, `/dashboard/bot-connectors`); the README's "Config page groups" table is rewritten as a "Sidebar groups" table that mirrors the new IA. OAuth callback documentation in `REFERENCE.md` now records the correct return URLs (`/dashboard/mcp-servers?mcp_oauth=…`, `/dashboard/bot-connectors?bot_oauth=…`). The historical Sprint 12 note in the README's roadmap section was left as-is (it accurately records where things lived at the time). Pure docs; no code touched.
- **Sprint 54 Steps 3+4: Config sections lifted into top-level routes; Config page shrunk** (Session 134). The seven Config sections that aren't day-1 operator settings each have their own route now: `/dashboard/models`, `/dashboard/mcp-servers`, `/dashboard/workflows`, `/dashboard/agent-teams`, `/dashboard/bot-connectors`, `/dashboard/webhooks`, `/dashboard/ingest-tokens`. `/dashboard/config` shrinks to just **Runtime defaults** + **Storage & retention** (the two things that genuinely belong on a system-settings page). The ~6300-LOC implementation moved from `frontend/app/dashboard/config/page.tsx` to `frontend/components/config/ConfigSections.tsx` via `git mv` (preserves blame). 14 section components and helpers now have `export` keywords (`Section`, `ConfigCard`, `ConfigPageSkeleton`, `formatLastSeen`, `describeMCPStatus`, `TierSection`, `IngestAutoStartSection`, `ModelSection`, `MCPSection`, `BotConnectorSection`, `IngestTokenSection`, `AgentTeamProfileSection`, `WorkflowProfileSection`, `WebhookTriggerSection`, `RetentionSection`). The dropped orchestrator artifacts (`ConfigSectionId`, `ConfigGroupId`, `CONFIG_GROUPS`, `SECTION_LABELS`, `ConfigPageLinkCard`, `ConfigGroupDeepLink`, the original `ConfigPage` default export) covered ~370 lines.

  **Backend OAuth callbacks re-pointed** so the MCP + bot OAuth flows return to the right new pages: `backend/api/routes/mcp_servers.py` now redirects to `/dashboard/mcp-servers?mcp_oauth=…&detail=…` (was `/dashboard/config?…`); `backend/api/routes/bot_oauth.py` redirects to `/dashboard/bot-connectors?bot_oauth=…&detail=…`. `tests/test_bot_oauth.py::TestCallbackRoute::test_callback_writes_credentials_and_redirects` was updated to match.

  **Sidebar gains 7 new entries** across two groups: **AI Agent** grows from 2 → 6 (adds MCP Servers, Models, Workflows, Agent Teams to Skills + Memories); new top-level **Integrations** group with Bot Connectors + Webhook Triggers + Ingest Tokens. **`SetupChecklist`** deep links re-pointed: "Configure an AI model" → `/dashboard/models`, "Add an MCP server" → `/dashboard/mcp-servers`, "Create an ingest token" → `/dashboard/ingest-tokens`.

  Verification: `cd frontend && npm run build` → clean (32 static pages, up from 25); `uv run python -m pytest -q` → **1313 passed, 2 skipped** (zero regressions after the one test URL update).
- **Sprint 54 Step 2: Paging route split** (Session 134). The `/dashboard/paging` surface is now seven independent routes: `/dashboard/paging/{teams, services, rosters, priority-rules, escalation-chains, maintenance-windows, my-notifications}`. Bare `/dashboard/paging` is now a server-component redirect to `/dashboard/paging/services` (uses `redirect()` from `next/navigation`). The previous single-page implementation (~2700 LOC, all seven tab panels in one file) moved to `frontend/components/paging/PagingShell.tsx`; each new route is a ~5-line `"use client"` wrapper that mounts `<PagingShell initialTab="<tab>" />`. `PagingShell` accepts the active tab via its `initialTab` prop and uses `useRouter().push()` for in-page tab pill clicks so the URL stays in sync. The in-page tab pill nav is preserved as a sub-nav within the section. Sidebar **Paging & On-call** group expanded from one entry to seven, one per tab, with per-item lucide icons (`Users`, `Server`, `Repeat`, `ListOrdered`, `GitBranch`, `Wrench`, `Bell`). `SetupChecklist`'s "Add a paging service" item now points at `/dashboard/paging/services` directly. Verification: `cd frontend && npm run build` → clean (25 static pages, up from 16); `uv run python -m pytest -q` → **1313 passed, 2 skipped** (pure frontend; zero regressions).
- **Sprint 54 Step 1: sidebar IA v2 (shell)** (Session 134). First commit of Sprint 54. `frontend/components/Sidebar.tsx` group structure replaced: **Respond → Incident Management**, **Configure** split into a dedicated **Paging & On-call** group and a new **AI Agent** group (Skills, Memories), **Observe** unchanged, **Admin** unchanged. Per-group collapse persistence dropped, only sidebar width is persisted now. The legacy `opsmender:sidebar-groups-collapsed` `localStorage` key is cleared on hydrate so it doesn't sit around stale. Group headers are now plain labels, not buttons. Items inside the new groups still all point at currently-existing routes: the route extractions (Paging tab split into 7 sub-routes; Models / MCP servers / Workflows / Agent teams / Bot connectors / Webhook triggers / Ingest tokens lifted out of `/dashboard/config` into their own routes; new **Integrations** group) land in subsequent Sprint 54 commits. Verification: `cd frontend && npm run build` → clean (16 static pages); `uv run python -m pytest -q` → **1313 passed, 2 skipped** (pure frontend; zero regressions).
- **TopBar cleanup** (Session 129). Removed the always-visible Incident/Session UUID jump field from the dashboard top bar. Direct UUID navigation remains available through existing detail links and audit/activity surfaces, while the header now prioritizes tenant context, approvals, shortcuts, and user controls. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped**.

### Added
- **Log Level picker bumped to five levels with operator context** (Session 133). The Config → Runtime Config "Log Level" dropdown now includes Python's full standard hierarchy: **DEBUG · INFO · WARNING · ERROR · CRITICAL**. Backend `ConfigUpdate` schema validation (`backend/api/schemas.py`) widened to `^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$`. Each option in the dropdown now carries a short verbosity hint inline (e.g. "INFO: normal operation and above (default)"), and selecting a level shows a longer operator-facing description below explaining what is captured, what is dropped, and the tradeoffs (DEBUG = highest verbosity / loudest logs; CRITICAL = quietest, fatal events only: troubleshooting becomes harder). New module-scope `LOG_LEVEL_DETAILS` map drives the description panel. Pure frontend wording + 1-character backend schema widening; no logic changes. Verification: `cd frontend && npm run build` → clean; full suite still green.
- **Sprint 53: Data retention & garbage collection** (Session 132). Logs auto-prune after **90 days by default** to bound storage growth and avoid OOM / out-of-disk errors on long-running deployments. **Owner-revised defaults**: pruner enabled by default via `OPSMENDER_RETENTION_ENABLED=true` (not opt-in), all four log categories (`audit_entries` · `ingest_log` · `incident_memory_recall_log` · `bot_action_audit`) default to 90 days, operators can shorten / extend / disable per category from Config → "Storage & retention." **Memories are never auto-deleted** (D-025 + D-026). They appear in the storage estimate panel flagged as non-prunable. Backend: new `RetentionConfig` model + Alembic `h8i9j0k1l2m3` + `RetentionConfigRepo` (with `effective_ttl_days` falling back to the 90-day default when no row exists). New `backend/retention/pruner.py`: cross-DB safe via a per-category `(model, ts_col, org_filter)` registry; `IncidentMemoryRecallLog` org-scoped via a subselect through `incident_memories` (it doesn't carry `org_id` directly); 50k row cap per category per pass to avoid lock storms; per-row failures don't abort the rest. New `RetentionScheduler` (6h poll, restart-safe via per-row `last_pruned_at`, wired into the app lifespan alongside the existing escalation + audit schedulers). REST API in `backend/api/routes/retention.py`: `GET /retention` (status + storage estimate, admin/operator), `PUT /retention` (admin, bulk per-category TTL update with validation, `ttl_days = null` disables a category), `POST /retention/run` (admin, one-shot trigger that returns the per-category outcome). New frontend "Storage & retention" group on the Config page with per-category TTL editor, row count + estimated bytes per category, "current default vs override" badge, last-pruned timestamps, inline Save + Disable buttons, three summary tiles (estimated log storage, memories rows + size, scheduler state), "Run pruner now" button + per-category outcome panel, and a clearly-flagged Memories row with a deep-link to `/dashboard/memories`. `.env.example` updated with `OPSMENDER_RETENTION_ENABLED=true` + operator-facing rationale. 20 new tests in `tests/test_retention.py` (14 unit) and `tests/test_api.py::TestRetentionAPI` (6 API). Verification: `cd frontend && npm run build` → clean (17 static pages); full suite stays green. **With this, the entire IA/UX series (Sprints 46-53) is shipped.**
- **Sprint 52: Rosters + Chains table conversions** (Session 131). Both remaining Paging-page lists in `frontend/app/dashboard/paging/page.tsx` now run on the shared `<DataTable>`. **Rosters tab** (`RostersPanel`) replaces its bespoke `<ul>` with `<DataTable>`: columns Roster (name + Calendar icon) · Team (sortable + searchable + chip filter derived from active rosters) · Pattern (chip filter: weekly/daily/custom) · Time zone · Handoff. Per-row Calendar (opens the existing `RosterCalendarModal`) + Delete actions. "New roster" moved into the table toolbar; `<EmptyState>` still handles the zero-rosters case. Persisted under `opsmender:rosters-table`. **Chains tab** (`ChainsPanel`) replaces its bespoke `<ul>` with `<DataTable>`: columns Chain (name + ListOrdered icon) · Team (sortable + searchable + chip filter) · Description (line-clamped, searchable) · Status (active/inactive chip). Per-row Delete. The existing `<StepsEditor>` (HTML5 drag-reorder + inline timeout + Where-used pill list) now renders through the table's `expandedRow` hook: clicking the row chevron lazy-loads + displays a chain's steps via `loadStepsFor`. Replaces the old "Steps / Hide steps" toggle button. Persisted under `opsmender:chains-table`. With this, every operator-facing dashboard table (Activity · Memories · Skills · MCP Servers · Model configs · Ingest tokens · Webhook triggers · Organizations (modals) · Incidents · Services · Rosters · Chains) now runs on the same primitive. Only Sprint 53 (Data retention & GC) remains before the v1.0.0 tag. Verification: `cd frontend && npm run build` → clean (17 static pages); full suite **1293 passed, 2 skipped** (zero regressions, purely frontend).
- **Sprint 51, DataTable rollout sweep: close-out** (Session 130). Final four conversions land in one pass. **Model configs** (`frontend/app/dashboard/config/page.tsx::ModelSection`) gets a provider chip derived from the active configs + a hidden-by-default default/alternate state chip + per-row Default/Edit/Delete actions, persisted under `opsmender:model-configs-table`. **Ingest tokens** gets search across name + provider, provider chips sourced from `listIngestProviders`, Active/Revoked status chips, Created date-range, Revoke/Delete row actions, persisted under `opsmender:ingest-tokens-table`. **Webhook triggers** gets search across name + URL, format chip filter, Active/Inactive status chips, per-row Test/Edit/Delete; the existing `WebhookTestPill` now lives inside the Status column cell so transient test state stays adjacent to the active/inactive badge. Persisted under `opsmender:webhook-triggers-table`. **Organizations members + domains modals** (`frontend/app/dashboard/organizations/page.tsx`): `MembersModal` gets sort + admin/operator/viewer role chips; `DomainsModal` gets sort + Verified/Unverified + Primary/Alternate chips; both use smaller page-size options (10/25/50) and skip `storageKey` since they're modal-local. With this, all eight Sprint 51 rollout targets are on the shared primitive. Verification: `cd frontend && npm run build` → clean (17 static pages); backend suite still green.
- **Sprint 51, DataTable rollout sweep: MCP Servers** (Session 128). Config → MCP Servers now uses the shared `DataTable` instead of the page-local bespoke table. Operators get consistent search, sort, transport/auth/runtime/state filter chips, created-at date-range filtering, column show/hide, persisted preferences under `opsmender:mcp-servers-table`, and shared pagination. Existing admin workflows are preserved as row actions: Test, OAuth Connect/Reconnect, Edit, and Delete, with runtime status dots and test-result pills still inline. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped**.
- **Sprint 51, DataTable rollout sweep: Skills** (Session 127). `/dashboard/skills` now uses the shared `DataTable` instead of grouped card/list sections. The former global-vs-MCP grouping is now a sortable/filterable MCP server column with a Global fallback chip, while focus areas get their own searchable column. Existing admin workflows are preserved as row actions: Edit, Clone, Delete, plus the existing Import .md and New skill header actions. Table preferences persist under `opsmender:skills-table`. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped**.
- **Sprint 51, DataTable rollout sweep: Memories** (Session 126). `/dashboard/memories` now uses the shared `DataTable` instead of the page-local card list, search box, and service chip row. Memory rows now get consistent search, sort, service/visibility filter chips, column show/hide, persisted preferences under `opsmender:memories-table`, and shared pagination. The summary text is preserved through the existing `expandedRow` detail pattern, while row actions keep edit, hide/unhide, delete, and thumbs-up/down feedback controls. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped**.
- **Sprint 51, DataTable rollout sweep: Activity** (Session 125). `/dashboard/activity` now uses the shared `DataTable` instead of its page-local table, filters, column picker, and pagination. The table keeps the existing audit detail workflow through a new generic `expandedRow` option on `DataTable`, so activity rows still expand into the syntax-highlighted Parameters / Result JSON viewer. Activity now gets consistent search, sort, type/tier/status filter chips, timestamp date-range filtering, column show/hide, local table preference persistence under `opsmender:activity-table`, and shared pagination styling. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped**.
- **Sprint 50: Incidents page polish + bulk actions** (Session 124). The shared `DataTable` now supports controlled row selection: per-row checkboxes, a page-level select-all checkbox with indeterminate state, selected-row highlighting, and a bulk-action bar that appears whenever one or more rows are selected. The Incidents dashboard now uses `DataTable` with sortable columns, generic search, status/severity/source filter chips, a "Last activity" date-range filter, column show/hide, persisted page-size/columns under `opsmender:incidents-table`, and row selection. New `POST /incidents/bulk` accepts `acknowledge`, `resolve`, and `reassign` actions across up to 200 incident ids, returns per-row success/error results instead of aborting on the first missing row, and commits successful updates as one batch. Frontend bulk actions currently expose the high-frequency actions, Acknowledge and Resolve; the backend reassign action is available for API and later UI expansion. Six new API tests in `tests/test_api.py::TestIncidentBulkActions` cover bulk resolve, bulk acknowledge, per-row not-found reporting, reassign validation, unknown-action rejection, and the 200-id cap. Verification: `cd frontend && npm run build` → clean; full suite **1293 passed, 2 skipped** (+6 vs Session 123; zero regressions).
- **Sprint 49: Escalation chain visual editor** (Session 123). Closes the services ↔ chains ↔ schedules story visually. New backend routes: `PATCH /paging/escalation-chains/{id}/steps/{step_id}` (inline timeout / `notify_channels` edits via `EscalationStepUpdate` body; uses a `notify_channels_set` sentinel to distinguish "omit" from "set to null"), `POST /paging/escalation-chains/{id}/reorder-steps` body `{step_ids: [uuid]}` (drag-reorder; validates the id set is an exact permutation of the chain's existing steps and rejects with HTTP 400 otherwise), `GET /paging/escalation-chains/{id}/services` returns `ChainWhereUsedResponse` enriched with service + team names per row so the UI doesn't need to round-trip per service. New repo methods: `EscalationStepRepo.update_fields`, `EscalationStepRepo.reorder` (two-pass write that parks targeted rows in negative indices first to dodge the `(chain_id, step_index)` unique-index collision before assigning final indices), `ServiceEscalationChainRepo.list_for_chain`. Frontend `StepsEditor` upgraded: each step row is now HTML5-draggable with `onDragStart`/`onDragOver`/`onDrop`/`onDragEnd`; the active drag target gets an accent-bg highlight; the dragged row dims to 60% opacity; each row's timeout is now an inline numeric input that PATCHes on blur or Enter (clamped to 10-86400s); new "Where this chain is used" section renders attached services as pills with the team name appended. New `api.patch` helper alongside the existing get/post/put/del. Four new backend tests in `tests/test_escalation.py::TestEscalationAPI` (inline-patch happy + 404, reorder reindexes correctly, reorder rejects partial id set with 400, where-used returns 2 enriched rows). Verification: `cd frontend && npm run build` → clean; full suite **1287 passed, 2 skipped** (+4 vs Session 122; zero regressions).
- **Sprint 48: DataTable primitive + Service directory table** (Session 122). New `frontend/components/ui/DataTable.tsx` (~430 LOC) is the reusable table chrome that backs every later table sprint. Generic over the row type. Features: column sort (asc/desc/none cycle on header click with `ArrowUp/ArrowDown` indicators and a faint `ArrowUpDown` placeholder for unsorted-sortable columns), per-column multi-select filter chips (active = filled accent; inactive = ghost), top-level date-range picker bound to one column via `dateRangeColumn` config (from + to `datetime-local` inputs + 7-day and 30-day shortcut buttons), column show/hide via a "Columns" dropdown menu, client-side pagination with a page-size selector (10/25/50/100), and optional `storageKey` that persists hidden-columns and page-size to `localStorage`. Optional toolbar slot (`toolbarRight`) for page-level actions like "New …". Optional row-action slot for per-row buttons. The Paging Services tab is the first consumer: converted from a vertical card list into a real sortable/filterable table with columns **Service** · **Team** · **On call now** · **Open** · **Last incident** · **Status**. On-call now resolves client-side via `resolveOnCall` per team's first roster; per-service open-incident count + last-incident timestamp aggregate from `listIncidents`. "New service" moved into the table toolbar. Backend: `IncidentResponse` schema gained `service_id: Optional[uuid.UUID]` (already on the DB model, just unsurfaced) so the per-service incident stats actually work; frontend type updated to match. Pure frontend + additive schema change; no logic changes. Verification: `cd frontend && npm run build` → clean; full suite **1283 passed, 2 skipped** (zero regressions).
- **Sprint 47: Calendar-driven on-call schedules** (Session 121). Every roster on `/dashboard/paging` → Rosters now opens a 14-day calendar view through a new "Calendar" action. New backend `GET /paging/rosters/{id}/on-call/range?from=ISO&to=ISO&step_hours=24` resolves who is on call across a window in one bulk request; capped at 200 sample points and rejects inverted ranges (HTTP 400). The endpoint normalizes override timestamps to UTC-aware before passing them through `OnCallContext` so SQLite (which drops tzinfo on persisted aware datetimes) compares cleanly against the always-aware query cursor. New `<RosterCalendarModal>` component (`frontend/components/RosterCalendarModal.tsx`, ~360 LOC) renders a 7-column grid; each day is colored by a deterministic 10-color hash of the resolved user id so the same engineer always reads as the same color, and override days carry a "✦ override" badge. Click any day → admin/operator gets `<OverrideCreateModal>` with the day prefilled and a roster-member picker; the create submits via the existing `POST /paging/rosters/{id}/overrides`. Active overrides listed below the grid with admin/operator delete. API client extended with `resolveOnCallRange`; types extended with `OnCallRangeItem` + `OnCallRangeResponse`. 3 new backend tests in `tests/test_paging.py::TestPagingAPI` (range happy path with override carve-out, oversize-range 400, inverted-range 400). True drag-reorder of the base rotation is intentionally deferred: click-to-create-override delivers the operational value with a much smaller surface. Verification: `cd frontend && npm run build` → clean; `uv run python -m pytest -q` → **1283 passed, 2 skipped** (+3 vs Session 120; zero regressions).
- **Sprint 46, IA reset: sidebar groupings + standing work cycle** (Session 120). First sprint in the IA/UX polish series (46-50) that now gates the v1.0.0 tag alongside Sprint 45. `frontend/components/Sidebar.tsx` reorganized from a flat list of 10 entries into four collapsible groups: **Respond** (Incidents, Approvals), **Configure** (Paging, Skills, Memories), **Observe** (Environment Scans, Reliability, Activity), **Admin** (Organizations, Config). Per-group collapse state persists to `localStorage` under `opsmender:sidebar-groups-collapsed`. When the entire sidebar is collapsed to icon-only the group headers drop and items render as a flat icon list: keeps the icon-only mode usable. New shared `renderNavLink` helper backs both render paths so styling stays consistent. The Organizations entry now uses the `Building2` lucide icon so it doesn't visually collide with Approvals (`CheckSquare`). `docs/PROMPT_CONTEXT.md` gains a new **Standing Work Cycle** section locking in the "once user says start/continue/go, do changes → full suite tests → docs sweep → commit + push without re-asking" loop so every future session follows it. `docs/TASKS.md` adds new entries for Sprints 46-50 (calendar schedules · service directory table · escalation chain editor · incidents bulk actions). Verification: `cd frontend && npm run build` → clean; full suite still **1280 passed, 2 skipped**.
- **Sprint 45 Step 8: end-to-end memory loop tests** (Session 119). New `tests/test_e2e_memory_loop.py` covers the cross-component integration the unit tests left out. Three E2E tests that drive real `build_graph` invocations with `memory_factory` + `org_id` + `service_id` + a deterministic `_SequenceLLM` and assert the loop closes: (a) `test_remember_then_recall_across_sessions`: Session 1 produces a memory via `remember`; Session 2 on a similar incident surfaces it via `recall`, the memory block appears in the actual `observe` prompt seen by the LLM, the recall-log row is recorded, and a malformed `remember` response on Session 2 correctly skips writing without corrupting state; (b) `test_failed_workflow_does_not_write_memory`: trivial summaries trigger the `should_remember` skip path through the graph, no memory row is written, and the `remember` LLM response stays unconsumed (verified by call count); (c) `test_operator_authored_memory_surfaces_via_recall`: an operator-authored memory (via repo, mirroring the Step 6 API path) surfaces via `recall` identically to agent-authored ones and a distinct new memory is also written. Sprint 45 now Steps 1-9 done; only Step 10 (CHANGELOG sweep + Sprint 44 tag unblock) remains. Verification: focused → 3 passed; full suite → **1280 passed, 2 skipped** (+3 vs Session 118; zero regressions).
- **Sprint 45 Step 7: operator UI for AI incident memory** (Session 118). New `/dashboard/memories` page at `frontend/app/dashboard/memories/page.tsx`: list rendered as cards, server-side `service_id` filter via `FilterChips` ("All" / "Global" / each service), client-side search across title/summary/tags, admin-only `include_hidden` checkbox, create + edit modals through a shared `MemoryEditor`, admin-only hide + delete buttons, inline thumbs-up/down counters on every memory (operator + admin), tags rendered as default badges, hidden rows muted with a "Hidden" badge. Sidebar entry "Memories" added between Skills and Activity using the lucide `Brain` icon (`frontend/components/Sidebar.tsx`). New `frontend/components/SessionMemoriesPanel.tsx`: collapsible "Memories used" section mounted on `/dashboard/sessions/detail`; lazy-fetches `GET /sessions/{id}/memories-used` only when expanded; renders each surfaced memory with surfaced-at timestamp + relevance score + inline thumbs-up/down that updates the local counter optimistically. API client functions added to `frontend/lib/api.ts` (`listMemories`, `getMemory`, `createMemory`, `updateMemory`, `deleteMemory`, `recordMemoryFeedback`, `setMemoryHidden`, `getSessionMemoriesUsed`); type definitions in `frontend/lib/types.ts` (`IncidentMemoryResponse`, `IncidentMemoryListResponse`, `IncidentMemoryCreate`, `IncidentMemoryUpdate`, `SessionMemoriesUsedItem`, `SessionMemoriesUsedResponse`). Pure frontend; no backend changes. Verification: `cd frontend && npm run build` → clean; full suite still **1277 passed, 2 skipped**.
- **Sprint 45 Step 6: AI incident memory REST API** (Session 117). New `backend/api/routes/memories.py` ships the full operator-curation surface. `GET /memories` lists for the active org with `service_id` + `include_hidden` filters; `GET /memories/{id}` fetches a single memory; `POST /memories` lets an operator (admin or operator role) author a memory by hand (tags get lower-cased + trimmed; `service_id` validated against the active org); `PUT /memories/{id}` edits (admin or operator, with a `service_id_set` sentinel that lets the caller explicitly null the service binding vs leave it untouched); `DELETE /memories/{id}` is admin-only and returns 204; `POST /memories/{id}/feedback` records thumbs up/down (`{helpful: bool}`, admin or operator) and atomically increments the right counter; `POST /memories/{id}/hide` is admin-only and toggles `is_hidden` without deleting. New `GET /sessions/{id}/memories-used` enforces the org boundary on the session itself, then returns the per-session recall trail with surfaced memories + scores; memories deleted after recall are skipped rather than leaking stale rows. Schemas added under `backend/api/schemas.py` (`IncidentMemoryResponse`, `IncidentMemoryListResponse`, `IncidentMemoryCreate`, `IncidentMemoryUpdate`, `IncidentMemoryFeedbackRequest`, `IncidentMemoryHideRequest`, `SessionMemoriesUsedItem`, `SessionMemoriesUsedResponse`); routers mounted in `backend/api/app.py`. 11 new tests in `tests/test_api.py::TestIncidentMemoryAPI`. Verification: focused class → 11 passed; full suite still green.
- **Sprint 45 Step 9: operator memory guide + README polish** (Session 116). New `docs/wiki/memory-guide.md` covers the 30-second model, what a memory row looks like, the writeback gate (which session outcomes earn memory), trust boundaries (per-org isolated, advisory only, no direct agent writes, failed sessions don't earn memory, bounded growth, operator-curated), auto-compaction mechanics, the self-improvement loop preview, the v2-deferred surface (service playbooks, operator-preference memory, pgvector, cross-org sharing, explicitly out of v1), and a complete "Where memory lives in the codebase" index. New entry in `docs/wiki/README.md` operator section. `README.md` gains a new "AI incident memory" bullet under "Why OpsMender" and a new "AI incident memory: *carrying lessons forward*" subsection under "How OpsMender thinks" with the harness framing, the recall → remember → compact loop description, and the six trust guarantees. Audit-log bullet updated to note that memory recall + writeback are audited. `docs/TASKS.md` Sprint 45 checklist Steps 1-5 marked complete with attributions; `docs/CURRENT_STATE.md` What's In Progress reflects that the agent-side loop is shipped and only the operator-visible surface (Steps 6-7) remains. Pure docs.
- **Sprint 45 Steps 4 + 5: `remember` LangGraph node + auto-compaction** (Session 115). New `backend/memory/writeback.py` carries the post-session writeback path. `should_remember(state)` gates the LLM call on workflow status + tool-call errors + non-trivial summary/diagnosis; failed, timed-out, and rolled-back sessions never produce memories. `MemoryDraft.from_json()` parses the LLM's strict JSON response with code-fence stripping, tag normalisation (lowercase + dedupe + 5-tag cap), and length capping (title ≤ 200 chars, summary ≤ 4000 chars). `remember_for_session(factory, *, llm, org_id, service_id, source_incident_id, state)` runs the gate, calls the LLM once, persists via `IncidentMemoryRepo.create`, and (on success) triggers one bounded auto-compaction pass. `maybe_compact(factory, *, llm, org_id, service_id)` runs only when per-service memory count exceeds 50: layer 1 deletes exact-title duplicates (newer survives, no LLM call); layer 2 asks the LLM for up to 5 `{action: "delete", id, reason}` operations and applies the valid ones transactionally. Compaction is bounded (one pass per `remember` call, MAX_COMPACTION_OPS=5, never recursive), always audit-logged, and best-effort (failures swallowed). New `_build_remember` closure + stub `remember` node in `backend/agent/nodes.py`; `remember` added to `DEFAULT_WORKFLOW_NODE_ORDER` at the end, after `summarize`; `build_graph` accepts `source_incident_id` and registers the closure when memory is enabled. `IncidentState` gains `memorized_id: str`. Session runner passes `incident.id` into `source_incident_id`. 25 new tests in `tests/test_memory_writeback.py` cover `MemoryDraft.from_json` happy + edge cases (6), `should_remember` gate (6), `remember_for_session` (4), the LangGraph node closure (3), and auto-compaction (4, under-threshold no-op, exact-title dedup keeps newer, LLM compaction applies + ignores junk, op cap enforced) + 2 workflow-order tests. Verification: focused tests → **60 passed**.
- **Sprint 45 Steps 2 + 3: retrieval module + `recall` LangGraph node** (Session 114). New `backend/memory/retrieval.py` wraps `IncidentMemoryRepo.find_relevant` with the side effects a workflow node needs: writes a row to `incident_memory_recall_log` per surfaced memory, stamps `last_used_at`, and returns a markdown context block + the surfaced memory ids. Public surface: `MemoryRetrievalResult` dataclass, `derive_query()` + `derive_tags()` helpers (strip stop-words + punctuation; lift severity), `format_memories_as_markdown()` (truncates at 1200 chars per memory to keep the prompt bounded), and `recall_for_session(factory, *, org_id, session_id, service_id, incident, limit=5)`. Failures are swallowed: memory must never break a session. New `recall` node in `backend/agent/nodes.py` (stub + `_build_recall(memory_factory, *, org_id, service_id)` closure factory). Node is inserted at position 0 of `DEFAULT_WORKFLOW_NODE_ORDER`; existing workflow profiles saved before Sprint 45 keep working because `recall` is optional, not required. `IncidentState` gains `memory_context: str` + `recalled_memory_ids: list[str]`. `observe` node prepends `memory_context` to its prompt when present so prior lessons inform the first pass. `backend/api/session_runner.py` threads `memory_factory`, `org_id`, and `service_id` into `build_graph` so live REST sessions get memory automatically. 19 new tests in `tests/test_memory_retrieval.py` cover query/tag derivation, markdown formatting, recall happy + empty + failure paths, the closure node, and that the default node order starts with `recall` (while still allowing legacy orders without it). Verification: focused tests → **34 passed**.
- **Sprint 45 Step 1: AI incident memory schema + repo** (Session 113). New `incident_memories` table (org-scoped, `service_id`/`source_incident_id` FKs with safe ON-DELETE behavior, `title`/`summary_md`/`tags` content, `helpful_count`/`unhelpful_count` feedback counters, `is_hidden` soft-flag, `last_used_at` recall stamp) + `incident_memory_recall_log` table (one row per memory surfacing event, per session). Alembic migration `g7h8i9j0k1l2_add_incident_memories.py` (down-revision `f6b7c8d9e0f1`). `IncidentMemoryRepo` covers create / get_by_id / list_for_org / count_for_service / find_relevant / record_feedback / set_hidden / update / delete / touch_last_used; `IncidentMemoryRecallLogRepo` covers record / list_for_session. Retrieval scoring is pure SQL: `2.0 * service_match + tag_overlap + 0.5 * keyword_match + helpful_ratio_boost`. 15 new repo tests covering org isolation (cross-org reads, writes, feedback, delete all blocked), retrieval scoring (service rank, tag overlap, helpful-ratio tiebreaker, hidden memories never surface), and recall logging. Verification: `uv run python -m pytest tests/test_incident_memory_repo.py -q` → 15 passed. Full suite still green. Memory locked decisions live in D-025 (`docs/REFERENCE.md`).
- **Cross-page polish: shared `<PageHeader>`, `<FilterChips>`, and a redesigned paging-flow diagram** (Session 112). New `frontend/components/ui/PageHeader.tsx` standardizes title sizing, subtitle tone, optional left icon badge, and right-aligned action slot; rolled across Incidents, Paging, Skills, Environment Scans, Activity, and Approvals so the dashboard reads as one product instead of six bespoke headers. New `frontend/components/ui/FilterChips.tsx` provides a typed pill-row primitive sharing the active-accent / ghost styling already used on the Paging tabs; converted the Incidents Status / Severity / Source `<Select>` dropdowns to chip rows and replaced the Approvals status `<Select>` with chips. The "How paging works" modal's dense 8-node SVG was replaced with a 3-stage horizontal flow (Triage → Route → Page) carrying numbered tone-coloured badges, larger type, and a four-card invariants strip: mirrors the modal's opening sentence instead of fighting it. Pure frontend; no API, routing, or backend behavior change. Verification: `cd frontend && npm run build` clean; full suite **1206 passed, 2 skipped**.
- **Paging page visual refresh** (Session 111). `/dashboard/paging` now uses icon + label pill tabs in place of the previous cramped 7-card row. Active tab is filled with the accent color; inactive tabs are ghost-styled with hover affordance. Each tab carries a dedicated lucide icon (Users, Server, Repeat, ListOrdered, GitBranch, Wrench, Bell), and the selected section's description has moved into a clearer subhead in the body so descriptions no longer word-wrap across narrow tab cards. Header copy tightened. No behavior or routing change. Verification: `cd frontend && npm run build` clean; full suite still green.

### Fixed

### Removed

## [1.0.0] - 2026-05-23

First public release. MIT-licensed. All work from Sprints 1-43 ships in this tag.

### Added
- **Sprint 43 P1 #8: debounced server-side incidents search** (Session 109). `GET /incidents` now accepts `q=...`, and incident listing applies case-insensitive title/description matching in SQL so operators can search large incident sets without pulling everything into browser-only filtering. `/dashboard/incidents` now debounces the search box by 300 ms, sends `status` + `q` together to the API, keeps severity/source as local refinements, updates the placeholder to `Search title or description…`, and shows a small `Searching…` hint while the debounced request catches up. Added API coverage for case-insensitive query matching and composition with the existing status filter. Verification: `npm run build` clean; full suite **1206 passed, 2 skipped**.
- **Sprint 43 P1 #7: one-click synthetic test incidents** (Session 108). `/dashboard/incidents` now has a **Fire Test Incident** button that opens a small modal with a pre-filled high-severity synthetic payload, optional service binding, and `source: "opsmender-test"`. Submitting the modal uses the normal incident-creation API, immediately starts a session, and shows a success toast with an `Open session` deep-link. The manual incident API now accepts optional `service_id`, `external_id`, and `external_source`, with server-side service validation. Incident/session detail views recognize `opsmender-test` and render the resulting path as a clearly marked `TEST · synthetic alert` session. Verification: `npm run build` clean; full suite **1204 passed, 2 skipped**.
- **Sprint 43 P1 #6: live connection status indicators on Config** (Session 107). `mcp_servers` now persists `last_successful_call_at` plus the latest `last_error`, backed by Alembic migration `f6b7c8d9e0f1_add_mcp_server_connection_status.py`. Runtime MCP connections in `backend/mcp/pool.py` stamp those fields automatically, and the existing `POST /mcp-servers/{id}/test` path updates them too. New `GET /mcp-servers/status` returns per-server runtime health (`healthy` / `stale` / `error`), which the Config page polls every 30 seconds. New shared `frontend/components/ui/StatusDot.tsx` renders the green/amber/red dots inline on the Models and MCP sections, with hover text showing the exact last-success timestamp and latest error for red states. Verification: `npm run build` clean; full suite **1202 passed, 2 skipped**.
- **Sprint 43 P1 #5: MCP server templates in the Add Server modal** (Session 106). The Config page's MCP server modal now offers six curated templates above the manual form: Kubernetes (`@anthropic/mcp-server-k8s`), Postgres (`@modelcontextprotocol/server-postgres`), GitHub Copilot MCP, generic HTTP + OAuth, generic HTTP + bearer token, and a custom stdio starter. Selecting a template pre-fills the existing manual form, links out to the relevant docs, and OAuth-shaped templates switch the primary action to **Create & Connect** so the newly created server can drop directly into the Sprint 42 OAuth flow. Pure frontend/docs change; `npm run build` clean and full suite still **1198 passed, 2 skipped**.
- **Sprint 43 P0 #2: contextual empty states across the dashboard** (Session 105). `frontend/components/ui/EmptyState.tsx` now supports an optional `learnMoreHref` + `learnMoreLabel` deep-link rendered under the primary action. Reliability's remaining hand-rolled empty states were converted to the shared component, and the dashboard's operator-facing list surfaces now point to the right wiki page when empty: incidents + approvals + activity + reliability → Operator Guide, skills → Skills Guide, paging tabs → Paging Guide, and the Environment Scans page links back to the operator docs. Pure frontend/docs change; `npm run build` clean and full backend suite remains green.
- **Sprint 43 P0 #1: first-run setup checklist** (Session 104). New `GET /config/setup-checklist` endpoint returns five booleans (`model_configured`, `mcp_server_added`, `skill_defined`, `ingest_token_created`, `paging_service_added`) plus a derived `all_complete`. New `<SetupChecklist>` component (`frontend/components/SetupChecklist.tsx`) renders on `/dashboard/incidents`, deep-links each row to the right Config section, hides itself when every step is checked, and supports operator dismissal via `localStorage["opsmender:setup-checklist-dismissed"]`. The endpoint is readable by `admin` / `operator` / `viewer` so viewers can see what's still pending. 4 new tests in `tests/test_api.py::TestSetupChecklist`. Full suite: **1198 passed, 2 skipped** (+4 vs Session 103's 1194). `npm run build` clean.
- **Sprint 43 P0 #3: `opsmender doctor` command** (Session 103). New CLI subcommand runs every production-readiness check in `backend/doctor.py` and prints a one-line glyph + name + detail per result, exiting non-zero when any check fails. Checks (in order): JWT secret strength (refuses placeholders in prod, warns on short secrets), frontend static mount discoverability, audit log writeability, ingest auto-start config sanity, DB reachability via `SELECT 1`, MCP server connectivity via a transient `connect()`+`list_tools()` probe against every active server in the pool, and a paging-chain age check that warns when any `IncidentChainState` row has been `running` for more than 24h. Pure functions in `backend.doctor`; the CLI just prints. ASCII-safe glyphs (`[ok]` / `[!!]` / `[XX]`) so Windows cp1252 consoles render cleanly. 21 new tests in `tests/test_doctor.py`. Full suite: **1194 passed, 2 skipped** (+21 vs Session 102's 1173).
- **Sprint 43 P0 #4: default-secret startup guard** (Session 102). New `check_production_safety()` in `backend/config_loader.py` raises `InsecureProductionConfigError` when the API is starting outside of development mode and `OPSMENDER_JWT_SECRET` is still one of the known placeholders (`change-me-in-production` from `.env.example` or `dev-secret-change-in-production` from the `AuthConfig` dataclass default). Activation rule: `OPSMENDER_DEPLOYMENT_MODE` unset OR not equal to `development` (case-insensitive). `scripts/dev_server.py` calls `os.environ.setdefault("OPSMENDER_DEPLOYMENT_MODE", "development")` so the local dev server keeps working unchanged. `create_app()` in `backend/api/app.py` runs the check immediately after loading config: `uvicorn backend.api.app:create_app --factory` now refuses to start with the placeholder secret. 8 new tests in `tests/test_production_safety_guard.py`. Full suite: **1173 passed, 2 skipped** (+8 vs Session 101's 1165).
- **Sprint 42 closes: Steps 10 + 11 audit pass** (Session 101). Step 10 ("sweep tests") and Step 11 ("docs sweep") were both absorbed step-by-step as Sprint 42 progressed; the audit confirms the original targets are met. **108 MCP-OAuth-stack tests** across `tests/test_mcp_oauth_client.py` (30), `tests/test_mcp_oauth_tokens.py` (12), `tests/test_mcp_client_oauth.py` (13), `tests/test_mcp_json.py` (29), `tests/test_cli_mcp.py` (6), `tests/test_mcp_importers.py` (18): every category from the original Step 10 list is covered. `docs/REFERENCE.md` D-024 (Session 096), the README "Configuration" section's `mcp.json` block (Sessions 098-099), `docs/wiki/skills-guide.md` (Session 096), and the per-step CHANGELOG entries (Sessions 094-101) all carry the changes. **Sprint 42 is now complete**: all 11 steps in across Sessions 092-101.
- **Sprint 42 Step 9: MCP Config page status pill matrix** (Session 101). The Config page now shows the full four-state pill matrix per HTTP/SSE MCP server: green "OAuth Connected" when a fresh refresh token is on file, amber "Reconnect needed" when refresh failed, a neutral "Bearer" pill for servers using a static bearer token only, and an amber "Not authorized" pill for HTTP servers with neither OAuth nor a bearer token. The green-vs-amber and Connect-vs-Reconnect button states already shipped in Step 5 (Session 097b); Step 9 closes the matrix by surfacing the remaining two states so operators can see at a glance which HTTP servers will actually authenticate. Pure frontend; no schema or API changes. `npm run build` clean.
- **Sprint 42 Step 8: Claude Code + Codex MCP-server importers** (Session 100). New `backend/mcp/import_from_claude.py` and `backend/mcp/import_from_codex.py` produce a normalized `ImportableServer` dataclass from existing tool configs so an OpsMender operator with a Claude Code or Codex install gets one-click MCP setup. Claude importer handles both shapes: project-scope `./.mcp.json` (`{"mcpServers": {...}}`) and user-scope `~/.claude.json` (`{"projects": {"<path>": {"mcpServers": {...}}}}`); `streamable-http` is normalized to `http`; `Authorization: Bearer X` headers are lifted into the `token` field. Codex importer parses TOML `[mcp_servers.<name>]` tables, captures inline `[mcp_servers.<name>.env]` values, surfaces `bearer_token_env_var` via the `OPSMENDER_BEARER_TOKEN_ENV_VAR` env-var hint (never inlines the actual secret), folds `http_headers` into `env_vars`, and drops entries explicitly disabled via `enabled = false`. Both modules are pure parsing: no DB writes, no env reads. 18 new tests in `tests/test_mcp_importers.py`. Frontend exposure (the first-run setup checklist) lands in Sprint 43; the `opsmender mcp import` CLI flow is also Sprint 43 work since it depends on the same operator-facing surface. Full suite: **1165 passed, 2 skipped** (+18 vs Session 099's 1147).
- **Sprint 42 Step 7: `opsmender mcp export` / `opsmender mcp reload` CLI** (Session 099). New `opsmender mcp` subcommand exposes the file mirror to operators outside the running web service. `opsmender mcp export [--path P] [--org-id UUID]` writes the current DB state for an org to `mcp.json`. `opsmender mcp reload [--path P] [--org-id UUID] [--apply] [--prune]` reads the file, computes a create/update/db-only/delete plan, and either prints it (dry-run, default) or commits it (`--apply`); `--prune` additionally deletes DB servers that aren't in the file. Org selection falls through `--org-id` → `OPSMENDER_MCP_JSON_ORG_ID` env → the only org when exactly one exists; ambiguous multi-org calls exit 2 with a list of known orgs. CLI invocations bypass the `OPSMENDER_MCP_JSON_SYNC` opt-in (the operator just typed the command, consent enough). `MCPJSONSyncer.reconcile_on_startup` gained `prune: bool` and `dry_run: bool` parameters used by the new CLI; `ReconcileResult.deleted` tracks pruned names. 8 new tests (`tests/test_mcp_json.py::TestReconcilePrune` + `TestReconcileDryRun` + `tests/test_cli_mcp.py` covering arg parsing, export round-trip, dry-run vs apply, bad-uuid exit code). Full suite: **1147 passed, 2 skipped** (+8 vs Session 098's 1139). **Sprint 42 Steps 8-11 remain** (Claude/Codex importers · frontend modal updates · sweep test pass · final docs sweep).
- **Sprint 42 Step 6: `mcp.json` file mirror** (Session 098). New `backend/mcp/mcp_json.py` provides two-way sync between the org's `mcp_servers` rows and a Claude-Code-compatible JSON file (default `~/.opsmender/mcp.json`, overridable via `OPSMENDER_MCP_CONFIG_PATH`). The file shape is byte-for-byte compatible with Claude Code's project-scope `.mcp.json`, same `{ "mcpServers": { "<name>": { "type": "stdio"|"http"|"sse", "command"/"args"/"env" or "url"/"headers", "opsmender": { "is_active": ... } } } }`, so a file checked into a repo works in both tools. OAuth tokens are NEVER written to disk (they live encrypted in `mcp_server_oauth_tokens`); the static bearer `token` column is also omitted from exports and preserved across file→DB reconciles when the file omits it. Sync is opt-in via `OPSMENDER_MCP_JSON_SYNC=true` (conservative default for multi-tenant deployments) with an optional `OPSMENDER_MCP_JSON_ORG_ID` pin. The MCP server CRUD routes now call `MCPJSONSyncer.export_org` after every commit so the file stays in lock-step with UI mutations (DB→file). The app lifespan runs `reconcile_on_startup` for every known org on boot so file edits made while the service was down are applied (file→DB, additive, DB-only servers are reported but never deleted; destructive sync is reserved for the upcoming `opsmender mcp reload --prune` CLI in Step 7). 36 new tests in `tests/test_mcp_json.py` cover env-var config resolution, serialization in both directions, file IO + malformed-JSON rejection, syncer export (including pinned-org gating), and reconcile semantics (create-from-file, update-with-file-wins, DB-only preservation, token preservation when file omits, missing-file no-op, malformed-file error capture). Full suite: **1139 passed, 2 skipped** (+36 vs Session 097b's 1103); `npm run build` → clean. **Step 7 (`opsmender mcp reload` / `opsmender mcp export` CLI) is next.**
- **Sprint 42 Step 5: MCP client OAuth token refresh + reconnect UX** (Session 097b). Alembic migration `f1a2b3c4d5e6` adds `client_id` + `client_secret_encrypted` to `mcp_server_oauth_tokens` so the refresh path can reconstruct `ClientRegistration` without re-running DCR. `resolve_oauth_access_token()` in `backend/mcp/client.py` checks expiry (T-300 s margin), refreshes via `refresh_access_token`, rotates via `MCPServerOAuthTokenRepo.rotate`, deletes stale rows on `invalid_grant`, and raises `MCPAuthorizationRequiredError` on all unrecoverable paths. `MCPServerPool._resolve_server_config_with_oauth` injects a fresh bearer token before every MCP connection: the error propagates so the session stream / WebSocket can surface a Reconnect prompt. Callback route updated to persist `client_id`/`client_secret`. `MCPServerResponse.oauth_status` field added (`"connected"` / `"reconnect_needed"` / `null`) via a single `map_by_server_id` bulk query; Config page shows a green/amber status pill and a context-aware Connect/Reconnect button. 13 new tests in `tests/test_mcp_client_oauth.py`. Full suite: **1103 passed, 2 skipped** (+16). `npm run build` → clean.
- **Reliability HTTP checker expected-status matching** (Session 097). The existing non-AI SLA poller now supports healthy HTTP responses beyond a single `expected_status` integer: `expected_statuses` can be a list or comma-separated string with exact codes (`200`, `404`), status classes (`2xx`), and ranges (`200-299`, `500-599`). API create/update validates malformed status config, the Reliability target modal accepts status lists/ranges, and `.env.example` documents `OPSMENDER_SLA_POLLER_ENABLED` / `OPSMENDER_SLA_POLL_INTERVAL_DEFAULT`. Focused verification: `uv run python -m pytest tests/test_sla_poller.py tests/test_sla_api.py -q` → **31 passed**; `npm run build` → clean.
- **Sprint 42 Step 4: MCP OAuth admin routes + Config-page Connect action** (Session 096). New `GET /mcp-servers/oauth/start?id=<server_id>` admin route runs RFC 9728 PRM discovery, RFC 8414/OIDC authorization-server metadata fetch, PKCE S256 generation, Dynamic Client Registration when no per-server pre-registered client id is supplied, signed-state minting, and authorize-URL assembly. New public `GET /mcp-servers/oauth/callback` validates the signed state, enforces RFC 9207 `iss` matching, exchanges the code, persists encrypted tokens via `MCPServerOAuthTokenRepo.upsert`, and redirects to `/dashboard/config?mcp_oauth=ok|error&detail=…`. The Config page now shows a Connect action for URL-based MCP servers and surfaces callback success/failure banners. State JWTs now carry the short-lived client registration id/secret needed for the callback exchange. 4 new API tests cover authorize URL creation, stdio rejection, encrypted token persistence, and issuer-mismatch rejection. Verification: focused MCP API/OAuth/token tests → **53 passed**; full suite `uv run python -m pytest -q` → **1087 passed, 2 skipped**; `npm run build` → clean. `npm run lint` remains blocked by unrelated pre-existing errors in `frontend/app/dashboard/organizations/page.tsx`, `frontend/app/dashboard/paging/page.tsx`, `frontend/components/reliability/SLATargetModal.tsx`, and `frontend/context/branding.tsx`.
- **Sprint 42 Step 3: OAuth 2.1 + PKCE client for HTTP-transport MCP servers** (Session 095). New `backend/mcp/oauth.py` (~580 LOC) implements every binding MUST from the Step 0 spec lock. Key surfaces: `discover_protected_resource_metadata` (RFC 9728 PRM discovery via `WWW-Authenticate` header parsing + path-suffixed-then-root `.well-known/oauth-protected-resource` fallback); `fetch_authz_server_metadata` (RFC 8414 + OIDC Discovery with strict `issuer` matching per §3.3, refuses to proceed with `MCPPKCENotSupportedError` when `code_challenge_methods_supported` lacks `S256` per spec §6.1.4); `register_client_dynamically` (RFC 7591 DCR with clean fallback signal for pre-registered credentials); `generate_pkce_pair` (S256 per RFC 7636, 64-byte verifier yielding 86 URL-safe chars); `build_authorize_url` (every required OAuth 2.1 param plus `resource` per RFC 8707); `verify_redirect_issuer` (RFC 9207 §2.4, raises `MCPIssuerMismatchError` on missing or mismatched `iss`); `exchange_code` + `refresh_access_token` returning a typed `TokenResponse` dataclass; refresh raises `MCPAuthorizationRequiredError` on `invalid_grant` / `expired_token` so the UI can surface a Reconnect button; `sign_state` / `verify_state` for the 10-minute state JWT carrying server_id + recorded issuer + code_verifier + resource + org_id; `canonical_resource_uri` for RFC 8707 §6.2 canonicalization. `http_client_factory` injection point lets tests swap in `httpx.MockTransport`. `SPEC_VERSION = "draft/2026-05-19"` pinned to the Step 0 snapshot. 30 new tests in `tests/test_mcp_oauth_client.py` cover every public surface (PKCE generator · state JWT round-trip / tampering / expiry · WWW-Authenticate parsing · PRM discovery 4 paths · authz metadata 4 paths · DCR success + fallback · authorize URL · RFC 9207 match/mismatch/missing · code exchange success / resource param / invalid_grant · refresh 4 cases · canonical URI 2 cases): zero real network calls. Full suite: **1083 passed, 2 skipped** (+30 vs Session 094's 1053; zero regressions). Step 4 (admin routes + frontend "Connect" button) is next.
- **Sprint 42 Step 2: `mcp_server_oauth_tokens` schema + repo + migration** (Session 094). First code-shipping step of Sprint 42 lands the persistence layer for OAuth 2.1 token bundles obtained from HTTP-transport MCP servers. New `MCPServerOAuthToken` SQLAlchemy model with one row per `(org_id, mcp_server_id)` (UNIQUE on `mcp_server_id`, both FKs CASCADE on delete), encrypted `access_token_encrypted` + nullable `refresh_token_encrypted` columns, plus `token_type` / `scopes` JSON / `expires_at` / `issuer` (for RFC 9207 validation) / `obtained_at` / `last_refreshed_at`. New `MCPServerOAuthTokenRepo` with `upsert` / `rotate` / `get_for_server` / `read_plaintext` / `list_expiring_before` / `delete_for_server`: the repo owns the Fernet encrypt/decrypt boundary via `backend/auth/secrets.py` (same key derivation as SSO/SAML). `rotate` honors OAuth 2.1 §4.3.1: when the AS omits `refresh_token` from a refresh response, the prior token is kept (still valid until the AS chooses to rotate). Alembic migration `e9a1b2c3d4e5_add_mcp_server_oauth_tokens.py` (`down_revision=d8e9f0a1b2c3`) creates the table + the `(org_id, expires_at)` auto-refresh sweep index. 12 new tests in `tests/test_mcp_oauth_tokens.py` cover encryption round-trip (asserts plaintext NEVER appears in the column), upsert replacement, the "no refresh token issued" path, rotation keeping prior refresh when AS omits new one, the auto-refresh sweep filter, and FK cascade (with `PRAGMA foreign_keys = ON` enabled in the fixture so SQLite enforces it). Full suite: **1053 passed, 2 skipped** (+12 vs Session 091's 1041; zero regressions). **Step 3 (the OAuth client module) is next**: PRM discovery + RFC 8707 + RFC 9207 + PKCE S256 + DCR + refresh rotation, ~600-800 LOC.
- **Sprint 42 Step 0: MCP authorization spec-lock pass** (Session 093). Live research against the [MCP authorization draft spec](https://modelcontextprotocol.io/specification/draft/basic/authorization), [Claude Code MCP docs](https://code.claude.com/docs/en/mcp), and [Codex MCP + config-reference docs](https://developers.openai.com/codex/mcp) surfaced **five real corrections** to the original Sprint 42 plan and added five new locked decisions. The corrected Sprint 42 plan is now embedded in `docs/TASKS.md` under a `Step 0 - Spec-lock pass` subsection covering: (a) every binding MUST from the MCP authz spec (RFC 9728 PRM + RFC 8414 authz-server metadata + RFC 8707 Resource Indicators + RFC 9207 issuer validation + PKCE S256 + refresh-token rotation per OAuth 2.1 §4.3.1), (b) verified Claude Code config schema (`~/.claude.json` + `.mcp.json` + per-server `type`/`command`/`args`/`env`/`url`/`headers`), (c) verified Codex config schema (`~/.codex/config.toml` + `[mcp_servers.<name>]` + `bearer_token_env_var` + OAuth knobs), (d) the locked OpsMender `mcp.json` shape: a superset of Claude Code's `.mcp.json` JSON format so import-from-Claude is byte-for-byte and the same file works in both tools, with an optional `opsmender` extension block per server for tier/skill overrides. **OAuth tokens are NOT stored in `mcp.json`**: encrypted DB storage only. Sprint 42 Step 3 (OAuth client module) estimate grew from ~300 LOC to ~600-800 LOC because of the spec MUSTs that were missed in original scoping; other 10 steps unchanged. Step 1 (`mcp_server_oauth_tokens` Alembic migration) is next.
- **`docs/V2_ROADMAP.md` + Sprint 42/43/44 plans captured in TASKS.md** (Session 092). Forward-looking planning artifacts for OpsMender after v1.0.0 tags. `docs/V2_ROADMAP.md` documents the six v2 themes (distributed deployment mode · audit log retention · free-tier compliance posture · UX/onboarding deepening · auditor + connector breadth · SAML hardening) with locked exclusions (no SaaS, no native mobile, no multi-region, no paid certifications, no OpsMender-as-MCP-server) and a sequencing recommendation. `docs/TASKS.md` gains three new sprint sections: **Sprint 42** (MCP OAuth 2.1 + `mcp.json` persistence, 11 steps, Step 0 is an explicit research/spec-lock pass against Claude Code + Codex), **Sprint 43** (v1.0.0 UX refinements, first-run setup checklist + empty states everywhere + `opsmender doctor` + default-secret guard + MCP server templates + connection status indicators + "Fire test incident" button + incidents search), **Sprint 44** (v1.0.0 release-tag cutover, CHANGELOG split + tag push + release workflow verification). Cleaned up the stale "Next Planned Sprints" list (was listing completed Sprints 35-40 as planned). No code changes; pure planning sweep ahead of the v1.0.0 cutover.
- **Sprint 41 step 4: OCI Container Instances Terraform recipe (Sprint 41 closes)** (Session 091). New `deploy/cloud/oci-container-instances/` ships the fourth and final cloud recipe layered on top of `ghcr.io/shipitpirate/opsmender-ai`. Six `.tf` files (`versions.tf`, `variables.tf`, `network.tf`, `main.tf`, `outputs.tf`, `terraform.tfvars.example`) plus a step-by-step README covering prereqs, quick start, verification (`oci container-instances container-instance get`, log-group wiring, `curl /health`), NLB cutover for production scale-out, image rolls, private OCIR pulls, and tear-down. The module provisions an `oci_container_instances_container_instance` (flexible shape, default `CI.Standard.E4.Flex` with 1 OCPU / 8 GB, restart policy `ALWAYS`, HTTP `/health` health check) + an `oci_core_network_security_group` attached to the instance's VNIC (8000 ingress from operator CIDRs, all egress) + an `oci_logging_log_group`. Compartment, VCN, subnet, Vault, Vault secrets, and Postgres are operator-supplied inputs. Secrets resolved at apply time via `data "oci_secrets_secretbundle"` (base64-decoded) and injected as plain environment variables on the container: **secret material lands in Terraform state**; the README warns operators to use an encrypted remote backend (OCI Object Storage with KMS, or Terraform Cloud) and notes Instance Principals + runtime Vault fetch as a future tightening. IP outputs use a `data "oci_core_vnic"` lookup keyed by `vnics[0].vnic_id` since the OCI provider does not expose IPs as resource attributes. NLB fronting is documented in the README but kept out of the baseline. `terraform fmt -recursive` clean; `terraform validate` Success on Terraform 1.15.3 + OCI provider 6.x. **Sprint 41 is now complete**: all four multi-cloud recipes (AWS ECS, Azure Container Apps, GCP Cloud Run, OCI Container Instances) are in. Full Python suite stays at **1041 passed, 2 skipped**, zero regressions.
- **Sprint 41 step 3: GCP Cloud Run service YAML recipe** (Session 090). New `deploy/cloud/gcp-cloud-run/` ships the third cloud-specific recipe layered on top of `ghcr.io/shipitpirate/opsmender-ai`. Files: `service.yaml` (Cloud Run `serving.knative.dev/v1` Service) and `README.md` (API enablement, service account, IAM, secrets, deploy, verification, custom domain, image roll, Artifact Registry mirroring, scaling, tear-down). The manifest runs the standard image on port 8000 with a dedicated service identity, Cloud SQL connector annotation, Secret Manager env refs for `OPSMENDER_DATABASE_URL` / `OPSMENDER_JWT_SECRET` / provider keys, Cloud Run HTTPS ingress, min/max scaling defaults, and `/health` startup/liveness/readiness probes. YAML parse check clean; live `gcloud run services replace` remains operator-driven because `gcloud` and a target project were not available in the local environment. Sprint 41 step 4 (OCI Container Instances) remains.
- **Sprint 41 step 2: Azure Container Apps Bicep recipe** (Session 089). New `deploy/cloud/azure-containerapps/` ships the second cloud-specific recipe layered on top of `ghcr.io/shipitpirate/opsmender-ai`. Three files: `main.bicep` (single-file template, ~230 lines), `main.bicepparam` (example parameters with inline `az keyvault` setup commands), `README.md` (prereqs + quick start + verification + custom-domain cutover + tear-down + architecture diagram). Provisions a Log Analytics workspace + user-assigned managed identity (granted **Key Vault Secrets User** on the operator's vault) + Container Apps managed environment + the Container App itself with external ingress on port 8000, HTTP-concurrency autoscaling (1-3 replicas default), and Liveness + Readiness probes against `/health`. Secrets resolved from Key Vault via the managed identity at replica start; `containerImage` defaults to public GHCR (no ACR pull setup), with optional `acrServer` for private registries. Unlike the ECS recipe, ACA terminates TLS automatically on the default `*.azurecontainerapps.io` FQDN: custom-domain binding is covered as a follow-on `az containerapp hostname bind` recipe in the README. One real Bicep BCP182 caught + fixed inline (`keyVault.properties.vaultUri` → `'https://${keyVaultName}${az.environment().suffixes.keyvaultDns}/'`, which works on public + Gov + China clouds). `bicep build` clean; `bicep lint` clean. Sprint 41 steps 3-4 (GCP Cloud Run, OCI Container Instances) remain.
- **Top-level `.gitignore` extended for Bicep** (Session 089). `deploy/cloud/**/main.json` (compiled ARM artifact) and `deploy/cloud/**/*.bicepparam.local` (operator-edited parameters with secret references) now ignored.
- **Sprint 41 step 1: AWS ECS (Fargate) Terraform recipe** (Session 088). New `deploy/cloud/aws-ecs/` module ships the first cloud-specific deployment recipe layered on top of the canonical `ghcr.io/shipitpirate/opsmender-ai` image. Eight files (`versions.tf`, `variables.tf`, `iam.tf`, `network.tf`, `alb.tf`, `main.tf`, `outputs.tf`, `terraform.tfvars.example`) plus a step-by-step `README.md` walkthrough covering prereqs, `terraform init/plan/apply`, post-deploy verification (`aws ecs wait`, `aws logs tail`, target-group health), DNS cutover, image roll, and tear-down. The module creates an ECS Fargate cluster + task definition + service + Application Load Balancer (HTTPS listener when `acm_certificate_arn` is supplied, HTTP-only otherwise) + target group health-checking `/health` + two minimal security groups + execution + task IAM roles + CloudWatch log group. Secrets (`OPSMENDER_JWT_SECRET`, `OPSMENDER_DATABASE_URL`, one-or-more LLM provider keys) are pulled from Secrets Manager; VPC, subnets, Postgres, Route 53 records, and ACM certs are operator-supplied inputs (never module-managed). Per locked decision **D-023**, the OpsMender framework still ships zero knowledge of which platform it's running on. This is an operator-facing recipe. `terraform fmt` clean; `terraform validate` Success on Terraform 1.15.3 + AWS provider 5.50+. Sprint 41 steps 2-4 (Azure Container Apps, GCP Cloud Run, OCI Container Instances) tracked as follow-on sub-sprints.
- **Top-level `.gitignore` extended for Terraform** (Session 088). `**/.terraform/`, `**/.terraform.lock.hcl`, `**/*.tfstate*`, `**/*.tfplan`, `**/terraform.tfvars`, `**/*.auto.tfvars` are now ignored across the repo; `!**/terraform.tfvars.example` is the explicit allow-back so example files still ship.
- **Helm chart verification + stale image name fix** (Session 087). `helm lint deploy/helm/opsmender` → 1 chart, 0 failures on Helm 4.2.0. `helm template opsmender deploy/helm/opsmender` → 13 Kubernetes manifests rendered cleanly (app Deployment/Service/ServiceAccount/Secret/ConfigMap/PVC + Bitnami Postgres StatefulSet/Services/ServiceAccount/Secret/NetworkPolicies). Helm 4 wart documented in `deploy/helm/opsmender/README.md`: `helm dependency build` no longer auto-extracts the subchart `.tgz`, so the README install recipe now includes an explicit `tar -xzf charts/postgresql-*.tgz` step. Stale image repository name fixed: `deploy/helm/opsmender/values.yaml`, `deploy/helm/opsmender/README.md`, and `.github/workflows/release.yml`'s OCI label all moved from `ai-incident-manager` → `opsmender-ai` (matches what the release workflow actually publishes via `ghcr.io/${GITHUB_REPOSITORY,,}`). README "Supported distribution paths" table is now a five-row table (Docker compose / external Postgres / SQLite dev / standalone binary / Helm).
- **Sprint 41 stub: multi-cloud deployment recipes** (Session 087, planned, post-v1.0.0). Tracked in `docs/TASKS.md` under Next Planned Sprints. Scope per cloud: AWS ECS (Fargate task + service + ALB + Secrets Manager), Azure Container Apps (Bicep + KeyVault + ACR pull identity), GCP Cloud Run (service.yaml + Cloud SQL + Secret Manager), OCI Container Instances (Terraform + Vault + NLB). Each cloud is its own 1-3 day sub-sprint; the full sweep is multi-session. Per D-023 these are operator-facing recipes, not framework code: the OpsMender backend still ships zero knowledge of which platform it's running on. Earmarked `deploy/cloud/` as the directory home.
- **PyInstaller binary build verified end-to-end** (Session 086). `./scripts/build_binary.sh` runs the Next.js static export, installs the PyInstaller build group, and produces `./dist/opsmender` (52 MB on macOS arm64) in ~3 min. Verified: `./dist/opsmender --version` → `1.0.0`; `./dist/opsmender check` → "Config OK"; `OPSMENDER_DATABASE_URL=postgresql+asyncpg://... ./dist/opsmender serve --port 8766` against a fresh Postgres 16 → all 60+ Alembic migrations apply, `/health` → 200, `/auth/register` → 201 Created. The README "Three supported distribution paths" table is now a four-row table: the binary is the fourth path alongside Docker compose, `opsmender serve` + external Postgres, and `scripts/dev_server.py` on SQLite.
- **Postgres port-mapping production note** (Session 086). `docker/docker-compose.yml` now carries an inline comment above the `5432:5432` host port mapping explaining the dev convenience vs production security tradeoff ("comment this out so Postgres is only reachable from inside the compose network"). The README distribution-paths table for the Docker row spells out the same recommendation. No default UX change.

### Verified (no code change)
- **`.env.example` is already free of legacy `AIM_*` env vars** (Session 086). The earlier follow-up was a false positive: `AIM_*` lines lived in my *local* gitignored `.env`, not the example template. Every key in `.env.example` is `OPSMENDER_*` or a standard provider/Postgres/frontend variable.

### Added
- **Distribution verification ahead of v1.0.0** (Session 086). All three documented monolith / Docker paths exercised end-to-end against the live HTTP surface: (1) `docker compose -f docker/docker-compose.yml up -d`: image builds clean (4-stage multi-stage), both containers healthy, all 60+ Alembic migrations apply against fresh Postgres 16, `/health` → 200, `/auth/register` + `/auth/login` + `/auth/me` happy-path returns 200; (2) `OPSMENDER_DATABASE_URL=postgresql+asyncpg://... .venv/bin/opsmender serve`: migrations apply, Uvicorn binds, `/health` → 200; (3) `OPSMENDER_DATABASE_URL=sqlite+aiosqlite:///./opsmender-local.db uv run python scripts/dev_server.py`: schema created via `Base.metadata.create_all`, admin/admin123 + default org seeded, `/health` → 200, login → valid JWT. Confirmed the SQLite + Alembic limitation (first migration references `JSONB`); `opsmender serve` and the PyInstaller binary both require Postgres. README gains a new "Three supported distribution paths" table under Distribution making the split explicit + a warning that `opsmender serve` does not support SQLite. Open follow-ups (not blocking v1.0.0): PyInstaller binary build wasn't exercised this session; `.env.example` still carries legacy `AIM_*` lines alongside the live `OPSMENDER_*` ones; Postgres port `5432:5432` is exposed in compose for dev convenience.

### Removed
- **Stale root `docker-compose.yml`** (Session 086 follow-up). The sibling of the deleted root `Dockerfile`: line 5 declared `dockerfile: Dockerfile`, pointing at the file removed earlier this session, so any `docker compose up` from the repo root would fail with `Dockerfile: not found`. Old "dev sandbox" workflow (mounted the project into a container, dropped into bash) that nothing in the docs referenced. Canonical stack stays at `docker/docker-compose.yml`. Zero downstream impact.
- **Stale root `Dockerfile`** (Session 086). Referenced `test-session.sh` (deleted long ago) and would crash any `docker build .` from the repo root. The canonical production image lives at `docker/Dockerfile`: every README / REFERENCE / TASKS / LOGS reference already points there. Zero downstream impact.

### Added
- **Sprint 40 steps 3-4: Paging Guide wiki page + README rewrite around the incident-response loop** (Session 085). New `docs/wiki/paging-guide.md` is the top-level operator orientation for OpsMender's paging surface: the five-stage incident-response loop diagram, the conceptual model (services / teams / rosters / escalation chains / priority rules / response modes / maintenance windows / notification preferences / incident assignment), a step-by-step setup walkthrough (team → service → roster → chain → priority rule → notification preferences → ingest token → verify), a one-off maintenance-window recipe, a cross-reference table mapping each concept to its UI tab + API surface + dedicated wiki page, a troubleshooting matrix with the six most common operator-side failure modes, and an end-to-end verification recipe pointing at `tests/test_e2e_paging_flow.py` + `tests/test_on_call_perf.py`. Linked from `docs/wiki/README.md` under the Operator Guide section. README's lead reframed around the same five-stage loop (alert → AI → ack → fix → resolve) with a new ASCII diagram between the hero and "How OpsMender thinks"; the surface-by-surface deep dive now opens by tying each surface to its stage in the loop, Ingest is reframed as "stage 1 of the loop", and a new Paging section ("stage 3 of the loop") was inserted between Ingest and Workflows pointing at the new wiki guide. Day-1 onboarding paragraph updated to recommend wiring one paging service + roster + chain right after Ingest. No code changes. Full suite stays at **1041 passed, 2 skipped**.
- **Sprint 40 step 2: `on_call_at` performance benchmark** (Session 085). New `tests/test_on_call_perf.py` ships two micro-benchmarks for the deterministic on-call resolver: (a) 1000 in-memory roster contexts × 50 members × 4 timestamps = 4000 invocations under a 500 ms budget, and (b) per-call average under 1 ms for a 50-member roster. Dev-hardware median **~8 ms total / ~2.1 µs per call**: about 60× under budget. No hot spots: the function is pure, the per-call `sorted(members)` on 50 items is negligible, and `ZoneInfo` is internally memoized by the stdlib. Both tests ship as regression guards so a future refactor that accidentally adds DB I/O (or balloons the timezone math) inside `on_call_at` will trip the bound immediately. No production code changes. Full suite: **1041 passed, 2 skipped** (+2 vs the step 1 run's 1039).
- **Sprint 40 step 1: End-to-end incident-response loop test** (Session 085). New `tests/test_e2e_paging_flow.py::TestIncidentResponseLoop::test_alert_to_page_to_ack_to_takeover_to_resolve` exercises the canonical operator path through the real FastAPI app: an inbound alert hits `/incidents/ingest` with a service-scoped ingest token; the priority rule (`severity: critical → P1 + page`) fires; `select_chain_for_incident` resolves the linked escalation chain; `start_chain` records the page row for the on-call operator; a signed Slack `block_actions` payload (ACTION_ACK) on `/bot/slack/interactions` acks the chain and creates the operator's assignment; an admin's `POST /incidents/{id}/take {force: true}` swaps the assignment over via the web UI; a final ACTION_RESOLVE Slack click cancels the chain and flips `incidents.status` to `resolved`. No engine monkey-patching: the channel factory naturally returns `None` for every channel (no env credentials in tests), so the dispatcher writes the audit-anchor `incident_pages` row and short-circuits delivery, which is exactly the production path on a deployment with no configured channels. Full suite: **1039 passed, 2 skipped** (+4 vs Session 084's 1035).
- **Sprint 39 step 3: Detector-to-audit-schedule migration** (Session 083). New `backend/auditor/detector_migration.py` plans and applies migrations from legacy `detector_rules` into `audit_schedules`. The CLI command `opsmender detectors-migrate` dry-runs by default and `--apply` persists rows, mapping detector name/server/prompt/interval/active state into scheduled `environment-scan` runs with best-effort focus areas. 11 new tests cover prompt extraction, planning, skips, and collisions.
- **Sprint 39 step 2: Scheduled audit runs** (Session 082). New `audit_schedules` table (Alembic `d7e8f9a0b1c2`): org-scoped with `analyzers` / `mcp_server_name` / `focus_areas` / `interval_minutes ≥ 15` / `is_active` / `last_run_at` / `next_run_at` and a `(is_active, next_run_at)` due-index. `AuditScheduleRepo` provides CRUD + `list_due` + `mark_run`. New `backend/auditor/scheduler.py::AuditScheduler` background loop mirrors `EscalationScheduler`: 60-second tick, restart-safe via the watermark column, fans each due schedule through `run_audit` with `mcp_server_name` + `focus_areas` baked into every analyzer's params, then advances the watermark by `interval_minutes`. Wired into the app lifespan next to `EscalationScheduler`. Admin-only `GET/POST/PATCH/DELETE /audits/schedules` endpoints validate every analyzer key against the registry on writes; `interval_minutes` is bounded `[15, 43200]` (15 min to 30 days) by Pydantic. Newly-created schedules get `next_run_at = now()` so the first tick after create fires the run. Cron syntax intentionally deferred: `interval_minutes` keeps the dep surface tight; v1 ships no UI either (admin API only). 5 new tests in `tests/test_audits.py` (`TestAuditScheduleAPI` × 3 + `TestAuditSchedulerTick` × 2). Full suite: **1035 passed, 2 skipped** (+5 vs Session 081's 1030).
- **Sprint 38: Mobile-optimized incident-response path** (Session 081). The OpsMender web UI is now usable on a phone for the most time-sensitive operations. Three surfaces tuned: `/dashboard/incidents/detail` (heading `text-xl sm:text-3xl`, header padding `px-4 py-4 sm:px-6 sm:py-6`, Quick View sidebar drops `min-w-[240px]` below `lg` so it stacks under the title instead of overflowing, "New Session" CTA shortens to "New" below `sm`), the pending-approval card on `/dashboard/sessions/detail` (Approve / Reject move from a right-hand column to a 2-col grid below the JSON action context on phones, each button gets ~50% viewport width for comfortable thumb tapping), and the escalation chain step editor on `/dashboard/paging` (fixed `grid-cols-[120px_1fr_120px_auto]` becomes `grid-cols-1 sm:grid-cols-[…]` so Type / Target / Timeout each take full width on phones). New `docs/wiki/mobile-incident-response.md` operator guide covers the chat → web UI flow, the three optimized surfaces with the exact Tailwind classes shipped, recommended workflow (Slack/Teams DM + quiet hours), a real-device verification checklist for iOS Safari (390px) + Android Chrome (360px), and an honest list of authoring surfaces that still target tablet+. Frontend build clean; full suite **1030 passed, 2 skipped** (zero regressions, Sprint 38 touched no backend code). Native push remains intentionally out of scope: OpsMender relies on Slack and Teams to deliver the deep link.
- **Sprint 37 step 5: Wiki page "Teams as your paging surface"** (Session 080). Closes out Sprint 37 with `docs/wiki/teams-paging-surface.md`. Mirrors `slack-paging-surface.md`: what the adaptive card looks like, button + action-data semantics, full Azure setup walkthrough (App registration → client secret → Graph application permissions + admin consent → Bot Framework registration + messaging endpoint → OpsMender connector fields → env-var checklist → linking Teams users), a verification recipe, and a troubleshooting table covering the six most common Teams-side failures. Linked from `docs/wiki/README.md` under the Operator Guide section. **Sprint 37 is now complete**: Sprint 38 (mobile-optimized session detail + approval flow) is next.
- **Sprint 37 step 4: Teams bot-activity endpoint + Bot Framework JWT verification** (Session 080). Closes the loop on Sprint 37's outbound side. New `POST /bot/teams/activity` (`backend/api/routes/teams_paging.py`) is the inbound counterpart to the adaptive cards Sprint 37 step 3 ships. Pipeline: parse the Activity JSON → match the bot via `activity.recipient.id` (shape `28:{bot_app_id}`) against `bot_connectors.credentials.bot_app_id` → verify the Bot Framework JWT in `Authorization: Bearer …` → resolve the clicker via `BotUserLinkRepo.get_by_platform_user(connector_id, activity.from.aadObjectId)` → route by `value.action` to the same `handle_ack` / `handle_takeover_request` / `cancel_chain` handlers Slack uses. Unknown Teams users get the same friendly "isn't linked" reply as Slack. New `backend/auth/bot_framework.py::verify_bot_framework_token` lazily fetches the JWKS from `https://login.botframework.com/v1/.well-known/openidconfiguration` (24h cache), decodes the token with `python-jose`, and validates `aud` against the bot app id + `iss` against `https://api.botframework.com` + the standard expiry/nbf claims. Same `http_client_factory` injection pattern as the Graph OAuth helper. Route registered in `backend/api/app.py` next to `slack_paging_router`. 9 new tests in `tests/test_teams_paging.py`: tests generate a real RSA keypair, sign JWTs with `jose_jwt.encode`, and serve the matching JWKS through an `httpx.MockTransport` so the verification path runs end-to-end with no real network. Full suite: **1030 passed, 2 skipped** (+9 vs the step 3 run's 1021).
- **Sprint 37 step 3: Adaptive card rendering for Teams page cards** (Session 080). New `backend/paging/teams_cards.py` mirrors the Sprint 36 `slack_cards.py` shape. `build_page_card_adaptive(incident, base_url=...)` returns an `AdaptiveCard` v1.4 with a bold TextBlock header, a FactSet (Priority / Status / Severity / Incident id), an optional subtle description snippet (≤300 chars, first line only), three `Action.Submit` buttons carrying `data.action` ∈ {`opsmender:ack`, `opsmender:take`, `opsmender:resolve`} + `data.incident_id`, and an optional `Action.OpenUrl` deep-link to `/dashboard/incidents/detail?id=…&from=teams` when `base_url` is set (so the Sprint 36 step 7 `?from=` breadcrumb works for Teams too). `wrap_card_as_attachment` produces the Graph attachment shape; `build_graph_chat_message` returns the complete `chats/{id}/messages` payload with the attachment referenced via `<attachment id="…"></attachment>` in the HTML body. `parse_incident_id_from_action` accepts both raw and `{"value": {...}}`-wrapped Submit payloads for the Sprint 37 step 4 inbound endpoint. `TeamsGraphDMChannel.send` now embeds adaptive cards when the dispatcher passes them via `blocks`; the dispatcher builds and embeds the card whenever it fans out to `teams_dm_graph` (`CHANNEL_KEYS` now includes the new key). 13 new tests in `tests/test_teams_cards.py`. Full suite: **1021 passed, 2 skipped** (+13 vs the step 2 run's 1008).
- **Sprint 37 step 2: Outbound Teams DM via Microsoft Graph `chats/{id}/messages`** (Session 080). New `TeamsGraphDMChannel` (channel key `teams_dm_graph`) in `backend/paging/channels.py` runs alongside the legacy MessageCard `TeamsDMChannel` so existing webhook deployments keep working. Constructor takes `tenant_id` / `client_id` / `client_secret`; `send(recipient, subject, body)` acquires a token through `acquire_app_only_token` (cache is shared with the connector test-connection path), posts an HTML body to `https://graph.microsoft.com/v1.0/chats/{recipient}/messages`, and maps Graph error codes / OAuth errors into the standard `DeliveryAttempt(failed, …)` shape. Recipient must be a Teams chat id the OpsMender service principal is a member of. `build_channel_factory` resolves the new key when `OPSMENDER_TEAMS_GRAPH_TENANT_ID`, `OPSMENDER_TEAMS_GRAPH_CLIENT_ID`, and `OPSMENDER_TEAMS_GRAPH_CLIENT_SECRET` are all set; missing any short-circuits to `None`. 6 new tests in `tests/test_teams_graph_channel.py`. Full suite: **1008 passed, 2 skipped** (+6 vs the step 1 run's 1002).
- **Sprint 37 step 1: Microsoft Graph app-only OAuth + Teams bot connector adapter** (Session 080). Kicks off Sprint 37 (Teams chat-surface parity). New `backend/auth/graph_oauth.py` implements the **client-credentials** flow against `https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token` with `scope=https://graph.microsoft.com/.default`. `acquire_app_only_token` caches the result in-process keyed by `(tenant_id, client_id)` and evicts entries 60 seconds before expiry; `force_refresh=True` bypasses the cache; every transport / Azure error is wrapped in `GraphOAuthError` so callers never see raw httpx exceptions. `verify_graph_credentials` then hits `GET /v1.0/organization` so the connector "Test connection" button confirms both the credentials AND the Graph permissions are wired up. New `TeamsAdapter` registers under platform `teams` with a typed form schema (tenant_id / client_id / client_secret required; optional bot_app_id + default_chat_id): outbound delivery via Graph `chats/{id}/messages` lands in step 2 and the inbound activity endpoint in step 4, but the adapter exposes itself in the registry today so admins can paste credentials and verify them via the existing test endpoint. 10 new tests in `tests/test_graph_oauth.py`. Full suite: **1002 passed, 2 skipped** (+10 vs Session 079's 992).
- **Sprint 36 step 9: Wiki page "Slack as your paging surface"** (Session 079). New `docs/wiki/slack-paging-surface.md` is an operator-facing walkthrough of the full Slack paging surface: Block Kit page card and buttons, slash commands with examples, the opt-in per-incident channel mirror, Slack app setup with required scopes, a verification recipe (POST a synthetic incident → click through → confirm via `/status` → `/resolve`), and a troubleshooting table covering the five most common Slack-side failure modes (unlinked Slack accounts, signature mismatches, unknown slash commands, missing channels scope for the mirror, snoozed-but-not-resuming chains). Linked from `docs/wiki/README.md` under the Operator Guide section. **Sprint 36 is now complete**: Sprint 37 (Teams chat-surface parity) is the next sprint.
- **Sprint 36 step 5: Per-incident Slack channel mirror** (Session 079). Operators can opt their org into automatic Slack channel creation for paged incidents. Migration `c6d7e8f9a0b1` adds `organizations.slack_incident_channels_enabled` (default false) and `incidents.slack_channel_id` / `slack_channel_name`. New `backend/paging/slack_channel_mirror.py::mirror_incident_to_slack_channel` builds a Slack-safe channel name (`inc-<first8hex>` via a slug-safe regex), calls `conversations.create`, persists the resulting channel id on the incident, and posts the Block Kit page card via `chat.postMessage`. The helper is idempotent, once `slack_channel_id` is populated subsequent calls short-circuit, and non-fatal: a Slack error (e.g. `name_taken`, `missing_scope`) is logged and the chain still runs. Bot token from `OPSMENDER_SLACK_BOT_TOKEN`. REST `/incidents` and inbound-ingest kickoff sites both invoke the mirror right after `start_chain` when the response mode is `page` / `escalate_immediate`. Admin `PUT /organizations/{id}/notification-settings` now accepts the new flag (and turns both settings into optional partial-update fields). 7 new tests in `tests/test_slack_channel_mirror.py`. Full suite: **992 passed, 2 skipped** (+7 vs the slash-command run's 985).
- **Sprint 36 step 7: Frontend `?from=slack` deep-link breadcrumb** (Session 079). `/dashboard/incidents/detail` reads the `from` query parameter and renders an accent-tinted info banner ("You opened this incident from Slack. Anything you do here syncs back to the chat surface.") above the back link when the value is `slack`, `teams`, or `discord`. The Block Kit page card already emits `?id={id}&from=slack`, so the end-to-end loop is closed: a paged operator clicks "View in OpsMender", lands on the incident detail, and sees a contextual breadcrumb that names the source surface. Build clean.
- **Sprint 36 step 3: Slack slash command endpoint** (Session 079). `POST /bot/slack/commands` lands next to the interactivity endpoint, sharing signature verification and connector resolution. Slack apps point each slash command's Request URL at this route. Supported verbs: `/ack`, `/take`, `/release`, `/resolve`, `/snooze`, `/status`. Pipeline: verify the v0 HMAC against every enabled Slack connector's `signing_secret` (5-min replay window), parse the form-encoded `command` / `text` / `user_id`, reject unknown commands with an ephemeral list of supported verbs, resolve the runner via `BotUserLinkRepo` (unlinked users get the same friendly ephemeral as the buttons), extract an incident UUID from `text`, and, when none is supplied, fall back to the user's most-recently-paged incident with a running/paused/acked chain. Per-verb routing: `/ack` → `handle_ack(via="slash_command")`; `/take` → `handle_takeover_request` with branch-aware reply (`assigned` / `pending` / `noop` / `requires_admin`); `/release` → `IncidentAssignmentRepo.release`; `/resolve` → `cancel_chain` + `update_status('resolved')`; `/snooze <duration>` parses `30m` / `2h` / `1d`, pushes `next_step_due_at` forward, flips the chain to `paused`; `/status` with an id prints chain state, step index, next-due-at, and assignee; without an id, lists the first 10 active chains for the org. 10 new tests in `TestSlackSlashCommandEndpoint`. Full suite: **985 passed, 2 skipped** (+10 vs Session 078's 975).
- **Sprint 36 step 1: Slack page card + interactivity endpoint** (Session 078). First slice of the structured-paging-UX sprint. New `backend/paging/slack_cards.py` builds Block Kit JSON for an actionable page card: priority emoji + status badge + truncated description in the section header, an Acknowledge / Take Over / Resolve action row, and (when `OPSMENDER_PUBLIC_URL` is set) a "View in OpsMender" button that deep-links to `/dashboard/incidents/detail?id={id}&from=slack`. Action ids use a stable `opsmender:{ack,take,resolve,view}` shape; the incident UUID rides in `actions[0].value` and the `block_id` for redundancy. New `backend/api/routes/slack_paging.py` exposes `POST /bot/slack/interactions`: verifies every request with the Slack signing secret stored on the matching `bot_connectors` row (replay window 5 min), parses the form-encoded `payload`, resolves the Slack user via `BotUserLinkRepo.get_by_platform_user`, and routes block_actions to `handle_ack` / `handle_takeover_request` / `cancel_chain` + `IncidentRepo.update_status('resolved')`. Unlinked Slack users get a friendly ephemeral "your Slack account isn't linked" message instead of silent failure. `Channel.send` gained an optional `blocks` kwarg (other channels accept and ignore it); `SlackDMChannel` posts the Block Kit card alongside the fallback `text`, and `dispatch_page` builds the card whenever it fans out to `slack_dm`. 9 new tests in `tests/test_slack_paging.py` (`TestPageCardBuilder` × 4 + `TestSlackInteractionsEndpoint` × 5). Full suite: **975 passed, 2 skipped** (+9 vs Session 077's 966).
- **Sprint 35 engine → dispatcher wiring** (Session 077). The escalation chain engine now auto-invokes `dispatch_page` for every step it fires, so a paged user actually gets a Slack DM / Teams message / Email / SMS without any extra wiring at the call site. New `backend/paging/channel_factory.py` reads global channel credentials from env (`OPSMENDER_SLACK_BOT_TOKEN`, `OPSMENDER_TEAMS_WEBHOOK_URL`, `OPSMENDER_SMTP_HOST` + SMTP family, `OPSMENDER_TWILIO_ACCOUNT_SID` + Twilio family) and returns a `ChannelFactory`; channels with unset credentials yield `None` and the dispatcher records a `skipped` row with reason `channel_unconfigured`. `_fire_step` / `start_chain` / `tick` / `tick_all_due` all accept an optional `channel_factory` (default `None` keeps Sprint 34 record-only behavior for tests). Both incident-creation kickoff sites (REST route + ingest service) and the `EscalationScheduler` background loop now pass `build_channel_factory()` so production paging fans out end-to-end. 5 new tests in `tests/test_escalation.py` cover the wiring: `TestEngineDispatchWiring` (factory present → `recorded` audit anchor **and** `slack_dm`/`sent` rows + a real `MockTransport` chat.postMessage call; factory absent → only the audit anchor) and `TestChannelFactoryBuilder` (unconfigured env → all-`None`, partial Twilio → no SMS, complete Twilio → `SMSChannel`). Full suite: **966 passed, 2 skipped** (+5 vs Session 076's 961).
- **Sprint 35 notification API + frontend** (Session 076). Steps 7-11 close out the operator-facing surface for Sprint 35. New routes: `GET/PUT /users/me/notification-preferences` (auto-creates an empty row on first GET); `GET/PUT /organizations/{id}/notification-settings` (admin-only, `notification_dedup_window_minutes`, 0-1440). The `/maintenance-windows` schema gains `description`, `scope_type`, `scope_id`; `target_ids` defaults to empty so paging-style windows no longer need the SLA-era stub. `/incidents/{id}/paging` now joins through `suppressed_by_maintenance_window_id` and returns a `SuppressedByMaintenanceWindow` block when the incident was suppressed. Frontend adds two new tabs to `/dashboard/paging`: **Maintenance Windows** (Active/Scheduled/Past sub-tabs with counts, From/To range filter, scope-aware create modal for global/service/roster/team) and **My Notifications** (per-channel toggle + destination inputs for Slack DM / Teams DM / Email / SMS, P0-P3 × channel routing matrix that disables until the channel is enabled, quiet-hours panel with start/end, time zone, and `min_priority_to_break`). The incident detail page now fires `getIncidentPaging` alongside `getIncident` and renders an amber "Paging suppressed by maintenance window" banner above the title when the window is set. End-to-end `TestDispatchEndToEnd::test_slack_dm_via_mock_transport` ties `dispatch_page` to a real `SlackDMChannel` via `httpx.MockTransport`. Full suite: **961 passed, 2 skipped** (+14 vs Session 075's 947).
- **Sprint 35 dispatcher + channels** (Session 075). `backend/paging/dispatch.py` ships a single entry point `dispatch_page(...)` that runs the full notification pipeline: maintenance-window suppression (page → suppressed; `escalate_immediate` never downgraded; stamps `incidents.suppressed_by_maintenance_window_id`) → per-user prefs lookup → quiet-hours block with `min_priority_to_break` override → per-channel dedup (within `organizations.notification_dedup_window_minutes`) → channel `send()` → one `incident_pages` row per attempt with `delivery_status` + error reason. `backend/paging/channels.py` ships the four v1 transports: `SlackDMChannel` (chat.postMessage), `TeamsDMChannel` (MessageCard webhook), `EmailChannel` (stdlib smtplib via `asyncio.to_thread`), `SMSChannel` (Twilio Messages API). All HTTP channels accept a `http_client_factory` so tests inject `httpx.MockTransport`; `EmailChannel` accepts a `smtp_factory` for stub SMTP servers. New `IncidentPageRepo.has_recent_delivery` query backs the dedup check. 25 new tests in `tests/test_paging_dispatch.py`. Full suite: **947 passed, 2 skipped**.
- **Sprint 35 schema foundation** (Session 074). Paging notification plumbing now has the persistence layer it needs: `organizations.notification_dedup_window_minutes` (default 10), scoped maintenance windows (`scope_type` / `scope_id` on the existing SLA `maintenance_windows` table), `incidents.suppressed_by_maintenance_window_id`, and new `user_notification_prefs` rows keyed by user + org with channels, priority routing, and quiet-hours JSON. Added repository helpers and tests for scoped window lookup, notification preference upsert, and org dedup settings. Added `tzdata` as a runtime dependency so IANA time zones work consistently on Windows.
- **Platform-agnostic Environment Scans** (post-Sprint-34, Session 073). Major principle clarification + UX simplification: the framework now ships **zero** hard-coded knowledge of any specific runtime platform (Kubernetes, ECS, Cloud Run, Azure Container Apps, OCI Container Instances, Nomad, systemd, …). New locked decision **D-023** in `docs/REFERENCE.md`. Concrete changes:
  - The three-analyzer registry collapsed to one: `kube-score` and `istioctl-analyze` adapters moved to `backend/auditor/example_analyzers.py` (reference only, no auto-register). The default `EnvironmentScanAnalyzer` (renamed from `GenericLLMAnalyzer`, key `environment-scan`) is the only built-in. Operators who want deterministic per-platform output register example adapters explicitly at startup.
  - **SKILL.md gains an optional `focus_areas:` list.** Free-form, platform-neutral phrases ("crashlooping containers", "tasks stuck in PROVISIONING", "high systemd restart counts") that the LLM weights its scan toward. `SkillDefinition.focus_areas` exposed via `SkillResponse.focus_areas`. Comma-separated strings accepted too.
  - **Environment Scans UI redesign.** The analyzer chip selector is gone. After picking an MCP server, the user sees focus-area toggle chips drawn from that server's SKILL.md (or "No focus areas configured. The LLM will pick what to scan." with a pointer to add them). One "Run scan" button.
- **Simplification pass** (post-Sprint-34, Session 072). Six UX gaps addressed before pushing further into the roadmap:
  - **Renamed routes + nav.** `/dashboard/audits` → `/dashboard/scans` (label: **Environment Scans**) and `/dashboard/audit` → `/dashboard/activity` (label: **Activity**) so the AI-action history and the read-only environment scans stop sharing the word "audit". Keyboard shortcut `Alt+L` now opens Activity.
  - **Detectors marked "Legacy"** in the sidebar with a colored pill: Sprint 39 deletes the surface; new users should invest in Environment Scans instead.
  - **MCP server picker on Environment Scans.** Every scan now requires picking an MCP server up front, and that server's name is auto-passed as `mcp_server_name` to every selected analyzer. The earlier failure mode (analyzer returns "Analyzer requires `mcp_server_name` in params") is no longer reachable through the UI. Helper copy makes the read-only / skill enforcement guarantee explicit.
  - **Paging "How it works" diagram.** New info button on the Paging page opens an inline SVG flow showing the full pipeline (inbound alert → priority rules → response mode → service → escalation chain → step targets → roster on-call resolution → ack / takeover / hard timeout). Replaces having to read `docs/paging-model.md` for first-pass understanding.
  - **Per-service ingest tokens.** `ingest_tokens` gains a nullable `service_id` (Alembic `a4b5c6d7e8f9`). When a token is bound to a service, every incident it creates gets `service_id` pre-filled, which lets the Sprint 34 escalation engine pick the owning team's chain without the alert payload having to encode the service. `IngestTokenCreate` accepts the new field.
  - **Approvals page → recovery surface.** Every row now has an explicit "Open session →" link so a user who closed the chat tab can come back to the Approvals page and jump straight to the conversation. The session detail page already had inline Approve / Reject cards from Sprint 9, so the Approvals page becomes the catch-up inbox rather than a mandatory hop; empty-state copy now says so.
- **Escalation chains + ack lifecycle** (Sprint 34). New tables: `escalation_chains`, `escalation_steps`, `service_escalation_chains`, `incident_pages`, `incident_chain_states`. New chain execution engine `backend/paging/escalation.py` with `start_chain` / `tick` / `handle_ack` / `handle_takeover_request` / `handle_takeover_confirm` / `handle_force_takeover` / `cancel_chain` / `tick_all_due`. Additive paging per D-021 #5, once paged, stay paged. Soft-takeover with 5-minute window, hard inactivity timeout at 15 minutes, admin force-takeover (audit-logged via `assigned_by="admin_force"`). New `EscalationScheduler` runs every 10s during app lifespan and advances chains whose timers have expired: idempotent / restart-safe via the `status` column. New routes: `GET/POST /escalation-chains`, `PUT/DELETE /escalation-chains/{id}`, `GET/POST /escalation-chains/{id}/steps`, `DELETE /escalation-chains/{id}/steps/{step_id}`, `POST/DELETE /services/{id}/escalation-chains[/{chain_id}]`, `GET /incidents/{id}/chain`, `POST /incidents/{id}/ack`, `POST /incidents/{id}/take` (request / confirm / force). Chain auto-kicks off at incident creation when `response_mode` is `page` or `escalate_immediate` (REST + ingest paths). New Escalation Chains tab on `/dashboard/paging` with inline step editor. Notification channel delivery (Slack/Teams/Email/SMS) remains in Sprint 35; v1 chain runs are testable via the `incident_pages` audit log alone.
- **Paging foundation** (Sprint 33). First slice of OpsMender-owned paging (D-021). New tables: `teams`, `team_members`, `services`, `rosters`, `roster_members`, `roster_overrides`, `service_rosters`, `priority_rules`, `priority_llm_override_log`, `incident_assignments`. New incident columns: `priority` (P0-P3), `response_mode` (`auto_resolve`/`notify`/`page`/`escalate_immediate`), `service_id`. Pure-function modules `backend/paging/on_call.py` (`on_call_at`, deterministic rotation math + override + handoff-time boundary + IANA tz) and `backend/paging/priority.py` (`assign_priority`, first-match-wins rules + one-way LLM escalation). New routes: `/teams`, `/teams/{id}/members`, `/services`, `/rosters`, `/rosters/{id}/members`, `/rosters/{id}/overrides`, `/rosters/{id}/on-call`, `/priority-rules`, `/incidents/{id}/paging`, `/incidents/{id}/assign`, `/incidents/{id}/release`. Priority + response mode are computed at incident creation time (both REST and inbound ingest paths) and locked thereafter. Incident assignment grants incident-scoped operator authority per D-021 #9: an assignee can release without being a global admin/operator. New `/dashboard/paging` page (tabbed: Teams / Services / Rosters / Priority Rules). Escalation chains, maintenance windows, notification preferences, and channel fan-out are deferred to Sprints 34-35.
- **Auditor v1** (Sprint 32). New `/audits/*` surface separates *latent* findings from *paging* incidents. `POST /audits/runs` kicks off a scan across one or more analyzers; findings land in `audit_findings` (not `incidents`) and stay quiet until a human triages them. Three built-in analyzers ship: `kube-score`, `istioctl-analyze`, and `generic-llm-analyzer` (LLM-driven fallback for any read-only MCP server). Each finding carries a "Fix with AI" action that spawns a tier-gated session with the finding text as the goal prompt. New tables: `audit_runs`, `audit_findings`. New routes: `GET /audits/analyzers`, `POST/GET /audits/runs`, `GET /audits/runs/{id}`, `GET /audits/findings`, `POST /audits/findings/{id}/{remediate,dismiss}`. New page: `/dashboard/audits`.
- **Bot Connector UX overhaul** (Sprint 31). The Bot Connectors modal now renders a typed, per-platform form instead of two raw JSON boxes. Every adapter publishes a `FieldSpec` schema (label, kind, required, helper text, doc URL) through `GET /bot-connectors/platforms[/{platform}/schema]`. Secret fields use password masks with show/hide toggles; required fields gate the Save button; an inline "Test connection" button calls the existing `POST /bot-connectors/{id}/test` and surfaces pass/fail in the modal. All 15 registered adapters carry typed schemas. Platforms without a schema fall back to the legacy JSON UI.
- **Slack / Discord OAuth install** (Sprint 31 Step 5-6). When `OPSMENDER_SLACK_OAUTH_CLIENT_ID` / `OPSMENDER_SLACK_OAUTH_CLIENT_SECRET` (or Discord equivalents) are set in env, the modal shows a "Connect to Slack/Discord" button that walks the operator through the provider's consent screen and writes the bot token back automatically. New routes: `GET /bot-connectors/oauth/{platform}/start` (returns `{authorize_url}`) and `GET /bot-connectors/oauth/{platform}/callback`. State is a signed JWT (5-min TTL) carrying `connector_id` so callbacks can't be cross-pollinated. OAuth populates the bot token only: signing secrets remain a manual paste because providers don't return them through OAuth.
- **Per-tenant SAML 2.0 SSO** (Sprint 30). New `org_saml_configs` table next to `org_sso_configs`. Admin CRUD under `/organizations/{id}/saml`. SP-initiated flow under `/auth/saml/{slug}/login` + `/acs` + `/metadata`. IdP described by metadata URL (auto-fetched + cached) or raw XML paste. Global SP keypair via `OPSMENDER_SAML_SP_CERT` / `OPSMENDER_SAML_SP_KEY` (use `opsmender saml gen-sp-keys` to generate). JIT user provisioning, `allowed_email_domains` allowlist, signed-AuthnRequest. SLO and encrypted assertions are out of scope for this drop. Docker image installs `libxmlsec1` / `libxml2` runtime libs; PyInstaller binary fails-loud if those libs are missing on the host.
- **Helm chart** for Kubernetes deployments at `deploy/helm/opsmender/`. App Deployment/Service/Ingress, optional bundled Bitnami Postgres subchart or external DB, persistent `/app/logs` PVC, ConfigMap + Secret env wiring, liveness/readiness probes, optional HPA.
- TopBar: active org name now visible at all breakpoints with a `host-pinned` qualifier in the user menu when Domain Isolation is in effect.
- TopBar: per-org role (admin / operator / viewer) now shown as a colour-coded pill next to the active org name in the org switcher, host-pinned badge, and user dropdown panel. Source is the per-org role from `listMyOrganizations`, since role can differ per tenant.

### Fixed
- Dev seed (`scripts/dev_server.py`) now idempotently creates the default "Main" organization, sets `users.primary_org_id`, and inserts the `user_organizations` link row for the seeded admin. Older local DBs that pre-date multi-tenancy get backfilled on every startup.
- Static SPA catch-all in `backend/api/static.py` now accepts both `GET` and `HEAD`. Previously HEAD requests from health checkers, link previewers, and prefetchers got a default 405 from FastAPI.
- Static SPA catch-all now rewrites Next.js 16 RSC prefetch URLs (`/<route>/__next.<a>.<b>.<c>.txt`) to their nested on-disk form (`/<route>/__next.<a>/<b>/<c>.txt`). Without this, client-side route prefetches 404'd on the FastAPI-served production image.

### Removed
- **Sprint 39 step 4: Legacy Detector surface.** Removed `backend/detector/`, `/detectors` API routes and schemas, Detector ORM models/repos/tests, `/dashboard/detectors`, Detector sidebar/config links, and Detector env/Helm settings. Alembic `d8e9f0a1b2c3` drops `detector_history` and `detector_rules`; run `opsmender detectors-migrate --apply` before applying that migration on older deployments that still have rules.

## [Archived Draft Release Notes] - 2026-04-22

Archived draft release notes from the earlier Sprints 1-23 milestone planning. Kept for historical context; the actual v1.0.0 release is the 2026-05-20 section above.

### Added

#### Core framework (Phase 1)
- Tiered access control (Tier 0-3) enforced programmatically at every tool call.
- MCP-first infrastructure integration: three transports (`stdio`, `sse`, `http`) with optional bearer-token auth.
- Skill definition system: org-owned `SKILL.md` classifies each operation as `safe`, `caution`, or `destructive`. Cannot be overridden by the agent.
- LangGraph incident-response workflow: `observe → diagnose → plan → tier_gate → execute → verify → summarize`.
- `opsmender` CLI: `run`, `check`, `config`, `audit`, `approvals`, `serve`.
- JSONL audit logger capturing every node transition and every tool call.

#### API + persistence (Phase 2)
- FastAPI REST + WebSocket API, JWT auth, three roles (`admin`, `operator`, `viewer`).
- PostgreSQL persistence via SQLAlchemy + Alembic (SQLite fallback for local dev).
- Tier 1 human-in-the-loop approval flow: workflow pauses, UI/CLI approve/reject, configurable timeout, WebSocket push.
- BYOM provider abstraction: Anthropic, OpenAI, Azure OpenAI, Ollama (local).
- Next.js 16 dashboard: incidents, live session view, audit log, approvals, config, co-pilot chat.
- Co-pilot chat: real-time parallel LLM channel that doesn't block the workflow.
- Single-container deployment: `opsmender serve` runs the FastAPI API plus the embedded static frontend. Docker image bundles Node.js so MCP servers shipping as `npx` packages work out of the box.
- PyInstaller binary build (`scripts/build_binary.sh`).

#### Ingestion + detection (Sprints 14-15)
- Inbound webhook ingestion: CloudWatch/SNS, Azure Monitor, GCP Monitoring, OCI, generic JSON.
- Universal adapter (`auto` provider): heuristics + LLM-fallback shape learning so new tools work without a bespoke adapter. Per-token shape cache.
- External fingerprint dedup: repeated alerts update the existing incident.
- Rate limiting per ingest token. Raw-payload audit log for replay.
- MCP-driven incident detector: scheduled rules ask the agent to inspect an MCP server and auto-file an incident when it spots a problem. Read-only enforced by locked skill profile. Cost guardrails per rule + global.

#### Safety controls (Sprint 17)
- Tier 0 sandbox: spawn-time MCP tool allowlist, rollback-safe-ops-only runtime guard.
- Tier 0 hard time limits: per-session and per-node wall clocks.
- Automatic compensating-inverse rollback on Tier 0 failure or timeout. Admin "Rollback session" UI + API.
- `reversible` + `compensating_inverse` skill metadata enforced at the tier gate.

#### Outbound integrations (Sprints 18-21)
- Outbound webhook triggers for session lifecycle (`session.created`, `session.awaiting_approval`, `session.active`, `session.completed`, `session.failed`, `session.timed_out`).
- First-class payload formats: `generic`, `slack`, `teams`, `sumo`.

#### Workflow + agent customization (Sprints 22-23)
- Custom workflow builder: saved workflow profiles with ordered node lists. Tier gate always immediately precedes execute. Profiles picked at session start.
- Multi-agent support: saved agent team profiles run specialist-role passes plus a final synthesis pass. Single-path execution; no arbitrary parallel branches.

#### Model onboarding + bootstrap (Sprint 24)
- First-run model setup no longer depends on pre-seeded `.env` values.
- Dashboard and `opsmender config model bootstrap` CLI path for entering provider, model ID, API-key env-var reference, temperature, max tokens, base URL, and API version.
- Manual model IDs accepted when discovery is stale or unavailable: warnings returned, not hard failures.
- `GET /models/bootstrap` API exposes first-run state for the dashboard.

### Security

- Bearer-token auth for inbound ingest endpoints (JWT reserved for dashboard / API users).
- Webhook trigger stored headers/tokens preserved on edit unless the admin explicitly clears them.
- Env-var-reference-only secret model for model configs: API keys never persisted in the DB.

### Docs

- `docs/REFERENCE.md`: architecture, data model, tier semantics, rollback semantics, ingest provider recipes (CloudWatch, Azure Monitor, GCP Monitoring, OCI, generic + universal adapter), detector model, webhook event payloads.
- `docs/TASKS.md`, `docs/CURRENT_STATE.md`, `docs/LOGS.md`, `docs/PROMPT_CONTEXT.md`: development workflow.

### Infrastructure

- Docker Compose for the full stack (`docker/docker-compose.yml`).
- Single multi-stage production Dockerfile (`docker/Dockerfile`) with health checks and a logs volume mount.
- Node.js LTS bundled inside the Docker image for `npx`-based MCP servers. `OPSMENDER_NODE_PATH` override supported for binary installs.

[Unreleased]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.3.0...HEAD
[1.3.0]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.2.2...v1.3.0
[1.2.2]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.2.1...v1.2.2
[1.2.1]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.1.2...v1.2.0
[1.1.2]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/SpicyDaemon/OpsMender-AI/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/SpicyDaemon/OpsMender-AI/releases/tag/v1.0.0
