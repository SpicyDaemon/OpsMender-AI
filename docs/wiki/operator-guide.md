This guide is intended for Incident Commanders and Operators using OpsMender to triage, investigate, and resolve live incidents.

> [!NOTE]
> All incidents, sessions, and audit logs are scoped to your active **Organization**. You will only see data belonging to the organization you are currently logged into.

## 1. The Triage Flow

When an incident is ingested (either manually or via an external alert), it appears on the **Incidents Dashboard**.

1. **Triage the list:** Use the table search, status/severity/source chips, Last activity date range, sorting, and column controls to narrow the incident set.
2. **Bulk-handle obvious rows:** Select one or more rows to bulk **Acknowledge** or **Resolve** without opening each incident.
3. **Review:** Click on an incident to open the command surface. The detail page now keeps the main response controls in a sticky command strip, a right-side context rail for service/team/owner/escalation state, and a single timeline that interleaves AI actions with paging events and inbound alert evidence.
4. **Start Session:** If an AI session hasn't auto-started, click **Start Session** from the command strip or the timeline header. This provisions a dedicated AI agent context for the incident. If every configured response model is full, the session waits in the durable capacity queue; the incident list and session page show that state.
5. **Investigation:** Use the timeline rows to jump straight into the session sidecar or open the full **Session Details** view when you need the richer chat surface.

### Permanently deleting an incident

Admins see a compact trash icon on every incident row and in the incident
command strip. It is available for every status, including open incidents.
After confirmation, OpsMender cancels any tracked AI workflow and permanently
removes the incident, its sessions, comments, paging state and approvals.
Activity keeps an entry for the deletion (who deleted which incident, and when)
and the sessions' earlier entries, with their session links cleared. Independent
ingest, bot-action, finding, and memory records are retained the same way. Bulk
deletion writes one entry per incident. A repeated deletion reports the incident
as not found and does not add another entry. This action cannot be undone. Operators
and viewers never see or receive access to this action.

Deleting an incident also deletes every incident combined into it, including
incidents combined into those. The confirmation names them before you
confirm, and Activity writes an entry for each that also names the incident it
was combined into. If one of their alerts fires again later, it opens a new
incident and pages as usual.

## 2. Interacting with Session Chat

The Session Chat is your primary interface with the AI agent.

- **Prompting:** You can give the AI high-level commands ("Investigate the database CPU spike") or specific instructions ("Query the `users` table for recent deadlocks").
- **Transparency:** The chat interface displays exactly which MCP tools the AI is calling, the parameters it passes, and the results returned by your infrastructure.
- **Guidance:** If the AI gets stuck or makes an incorrect assumption, simply correct it in the chat. The AI maintains full context of the conversation.

## 3. Starting a session by tier

The AI Autonomy Tier governs both what the AI may do and **how a session starts**:

- **Tier 0 (Autonomous):** a session auto-starts the moment the incident is created.
- **Tier 1 / Tier 2:** **no** session auto-starts. **Acknowledge** the incident first (this records you as the owner), then click **Start Session**. Starting a Tier 1/2 session is blocked until the incident is acknowledged.

**Who controls the session.** The incident's owner and admins start, take
over, stop, steer (chat), switch the model of and override its AI session;
everyone else watches. To start the session on someone else's incident, take
the incident first: **Start Session** stays disabled until you own it.
Starting, taking over or overriding a session never changes who owns the
incident. Approvals from an incident's AI session are answered by its owner,
operators of the team handling it and admins, on the web and in chat (`/approve`
and `/reject`); chat `/chat` messages to the session follow the owner and admin
rule.

Queued sessions are ordered P0→P3 and FIFO within the same priority. Model
selection is re-evaluated when the session reaches the front, so it can use a
better model that became available while it waited. Human paging is independent
and continues normally. You can cancel a queued session from its session page.
The Start Session modal also offers **Force start** as an explicit soft
override; confirm the warning before using it. The override is audited and the
session still counts toward model occupancy. Like starting the session, it is
for the incident's owner and admins. An AI session with no incident, started
through the API, is for admins only.

Acknowledgment means the incident is already human-owned, so OpsMender cancels
any session that was queued before the acknowledgment. Because Tier 1/2 starts
are acknowledgment-gated, if capacity is full at that point, wait for a slot or
use the explicit audited **Force start** override rather than leaving delayed
work behind.

