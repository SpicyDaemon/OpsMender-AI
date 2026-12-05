# Set up your notification preferences

When an incident reaches OpsMender's paging engine, it has to know **how** to reach operators and **when**. The Notifications surface lives under **Paging & On-call** at `/dashboard/paging/notifications` and has three tabs:

- **My Routing**: your personal priority-based routing and the quiet hours
  that hold pages. The Inbox has its own quiet hours; see
  [Quiet hours](#2-quiet-hours).
- **Routing Summary**: a read-only view of how incidents are routed (derived
  from services → escalation chains → rosters → channels). Editable team-level
  routing defaults remain a future candidate.
- **Notification Channels**: the workspace delivery adapters (Slack, Telegram, Signal, WhatsApp, Discord, Mattermost, Matrix, Mailgun Email, SMTP Email, SMS, Microsoft Teams (Workflows), custom). Configure these once; operators route to them. A Microsoft Teams (Workflows) channel posts incident cards to a Teams channel; the older Microsoft Teams channel type sends nothing while the Teams bot is being rebuilt. See [Microsoft Teams](teams-paging-surface.md).

Maintenance Windows remain at `/dashboard/paging/maintenance-windows`.

> **Three separate concepts: don't confuse them.**
> - **Personal Routing (My Routing)**: how *you*, the current on-call operator, get paged.
> - **Notification Channels**: shared team/workspace channels that receive incident + AI-session lifecycle updates (not a paging target).
> - **Inform reports**: viewers/stakeholders receive on-demand or scheduled
>   CSV/PDF reports from the separate Reports page; never paging.

> **How verified chat actions work.** Every Notification
> Channel sends a formatted message with an authenticated OpsMender link.
> Slack and Discord channels can additionally opt into native **Acknowledge,
> Resolve, Escalate, and Start AI Session** buttons after their platform
> verifier is configured. Slack uses signing-secret HMAC verification; Discord
> uses Ed25519 interaction signatures. Each click is mapped to an
> active OpsMender user, checked for Admin/Operator RBAC, deduplicated, and
> audited. The Slack and Discord cards show the same facts as the
> message (Service, Team, Org, Responder, Acknowledged by, Escalation level),
> and once someone acknowledges, the Acknowledge button is left off. After a
> verified Acknowledge or Resolve, the card in the channel is brought up to
> date through the same delivery the web uses: Slack and Discord edit it in
> place. A release, takeover, assignment,
> reassignment, bulk Acknowledge from the incident list, service move or
> reopen edits the Slack and Discord cards already posted in place and posts
> nothing new. Start AI Session
> leaves the card as it is. An older render never replaces a newer card: each
> update carries the moment it was decided, and a channel whose card is already
> newer than that (an escalation delivered late, after someone acknowledged)
> is left as it is, with nothing edited or posted there. What counts is the
> state a card shows, not when it was delivered: a card from an older event
> that merely finished later never hides a newer one, and deliveries to one
> channel for one incident run one at a time. These updates only
> touch Notification Channels and never page anyone. Slack shows the person
> who tapped the result in a message only they can see.
> Other chat platforms still use the link fallback, and message
> edit-in-place is advertised only where an adapter has a verified update path.
> Native buttons require platform-verified callbacks + RBAC; the
> authenticated-link fallback remains universal.
> Tokens alone never mutate incidents, and OpsMender
> never posts a public, unauthenticated action URL. The capability chips on the
> Notification Channels table reflect this honestly: a platform only shows
> **Interactive actions** or **Message updates** once a verified adapter exists.
> A Microsoft Teams (Workflows) card shows **Link buttons**: each button is a
> signed link that opens OpsMender's confirm page, where the person signs in
> and confirms. The older Microsoft Teams channel type posts no cards while the
> Teams bot is being rebuilt, and the buttons on old Teams cards answer with
> the reason and change nothing. See [Microsoft Teams](teams-paging-surface.md).

---

## 1. My Routing: routing by priority

Open the **My Routing** tab. Instead of a checkbox matrix, each incident priority is its own row:

| Priority | Label | What your stages do |
|----------|-------|---------------------|
| **P0** | Critical | Page you, even inside quiet hours. |
| **P1** | High | Page you; quiet hours can hold them back. |
| **P2** | Medium | Nothing: P2 incidents don't page. They appear in the Inbox and on Notification Channels instead. |
| **P3** | Low | Nothing, as for P2. |

Only P0 and P1 incidents start an Escalation Chain, so only those rows are
used when you're paged. The priority comes from the incident's service.

Each priority holds an **ordered notification escalation** of up to **3 stages**. Stage 1 fires immediately; if the incident is still unacknowledged after the stage's configured **wait** (default 3 minutes, per stage), the next stage fires, and so on:

> **P0 example**
> 1. Slack Executive Alerts → wait 3 min
> 2. SMS Primary → wait 3 min
> 3. Telegram Ops

Per stage you pick a **channel** and a **wait**: for non-final stages, the wait before the next stage; for the last stage, the **answer window**, how long the next Escalation Chain level waits for your answer before it pages someone else (it waits at most 10 minutes after the level paged you for P0 and P1, and 20 for P2 and P3, unless that level's own timeout is longer; My Routing warns when your stages and answer window take longer). Reorder stages with the up/down controls and remove with the trash icon. **Add stage** is disabled at 3 stages.

**Escalation stops on acknowledgement or resolution.** Once you (or anyone) acknowledges or resolves the incident, no further stages are delivered. A stage already being sent at that moment still goes out: the acknowledgement or resolution waits for that send to finish, and nothing is sent after it. Each stage is sent once, even when more than one scheduler runs. Someone paged after the incident has an owner (a responder added later, or Escalate now while the owner keeps it) gets only their first stage; the owner keeps the incident. Stages go only to active admins and operators: deactivating someone or making them a Viewer stops their remaining stages at once.

**Channels are driven by your configured Notification Channels, plus workspace Voice/SMS calling.** Any enabled channel (Telegram, Slack, Discord, Email, WhatsApp, Signal, Mattermost, Matrix, and more) is selectable by its friendly name (e.g. "Slack NOC"). A stage that uses an older Microsoft Teams channel, or a saved Teams contact method, is recorded as skipped with the reason `teams_rebuilding`, never as sent, and the next stage fires after its wait. A Microsoft Teams (Workflows) channel posts to a shared Teams channel, so it is not offered as a stage; a stage saved on one through the API is skipped with the reason `channel_posts_only`. See [Microsoft Teams](teams-paging-surface.md). Voice Call and SMS come from **Settings -> Voice & SMS calling** and are disabled in My Routing until configured. If no channels are configured, My Routing shows an empty state with a link to the relevant settings.

If a priority has **no** stages, the incident does **not** notify you for that priority ("Do not notify").

**Chat-capable vs delivery-only:** Slack and Discord support verified
incident actions. Telegram, Mattermost, Matrix, and WhatsApp use the
authenticated-link fallback. Mailgun Email, SMTP Email, and SMS are
delivery-only. Microsoft Teams (Workflows) cards carry signed links to
OpsMender's confirm page. The older Microsoft Teams channel type sends nothing
while the Teams bot is being rebuilt.

**A chat stage posts to a shared channel.** A stage that uses a chat
Notification Channel posts to that channel's first allowed chat, which is a
shared channel, not a direct message to you. Voice and SMS stages call or text
your own number.

**Voice Call stages.** A configured voice stage reads the organization, severity,
service and incident title. Set `OPSMENDER_PUBLIC_URL` to the address your phone
provider can reach to offer the signed keypad menu: `1` acknowledge, `2` escalate,
`3` resolve and `*` repeat. Without that URL the call only reads the summary.
Answering a call or hearing the message does not acknowledge the incident.
Missing calling configuration or a phone number records a skipped attempt;
the next stage still waits for the configured interval. Stages do not retry.

**What "sent" means.** A delivery marked **sent** means the provider accepted
it: the chat API, mail server or phone provider returned success. OpsMender
can't confirm you saw it. Each stage is attempted once: a failed delivery isn't
retried and doesn't fall back to another channel, and stages don't use the
dedup window. The Escalation Chain's timer still runs, so the next level is
paged if nobody acknowledges.

Click **Test notification** (top-right) to send a one-off test to your routed channels. Channels without credentials or a destination are reported as skipped rather than failing.

---

## 2. Quiet hours

There are two quiet-hours settings, and they do different things:

| Setting | Where | What it holds back |
|---------|-------|--------------------|
| **Quiet Hours** in My Routing | **Paging → Notifications → My Routing** | Pages to you. P0 always gets through. |
| **Inbox quiet hours** | **Inbox → Preferences** (`/dashboard/notifications/preferences`) | Live bell updates for new Inbox notices. Never a page. |

My Routing's Quiet Hours section links to the Inbox preferences page, and the
Inbox preferences page links admins and operators to My Routing. The two are
saved separately, so saving one page never changes the other.

### Quiet hours in My Routing

These quiet hours hold back P1 pages to you during a configured window. (P2
and P3 don't page at all, and P0 always gets through.) Enable the panel and
fill in:

- **Time zone**: any IANA name (`UTC`, `America/Los_Angeles`, `Europe/Berlin`).
- **Start / End**: local times. Windows wrap midnight correctly (`22:00 → 07:00`).
- **Days**: the days of week the window applies (e.g. Mon-Fri). Leave all selected for every day.

**What always gets through:**

- **P0 (Critical) pages.** Quiet hours apply to P1, P2 and P3 only.
- **Pages to you as a Roster's on-call person.** When an Escalation Chain
  level targets a Roster and you are on call for it, you are paged even
  inside your quiet hours: being on call is the commitment. Quiet hours still
  apply when a level targets you directly or through a team.

When a page is held back by quiet hours (or by a Maintenance Window), it is
recorded as a skipped delivery with the reason, and the incident timeline
says who wasn't reached and why. The level's timeout still runs, so the next
level is paged if nobody acknowledges.

Saving malformed quiet hours or routing is rejected: times must be 00:00-23:59,
the time zone a valid IANA name, days 0 (Mon) to 6 (Sun), and each priority up
to three stages. The form keeps the break-through priority at P0; through the
API, `min_priority_to_break: "P1"` also lets P1 pages through.

### Inbox quiet hours

Everyone has Inbox quiet hours, Viewers included: open the Inbox and choose
**Preferences**. Turn them on and set a start, an end and a time zone; the
window can wrap midnight (`22:00 → 07:00`). While they are on, new Inbox
notices still land in your Inbox, but the bell doesn't show them live or bump
its badge as they arrive; the badge count catches up within about a minute.
Inbox quiet hours never hold back a page: use the quiet hours in My Routing for
that.

Muting a category on the same page is different: notices in a muted category
are not created at all.

---

## 3. Dedup window

The org admin controls a `notification_dedup_window_minutes` setting under `GET/PUT /organizations/{id}/notification-settings` (default **10**). Within that window, OpsMender won't re-page the same person on the same channel for the same incident. This protects you from getting hammered by an alert that flaps.

If you find you're getting paged twice for the same thing, ask your admin to raise the window. If you find you're missing re-pages on long-running incidents, ask them to lower it.

---

## 4. Maintenance windows

Admins can schedule maintenance windows under `Paging → Maintenance Windows`
(an operator's request waits for an admin's approval):

- **Global** windows cover every alert and page.
- **Service** and **Team** windows cover the selected services, or the
  services the selected teams own.
- **Roster** windows cover pages sent through an escalation level that targets
  the selected Rosters.

Inside the window:

- Matching incoming alerts are dropped at intake.
- A page that a window holds back later is recorded on the incident as not
  delivered, with the reason.
- Non-matching alerts still create incidents and page as usual.
- Approved global, service and team windows cover matching uptime samples,
  which count as up, and prevent new SLO burn incidents while active. Roster
  windows do not cover samples. See [Reliability](reliability-guide.md#maintenance-and-uptime).

A window can repeat with an iCalendar recurrence rule such as
`FREQ=WEEKLY;BYDAY=SU`; see the [Paging Guide](paging-guide.md#7-maintenance-windows).

The Active / Scheduled / Past tabs let you audit what's happening now, what's coming up, and what's already passed. The From / To range filter narrows all three.

---

## 5. Verifying it works

After saving:

1. Click **Test notification** and confirm the per-channel results match what you'd expect (delivered / skipped / failed).
2. Trigger a test alert on a P1 service whose chain pages you directly. Confirm only the channels you selected for P1 fire.
3. Turn on the quiet hours in My Routing, set start/end to **right now** with today's weekday selected, and fire that P1 again. Confirm it's held back and the incident says why. Then fire a P0 and confirm it pages through anyway.
4. As an admin, schedule a global maintenance window covering the next 5 minutes and fire the P1 again. Confirm no page lands.

---

## API reference

| Endpoint | Who | What |
|----------|-----|------|
| `GET /users/me/notification-preferences` | Any user | Returns the caller's pref row; creates an empty one on first call. |
| `PUT /users/me/notification-preferences` | Any user | Partial update: pass only the keys you want to change. `routing` is `{priority: [{channel_id, delay_seconds}, ...]}` (ordered stages, max 3); legacy `{priority: ["channel_key", ...]}` is still accepted and read as stages. A new stage must name a delivery key (`email`, `sms`, `voice` and the older keys) or an enabled Notification Channel of the workspace, or the save is refused with 422; a stage already saved on a channel disabled or removed since is kept and skipped when paging. Quiet hours use `weekday_start`/`weekday_end`, optional `days` (Mon=0..Sun=6), `time_zone`; `min_priority_to_break: "P0"` keeps P0 always paging. |
| `POST /users/me/notification-preferences/test` | Any user | Sends a one-off test notification to the caller's routed channels; returns per-channel `{channel, status, detail}`. Never fails on per-channel delivery errors. |
| `GET /bot-connectors/routing-channels` | Any user | The workspace's Notification Channels for My Routing: each channel's `id`, `name`, `platform` and `is_enabled`, and nothing else. The full `GET /bot-connectors` and every change stay admin-only. |
| `GET /notifications/preferences`, `PUT /notifications/preferences` | Any user | The Inbox preferences page: muted Inbox categories and Inbox quiet hours (`enabled`, `start`, `end`, `tz`), which never hold back a page. |
| `GET /organizations/{id}/notification-settings` | Admin | Returns `notification_dedup_window_minutes`. |
| `PUT /organizations/{id}/notification-settings` | Admin | Updates `notification_dedup_window_minutes` (0-1440). |
| `POST /maintenance-windows` | Admin or operator (an operator's window waits for approval) | Accepts `description`, `scope_type` (`global`/`service`/`roster`/`team`), `scope_id`/`scope_ids`, and an optional `rrule` (rejected with 422 if it can't be read or repeats more often than hourly). |
| `GET /incidents/{id}/paging` | Any user | Returns `suppressed_by_maintenance_window` when applicable. |

---

## Notification Channels (configured delivery adapters)

The **Notification Channels** tab (Admin) is where delivery adapters are
configured. Anyone else sees the tab as a read-only list of each channel's
name, platform and whether it is enabled. Every channel has one or both delivery lanes:

- **Respond**: fast operator-facing delivery and verified actions where the
  platform supports them.
- **Track**: one-way shared lifecycle status for Slack, Discord, Google Chat,
  or AWS EventBridge. Slack, Discord, and Google Chat update one post in
  place; EventBridge emits a structured event when an incident is created,
  acknowledged, escalated or resolved. Changes that only edit cards, such as a
  bulk Acknowledge from the incident list (see the list above), edit the
  Slack, Discord and Google Chat posts and do not reach EventBridge.

A Microsoft Teams (Workflows) channel takes the Respond lane only: it posts a
new card for each change and cannot edit one in place. The older Microsoft
Teams channel type receives nothing in either lane while the Teams bot is
being rebuilt. See [Microsoft Teams](teams-paging-surface.md).

Each channel has a friendly name and provider details that live here only.

Adding a channel here makes it immediately routable in **My Routing** with no further changes: the routing layer routes to *configured channels*, not to platform types, so new providers never require routing changes. A Microsoft Teams (Workflows) channel is the exception: it posts to a shared channel and is not a My Routing stage.

Each channel has a **Team Scope**:

- **Workspace-wide** channels receive every incident lifecycle post and every incident-linked AI session lifecycle post. Microsoft Teams (Workflows) channels get no AI session posts, which would spend the post limit incident cards need.
- **Specific teams** channels receive only matching incidents and sessions. OpsMender resolves the incident team deterministically: the team it was reassigned to, then the incident Service's team, then the active escalation chain's team. If none exists, only workspace-wide channels receive the post. When an incident moves to another team (a reassignment, a handoff, or a move to another team's service), the card already in a channel of the team it left is edited once more where the platform can edit a posted message (Slack, Discord, Google Chat): it says **Moved to another team**, names no service, team or responder, and has no action buttons. Nothing about the incident reaches that channel after that. Resolving an incident while moving it to another team's service in the same change does the same: the team it left sees **Moved to another team** on its card, and only the new team's channels receive the resolved event.

Respond channels receive incident and AI-session delivery. Track channels
receive incident **created / acknowledged / escalated / resolved** status only,
without action controls. Messages always include authenticated OpsMender links;
no provider receives a public action URL. Microsoft Teams (Workflows) cards
carry signed links that only open a confirm page; the action runs after the
person signs in and confirms.

---

## Future direction

> The long-term model spans personal routing, team channels, interactive incident cards, and the end-to-end incident communication flow.

The staged-routing architecture is intentionally channel-agnostic so the
following can be layered on without changing routing:

- Add verified native actions only for platforms that can authenticate every
  callback and map the actor to OpsMender RBAC.
- Pressing an action will post an incident comment automatically:
  - Acknowledge → "Incident acknowledged by &lt;user&gt;"
  - Resolve → "Incident resolved by &lt;user&gt;"
  - Escalate → "Incident escalated by &lt;user&gt;"
  - Start Session → "Session started. Session ID: &lt;id&gt;"

Slack and Discord actions are implemented. Microsoft Teams (Workflows) cards
carry signed links to a confirm page in OpsMender; actions inside Teams wait
for the Teams bot, which is being rebuilt. Every other platform keeps the
authenticated-link fallback until it meets the same verification bar.
