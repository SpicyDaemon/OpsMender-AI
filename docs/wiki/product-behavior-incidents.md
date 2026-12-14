# Product behavior: alerts, incidents and paging

This is one of the three parts of the [Product behavior reference](product-behavior.md), which says how to read it. Everything here is written from the code.

## Alerts, incidents and paging: the words this part uses

An **incident** has one of four statuses. The status is the incident's
lifecycle; who holds it is a separate thing, its **owner**.

| Status | Meaning | How it gets there |
|---|---|---|
| `open` | New, or reopened. | Every new incident starts here. Reopen, **Manage incident** and ticket sync can set it again. |
| `in_progress` | Being worked. | A bulk **Acknowledge** from the incident list (only from `open`), **Manage incident**, or ticket sync. A single **Acknowledge** does not change the status. |
| `resolved` | Closed. | **Resolve** on any surface, a clearing alert, phone keypad `3`, or ticket sync. |
| `merged` | Combined into another incident and hidden from the default list. | **Combine**. Nothing in the web app moves it out again, but a status change through the API (`PATCH /incidents/{id}`) and Slack `/resolve` with its id are not refused: they give it another status, nobody is paged, and it keeps pointing at the incident it was combined into. |

```mermaid
stateDiagram-v2
    state "Open" as open
    state "In progress" as inprogress
    state "Resolved" as resolved
    state "Merged" as merged
    [*] --> open : alert, manual incident, test incident, SLO violation
    open --> inprogress : bulk acknowledge, Manage incident, ticket sync
    inprogress --> open : Manage incident, ticket sync
    open --> resolved : resolve on any surface, clearing alert, ticket sync
    inprogress --> resolved : resolve on any surface, clearing alert, ticket sync
    resolved --> open : reopen, ticket sync
    resolved --> inprogress : Manage incident, ticket sync
    open --> merged : combine
    inprogress --> merged : combine
    resolved --> merged : combine
    merged --> resolved : Slack resolve with its id, status change by API
    merged --> open : status change by API
    merged --> inprogress : status change by API
```

Other words:

- **Priority** (`P0` Critical, `P1` High, `P2` Medium, `P3` Low) is set when
  the incident is created and never changes afterwards.
- **Response Mode** is set with the priority: `page` for P0 and P1, `notify`
  for P2 and P3, and also `notify` when the alert's severity is `low`, `info`
  or `informational` on a service of any priority. Only `page` starts an
  Escalation Chain. (The code also knows an `escalate_immediate` mode that
  fires every level at once; nothing in v1 assigns it.)
- **Owner**: the person holding the incident (an active assignment). Every
  way of becoming owner runs one shared path, `acknowledge`: Acknowledge,
  Take, bulk Acknowledge, assigning someone, a confirmed takeover, Force
  take, phone keypad `1`, chat Acknowledge, `/ack`, and overriding the
  incident's AI session.
- **Responder state** on the incident list and cards: `assigned` (someone
  owns it), `awaiting` (the chain paged level 1 and nobody owns it),
  `escalated` (the latest chain page was at level 2 or later), `unassigned`.
  A resolved or merged incident never shows `awaiting` or `escalated`.
- **The incident's team**: the team it was reassigned to, else its service's
  team. An incident with no service and no reassignment has no team; any
  operator counts as "on its team" for the rules below, with two exceptions:
  only an admin can Force take it, and an operator's bulk status change (the
  incident page's **Resolve**, the list's **Mark as resolved** and
  **Reopen**) is refused with `403` `Operators can update incident status
  only when every selected incident belongs to the same service.`, as it is
  for any incident without a service. **Manage incident** still changes its
  status.
- **Escalation Chain run** (the chain state): one per incident, with a status
  of its own.

```mermaid
stateDiagram-v2
    state "Running" as running
    state "Snoozed" as paused
    state "Held by the owner lock" as acked
    state "Exhausted" as exhausted
    state "Cancelled" as cancelled
    [*] --> running : level 1 fires
    [*] --> exhausted : no level has anyone eligible
    running --> running : level timeout passes or escalate now, next level fires
    running --> paused : snooze
    paused --> running : snooze ends or escalate now, next level fires
    running --> acked : someone becomes owner
    paused --> acked : someone becomes owner
    acked --> running : release, or 15 minutes without owner activity
    acked --> acked : escalate now, owner keeps the lock
    running --> exhausted : no level left
    paused --> exhausted : snooze ends or escalate now with no level left
    acked --> exhausted : release, 15 minutes quiet or escalate now with no level left
    running --> cancelled : resolve, combine, or a move to a team or service with no chain
    paused --> cancelled : resolve, combine, or a move to a team or service with no chain
    acked --> cancelled : resolve, combine, or a move to a team or service with no chain
    running --> running : reassign or service move with a chain, new round
    paused --> running : reassign or service move with a chain, new round
    acked --> running : reassign or service move with a chain, new round
    exhausted --> running : reopen, reassign or service move, new round
    cancelled --> running : reopen, reassign or service move, new round
```

### Who may do what

`require_role` refuses anyone outside the listed roles with `403`
`Role '<role>' not in allowed roles: (...)`. An API token acts with the lower
of its own role and its creator's role, and team checks use the creator's
memberships. "On the team" means a member of the incident's team; when the
incident has no team, every operator qualifies (Force take and bulk status
changes excepted).

| Action | Route | Who |
|---|---|---|
| Create a manual incident | `POST /incidents` | Admins only. |
| Fire a test incident | `POST /incidents/fire-test` | Admins only. |
| Acknowledge | `POST /incidents/{id}/ack` | Admins; operators on the team; operators the chain paged in its current round. |
| Take (unowned) | `POST /incidents/{id}/assign` with no user, or `POST /incidents/{id}/take` | Same as Acknowledge. |
| Take over (ask the owner) | `POST /incidents/{id}/take` | Same as Acknowledge; needs an Escalation Chain run. |
| Hand over (confirm a takeover) | `POST /incidents/{id}/take` with `confirm` | The current owner only. |
| Force take | `POST /incidents/{id}/take` with `force` and a reason | Admins; an operator who is on the team when the owner is on it too. Only admins when the incident has no team. |
| Assign someone else (API only) | `POST /incidents/{id}/assign` with `user_id` | Admins (anyone eligible); operators on the team, assigning a member of the team. |
| Release | `POST /incidents/{id}/release` | The owner, or an admin. |
| Resolve, reopen | `PATCH /incidents/{id}`, `POST /incidents/bulk` | Admins; operators on the team. In bulk, an operator's selection must all belong to one service, so an incident without a service is refused. |
| Change severity | `PATCH /incidents/{id}` | Any admin or operator. |
| Move to another service | `PATCH /incidents/{id}` | Admins; operators on the team. |
| Reassign to another team | `POST /incidents/{id}/reassign` | Admins; operators on the team. |
| Add or remove responders, send requests | `/incidents/{id}/responders`, `/responder-requests` | Admins; the owner; operators on the team. A responder may remove themselves. |
| Accept or decline a responder request | `/responder-requests/{request_id}/accept`, `/decline` | The person asked (an admin or operator). |
| Comment | `POST /incidents/{id}/comments` | Any admin or operator. |
| Delete a comment | `DELETE /incidents/{id}/comments/{comment_id}` | Its author, or an admin. |
| Combine | `POST /incidents/{primary}/combine` | Admins; operators on the team of every incident being folded in. |
| Delete permanently | `DELETE /incidents/{id}`, bulk `delete` | Admins only. |
| Snooze | Slack `/snooze` only | Any linked admin or operator. |
| Escalate now | Chat Escalate button, signed link, phone keypad `2` | Any linked or signed-in admin or operator; on the phone, the person paged. |

Viewers can list and open incidents, and read the paging panel and chain
state, but the timeline and comments need an admin or operator.

**Where actions are recorded.** The incident timeline is the record of
everything in this part: lifecycle comments written in the actor's name,
ownership changes, page records, alert deliveries and channel posts.
Of the incident actions in this part, Activity (the audit log) gets an entry
only for a permanent delete, a signed action link confirm (run or refused)
and an alert that addresses the assistant; chat button presses go to the bot
action audit records. Saving My
Routing, a Maintenance Window or a Roster override is a configuration change
and is recorded in Activity as one.

*In the code:* `backend/api/routes/incidents.py`, `backend/paging/reassign.py`
(`can_take`, `can_reassign`, `can_resolve`), `backend/paging/escalation.py`
(module docstring, `acknowledge`), `backend/paging/priority.py`
(`DEFAULT_MODE_FOR`), `backend/paging/service.py`
(`compute_priority_for_payload`), `backend/db/repos.py` (`chain_is_live`),
`backend/auth/roles.py` (`request_role`), `backend/api/auth.py`
(`require_role`).

## How an incident is created

### When an alert arrives

Alerts come in two ways:

- **A service's intake URL**, `POST /api/v1/intake/{service_token}`. The
  secret is in the URL. On the first alert, OpsMender creates a hidden ingest
  token for the URL (provider `auto`, bound to the service); revoking that
  token makes the URL answer `404`.
- **The ingest webhook**, `POST /incidents/ingest`, with an ingest token in
  the `X-OpsMender-Token` header or `Authorization: Bearer`. Admins create
  ingest tokens (`POST /ingest-tokens`); the token, which starts with
  `opsmender_ingest_`, is shown once and only its hash is stored. A token can
  be bound to a service and names an adapter (`provider`). Revoking a token
  turns it off; a token that has received alerts cannot be deleted: `409`
  `This token has received alerts, and its delivery log is kept as an audit
  record. Revoke the token instead.`

**Adapters.** The token's provider picks the adapter that reads the payload:
`auto` (the universal reader, which can learn a payload's shape with the
model and remembers it per token), `cloudwatch`, `azure_monitor`,
`gcp_monitoring`, `oci_monitoring`, `sentry`, `newrelic`, `splunk`,
`rollbar`, `bugsnag`, `elastic_watcher`, `honeycomb`, `dynatrace`,
`appdynamics`, `loki` and `generic`. An unknown provider falls back to the
universal reader. `GET /ingest-providers` lists them. The adapter gives the
alert a title, description, severity, an external id and whether it is
firing or a recovery (`resolved`). A provider's "acknowledged" state is read
as firing: it never makes anyone owner.

**Who can do it:** anyone holding a valid token or intake URL. No sign-in.

**What happens:**
1. The token is checked, then the per-token rate limit.
2. The body is read, up to the intake limit, and parsed as JSON.
3. On a token with provider `auto` or `generic`, a native GitHub webhook
   delivery (`X-GitHub-Event`) is reduced first: a workflow run that completed
   as `failure`, `timed_out` or `startup_failure` becomes an alert keyed by
   the run; a ping, every other GitHub event, and a run that is still going or
   completed any other way (`success`, `cancelled` and so on) are answered
   `200` with `dedup_action: skipped`, no incident and no delivery log row. A
   later successful run therefore never clears the incident a failed run
   opened.
4. The adapter parses the payload. An Amazon SNS subscription confirmation is
   logged and answered `200` as skipped; its SubscribeURL is not followed.
5. For an `auto` token, the alert's source becomes `auto:<token name>`, so two
   tokens never share alerts.
6. A firing alert on a token bound to a service is dropped when an active,
   approved Maintenance Window covers that service (see below).
7. Identical alerts arriving together wait their turn, so the second sees
   the first one's incident.
8. De-duplication, grouping and flapping decide whether this alert updates
   an existing incident or opens a new one (next section).
9. A new incident gets the token's service, its priority and Response Mode,
   and paging starts (see "When an incident is created").
10. When an alert opens a new incident and its text addresses the
    assistant, the incident gets a system comment naming the phrases and an
    Activity entry `alert_addresses_assistant`; nothing in it is acted on. An
    alert that updates an existing incident or is skipped is not checked.
11. Every delivery writes a row to the token's delivery log, linked to the
    incident when there is one; the incident timeline shows it as
    "<provider> payload received" with its de-duplication action.
12. An alert carrying an availability signal records an uptime sample on the
    SLA target of that name, and links the incident to that target.
13. After commit: when a recovery resolved an incident, its AI sessions are
    stopped; when an incident was created, ticket provisioning is scheduled
    and, at Tier 0, an AI session is started (see the [AI sessions part](product-behavior-ai-sessions.md)).

**What you should see:** `200` with
`{"success": true, "incident_id": ..., "dedup_action": "created" | "updated" | "skipped"}`.
A new incident appears on the incident list.

**When it is refused or does nothing:**