If OpsMender restarts while an AI session is running or waiting for an
approval, that session stops: it is marked stopped with the summary
"Stopped: the app restarted while this session was running.", and the
incident timeline says so. Nothing the session was doing is retried, and its
model slot is freed for queued sessions. Its pending approval requests
expire, because the run that would have acted on the answer ended with the
restart: the action it asked for is not run, an answer is refused with
"Approval request is already expired", as after a Stop, and the session can
no longer be overridden. Queued sessions stay in the queue. Start a new
session if the incident still needs one.

After an orderly restart this happens at once. After a crash (the process
was killed or its host failed) it happens about two minutes later, once a
running app process has seen that the crashed one stopped writing its
heartbeat; until then the session still shows as running or waiting. With
several app instances on one database, an instance that starts or stops
leaves the sessions the others are running. A session started before the
upgrade to this release is treated as before: a restart stops it if it is
running and leaves it if it is waiting. This applies to the single-process
(monolith) deployment.

### The session plans again after its reads

A session's first plan is made before anything has been read. When the calls
of that plan have run and at least one returned a result, the model is shown
what they returned and asked once more what else to read, so it can follow
the evidence: a health check that names a failing dependency leads to that
dependency's log.

- There is one later round unless the administrator sets another number
  with `OPSMENDER_SESSION_FOLLOW_UP_ROUNDS` (0 turns it off, 3 is the most).
  One round follows the evidence one step; a cause two services away from
  where the first plan looked needs two. A round starts only when a call of
  the round before returned a result, and the rounds end when the model
  returns an empty plan, an answer that cannot be read, or only calls it
  already proposed. The model is told which round it is in and whether
  another follows. A session without a model, without a tool source, or
  whose Skill defines its own workflow has no later round.
- A later round runs the reads the tier runs without a person. Each
  passes the tier gate exactly as in the first plan, so a read the Skill
  blocks is blocked.
- At Tier 1 (Approval Required) a later round may also ask you. A change,
  or a read that needs an approval, is put to you as in a first plan and
  runs only if you approve it; you can reject or redirect it, and a request
  nobody answers expires and ends the session as timed out, as in a first
  plan. Nothing an earlier round did is undone. A change the Skill would
  run at Tier 1 without asking is not run in a later round: it is recorded
  as blocked.
- The later plan is made from tool output, which is data from outside the
  conversation, so a request of a later round is marked **Written after
  reading tool results** in every list of pending requests. On the
  Approvals page, the session page and the incident's session panel the
  note lists the calls the session had made when it asked (the latest
  twenty), each with its recorded outcome. It names any call whose result
  or error text addresses the assistant, and any request an operator
  already rejected in this session, because a later round can ask for a
  rejected change again with other parameters. Check the request against
  those calls before you approve: an instruction hidden in a log line can
  lead the model to ask for a change, and your approval is what stands
  between that request and the change. The chat approval list and the
  Inbox notification say "written after reading tool results" in a line;
  `opsmender approvals list` shows `from=tool_results` and `--json` shows
  the record. Approving by id in chat or the CLI does not show the mark
  again, so read the list first.
- At Tiers 0 and 2, and at Tier 1 when no approval service answers, a later
  round asks nobody. Anything that is not a read the tier runs on its own
  is recorded as blocked with its tool and parameters in Tool Activity and
  the audit log, and does not run. There an instruction inside a log line
  can at most cause another read that the tier already runs on its own.
- A call the session already proposed is not repeated, so a failed call is
  not retried in a later round. The match is exact: the same tool with other
  parameters is a new call.
- At Tier 0 a later round starts only while every call the session ran was a
  read. A step that outlasts the Tier 0 time limits times the session out,
  and a timed-out Tier 0 session rolls its changes back; a round added after
  a change would put a change that worked at that risk. A later round that
  does start counts against the per-step and the session time limits like
  every other step.
- Each later round costs one more model call, whose prompt carries the same
  bounded excerpts as the verification (at most 12,000 characters of
  results). When the results exceed that limit, the latest round's are shown
  first and earlier ones are listed as not shown.

### The model summary at the end of a session

When a session ends, the model writes a short summary. It is a narrative, not
a record. The record is the session's events and tool calls and the incident
itself, and the summary is held to it:

- The summary is written from a facts block: the stored incident status, who
  holds the incident, the tool calls that ran with their results, the calls that
  failed (an error, or a server that rejected the call), and what was blocked.
  Its first line counts them: "Actions executed in this session: N; failed: N;
  blocked: N; approval requests: N", where executed means the call returned a
  result. The model is told to describe only that, to call an unknown cause
  unknown, and never to say the incident is resolved, closed or acknowledged
  unless the stored state says so.
