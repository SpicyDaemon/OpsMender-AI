This guide covers the core configuration and integration points for administrators managing the OpsMender AI (OpsMender) platform.

For authentication see two dedicated guides:

- **[Auth Guide](auth-guide.md)**: default email + admin-invite flow used by ~95% of self-hosted installs.
- **[Advanced Auth Guide](advanced-auth-guide.md)**: optional OIDC, SAML, and custom-domain login behavior for the single workspace.

For day-to-day user-lifecycle operations (invites, password resets, deactivation, soft delete, bootstrap admins, auth-method badges) see the [People Guide](people-guide.md).

## 1. Authentication overview

OpsMender ships **simple by default, enterprise-ready underneath**.

- **Default mode** (`OPSMENDER_ADVANCED_AUTH_ENABLED=false`): one workspace, email + admin invites, three roles (`admin` / `operator` / `viewer`), no org switcher in the TopBar. Full details in [Auth Guide](auth-guide.md).
- **Advanced auth** (`OPSMENDER_ADVANCED_AUTH_ENABLED=true`, or an already-configured provider): OIDC / SAML forms surface in **Settings -> Workspace**; custom domains can show the right login buttons before authentication. Full details in [Advanced Auth Guide](advanced-auth-guide.md).

Existing configured SSO/SAML providers keep working regardless of the flag: settings never silently disappear when the flag flips off (D-027 "settings never silently disappear" rule).

## 2. Runtime Configuration

You can manage runtime configurations via the **Config** tab in the dashboard.
These settings apply globally to the OpsMender instance.

Key configurations include:
- **Default Tier:** The workspace default shown in the sidebar. Each session
  still resolves its own tier from service, skill, and request precedence, so a
  Tier 1 approval can appear while the workspace default remains Tier 2.
- **Auto-Start Policies:** Conditions under which OpsMender will automatically start an AI session upon incident ingestion.
- **SLA Poller Defaults:** The non-AI Reliability checker that repeatedly probes HTTP/TCP targets. HTTP targets can treat exact codes, status classes (`2xx`), ranges (`200-299`), or expected error codes such as `404` as healthy.

### Monolith and distributed deployment

Monolith remains the default:

```dotenv
OPSMENDER_DEPLOYMENT_MODE=monolith
OPSMENDER_ENVIRONMENT=production
```

For separate API, worker, scheduler, and dispatcher processes, use
`docker/docker-compose.distributed.yml`. It assigns
`OPSMENDER_SERVICE_ROLE=api|worker|scheduler|dispatcher` per container. The API
is exposed on port 8000 and external webhook/callback ingress on dispatcher
port 8001. Both share Postgres and Redis. Existing installations using
`OPSMENDER_DEPLOYMENT_MODE=development|production` continue to run as
monoliths.

Any number of app instances behind a load balancer, or scheduler replicas in
distributed mode, may run at once: SLA polls, Escalation
Chains, personal notification steps, report schedules and the session queue
are each claimed per row before they run, and a claim lasts one interval, so
every job runs once across all processes and a process that dies mid-run
hands its job to another after that interval. SQLite serves one process.

An AI session runs in the app process that starts it, or, for a queued
session, in the process whose queue sweep admits it. Each process that runs
sessions (every monolith instance, each `uvicorn` worker, and a Tier 1
`opsmender run`) records itself in the database's `app_processes` table and
writes a heartbeat there every 15 seconds, with the database's clock, and
each session records the process that runs it. A starting, scaling or
rolling instance leaves the sessions the other instances run. When a process
shuts down in order it deletes its record, and its sessions that are still
running or waiting for an approval are stopped at once, at the next start or
by any instance's queue sweep (every 30 seconds by default). When one
crashes, its sessions are stopped once its heartbeat is 90 seconds old on
the database's clock, by an instance whose own heartbeats have come on time
for 90 seconds and whose last one is recent, measured on its own steady
clock and on the database's. So a database outage does not make live
instances stop each other's sessions, and neither do processes that slept
together on one host (a laptop, a suspended virtual machine): after waking,
a process judges nothing until it has written on time for 90 seconds again.
A process whose host slept, or was cut off from the database, for over 90
seconds is still judged gone by the instances on other hosts, as after a
crash, and so is a process on a woken host that cannot write its heartbeat
for 90 seconds, even by a process on its own host. The hosts' wall clocks
are never read. In distributed mode nothing is recorded or stopped this way.