| Condition | Response |
|---|---|
| Intake URL unknown, its service disabled, or its token revoked | `404` `Service intake endpoint not found` |
| Webhook without a token | `401` `Missing ingest token. Provide the X-OpsMender-Token header or Authorization: Bearer <token>.` |
| Webhook with an unknown or revoked token | `401` `Invalid or revoked ingest token` |
| More than the rate limit for this token | `429` `{"detail": "Rate limit exceeded", "retry_after": <seconds>}` with `Retry-After`, `X-RateLimit-Limit` and `X-RateLimit-Remaining: 0`. Nothing is logged. |
| Body over the intake limit (1 MiB by default, `OPSMENDER_INGEST_MAX_BODY_BYTES`) | `413` `Alert body is over the <limit>-byte intake limit`; a delivery log row names the size and the limit, never the body. |
| Body that is not JSON | `400` `Request body must be valid JSON` |
| JSON nested more than 64 levels | `400` `Alert body nests too deeply`; a delivery log row names the limit. |
| The adapter cannot read it | `422` with `success: false` and the adapter's error; logged. |
| A firing alert covered by a Maintenance Window | `200`, `dedup_action: skipped`, no incident; logged as `Suppressed by maintenance window: <name>`. |
| A recovery with no open incident | `200`, `skipped`; logged as `Recovery without an active incident`. |

The rate limit is 60 requests per 60 seconds per token by default
(`OPSMENDER_INGEST_RATE_LIMIT`, `OPSMENDER_INGEST_RATE_WINDOW`; a limit of
`0` turns it off). It is counted in memory, per app process.

```mermaid
flowchart TD
    A["Alert posted"] --> B{"Token valid, under the rate limit,<br/>body readable JSON within the limits?"}
    B -->|"no"| R1["401, 404, 429, 413 or 400"]
    B -->|"yes"| D{"Adapter can read it?"}
    D -->|"no"| R3["422, logged"]
    D -->|"yes"| K{"A recovery?"}
    K -->|"yes"| L["Resolves its open incident,<br/>notes a combined alert,<br/>or skipped when none is open"]
    K -->|"no"| E{"Service under a<br/>Maintenance Window?"}
    E -->|"yes"| R4["Dropped, logged as skipped"]
    E -->|"no"| F{"Same fingerprint has an<br/>open or in progress incident?"}
    F -->|"yes"| G["Skipped or noted,<br/>or a P0 re-fire opens a new one<br/>see the next section"]
    F -->|"no"| H{"Flapping hold, or a similar<br/>open alert, grouping on?"}
    H -->|"yes"| I["Folded into that incident,<br/>nobody paged"]
    H -->|"no"| J["New incident,<br/>priority, paging, AI start"]
```

*In the code:* `backend/api/routes/ingest.py` (`service_intake_webhook`,
`ingest_webhook`, `_intake_payload`, `_github_native`,
`_stop_sessions_on_resolve`, `_dispatch_created`),
`backend/ingest/service.py` (`ingest_incident`, `authenticate_token`,
`flag_text_addressed_to_assistant`, `_record_availability`),
`backend/ingest/rate_limiter.py` (`IngestRateLimiter`),
`backend/ingest/registry.py`, `backend/config_loader.py` (`IngestConfig`).

### When the same alert arrives again

An alert's **fingerprint** is its source and external id. The source is
`auto:<token name>` for `auto` tokens (every intake URL is one) and the
adapter's own source name otherwise. An alert without an external id has no
fingerprint and always takes the new-incident path (grouping may still fold
it in). The lookup follows Combine: if the matching incident was merged, the
alert acts on the incident it was combined into.

| The alert | The incident found | What happens |
|---|---|---|
| Firing | Open or in progress | `skipped`. The incident does not change and nobody is paged; its timeline gets the delivery as evidence. With grouping on and the fingerprint held for flapping, it is `updated` instead and gets a `Grouped alert` comment. |
| Firing | Resolved, or merged into one that is closed | While the fingerprint is held for flapping on a service that is not P0, the alert is folded into the fingerprint's last incident even though that one is resolved: `updated`, a `Grouped alert` comment, the incident stays resolved and nobody is paged. Otherwise the new-alert path runs: grouping may fold it into another open incident, or a new incident opens and pages as its Response Mode says. |
| Firing, on a P0 service with grouping on, while the fingerprint is held for flapping | Open or in progress | A new incident opens and pages as its Response Mode says (a P0 service is never held back by flapping). |
| Recovery | Open or in progress, and the alert is its own | `updated`: the incident is resolved, its chain and staged notifications stop, pending responder requests are cancelled, and its AI sessions are stopped. |
| Recovery | Open or in progress, but the alert was combined into it from another incident | `updated`: a timeline note `A combined alert cleared: <title> (<id>). The incident stays open until its own alert clears.` The incident stays open. |
| Recovery | None, or already closed | `skipped`, `Recovery without an active incident`. |

A recovery that resolves an incident writes no "Resolved" timeline comment,
posts no card to Notification Channels and does not push the status to
linked tickets.

All of this happens after the Maintenance Window check. While a window covers
the service, a firing alert is dropped even when its incident is already
open; its delivery log row is not linked to that incident, so the incident's
timeline does not show it.

**Collision.** On a provider token (not `auto`) bound to a service, a firing
alert whose fingerprint belongs to an open incident of another service is
folded into that incident (`skipped`). The delivery log says `Alert for <service> was
folded into incident <id> owned by <service>.` Once per incident and
receiving service, the people the receiving service's chain would page get an
Inbox notice "Alert assigned to another service", and the Respond channels
scoped to that service's team (team-scoped channels only) get an
informational post without buttons. Both need an active chain linked to the
receiving service that its priority selects (as for paging); without one,
only the log row records the collision.

**Grouping** is a per-service setting (`Inherit` uses the workspace default,
`On`, `Off`). With grouping on, a firing alert with no fingerprint match is
compared with the service's open and in-progress incidents updated in the
last 15 minutes: the same fingerprint, or titles at least 82% alike once ids,
timestamps, numbers and trailing host names are removed. A match is
`updated`: the incident's grouped count goes up, it gets the system comment
`Grouped alert: <title>`, nobody is paged and no AI session starts.

**Flapping** uses the same setting. Six or more fire or clear transitions of
one fingerprint on one service within 30 minutes mark the incident flapping
and hold the fingerprint for 30 minutes. While held, a re-fire on a service
that is not P0 is folded into the fingerprint's last incident (`updated`,
with a `Grouped alert` comment) and pages nobody. When the hold starts, one
Inbox notice "Service <name> is flapping - paging suppressed until <time>"
goes to one person: the active admin or operator who joined the workspace
first.

*In the code:* `backend/ingest/service.py` (`ingest_incident`),
`backend/db/repos.py` (`IncidentRepo.get_by_external_fingerprint`),
`backend/ingest/noise.py` (`evaluate_noise_before_create`,
`record_existing_transition`, `_maybe_trip_flapping`,
`_emit_flapping_notification`, constants `GROUPING_SIMILARITY`,
`GROUPING_WINDOW_MIN`, `FLAP_MIN_TRANSITIONS`, `FLAP_WINDOW_MIN`,
`FLAP_SUPPRESS_MIN`), `backend/ingest/collision.py` (`record_collision`).

### When a Maintenance Window is active

A window is active when it is approved and the time falls in it or in one of
its repeats. Its scope decides what it covers:

| Scope | At intake | When a page goes out |
|---|---|---|
| Global | Drops firing alerts that come through a token bound to a service. | Holds every page. |
| Service | Drops firing alerts for those services. | Holds pages for incidents of those services. |
| Team | Drops firing alerts for services those teams own. | Holds pages for incidents whose service those teams own (a reassignment to another team does not count). |
| Roster | Never (no Roster is known at intake). | Holds pages sent through a level that targets that Roster. |

A recovery is never dropped. An alert through a token with no service is not
dropped by any window. A firing alert is dropped even when it would only have
updated or been skipped against an incident that is already open. A held page is recorded as skipped with the reason
`maintenance window`, the incident remembers the first window that held one
(shown on its paging panel), and the level's timeout still runs. A request
for someone to join as a responder is never held by a window. Admins' windows
take effect at once; an operator's window takes effect at once only when
every service it names belongs to one of their teams, or every team it names
is theirs, and otherwise waits for an admin. An operator's window lasts at
most 24 hours (`422` otherwise). When an operator's window becomes active,
admins and the active members of the covered teams, except its creator, get
one Inbox notice "Maintenance window started: <name>".

*In the code:* `backend/paging/maintenance.py` (`window_active_at`,
`window_matches`), `backend/ingest/service.py` (`ingest_incident`),
`backend/paging/dispatch.py` (`evaluate_maintenance_window`, `dispatch_page`),
`backend/api/routes/sla.py` (`create_maintenance_window`,
`_operator_owns_scope`), `backend/db/repos.py`
(`MaintenanceWindowRepo.list_active_at`), `backend/paging/window_notice.py`
(`announce`, `_recipients`).

### When an admin creates a manual incident

**Who can do it:** admins (`POST /incidents`).

**What happens:**
1. The service is checked: it must be given, exist and be enabled.
2. Priority and Response Mode come from the service (see below).
3. The incident is created `open`, and paging starts.
4. After commit, every active admin and operator gets the Inbox notice
   "New incident: <title>", and Notification Channels get a "New incident"
   card.
5. At Tier 0 an AI session is started; at Tier 1 and 2 it waits for an
   acknowledgement. Ticket provisioning is scheduled, except for a Tier 0
   incident with a model available on a single-process (monolith) install,
   where only the Tier 0 start is scheduled.

**What you should see:** `201` with the incident and an `auto_start_message`,
for example `Incident created. Acknowledge it, then start the AI session
(starts under Tier 1 (Approval Required)).` or `Incident created. AI session
auto-started under Tier 0 (Autonomous).` The timeline starts with "Incident
opened manually". Creating an incident inside a Maintenance Window is not
refused; its pages are held.

**When it is refused:** no service, an unknown service or a disabled one:
`400` `Manual incidents must be linked to an active service.` A missing or
empty title or description, or a severity other than `critical`, `high`,
`medium` or `low`: `422`.

*In the code:* `backend/api/routes/incidents.py` (`create_incident`,
`_create_incident_record`, `_emit_incident_created_notification`,
`_resolve_auto_start_on_create`, `_auto_start_message`).

### When an admin fires a test incident

**Who can do it:** admins (`POST /incidents/fire-test`, the **Fire test
incident** action).

**What happens:** the same as a manual incident, with the title
`TEST · synthetic alert` (plus ` for <service>` when a service is chosen),
severity `high`, source `opsmender-test` and a fresh external id. Without a
service the priority comes from the severity (`high` is P1), and the timeline
says no escalation chain matched, so nobody is paged. Test incidents are not
exempt from the Tier 0 auto-start.

**What you should see:** `201`, the incident, and the auto-start message. The
timeline starts with "Synthetic alert opened". On the incident list a test
incident counts as `ingested`, not `manual`, because it has a source.

**When it is refused:** an unknown service: `404` `Service not found`; a
disabled service: `400` `Manual incidents must be linked to an active
service.`

*In the code:* `backend/api/routes/incidents.py` (`fire_test_incident`).

### When an incident is created

**Priority.** With a service, the priority is the service's (P2 when the
service has none) and the Response Mode follows it, except that a `low`,
`info` or `informational` severity makes it `notify`. When that turns a P0 or
P1 incident into `notify`, the timeline says `The alert's severity is low, so
this <priority> incident notifies instead of paging.` Without a service the
priority comes from the severity: `critical` P0, `high` P1, `medium` P2,
`low` P3, anything else P2.

**Team.** The service's team. Reassigning sets a team of its own.

**Paging.** In `page` mode, OpsMender picks the chain linked to the service:
a link filtered to the incident's priority wins, otherwise a link with no
filter; disabled chains are skipped. With no chain the timeline says `No
escalation chain matches this service and priority; no responder was
paged.` With a chain, level 1 fires at once (see "Paging and escalation").
When a chain starts, the workspace turned on per-incident Slack channels and
`OPSMENDER_SLACK_BOT_TOKEN` is set, a Slack channel `inc-<first 8 hex of the
id>` is created and the page card posted there; a failure is only logged.

**Who hears about it, by source:**

| Source | Inbox "New incident" to admins and operators | Notification Channel "New incident" card | Paged, when the Response Mode is `page` and a chain matches |
|---|---|---|---|
| Manual incident | Yes | Yes | Yes |
| Test incident | Yes | Yes | Yes; without a service no chain can match |
| Alert (intake URL or webhook) | No | No | Yes |
| SLO violation (SLA poller) | No | No | Yes |