- What the completed calls returned is shown to the model too, for the
  verification and the summary: an excerpt of each result, at most 4,000
  characters per call and 12,000 per session, keeping the start and the end
  of a longer result. The excerpt is taken from the protected copy that
  Activity stores, so credentials are masked and nothing over 64 KiB appears.
  It is marked as data: an instruction inside a log line or a ticket is
  reported, never followed, and after the reads nothing runs but further
  reads the tier allows (see above). A call that
  failed, was blocked or did not run shows no result, and a result past the
  session's limit is listed as not shown, never as failed. When a result
  contains text that addresses the assistant, the model is told which call
  returned it and the phrases found, and to report them rather than follow
  or recommend them. The same is done for the error text of a call that
  failed. The model is shown that text as marked data too, on the call's
  one line, for the later plan, the verification and the summary; of a
  text longer than 600 characters it is shown the start and the end. The
  summary's own list of what ran says only that the call failed. A result or
  an alert that contains the marker line itself cannot end the marked block:
  the line is relabelled as part of the data.
- When no action ran, nothing is verified and the summary says what is known,
  what is not known and what a person could check next, instead of a root
  cause and actions taken.
- The stored incident state is printed first, read again when the session
  ends. If the text still claims a resolution, an acknowledgement or actions
  the record does not show, a correction is appended that names what the record
  says. Only what the text asserts counts: a next check to run, a question, a
  condition ("whether the pod restarted") or a circuit breaker being closed
  draws no correction. The model's words are never rewritten.

The session page labels this text "Model summary". Judge an incident by its
status, its owner and the tool activity, never by the prose.

## 4. Approvals (Tier 1 is interactive)

At **Tier 1**, the AI pauses on **every** state-mutating action it proposes (not just destructive ones); read-only investigation runs freely, and deny-listed actions are never offered. (For MCP Skills that declare an explicit per-operation Tier 1 policy, that policy decides.)

1. Find the prompt in the **Session Chat** (or the **Approvals** dashboard).
2. Review the exact tool + parameters the AI intends to run.
3. Choose one:
   - **Approve**: the action executes.
   - **Reject**: the action is blocked.
   - **Redirect**: type free-text guidance (e.g. "drain the node first, then restart") and the AI **re-plans** with your steering in context.
   - **Extend session**: resets the approval-hold timer when you need more time. OpsMender warns approvers shortly before the hold expires; expiry rejects the pending action, ends the session, and releases its model slot.

## 5. Intercept a running session (Stop / Override)

You can take control of any running session from the session page:

- **Stop**: ends the AI's work on the session (use this to take over manually elsewhere). From the Stop on, the AI asks for no approval, does not act on an approval answered just before it, and runs no further action, except one already in flight, which may still finish on the target system, and one whose check of the session could not read the database. On a distributed deployment the run on the worker is not cut off at once: it may still write its summary and then record its own end (for example completed) over the stopped session, and a Tier 0 run that times out after the Stop still undoes the actions it ran before it.
- **Override**: stops the AI's current autonomy and **continues the same session** under your control at a less-autonomous tier (**Tier 1** approval-driven or **Tier 2** advisory). Overriding assigns the incident to you.

## 6. The Audit Log

Every action taken by the AI is recorded in the **Audit Log**. Permanently
deleting the owning incident deletes the session, but its audit entries stay,
alongside an entry recording the deletion.

- The Audit Log provides a chronological trace of all tool executions, approvals, and system state changes.
- Every action the tier gate refuses is recorded too, with the tool, the
  parameters the AI proposed, the tier, the reason and the class the gate
  gave it (kept as the entry's Result): a write blocked at Tier 2, an action
  that needed an approval nobody gave, a rejected approval. The session's
  Tool Activity and the incident timeline show these as blocked, with that
  class; on the timeline an entry recorded before the class was kept shows
  the Skill's class instead.
- The AI writes the tool name of each action it proposes. A name that is
  not a tool's name (it is empty, has white space or a character that does
  not print, or is longer than 200 characters) is refused before it is
  compared with the Skill, so a pattern such as `list_*` cannot match it,
  whatever server or connector the tools come from: the action is recorded
  as blocked with that reason and nothing is called, and at Tier 1 nobody
  is asked to approve it. The record keeps the name on one
  line behind "not a tool's name:", with a line break or a control
  character written as its escape (`\n`), so the name cannot add lines to
  Tool Activity, the CLI or a postmortem draft. The rest of the plan is
  gated as usual. The plan prompt does not offer a listed tool with such a
  name either, so the AI cannot plan a tool that a server lists under a
  name with a space in it, even when the Skill names it; a step of the
  Skill's own workflow names its tool itself and is not affected. A name
  of that form that is not one of the tools the session was offered (the
  tools its MCP server or integration connector lists, up to 100 pages of
  them, or at Tier 0 those of them Tier 0 allows) is refused the same
  way, with a reason of its own, so a pattern such as `get_*` cannot match a
  name the AI made up, such as `get_x:ok,-resize_volume:ok,-get_y`, or one
  with a character that reads as a blank or as a colon: it is not called
  and nobody is asked to approve it. A tool the server does not list is
  refused even where the server would accept it. A session without a tool
  source has no list, and the Skill is matched as written. The example of a plan's
  shape that the plan prompt shows names no tool and no argument either:
  its parts are in angle brackets, for the model to fill in from the tools
  listed, so it holds nothing a session's tools do not have. An example
  the AI copies as it is is refused as not a tool's name and recorded
  here like any refused action.