SQLite, the standalone binary's default database, serves one app process. That
process takes incoming alerts one at a time, so identical alerts that arrive
together open one incident. Several app processes on one database, the
distributed roles included, need PostgreSQL.

## 3. Model Configuration

OpsMender supports multiple LLM providers. Navigate to **Models** in the sidebar (`/dashboard/models`) to configure them.

Supported providers:

| Provider | Notes |
|----------|-------|
| **Anthropic** | Claude models. Set `ANTHROPIC_API_KEY` in `.env`. |
| **OpenAI** | GPT models. Set `OPENAI_API_KEY` in `.env`. |
| **Azure OpenAI** | Azure-hosted OpenAI deployments. Requires `base_url` (your resource endpoint) and `api_version`. |
| **Qwen** | Alibaba Cloud Model Studio in its OpenAI-compatible mode. Set `DASHSCOPE_API_KEY` in `.env`. Connects to `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` (Singapore) unless the config's base URL names another Model Studio endpoint: `dashscope.aliyuncs.com` (Beijing), `dashscope-us.aliyuncs.com` (Virginia), `cn-hongkong.dashscope.aliyuncs.com` (Hong Kong) or a workspace endpoint under `maas.aliyuncs.com`. A key works only in the region it was created in. Default model `qwen-plus`. |
| **DeepSeek** | Set `DEEPSEEK_API_KEY` in `.env`. Connects to `https://api.deepseek.com`. Default model `deepseek-flash`. |
| **Kimi** | Moonshot AI. Set `MOONSHOT_API_KEY` in `.env`. Connects to `https://api.moonshot.ai/v1`; a key from the China platform needs the base URL `https://api.moonshot.cn/v1`. Default model `kimi-k3`. |
| **AWS Bedrock** | Uses the native AWS credential chain. Requires an AWS Region; optional AWS Profile name if you want a specific shared-config profile. No raw API key is stored in OpsMender. |
| **GCP Vertex AI** | Uses ADC. Requires a GCP Project and GCP Location. Supports `google/...`, `anthropic/...`, and `meta/...` publisher/model IDs so partner models stay explicit. |
| **Ollama** | Local runtime. Default `base_url` is `http://localhost:11434`. No API key required. |
| **LM Studio** | LM Studio's local server. Connects to `http://localhost:1234/v1` unless `LMSTUDIO_BASE_URL` in `.env` or the config's base URL names another address (from inside Docker Desktop, `http://host.docker.internal:1234/v1`). No API key required; a server with API token auth needs the token's variable listed in `OPSMENDER_MODEL_KEY_VARS`. Model IDs are whatever you loaded, so the form starts on the first model the server lists; with the server down the config still saves, with a warning. Default model `openai/gpt-oss-20b`. |
| **OpenAI-compatible** | Any OpenAI-API-shape endpoint: vLLM, llama.cpp, OpenRouter, Together, Groq, Fireworks, Anyscale, and most local OpenAI-shape runtimes. **Requires** `base_url`; API key is optional (some local endpoints accept any string or none). |

Per Sprint 62 design, OpsMender stores only the **environment variable name** for each provider's secret, never the raw value. Set the actual key in `.env` and reference it from the dashboard. Cloud providers use native credential discovery instead of long-lived pasted secrets: AWS Bedrock uses the AWS credential chain and GCP Vertex AI uses ADC.