An alert-created incident in `notify` mode (a P2 or P3 priority, or a `low`,
`info` or `informational` severity) therefore pages nobody and gets no
incident card: it appears on the incident list, and its first channel card is
posted when someone becomes owner through an Acknowledge (the incident page
or `POST /incidents/{id}/ack`, a chat button or signed link, Slack `/ack`,
phone keypad `1`), when someone resolves it by hand, or when it is combined
into another incident. Take, bulk Acknowledge, Hand over, Force take,
assigning someone, a reassignment, a service move and a reopen only edit
cards already posted, and a clearing alert posts none. One in `page` mode
also gets its first card when a level from 2 on pages someone, or when its
run ends exhausted. At Tier 0 the auto-started AI session posts its own
progress to Respond channels (see the [AI sessions part](product-behavior-ai-sessions.md)).

**AI session.** At Tier 0 a session starts by itself for every newly created
incident (manual, test, alert, SLO). At Tier 1 and 2 it waits until someone
acknowledges, then someone starts it. The [AI sessions part](product-behavior-ai-sessions.md)
covers the rest.

*In the code:* `backend/paging/service.py` (`compute_priority_for_payload`,
`apply_priority_to_incident`, `page_new_incident`),
`backend/paging/escalation.py` (`select_chain_for_incident`, `start_chain`),
`backend/paging/slack_channel_mirror.py` (`mirror_incident_to_slack_channel`),
`backend/ingest/autostart.py` (`auto_start_skip_reason`),
`backend/services/incident_events.py` (`dispatch_incident_created`),
`backend/sla/poller.py` (`SLAPoller._check_slos`).

## Acting on an incident

### When someone acknowledges an incident

This is the **Acknowledge** button on the incident page, and the same route
called with an API token: `POST /incidents/{id}/ack` with `{"via": "web_ui"}`
(`via` may also be `button_click`, `slash_command` or `api`, anything else is
refused with `422`; it is only a label, and the default is `web_ui`). The
incident list's bulk Acknowledge, the chat card button, the signed link,
Slack `/ack` and phone keypad `1` run other code and do less; see
"Acknowledge by entry point" below.

**Who can do it:** admins; operators on the incident's team; an operator the
incident's chain paged in its current round. On the incident page the button
shows while the status is `open`, you may take it, and nobody else owns it.

**What happens:**
1. The incident must exist and be neither resolved nor merged.
2. The permission check runs (see above).
3. AI sessions of this incident still **queued** for capacity are cancelled
   with the reason `Incident was acknowledged before AI capacity became
   available.`
4. The chain run and the incident are locked, so two acknowledgements wait
   for each other.
5. If someone else owns the incident, nothing is written (the cancellation in
   step 3 is undone) and the request is refused.
6. Every page to you on this incident that was not yet acknowledged is
   stamped acknowledged, with how (`via`).
7. If you were not the owner: you become the owner (`self_ack`). The incident's
   first-acknowledgement time is stamped the first time anyone becomes owner
   (it feeds MTTA in reports). A timeline comment `Acknowledged the incident
   (via web_ui).` is written in your name.
8. If the chain run is live (running, snoozed or held): it becomes **held by
   your lock**. A new owner, or the first acknowledgement of a running or
   snoozed run, clears any snooze and any pending takeover request. The lock
   runs until 15 minutes after your last activity on the incident, or until
   a snooze ends, whichever is later. If you already owned it, acknowledging
   again only restarts the 15 minutes and keeps your snooze and any pending
   takeover. On an incident whose chain run ended (exhausted, cancelled) or
   that has none (a `notify` incident, or one no chain matched), you own it
   with no timer.
9. Staged notifications for this incident stop for everyone (My Routing
   stages already sent are not undone; no later stage goes out).
10. Commit. Each cancelled queued session gets a "Queued AI session
    cancelled" post in the Notification Channels.
11. Notification Channels get the "Incident acknowledged" event: Slack,
    Discord and Google Chat edit the card they posted in place to name you as
    acknowledger (on Slack and Discord the Acknowledge button is left off);
    a channel with no card yet, or a platform that cannot edit, gets a new
    card.
12. Linked tickets are moved to the status mapped to "acknowledged" (Jira
    default `In Progress`), never backwards.
13. No AI session starts. The answer tells you to start one.

**What you should see:**
- The status does not change: an `open` incident stays `open`.
- "You own this" and a **Release** button on the incident page. The chain
  state (`GET /incidents/{id}/chain`) shows `acked`, with its next check 15
  minutes ahead.
- A toast: `Incident acknowledged. Start the AI session when ready (Tier N
  (...)).` The Tier 1 and 2 start gate (`409` `Acknowledge the incident before
  starting a Tier N AI session.`) no longer applies, but from now on a
  session is never queued for this incident (see below).
- Timeline: "Ownership acknowledged" saying `<you> acknowledged the page and
  became the current owner.`, a "Page acknowledged" entry for each of your
  page records, the comment above, and a "Notified <Platform>" entry for each
  channel post or edit.
- No Inbox notice to anyone, and no Activity entry.

**When it is refused or does nothing:**

| Condition | Response |
|---|---|
| Viewer | `403` `Role 'viewer' not in allowed roles: ('admin', 'operator')` |
| No such incident in your workspace | `404` `Incident not found` |
| Resolved or merged | `409` `The incident is resolved.` or `The incident is merged.` |
| Not allowed to take it | `403` `Only an admin, a member of this incident's team or someone its Escalation Chain paged can take or acknowledge it.` |
| Someone else owns it, and a chain run exists | `409` `<owner> owns this incident. Request a takeover: they have five minutes to hand it over.` |
| Someone else owns it, no chain run (a `notify` incident, or one no chain matched) | `409` `<owner> owns this incident. Ask them to release it, or use Force take with a reason.` |
| You already own it | `200`; the lock restarts, no new comment is written, and the channels get the "acknowledged" event again. |
| The incident is resolved or merged after the first check | `200` with the toast; nobody becomes owner (see "Acknowledge by entry point"). |

```mermaid
flowchart TD
    A["Acknowledge"] --> B{"Resolved or merged?"}
    B -->|"yes"| R1["409, nothing changes"]
    B -->|"no"| C{"Allowed to take it?"}
    C -->|"no"| R2["403"]
    C -->|"yes"| D{"Who owns it?"}
    D -->|"someone else"| R3["409 naming the owner,<br/>nothing written"]
    D -->|"you"| Y["Your lock restarts if held,<br/>no new comment"]
    D -->|"nobody"| E["You own it"]
    E --> F{"Chain run still live?"}
    F -->|"yes"| G["Run held by your lock,<br/>15 minutes from your last action"]
    F -->|"no"| H["You own it with no timer"]
    G --> I["Queued AI sessions cancelled,<br/>staged notifications stop,<br/>cards updated, tickets moved"]
    H --> I
    Y --> I
```

*In the code:* `backend/api/routes/incidents.py` (`ack_incident`,
`_owner_holds_detail`, `_resolve_auto_start_on_ack`),
`backend/paging/escalation.py` (`acknowledge`, `_lock_deadline`),
`backend/db/repos.py` (`IncidentAssignmentRepo.assign`,
`IncidentPageRepo.ack_all_unacked`, `SessionRepo.cancel_queued_for_incident`),
`backend/paging/notification_escalation.py` (`stop_escalation`),
`backend/api/routes/sessions.py` (the ACK gate in session creation).

#### Acknowledge by entry point

Every entry point checks the same rule (admins; operators on the team; an
operator the chain paged in its current round; a bulk Acknowledge with a
`user_id` uses the assign rules instead), and every one that makes a new
owner goes through the same `acknowledge` path, so a new owner always holds a
live run under their lock, pages to them are stamped acknowledged and staged
notifications stop. What each one does around that differs:

| Entry point | Comment `(via ...)` | Queued AI sessions | "Queued AI session cancelled" post | Channel cards | Tickets | Status and other differences |
|---|---|---|---|---|---|---|
| Incident page **Acknowledge**, or `POST /incidents/{id}/ack` with an API token | The body's `via`, default `web_ui` | Cancelled before the owner check; the cancellation is undone when someone else owns it | Yes, one per cancelled session | "Incident acknowledged" event, also when the owner acknowledges again | Moved to the "acknowledged" status | Status unchanged; the toast tells you to start the AI session. |
| Incident list bulk **Acknowledge** (`POST /incidents/bulk` `acknowledge`) | `web_ui` | Cancelled by the assignment, for a new owner only | No | Edited in place (no "acknowledged" event); a channel that cannot edit and already holds a card gets a new one when the status changed | Not moved | `open` becomes `in_progress`. Each incident succeeds or fails on its own. Through the API, `user_id` assigns someone else instead. |
| Chat card **Acknowledge** (Slack, Discord) and a Teams Workflows Acknowledge link | The platform (`slack`, `discord`) or `link` | Cancelled once the permission check passes, before the owner and closed checks, and not undone when it then finds someone else's or a closed incident | No | "Incident acknowledged" event, for a new owner only | Not moved | The owner's own press only counts as activity on the lock: no page stamps, staged notifications not stopped, no card event. A chat button answers `already acknowledged`; the signed link's confirm page says `You already hold this incident.` |
| Slack `/ack` | `slash_command` | Cancelled by the assignment, for a new owner only | No | "Incident acknowledged" event, for a new owner only | Not moved | On a resolved or merged incident it answers ``You recorded *<title>*.`` and changes nothing. |
| Phone keypad `1` | `voice` | Cancelled by the assignment, for a new owner only | No | "Incident acknowledged" event, for a new owner only | Not moved | On a resolved or merged incident it says `This incident is already resolved. Goodbye.` |

**Every new owner cancels queued AI sessions.** Whatever made them owner
(Acknowledge, Take, assigning someone, Force take, Hand over, bulk, chat,
`/ack`, keypad `1`, overriding the AI session), the assignment itself cancels
the incident's AI sessions still queued for capacity, with the reason
`Incident was acknowledged before AI capacity became available.` Only the
incident page's Acknowledge also posts "Queued AI session cancelled" to the
channels.

**After the first acknowledgement, no AI session is ever queued for the
incident.** The first-acknowledgement time is stamped once and never cleared,
not even by a release or a reopen. When every model is at capacity, starting
a session for an incident that was ever acknowledged, or whose status is not
`open`, answers `409` `The incident was already acknowledged or closed; a
delayed AI session will not be queued.` unless the person uses Force start. A
session that was queued anyway is cancelled when the queue next drains, and
the owner and the people paged (or every admin and operator when there are
none) get the Inbox notice "Queued AI session cancelled".

**A race with a close is not refused.** If the incident is resolved or merged
after the route's first check, `acknowledge` finds it closed and writes
nothing, but the route still answers `200` with the toast: the queued-session
cancellation is kept, the "Incident acknowledged" card event is posted and a
ticket update is scheduled, and nobody becomes owner.

*In the code:* `backend/api/routes/incidents.py` (`ack_incident`,
`bulk_incident_action`), `backend/bots/actions.py`
(`execute_incident_action`), `backend/bots/action_links.py` (`use_link`),
`backend/api/routes/slack_paging.py` (`_handle_slash`),
`backend/api/routes/voice.py` (`voice_ack`), `backend/db/repos.py`
(`IncidentAssignmentRepo.assign`), `backend/services/session_orchestration.py`
(`admit_session`, `notify_capacity_event`).

### When the owner keeps working

Each of these, by the owner, restarts the 15 minutes: a comment; a change
made with **Manage incident** other than resolving or a service move;
acknowledging again on any surface (the incident page, bulk Acknowledge,
Take through `POST /incidents/{id}/assign` with no user (the page shows the
owner no Take button), a chat Acknowledge press, Slack `/ack`, phone keypad
`1`); overriding the incident's AI session; a Slack `/snooze`; starting an AI
session; messaging the incident's AI session; answering one of its
approvals; a chat Start AI Session. (Slack `/take` by the owner changes
nothing.) Reading the incident does not count, and neither do other people's
actions, with two exceptions: **Escalate now**, by anyone, restarts the
owner's 15 minutes from that moment, and a snooze, by anyone, keeps the lock
at least until the snooze ends.

*In the code:* `backend/paging/escalation.py` (`record_assignee_activity`,
`acknowledge`, `escalate_now`, `snooze`, `_lock_deadline`)
and the callers in `backend/api/routes/incidents.py`,
`backend/api/routes/sessions.py`, `backend/approvals/decisions.py`,
`backend/bots/actions.py`.

### When the owner is quiet for 15 minutes

