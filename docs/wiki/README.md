# OpsMender AI (OpsMender) Documentation

Welcome to the OpsMender AI (OpsMender) Wiki! This documentation is designed to help operators, administrators, and incident commanders deploy, configure, and use OpsMender effectively.

The dashboard now deep-links back into these guides from its empty states, so the pages below are also the contextual "what do I do next?" surface inside the product.

If you are a developer looking for architecture details or codebase references, please see the inline module documentation in the source tree (e.g. `backend/agent/`, `backend/paging/`, `backend/tiers/`).

## Table of Contents

### 1. Introduction & Setup
* [Getting Started](getting-started.md): Installation, your first login, and running your first AI-assisted incident session.

### 2. Administrator Guide
* [Administrator Guide](admin-guide.md): Runtime configuration, model providers, MCP servers and Skills, external integrations, Notification Channels and signed action links, email and reports, audit retention, and alert intake.
* **Authentication**: start here, then branch:
  * [Auth Guide](auth-guide.md): **default model**: single workspace, email + password, admin-issued invites, three roles. What 95% of self-hosted installs use.
  * [People Guide](people-guide.md): day-to-day People-page operations: invites, password resets, auth-method badges, deactivation vs soft delete, bootstrap admins, SMTP.
  * [API Tokens](api-tokens.md): named, revocable, role-scoped bearer tokens for REST API automation.
  * [Advanced Auth Guide](advanced-auth-guide.md): optional surfaces: OIDC, SAML 2.0, custom-domain login behavior, and the `OPSMENDER_ADVANCED_AUTH_ENABLED` setup flag.
* [Integrations Guide](integrations-guide.md): Encrypted external-system connectors, tier-governed actions, alert intake, and notification channels.
* [Skills Guide](skills-guide.md): Managing MCP servers, enforcement tiers, and capability examples.
* [MCP Skills (Skill Studio)](mcp-skills.md): The MCP Skills builder: per-tier classification, deny lists, the generic-command guardrail, templates, and the invariant that the backend tier gate is the execution authority. (Deep-linked from the in-product Skills page.)

### 3. Operator Guide
* [Operator Guide](operator-guide.md): Incident triage flow, managing approvals, interacting with session chat, using the audit log, and understanding rollback behavior.
* [Paging Guide](paging-guide.md): Top-level orientation: the incident-response loop, services / teams / rosters / chains / priority (which pages and which notifies) / maintenance windows / notification preferences, a setup walkthrough, and an end-to-end verification recipe.
* [Notification Preferences](notification-preferences.md): My Routing, Respond/Track Notification Channels, quiet hours, dedup, maintenance windows, and the reports-only Inform model.
* [Slack as your paging surface](slack-paging-surface.md): Block Kit page cards, slash commands (`/ack` / `/take` / `/release` / `/resolve` / `/snooze` / `/status`), per-incident channel mirroring, and Slack app setup.
* [Rich-card testing](rich-card-testing.md): Slack and Teams acceptance steps, permissions, AI tiers, failure handling, evidence and cleanup. Discord procedure is planned.
* [Microsoft Teams](teams-paging-surface.md): Incident cards in a Teams channel through a Microsoft Teams (Workflows) channel: creating the workflow, buttons that open OpsMender to confirm, the post limit, Microsoft Entra sign-in, troubleshooting, and the older Teams channel type kept for the Teams bot.
* [Responding from your phone](mobile-incident-response.md): Which OpsMender pages are mobile-optimized, the chat → web UI flow on phones, and a real-device verification checklist.
* [AI Incident Memory](memory-guide.md): How OpsMender continuously carries lessons across incidents, immediately recalls validated memories, compacts them independently per service, and supports team-scoped edit/single/bulk deletion. The session detail page shows exactly which memories shaped each session.
* [Postmortems](postmortem-guide.md): Per-incident postmortem editor on the Incident Command Strip, the seven canonical sections (Summary · Impact · Timeline · Root cause · Resolution · Lessons learned · Memory candidates), Edit/Preview toggle, role permissions, REST surface, and how memory candidates feed back into the AI memory curation flow.
* [Reliability](reliability-guide.md): HTTP/HTTPS target checks, uptime/outage views, recent response time, 365-day response-time history, and latency retention behavior.
* [Reports & Analytics](reports-guide.md): Incident exports, scheduled reports, Noise analytics, Response analytics, CSV exports, and metric definitions.
* [Troubleshooting](troubleshooting.md): Solutions for common login, connectivity, and configuration issues.

### 4. Reference
* [Product behavior reference](product-behavior.md): What OpsMender does at each action and event, and what result to expect: who may do it, the steps in order, what you should see, and every refusal with its exact response, with flow charts. Three parts: [alerts, incidents and paging](product-behavior-incidents.md), [AI sessions, approvals and what the AI may do](product-behavior-ai-sessions.md), and [signing in, people and administration](product-behavior-administration.md).
