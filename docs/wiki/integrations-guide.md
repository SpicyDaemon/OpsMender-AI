# Integrations Guide

OpsMender is built to sit at the center of your incident response ecosystem. It
ingests alerts, delivers incident updates, and connects the AI response loop to
external systems through encrypted, tier-governed integration connectors.

## 1. External system connectors

Admins manage source-control, ticketing, documentation, observability, and
infrastructure connectors at **Admin → Integrations**.

- The form renders provider-specific credential fields for the selected
  authentication method and provider-specific configuration fields. Credentials
  are encrypted as one opaque Fernet payload. The API never returns values; it
  only reports whether auth is configured and which keys exist.
- Existing or custom keys outside the built-in schema appear under
  **Additional variables** for credentials and config. Saved credential values
  remain blank: leave them blank to keep, enter a value to replace, or remove
  the row to delete that key.
- `base_url` supports self-hosted editions where relevant. It must use
  https, unless the server sets `OPSMENDER_CONNECTOR_ALLOW_HTTP=true` (for a
  lab or a trusted network: plain http sends the credentials unencrypted),
  and it cannot hold a user name or password. Private network and loopback
  addresses are allowed; a link-local or cloud metadata address
  (169.254.0.0/16, fe80::/10, fd00:ec2::254, 100.100.100.200,
  `metadata.google.internal`, also written inside an IPv6 address) is
  refused on save, and before every call the host is resolved (within 10
  seconds) and refused if it points there; a direct connection then goes
  to the address that was checked, with the certificate still checked
  against the host name. Behind an outbound proxy (from the environment,
  `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, or, on macOS and Windows, the
  system proxy settings, as for OpsMender's other outbound calls) the
  host is checked the same way when OpsMender can resolve it, but the
  proxy performs the final resolution, so the pin to the checked address
  applies to direct connections only. A name OpsMender cannot resolve, or
  cannot resolve within the limit, is passed to the proxy unchecked. A
  host listed in `NO_PROXY` connects directly. A SOCKS proxy
  (`ALL_PROXY=socks5://...`) is not supported for connector calls: each
  call is refused with a message that says so; use an http proxy, or list
  the connector's host in `NO_PROXY`. A kind that uses its
  provider's own address (Linear, Notion, Google Docs, New Relic, Asana)
  takes no base URL. `opsmender doctor` lists the enabled
  connectors whose saved address these rules refuse, and warns when the
  outbound proxy is a SOCKS proxy.
- Changing a connector's scheme, host or port, its kind, its
  authentication method or a Google service account's token URI drops its
  stored credentials: enter them again in the same save, or the save is
  refused. Another path on the same host, a default port (`:443`), a
  trailing dot and the kind's own default address written out (for
  example `https://api.github.com` for a blank GitHub address) keep them.
  Custom HTTP's **Request headers** are a credential, encrypted and never
  shown again. A Custom HTTP connector saved before that keeps its headers
  in its configuration and still sends them; the page shows them as a
  stored credential, saving new headers moves them to the encrypted
  credentials, and a change of address is refused until they are entered
  again. With the **Custom headers** sign-in method the headers are the
  credential, so they must be entered again; with any other sign-in method
  they may instead be cleared by entering `{}`. Request headers (Custom
  HTTP's and Kubernetes') must be a JSON object of valid HTTP field
  names and text values: spaces and line breaks around a value are
  dropped, a value with a line break, another control character or a
  character outside ASCII inside it is refused, and `Host`,
  `Content-Length`, `Transfer-Encoding` and `Connection` cannot be set.
  Custom HTTP's API key **Header name** follows the same name rules.
  An update checks only what it changes, so a connector saved before
  these rules can still be renamed or disabled. The admin audit records
  the old and new scheme, host and port.
- A call whose request the HTTP library refuses to build (a header or a
  token with a line break inside it, an address it cannot read) fails with
  a fixed message that never quotes the header, token or address.