**What happens** (on the next scheduler pass after the deadline):
1. If the chain has a further level: the owner is released, the timeline
   says `No activity from <owner> for 15 minutes; released the incident and
   resumed escalation.`, and the next level fires (never level 1 again). If
   every further level has nobody eligible, each is skipped (`Skipped
   escalation step <N>: no eligible responders.`) and the run ends exhausted
   with `Escalation exhausted: No eligible escalation level remains.`; the
   owner stays released.
2. If there is no further level: the owner keeps the incident, the run ends
   `exhausted` with `Escalation exhausted: No activity from <owner> for 15
   minutes; no further level exists.`, and the exhaustion notices go out
   (see "When nobody answers the last level").

Nobody is told in the Inbox that they were released.

*In the code:* `backend/paging/escalation.py` (`_tick_state`,
`ACK_LOCK_INACTIVITY_SECONDS`).

### When someone takes an incident, or asks its owner for it

On the incident page, **Take** on an unowned incident calls
`POST /incidents/{id}/assign` with no user. **Take over** on someone else's
incident calls `POST /incidents/{id}/take`. If Take finds an owner who got
there first (`409`), the page sends a takeover request instead.

**Who can do it:** the Acknowledge rule.

**What happens:**
- **Nobody owns it:** you become owner exactly as with Acknowledge (comment
  `Acknowledged the incident (via web_ui).` from Take, or `(via take).` from
  `/take`), queued AI sessions are cancelled, and the channel cards are
  edited in place to name you. Unlike Acknowledge, no "acknowledged" card
  event is posted and tickets are not moved.
- **You already own it:** `200`; `POST /incidents/{id}/assign` restarts your
  lock, `/take` changes nothing. (The page shows the owner neither button.)
- **Someone else owns it** (Take over): a request is recorded for five
  minutes, the timeline says `Requested to take over the incident.` in your
  name, and the owner gets the Inbox notice "<you> asked to take over:
  <title>" (`Open the incident to hand it over. The request lasts five
  minutes.`). Asking again while your request is pending changes nothing; a
  request from someone else replaces yours.
- **The owner hands over** (`confirm`): the owner presses **Hand over to
  <name>**. The requester becomes owner (`manual`, via `takeover`), queued
  AI sessions are cancelled, the timeline says `Handed the incident to
  <name>.` in the owner's name, and the cards are edited. The requester gets
  no Inbox notice.
- **Nobody answers:** on the next scheduler pass after five minutes the
  request is cleared and the timeline says `The takeover request expired;
  ownership is unchanged.`

**When it is refused:**

| Condition | Response |
|---|---|
| Resolved or merged | `409` `The incident is resolved.` / `The incident is merged.` |
| Not allowed to take it | `403` (the Acknowledge message) |
| Take over with no chain run (a `notify` incident, or one no chain matched) | `409` `<owner> owns this incident, and without an Escalation Chain a takeover request can't wait for their answer. Use Force take with a reason.` |
| Take (`/assign`) on an owned incident | `409` (the "owns this incident" message from Acknowledge) |
| Hand over with no request (whoever presses it) | `409` `There is no pending takeover request.` |
| Hand over after five minutes (whoever presses it) | `409` `The takeover request expired.` (the request is cleared) |
| Hand over by anyone but the owner, while a request is pending | `403` `Only the current owner can confirm a takeover.` |
| Hand over to someone who can no longer own incidents | `409` `The requester can no longer own incidents.` (the request is cleared) |
| Someone took it, or it closed, while Take (`/assign`) ran | `409` `<owner> owns this incident. Request a takeover: they have five minutes to hand it over.` (or the variant without a chain run), or `The incident was resolved or merged while you were assigning it. Reload it to see where it stands.` |
| It closed while Take over or Hand over (`/take`) ran | `200`; nothing changes, except that a Hand over clears the pending request. |

```mermaid
flowchart TD
    A["Take or Take over"] --> B{"Who owns it?"}
    B -->|"nobody"| C["You own it, as with Acknowledge"]
    B -->|"you"| D["Take restarts your lock,<br/>Take over changes nothing"]
    B -->|"someone else"| E{"Chain run exists?"}
    E -->|"no"| R1["409, use Force take"]
    E -->|"yes"| F["Request pending 5 minutes,<br/>owner gets an Inbox notice"]
    F --> G{"Owner presses Hand over<br/>in time?"}
    G -->|"yes"| H["You own it"]
    G -->|"no"| I["Request expires,<br/>owner keeps it"]
```

*In the code:* `backend/api/routes/incidents.py` (`assign_incident`,
`take_incident`, `_authorize_assignment`), `backend/paging/escalation.py`
(`handle_takeover_request`, `handle_takeover_confirm`, `_tick_state`,
`SOFT_TAKEOVER_WINDOW_SECONDS`), `frontend/components/incidents/IncidentCommandStrip.tsx`
(`handleTake`, `handleHandOver`).

### When someone force-takes an incident

**Who can do it:** admins; an operator who is a member of the incident's team
when the current owner is also a member. On an incident with no team only an
admin can. The **Force take** button shows only to those people.

**What happens:** `POST /incidents/{id}/take` with `force: true` and a reason.
You become owner (`admin_force` or `team_force`), queued AI sessions are
cancelled, any pending takeover request is cleared, the timeline says `Force-took the incident. Reason:
<reason>` in your name, the previous owner gets the Inbox notice "<you> took
over: <title>" with `Reason: <reason>`, and the channel cards are edited in
place. If the chain run is live, it is held by your lock.

**When it is refused:** no reason: `422` `Explain why you need to force-take
this incident.`; not allowed: `403` `Only an admin or a member of the owner's
service team can force-take this incident.`; nobody else owns it: `409`
`Nobody else owns this incident. Use Take instead.`; closed: `409` `The
incident is resolved.` / `merged.` (or `The incident is closed.` if it closed
meanwhile).

*In the code:* `backend/api/routes/incidents.py` (`take_incident`),
`backend/paging/escalation.py` (`handle_force_takeover`,
`can_force_takeover`).

### When an admin or operator assigns someone else

**Who can do it:** admins, to any active admin or operator of the workspace;
operators on the incident's team, to another member of that team. This is an
API action: `POST /incidents/{id}/assign` with `user_id` and, when replacing
an owner, a `note` (up to 500 characters), or bulk `reassign`. The web app
has no control for it.

**What happens:** the person becomes owner (`manual`, via `web_ui`), through
the same path as Acknowledge, so the chain run is held by their lock and the
incident's queued AI sessions are cancelled. The timeline says `Assigned the
incident to <name> (via web_ui).`, or, when someone was replaced, `Assigned
the incident to <name>, replacing <previous>. Note: <note>`, in the actor's
name. The new owner gets "You were assigned: <title>" (`<actor> assigned this
incident to you.`), even when they already owned it; a replaced owner gets
"You no longer own: <title>" (`<actor> assigned it to someone else. Note:
<note>`). When the owner assigns someone else, no note is needed and the
owner gets no notice. The channel cards are edited in place. The actor never
becomes owner.

**When it is refused:**

| Condition | Response |
|---|---|
| Resolved or merged | `409` `The incident is resolved.` / `merged.` |
| The person is a viewer, inactive or not a member | `422` `That user can't own incidents (a viewer, inactive or not a member).` |
| An operator not on the team | `403` `Only an admin or an operator of the team handling this incident can assign it to someone else.` |
| An operator assigning someone outside the team | `403` `Assign it to a member of the team handling this incident.` |
| Replacing an owner without a note | `422` `<owner> owns this incident. Add a note to tell them why you're assigning it to someone else.` |
| The owner changed meanwhile | `409` `The owner changed while you were assigning this incident. Reload it and try again.` (the owner released it), `<owner> owns this incident. Request a takeover: ...` or its variant without a chain run (someone else holds it now), or `The incident was resolved or merged while you were assigning it. Reload it to see where it stands.` |

*In the code:* `backend/api/routes/incidents.py` (`assign_incident`,
`_authorize_assignment`, `_replacement_note`, `_notify_replaced_owner`),
`backend/paging/escalation.py` (`acknowledge`, `is_eligible_owner`).

### When the owner or an admin releases an incident

**Who can do it:** the owner, or an admin. The owner has **Release** on the
incident page. An admin releases someone else's incident with
`POST /incidents/{id}/release` or Slack `/release`; the page shows them no
Release button.

**What happens:**
1. The owner's assignment ends.
2. If the chain run was held by a lock and the incident is open: the timeline
   says `Released the incident; escalation resumed.` and the next level fires
   at once (level 1 is never paged again). If no level is left, the run ends
   `exhausted` with its notices.
3. Otherwise the timeline says `Released the incident.` and nothing is paged.
4. The channel cards are edited in place: nobody holds it, and Acknowledge is
   offered again.

**What you should see:** `204`. The incident shows no owner. No Inbox notice.

**When it is refused:** nobody owns it, whoever asks: `404` `No active
assignment`; someone else owns it and you are not an admin: `403` `Only the
owner or an admin can release this incident.` A resolved incident can be
released; nothing is paged.

```mermaid
flowchart TD
    A["Release"] --> C{"Anyone owns it?"}
    C -->|"no"| R2["404 No active assignment"]
    C -->|"yes"| B{"Owner is you,<br/>or you are an admin?"}
    B -->|"no"| R1["403"]
    B -->|"yes"| D{"Run held by a lock<br/>and incident open?"}
    D -->|"no"| E["Released, nobody paged"]
    D -->|"yes"| F{"A further level exists?"}
    F -->|"yes"| G["Next level paged now"]
    F -->|"no"| H["Run exhausted,<br/>exhaustion notices"]
```

*In the code:* `backend/api/routes/incidents.py` (`release_incident`),
`backend/paging/escalation.py` (`release_ownership`, `_fire_next_level`).

### When someone snoozes escalation

Snooze exists only as the Slack slash command `/snooze [duration]
[incident-id]` (register it as `/snooze-escalation`). The web app and the
REST API have no snooze.

**Who can do it:** any admin or operator with a verified Slack identity link.
There is no team check.

**What happens:** the duration is `30m` when left out, written as a number
and `s`, `m`, `h` or `d`, up to seven days.
- **Nobody holds the run:** it is snoozed until then. When the snooze ends
  (next scheduler pass), the timeline says `The snooze ended; escalation
  resumed.` and the **next** level fires; with no further level the run
  ends exhausted.
- **The run is held by an owner's lock:** the owner keeps the incident and
  the lock lasts at least until the snooze ends. A snooze by the owner also
  counts as their activity.
- A second snooze replaces the end time. Acknowledging a snoozed run clears
  the snooze, except when the owner acknowledges again.
- The timeline says `Snoozed escalation until <YYYY-MM-DD HH:MM> UTC.` in
  the actor's name.

**What you should see:** `Snoozed *<title>* for <duration>. Escalation
resumes <time> UTC unless someone acts.` Cards are not changed.

**When it does nothing:** an unreadable, zero or over-seven-day duration:
``Usage: `/snooze <duration>`, for example `30m`, `2h` or `1d` (up to `7d`).``;
no live run, or the incident is closed: `No active chain to snooze for
*<title>*.`

*In the code:* `backend/api/routes/slack_paging.py` (`_handle_slash`,
`_parse_duration`), `backend/paging/escalation.py` (`snooze`, `_tick_state`).

### When someone escalates now

From the chat **Escalate** button (Slack, Discord), a Teams Workflows card's
Escalate link, or phone keypad `2`. The web app has no Escalate button.

**Who can do it:** any linked or signed-in active admin or operator of the
workspace; on a phone page, the person the call was for. There is no team
check.

**What happens:**
1. If the incident is not resolved or merged and its run is live, the next
   level fires once. A snooze is cleared. Each level skipped on the way
   because nobody in it is eligible writes `Skipped escalation step <N>: no
   eligible responders.`
2. If someone owns the incident, they keep it, and their lock restarts from
   now, so later levels do not fire on their own timeouts.
3. People paged while the incident has an owner get only their first My
   Routing stage.
4. If the level that fired paged someone, the timeline says `Escalated to
   step <N>.` and the channels get an "Incident escalated" post. The post
   names the person paged only when nobody owns the incident (with an owner
   it says `Assigned to <owner>`), and its Escalation level fact is counted
   from 0 (the second level shows `1`).
5. If no level is left, the run ends `exhausted` with its notices.

**What you should see:** chat answers `escalated incident *<title>*.`,
`ran out the Escalation Chain of incident *<title>*.` (no level left) or
`found no further escalation target for incident *<title>*.` (closed, or no
live run). The confirm page of a signed link says `The incident was
escalated.`, `No further Escalation Chain level had anyone to page, so the
chain ended and its team was told.` or `Nothing to escalate: the incident is
closed or has no running Escalation Chain.` The phone says `Escalating to the
next responder. Goodbye.` or `There are no further responders to escalate
to. Goodbye.`