The key field takes the variable's name: letters, digits and underscores, not starting with a digit. Anything else is refused and not stored. Some providers' keys are written like a name (for example `gsk_...`) and cannot be told apart, so put keys only in `.env`; a model config saved before v1.1.2 with a key in this field still shows it, so replace it with the variable's name. Only admins can send connection settings (a base URL, a key variable, an API version, a region, a profile, a project or a location) to model discovery (`GET /models`); every other role, and their API tokens, can list models only with the settings the server already has. Since v1.2 the key field also has to be the provider's own variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `AZURE_OPENAI_API_KEY`, `DASHSCOPE_API_KEY`, `DEEPSEEK_API_KEY`, `MOONSHOT_API_KEY`) or one the server operator lists in `OPSMENDER_MODEL_KEY_VARS` in `.env`; every key for an `openai_compatible` endpoint needs listing. The providers with a fixed host (`anthropic`, `openai`, `azure_openai`, `qwen`, `deepseek`, `kimi`) refuse a base URL anywhere else or one that is not `https://`; `qwen`, `deepseek` and `kimi` need no base URL at all, since they know their vendor's. The **New model config** form shows the Base URL field for providers that require one and for those with a default URL (Qwen, DeepSeek, Kimi and LM Studio), with that default as the placeholder; leave it blank to use the default, or enter another of the provider's endpoints, such as a Qwen or Kimi region. A proxy or gateway in front of one of them is an `openai_compatible` endpoint with its own listed key. A model config saved before v1.2 keeps working until it is edited.

To add a model config:

1. Click **New model config**.
2. Select your provider: only the fields that provider needs are shown (e.g. OpenAI-compatible shows Base URL; Azure OpenAI shows both Base URL and API Version; Bedrock shows AWS Region + optional AWS Profile; Vertex AI shows GCP Project + GCP Location).
3. For Bedrock, enter the AWS Region first, then click **Refresh Catalog** if you want the live Bedrock model list for that region/profile.
4. For Vertex AI, enter the GCP Project + Location first, then click **Refresh Catalog** if you want the live `google/...`, `anthropic/...`, and `meta/...` model suggestions for that project/location.
5. Pick a model from the discovered catalog, or click **Type manual model ID** if discovery is unavailable or the model isn't reported (e.g. a proxy that doesn't implement `/v1/models`).
6. Optionally set **Concurrent Sessions**. `0` means unlimited. When every
   response model is full, incident sessions enter the durable priority queue;
   ingest/triage classification does not consume these slots.

Capacity is enforced per saved model config. The cap is local to OpsMender, so it
does not protect a provider account's combined global limit if the same API key
is used elsewhere. Queue wait, approval hold,
extension warning, and scheduler sweep intervals are configured with
`OPSMENDER_SESSION_QUEUE_TTL_SECONDS`,
`OPSMENDER_APPROVAL_HOLD_TTL_SECONDS`,
`OPSMENDER_APPROVAL_EXTENSION_WARNING_SECONDS`, and
`OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS`.
`OPSMENDER_SESSION_FOLLOW_UP_ROUNDS` (default 1, from 0 to 3) sets how many
times a session plans again after its tool calls returned; each round is one
more model call. A later round runs reads that need no approval, and at
Tier 1 it may also ask an operator to approve a change (see the
[operator guide](operator-guide.md)).
6. Set **Concurrent Sessions** if the provider/model needs a per-workspace
   incident-response limit. `0` means unlimited. When a model is full,
   OpsMender tries the Service's next model, then the workspace
   default, then another active model. This cap does not apply to ingest/triage
   classification.
7. Save. Model discovery is cached for 60 seconds for local/proxy endpoints and 1 hour for cloud catalogs so the page stays snappy.

The Models page shows a provider as unavailable with the vendor's error when its model listing fails: a rejected or mistyped key for Qwen, DeepSeek, Kimi or an `openai_compatible` endpoint reads as an authentication failure, a refused connection or a timeout is named, and only an endpoint with no model listing (`/v1/models` answers 404, 405 or 501) keeps the typed model ID. The config still saves with a warning, so you can fix the key in `.env` afterwards.