- A connector whose stored credentials this server's secret key
  (`OPSMENDER_SECRET_KEY`, or `OPSMENDER_JWT_SECRET` when it is not set)
  cannot decrypt is marked on the page: "Stored credentials cannot be
  read: enter them again". This happens when the key changed or another
  server saved the row. `opsmender doctor`'s "Stored credentials" check
  names such connectors and chat channels, and every other row holding a
  stored secret. With the old key, `opsmender rotate-secrets` re-encrypts
  them with the current one (see
  [Rotating the secret key](advanced-auth-guide.md#rotating-the-secret-key));
  without it, enter the credentials again. Values still under the key in
  force before `OPSMENDER_SECRET_KEY` was read from the env file are read,
  and counted by the check with the rotation that moves them.
- Every kind with a base URL has an optional **CA certificate** field for a
  server whose certificate comes from a private certificate authority:
  paste the authority's PEM certificate, or the server's own certificate
  when it is self-signed. It is trusted for that connector only, on top of
  the public authorities; verification stays on.
- Configuration is checked against the kind's fields on save: a yes-or-no
  setting takes `true` or `false` (the text `"false"` and `0` are false),
  a choice must be one of its options (or a value the adapter reads, such
  as the `data_center` and `on_prem` editions), and a JSON setting must be
  an object. A required setting (Terraform Cloud's organization,
  Statuspage's page, Sentry's organization, New Relic's account) is
  refused when it is empty on a new connector, and on an update that
  changes the configuration, the address, the kind or the sign-in method;
  a connector saved without one can still be renamed, enabled or
  disabled.
- A credential the sign-in method requires (a token, a username and
  password, Custom HTTP's request headers under the **Custom headers**
  sign-in method) is refused the same way when it is empty, an empty JSON
  object included: on a new connector, and on an update that changes the
  kind or the sign-in method, judged on the credentials the connector will
  hold. The message names the credentials, never a value. Another name
  the kind's adapter reads in place of a listed credential also counts,
  for an API client that sends one: for example `access_token` for a
  GitLab token, `token` for an API key or a Jenkins password, Google's
  `service_account_email`, a Kubernetes token under the **Custom headers**
  sign-in method or request headers that carry a credential under the
  token method, a GitHub App's cached installation token alone, and an
  Ansible username and password under the token method. Of the names
  set, the one the adapter reads first is the one it uses, so that one
  must hold a credential: GitLab reads its token first, so a token of
  only spaces is refused even with an `access_token` beside it. A GitHub
  App's cached installation token alone is accepted, but it expires
  within the hour and is not renewed. The kinds API
  (`GET /integrations/kinds`, for an admin) lists these names: each
  credential field carries `read_order`, each name that counts alone for
  it in the order the adapter reads them, its own name included, or an
  empty list when only its own name counts (`["token", "access_token"]`
  for GitLab's token, `["access_token", "token"]` for Azure DevOps').
  Request headers listed in a token's place must carry a credential, and
  Ansible's username and password, taken only together, are not listed.
  The same names count when a move to another address, or a change of
  kind or sign-in method, asks for the credentials again. The form asks
  for the names its fields show, and the message names them. While the
  kind, sign-in method and address stay the same, editing a connector
  that keeps a required credential under another name in that field's
  `read_order` does not ask for it again, unless the form shows that
  name as a field of its own: a GitHub App kept with only an
  installation token is still asked for its keys. A connector saved
  without one can still be renamed, enabled or disabled.
- **Test** runs the adapter's cheap connection probe and records healthy/error
  status, timestamp, and the last error. The probe is a read that needs the
  credential, and it passes only on the provider's own JSON answer: a
  rejected credential, a page from a proxy or a sign-in screen answering
  200, and Azure DevOps' sign-in answer (HTTP 203) all fail. Azure DevOps
  and Azure Pipelines ask for a 401 instead of the sign-in page on every
  request, and a 203 fails any of their actions as a rejected credential,
  so a session never receives the sign-in page as a file or a result.
  Some providers
  serve a wrong credential as an anonymous caller, who may read a public
  repository or project, so **Test** first reads a route about the caller
  (the account, the current user, Azure DevOps' connection data) and fails
  on a refusal or an anonymous answer; ServiceNow instead fails a table
  read that says the caller is not signed in. A credential granted only the
  scopes the connector's calls need (for example a Confluence token with
  page and space scopes, or an Asana grant without the user scope) may be
  refused that route; with a default set, **Test** then passes if the
  default's read succeeds, and with none it says the credential lacks a
  scope rather than calling it wrong. An Azure DevOps token refused the
  connection data passes only on a private project: a public project
  answers anyone, so its read proves nothing.
  GitHub, GitLab, Jenkins, Kubernetes and Terraform Cloud refuse a wrong
  credential everywhere, so there it reads only the default (for Jenkins
  this is not confirmed). When the connector has a default (repository,
  project, job, team, workspace, namespace, table, page, application,
  space), **Test** reads that default, so a credential that cannot reach it
  fails with the default named; with no default it says none was checked.
  A Bitbucket token limited to a repository may be refused the account: it
  passes on a private repository, and on a public one it cannot be told
  from a wrong credential. A rejected credential, a missing permission, a
  rate limit, a wrong address, an untrusted certificate and an unreachable
  default each get their own message. Kubernetes needs a token or request
  headers that can carry a credential (Accept, Content-Type, User-Agent,
  impersonation headers and an authenticating proxy's group and extra
  headers cannot), and lists one pod of the namespace (`default` when none
  is set);
  Ansible reads the job templates rather
  than the ping route, which answers without a credential; Zendesk fails
  for an end user or the anonymous user; Freshservice reads the ticket
  list. Custom HTTP probes whatever path you name and needs a 2xx answer
  (a redirect is refused). Set its **Expected status** (200 to 299),
  **Expected text** or **Expected JSON key** to make **Test** check the
  answer too, so that a sign-in page answering 200 fails; without an
  expected text or key, **Test** says it checked only the status. Its
  messages name the server as scheme, host and port, never the path or
  query.
- **Test** is the operator's: AI sessions are not given the connection test
  as a tool. Real calls change health in one way only: when the provider
  rejects the credential in three calls in a row, the connector reads error
  and says so. A rejection is HTTP 401, or Azure DevOps' or Azure Pipelines'
  sign-in page with HTTP 203, on which every Azure action fails. "In a row"
  means with no successful call in between, over any length of time. A 403,
  a 404, a rate limit, a timeout, a network error and Atlassian's 401
  "scope does not match" say nothing certain about the credential: they
  neither count nor start the count again. A successful
  call after that error sets it back to configured (saved, not tested); an
  error a **Test** wrote stays until the next Test. Real calls are the
  tool calls of AI sessions, the tickets ticket sync opens and the statuses
  it pushes, and the reads of an action's target made before an approval
  is asked; they all count toward the same three. A successful read before
  an approval changes nothing, since a provider may serve it without the
  credential; the approved call that follows counts its own answer.
- What real calls cannot tell: a provider that answers a wrong credential
  with something other than 401 never raises the count (Linear, a failed
  Google token request, a redirect to a sign-in page), and a provider that
  serves a wrong credential as an anonymous caller (Jira on a public
  project, Argo CD with anonymous access) can start the count again with a
  successful call. **Test** remains the check that proves a connector.
- Saving another scheme, host or port, kind, sign-in method or other
  credentials (cleared ones included), or enabling a disabled connector
  again, makes the connector read configured, as a new connector does, with
  no last error and no check time, until its next **Test**. A rename, a
  change of path on the same host or a change of settings keeps its health;
  disabling it sets disabled as before.
- Disabled connectors are not exposed to incident sessions.
- Enabled capabilities become internal tools governed by the same Skill Gate,
  safety tier, approval queue, and audit trail as MCP tools. Mutating actions
  require Tier 1 approval by default.

The **Custom HTTP** kind is the reference adapter in the foundation.

Every action states its arguments to the AI: the name, the type and whether
it is required, for example `Arguments: issue_key (string, required).` for
Jira's `get_issue`. The same list appears next to each of the connector's
tools in Skill Studio. An argument that falls back to the connector's
configuration shows that value, as in `namespace (string, default
"production")`, and is required when the connector has none: a Jenkins
connector with no default job needs the job in every call. A call with an
argument the action does not take, without a required one, or with the wrong
kind of value (the text "false" for a true/false flag) is refused before it
reaches the provider, and the refusal names the arguments that exist. The
check happens when the action runs, so at Tier 1 a call that does not fit is
refused after it was approved.

For arguments that name a resource in the request path, pass the resource
name or ID. The connector rejects parent traversal and names the argument
before sending a request. Use a namespace such as `production`, a pod such
as `ratings-v1`, a Jira issue key such as `OPS-12`, or a numeric Confluence
page ID. Use slash-separated names where the provider expects them, such as
the GitLab project `platform/api`, the file `src/app.py`, or the Jenkins
job `release/build`. Enter the names as written and let the connector
encode the URL.

### What an approval shows is what runs

Some actions have a target that can change between the approval and the
call. Before anyone is asked, OpsMender reads that target and adds what it
read to the request's parameters, so the approval card shows it and the
approved call sends exactly it:

- A merge (GitHub, GitLab, Gitea, Bitbucket, Azure DevOps) carries the
  repository, the pull request's head commit and the branch it merges into
  (`base_branch`). A commit pushed after the approval stops the merge:
  GitHub, GitLab and Gitea refuse it themselves; for Bitbucket and Azure
  DevOps the connector reads the head again just before merging, and
  Bitbucket Data Center also receives the pull request's version. A pull
  request moved to another base branch after the approval is not merged:
  no provider's merge call takes the base, so every connector reads it
  again just before merging (a change in the moment between that read and
  the merge is not caught).
- An Azure DevOps completion sends a merge strategy only when the call
  names one (`merge_strategy`: `noFastForward`, `squash`, `rebase` or
  `rebaseMerge`; `squash: true` still means `squash`), and the approval
  shows it; without one Azure DevOps makes a no-fast-forward merge, its
  documented default. Azure DevOps completes a pull request asynchronously,
  so the result says `merged: true` only when the pull request reads
  completed. Otherwise it returns `merged: false` with the `status` and
  `merge_status` Azure gave, and `completion_queued: true` only when the
  merge status is `queued`: a `succeeded` merge status is the merge
  preview's, and a required reviewer or a policy can still hold the
  completion. One refused for conflicts or by a policy fails with Azure's
  reason.
- `delete_pod` carries the pod's namespace and UID, and Kubernetes refuses
  to delete a new pod that has since taken the name. A pod with no
  controller is not put to anyone: deleting it removes it for good. A pod
  owned by Kubernetes' own ReplicaSet, StatefulSet, DaemonSet or
  ReplicationController can be deleted: the owner's `apiVersion` must name
  the `apps` group (or `extensions`, where ReplicaSet and DaemonSet were
  served before it), or the core group (`v1`) for a ReplicationController.
  For any other owner, a Job (which replaces a pod only while it is still
  running) or an operator's own kind such as a database cluster, also one
  named like a built-in kind in another group
  (`apps.kruise.io/StatefulSet`), OpsMender does not know whether the owner
  replaces the pod, so it is refused until an admin lists that kind,
  comma-separated, under the connector's **Owners that replace their
  pods**. Write `Kind` to allow
  that kind in any API group (`Cluster` allows every owner kind named
  `Cluster`, as before), or `group/Kind` for one group only
  (`postgresql.cnpg.io/Cluster`). A grace period of 0 or less is a force
  delete, which removes the pod object without waiting for its containers to
  stop, so a StatefulSet can start the replacement while the old pod still
  writes: it is refused. The approval shows the grace period the delete
  sends, the one given or else the pod's own `terminationGracePeriodSeconds`;
  a pod whose own is 0, or that reports none, needs a
  `grace_period_seconds` of 1 or more.
- `restart_deployment` carries the deployment's namespace and UID. A paused
  deployment (`spec.paused`) takes the restart and rolls nothing out, so it
  is not put to anyone; the deployment is read again before the restart,
  and the patch also carries the UID, which Kubernetes is expected to
  refuse for another deployment under the name (with 409 or 422; which one
  is not confirmed, and a 422 that names the UID is reported as a
  recreated deployment). A 409 makes the connector read and check the
  deployment once more and send the patch once more; a second 409 fails
  the call, saying the restart was not made. A pause made in the moment
  between the connector's last read and the patch is not caught.
- A Terraform apply carries the run's workspace, by id and by name. A run of
  a workspace outside the connector's organization, or one that cannot be
  applied, is not put to anyone, and the run is read again before the
  apply. The id is what is checked: a workspace renamed since does not stop
  the apply. The name is the one Terraform gave, never one the model sent.
- A Terraform `discard_run` carries the run's workspace in the same way,
  and is checked as an apply is: a run of a workspace outside the
  connector's organization is not put to anyone, and the run is read again
  before the discard, which is refused for a run of another workspace than
  the approval showed. Whether a run can be discarded is Terraform's own
  `is-discardable` flag, read both times; a run it does not report as
  discardable (the flag missing or anything but true) is refused with its
  status. Discard a run that waits for confirmation: a run still waiting
  for its turn in the queue may be reported as not discardable, and a run
  that is planning or applying can only be cancelled, which OpsMender
  does not do; such a run is handled in Terraform itself (cancelled or
  discarded there, as Terraform allows). The comment is text of at most
  2,000 characters. Terraform queues the discard, so the result says it
  was queued. A refusal (HTTP 401, 403, 404 or 409) says the run was not
  discarded; after a server error, a timeout or a lost connection the
  result says whether it was discarded is not known, and the run is read
  with `get_run` before asking again. A discarded run can never be
  applied, so the action is destructive and always asked.
- A Zendesk or Freshservice `update_ticket` that sets a status the
  requester may be emailed about (Zendesk solved or closed, Freshservice
  Resolved (4) or Closed (5)) carries `customer_facing: true`, so the
  approval card and the chat list say so. The mark comes from the status
  only: a value the model sends for it is replaced. It is a mark on the
  request only: the action's safety class, and when an approval is asked,
  do not change, and the ticket receives only `fields`.
- A Terraform `create_run` carries the workspace's id, name and
  organization, whether it is locked ("not reported" when Terraform does
  not say), and its current run with that run's status ("status not read"
  when that read fails, which never blocks the approval), so the approver
  knows whether the new run will wait. It queues a
  run that plans and then waits for confirmation (auto-apply off). The
  result gives its `run_id`; `apply` can confirm it only once `get_run`
  shows it planned and confirmable, so an apply straight away is refused.
  A workspace outside the connector's organization is not put to anyone.
  As a safeguard, neither is one whose own auto-apply setting is on or not
  reported: HCP Terraform documents that the run's own auto-apply off
  wins, but that every Terraform Enterprise version honours it is not
  confirmed. The workspace is read again before the run is queued.
  Queuing a run changes the workspace's run queue and may lock it until
  the run is applied or discarded, so `create_run` is destructive and
  always asked; `plan` stays a speculative plan that cannot be applied.
  An organization API token cannot start runs; use a team or user token.
- A Statuspage `update_incident` carries the configured page, the
  incident's status and name as read, and whether subscribers will be
  told. An incident of another page, a resolved one (OpsMender does not
  reopen a resolved incident), a scheduled maintenance, or an update that
  keeps the status and gives no body is not put to anyone, and an incident
  whose status changed after the approval is not updated (one resolved
  by someone else first is reported as already resolved, with nothing
  sent). Resolving does not change the incident's components.
- A Jira `public_comment_issue` carries the issue's id, summary and
  project, read before anyone is asked; the comment goes to that issue id,
  so a key moved to another issue since cannot retarget it. An issue that
  cannot be read is not put to anyone.
- The approval shows a comment's or an update's text as it was given:
  Jira Data Center wiki markup and Statuspage formatting are not rendered
  there.
- An Ansible launch reads which fields the job template prompts for. A
  launch with a `limit`, `inventory`, `job_tags` or `extra_vars` the
  template would ignore is not put to anyone, and the check runs again
  before the launch.

If the target cannot be read (the provider refuses, or the connector's
credentials cannot be decrypted), nobody is asked about that action and it
is recorded as blocked with the reason; the rest of the plan goes on. Such
an action never runs without the value read for its approval. A workflow
step's request shows one set of parameters, the one that runs.

Actions that reach people outside the team are destructive, always ask an
operator, and are quiet by default: a Statuspage incident, and each update
of it (`update_incident`, which also resolves it), notifies subscribers only
with `deliver_notifications` set to true, a Zendesk or Freshservice
`comment_ticket` is a private note and a public comment is its own action,
`public_comment_ticket`. A Freshservice `create_ticket` names its requester
by email, so it is in the same class. Every Jira `comment_issue` is sent as
an internal comment; a reply the customer of a Jira Service Management
request sees is its own action, `public_comment_issue` (on any other
project it is an ordinary comment). An instance's own automation rules can
still notify customers from internal comments.

An update that takes a `fields` object changes only the standard fields of
its kind, and names them when it refuses: Zendesk and Freshservice tickets
(status, priority, type, category, assignment, custom fields; not a
comment, the requester or the tags), Asana tasks, Linear issues (not
`trashed`, the team or the parent), ServiceNow records on create and update
(state, hold reason, category, configuration item, assignment, work notes
and the like; not `comments`, which the caller sees) and Azure DevOps work
items (not `System.Tags`). An admin lets a connector change more, such as an
instance's mandatory custom fields or another table's columns, by listing
the field names, comma-separated, under **Additional updatable fields**.

### Using integrations without an MCP server

MCP is optional when a Service's active native integration connectors already
provide the tools the incident needs. A Service with an empty MCP allowlist can
start an AI session and use those integration tools directly.

The Service's allowlist is what grants integration tools, so an incident with
no Service gets none.

The safety model does not change:

- every connector capability has a conservative built-in tier policy;
- a Skill bound to that connector can make the policy more restrictive and add
  written Custom Instructions, but cannot widen it past the capability
  baseline. Its active-tier instructions reach the AI after the MCP Skill's,
  labelled with the connector's name. Its AI Action Workflow steps are not
  used: sessions follow the MCP Skill's workflow only;
- mutating capabilities are never autonomous merely because authored Markdown
  says they are;
- malformed or unclassified policies fail closed, and every decision is
  audited.

In **MCP Skill Studio**, choose the connector under **Integration connectors**
to discover its capabilities, generate a draft, or bind an existing Skill.

### One source per capability

A Service can allowlist an MCP server and a native connector that reach the
same system, for example an Atlassian MCP server and a Jira connector.
OpsMender does not choose between them: both sets of tools reach the AI, and it
picks one by its description. The two routes are not equivalent:

- A ticket filed through the **native connector** is linked to the incident,
  and with bi-directional ticket sync on, it follows the incident's status.
- A ticket filed through the **MCP server** is not linked and never syncs.

When this happens, the Services table marks the Service **Overlapping tool
sources**, the service editor explains it, and `opsmender doctor` reports a
warning. The check is a heuristic: it matches the connector's kind, plus a few
vendor names such as "atlassian" for Jira and Confluence, against the MCP
server's name, command, arguments, and URL. It never reads the server's
environment variables or token. It is advisory only and never stops a session.

Keep one source per capability:

- **To keep the native connector,** remove the MCP server from the Service's MCP
  allowlist, or deny its overlapping tools in the MCP server's Skill.
- **To keep the MCP server,** deny the connector's tools in the Skill bound to
  the connector. Authored policy can only restrict, so the deny always holds:

  ```yaml
  operations:
    - tool: "integration__jira__create_issue__*"
      classification: destructive
      deny: true
  ```

  Use `integration__jira__*` to deny every tool from Jira connectors.

**Connector settings are defaults, not limits.** A connector's `project_key`
(and the equivalent scope on other kinds, such as a Confluence `space_id`) is
only the default. The AI can pass a different project, and the connector files
the issue there. The real boundary is what the provider API token can reach, so
scope the token itself.

**Name connectors by what they cover.** The AI sees a connector only as
"Create an issue. Connector: <name> (jira)." and never sees its `project_key`.
With two connectors of the same kind, the name is the only way it can tell them
apart, so put the project or space key in the name, for example "Jira DOT".

### GitHub

- Hosted base URL: leave blank (`https://api.github.com`).
- Enterprise Server: enter the API base or instance root; roots normalize to
  `/api/v3`.
- Enterprise Cloud with data residency: enter `https://api.<name>.ghe.com`;
  it is used as it is.
- PAT authentication asks for **Personal access token**.
- App authentication asks for **App ID**, **Installation ID**, and **Private
  key**.
- Optional defaults: **Owner**, **Repository**, and **API version**.

Capabilities include repository/file reads, issue list/create/comment,
pull-request create/merge, and commit/pull-request links to incidents.

### GitLab

- Hosted base URL: leave blank (`https://gitlab.com/api/v4`).
- Self-managed: enter the API base or the instance address, also one under a
  sub-path such as `https://example.com/gitlab`; `/api/v4` is added unless
  the address already ends with it.
- PAT authentication asks for **Token**; OAuth asks for **Access token**.
- **Default project** accepts a path such as `group/project`.
- **Test** reads the default project when one is set, so a token limited to
  that project passes and a token that cannot see it fails with the project
  named. With no default project it reads the token's account, which a
  project-only token may not do.

Capabilities include project/file reads, issue list/create/comment,
merge-request create/merge, and commit/merge-request links to incidents.

PR/MR merge capabilities always require explicit Operator Approval regardless
of the workspace's autonomous tier.

### Bitbucket

- Cloud: leave the base URL blank; enter the Atlassian account email, API
  token, workspace, and repository fields.
- Data Center: enter the instance URL (required: a blank address is
  refused rather than sent to Bitbucket Cloud), choose **Data Center**, and
  set the project and repository fields. `/rest/api/1.0` is added unless
  the address already holds a REST API path, also under a context path.

Capabilities cover repository/file reads and pull-request create/merge. The
Cloud edition also supports issue list/create. Merge always requires approval.
A file read without a `ref` reads the repository's default branch (Cloud's
main branch, Data Center's default branch), not a branch named `main`. On a
Data Center or Server release without the `default-branch` resource it
reads the older `branches/default`; if neither names a branch, the read
fails and asks for the `ref`, with the cause.

### Azure DevOps

- Services: leave the base URL blank and configure the Organization, Default
  project, and Default repository fields.
- Server: enter the collection base URL; the Organization field is then not
  needed. Set **API version** to the REST API version the server serves:
  per Microsoft's REST API versioning page, Azure DevOps Server 2022
  serves up to 7.0, Server 2020 up to 6.0 and Server 2019 up to 5.0.
  Blank means 7.1, the current version of Azure DevOps Services. A value
  such as `7.0` or `7.1-preview.1` is accepted; anything else is refused.
- PAT authentication asks for Token; OAuth asks for Access token.

Capabilities cover Repos repository/file and pull-request workflows plus
Boards work-item read/create/update. Pull-request completion always requires
approval. A file read without a `ref` reads the repository's default branch,
not a branch named `main`. An empty repository has none, so the read fails
saying the repository may have no branch yet. If the repository could not be
read, the error says it was the default branch read, except for a rejected
credential (401, or the sign-in page), which keeps the message every action
gives for one.

### Jira and Confluence

Enter the Cloud site or on-premises instance URL. Cloud API-token authentication
uses the Atlassian account email and API token fields; OAuth uses Access token.
Choose the on-premises edition in the Edition field when applicable. On an
Atlassian Cloud site (`*.atlassian.net`) the email is required: an API token
only works as the password of its account, and a connector without it stops
with that reason before any request. A Server or Data Center personal access
token needs no email.

- Jira config commonly includes `{"project_key":"OPS","issue_type":"Task"}`.
  It can read/create/comment on issues and list/apply transitions. Every
  `comment_issue` is sent as an internal comment. A customer-visible
  comment on a Jira Service Management request is `public_comment_issue`,
  which is destructive and always requires Operator Approval. An instance's
  own automation rules can still notify customers from internal comments.
  For two-way incident lifecycle mirroring, enable **Bi-directional ticket
  sync**, map `open` / `in_progress` / `resolved` to Jira status names or
  transition IDs, and set **Ticket-sync webhook secret** in Credentials. Configure
  Jira to POST to the displayed `/webhooks/ticket-sync/{connector_id}` URL
  with an `X-Hub-Signature` HMAC-SHA256 header. An inbound ticket status
  becomes `open`, `in_progress` or `resolved` on the incident; the map's
  `acknowledged` entry is only pushed outward, so a ticket status that only
  it names reads as `in_progress`. A delivery whose ticket status is the one
  already agreed changes nothing, so editing a ticket, or Jira reporting back
  a change OpsMender itself made, does not move the incident. A ticket that
  ticket sync opens starts with a link back to its incident when
  `OPSMENDER_PUBLIC_URL` is set, and `GET /incidents/{id}/integration-links`
  reports, for a synced ticket, the ticket status last agreed with Jira, the
  direction of the last sync and its time.
- Confluence config uses `{"space_id":"..."}`: on Cloud the numeric space
  id, on-premises the space key. It can read a page by its id and
  create/update postmortem pages. **Test** signs in and then reads that
  default space, so a space that does not exist or that the account cannot
  read shows as an error; with no default space it says none was checked.

### ServiceNow

Enter the instance URL and set the Default table (usually `incident`). Basic
authentication asks for Username and Password; OAuth asks for Access token.
Capabilities read, create, and update Table API records in the default table
and in the tables listed under **Allowed tables** (comma-separated); any other
table is refused before a request. Wave 1 does not
perform continuous state synchronization. Wave 3 adds it: enable
**Bi-directional ticket sync**, map OpsMender statuses to ServiceNow state
values (defaults `1`, `2`, `6`), set **Ticket-sync webhook token** in Credentials,
and configure the business rule/webhook to POST to the displayed URL with the
same token query parameter.

### Linear

Use `{"api_key":"..."}` and optionally configure
`{"team_id":"..."}`. OAuth access tokens are also supported. Capabilities
read/list/create/update issues through Linear's GraphQL API.

### Notion

Use `{"api_key":"..."}` for an integration token or an OAuth access token.
Configure a default parent with `{"parent_page_id":"..."}`. Capabilities read
page markdown, create pages, and append document content using Notion API
version `2026-03-11`.

### Kubernetes

Enter the Kubernetes API server URL and store a service-account token as
`{"token":"..."}`. With custom authentication, the request headers must
include one that can carry a credential: `Authorization`, or the header the
proxy in front of the API server checks (an authenticating proxy's username
header, such as `X-Remote-User`). A private cluster CA goes in the **CA certificate** field
(`ca_cert`, stored with the encrypted credentials). Common config:
`{"namespace":"production","verify_tls":true}`.

Read capabilities cover pods, recent logs, events, and deployments. Deployment
rollout restart and pod deletion are mutating tools: they are blocked in Tier 0
and Tier 2, and require Operator Approval in Tier 1. Pod deletion reads the pod
first; see [What an approval shows is what runs](#what-an-approval-shows-is-what-runs)
for the pods it refuses and the **Owners that replace their pods** setting.

This connector needs no MCP server. OpsMender does not ship or recommend a
Kubernetes MCP package: an earlier example named one that the npm registry
does not have. To reach objects the connector does not read (services, config,
mesh routing), add an MCP server your team has vetted under AI Agent, MCP
Servers, give it a kubeconfig for a service account with only the rights you
want the AI to have, and add `KUBECONFIG` with the file's path under its
Environment Variables. The Services page warns when a service has both this
connector and an MCP server whose name, command or URL mentions Kubernetes. A
tool of that server named `kubectl`, `helm` or the like counts as a generic
command tool whatever it does: see
[A read-only wrapper with a CLI's name](mcp-skills.md#a-read-only-wrapper-with-a-clis-name)
for the names a Tier 2 session can use.

### Jenkins

Enter the Jenkins controller URL. Credentials use
`{"username":"...","api_token":"..."}` and config may set a default nested job
such as `{"job":"folder/service"}`. Job/build reads are safe; build triggers,
including parameterized builds, require approval.

### CircleCI

The hosted default is `https://circleci.com/api/v2`; CircleCI Server may use a
custom base URL. Store `{"api_key":"..."}` and configure a project slug such as
`{"project_slug":"gh/acme/service"}`. Pipeline/job reads are safe and pipeline
triggers require approval.

### Azure Pipelines

Configure `{"organization":"acme","project":"Operations"}` and leave the base
URL blank for Azure DevOps Services, or provide a self-hosted collection URL
with the server's **API version**, as for Azure DevOps above.
PAT credentials use `{"token":"..."}`; OAuth uses
`{"access_token":"..."}`. Pipeline/run reads are safe and running a pipeline
requires approval.

### Terraform Cloud

The hosted default is `https://app.terraform.io/api/v2`; Terraform Enterprise
may use a custom API v2 base. Store `{"api_key":"..."}` and configure
`{"organization":"acme","workspace_id":"ws-..."}`. Workspace/run reads are
safe. Plan, create run, apply and discard run always require Operator
Approval. A plan is speculative and cannot be applied; `create_run` queues
a run that waits for confirmation (refused, as a safeguard, on a workspace
whose auto-apply is on or not reported), and an apply confirms it once it
is planned. A run that waits for confirmation and is not to be applied is
discarded with `discard_run`; only a run Terraform reports as discardable
is discarded, so a run still waiting for its turn may be refused and is
then handled in Terraform itself, as Terraform allows. `create_run` needs
a team or user token: an organization token cannot start runs. An apply
and a discard are limited to runs of the configured organization's
workspaces, and their results say the apply or discard was queued, not
that it finished.

### Argo CD

Enter the Argo CD server URL and store `{"token":"..."}` or an OAuth access
token. Config may set `{"application":"production-service"}`. Application
health, sync state, and managed-resource diff reads are safe. Sync and rollback
always require Operator Approval.

**Test** first reads the session's user info, which Argo CD answers whatever
the token and which says whether the token was signed in. It then reads the
default application with the token, or lists the applications the token can
see when no default is set, and accepts only Argo CD's own answer. A token
Argo CD refuses there fails with Argo CD's reason (an expired token, an
invalid session). A token that was not signed in but was served anyway fails
as not proven: with anonymous access on, Argo CD serves a wrong token as the
anonymous user, who may read applications, and a server with authentication
turned off (`server.disable.auth`) signs nobody in, so **Test** cannot prove
a token there. A rejected token, an application the token may not read and
an address that is not Argo CD's API (the web interface, a proxy) each get
their own message. A scoped account needs `get` on its applications (and
`sync` to synchronize them) in Argo CD's RBAC policy.

The Argo CD connector always verifies the server's certificate and has no
switch to turn that off. `argocd-server` ships with a self-signed certificate,
which fails **Test** with a message saying so; a certificate issued for
another name than the one in the base URL, or an expired one, gets its own
message. For a self-signed or private certificate, either give the server a
certificate from an authority OpsMender trusts, or paste your certificate
authority (or the server's own certificate) into the connector's **CA
certificate** field: it is trusted for that connector only. An action in a
session that meets the same certificate still reports the raw error.

### Ansible Automation

Enter the AWX or Ansible Automation Controller URL. Behind the Ansible
Automation Platform 2.5 gateway, enter the gateway's address and set
**API prefix** to `/api/controller/v2/`, where Red Hat's 2.5
documentation places the controller API; blank means `/api/v2/` (AWX,
Automation Controller 2.4 and earlier). The prefix is a path of letters,
digits, hyphens and underscores; an address, a query or a `..` is
refused. Use
`{"token":"..."}` or Basic credentials
`{"username":"...","password":"..."}`. Job-template and job reads are safe;
template launch always requires Operator Approval. The controller ignores a
launch field the template does not prompt for and runs with the template's
own value, so a launch with `limit`, `inventory`, `job_tags` or `extra_vars`
is refused unless the template has **Prompt on launch** for it (variables may
also be the questions of its survey).

### Gitea

Enter the Gitea instance URL and store `{"token":"..."}`. Configure a default
repository with `{"owner":"acme","repo":"service"}`. Repository/file reads,
issues/comments, and pull-request list/create are available; merging a pull
request always requires Operator Approval.

### Google Docs

OAuth uses `{"access_token":"..."}`. For a service account, choose Custom auth
and store `{"client_email":"...","private_key":"..."}`; optionally add
`delegated_user` for configured domain-wide delegation. Share documents with
the service account when delegation is not used. Capabilities read document
structure and export text or binary formats through Drive.

### Statuspage

Store `{"api_key":"..."}` and configure `{"page_id":"..."}`. Component and
incident reads are safe. Creating a public incident is destructive and always
requires Operator Approval. It posts only to the configured page and notifies
subscribers only when `deliver_notifications` is true. Updating or resolving
an incident of the configured page (`update_incident`) is the same: always
asked, quiet unless `deliver_notifications` is true, and the approval names
the page, the incident and its current status. A resolved incident is not
reopened or updated, and resolving does not change the incident's
components.

## 2. Incident Ingest Adapters

OpsMender provides inbound alert intake for monitoring tools. In v1, the legacy `/incidents/ingest` token backend remains available, but the product concept is moving toward **Service Webhooks**: each service exposes a unique alert URL with an embedded unguessable secret so external monitors can POST directly without separate API-key headers.

Both intake endpoints refuse a body over 1 MiB with `413` and a body whose
objects and arrays nest more than 64 levels with `400`; neither opens an
incident, and the token's delivery log keeps a short row naming the limit,
never the body. Every other API route refuses a JSON body nested more than
64 levels with `400` before the route acts on it.

OpsMender natively supports several popular monitoring tools:
- **Datadog:** Parses Datadog monitor alerts.
- **AWS CloudWatch (SNS):** Parses CloudWatch ALARM and OK states sent via SNS.
- **Azure Monitor:** Parses the Common Alert Schema v2.
- **GCP Cloud Monitoring:** Parses incident webhook v1.2.
- **Oracle Cloud (OCI):** Parses CHRONOS_NOTIFICATION alarms.
- **Sentry:** Parses issue and metric-alert integration webhooks, including
  resolved issue state.
- **New Relic:** Parses alert-workflow issue fields and activated/closed state.
- **Splunk:** Parses standard webhook alert payloads containing the search SID,
  results link, owner/app, and first result row.
- **Rollbar:** Uses the item ID as the incident fingerprint and clears on a
  `resolved_item` notification.
- **BugSnag:** Uses `error.errorId`; fixed, snoozed, or ignored error states
  clear the matching incident.
- **Elastic / OpenSearch:** Accepts explicit Watcher templates and OpenSearch
  monitor/trigger payloads. Configure the webhook body to include the watch or
  monitor ID, title, state, severity, and useful context.
- **Honeycomb:** Uses the Trigger/SLO `ID` as the stable fingerprint and maps
  `Alert.Status=OK` to resolved.
- **Dynatrace:** Uses `ProblemID`/`PID` and maps `State=RESOLVED` to resolved.
- **AppDynamics:** Configure an HTTP Request Action template with a stable
  `incident_id`, event type/name, severity, application, policy, and summary.
  Ended health-rule events clear the matching incident.
- **Loki:** Accepts the Grafana webhook payload, using the first alert's
  fingerprint and firing/resolved status.

**Universal (Auto) Adapter:**
If your tool is not listed above, OpsMender provides an `auto` provider option. The Universal Adapter uses an LLM to dynamically inspect the incoming JSON payload, learn its structure, and extract the title, description, and severity automatically. It caches the structural mapping for performance on subsequent alerts.

Service intake URLs use this adapter. It recognizes CloudWatch alarms in an
SNS `Message` envelope, uses the stable alarm identity across ALARM and OK
notifications, and treats an OK without an active incident as a logged
recovery. A new ALARM after resolution creates a new incident. A plain-text
SNS message still opens an incident titled from its Subject or message.
External `acknowledged` states remain open until an OpsMender responder takes
ownership.

**CI failures.** A pipeline pages by posting a small payload to the service's
intake URL from a step that runs only on failure, for example from a GitHub
Actions step with `if: failure()`, a GitLab job with `when: on_failure`, a
Jenkins post-build step or an Argo CD notification:
`{"title":"ci failed: build #42","description":"<run URL>","severity":"high","id":"ci-42","status":"firing"}`.

A GitHub repository webhook can post to the same URL directly. Give it the
content type `application/json` (the intake reads JSON only) and subscribe it
to **Workflow runs**; its Secret field is not used, the intake URL's own token
is what admits a delivery. A delivery with GitHub's `X-GitHub-Event` header
and GitHub's own body is read for what it is: a run whose conclusion is
`failure`, `timed_out` or `startup_failure` opens one incident named after the
workflow, repository and branch, keyed by the run, so a redelivery or a failed
re-run joins it while it is open (after it is resolved, a new failure of that
run opens a new incident). The setup `ping`, a push or any other event, a run
that has not ended and a run with any other conclusion are acknowledged and
open nothing; GitHub reports a run that was stopped, by a person or by a
concurrency rule, as `cancelled`. A run that later passes does not resolve its
incident. Use the webhook or the workflow's own step, not both, or give the
step the id `github-actions-run-${{ github.run_id }}` so the two join one
incident. Every delivery counts toward the intake's rate limit (60 a minute
per URL unless `OPSMENDER_INGEST_RATE_LIMIT` says otherwise), and a run sends
three. An ingest token created for another provider's format is not read this
way.

For provider-scoped ingest tokens, the same external fingerprint can refer to
an incident already owned by another service. The first incident keeps its
owner and paging policy. The people on the Escalation Chain the receiving
service would have paged (its chain for the service's priority, else its
unfiltered chain) each get one Inbox notice, unless they muted incident
notifications. Respond Notification Channels scoped to the receiving team
get one informational message; workspace-wide channels don't. The ingest log
and the incident timeline name both services. The receiving chain is not
started and no page is sent. Repeated deliveries for the same incident and
receiving service do not repeat the notice. Auto intake tokens are isolated
per token and do not share fingerprints across services.

## 3. Notification Channels

OpsMender can expose selected incident workflows through external chat platforms. Channel setup lives under **Paging & On-call** > **Notification Channels** and remains available through the existing `/bot-connectors` API. Only an admin may read or change channels there; any member may read `GET /bot-connectors/routing-channels`, which gives each channel's id, name, platform and whether it is enabled, so My Routing can offer it.

Credentials are write-only: OpsMender shows whether credentials exist and which keys are stored, but it never returns raw credential values.

Use the provider's direct API address for the connector base URL. If the
server responds with a redirect, Test and AI Session requests fail and show
the destination scheme and host when available. Verify the destination with
your provider or administrator, then enter the direct API address and test
the connection again.

### Telegram

Telegram currently supports incident lookup, session status, and approval commands:

- `/incidents` lists the five most recent incidents.
- `/incident <incident-id>` shows one incident.
- `/sessions` lists the five most recent sessions.
- `/session <session-id>` shows one session.
- `/approvals` lists pending approval requests, each with what was read
  for it: the repository, pull request, short commit and base branch of a
  merge; the namespace and pod or deployment (and a pod's grace period);
  a Terraform run and its workspace's name and id; the workspace and
  organization a Terraform run is queued in; the Statuspage page, incident
  and status change of an incident update; the Jira issue a public comment
  goes to; `customer-facing` for a ticket update that may email the
  requester. Only these named values are
  shown, masked like other tool text, never a whole parameter object. They
  are shown in a code span, with invisible characters (direction
  overrides, isolates, joiners, controls) dropped and backticks, `<`, `>`
  and `@` replaced by lookalike characters, so a value the model or a
  provider wrote cannot mention a channel, form a link, read as something
  else or change the formatting on any chat platform. The list stays under
  1,900 UTF-16 code units, as Discord and Telegram count: the facts are
  shortened first, then the last requests are counted as "and N more".
- `/approve <approval-id>` approves a pending request.
- `/reject <approval-id>` rejects a pending request.
- `/chat <session-id> <message>` relays a message into the target session's
  co-pilot chat (requires the `copilot_chat` capability). The assistant
  reply appears in the OpsMender dashboard and is sent back to the chat that
  relayed the message (see Outbound delivery below).
- `/help` lists supported commands.

Required connector credentials:

```text
bot_token=<telegram-bot-token>
webhook_secret=<random-shared-secret>
```

Optional connector config:

```json
{
  "allowed_chat_ids": ["-1001234567890"],
  "rate_limit_per_minute": 30
}
```

`rate_limit_per_minute` defaults to 30 and applies per-chat. Set to `0`
to disable. Neither setting has a field in the Notification Channels form.
Set them with `PUT /bot-connectors/{id}` (the whole channel body; the
response shows the saved config). Editing the channel in the dashboard
afterwards keeps them as saved, and the Edit dialog lists the keys it keeps
under the Configuration fields. Every inbound command is recorded in the `bot_action_audit`
table along with its outcome (`ok`, `bad_args`, `not_found`,
`capability_denied`, `chat_not_allowed`, `rate_limited`,
`unknown_command`, `unauthorized`, `role_denied`, `noop`,
`delivery_failed`). For `/approve` and `/reject` the outcome follows the
decision itself: `ok` only when that command decided the request, `noop`
when it was already decided, had expired or could not be resolved (a repeat
never executes twice), `not_found` for an unknown id and `role_denied` when
the person may not decide it.

#### Outbound delivery

Telegram cannot edit a message OpsMender has posted, so an incident card is
never changed in place. When a resolved incident is reopened, the chat gets
one new card saying it is open again; when an incident moves to another team,
the chat of the team it left gets one notice that it moved, naming no service,
team or responder. Ownership changes alone post nothing, and the same state is
never posted twice.

When the connector has the `notifications` capability and at least one
chat in `allowed_chat_ids`, OpsMender pushes a Telegram message for each
session lifecycle event (`session.created`, `session.awaiting_approval`,
`session.active`, `session.completed`, `session.failed`,
`session.timed_out`) to every listed chat.

When the connector has the `copilot_chat` capability, every co-pilot
assistant reply for a session is also relayed back to the Telegram
chat(s) that originated `/chat <session-id> ...` for that session. This
closes the round-trip so operators can converse with the co-pilot
entirely from Telegram. Outbound delivery uses the connector's
`bot_token` credential and records every send in `bot_action_audit`.

Every message to Telegram, incident cards, lifecycle messages, co-pilot
replies and command replies alike, is sent as Telegram HTML with the dynamic
text escaped: an incident title, a model summary, a reply or a command
argument holding `*`, `_`, a backtick or `[` cannot make Telegram refuse the
message. OpsMender's own bold and code markers render as bold and code, and
links stay tappable.

#### Identity / RBAC

Read-only commands work for any chat user with access to the connector's
allowed chats. Mutating commands (`/approve`, `/reject`, `/chat`)
additionally require the Telegram user ID (`message.from.id`) to be
linked to an OpsMender user. Admins create the mapping via:

```bash
curl -X POST https://<your-opsmender-url>/bot-connectors/<connector-id>/user-links \
  -H "Authorization: Bearer <admin-jwt>" \
  -H "Content-Type: application/json" \
  -d '{"platform_user_id": "12345678", "opsmender_user_id": "<opsmender-user-uuid>"}'
```

Linked users still need an OpsMender role of `admin` or `operator`, as shown
on the People page, to run any mutating command. Viewers are blocked with a
`role_denied` reply. A role change on People applies right away.
Unlinked users see a "not linked" reply that includes their Telegram
user ID for the admin to copy.

Admins can manage these mappings directly in the dashboard under
**Paging & On-call** > **Notification Channels** by clicking the **"Links"** button on the
Telegram connector. Alternatively, use the API:

```bash
curl -X POST https://<your-opsmender-url>/bot-connectors/<connector-id>/user-links \
  -H "Authorization: Bearer <admin-jwt>" \
  -H "Content-Type: application/json" \
  -d '{"platform_user_id": "12345678", "opsmender_user_id": "<opsmender-user-uuid>"}'
```

Set the Telegram webhook URL to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/telegram/webhook
```

When registering the webhook with Telegram, configure the secret token so Telegram sends `X-Telegram-Bot-Api-Secret-Token: <webhook_secret>` on each update.

### Signal

Signal uses the open-source `signal-cli-rest-api` bridge
(<https://github.com/bbernhard/signal-cli-rest-api>) as the gateway.
The same set of commands as Telegram is supported (`/incidents`,
`/incident`, `/sessions`, `/session`, `/approvals`, `/approve`,
`/reject`, `/chat`, `/help`).

Required connector credentials:

```text
service_url=http://<signal-cli-rest-api-host>:8080
bot_number=+15555550100         # the registered Signal service number
webhook_secret=<random-shared-secret>
```

Set the inbound webhook URL on your relay to:

```text
POST https://<your-opsmender-url>/bot-connectors/<connector-id>/signal/webhook
```

`signal-cli-rest-api` does not sign its own webhooks, so OpsMender expects an
intermediary (nginx, Caddy, or a small forwarder) to inject:

```text
X-OpsMender-Webhook-Secret: <webhook_secret>
```

Replies are delivered asynchronously through the bridge: Signal does
not support inline webhook responses. Every send is recorded in
`bot_action_audit` with `command = "notify:..."` or `"copilot_relay"`.

### WhatsApp (Meta Cloud API)

WhatsApp integration uses the official Meta Cloud API. The same set of
commands as Telegram is supported (`/incidents`, `/incident`,
`/sessions`, `/session`, `/approvals`, `/approve`, `/reject`,
`/chat`, `/help`).

Required connector credentials:

```text
access_token=<meta-system-user-token>
phone_number_id=<meta-phone-number-id>
verify_token=<random-shared-secret-for-meta-challenge>
app_secret=<meta-app-secret-for-hmac-verification>
```

Set the inbound webhook URL in the Meta App Dashboard to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/whatsapp/webhook
```

Ensure you select `messages` under **Webhook fields** in the Meta
configuration. OpsMender verifies every inbound request using HMAC-SHA256
signatures (`X-Hub-Signature-256`) against your `app_secret`.

Identity mapping (RBAC) works the same as Telegram: use the
**"Links"** button in the dashboard and use the user's phone number
(e.g., `15555550100`) as the platform user ID.

### Slack (Events API)

Slack integration uses the Slack Events API. Unlike outbound webhooks, the Slack Bot Connector supports interactive commands (`/incidents`, `/incident`, `/approvals`, etc.).

Required connector credentials:

```text
bot_token=xoxb-...          # Bot User OAuth Token
signing_secret=...          # App Credentials > Signing Secret
```

Set the **Request URL** in the Slack App Dashboard (under **Event Subscriptions**) to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/slack/webhook
```

Ensure you subscribe to the `message.channels` bot event. OpsMender verifies every inbound request using HMAC-SHA256 signatures (`X-Slack-Signature`) against your `signing_secret`.

If OpsMender has no public URL, a Slack Notification Channel can receive the card buttons and slash commands over Socket Mode instead (see [Slack as your paging surface](slack-paging-surface.md)). Messages to the bot through this Events API path are not read over the socket yet.

Incident cards: the channel card shows the same facts as the message text
(Service, Team, Org when set, Responder, Acknowledged by once someone has,
Escalation level once above 0) and a **View in OpsMender** button built from
`OPSMENDER_PUBLIC_URL`. With **verified Slack actions** enabled (Interactivity
Request URL `https://<your-opsmender-url>/bot/slack/interactions`), it also
carries Acknowledge, Resolve, Escalate and Start AI Session; Acknowledge is
left off once someone has acknowledged. After an Acknowledge, Resolve or
Escalate press OpsMender edits the card in place (`chat.update`) and answers
the person who tapped with an ephemeral message posted to the interaction's
`response_url`; Start AI Session leaves the card as it is. The `/ack` and
`/resolve` commands update the card the same way. A release, takeover,
assignment, reassignment, service move or reopen also edits the card in place
and posts nothing new.
See [Slack as your paging surface](slack-paging-surface.md).

Identity mapping (RBAC): Use the Slack User ID (e.g., `U0123456789`) as the platform user ID.

### Microsoft Teams (Workflows)

A Microsoft Teams (Workflows) Notification Channel posts an Adaptive Card to
a Teams channel or group chat for each incident change. In Teams, create a
workflow from the **Send webhook alerts to a channel** (or **... to a chat**)
template and copy the URL of its trigger, **When a Teams webhook request is
received**. In OpsMender, add a Microsoft Teams (Workflows) channel and paste
the URL; it is stored encrypted and never shown again. For a trigger limited
to your tenant, also fill in the optional Microsoft Entra tenant ID,
application (client) ID and client secret.

The card's buttons (Acknowledge, Resolve, Escalate, Start AI session) are
signed links to OpsMender's confirm page; the action runs after the person
signs in and confirms, once. View in OpsMender is on every card. The channel
takes the Respond lane only, posts at most 20 times in 5 minutes (a change
past that is held and posts later as one card per incident), gets no AI
session posts and is not a My Routing stage. Built and tested against a mocked
Workflows endpoint; not yet checked in a live Teams tenant. See
[Microsoft Teams](teams-paging-surface.md).

### Microsoft Teams (being rebuilt)

The older Microsoft Teams channel type sends nothing while the Teams bot is
being rebuilt: Microsoft lets an app post Teams chat messages through
Microsoft Graph only during a migration, card buttons that act inside Teams
need a bot, and the old Office 365 connector webhooks are retired.

The settings page does not add new channels of this type. Saved ones are kept
and stay editable, but **Check configuration** fails with the reason, there is
no **Send live test**, a saved Track lane is dropped the next time you save,
no card or message is posted on any lane, and native actions stay off. A
button on an old Teams card answers with the reason and changes nothing. Add
a Microsoft Teams (Workflows) channel instead.

### Discord (Interactions)

Discord integration uses the Interactions API (webhooks) for low-latency command handling and the Bot API for outbound notifications.

Discord Notification Channels support both **Respond** and **Track**. Track is
one-way shared status: OpsMender stores the posted message ID and edits that
same bot-authored message as the incident changes state.

Required connector credentials:

```text
bot_token=...               # Bot Token from Portal
public_key=...              # Application Public Key (hex string)
```

Set the **Interactions Endpoint URL** in the Discord Developer Portal to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/discord/webhook
```

OpsMender verifies every inbound interaction using Ed25519 signatures (`X-Signature-Ed25519`) against your `public_key`.

Enable **verified Discord actions** on the Notification Channel to render
Acknowledge, Resolve, Escalate, and Start AI Session buttons. OpsMender returns
an immediate ephemeral acknowledgement, then completes the signed interaction.
Repeated delivery of the same interaction ID is deduplicated.

The message headline is bold. With verified actions, the same facts as the
message text (Service, Team, Org when set, Responder, Acknowledged by once
someone has, Escalation level once above 0) also appear as inline embed fields,
shown as typed, above the footer that carries the incident id. After an
Acknowledge, Resolve or Escalate press, and after a release, takeover,
assignment, reassignment, service move or reopen, OpsMender edits the posted
message in place, and Acknowledge is
left off once someone has acknowledged. Start AI Session leaves the message as
it is. When the incident moves to another team, the message in a channel
limited to the team it left is edited one last time to say so, without its
buttons or embed fields.

Identity mapping (RBAC): Use the Discord User ID (e.g.,
`123456789012345678`) as the platform user ID and link it to an active
OpsMender Admin or Operator (the role shown on People). Unlinked users and
Viewer-role users are refused.

### Google Chat

Google Chat Notification Channels support **Respond** and **Track** as
outbound-only delivery. Configure the Chat app's service-account email and
private key, then set the destination resource name such as `spaces/AAAA...`.
The service-account fields are encrypted at rest.

Google Chat returns a durable message resource name. OpsMender stores it for
both Respond and Track delivery and patches that same message as the incident
changes state. The channel does not expose inbound commands or interactive
incident actions.

### Mattermost (Outgoing Webhooks)

Mattermost integration uses Outgoing Webhooks for inbound commands and the Mattermost API for outbound delivery.

Required connector credentials:

```text
bot_token=...               # Personal Access Token or Bot Token
service_url=https://...     # Your Mattermost instance URL
webhook_token=...           # The token generated by Mattermost for the outgoing webhook
```

Set the **Callback URLs** in the Mattermost Outgoing Webhook settings to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/mattermost/webhook
```

Ensure the **Content Type** is set to `application/x-www-form-urlencoded`.

Identity mapping (RBAC): Use the Mattermost User ID (e.g., `abc123xyz`) as the platform user ID.

### Matrix (Element)

Matrix integration uses the Client-Server API for outbound delivery and can receive inbound events via an App Service or custom webhook relay.

Required connector credentials:

```text
homeserver_url=https://...   # Your Matrix Homeserver URL
access_token=syt_...         # Bot account access token
webhook_secret=...           # Shared secret for inbound webhook verification
```

Set the inbound webhook URL on your Matrix relay/app-service to:

```text
POST https://<your-opsmender-url>/bot-connectors/<connector-id>/matrix/webhook
```

OpsMender expects an `Authorization: Bearer <webhook_secret>` header on inbound requests.

Identity mapping (RBAC): Use the Matrix User ID (e.g., `@user:matrix.org`) as the platform user ID.

### Feishu / Lark (Events)

Feishu integration uses the Events API v2. It supports automatic URL verification and tenant access token management.

Required connector credentials:

```text
app_id=cli_...              # App ID from Developer Console
app_secret=...              # App Secret
verification_token=...      # Event Subscriptions > Verification Token
```

Set the **Request URL** in the Feishu Developer Console (under **Event Subscriptions**) to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/feishu/webhook
```

Ensure you subscribe to the `im.message.receive_v1` event.

Identity mapping (RBAC): Use the Feishu Open ID (e.g., `ou_...`) as the platform user ID.

### DingTalk (Robot)

DingTalk integration uses Outgoing Robots for commands and the Robot Webhook API for notifications.

Required connector credentials:

```text
app_key=...                 # App Key (for API delivery)
app_secret=...              # App Secret (for signature verification)
```

Optional connector config:

```json
{
  "webhook_url": "https://oapi.dingtalk.com/robot/send?access_token=..."
}
```

If `webhook_url` is provided in the config, OpsMender will use it for all outbound delivery. Otherwise, it will use the App Key/Secret to fetch a token and use the standard Robot API.

Set the **POST URL** in the DingTalk Robot settings to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/dingtalk/webhook
```

Ensure you enable **Signature** verification in the robot settings using your `app_secret`.

Identity mapping (RBAC): Use the DingTalk Sender ID (e.g., `$...$`) as the platform user ID.

### WeCom (WeChat Work)

WeCom integration supports enterprise-grade secure messaging with AES-256-CBC encryption.

Required connector credentials:

```text
corpid=ww...                # Enterprise ID
corpsecret=...              # Agent Secret
agentid=...                 # Application Agent ID
token=...                   # Token for signature verification
encoding_aes_key=...        # AES Key for message decryption
```

Set the **URL** in the WeCom Management Console (under **Customer Service** or **Apps**) to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/wecom/webhook
```

OpsMender automatically handles the decryption and signature verification of the XML payloads.

Identity mapping (RBAC): Use the WeCom UserID (e.g., `Siddharth`) as the platform user ID.

### Weixin (WeChat Official Account)

Weixin integration supports standard Official Account message processing.

Required connector credentials:

```text
appid=wx...                 # Official Account AppID
appsecret=...               # AppSecret
token=...                   # Token for signature verification
```

Set the **URL** in the WeChat Official Platform settings to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/weixin/webhook
```

Identity mapping (RBAC): Use the Weixin OpenID (e.g., `o...`) as the platform user ID.

### SMS (Twilio)

SMS integration supports incident updates and simple command replies via Twilio.

Required connector credentials:

```text
account_sid=AC...           # Twilio Account SID
auth_token=...              # Twilio Auth Token
phone_number=+1...          # Your Twilio Phone Number
```

Required connector config:

```json
{
  "webhook_url": "https://<your-opsmender-url>/bot-connectors/<connector-id>/twilio/webhook"
}
```

Set the **A MESSAGE COMES IN** webhook in the Twilio Phone Number settings to the `webhook_url` above. OpsMender verifies every inbound SMS using Twilio's signature validation.

Identity mapping (RBAC): Use the sender's phone number (e.g., `+15550100`) as the platform user ID.

### Mailgun Email

The current email Notification Channel supports incident reporting, replies,
and outbound delivery through Mailgun. It is not a generic SMTP or IMAP
connector.

Required connector credentials:

```text
mailgun_api_key=key-...     # Mailgun API Key
mailgun_domain=mg...        # Mailgun Domain
from_email=opsmender@yourdomain.com # Sender address
```

Set up a **Route** in Mailgun to forward emails to:

```text
POST https://<your-opsmender-url>/bot-connectors/<connector-id>/email/webhook
```

OpsMender requires the Mailgun API key and rejects inbound requests that do not
include a valid Mailgun signature.

Identity mapping (RBAC): Use the sender's email address (e.g., `operator@company.com`) as the platform user ID.

### SMTP Email

Use **SMTP Email** for outbound incident notifications through a hosted SMTP
provider or an infrastructure relay. Configure the SMTP host/port, STARTTLS or
implicit TLS (or no transport upgrade for a trusted internal relay), optional
username/password, sender address, and default recipient.

SMTP Email is outbound-only: it does not support IMAP, inbound replies, user
identity mapping, or native incident actions. Connector-level SMTP settings are
separate from `OPSMENDER_SMTP_*`, which remains the account invite and
password-reset mail configuration.

### Home Assistant

Home Assistant integration allows OpsMender to push actionable notifications to your HASS dashboard and receive commands from HASS automations.

Required connector credentials:

```text
service_url=https://...     # Your HASS instance URL
access_token=...            # Long-Lived Access Token from HASS profile
webhook_secret=...          # Optional secret for inbound verification
```

Set the webhook URL in your HASS automation or REST command to:

```text
POST https://<your-opsmender-url>/bot-connectors/<connector-id>/homeassistant/webhook
```

Inbound payloads should include `action` or `message`.

Identity mapping (RBAC): Use the HASS User ID or the entity ID triggering the webhook as the platform user ID.

### BlueBubbles (iMessage)

BlueBubbles integration allows iMessage-based incident management.

Required connector credentials:

```text
server_url=https://...     # Your BlueBubbles Server URL
password=...               # BlueBubbles API Password
```

Set the Webhook URL in the BlueBubbles Server settings to:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/bluebubbles/webhook
```

Identity mapping (RBAC): Use the sender's phone number or Apple ID (e.g., `+15550123`) as the platform user ID.

## 3. Reports and email delivery

Viewer-facing delivery is report-based. Configure organization SMTP under
**Config**, then use **Reports** for CSV/PDF exports and scheduled stakeholder
email. Real-time incident status belongs to Track-lane Slack, Discord,
Google Chat, or EventBridge Notification Channels.

## 4. Docker Deployment Basics

If you are deploying OpsMender in a production environment, use the provided Dockerfiles.

- The repository includes a `docker-compose.yml` that orchestrates the backend (`fastapi`), frontend (`nextjs`), and the PostgreSQL database.
- **Environment Variables:** Ensure you map `DATABASE_URL` and your encryption keys (`OPSMENDER_SECRET_KEY`) securely.
- **Networking:** MCP servers can run as sidecar containers or standalone
  services, provided the OpsMender backend can reach them. They are optional
  for Services whose native integration connectors cover the required toolset.