*In the code:* `backend/paging/escalation.py` (`escalate_now`,
`_fire_next_level`, `_notify_escalation`), `backend/bots/notifier.py`
(`_resolve_incident_responder`), `backend/bots/incident_card.py`
(`incident_card_facts`), `backend/bots/actions.py`
(`execute_incident_action`), `backend/api/routes/action_links.py`
(`RESULT_MESSAGES`), `backend/api/routes/voice.py` (`voice_ack`).

### When someone resolves an incident

**Who can do it:** admins; operators on the incident's team, whether or not
they own it. Owners and responders from another team cannot.

There are several entry points, and they do not all do the same things:

| Entry point | Stops the chain, staged notifications, responder requests | Stops running AI sessions | Timeline comment | Channel card | Tickets |
|---|---|---|---|---|---|
| **Resolve** on the incident page and **Mark as resolved** on the list (`POST /incidents/bulk` `resolve`) | Yes | Yes | None (the timeline shows "Incident resolved" from the status) | Yes | Yes |
| **Manage incident** status `Resolved` (`PATCH /incidents/{id}`) | Yes | Yes | `Resolved the incident.` | Yes | Yes |
| Chat **Resolve** button, Teams Workflows Resolve link | Yes | No (queued ones are cancelled) | `Resolved the incident.` | Yes | No |
| Slack `/resolve` | Yes | No, and queued ones are left too | None | Yes, unless it was already resolved | No |
| Phone keypad `3` | Yes | Yes | `Resolved the incident from a phone page.` | Yes | No |
| A clearing alert | Yes | Yes | None | No | No |
| Ticket sync | Yes | Yes | `Ticket sync (<kind>) moved incident status from <old> to resolved after external ticket <id> changed to <status>.` | No | n/a |

**What happens on every path:** the status becomes `resolved` and the
resolved time is stamped the first time. The chain run is cancelled (running,
snoozed or held), staged notifications stop, and pending responder requests
are cancelled without a notice to anyone. The owner stays assigned. Nobody is
paged. On Slack and Discord, the card of a resolved incident has no action
buttons.

A merged incident is not protected on two of these paths: Slack `/resolve`
with its id, and `PATCH /incidents/{id}` with status `resolved`, make it
`resolved`. It then shows in the default incident list again, still points at
the incident it was combined into, and its cards get the "Incident resolved"
event. The chat button, the signed link and keypad `3` answer that it is
already resolved instead.

**When it is refused:**

| Condition | Response |
|---|---|
| Not allowed (bulk) | `403` `Only an admin or a member of this incident's team can resolve or reopen it. Ask one of them.` |
| Not allowed (`PATCH`) | `403` `Only an admin or a member of this incident's team can change its status. Ask one of them.` |
| An operator selecting incidents of several services, or one with no service (bulk) | `403` `Operators can update incident status only when every selected incident belongs to the same service.` |
| A selected incident is not open or in progress (bulk) | `409` `All selected incidents must be open or in progress for the resolve action.` |
| An unknown id (bulk) | `404` `Incident <id> not found` |

Bulk resolve is all or nothing: every check runs before any incident
changes.

*In the code:* `backend/api/routes/incidents.py` (`bulk_incident_action`,
`update_incident`), `backend/db/repos.py` (`IncidentRepo.update_status`,
`IncidentRepo.update_fields`, `IncidentRepo._stop_paging`),
`backend/bots/actions.py` (`execute_incident_action`),
`backend/api/routes/slack_paging.py` (`_handle_slash`),
`backend/api/routes/voice.py` (`voice_ack`), `backend/api/routes/ingest.py`,
`backend/api/routes/ticket_sync.py`,
`frontend/components/incidents/IncidentCommandStrip.tsx` (`handleResolve`).

### When someone reopens an incident

**Who can do it:** the Resolve rule. **Reopen** on the incident list
(bulk `reopen`, every selected incident must be resolved), or **Manage
incident** with status `Open` or `In progress`.

**What happens:**
1. The status becomes `open` (or `in_progress` from Manage incident) and the
   resolved time is cleared.
2. The former owner is released. Nobody is told in the Inbox.
3. An incident in `notify` mode: the timeline says `Reopened. This incident
   notifies instead of paging, so nobody was paged.`