## 4. MCP Servers and Skills

OpsMender uses the Model Context Protocol (MCP) to interact with your infrastructure. MCP servers and Skills are managed separately: MCP servers define the connection, while Skills define the allowed operations for that connection.

1. Go to **Config** > **MCP** to add or test an MCP server.
2. Provide the command or transport details for the MCP server (stdio, SSE, or HTTP).
   An MCP server's command, arguments, URL and environment values often hold
   credentials, so only admins see them. Everyone else, including an admin's
   Operator or Viewer API token, sees the server's name, transport, state and
   the environment variable names. The token is never shown again once
   saved. The page has no token field, and its **Import from JSON** does
   not read headers. The API sets the token (`token` in
   `PUT /mcp-servers/{id}`, which replaces the whole server: send its
   command, arguments, URL, environment values and `is_active` as well,
   since arguments and environment values left out are cleared and
   `is_active` left out turns the server on), and so does an
   `Authorization: Bearer` header in the mcp.json file, applied at a
   server start with `OPSMENDER_MCP_JSON_SYNC` on or by
   `opsmender mcp reload --apply`. A file entry replaces the server's
   fields in the same way, so give it the environment values too. With
   the sync on, a save from the page rewrites the file without the
   header, so put the header in place just before the start or the
   reload that applies it. A save from the page keeps the
   token, and after a URL change sends it to the new address; **Remove the
   stored token** in the server's edit dialog removes it. The token and
   the environment values are stored encrypted with the server's secret
   key, which `opsmender rotate-secrets` rotates
   ([Rotating the secret key](advanced-auth-guide.md#rotating-the-secret-key));
   values saved by an earlier release are encrypted when the server starts.
   If the key cannot open them, the server is left out of AI sessions, its
   test says why, the page marks it, and `opsmender doctor` and
   `opsmender check` name it: enter them again, or remove them from its
   edit dialog. A local
   (stdio) server receives PATH, the OS basics and the variables you list
   for it, nothing else, so name
   `KUBECONFIG`, `AWS_PROFILE` or any other variable the server needs. A
   server saved before v1.2 still receives every variable of the app until
   you save it again; the page says so next to it. A remote (SSE or HTTP)
   server's URL is followed through a redirect only within its own scheme,
   host and port; if the server answers from another URL, the test names
   it, and you enter that URL instead.
3. Go to **Skills** to import, edit, clone, or bind `SKILL.md` content to an MCP server.
4. Use tiers and Skill classifications together to control what OpsMender can execute.

## 5. External integrations

Open **Integrations** under Admin to configure external system connectors.
Choose a kind, optional self-hosted base URL, authentication type, credential
JSON, and adapter configuration JSON. Credentials are encrypted and
write-only. Use **Test** to record connection health; disable a connector to
remove its capabilities from incident sessions without deleting it. A
connector whose credential the provider rejects in three real calls in a row
reads error, and one saved with another address, kind, sign-in method or
credentials reads configured, as a new one does, until its next **Test**.

Integration actions reuse the normal Safety Tier, Skill Gate, Operator
Approval, and Tool Activity audit path. State-changing actions are not a bypass
around MCP governance.

Native connector coverage includes GitHub, GitLab, Bitbucket, Azure DevOps,
Jira, Confluence, ServiceNow, Linear, Notion, and Kubernetes.
Provider-specific setup examples appear directly below the base URL,
credentials, and configuration fields. Repository merges and Kubernetes
remediation are routed through Operator Approval.

## 6. Notification Channels

Workspace-level notification channels are managed under **Paging & On-call** > **Notification Channels**.

1. Click **Add Channel**.
2. Choose the platform (e.g., `telegram`, `slack`, `discord`, `mattermost`, `matrix`, `whatsapp`, `signal`, `lark`, `dingtalk`, `wecom`, `twilio`, `email`).
3. Add platform-specific connector settings as JSON.
4. Add credentials as `key=value` lines (e.g., `bot_token=...`).
5. Select allowed capabilities (e.g., `incident_lookup`, `session_status`, `approvals`, `notifications`).
6. Click **Check configuration** to validate the saved configuration (enabled,
   credentials, capabilities, destination, team scope, and native-action
   readiness are each graded pass/warn/fail), or **Send live test** to probe the
   provider connection and post a real test message to the channel's
   destination.

The older Microsoft Teams (`teams`) channel type sends nothing while the Teams
bot is being rebuilt. The settings page does not add new ones. Saved ones are
kept and stay editable, but they send nothing on any lane, their native
actions stay off, a saved Track lane is dropped the next time you save, there
is no **Send live test**, and **Check configuration** fails with the reason.

Microsoft Teams (Workflows) (`teams_workflows`) posts a new incident card to a
Teams channel or group chat when an incident is created, acknowledged,
escalated, resolved or reopened; ownership changes post nothing. Use a workflow made
from the **Send webhook alerts to a channel** template. Paste the workflow's
URL; it is stored encrypted and never shown again. The channel takes the
Respond lane only, posts at most 20 times in 5 minutes (a change past that is
held and posts later as one card per incident), and is not offered as a My
Routing stage. Its card buttons are signed action links (below). **Check
configuration** checks the URL, the optional Microsoft Entra fields,
`OPSMENDER_PUBLIC_URL`, recent posts and the days since the last post; **Send
live test** posts a small card. See [Microsoft Teams](teams-paging-surface.md).

Telegram webhook URL:

```text
https://<your-opsmender-url>/bot-connectors/<connector-id>/telegram/webhook
```

Configure Telegram to send the `X-Telegram-Bot-Api-Secret-Token` header with the same value as the connector's `webhook_secret`.

Supported Telegram commands:
- `/incidents`
- `/incident <incident-id>`
- `/sessions`
- `/session <session-id>`
- `/approvals`
- `/approve <approval-id>`
- `/reject <approval-id>`
- `/help`

### Signed action links

Some chat cards cannot carry buttons that act inside the chat; a Microsoft
Teams (Workflows) card, for one, can only open links. OpsMender signs one
link per incident action for such a card. The Microsoft Teams (Workflows)
card is the first card that carries them (see
[Microsoft Teams](teams-paging-surface.md)). A link opens a confirm page in
OpsMender:

- Opening a link changes nothing. Link scanners in mail and chat follow links,
  so the action waits for the person to press **Confirm**.
- The person must sign in first (password, MFA or SSO, and a forced password
  change); afterwards they come back to the confirm page. The page shows the
  incident, the action and the Notification Channel the link belongs to.
- The action runs once, under the signed-in person's role, with the same
  checks as a chat button: a Viewer cannot act, and only an Admin, a member of
  the incident's team or someone its Escalation Chain paged can acknowledge.
  A refusal for the person's role or team leaves the link usable by someone
  who may act.
- A used or expired link, a tampered link, a link from another org and a link
  from a Notification Channel that is turned off are refused, and the page
  says why. An expired link still points at its incident.
- The audit log (**Activity**) records every attempt as an **Action link**
  entry: the action, the incident, the channel, the person, and the result or
  the reason it was refused.
- A link lasts a day by default. Set `OPSMENDER_ACTION_LINK_TTL_MINUTES`
  (5 minutes to 7 days) to change it. The token rides in the URL fragment, so
  it never reaches a server or proxy log, and it is signed with a key derived
  from `OPSMENDER_JWT_SECRET`, so rotating that secret also ends every link.

## 7. Email and incident reports

Configure **Config → Email / SMTP** first. The same organization SMTP server
powers invitations, password resets, test messages, and scheduled reports.
Then open **Reports** to download CSV/PDF incident metrics or create weekly,
monthly, and quarterly recipient schedules. A schedule keeps its day and local
time in the time zone of the browser that saved it: a monthly report for the
31st runs on the last day of shorter months and returns to the 31st, and a
09:00 report stays at 09:00 when the clocks change.

## 8. Audit retention and archive

Tool output is masked for recognized credential patterns and secret fields,
including literal password values in Kubernetes environment entries. In text,
a value of 8 or more characters is masked after a secret's name such as
`DB_PASSWORD=`, one with a number (`DB_PASSWORD2=`), a name that ends in
`_PASS` in capitals (`DB_PASS=`), `SECRET_KEY_BASE`, `FERNET_KEY` or
`ENCRYPTION_KEY`; after a flag (`--password value`, not help text such as
`--token string`); as a URL's password (`postgres://app:...@db`); and as a
quoted JSON field under these newer names or `SECRET_KEY`. As a dict's key or
an environment entry's name, the newer names and `SECRET_KEY` mask a string
value of 8 or more characters. After the newer names and flags, a value that
is plainly a reference or a resource name (`${...}`, `arn:...`,
`projects/...`) is kept. OpsMender
checks the serialized result against a 64 KiB limit. Oversized output is
replaced with a marker that records the original size. Operators and admins can
read protected tool results in Activity, CSV exports, and live sessions.
Viewers can follow audit and live tool activity with result bodies hidden.

Activity and CSV exports also apply these protections when reading older tool
results. Existing audit rows and archives are retained as written.

Audit entries are retained in Postgres for 90 days by default. A dedicated job
runs daily at 02:00 UTC. With archival disabled, expired rows are pruned
directly. With archival enabled, OpsMender first writes gzip-compressed JSONL
objects to S3-compatible storage and deletes only rows whose upload succeeds.

Configure the global fallback in `.env`:

```dotenv
AUDIT_RETENTION_DAYS=90
AUDIT_ARCHIVE_ENABLED=true
AUDIT_ARCHIVE_S3_BUCKET=opsmender-audit
AUDIT_ARCHIVE_S3_PREFIX=audit/
# Optional for non-AWS S3-compatible storage:
AUDIT_ARCHIVE_S3_ENDPOINT_URL=https://objects.example.com
# Optional when the normal AWS credential chain is not used:
AUDIT_ARCHIVE_AWS_ACCESS_KEY_ID=...
AUDIT_ARCHIVE_AWS_ACCESS_KEY_SECRET=...
```

Objects are named `{prefix}{YYYY-MM-DD}.jsonl.gz` using each audit entry's UTC
date. Per-workspace `audit_entries` settings under **Config → Storage &
retention** override `AUDIT_RETENTION_DAYS`; disabling that category prevents
both archival and pruning for the workspace.

## 9. Alert Intake

To ingest incidents automatically from external tools (e.g., Datadog, CloudWatch, or generic webhook senders), create a service and use the Services area as the home for Alert Intake / Service Webhook setup.

1. Go to **Paging & On-call** > **Services**.
2. Create or open the service that owns the alerts.
3. Creating the service shows its intake URL once: copy it into your monitor
   then. The URL carries an unguessable secret, so monitors can POST alerts
   without an API-key header. OpsMender stores only a hash of that secret, so
   it can't show the URL again; the service list shows a masked hint to admins
   and operators.
4. Lost the URL, or think it leaked? Open the service and choose **Rotate
   URL**. The old URL stops working at once, so update every monitor that
   posts to it. A service without a URL gets one the same way (**Create
   URL**).
5. Existing intake tokens are listed in the **Alert Intake** section of the Config page (`/dashboard/config`), where a token can be revoked.

Deleting a service revokes its intake URL, and so does revoking the URL's
token in the Alert Intake section of the Config page (rotate to get a new one). A token that has
received alerts can be revoked but not deleted, because its delivery log is
kept as an audit record. The access log shows only the first eight
characters of an intake URL's secret.