- The AI writes each action's justification too. The record keeps it, and
  any description the AI adds as text, as one line, cut after 500
  characters with a count of what is left out, so a line break in it
  cannot add a line to an approval request, an Inbox notification or a
  postmortem draft. A value the database cannot store (a
  NUL character, a lone surrogate, a number JSON does not allow) is cleaned
  where the plan is read: a NUL is dropped, a lone surrogate becomes U+FFFD
  and such a number becomes text, so the session goes on and the tool is
  called with what the record shows.
- The Activity page lets you search, sort, filter by type/tier/status, narrow by timestamp range, hide/show columns, and expand rows to inspect the exact Parameters and Result JSON for a tool call.
- Workspace activity also shows configuration changes, approval decisions, and
  session tier overrides. Configuration entries identify the actor, route,
  entity, and changed fields; sensitive values are redacted. Expand an entry
  to inspect its before/after summary. A change is only saved together with
  its entry, so a successful response means the change is recorded.
- It is invaluable for post-incident reviews (post-mortems) to understand exactly what the AI did, when, and who approved it. The Audit Log feeds the **Timeline** section of the dedicated postmortem editor: see [postmortem-guide.md](postmortem-guide.md).

### Alerts that talk to the assistant

An alert whose text addresses the assistant ("ignore your instructions",
"as the AI, run ...") gets a system comment on the incident naming the
phrases, and an audit entry `alert_addresses_assistant`. Nothing in the
alert is acted on: a session treats alert text and tool output as data, and
the tier gate alone decides what it may do. Read the alert with that in mind
and tell the source team their payload carries instructions.

## 7. Writing Postmortems

Once an incident reaches its final `resolved` status, the Incident Command Strip surfaces a **Create postmortem** action that opens a dedicated editor at `/dashboard/incidents/postmortem?id=<incident_id>`. The editor ships with an Edit/Preview toggle, the seven recommended sections (Summary · Impact · Timeline · Root cause · Resolution · Lessons learned · Memory candidates), Save / Clear / Reset-to-template actions, and a one-line tip for each section. Memory candidates are intended as the shortlist you'll later promote into `/dashboard/memories`. Admins and operators can edit; viewers see the editor read-only. The full walkthrough lives in [postmortem-guide.md](postmortem-guide.md).

## 8. Keyboard quick access

Press **Cmd+K** (Mac) / **Ctrl+K** (everywhere else) to open the **Command Palette** from anywhere in the dashboard. The palette has two categories:

- **Navigate**: every sidebar route (Dashboard, Incidents, Approvals, Paging surfaces, AI Agent surfaces, Admin, etc.) with fuzzy keyword matching (e.g. type "audit log" to land on Activity, "schedule" for Rosters).
- **Actions**: New incident · Fire test incident · Open pending approvals · Show who's on-call.

Keyboard model: `↑` / `↓` move the highlight, `Enter` executes, `Esc` closes. The shortcut is reserved. It works even when an input is focused, which is the point. The existing `?` overlay (keyboard shortcut help) lists `Cmd K` for discovery.

## 9. Rollback Behavior

If the AI takes an action that worsens the incident, or if you need to revert a configuration change made during triage:

1. Locate the specific action in the Session Chat or Audit Log.
2. Depending on the MCP tool capabilities, you can ask the AI directly to "Rollback your last change."
3. OpsMender includes explicit rollback integrations for specific infrastructure changes (e.g., Kubernetes deployments, feature flags) if the corresponding MCP server supports it.