4. An incident in `page` mode: the chain of the team it was reassigned to
   (the one its services link for its priority, else an unfiltered link,
   else the team's oldest active chain), or else the chain linked to its
   service, starts a **new round** from level 1, and
   the timeline says `Reopened. Paging started again from the first level.`
   With no chain: `Reopened. Its team has no active Escalation Chain; no
   responder was paged.` or `Reopened. No escalation chain matches this
   service and priority; no responder was paged.`
5. Channel cards are edited in place; a channel that cannot edit posts a new
   card because the status changed. Linked tickets are asked to move to the
   new status, which the never-backwards rule refuses for a ticket whose
   last synced status was further along.
6. AI sessions are not restarted.

A reopen by ticket sync (a ticket moved back) changes only the status and
writes its comment: the owner keeps the incident and nobody is paged.

**When it is refused:** the same messages as Resolve (including the bulk rule
that an operator's selection must all be of one service); bulk with an
incident that is not resolved: `409` `All selected incidents must be resolved
for the reopen action.`

```mermaid
flowchart TD
    A["Reopen"] --> B["Status open,<br/>former owner released"]
    B --> C{"Response Mode page?"}
    C -->|"no, notify"| D["Timeline says nobody was paged"]
    C -->|"yes, page"| E{"Reassigned to a team?"}
    E -->|"yes"| F{"Team has an active chain?"}
    E -->|"no"| G{"A chain matches the<br/>service and priority?"}
    F -->|"yes"| H["New round from level 1"]
    G -->|"yes"| H
    F -->|"no"| I["Timeline says nobody was paged"]
    G -->|"no"| I
```

*In the code:* `backend/paging/service.py` (`page_reopened_incident`),
`backend/paging/escalation.py` (`restart_chain_for_handoff`),
`backend/paging/reassign.py` (`select_chain_for_team`),
`backend/api/routes/incidents.py` (`update_incident`,
`bulk_incident_action`), `backend/api/routes/ticket_sync.py`.

### When someone changes the severity, or wants another priority

**Manage incident** sends `PATCH /incidents/{id}` with a severity of
`critical`, `high`, `medium` or `low`. Any admin or operator can change the
severity; there is no team check. The severity is stored and shown; nothing
else changes: no priority, no Response Mode, no paging, no notice, no
timeline entry. A change by the owner counts as their activity.

The priority cannot be changed by anyone after creation: the update route has
no priority field. Moving the incident to another service keeps the priority
too.

*In the code:* `backend/api/routes/incidents.py` (`update_incident`),
`backend/api/schemas.py` (`IncidentUpdate`), `backend/db/models.py`
(`Incident.priority`).

### When someone moves an incident to another service

**Who can do it:** admins; operators on the incident's team. **Manage
incident** with another service and a handoff note.

**What happens:**
1. The incident takes the new service; a reassignment to a team is dropped,
   so the new service's team handles it.
2. The timeline says `Moved from <old service> to <new service>. Note:
   <note>`.
3. If the incident is open or in progress: the owner is released, staged
   notifications are cancelled, and in `page` mode the chain matching the new
   service and the (unchanged) priority starts a new round from level 1. With
   no matching chain the run is cancelled and the timeline says `No
   escalation chain matches the new service and priority; no responder was
   paged.`
4. A resolved or merged incident only records the new service.
5. Channel cards: for an open or in-progress incident, the cards are edited
   in place, and channels scoped only to the team it left get one last edit
   saying **Moved to another team**. For a resolved or merged incident that
   changes team, only the old team's scoped channels get that edit; the new
   team's channels get nothing, unless the same change resolves it, which
   sends them the "Incident resolved" event.

Nobody gets an Inbox notice, including a released owner.

**When it is refused:** not allowed: `403` `Only an admin or a member of this
incident's team can move it to another service.`; no note: `422` `A handoff
note is required to move an incident to another service.`; unknown service:
`404` `Service not found`.

*In the code:* `backend/api/routes/incidents.py` (`update_incident`),
`backend/paging/escalation.py` (`restart_chain_for_handoff`, `cancel_chain`).

### When someone reassigns an incident to another team

**Who can do it:** admins; operators on the incident's current team.
**Reassign** on the incident page (`POST /incidents/{id}/reassign`, with a
team and a required note of up to 500 characters), or **Hand off to team**
for several incidents (bulk `handoff`). `GET /incidents/{id}/reassign-options`
shows, for each other team, which chain would page or why none would.

**What happens:**
1. The incident is handed to the team (back to the service's own team clears
   the reassignment). The service does not change.
2. The owner is released, any takeover request is cleared, and staged
   notifications are cancelled.
3. The timeline says `Reassigned from <team or no team> to <team>. <outcome>
   Note: <note>`, where the outcome is `Paging <chain> from the first level.`,
   `<team> has no active Escalation Chain, so nobody was paged.`, or, for an
   incident in `notify` mode, `<priority> incidents notify instead of paging,
   so <team>'s members got an Inbox notice.` (the incident's own priority is
   named, whatever it is).
4. In `page` mode: the team's chain starts a new round from level 1 (a chain
   linked to one of the team's services for this priority, else an
   unfiltered link, else the team's oldest active chain). With none, the run
   is cancelled.
5. In `notify` mode: the run, if any, is left as it is, and every member of
   the new team except you gets "Reassigned to <team>: <title>"
   (`<you> reassigned it to your team. Note: <note>`).
6. The released owner, if not you, gets "Reassigned to <team>: <title>"
   (`<you> reassigned it, so you no longer own it. Note: <note>`).
7. Channel cards are edited; the old team's scoped channels get the **Moved
   to another team** edit.

From then on the new team's rules apply to take, resolve, force take, the
team filter, team-scoped channels and a later reopen.

**When it is refused:**

| Condition | Response |
|---|---|
| Resolved or merged | `409` `The incident is resolved.` / `merged.` |
| Not allowed | `403` `Only an admin or a member of this incident's team can reassign it.` |
| Unknown team | `404` `Team not found` |
| The team already handles it | `409` `<team> already handles this incident.` |
| Blank note | `422` validation error `A note for the new team is required.` |
| Bulk: no team, or no note | `422` `Choose the team to hand these incidents to.` / `A note for the new team is required.` |
| Bulk: unknown team or incident | `404` `Team not found` / `Incident <id> not found` |
| Bulk: an incident closed | `409` `"<title>" is <status>; nothing was handed off.` |
| Bulk: an incident you may not reassign (not on its team) | `403` `Only an admin or a member of its team can hand off "<title>"; nothing was handed off.` |
| Bulk: an incident already with that team | `409` `<team> already handles "<title>"; nothing was handed off.` |

*In the code:* `backend/api/routes/incidents.py` (`reassign_incident`,
`get_reassign_options`, `_bulk_handoff`), `backend/paging/reassign.py`
(`reassign_to_team`, `select_chain_for_team`, `reassign_options`).

### When someone asks for responders

An incident can have up to three responders besides its owner, shown under
**Also responding**. Pending requests count toward the three.

**Who can do it:** admins; the owner; operators on the incident's team.

**Add responders** (`POST /incidents/{id}/responders`, up to three people and
an optional message):
- Admins can add any active admin or operator. Everyone else can add only
  members of the incident's team (anyone when it has no team).
- Each person is paged once through their own My Routing, as if a level
  targeted them: quiet hours apply (P0 breaks through), Maintenance Windows
  never hold it, and if the incident has an owner they get only their first
  stage. Each gets the Inbox notice "<you> asked for your help: <title>"
  with your message (or `Open the incident to join the response.`).
- The timeline says `Asked <names> to help. Message: <message>`.
- Adding someone who had a pending request cancels that request.

**Request someone from another team** (`POST /incidents/{id}/responder-requests`):
- Each person gets the Inbox notice "<you> asked you to join: <title>" and,
  when workspace email is set up, an email naming you, with a link built from
  the configured public URL only. The timeline says `Asked <name> to join as
  a responder.` (for several people, `Asked <names> to join as
  responders.`), followed by ` Message: <message>` when you wrote one.
- Only that person can accept or decline. Accepting makes them a responder
  (they are not paged); declining does not. Either way the timeline records
  it and you get an Inbox notice ("<name> joined as a responder" or "<name>
  declined to join").
- An unanswered request expires after 30 minutes on the scheduler pass: the
  timeline says `The request for <name> to join the responders expired after
  30 minutes.` and you get "<name> didn't answer within 30 minutes".
- Resolving or combining the incident cancels pending requests silently.

**Remove a responder** (`DELETE /incidents/{id}/responders/{user_id}`): the
same people, or the responder themselves. Their staged notifications stop
unless the chain paged them in the current round. The timeline says `Removed
<name> from the responders.` or `Left the responders.`

Responders do not own the incident and gain no right to resolve it.

**When it is refused:**

| Condition | Response |
|---|---|
| Not allowed | `403` `Only an admin, the owner, or a member of this incident's team can change its responders.` |
| Resolved or merged | `409` `The incident is resolved.` / `merged.` |
| The person owns it, is already a responder, or was already asked | `409` `<name> already owns this incident.` / `<name> is already a responder.` / `<name> was already asked.` |
| The person is a viewer, inactive or not a member | `422` `<name> can't respond to incidents.` |
| Anyone but an admin adding someone off the team | `403` `<name> isn't on <team>, the team handling this incident. Send them a request to join, or ask an admin to add them.` |
| A request for someone on the team (or any request when the incident has no team) | `409` `Add <name> directly; no request is needed.` |
| Over three | `409` `An incident can have up to 3 responders, counting people asked who haven't answered yet. ...` |
| Answering someone else's request | `403` `Only <name> can answer this request.` |
| Answering twice, or after 30 minutes | `409` `This request was already <status>.` / `This request expired.` |
| Removing someone who is not a responder | `404` `That person isn't a responder on this incident.` |

*In the code:* `backend/api/routes/incidents.py` (`add_incident_responders`,
`request_incident_responders`, `accept_responder_request`,
`decline_responder_request`, `remove_incident_responder`),
`backend/paging/responders.py` (`add_responders`, `request_responders`,
`answer_request`, `remove_responder`, `expire_due_requests`,
`send_request_emails`).

### When someone comments

**Who can do it:** any admin or operator, on an incident in any status.
`POST /incidents/{id}/comments`, 1 to 5,000 characters.

**What happens:** the comment is saved and shown on the timeline as "<name>
commented". Every workspace member mentioned as `@username` (other than you)
gets the Inbox notice "<you> mentioned you" with the first 200 characters. A
comment by the owner counts as their activity.

**Deleting a comment:** its author or an admin
(`DELETE /incidents/{id}/comments/{comment_id}`). Otherwise `403` `Only the
author or an admin can delete this comment.`; an unknown comment `404`
`Comment not found`. Timeline lifecycle entries such as `Acknowledged the
incident (via web_ui).` are stored as comments in the actor's name, so their
author can delete them too.

*In the code:* `backend/api/routes/incidents.py` (`create_incident_comment`,
`delete_incident_comment`), `backend/notifications/service.py`
(`parse_mentions`), `backend/services/incident_timeline.py`
(`record_lifecycle_comment`).

### When someone combines incidents

**Who can do it:** admins; operators on the team of every incident being
folded in. **Combine** on the incident list (two or more selected), or
`POST /incidents/{primary_id}/combine` with the others and an optional note.
The primary needs no permission check and may be in any status except
merged.

**What happens, for each incident folded in:**
1. Its AI sessions that are queued, active or waiting for an approval are
   stopped.
2. Its comments move to the primary.
3. Its owner is released.
4. Its status becomes `merged`, pointing at the primary; its chain run,
   staged notifications and pending responder requests stop.
5. Its former owner, if not you, gets "Incident combined: <title>" with the
   body `<you> combined this incident into "<primary title>".`, linking to
   the primary.
6. The primary gets the comment `Combined incident "<title>" (<first 8
   characters of the id>...) into this incident.` in your name, and your note
   as another comment. (The product writes these two texts with typographic
   quotation marks and an ellipsis character.)
7. After commit, each folded incident's channel cards get the "Incident
   resolved" event.

A merged incident keeps its alert fingerprint: a re-fire acts on the primary.
Tickets are not moved. Its Slack and Discord cards keep their action buttons,
because only a `resolved` status hides them: Resolve, Escalate and Start AI
Session stay, and Acknowledge comes back because the owner was released.
Pressing Acknowledge or Resolve there answers `already resolved`, and
Escalate answers that there is no further escalation target.

**When it is refused:** primary missing: `404` `Primary incident not found`;
primary merged: `409` `Primary incident is itself merged into another
incident.`; combining an incident into itself: `400` `An incident cannot be
combined into itself.`; a missing secondary: `404` `Secondary incident <id>
not found`; one already merged: `409` `Incident <id> is already merged.`; not
allowed: `403` `Only an admin or a member of the team handling "<title>" can
combine it into another incident.`

*In the code:* `backend/api/routes/incidents.py` (`combine_incidents`),
`backend/db/repos.py` (`IncidentRepo.combine_into`,
`IncidentCommentRepo.repoint`).

### When an admin deletes incidents

**Who can do it:** admins. The trash icon on the incident page, or **Delete**
on the incident list (bulk `delete`).

**What happens:** the incident and every incident combined into it, directly
or through another merged one, are deleted permanently with their timeline,
AI sessions, comments, paging state and approvals. Pending AI auto-starts and
session workflows are cancelled first. Activity keeps one entry per deleted
incident (`incident_deleted`, tool `delete_incident` or
`bulk_delete_incidents`); an entry for a merged incident also names the one
it was combined into. Activity also keeps the deleted AI sessions' earlier
entries, detached from the session; the alerts' delivery log rows, the bot
action audit rows and the memories learned from the incident are kept with
their link to it cleared. `POST /incidents/merged-into` lists the merged ones
first, so the confirmation can name them. Nobody is notified.

**When it is refused:** an operator: `403` (`Only Admins can permanently
delete incidents.` in bulk); an unknown id: `404`. Bulk delete is all or
nothing.

*In the code:* `backend/api/routes/incidents.py` (`delete_incident`,
`_delete_incidents`, `_record_incident_deletion`,
`list_incidents_merged_into`), `backend/db/repos.py`
(`IncidentRepo.delete_permanently`, `IncidentRepo.list_merged_tree`).

### When someone runs a bulk action from the incident list

`POST /incidents/bulk` takes up to 200 incident ids and one action.

| Action | Menu item | All or nothing? | Notes |
|---|---|---|---|
| `acknowledge` | **Acknowledge** (enabled when every selected incident is open) | No: each incident succeeds or fails on its own, with the reason. | The Take or assign rule per incident. Also moves `open` to `in_progress`. Cards are edited in place (a channel that cannot edit and already holds a card gets a new one when the status changed); no "acknowledged" card event and no ticket move. |
| `reassign` | (API only) | No | Assigns `user_id` (`400` `reassign requires user_id` without one). |
| `resolve` | **Mark as resolved** | Yes | See "When someone resolves". |
| `reopen` | **Reopen** | Yes | See "When someone reopens". |
| `handoff` | **Hand off to team** | Yes | See "When someone reassigns". |
| `delete` | **Delete** (admins) | Yes | See "When an admin deletes". |

*In the code:* `backend/api/routes/incidents.py` (`bulk_incident_action`),
`backend/api/schemas.py` (`IncidentBulkActionRequest`),
`frontend/app/dashboard/incidents/page.tsx`.

### When someone writes the postmortem, or reads the incident

- **Postmortem:** everyone can read it; admins and operators on the
  incident's team write it (`PUT /incidents/{id}/postmortem`; otherwise `403`
  `Only an admin or a member of this incident's team can write its
  postmortem. Ask one of them.`). `POST .../postmortem/draft` (admins and
  operators) builds a draft from the AI session trail without saving.
  `POST .../postmortem/memory-candidates` (admins and operators) turns each
  bullet under the postmortem's Memory candidates into a memory for the
  incident's service, skipping one whose title a memory of that service
  already has. It follows the memory rules: an operator only for a service
  one of their teams owns (`403` `Operators can assign memories only to
  services owned by their teams.`), and only an admin for an incident with no
  service (`403` `Global memories require an Admin.`); with no postmortem
  saved it answers `400` `Save the postmortem before extracting memory
  candidates.` See the [Postmortem Guide](postmortem-guide.md).
- **Read-only:** `GET /incidents/{id}/paging` (owner, takeover request,
  Maintenance Window, which buttons apply to you), `/chain` (run state and
  every page record), `/merged` and `/integration-links` (commits, pull
  requests and tickets linked by integrations) need only sign-in;
  `/timeline` and `/sessions` need an admin or operator.

## The same actions from other surfaces

### When the API is called with a token

The same routes as the web app, with `Authorization: Bearer omk_...`. A token
acts as its creator, with the lower of the token's role and the creator's
current role, and team rules use the creator's teams. The Inbox and its
preferences, and My Routing, refuse tokens with `401` `API tokens are not
accepted for this endpoint`. There is no REST route for Snooze or Escalate
now. See [API Tokens](api-tokens.md).

*In the code:* `backend/auth/roles.py` (`request_role`),
`backend/api/auth.py` (`reject_api_tokens`).

### When someone presses a Slack or Discord card button

Cards in Slack and Discord Notification Channels carry **Acknowledge**
(while nobody owns the incident, so it comes back after a release),
**Resolve**, **Escalate** and **Start AI Session** when the channel's verified
actions are turned on and the incident is not resolved. A Slack channel card
also carries **View in OpsMender** whether or not actions are on; a Discord
card has no View button, only the incident link in its text. A personal Slack
DM page and the card in a per-incident Slack channel carry no action buttons,
only **View in OpsMender** when `OPSMENDER_PUBLIC_URL` is set.

**What happens on a press:**
1. Slack: the request must verify against an enabled Slack channel's signing
   secret (otherwise `403` `{"error": "invalid_signature"}`). Discord: the
   interaction signature is checked; the answer is deferred and private.
2. The channel must belong to the workspace, be enabled, have verified
   actions turned on, and the press must name a user and carry an id.
3. A repeated delivery of the same press returns the earlier result and
   changes nothing.
4. The presser must have a verified identity link to an active OpsMender
   admin or operator who is a workspace member.
5. The action runs:
   - **Acknowledge:** the Acknowledge rule (a refusal changes nothing). Once
     it passes, the incident's queued AI sessions are cancelled whatever the
     press finds next. If you already own it, the press counts as activity on
     your lock and answers `already acknowledged`; someone else's: `found
     another responder already owns`; resolved or merged: `already
     resolved`. Linked tickets are not moved. See "Acknowledge by entry
     point".
   - **Resolve:** the Resolve rule. Queued sessions are cancelled, the run
     cancelled, the status set, and `Resolved the incident.` written. Running
     AI sessions are not stopped and tickets are not moved.
   - **Escalate:** see "When someone escalates now".
   - **Start AI Session:** see the [AI sessions part](product-behavior-ai-sessions.md).
6. Every press that reaches the action coordinator is recorded in the bot
   action audit: verified, applied (with the result), rejected (with the
   reason), deduplicated, or refused before it ran. A press sent without an
   incident or a user, or with an unknown action, is answered without an
   audit row (Slack: `Could not identify the incident from that action.` or
   `Slack didn't tell us who clicked the button.`, and an unknown action on
   a card with an incident id gets `Action rejected: unsupported_action.`;
   Discord: `Could not identify that incident action.`).
7. After Acknowledge or Resolve the cards are updated through the same
   delivery the web uses. Slack shows the presser a private answer, such as
   `acknowledged incident *<title>*.`

**Refusal answers:** `Your Slack account isn't linked to OpsMender. Ask an
admin to add an identity link, then try again.` (Discord says `Your Discord
account`), `Your linked OpsMender
account is inactive.`, `Your OpsMender role cannot perform this action.`,
`Only an admin, a member of this incident's team or someone its Escalation
Chain paged can acknowledge it.`, the Resolve rule's message, `Take the
incident first. Only its owner or an admin can start, stop or steer its AI
session.` (Start AI Session), `That incident no longer exists.`, `Native
actions are disabled for this channel.`, `That action is already being
processed.`, otherwise `Action rejected: <code>.`

*In the code:* `backend/api/routes/slack_paging.py` (`slack_interactions`,
`process_interaction`), `backend/api/routes/bot_webhooks.py`
(`discord_webhook`), `backend/bots/native_callbacks.py`,
`backend/bots/actions.py` (`execute_verified_native_action`,
`execute_incident_action`, `resolve_external_actor`),
`backend/paging/slack_cards.py` (`build_page_card_blocks`).

### When someone runs a Slack slash command

`/ack`, `/take`, `/release`, `/resolve`, `/snooze` (registered as
`/snooze-escalation`) and `/status` (registered as `/opsmender-status`), at
`/bot/slack/commands` or over Socket Mode. Each answer is private.

- The caller needs a verified identity link to an active admin or operator;
  otherwise `Your Slack account isn't linked to OpsMender. Ask an admin to
  verify your identity link and role, then try again.`
- Without an incident id, the command uses your newest page on an open
  incident whose run is live, or whose run is exhausted and whose page to you
  was sent in the last 24 hours. Without one: ``Usage: `<command>
  <incident-id>` (no active page found for your account).``

| Command | What it does | Answers |
|---|---|---|
| `/ack` | Acknowledge (Acknowledge rule). On a new owner, cards get the "acknowledged" event. | `You acknowledged *<title>*.` (the run is now held), `You recorded *<title>*.` (no live run; also on a resolved or merged incident, where nothing changes), ``*<title>* is owned by <owner>. Use `/take` to request a takeover.`` (a chain run exists) or `*<title>* is owned by <owner>. Ask them to release it, or use Force take in OpsMender with a reason.` (no chain run) |
| `/take` | Take, or a takeover request. | `You're now assigned to *<title>*.`, `Take-over requested for *<title>*. Current owner has 5 minutes to confirm.`, `You already own *<title>*.`, `*<title>* is already <status>.`, or the no-chain message |
| `/release` | Release (owner or admin). | `Released *<title>*. Escalation resumed at the next level.`, `Released *<title>*.`, `Only the owner or an admin can release *<title>*.`, `*<title>* has no active assignee.` |
| `/resolve` | Resolve rule; cancels the run and sets `resolved`, even on a merged incident, which then shows as resolved. Writes no "Resolved" timeline comment, leaves running and queued AI sessions alone and does not move tickets. Cards get the "resolved" event unless it was already resolved. | `Marked *<title>* resolved.` |
| `/snooze` | See "When someone snoozes". | |
| `/status` | Run status, step and next check, and the owner; the step is the level's index counted from 0. With no id and no qualifying page, up to ten running or snoozed runs. | |

`/ack` and `/take` refuse with `You can't take *<title>*: <Acknowledge rule
message>`, `/resolve` with `You can't resolve *<title>*: <Resolve rule
message>`. Other answers: `That incident no longer exists.`, ``Unknown
command `<command>`. Supported: ...`` (listing the commands and their two
alias names), `Missing command.` and `Slack didn't tell us who ran the
command.` Slash commands write no bot action audit rows.

*In the code:* `backend/api/routes/slack_paging.py` (`process_command`,
`_handle_slash`, `_latest_user_incident_id`, `EXHAUSTED_PAGE_WINDOW`).

### When an incident card goes to Microsoft Teams

A **Microsoft Teams (Workflows)** channel posts a new card for each incident
event (it cannot edit one). Its Acknowledge, Resolve, Escalate and Start AI
session buttons are signed links to OpsMender's confirm page (next section).
It takes the Respond lane only, gets no AI session posts, and is never a My
Routing stage (a stage on one is skipped with `channel_posts_only`). It
posts at most 20 cards in 5 minutes; past that, or while the workflow is not
answering, a card is **held** ("Held for ..." on the timeline) and the
scheduler later posts the incident's current state, open incidents and P0
first, for holds up to an hour old.

The older **Microsoft Teams** channel type sends nothing while the Teams bot
is being rebuilt; a button on one of its old cards answers with that reason
and changes nothing, and pages to saved Teams contact methods are recorded as
skipped with `teams_rebuilding`. See [Microsoft Teams](teams-paging-surface.md).

*In the code:* `backend/bots/capabilities.py` (`PLATFORM_CAPABILITIES`,
`TEAMS_REBUILDING`), `backend/bots/post_budget.py`, `backend/bots/notifier.py`
(`_deliver`, `post_held_cards`), `backend/api/routes/teams_paging.py`
(`teams_activity`).

### When someone opens a signed action link

Only Teams Workflows cards carry them. Opening a link never acts: it opens
`/actions/confirm` with the token in the URL fragment.

**What happens:** the person signs in. `POST /action-links/preview` shows the
action, the incident and whether the link is ready, used, expired, from a
channel that is now off, or invalid; it changes nothing. **Confirm**
(`POST /action-links/confirm`) runs the action once, under the signed-in
person's own role, through the same code as a chat button (`via link`), then
updates the cards. A link works once; a refused attempt does not use it up.
Every confirm, run or refused, writes an Activity entry `action_link`. Links
last 24 hours by default (`OPSMENDER_ACTION_LINK_TTL_MINUTES`, held between 5
minutes and 7 days).

**When it is refused:** not an admin or operator: `403` `Your OpsMender role
cannot perform this action.`; invalid: `400` `This link is not valid.`;
channel off: `409` `The Notification Channel that posted this link is turned
off.`; used: `409` `This link was already used.`; expired: `410` `This link
has expired. Open the incident to act there.`; an AI session that could not
start: `409` `The AI session did not start: <reason>`; the action's own rule:
`403` with the chat refusal text.

*In the code:* `backend/bots/action_links.py` (`action_link`, `read_link`,
`use_link`, `link_ttl`), `backend/api/routes/action_links.py`.

### When someone answers a phone page

A Voice Call page reads the organization, the severity word of the priority,
the service and the title. With `OPSMENDER_PUBLIC_URL` set, it offers a
keypad menu through a signed link that lasts 30 minutes; without it the call
only reads. Answering does not acknowledge.

Keys `1`, `2` and `3` first check that the person is still an active admin or
operator and a workspace member (`You can't act on this incident. Goodbye.`).

| Key | What happens | Says |
|---|---|---|
| `1` | Acknowledge rule, then acknowledge (via `voice`); cards get the "acknowledged" event. | `Incident acknowledged. You are now the owner. Goodbye.`, `You already own this incident. Goodbye.`, `Someone else already owns this incident. Goodbye.`, `This incident is already resolved. Goodbye.`, or the team rule message |
| `2` | Escalate now. | See "When someone escalates now". |
| `3` | Resolve rule; resolves, stops AI sessions, writes `Resolved the incident from a phone page.`, cards get "resolved". | `Incident resolved. Goodbye.`, `This incident was already resolved. Goodbye.`, `Only this incident's team or an admin can resolve it. Goodbye.` |
| `*` | Reads the page again. | |

An invalid or expired link says `This acknowledgement link is invalid or has
expired. Goodbye.`; an incident that no longer exists, `That incident could
not be found. Goodbye.`; any other key, `No acknowledgement was recorded.
Goodbye.`; no key pressed in time, `No input received. Goodbye.`

*In the code:* `backend/api/routes/voice.py` (`voice_ack`,
`encode_voice_ack_token`), `backend/paging/page_text.py`
(`format_voice_summary`, `format_voice_menu_twiml`,
`build_voice_page_content`).

### When someone uses another chat platform or a phone browser

Telegram, Mattermost, Matrix, WhatsApp and the other chat platforms receive
the card text with a link to the incident; their text commands list and show
incidents and sessions and answer approvals, but cannot acknowledge or
resolve. There are no separate mobile pages: the incident page adapts to a
phone and calls the same routes.

*In the code:* `backend/bots/dispatcher.py`, `backend/bots/capabilities.py`.

## Paging and escalation

### When a level fires

A chain belongs to a team and has ordered levels. Each level targets a
**user**, a **team** or a **Roster**, with a timeout (180 seconds by default,
10 seconds to 24 hours).

| Target | Who is paged |
|---|---|
| User | That person, if an active admin or operator and a workspace member. |
| Team | Every active admin and operator on the team, at once. |
| Roster | The person on call at that moment, if the Roster is enabled and they are an active admin or operator. |

**Who is on call.** An override covering the moment wins, even outside the
coverage window, as long as at least one rotation member can still be paged;
a Roster whose members were all removed, deactivated or made viewers has
nobody on call, override or not. Otherwise nobody is on call outside the
coverage window.
Inside it, the shift that started at the latest handoff (the coverage start)
belongs to the member whose turn it is: the number of shifts since the Start
Date, modulo the members, with a daily, weekly or custom shift length in the
Roster's time zone. A member who was removed, deactivated or made a viewer
keeps their place, and their shifts pass to the next member who can be
paged. Overrides whose covering person is inactive or deleted are ignored.
Admins and operators can create and delete overrides through the API; the
covering person must be an eligible member of the Roster's team.

**When a level fires:**
1. Its targets are resolved at that moment. A person already paged at this
   level in this round is not paged again.
2. Each person gets a page record and is reached through their routing (next
   section).
3. If nobody is eligible, the timeline says `Skipped escalation step <N>: no
   eligible responders.` and the next level fires at once.
4. Otherwise the level's timeout starts, and so does its wait ceiling: 10
   minutes for P0 and P1, 20 for P2 and P3.
5. If people were paged but no delivery went through, the timeline says
   `Escalation step <N> reached nobody (<who>: <reason>; ...); its timeout
   still applies.` or `... (no delivery channel succeeded); its timeout still
   applies.`
6. From level 2 on, when the level paged someone, the timeline says
   `Escalated to step <N>.` and the Notification Channels get an "Incident
   escalated" post with the responder, the previous responder and the
   Escalation level. That level fact is the level's index counted from 0, so
   level 2 shows `1`.

A reassignment, a service move and a reopen start a **new round**, so
people can be paged again. Deleting a level from a chain also starts a new
round for every live run of that chain, at the level it had reached, so
people paged earlier no longer count as paged in the current round (which
the Acknowledge rule reads).

*In the code:* `backend/paging/escalation.py` (`_resolve_step_targets`,
`_fire_step`, `_fire_next_level`, `LEVEL_WAIT_CEILING`,
`_notify_escalation`), `backend/paging/on_call.py` (`on_call_at`),
`backend/paging/on_call_context.py` (`load_on_call_context`),
`backend/api/schemas.py` (`EscalationStepCreate`),
`backend/api/routes/paging.py` (`create_roster_override`),
`backend/db/repos.py` (`EscalationStepRepo.delete`),
`backend/paging/reassign.py` (`paged_in_current_run`),
`backend/bots/incident_card.py` (`incident_card_facts`).

### When a page goes out to one person

**What happens** for each person a level (or a responder request) pages:
1. **Maintenance Window** (not for responder requests): a window covering
   the incident's service or team, or the Roster of this level, holds the
   page. Recorded as skipped, `maintenance_window`.
2. **Quiet hours** in My Routing: hold the page while active, unless the
   incident is P0, unless it is at or above the person's break-through
   priority, and never when they are paged as a Roster's on-call person.
   Recorded as skipped, `quiet_hours`.
3. **Staged routing:** if the person's My Routing for this priority is a list
   of stages, the first stage is sent now and the rest wait (next section).
4. **Immediate routing:** otherwise each delivery key saved for this priority
   (`slack_dm`, `email`, `sms`, `voice`, and the Teams keys) is tried at once.
   With nothing saved for this priority, email to the account address. A
   priority saved with an empty list sends nothing.
5. For each key: if the same page (same round and level) already went out on
   that key within the workspace's dedup window, it is skipped as `dedup`;
   for a responder request, which has no level, any page to that person on
   that key for this incident within the window counts.
   A Teams key is skipped (`teams_rebuilding`), a missing address is skipped
   (`no_recipient`), an unconfigured channel is skipped
   (`channel_unconfigured`); otherwise it is sent and recorded `sent` or
   `failed`. The account phone is the default for SMS and voice.

Every attempt is a page record, shown on the timeline with its reason. A
failed delivery is not retried and does not fall back to another channel.

```mermaid
flowchart TD
    A["A level pages a person"] --> B{"Maintenance Window<br/>covers it?"}
    B -->|"yes"| S1["Skipped, maintenance window"]
    B -->|"no"| C{"Quiet hours hold it?"}
    C -->|"yes"| S2["Skipped, quiet hours"]
    C -->|"no"| D{"My Routing for this<br/>priority has stages?"}
    D -->|"yes"| E["Stage 1 now,<br/>later stages after their waits"]
    D -->|"no"| F["Each saved key now,<br/>email if nothing saved"]
    F --> G{"Same page on this key<br/>inside the dedup window?"}
    G -->|"yes"| S3["Skipped, dedup"]
    G -->|"no"| H["Sent, failed or skipped<br/>per key"]
```

*In the code:* `backend/paging/dispatch.py` (`dispatch_page`,
`quiet_hours_block`, `resolve_channels`), `backend/db/repos.py`
(`IncidentPageRepo.has_recent_delivery`).

### When My Routing has stages

A priority's routing can hold up to three stages, each a channel and a wait
(three minutes when none is saved). A stage is a delivery key or an enabled
Notification Channel; a chat channel stage posts to that channel's first
allowed chat, a shared channel, not a direct message.

- Stage 1 goes out when the person is paged; each later stage goes out after
  the previous stage's wait, on the scheduler pass.
- One run per person and incident: paging the person again while it runs
  does nothing; once finished, a new page starts it over.
- Someone paged after the incident has an owner gets only stage 1.
- Each stage is sent once, never retried, and does not use the dedup window.
- A stage on a disabled or removed channel is skipped (`channel_unconfigured`),
  on the old Teams type `teams_rebuilding`, on a Teams Workflows channel
  `channel_posts_only`; the next stage still waits its turn.
- It stops when anyone acknowledges (all people on the incident), when the
  incident is resolved, merged, reassigned, moved or deleted, when the person
  is removed as a responder (unless the chain paged them this round), and
  when the person is deactivated or stops being an admin or operator.

Stage records appear on the incident timeline as "Escalation step <stage
number> fired".

*In the code:* `backend/paging/notification_escalation.py`
(`start_escalation`, `_advance`, `stop_escalation`, `stop_for_user`,
`build_notification_sender`), `backend/paging/routing.py` (`parse_stages`,
`MAX_STAGES`, `DEFAULT_DELAY_SECONDS`).

### When a level's time is up

When a level's timeout passes and nobody owns the incident, the level still
waits while anyone it paged is going through their stages: until each such
person's last stage has gone out plus that stage's wait (no extra wait when
the last stage could not be sent). Someone with no stages, or who is no
longer an active admin or operator, holds nothing. The wait never runs past
the level's ceiling (10 minutes after it paged for P0 and P1, 20 for P2 and
P3), but a timeout longer than the ceiling still applies. Then the next level
fires. An acknowledgement ends the wait at once.

