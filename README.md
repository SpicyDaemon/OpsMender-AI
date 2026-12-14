# OpsMender AI

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![Node 24+](https://img.shields.io/badge/node-24%2B-339933.svg)](https://nodejs.org/)
[![Release](https://img.shields.io/github/v/release/SpicyDaemon/OpsMender-AI?include_prereleases&sort=semver)](https://github.com/SpicyDaemon/OpsMender-AI/releases)

> Incident response you run on your own servers. Track incidents, page the right people, and let an AI agent investigate and fix things within limits you set in code.

📚 **[Wiki](docs/wiki/README.md)** · 🌐 **[Website](https://spicydaemon.github.io/OpsMender-AI/)** · 🤝 **[Contributing](CONTRIBUTING.md)**

---

## What it is

OpsMender is an open source incident response platform for engineering teams.
You install it on your own infrastructure, invite your on call operators,
connect a model, and point your monitoring at it.

You bring the model. There is no OpsMender model and no inference bill from us:
you connect an account you already have, the key stays in your server's
environment, and prompts go from your server straight to the provider you
picked. Run Ollama and nothing leaves the machine. See
[bring your own model](#bring-your-own-model).

When an incident comes in, OpsMender pages the right people through escalation
chains and rosters. An operator can start an AI session on the incident. The
agent reaches your systems through [MCP](https://modelcontextprotocol.io)
servers you provide or through [native integration connectors](#native-integration-connectors),
and it can only do what a skill file and a three tier autonomy policy allow.

The tier gate lives in the backend. It checks every tool call before it runs.
The model cannot reason its way past it, and anything the skill does not name
is denied.

Every incident follows the same loop: alert, investigate, acknowledge, fix,
resolve. A full audit trail and a postmortem draft come out the other end.

Start simple: one workspace, email and password, admin invites. OIDC, SAML,
and TOTP are there when you need them.

## Screenshots

| Incident command center | Live AI session |
| --- | --- |
| ![Incidents list with severity, status, owner, and AI session columns](site/public/screenshots/incidents-list.png) | ![Live AI session detail with workflow state, approvals, and tool activity](site/public/screenshots/live-session-detail.png) |
| Prioritize, assign, combine, and start AI help from the incidents list. | Watch the agent workflow, operator controls, memory, chat, and tool activity in one place. |

| Approval inbox | Settings |
| --- | --- |
| ![Pending approvals inbox with request context and approve or reject actions](site/public/screenshots/approvals-pending.png) | ![Settings page with session workflow, models, notifications, and workspace controls](site/public/screenshots/settings.png) |
| Review Tier 1 actions with context before anything runs. | Configure workspace policy, session workflow, notifications, models, and guardrails. |

The gallery uses one clean demo seed with reserved example addresses. See
[screenshot capture instructions](site/public/screenshots/SCREENSHOTS.md) to
reproduce all 13 images, including the Tier 1 approval view.

**AI autonomy tiers**: the tier gate is enforced in code. Set the default per workspace and override it per session.

| Tier 0 · Autonomous | Tier 1 · Approval Required (default for a new session) | Tier 2 · Advisory (workspace default) |
| --- | --- | --- |
| ![Tier 0 session after autonomously restarting a deployment and verifying recovery](site/public/screenshots/tier-0.png) | ![Tier 1 approval inbox with a proposed rollout restart awaiting an operator](site/public/screenshots/tier-1.png) | ![Tier 2 session completing read-only database analysis with recommendations](site/public/screenshots/tier-2.png) |
| **Executed autonomously:** restarted the unhealthy deployment, verified recovery, and recorded its compensating inverse. | **Paused for approval:** completed diagnosis, proposed a reversible write, and ran nothing until an operator decides. | **Advised only:** ran read-only diagnostics and delivered a change-window plan without altering infrastructure. |

## Features

- **Three-tier AI autonomy**: Tier 0 Autonomous (sandbox + time limits + auto-rollback), Tier 1 Approval-Required (the default for a new session), Tier 2 Advisory-Only (the workspace default).
- **Programmatic tier gate**: enforced in code before any tool runs; not prompt-bypassable.
- **MCP-first + native integrations**: operator-provided MCP servers remain the
  general execution path; encrypted connectors add capability-scoped tools for
  source control, tickets, docs, observability, and infrastructure.
- **[Bring your own model](#bring-your-own-model)**: Anthropic, OpenAI, Azure
  OpenAI, Bedrock, Vertex AI, Qwen, DeepSeek, Kimi, Ollama, LM Studio, or any
  OpenAI compatible endpoint. Keys stay in your server's environment
  (OpsMender saves only the variable name) and requests go straight from your
  server to the provider. No OpsMender model, no inference bill from us.
- **Org-owned skills**: bind `SKILL.md` policy to an MCP server or native
  integration connector so every discovered operation has explicit T0/T1/T2
  behavior plus active-tier operating instructions. Unknown operations fail
  closed.
- **Incident management**: P0-P3 priority, dedup, **combine/merge**, escalation chains, rosters + a team **On Call Schedule** (timezone-aware shifts, click-a-person coverage overrides), maintenance windows.
- **Similar alert grouping**: optional per-service grouping folds similar alerts into the open incident instead of paging again; automatic flapping detection suppresses repeat pages during fire/clear storms (**P0 always pages**).
- **On-call paging**: verified Slack and Discord incident actions,
  plus Email / SMS / Voice Call delivery and per-incident channels; the voice
  IVR keypad does 1 acknowledge / 2 escalate / 3 resolve. Reopening a resolved
  paging incident starts a new round; taking an owned incident requests its
  owner's consent, with a reasoned force option for admins and teammates.
  A misrouted incident can be reassigned to the right team, whose Escalation
  Chain then pages, and up to three extra responders can be asked to help.
  A Microsoft Teams (Workflows) channel receives incident cards whose
  buttons open OpsMender to confirm; the older Teams bot channel sends
  nothing while it is rebuilt.
- **Shared incident tracking**: update-in-place Slack, Discord, and Google
  Chat status, and versioned AWS EventBridge lifecycle events.
- **Incident reporting**: on-demand CSV/PDF metrics plus scheduled
  weekly/monthly/quarterly email reports from organization SMTP.
- **Operational analytics**: read-only **Noise** (alert volume, reduction ratio,
  noisiest services) and **Response** (MTTA/MTTR trends by service and priority)
  dashboards, each with CSV export.
- **[Native integration connectors](#native-integration-connectors)**: 26 kinds
  covering source control, tickets, docs, CI/CD, infrastructure, and
  observability. Typed capabilities rather than raw API access, encrypted auth,
  guided per-provider setup fields, self-hosted API URLs where applicable, and
  approval-locked merges.
- **Bi-directional ticket state**: linked Jira and ServiceNow tickets mirror
  mapped incident status in both directions through non-blocking outbound jobs
  and signed inbound webhooks.
- **CI/CD integrations**: Jenkins, CircleCI, and Azure Pipelines expose build,
  job, pipeline, and run status while triggers remain approval-gated.
- **Infrastructure automation**: Terraform Cloud, Argo CD, and Ansible
  Automation expose workspace, run, application, diff, template, and job
  context; every plan/apply, sync/rollback, or launch requires approval.
- **Kubernetes context and remediation**: encrypted API access for pods,
  events, logs, and deployments; rollout restarts and pod deletion remain
  approval-gated.
- **Inbox**: per-user 🔔 bell notification feed with live updates, deep links, per-category mute, and Inbox quiet hours.
- **Universal alert ingest**: native Sentry, New Relic, Splunk, Rollbar,
  BugSnag, Elastic/OpenSearch, Honeycomb, Dynatrace, AppDynamics, Loki, and
  cloud-monitor parsing plus auto-learned JSON webhooks. SNS-wrapped CloudWatch
  alarms follow the same alarm/recovery lifecycle, and cross-service provider
  collisions surface an informational notice to the receiving team.
- **AI incident memory**: lessons from past incidents injected into the agent's prompt; advisory, workspace-scoped, operator-curated.
- **Reliability / SLA**: HTTP/TCP uptime checks, response-time history, SLO-breach recommendations.
- **Audit everything**: tool calls, approval decisions, tier overrides, and
  workspace configuration changes appear in Activity. Configuration entries
  identify the actor and changed entity with a redacted before/after summary.
- **Supply-chain security baseline**: CycloneDX SBOM generation, high/critical
  container scanning, CodeQL, Dependabot, and digest-only image-signing
  guidance are included for self-hosted security review.
- **RBAC + workspace auth**: Admin / Operator / Viewer, local accounts, optional OIDC/SAML, custom domains, and workspace-scoped data boundaries.
- **Named API tokens**: revocable, role-scoped bearer tokens for REST API automation without a human session.
- **Local-account MFA**: encrypted TOTP enrollment, one-time recovery codes,
  and optional organization-wide enforcement.
- **Dashboard**: Next.js console with a `Cmd/Ctrl-K` command palette.

## Architecture

```mermaid
flowchart LR
  subgraph SRC["Alert sources"]
    MON["Monitoring / APM<br/>Sentry · New Relic · Splunk · CloudWatch · more"]
  end
  OP(["Operators"])

  MON -->|"JSON webhook + ingest token"| ING["Ingest adapters<br/>dedup · rate-limit"]
  OP -->|"manual / fire-test"| API
  ING --> API["FastAPI backend<br/>REST + WebSocket"]

  API --> DB[("PostgreSQL / SQLite")]
  API --> PAGE["Paging engine<br/>escalation · rosters"]
  PAGE --> NOTIF["Notification channels<br/>Slack · Discord · Email · SMS"]
  API --> AGENT["LangGraph agent<br/>observe→diagnose→plan→tier_gate→execute→verify→summarize"]
  AGENT -->|"audited tool calls"| MCP["MCP servers<br/>your infrastructure"]
  AGENT -->|"tier-gated internal tools"| INT["Integration connectors<br/>encrypted auth · self-host base URLs"]
  AGENT --> MEM[("AI incident memory")]
  API --> SLA["SLA poller<br/>uptime · latency"]
  UI["Next.js dashboard"] <--> API
  NOTIF <--> OP
```

- **Backend** (`backend/`): FastAPI + async SQLAlchemy, the LangGraph workflow, the MCP client/pool, the tier gate, paging engine, SLA poller, and audit log. Alembic migrations run on startup.
- **Frontend** (`frontend/`): Next.js (React 19 + Tailwind 4) built as a **static export** and served by the backend on the same origin.
- **CLI** (`cli/`): `opsmender serve | check | run | config | approvals | audit | doctor | rotate-secrets`.
- **Database**: SQLite for local dev (zero-config), PostgreSQL 16+ for production.

## How it works: incident lifecycle

```mermaid
flowchart TD
  A["Alert fires<br/>(ingest / manual / fire-test)"] --> D{"Dedup<br/>source + external_id"}
  D -->|duplicate| U["Update existing incident"]
  D -->|new| P["Resolve priority &amp; paging (P0-P3)"]
  P --> ES["Start escalation chain"]
  P --> T{"Autonomy tier"}
  T -->|"Tier 0"| S0["AI session auto-starts on creation"]
  T -->|"Tier 1 / 2"| AW["AI session starts after acknowledge"]
  ES --> ACK["Operator acknowledges"]
  ACK --> FIX{"Fix path"}
  S0 --> FIX
  AW --> FIX
  FIX -->|"Tier 0"| EX["AI executes<br/>sandbox · time-limit · auto-rollback"]
  FIX -->|"Tier 1"| AP["AI proposes → operator approves destructive"]
  FIX -->|"Tier 2"| MAN["AI advises → operator executes"]
  EX --> R["Resolve"]
  AP --> R
  MAN --> R
  R --> PM["Postmortem + memory candidates"]
  PM --> MEM[("AI incident memory")]
```

Resolved sessions feed a continuous memory loop: validated lessons are
immediately recallable in later sessions, with no approval or hidden state.
Memories compact independently per service after the 50-memory threshold.
Admins can manage every memory; operators can edit/delete memories owned by
their teams, including confirmed bulk deletion from the Memories table.
Resolved is the final incident status. The Incidents table provides
selection-driven Actions for confirmed resolve, reopen, combine, and
admin-only permanent deletion.

## Quickstart (5 minutes)

Requires [Docker](https://docs.docker.com/get-docker/) with Compose.

```bash
git clone https://github.com/SpicyDaemon/OpsMender-AI.git
cd OpsMender-AI
cp .env.example .env          # dev defaults work as-is
docker compose -f docker/docker-compose.yml up --build
```

Open **http://localhost:8000** and sign in with **`admin` / `admin123`** (development only).

```bash
# stop
docker compose -f docker/docker-compose.yml down
# stop + wipe the database
docker compose -f docker/docker-compose.yml down -v
```

## Development setup

Requires **Python 3.12+**, **Node 24+**, and [`uv`](https://docs.astral.sh/uv/).

```bash
# Backend: SQLite, auto-migrates, seeds admin/admin123, serves the built UI on :8000
uv sync --dev
uv run python scripts/dev_server.py

# Frontend: hot-reloading dev server on :3000, proxies the API to :8000
cd frontend && npm install && npm run dev
```

Tests:

```bash
uv run python -m pytest -q          # backend (SQLite, no Postgres needed)
cd frontend && npm test             # frontend (vitest)
cd frontend && npm run build        # production build must stay clean
```

End-to-end **manual-QA walkthrough** (drives the real UI in a browser and reports per-step pass/fail): see **[`qa/README.md`](qa/README.md)**.

## Production setup

### Docker Compose (recommended)

Set production values in `.env`, then bring it up detached:

```dotenv
OPSMENDER_DEPLOYMENT_MODE=monolith
OPSMENDER_ENVIRONMENT=production
OPSMENDER_JWT_SECRET=<64+ random chars>      # e.g. openssl rand -hex 32
OPSMENDER_BOOTSTRAP_ADMIN_EMAIL=you@example.com
OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD=<strong password>
OPSMENDER_PUBLIC_BASE_URL=https://opsmender.example.com
# Defaults to the bundled Postgres; point at RDS/Cloud SQL/etc. to use your own:
OPSMENDER_DATABASE_URL=postgresql+asyncpg://opsmender:opsmender@db:5432/opsmender
```

```bash
docker compose -f docker/docker-compose.yml up --build -d
```

Platform-neutral probes are available on the application port:

- `GET /health/live` reports whether the process is running and never touches
  PostgreSQL or optional integrations.
- `GET /health/ready` reports readiness to receive traffic and requires a
  reachable PostgreSQL database at the current Alembic revision.
- `GET /health` remains a backward-compatible alias of `/health/live`.

Production mode **refuses to start** with a placeholder JWT secret, a missing or
non-PostgreSQL database URL, a known weak bootstrap password, or an invalid
autonomy tier. It warns without blocking when CORS is wildcarded, the public
base URL is unset, or interactive API docs are enabled. Put a TLS-terminating
proxy (nginx, Caddy, Cloudflare) in front of port 8000.

When something does not work, run the doctor where the server runs. It checks
the configuration, the database and its schema, and shows the recent warnings
and errors from the server's log file (see
[Troubleshooting](docs/wiki/troubleshooting.md#start-with-the-doctor)):

```bash
docker compose -f docker/docker-compose.yml exec app python -m cli.opsmender doctor
```

### Standalone binary

Download the Linux/Windows binary (with `.sha256`) from [**Releases**](https://github.com/SpicyDaemon/OpsMender-AI/releases), or build it with `bash scripts/build_binary.sh`. It bundles the Python runtime, the static frontend, migrations, and skills (Node.js is **not** bundled, install `node`/`npx` if your MCP servers need it).

For a quick local evaluation, run the binary with no database configuration:

```bash
./opsmender serve
```

This creates `./opsmender.db` with SQLite, starts the dashboard on
**http://localhost:8000**, and uses the development-only `admin` / `admin123`
login on a new database. SQLite is for local evaluation only. **PostgreSQL is
required for production.** On SQLite the app takes incoming alerts one at a
time inside its process, so identical alerts that arrive together open one
incident; run one app process per SQLite database, since several processes
need PostgreSQL.

For production, configure PostgreSQL and the required security settings:

```bash
OPSMENDER_DEPLOYMENT_MODE=monolith \
OPSMENDER_ENVIRONMENT=production \
OPSMENDER_JWT_SECRET=$(openssl rand -hex 32) \
OPSMENDER_DATABASE_URL=postgresql+asyncpg://user:pw@host/opsmender \
OPSMENDER_BOOTSTRAP_ADMIN_EMAIL=you@example.com \
OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD='<strong password>' \
./opsmender serve
```

<details>
<summary><b>Kubernetes &amp; cloud</b></summary>

- **Helm**: `deploy/helm/opsmender` (auto-generates the JWT secret, supports an external Postgres, Ingress + TLS).
- **Cloud IaC**: `deploy/cloud/`: AWS ECS Fargate, Azure Container Apps, GCP Cloud Run, OCI Container Instances.

</details>

### Upgrading

Read the release's CHANGELOG entries before you upgrade. When one says to
stop every process of the earlier release first, the release changes how
stored values are read, and the two releases must not run at the same time.
The first such release stores MCP server tokens and environment values
encrypted ([MCP server tokens and environment values](docs/wiki/advanced-auth-guide.md#mcp-server-tokens-and-environment-values)).
For such a release:

- Stop every process of the earlier release (every role of a distributed
  deployment, every replica, and any `opsmender` command of it still
  running) before the new release's server or `api` role starts.
- Do not edit MCP servers until every process runs the new release. With
  `OPSMENDER_MCP_JSON_SYNC` on, an edit from an earlier process writes
  `mcp.json` without any server's environment values. The next start of
  the new release's single process or `api` role that has the sync on and
  reads the same file removes the stored environment values of every
  server in the file whose entry has none; tokens are kept.

If both releases run at once, then until the last process of the earlier
release stops, MCP servers used from an earlier process connect without
their token and environment values, and an MCP server edited meanwhile can
lose the edit: a token or environment cleared from an earlier process comes
back, and a token saved from one can be overwritten. Apart from those edits
and the `mcp.json` case above, nothing stored before the upgrade is lost:
once only the new release runs, every MCP server connects with its stored
values again. The app is unavailable while no process runs.

Docker Compose, after fetching the new release (build first, so the app is
down only while it starts):

```bash
docker compose -f docker/docker-compose.yml build app
docker compose -f docker/docker-compose.yml stop app
docker compose -f docker/docker-compose.yml up -d
```

The distributed Compose file: stop all four roles together (`db` and
`redis` keep running). Without that, Compose replaces the services one at
a time, and earlier roles can run beside the new `api`:

```bash
docker compose -f docker/docker-compose.distributed.yml build
docker compose -f docker/docker-compose.distributed.yml stop api worker scheduler dispatcher
docker compose -f docker/docker-compose.distributed.yml up -d
```

These Compose steps have not been run as an upgrade.

The standalone binary or a run from source: stop every server process of
the earlier release and let it exit before starting the new one. With
several processes behind a load balancer, stop them all first, not one at
a time.

Helm and the ECS, Container Apps and Cloud Run recipes start the new
release beside the old one by default; the OCI recipe replaces its single
instance. Their notes say what to do:
[Helm](deploy/helm/opsmender/README.md#a-release-that-changes-how-stored-values-are-read),
[AWS ECS](deploy/cloud/aws-ecs/README.md#a-release-that-changes-how-stored-values-are-read),
[Azure Container Apps](deploy/cloud/azure-containerapps/README.md#a-release-that-changes-how-stored-values-are-read),
[GCP Cloud Run](deploy/cloud/gcp-cloud-run/README.md#a-release-that-changes-how-stored-values-are-read),
[OCI Container Instances](deploy/cloud/oci-container-instances/README.md#a-release-that-changes-how-stored-values-are-read).

## Configuration

All configuration is via environment variables; [`.env.example`](.env.example) documents every option. The essentials:

| Variable | Prod | Default | Purpose |
|---|---|---|---|
| `OPSMENDER_DEPLOYMENT_MODE` | ✅ | `monolith` | `monolith` or `distributed`; legacy `development`/`production` select monolith. |
| `OPSMENDER_ENVIRONMENT` | ✅ | `production` | `development` permits local defaults; `production` enforces startup guards. |
| `OPSMENDER_SERVICE_ROLE` | Distributed | `api` | `api`, `worker`, `scheduler`, or `dispatcher`. |
| `OPSMENDER_JWT_SECRET` | ✅ | None | Session-token signing key (64+ random chars). |
| `OPSMENDER_DATABASE_URL` | ✅ | SQLite file | `postgresql+asyncpg://…` for production. |
| `OPSMENDER_BOOTSTRAP_ADMIN_EMAIL` / `…_PASSWORD` | ✅ | `admin`/`admin123` (dev) | First admin account. |
| `OPSMENDER_PUBLIC_BASE_URL` | ➕ | None | Base URL for invite / reset links. |
| `OPSMENDER_TIER` | ➕ | `2` | Default AI autonomy tier (`0`/`1`/`2`). |
| `OPSMENDER_TWILIO_ACCOUNT_SID` / `…_AUTH_TOKEN` / `…_FROM_NUMBER` | ➕ | None | Optional Voice/SMS bootstrap; Settings -> Voice & SMS calling overrides env values. |
| `OPSMENDER_TWILIO_VOICE_FROM_NUMBER` | ➕ | SMS number | Optional dedicated Voice Call number. |
| `OPSMENDER_TWILIO_VOICE_STATUS_CALLBACK_URL` | ➕ | None | Optional provider status callback URL for Voice Call delivery. |
| `OPSMENDER_CONNECTOR_ALLOW_HTTP` | ➕ | `false` | Lets integration connectors use plain `http://` addresses (a lab or a trusted network). Off: a connector address must use https, and an existing `http://` connector stops working until it moves to https or this is set. |
| `AUDIT_RETENTION_DAYS` | ➕ | `90` | Hot audit-entry retention before pruning or archival. |
| `AUDIT_ARCHIVE_ENABLED` | ➕ | `false` | Archive expired audit entries to S3-compatible storage before deletion. |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / … | ➕ | None | Only for the model providers you enable. |

For the four-process topology:

```bash
docker compose -f docker/docker-compose.distributed.yml up --build -d
```

The API is exposed on port 8000. External incident/chat callback ingress is
exposed by the dispatcher on port 8001; route those webhook paths there.

<details>
<summary><b>First-login checklist (production)</b></summary>

1. **Models** (`/dashboard/models`): add a model, optionally cap concurrent
   incident sessions (`0` = unlimited), set a default, and run **Test connection**.
2. **Infrastructure tools**: connect an MCP server
   (`/dashboard/mcp-servers`) and/or an encrypted native integration
   (`/dashboard/integrations`). A service may use either source.
3. **Skills** (`/dashboard/skills`): create or import a `SKILL.md`, bind it to
   an MCP server or native integration, and review its per-tier operation
   policy.
4. **Services / Teams / Rosters / Escalation** (`/dashboard/paging/*`): define routing and on-call.
5. **On Call Schedule** (`/dashboard/on-call-schedule`): see who's on call per level, replace coverage, and view shifts in any time zone.
6. **Notification channels** (`/dashboard/paging/notifications`): Slack /
   Discord / Microsoft Teams (Workflows) / Email / SMS / Voice Call. The
   older Teams bot channel sends nothing while it is rebuilt.
7. **Voice & SMS calling** (`/dashboard/config`): optional phone/SMS delivery settings; env variables can bootstrap, saved Settings values win.
8. **People** (`/dashboard/people`): invite operators (Admin / Operator / Viewer).
9. **Tier** (`/dashboard/config`): default is `2` (advisory); raise to `1`/`0` when ready.

</details>

Before an incident is human-handled, if every configured incident-response
model is full, OpsMender keeps the AI session in a durable priority queue (P0
first, FIFO within a priority) while human paging continues normally.
Acknowledgment cancels delayed queued work. Operators can cancel a queued
session or explicitly force a start; force is a soft, audited cap override and
still counts toward occupancy. Queue and approval-hold TTLs are configurable
in `.env.example`.

Signup is email-first; OpsMender derives a display username when public
registration is open. Admin invites expire after 72 hours and support resend
and revoke. After sign-in, dashboard URLs use plain `/dashboard/...` routes for
the single workspace. The login page can switch to OIDC or SAML after the email
field identifies a configured workspace domain.
Local accounts can enable TOTP from **Profile & Settings**. Admins can require
MFA for the active organization; recovery codes are shown once and stored only
as bcrypt hashes.

## Bring your own model

OpsMender does not ship a model and does not resell inference. Point it at an
account you already have. The API key stays in your server's environment (a
model config saves only the name of the variable that holds it), requests go
directly from your server to the provider, and nothing routes through us.

![Anthropic](https://img.shields.io/badge/Anthropic-D97757?style=for-the-badge&logo=anthropic&logoColor=white) ![OpenAI](https://img.shields.io/badge/OpenAI-412991?style=for-the-badge) ![Azure OpenAI](https://img.shields.io/badge/Azure%20OpenAI-0078D7?style=for-the-badge) ![AWS Bedrock](https://img.shields.io/badge/AWS%20Bedrock-FF9900?style=for-the-badge) ![Vertex AI](https://img.shields.io/badge/Vertex%20AI-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white) ![Qwen](https://img.shields.io/badge/Qwen-6950EF?style=for-the-badge) ![DeepSeek](https://img.shields.io/badge/DeepSeek-4D6BFE?style=for-the-badge) ![Kimi](https://img.shields.io/badge/Kimi-000000?style=for-the-badge) ![Ollama](https://img.shields.io/badge/Ollama-000000?style=for-the-badge&logo=ollama&logoColor=white) ![LM Studio](https://img.shields.io/badge/LM%20Studio-7A5CF5?style=for-the-badge) ![OpenAI compatible](https://img.shields.io/badge/OpenAI%20compatible-475569?style=for-the-badge)

Ollama and LM Studio run the model on your own hardware, so with a local model
plus local MCP servers no part of an incident ever leaves your network.

Each service can narrow the list an operator may pick from for a session, and
the workspace default is always available. Provider keys are the only model
configuration in `.env`; everything else is set in the admin UI and can be
changed without a restart.

## Native integration connectors

Twenty six connector kinds ship with OpsMender. Twenty two of them expose
typed, capability-scoped tools rather than a raw API; Sentry, New Relic and
Splunk deliver their alerts into incidents and offer no tools; Custom HTTP
probes an endpoint. Every connector stores its credentials encrypted and is
allowlisted per service, and every tool call passes the same tier gate,
approval flow, and audit log as an MCP tool, so a connector is never a way
around policy.

An MCP server is optional. If your connectors already cover what a service
needs, sessions run on connectors alone.

**Source control**

![GitHub](https://img.shields.io/badge/GitHub-181717?style=for-the-badge&logo=github&logoColor=white) ![GitLab](https://img.shields.io/badge/GitLab-FC6D26?style=for-the-badge&logo=gitlab&logoColor=white) ![Gitea](https://img.shields.io/badge/Gitea-609926?style=for-the-badge&logo=gitea&logoColor=white) ![Bitbucket](https://img.shields.io/badge/Bitbucket-0052CC?style=for-the-badge&logo=bitbucket&logoColor=white) ![Azure DevOps](https://img.shields.io/badge/Azure%20DevOps-0078D7?style=for-the-badge)

**Tickets, docs, and support**

![Jira](https://img.shields.io/badge/Jira-0052CC?style=for-the-badge&logo=jira&logoColor=white) ![Confluence](https://img.shields.io/badge/Confluence-172B4D?style=for-the-badge&logo=confluence&logoColor=white) ![ServiceNow](https://img.shields.io/badge/ServiceNow-62D84E?style=for-the-badge) ![Linear](https://img.shields.io/badge/Linear-5E6AD2?style=for-the-badge&logo=linear&logoColor=white) ![Notion](https://img.shields.io/badge/Notion-000000?style=for-the-badge&logo=notion&logoColor=white) ![Google Docs](https://img.shields.io/badge/Google%20Docs-4285F4?style=for-the-badge&logo=googledocs&logoColor=white) ![Asana](https://img.shields.io/badge/Asana-F06A6A?style=for-the-badge&logo=asana&logoColor=white) ![Zendesk](https://img.shields.io/badge/Zendesk-03363D?style=for-the-badge&logo=zendesk&logoColor=white) ![Freshservice](https://img.shields.io/badge/Freshservice-06AED4?style=for-the-badge)

**CI/CD**

![Jenkins](https://img.shields.io/badge/Jenkins-D24939?style=for-the-badge&logo=jenkins&logoColor=white) ![CircleCI](https://img.shields.io/badge/CircleCI-343434?style=for-the-badge&logo=circleci&logoColor=white) ![Azure Pipelines](https://img.shields.io/badge/Azure%20Pipelines-2560E0?style=for-the-badge)

**Infrastructure**

![Kubernetes](https://img.shields.io/badge/Kubernetes-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white) ![Terraform Cloud](https://img.shields.io/badge/Terraform%20Cloud-7B42BC?style=for-the-badge&logo=terraform&logoColor=white) ![Argo CD](https://img.shields.io/badge/Argo%20CD-EF7B4D?style=for-the-badge&logo=argo&logoColor=white) ![Ansible Automation](https://img.shields.io/badge/Ansible%20Automation-EE0000?style=for-the-badge&logo=ansible&logoColor=white)

**Observability and status**

![Sentry](https://img.shields.io/badge/Sentry-362D59?style=for-the-badge&logo=sentry&logoColor=white) ![New Relic](https://img.shields.io/badge/New%20Relic-1CE783?style=for-the-badge&logo=newrelic&logoColor=white) ![Splunk](https://img.shields.io/badge/Splunk-000000?style=for-the-badge&logo=splunk&logoColor=white) ![Statuspage](https://img.shields.io/badge/Statuspage-172B4D?style=for-the-badge&logo=statuspage&logoColor=white)

**Anything else**

![Custom HTTP](https://img.shields.io/badge/Custom%20HTTP-475569?style=for-the-badge)

Jira and ServiceNow additionally keep ticket state in sync with the incident in
both directions. Self-hosted URLs are supported where the provider allows them,
over https (plain http only when `OPSMENDER_CONNECTOR_ALLOW_HTTP=true`), with
an optional private certificate authority per connector, and merges stay
approval locked at every tier. Changing a connector's address asks for its
credentials again.

See the [Skills & MCP guide](docs/wiki/skills-guide.md) for binding a skill to a
connector, and the [Admin guide](docs/wiki/admin-guide.md) for credential setup.

## Project layout

| Path | What |
|---|---|
| `backend/` | FastAPI app, LangGraph workflow, MCP client, tier gate, audit, DB models |
| `frontend/` | Next.js dashboard (static export → `frontend/out/`) |
| `cli/` | `opsmender` CLI |
| `skills/` · `examples/` | Auto-imported skills · `SKILL.md` templates |
| `deploy/` | Helm chart + cloud IaC |
| `docker/` | Dockerfile + docker-compose.yml |
| `qa/` | Playwright manual-QA walkthrough |
| `tests/` | Backend pytest suite |
| `docs/` · `docs/wiki/` | Architecture reference + operator/admin guides |

## Documentation

Start with **[Getting Started](docs/wiki/getting-started.md)**. The [guide index](docs/wiki/README.md) lists every page. Other guides: [Admin](docs/wiki/admin-guide.md) · [Auth](docs/wiki/auth-guide.md) / [Advanced auth](docs/wiki/advanced-auth-guide.md) / [People](docs/wiki/people-guide.md) / [API tokens](docs/wiki/api-tokens.md) · [Integrations](docs/wiki/integrations-guide.md) · [Skills & MCP](docs/wiki/skills-guide.md) / [MCP Skills](docs/wiki/mcp-skills.md) · [Operator](docs/wiki/operator-guide.md) · [Paging](docs/wiki/paging-guide.md) / [Notification preferences](docs/wiki/notification-preferences.md) · [Slack](docs/wiki/slack-paging-surface.md) and [Teams](docs/wiki/teams-paging-surface.md) surfaces · [Phones](docs/wiki/mobile-incident-response.md) · [Memory](docs/wiki/memory-guide.md) · [Postmortems](docs/wiki/postmortem-guide.md) · [Reliability](docs/wiki/reliability-guide.md) · [Reports](docs/wiki/reports-guide.md) · [Troubleshooting](docs/wiki/troubleshooting.md) · [Product behavior reference](docs/wiki/product-behavior.md).

## Contributing & security

Contributions welcome: see **[CONTRIBUTING.md](CONTRIBUTING.md)** for the local setup, test loop, and the non-negotiable guardrails (tier gate, MCP-first, audit, org-owned skills). Report vulnerabilities per **[SECURITY.md](SECURITY.md)**.

## License

[MIT](LICENSE).

---

<sub>Keywords: AI incident manager · AI incident response · AI SRE · AI on-call · agentic incident response · LangGraph incident response · MCP runbook automation.</sub>