*In the code:* `backend/paging/escalation.py` (`_tick_state`, `_level_wait`,
`_answer_window`).

### When nobody answers the last level

**What happens:** when the last level's time is up, when a snooze ends with
no further level, when Escalate now or a Release finds no further level, when
an owner's lock lapses with no further level, or when no remaining level has
anyone eligible, the run ends
`exhausted`:
1. The timeline says `Escalation exhausted: No eligible escalation level
   remains.`, or, when an owner's lock lapsed with no further level,
   `Escalation exhausted: No activity from <owner> for 15 minutes; no further
   level exists.`
2. Once per round, every active member of the chain's team and every active
   person the chain ever paged on this incident get the Inbox notice
   "Escalation exhausted" (`No further escalation level is available. Review
   this incident.`).
3. The Notification Channels get an "Escalation exhausted" post that ends
   `No further responder level is configured.`
4. The incident keeps its status and any owner it still has (an owner whose
   lock lapsed keeps it; a Release has already removed the owner); nobody new
   becomes owner. The chain pages nobody again unless someone reopens,
   reassigns or moves the incident, and nothing repeats. Escalate now does
   nothing on an exhausted run.

*In the code:* `backend/paging/escalation.py` (`_exhaust_chain`,
`_fire_next_level`, `_tick_state`, `escalate_now`, `release_ownership`,
`restart_chain_for_handoff`).

### When paging stops, and what repeats

| Event | Chain run | Staged notifications |
|---|---|---|
| Someone becomes owner | Held by their lock | Stopped for everyone |
| Resolve (any path), Combine | Cancelled | Stopped |
| Snooze | Paused until it ends (or the lock extended) | Unchanged |
| Reassign, service move (live incident) | In `page` mode: new round from level 1, or cancelled when the new team or service has no chain. In `notify` mode: unchanged | Cancelled |
| Release, lock lapse | Next level fires | Unchanged |
| Delete | Removed with the incident | Removed |

Nothing repeats on its own. Each level fires once per round, each stage once,
and an exhausted run stays exhausted. A new round comes from a reopen, a
reassignment or a service move, which restart the run from level 1, and from
deleting a level of the chain, which keeps every live run at the level it
had reached.

*In the code:* `backend/db/repos.py` (`IncidentChainStateRepo.cancel_live`,
`IncidentRepo._stop_paging`), `backend/paging/escalation.py`.

### When the escalation scheduler runs

Every 10 seconds, in the single-process install or the scheduler process of a
distributed one, the scheduler:
1. Sends the staged notification stages that are due.
2. Advances every chain run with something due: a level timeout, a snooze
   end, a lock that lapsed, an expired takeover request. Each run is handled
   on its own, so one failure does not stop the others, and runs another
   scheduler is handling are skipped.
3. Expires responder requests older than 30 minutes.
4. Announces operators' Maintenance Windows that have started.
5. Commits if anything changed, then starts the held Teams Workflows card
   sweep in its own task (one at a time).

A closed incident found with a live run is cancelled there. The state lives
in the database, so a restart picks up where it was.

*In the code:* `backend/paging/scheduler.py` (`EscalationScheduler._tick`,
`_loop`), `backend/paging/escalation.py` (`tick_all_due`),
`backend/db/repos.py` (`IncidentChainStateRepo.list_due`),
`backend/api/app.py`.

## Notifications

There are three separate things: **My Routing** pages you personally (above);
**Notification Channels** receive shared incident and AI session posts; the
**Inbox** holds personal notices. The **Inform** model is the Reports page,
which sends CSV and PDF reports to stakeholders and never pages anyone. See
[Notification Preferences](notification-preferences.md).

### When a Notification Channel gets an incident event

A channel must be enabled and have the `notifications` capability. Its
**lanes**:

- **Respond** (the default when none is set): incident cards and AI session
  posts. Cards carry buttons on Slack and Discord with verified actions on,
  and signed links on Teams Workflows; other platforms get the text with a
  link and `Sign in to OpsMender to acknowledge, resolve, escalate, or start
  an AI session.`
- **Track** (Slack, Discord, Google Chat, EventBridge): one status post per
  incident, in the channel's first chat, without buttons, edited in place on
  Slack, Discord and Google Chat. A channel with both lanes is treated as
  Track for incident cards, so its incident cards carry no buttons.

**Team scope.** A workspace-wide channel gets every incident; a channel
scoped to teams gets only incidents of those teams (the reassigned team,
else the service's team, else the chain's team). An incident with no team
reaches only workspace-wide channels.

**Which events post:**

| Event | When |
|---|---|
| "New incident" | Manual and test incidents only. |
| "Incident acknowledged" | Acknowledge on the web, chat, signed link, `/ack`, keypad `1`. |
| "Incident resolved" | Resolve on the web, chat, signed link, `/resolve`, keypad `3`; each incident folded in by Combine. |
| "Incident escalated" | A level from 2 on fires. |
| "Escalation exhausted" | A run ends exhausted. |
| Edit only ("Incident updated") | Take, assign, release, force take, hand over, reassign, service move, reopen, bulk acknowledge, AI session override. Channels that can edit edit the card they already hold; a channel with no card yet gets nothing; a channel that cannot edit posts nothing either, except a new card when the status changed since its last card (a reopen, a bulk Acknowledge moving `open` to `in_progress`) or the incident moved away from its team. |

A card built earlier never replaces a newer one in the same channel, and
deliveries to one channel for one incident run one at a time. Each delivery
appears on the incident timeline as "Notified <platform>". Nobody is paged
by any of this.

*In the code:* `backend/bots/notifier.py` (`deliver_incident_event`,
`deliver_incident_text`, `_deliver`, `_has_lane`, `_native_actions_ready`,
`_resolve_incident_team`, `INCIDENT_CHAT_EVENTS`),
`backend/api/routes/incidents.py` (`_notify_channels`,
`_refresh_channel_cards`), `backend/bots/incident_card.py`
(`EVENT_HEADLINES`).

### When a notice lands in the Inbox

Every signed-in person has an Inbox (`GET /notifications`, the bell). A
notice is created through one path that honors two personal settings on
**Inbox → Preferences**:

- **Muted categories** (`incident`, `approval`, `session`, `mention`,
  `reliability`, `account`): a muted notice is not created at all.
- **Inbox quiet hours**: the notice is stored but not pushed live; it never
  holds a page.

Incident notices from this part:

| Notice | Who gets it |
|---|---|
| "New incident: <title>" | Every active admin and operator (manual and test incidents). |
| "You were assigned: <title>" | The person someone else assigned. |
| "You no longer own: <title>" | An owner replaced by an assignment. |
| "<name> asked to take over: <title>" | The owner, on a takeover request. |
| "<name> took over: <title>" | The owner, on a Force take. |
| "Reassigned to <team>: <title>" | The owner it released, unless they reassigned it themselves; for an incident in `notify` mode, every member of the new team except the person reassigning. |
| "Incident combined: <title>" | The owner of an incident folded in. |
| "Escalation exhausted" | The chain's team and everyone the chain paged. |
| "<name> asked for your help: <title>" | A responder added directly. |
| "<name> asked you to join: <title>" | A person asked from another team. |
| "<name> joined / declined / didn't answer" | Whoever sent the request. |
| "<name> mentioned you" | Each person @mentioned in a comment. |
| "Alert assigned to another service" | The receiving service's chain responders, on a collision. |
| "Service <name> is flapping ..." | The earliest-joined active admin or operator. |
| "Maintenance window started: <name>" | Admins and the covered teams' members (reliability category). |

Acknowledging, releasing, resolving, reopening, moving to another service and
deleting send no Inbox notice.

*In the code:* `backend/notifications/service.py` (`emit_notification`,
`emit_to_users`, `_muted_categories`, `_inbox_quiet_hours`),
`backend/api/routes/notifications.py`.

### When quiet hours or de-duplication hold something back

- **My Routing quiet hours** hold P1 to P3 pages in a daily window (optional
  weekdays, IANA time zone, windows may cross midnight). P0 always gets
  through, `min_priority_to_break` can let more through, and a Roster's
  on-call person is always paged.
- **Inbox quiet hours** only stop the live push of Inbox notices.
- **Page de-duplication:** with immediate routing, the same page (same round
  and level) is not sent twice on one channel inside the workspace's
  `notification_dedup_window_minutes` (default 10, 0 to 1,440, set by admins).
  Staged stages are not de-duplicated; each is sent once.
- **Inbox de-duplication:** when one event notifies a list of people, each
  person gets it once.
- **Card de-duplication:** a repeated chat press changes nothing and does not
  update the card again.

*In the code:* `backend/paging/dispatch.py` (`quiet_hours_block`),
`backend/notifications/service.py` (`_in_quiet_hours`, `emit_to_users`),
`backend/db/models.py` (`Organization.notification_dedup_window_minutes`).

## SLA timers and the SLA poller

There is no per-incident SLA timer: nothing in OpsMender fires when an
incident stays unacknowledged or unresolved for a set time, beyond the
Escalation Chain's timeouts and the waits between My Routing stages. The
incident stores when it was first
acknowledged (the first time anyone becomes owner, never overwritten) and
when it was resolved; reports use them for MTTA and MTTR.

The **SLA poller** measures uptime of SLA targets and opens incidents for SLO
burn-rate violations. It runs in the single-process install or the scheduler
process, every `OPSMENDER_SLA_POLL_INTERVAL_DEFAULT` seconds (300 by
default), and can be turned off with `OPSMENDER_SLA_POLLER_ENABLED=false`.

**What happens on each pass, for each workspace:**
1. Each active target is probed once per interval across all processes: an
   `http` target with its method and URL (10 seconds timeout, status `200`
   expected unless configured), a `tcp` target by connecting. A target of any
   other kind is not contacted and is recorded as down. The sample is
   marked as in maintenance when a global, service or team Maintenance
   Window covers the target (or names it, or names `*`).
2. For each active SLO with a burn alert threshold, the burn rate over its
   window is the share of the error budget used. Above the threshold, unless
   a Maintenance Window covers the target, and unless an open incident for
   this SLO already exists, a new incident opens: `SLO Violation: <name>`,
   severity `high`, the target's service and that service's priority (P1
   when the target has no service), paging as for any alert. At Tier 0 its
   AI session starts and ticket provisioning is scheduled; at Tier 1 and 2
   neither is. No "New incident" Inbox notice or channel card is sent.
3. The incident is not resolved when the burn rate recovers. A violation that
   continues after the incident was resolved opens a new one on the next
   pass.

See [Reliability](reliability-guide.md) for the uptime math.

*In the code:* `backend/sla/poller.py` (`SLAPoller._tick`, `_check_slos`,
`_probe_and_record`, `_probe_target`, `_target_in_maintenance`),
`backend/db/repos.py` (`SLATargetRepo.claim_poll`,
`IncidentAssignmentRepo.assign`), `backend/config_loader.py` (`SLAConfig`),
`backend/reports/service.py`.
