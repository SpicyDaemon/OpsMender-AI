# Product behavior: AI sessions, approvals and what the AI may do

This is one of the three parts of the [Product behavior reference](product-behavior.md), which says how to read it. Everything here is written from the code.

## AI sessions at a glance

An **AI session** is one AI agent run against one incident (or, through the
API, against no incident). Its row holds the session's **status**, its
**AI Autonomy Tier**, the model it uses, its summary and its saved progress.
The **run** is the work itself: the workflow graph that reads the incident,
plans, passes each planned tool call through the **tier gate**, runs what
the gate allows, and writes a summary. A **tool source** is an MCP server or
a native integration connector that the incident's service allows. A
**Skill** (MCP Skill) is the policy that says what each tool may do at each
tier. An **approval request** is a planned call held until a person answers
it. A **model slot** is one place in a model's concurrency cap
(`max_concurrent_sessions` on the model config; empty or 0 means no cap).

Every session has one of eight statuses:

| Status | Meaning |
|---|---|
| `queued` | Waiting for a model slot. Holds no slot. |
| `active` | Admitted. Its run is working, or waiting for its turn in the process that runs it. Holds a slot. |
| `awaiting_approval` | Its run is waiting for an answer to an approval request. Holds a slot. |
| `completed` | The run reached its end without a failure or a time limit. |
| `failed` | The run stopped on an error. |
| `timed_out` | An approval request expired, or a Tier 0 time limit was hit. |
| `stopped` | A person pressed Stop, the incident was resolved or combined in a way that stops its sessions (not from a chat card, a signed link or Slack `/resolve`), a single-process app released it because the process running it was gone (an orderly shutdown or restart, a crash, a killed CLI run, or a live process judged gone; see Restarts), or a CLI Tier 1 run was interrupted with Ctrl-C. |
| `cancelled` | A queued session was removed before it started. |

Only `active` and `awaiting_approval` sessions count toward a model's
occupancy. `queued`, `active` and `awaiting_approval` are the in-progress
statuses. A start on an incident that already has a session in these
statuses takes it over or does nothing, so an incident normally has only
one; no database rule enforces it, and every start path checks first and
then creates, so two starts at the same moment can each create one.

```mermaid
stateDiagram-v2
  state "queued" as Queued
  state "active" as Active
  state "awaiting_approval" as Awaiting
  state "completed" as Completed
  state "failed" as Failed
  state "timed_out" as TimedOut
  state "stopped" as Stopped
  state "cancelled" as Cancelled
  [*] --> Active : admitted with a free slot or forced
  [*] --> Queued : every candidate model is full
  Queued --> Active : queue drain or force start
  Queued --> Cancelled : expiry, acknowledge, resolve, Stop, cancel or purge
  Active --> Awaiting : approval asked
  Awaiting --> Active : answered or Override
  Awaiting --> TimedOut : approval expired
  Active --> Completed : run ends
  Active --> TimedOut : Tier 0 time limit or an earlier expiry
  Active --> Failed : run error
  Active --> Stopped : Stop, a resolve that stops sessions, or a release
  Awaiting --> Stopped : Stop, a resolve that stops sessions, or a release
  Active --> Active : Override or takeover runs it again
```

A release is the stop of a session whose process is gone (see Restarts).
Four writes do not follow the chart and are described where they happen: a
run in another process than the one that took a Stop (a distributed worker,
or another app process on the same database), or a run of a live process
that a release judged gone, keeps going and writes its own end status over
`stopped`; a run in another process than the one that took an Override or
a takeover, if it was waiting on an approval that the Override or takeover
expired, writes `timed_out` over the session the new run is working on; a
takeover of a session in `awaiting_approval` leaves that status as it is
while the new run works, until the new run asks for an approval or ends;
and a later approval request in the same plan pass moves a session from
`timed_out` back to `awaiting_approval`.

*In the code:* `backend/db/models.py` (`Session`), `backend/db/repos.py`
(`SessionRepo.active_occupancy_by_model_config`,
`SessionRepo.get_nonterminal_for_incident`),
`backend/services/session_orchestration.py` (`_release`)

## AI Autonomy Tiers and what a tool call may do

| Tier | Name | What may run |
|---|---|---|
| 0 | Autonomous | A tool whose Skill gives it an autonomous Tier 0 policy and that clears the reversible floor runs without a person. A tool with an approval Tier 0 policy that clears the floor waits for a person. Generic command tools never run unless the Skill opts the exact name out with `allow_generic: true`; then the tool's own Tier 0 policy and the reversible floor decide. Only MCP tools on the Tier 0 sandbox allowlist are offered or called. |
| 1 | Approval Required | Each tool's Tier 1 policy decides: autonomous runs, approval waits for a person, blocked and advisory never run. A generic command tool waits for approval whatever its Tier 1 policy says, unless the Skill denies it or opts its exact name out. A tool with no Tier 1 policy never runs. |
| 2 | Advisory Only | Nothing that changes anything runs. A Skill may give a tool classified `safe` an autonomous Tier 2 policy, so reads can run. Approval never applies at Tier 2. Generic command tools never run unless the Skill opts the exact name out with `allow_generic: true`; then the tool's own Tier 2 policy decides. |

A stored tier of 3 is read as 2, and any value outside 0, 1 and 2 is read as
2 (the safest tier, never a more permissive one). How to write a Skill's
policies is in [MCP Skills & AI Autonomy Tiers](mcp-skills.md).

### Where a session's tier comes from

| How the session starts | Tier used |
|---|---|
| **Start Session** on the incident page | The tier picked in the dialog. The dialog opens on Tier 1 and always sends a tier, so the defaults below do not apply. |
| `POST /sessions` with `tier` | That tier (0, 1 or 2). |
| `POST /sessions` without `tier`, auto-start, a chat card or signed action link | The first that is set: the service's **Default AI Autonomy Tier**, then the `default_tier` of the Skill, then the workspace's **Default AI Autonomy Tier** (Config page), then 2. |
| `opsmender run` | `--tier`, else `OPSMENDER_TIER` (default 2). The workspace tier saved on the Config page is not read. |
| Override | The tier picked, 1 or 2. |
| Takeover (a new start on an incident whose session is running) | Resolved again as for a new start, and written onto the existing session. |

The Skill whose `default_tier` counts is the one for the first MCP server in
the service's MCP allowlist: that server's own Skill, else the workspace's
Global fallback Skill. When the incident has no service, or its service
lists no MCP server, the Global fallback Skill's `default_tier` is still
read (the comment in the code says no Skill tier applies then; the code
does read it). A Skill whose policy fails validation counts as Tier 2; a
Skill whose YAML cannot be read at all makes the tier lookup fail: a start
from the web or the API ends in a server error; an incident created on the
web is still created and its response says "Incident created. AI session
auto-start failed: auto_start_error."; an alert that opens or updates an
incident through intake is refused with a server error and nothing of it is
saved; and an SLO violation's incident is not saved (the SLA poller logs
"SLA poller tick failed"). The workspace tier is the value an admin saved
on the Config page (`PUT /config` with `tier`), else `OPSMENDER_TIER`,
default 2.

*In the code:* `backend/tiers/resolution.py` (`resolve_session_tier`,
`resolve_session_tier_for_incident`), `backend/tiers/enforcement.py`
(`normalize_tier`), `backend/api/routes/config.py` (`update_config`),
`cli/opsmender.py` (`_run_incident`)

### When the tier gate checks a tool call

**Who can do it:** nobody chooses this. Every action the model plans and
every step of a Skill workflow goes through this check, and the executor
checks each call again before sending it. A rollback inverse is checked
against the Tier 0 sandbox, which is built from the same check. It is code,
never a model decision.

**What happens:** the check takes the tool's name, the session's tier and
the Skill, and decides in this fixed order. A refusal ends the check; at
Tier 0 a call that rule 3 permits must still clear rule 4.

1. **Deny list.** If any entry of the Skill that matches the tool (by exact
   name or by a `*` or `?` pattern) has `deny: true`, the call is refused at
   every tier, with the reason "deny-list policy match: blocked at every
   tier". Its class is the one the Skill gives the tool, or `destructive`
   when the Skill gives none. A deny entry wins wherever it is written, even
   below a broader pattern.
2. **Generic command guardrail.** If the name looks like a tool that runs
   arbitrary commands and the Skill does not opt that exact name out with
   `allow_generic: true` (a pattern cannot opt out; a denied tool cannot be
   opted out), the class is `generic_execution` and:
   - at Tier 1 the call is permitted only after approval: "generic execution
     tool: requires operator approval at Tier 1". This applies even when
     the tool's own Tier 1 policy blocks it or the Skill does not list it.
   - at Tier 2 it is refused: "generic execution tool blocked at Tier 2
     (advisory only)".
   - at Tier 0 it is refused: "generic execution tool blocked at Tier 0: no
     command-pattern allowlisting (set allow_generic in the MCP Skill to
     override)".

   A name counts as generic when, after case and separators are folded
   (`Run Command`, `run-command`, `RunCommand` all read `run_command`), it
   is one of a fixed list of names (shells such as `bash` and `sh`, runners
   such as `run_command` and `exec`, `kubectl`, `helm`, `aws`, `terraform`,
   `psql`, `sql`, `query`, `python`, `curl`, `ssh`, `docker`, `systemctl`,
   and the runner tools of common MCP servers such as `call_kubectl` and
   `execute_sql_readonly`), or starts with one of `exec_`, `run_`,
   `shell_`, `cmd_`, `eval_`, `bash_`, `powershell_`, `power_shell_`,
   `pwsh_`, `sh_`, `terminal_`, `console_`, `sudo_`, `docker_`,
   `subprocess_`, or ends with one of `_exec`, `_shell`, `_command`,
   `_cmd`, `_cli`, `_eval`, `_query`, `_run`, `_script`, `_repl`,
   `_interpreter`, `_terminal`, `_console`, `_bash`, `_powershell`, `_pwsh`,
   `_subprocess`, `_cypher`. A word in the middle of a name never counts.
3. **The tool's own policy at this tier.** The entry that sets the policy is
   the one with the tool's exact name, else the strictest matching pattern:
   deny first, then `destructive` over `caution` over `safe`, then the
   pattern whose strictest mode over all three tiers is stricter (blocked or
   disabled, then advisory, then approval, then autonomous), then
   irreversible over reversible; on a tie, the pattern written first. The
   winner's policy for the session's tier then applies, even when another
   matching pattern is stricter at that tier: for example, of two `caution`
   patterns, one blocked at Tier 0 and autonomous at Tier 1 and one asking
   for approval at Tier 0 and Tier 1, both `enabled: true` and advisory at
   Tier 2, the first wins whatever their order, so at Tier 1 the call runs
   without approval (were both disabled at Tier 2 they would tie, and the
   one written first would win). With no entry, or no policy for this tier,
   the call is refused: "operation has no explicit T{tier} policy:
   denied". A policy that is disabled, or whose mode
   is `blocked` or `advisory`, refuses it: "explicit T{tier} skill policy:
   blocked" or "explicit T{tier} skill policy: advisory, no execution". Mode
   `autonomous` permits it ("explicit T{tier} skill policy permits
   autonomous execution"); mode `approval` permits it after approval
   ("explicit T{tier} skill policy requires operator approval").
4. **Tier 0 reversible floor.** At Tier 0 a permitted call (autonomous or
   approval) must also be reversible: marked `reversible: true`, or
   classified `safe` and not marked `reversible: false`; and a reversible
   call that is not `safe` must name a `compensating_inverse`.
   Otherwise it is refused: "{class} operation denied at Tier 0: not marked
   reversible in skill definition (sandbox floor)" or "{class} operation
   denied at Tier 0: side-effecting Tier 0 operations must declare
   compensating_inverse (sandbox floor)". A Tier 0 policy with
   `require_reversible: false` skips the floor. An approval-mode Tier 0
   policy that fails the floor is refused (the check's result still says it
   needs approval, but it is not permitted): it is not on the Tier 0 tool
   list, so the plan prompt does not show it and it is never offered; a
   planned call to it is refused as not offered, a Skill workflow step
   naming it is blocked with the floor's reason, and nobody is asked for
   it.

Before this check, the gate refuses two kinds of planned names without
consulting the Skill: a name that is not a tool's name, with "the tool name
is not a tool's name (it is empty, has white space or a character that does
not print, or is longer than 200 characters): not matched against the
skill and not called", and, when the session has a tool list, a name that
is not on it, with "the tool name is not one of the tools this session was
offered: not matched against the skill and not called". A Skill workflow
step names its tool itself and is checked as written. In a session with no
usable tool source, nothing is asked or run: an action the check would
allow is blocked with "nothing can run in this session (no usable tool
source), so no approval is asked; the action is recorded", and one it
refuses keeps the check's reason.

At Tier 0 the app builds a **sandbox** when the session connects to its MCP
server: only the server's listed tools that the check permits at Tier 0 are
offered to the model, and a planned call to any other tool is refused by
the gate as not offered. The sandbox also guards the MCP call itself: a
call that does not come from the plan, such as a Skill workflow step or a
rollback inverse, to a tool off the allowlist fails with "Tool '{name}' is
not on the Tier 0 sandbox allowlist (rollback-safe ops only). Allowed:
[...]" (`<empty>` when nothing is allowed). Integration connector actions
are offered at Tier 0 only when the check permits them; their calls do not
go through the sandbox.

**What you should see:** the plan prompt shows each offered tool with one of
three marks taken from this same check: "runs without a person", "waits for
operator approval" or "blocked". Every refused planned action is written to
the audit log as `tool_call_blocked` with the tool, the parameters the model
planned, the tier, the reason and the class (kept as the entry's result); a
refused Skill workflow step is written as `workflow.step.blocked`. While
the session page is open, both show as blocked in its Tool Activity; after
a reload, a refused workflow step is listed as a plain row named after its
entry type, without the block reason.

**When it is refused or does nothing:** a refusal is the result. The model
cannot change it: Skill prose, alert text and tool output are shown to the
model but do not change the gate.

```mermaid
flowchart TD
  A["Planned call"] --> B{"Any matching entry has deny true?"}
  B -->|"yes"| X["Refused at every tier"]
  B -->|"no"| C{"Generic command name<br/>without allow_generic?"}
  C -->|"Tier 1"| W["Waits for approval"]
  C -->|"Tier 0 or 2"| X
  C -->|"no"| D{"Policy for this tier?"}
  D -->|"none"| X
  D -->|"disabled, blocked or advisory"| X
  D -->|"approval"| G{"Tier 0?"}
  G -->|"no"| W
  G -->|"yes"| H{"Reversible floor met<br/>or require_reversible false?"}
  H -->|"yes"| W
  H -->|"no"| X
  D -->|"autonomous"| E{"Tier 0?"}
  E -->|"no"| R["Runs"]
  E -->|"yes"| F{"Reversible floor met<br/>or require_reversible false?"}
  F -->|"yes"| R
  F -->|"no"| X
```

*In the code:* `backend/tiers/enforcement.py` (`check`, `EnforcementResult`),
`backend/tiers/generic_tools.py` (`is_generic_execution_tool`),
`backend/skills/parser.py` (`SkillDefinition._match`, `_strictness`,
`is_denied`, `allows_generic`, `tier_policy`, `tier0_violation_reason`,
`OperationClassification.effective_reversible`),
`backend/tiers/sandbox.py` (`Tier0Sandbox`), `backend/agent/nodes.py`
(`_gate_check`, `gate_mark`)

## Starting a session

Who may control a session:

| Session | Start it | Take it over, stop it, override it, switch its model, send it messages |
|---|---|---|
| Linked to an incident | Admins and the operator who owns the incident | Admins and the operator who owns the incident |
| With no incident | Admins only, through the API | Any admin or operator |

Any other operator is refused with 403 "Take the incident first. Only its
owner or an admin can start, stop or steer its AI session." A person with
no Admin or Operator role is refused by the role check with 403 "Role
'viewer' not in allowed roles: ('admin', 'operator')". An operator who
starts a session with no incident gets 403 "Only admins can start an AI
session without an incident.". Starting or controlling a session never
changes who owns the incident, except an Override on an incident nobody
owns (see Override).

*In the code:* `backend/paging/reassign.py` (`can_control_session`,
`SESSION_CONTROL_FORBIDDEN`), `backend/api/routes/sessions.py`
(`_ensure_session_control`, `create_session`)

### When an incident is created and its tier resolves to 0

**Who can do it:** it happens by itself when an incident is created by
intake (a new alert, not a deduplicated one), by an admin on the Incidents
page (New incident or Fire test), or by the SLA poller for an SLO violation.

**What happens:**
1. The incident's tier is resolved (service, Skill, workspace, 2). Only Tier
   0 starts a session now. Tier 1 and Tier 2 incidents wait for a person to
   acknowledge and start one. A resolved incident never auto-starts.
2. For an incident created on the web, the app first checks that some active
   model exists for it. If none does, no session is created and the
   response says "Incident created. AI session auto-start failed: no
   enabled model configured.".
3. In the background (on a worker in distributed mode), the session is
   provisioned: nothing happens if the incident was deleted meanwhile or
   already has an in-progress session.
4. The session is admitted: a model is chosen (below). With a free slot it
   is created `active` and its run is started; with every candidate model
   full it is created `queued` (see the capacity queue).

**What you should see:** the create response says "Incident created. AI
session auto-started under Tier 0 (Autonomous)." For Tier 1 and 2 it says
"Incident created. Acknowledge it, then start the AI session (starts under
Tier 1 (Approval Required))." (or Tier 2 (Advisory Only)). When the run
begins, the incident timeline shows "AI
session started.". An auto-started session that starts at once posts no
"AI session started" message to Notification Channels; one that is queued
posts "AI session queued for capacity" and sends the Inbox notice described
under the queue.

**When it is refused or does nothing:** a duplicate alert, a resolved
incident, a Tier 1 or Tier 2 incident, an existing in-progress session, or a
deleted incident: nothing starts. An admission error is only logged
("incident.auto_start: provisioning_failed"), so intake never sees an error
from provisioning the session; an error while intake resolves the tier
(such as a Skill whose YAML cannot be read) refuses the alert with a
server error. On the web, any error while deciding the auto-start leaves
the incident created and the response says "Incident created. AI session
auto-start failed: auto_start_error." with the tier shown as 2. On intake
(not the web), a workspace with no active model still gets a session. Its
run uses the workspace default model, even a disabled one, or, when there
is no default, a stand-in that answers "[workflow offline: no model
configured]" to every prompt.

Sessions that start this way, and sessions started from chat, carry no
workflow profile, so the Config page's **Session workflow** settings (node
order, Workflow enabled) do not apply to them; they run the default order
with the Skill workflow enabled.

*In the code:* `backend/ingest/autostart.py` (`auto_start_skip_reason`,
`provision_auto_started_session`), `backend/api/routes/incidents.py`
(`_resolve_auto_start_on_create`, `_auto_start_message`),
`backend/services/incident_events.py` (`dispatch_incident_created`),
`backend/sla/poller.py`

### When a person starts a session from the incident page or the API

**Who can do it:** an admin, or the operator who owns the incident (see the
table above). A session with no incident: admins only, through the API.

**What happens:**
1. Role and incident checks: the incident must exist, and the person must
   control its session.
2. The workspace's Session workflow profile is attached to the session.
3. The tier is resolved: the tier in the request, else the service, Skill
   and workspace defaults.
4. **Acknowledge gate:** a Tier 1 or Tier 2 session on an incident needs an
   owner (an active assignment). Tier 0 does not.
5. If the incident already has an in-progress session, this is a takeover
   (next flow).
6. Otherwise a model is chosen and the session is admitted:
   - Candidate models in order: the model recorded on the incident when it
     was created, the service's models in their listed order, the
     workspace default model, then every other active model. The first
     with a free slot is used.
     A request that names both `model_provider` and `model_id` (the Start
     Session dialog's optional Model Provider and model) uses a saved,
     active config with that pair that has a free slot. When the workspace
     has active models but none of them has that pair, the start on an
     incident is handled as if every model were full.
   - With a free slot, the session is created `active` on that model.
   - With every candidate full and `force` not set: on an open incident
     that nobody has acknowledged yet, the session is created `queued`; on
     any other incident the start is refused (below).
   - With every candidate full and `force: true`: the first candidate is
     used past its cap, the session is marked force-started, and the audit
     log gets `session_force_start` with the actor, incident, model,
     occupancy and cap.
   - With no active model at all, the session is created `active` with no
     model. When the request named `model_provider` and `model_id`, its run
     uses the saved config with that pair (even a disabled one), else that
     provider and model with default settings; otherwise it uses the
     workspace default model (even a disabled one) or, with no default, the
     stand-in that answers "[workflow offline: no model configured]".
7. An `initial_briefing` is saved as the first message of the session's
   chat, and the co-pilot answers it in the background.
8. When the person starting is the incident's owner, the start extends their
   acknowledgement lock.
9. The session's run is started: in this process on a single-process
   install (which records itself as the session's runner, see Restarts)
   or a worker, else announced to the workers with a PostgreSQL
   notification that reaches every listening worker, and each one that
   receives it starts a run of the session without checking for another.

**What you should see:** 201 with the session; `capacity_warning` holds
"Model {name} is at {n}/{cap}; forcing this session exceeds its configured
limit." when forced. Notification Channels get "AI session started by
{name}" (or "AI session queued for capacity"). When the run begins the
incident timeline shows "AI session started." and the session page streams
each stage and tool call.

**When it is refused or does nothing:**
- 403 "Only admins can start an AI session without an incident."
- 404 "Incident not found"
- 403 "Take the incident first. Only its owner or an admin can start, stop or
  steer its AI session."
- 409 "Acknowledge the incident before starting a Tier 1 AI session." (or
  Tier 2)
- 409 "The incident was already acknowledged or closed; a delayed AI session
  will not be queued." when every candidate model is full and the incident
  is not open and unacknowledged. Because Tier 1 and Tier 2 starts require
  an owner, a full model refuses them this way unless `force` is set.
- 409 "All configured incident-response models are at capacity" for a
  session with no incident whose requested saved model is full.
- 409 "No configured model is available to force"
- 422 for a tier outside 0 to 2 or a briefing over 10,000 characters.
- Starting does not check the incident's status: an owner or admin can start
  a session on a resolved incident when a model has a free slot.
- A session with no incident is created `active` but no run is started for
  it: the start is dispatched only for sessions linked to an incident. When
  the request named a saved model with a free slot, the session is placed
  on that model and counts against its cap until it is stopped: by a
  person, or, on a single-process install, by a release once the process
  that created it is gone (after an orderly shutdown, at the next start or
  another live process's next check; after a crash, by a check once its row
  is stale; see Restarts).

```mermaid
flowchart TD
  A["POST /sessions"] --> B{"Incident given?"}
  B -->|"no, not admin"| R1["403"]
  B -->|"no, admin"| N["Created active, no run"]
  B -->|"yes"| C{"Incident found<br/>and owner or admin?"}
  C -->|"no"| R2["404 not found or 403 not owner"]
  C -->|"yes"| D["Resolve tier"]
  D --> E{"Tier 1 or 2<br/>and no owner?"}
  E -->|"yes"| R3["409 acknowledge first"]
  E -->|"no"| F{"Session in progress?"}
  F -->|"yes"| T["Takeover"]
  F -->|"no"| G{"Free model slot?"}
  G -->|"yes"| S["Created active, run starts"]
  G -->|"no, force"| S
  G -->|"no, open and unacknowledged"| Q["Created queued"]
  G -->|"no, otherwise"| R4["409 not queued"]
```

*In the code:* `backend/api/routes/sessions.py` (`create_session`),
`backend/services/session_orchestration.py` (`admit_session`,
`dispatch_session_ready`), `backend/llm/selection.py`
(`choose_model_for_incident_service`, `choose_model_config_by_identity`)

### When a person starts a session on an incident whose session is already in progress (takeover)

**Who can do it:** the same people as a start, through **Start Session** or
`POST /sessions`.

**What happens:**
1. The same checks as a start, the acknowledge gate included.
2. The existing session row is reused. Its tier becomes the newly resolved
   tier (which can be more autonomous than before) and its workflow profile
   the workspace's.
3. If it was `active` or `awaiting_approval`: its run in this process is
   cancelled, its pending approval requests are expired, and, on a
   single-process install, this process is recorded as its runner. Its
   status is not changed, so a session in `awaiting_approval` stays so,
   with no pending request, until the new run asks for an approval or
   ends.
4. The audit log gets `session_takeover` with the actor.
5. If it was `queued` and `force` is set, it is force-started: `active` on
   the first candidate model past its cap, an audit `session_force_start`
   (marked `from_queue`), and an Inbox notice "AI session started: {title}"
   with "An operator forced a start on {model}.".
6. Unless it is still queued, its run starts again from the beginning.

**What you should see:** 201 with `capacity_warning` "The existing AI
session will be taken over." (or "This incident already has an AI session
waiting for capacity." when it stays queued). Notification Channels get "AI
session started by {name}", or "AI session started after waiting for
capacity" after a force start. Nothing is posted when the session stays
queued.

**When it is refused or does nothing:** the refusals of a start. On a
distributed install the run on the worker is not cancelled (the cancel only
reaches runs in the API process), and the session is announced to the
workers again; each worker that receives the announcement schedules a new
run without looking for one already running, so two or more runs of the
same session can work at once. If the worker's old run was waiting on an
approval, the expiry of that request ends its wait as an expiry: it writes
`timed_out` and `ended_at` over the session the new run is working on,
posts "AI session failed" to channels and drains the queue. With several
single-process app processes on one database, the same holds for an old
run in another process than the one that took the takeover: it is not
cancelled and goes on beside the new run, which runs in the process that
took the takeover.

*In the code:* `backend/api/routes/sessions.py` (`create_session`),
`backend/services/session_orchestration.py` (`admit_session`,
`dispatch_session_ready`), `backend/api/session_runner.py`
(`cancel_session_workflow`), `backend/services/incident_events.py`
(`start_incident_created_subscriber`), `backend/services/app_processes.py`
(`runner_id`)

### When a person starts a session from a chat card or a signed action link

**Who can do it:** an admin, or the operator who owns the incident, through
the **Start AI Session** button of an incident card on Slack or Discord (a
channel with native actions turned on), or the
**Start AI session** signed link on a Microsoft Teams (Workflows) card,
which opens OpsMender's confirm page. The chat account must be linked to an
active OpsMender account with the Admin or Operator role. The older Microsoft
Teams channel type sends nothing on main and takes no actions.

**What happens:**
1. A card press is verified, deduplicated and recorded in the bot action
   audit; a signed link is checked and can be used once.
2. If the incident already has a session in progress, nothing starts.
3. The tier is resolved (service, Skill, workspace, 2) and the session is
   admitted with no `force`: started, or queued when every model is full on
   an open, unacknowledged incident.
4. The start extends the owner's acknowledgement lock when the owner pressed
   it, the transaction commits, and Notification Channels get "AI session
   started by {name}" (or "AI session queued for capacity"). A started
   session's run begins.

**What you should see:** Slack or Discord answers "started an AI session for
incident *{title}*.", "queued an AI session for incident *{title}*." or
"found an active AI session for incident *{title}*.". The confirm page says
"An AI session started.", "An AI session is queued." or "This incident
already has an AI session (running, queued or waiting for an approval).",
and the audit log gets an `action_link` entry.

**When it is refused or does nothing:**
- Not linked: "Your Slack account isn't linked to OpsMender. Ask an admin to
  add an identity link, then try again." (Discord: "Your Discord account
  ...").
- "Your linked OpsMender account is inactive." / "Your OpsMender role cannot
  perform this action."
- Not the owner or an admin: "Take the incident first. Only its owner or an
  admin can start, stop or steer its AI session." (403 on the confirm page).
- "That incident no longer exists." (404 on the confirm page), "That action
  is already being processed.", "Native actions are disabled for this
  channel.".
- Confirm page: 409 "The AI session did not start: {reason}" when admission
  refuses (for example "The incident was already acknowledged or closed; a
  delayed AI session will not be queued."), 400 "This link is not valid.",
  409 "This link was already used.", 410 "This link has expired. Open the
  incident to act there.", 409 "The Notification Channel that posted this
  link is turned off.".
- On Slack and Discord the same admission refusal is not caught by the
  button handler (only the confirm page turns it into a message).
- The acknowledge gate is not applied: an admin can start a Tier 1 or Tier 2
  session from a card on an incident nobody has acknowledged, which the web
  refuses with 409.

*In the code:* `backend/bots/actions.py` (`execute_incident_action`,
`execute_verified_native_action`), `backend/bots/native_callbacks.py`
(`dispatch_native_session_result`), `backend/bots/action_links.py`
(`use_link`), `backend/api/routes/action_links.py`
(`confirm_action_link`), `backend/api/routes/slack_paging.py`
(`process_interaction`), `backend/paging/slack_cards.py`

### When an operator runs a session from the CLI (`opsmender run`)

**Who can do it:** anyone who can run the CLI on the server with access to
its configuration. No OpsMender role is checked.

**What happens:**
1. The Skill comes from `--skill-file` (default `examples/SKILL.md`). The
   tier is `--tier`, else `OPSMENDER_TIER` (default 2); 0 to 3 are taken,
   3 is read as 2.
2. Only a Tier 1 run writes a session row: in the workspace (the oldest
   organization), status `active`, with the incident text as its first chat
   message. In the same transaction it records its own process (a row in
   `app_processes`, kind `cli`) as the session's runner, and from then on
   writes that row every 15 seconds. Tier 0 and Tier 2 runs write no
   session row and record no process.
3. The model is the Anthropic client (`--model` to choose), or a stub with
   `--dry-run`.
4. The MCP server is `--mcp-server`, else the first active workspace server,
   else the first server from the environment. A workspace server runs under
   the workspace's Skill for it instead of the file. At Tier 0 the sandbox
   allowlist is printed. With `--dry-run` no MCP server is opened and no
   tool is offered.
5. The workflow runs as in the app, without memory recall, memory writeback
   or a workflow profile. Tier 0 gets the same time limits. At Tier 0 and
   Tier 2 no approval service exists, so an action that needs approval is
   blocked with "{class} action requires an approval service (none
   configured)".
6. Audit entries go to the JSONL file at `OPSMENDER_AUDIT_LOG` (default
   `./logs/audit.jsonl`), not to the Activity page.
7. A Tier 1 run watches its row: it reads it before the graph starts,
   around each approval wait, before each tool call and every 2 seconds
   while the model works. Once a read finds the session stopped, cancelled
   or moved to another tier by an Override, no approval is asked (the
   action is blocked), a tool call is recorded as not sent, and the next
   model request is refused, which ends the graph; a call or model request
   already in flight completes. The run then prints "The session was
   stopped (from the dashboard, or by the app's restart); nothing more was
   asked or sent." or "The session was overridden to Tier {n} from the
   dashboard, and the app runs it from here; nothing more was asked or
   sent.". Ctrl-C closes the row as
   `stopped` with "The run was interrupted in the terminal; its pending
   approvals expired." and expires its pending requests.
8. At the end a Tier 1 row is closed with the run's status and summary, and
   its pending requests expire, unless a person already stopped it or an
   Override moved it. On every way out (the end, an error, Ctrl-C, a
   refusal after the row was written) the run then stops writing its
   process row and deletes it, giving each at most 5 seconds.
9. Because its process is recorded, a restart of a single-process app
   leaves the run's session alone while the run keeps writing its row. If
   the CLI process dies without that cleanup (killed), its row stops being
   written, and a single-process app's periodic check stops the session once
   the row has gone 90 seconds unwritten (see Restarts); a distributed
   install never does. If the row was deleted but the session is still
   `active` or `awaiting_approval`, the next start or check of a
   single-process app stops it at once.

**What you should see:** the printed session id, tier and Skill, then the
summary, diagnosis, verification, and counts of planned, approved, blocked,
executed and not-sent actions. `--output FILE` writes the final state.

**When it is refused or does nothing:** "Skill file not found: {path}";
"Invalid tier: {tier}. Must be 0-3."; Tier 1 without a database or
workspace: "Tier 1 approval flow requires a reachable database with a
workspace (start `opsmender serve` once to create it)."; "Tier 1 approval
flow requires a reachable database. Connection/setup failed: {error}";
"LLM setup failed: {error}"; "MCP server '{name}' is not an active server
of the workspace or the environment."; a failed connection prints "MCP
connection failed: {error}" and the run continues without tools; any
other error prints "Workflow failed: {error}". Each refusal exits with code 1.

*In the code:* `cli/opsmender.py` (`_run_incident`, `_SessionStopWatch`,
`_close_cli_session`), `backend/services/app_processes.py`
(`ProcessHeartbeat`)

## The capacity queue

### When a session is queued instead of started

**Who can do it:** it happens by itself during admission (auto-start, a web
or API start, a chat start).

**What happens:**
1. Every candidate model is at its cap (`active` plus `awaiting_approval`
   sessions on it), the incident is `open` and nobody has acknowledged it,
   and `force` is not set.
2. The session is created `queued` with `queue_reason` `model_capacity`, a
   queue time, and an expiry `OPSMENDER_SESSION_QUEUE_TTL_SECONDS` later
   (default 900 seconds). A requested saved model is remembered for the
   drain.
3. Inbox notice "AI session queued: {title}", "All configured
   incident-response models are at capacity.", to the incident's owner and
   everyone its pages reached, or every admin and operator when there is
   nobody.

**What you should see:** the session in `queued` on its page and on the
**Session Orchestration** page; Notification Channels get "AI session
queued for capacity".

**When it is refused or does nothing:** besides Stop, Cancel one and Purge
(described in their own flows), a queued session is cancelled before it
starts when:
- the incident is acknowledged or assigned (any assignment, from any
  surface): summary "Incident was acknowledged before AI capacity became
  available.", no Inbox notice; channels get "Queued AI session cancelled"
  when it was acknowledged with **Acknowledge** on the incident page
  (`POST /incidents/{id}/ack`), and get no post for any other
  acknowledgement or assignment;
- it is resolved from a chat card or a signed link: summary "Incident was
  resolved before AI capacity became available.", no notice, no post;
- it is resolved or combined in a way that stops sessions (see the resolve
  flow): no summary, an Inbox notice "Queued AI session cancelled" whose
  text is the reason (for example "Incident resolved by {username}"), no
  channel post;
- the drain finds it expired or the incident handled (next flow).

*In the code:* `backend/services/session_orchestration.py` (`admit_session`,
`notify_capacity_event`), `backend/db/repos.py`
(`IncidentAssignmentRepo.assign`, `SessionRepo.cancel_queued_for_incident`),
`backend/api/routes/incidents.py` (`ack_incident`)

### When the queue drains

**Who can do it:** it happens by itself: on every tick of the queue
scheduler (every `OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS`, default 30, in a
single-process install or the scheduler role), shortly after any session's
run ends, after a Stop that frees a slot, after a session times out, and
after an approval expires.

**What happens:** up to 200 queued sessions are read in drain order:
sessions an admin ranked come first (lowest rank first), then by incident
priority P0, P1, P2, then anything else, then by queue time. For each, in a
transaction of its own:
1. Past its queue expiry: `cancelled`, summary "AI session queue wait
   expired.", Inbox "Queued AI session expired" ("The session was dropped
   after waiting too long for capacity."), channel post "Queued AI session
   expired".
2. Incident gone, not `open`, or acknowledged: `cancelled`, summary
   "Incident was handled before AI capacity became available.", Inbox
   "Queued AI session cancelled" ("The incident was already acknowledged or
   closed."), channel post.
3. Otherwise a model is chosen again (the requested model if there was one,
   else the incident's candidates), honoring caps. With no free slot the
   session keeps its place and the drain moves to the next one, so a later
   session that can use another model may start first.
4. With a slot: `active`, the model recorded, `started_at` now, Inbox "AI
   session started: {title}" ("Capacity became available on {model}."),
   channel post "AI session started after waiting for capacity", and its
   run starts. On a single-process install the process whose drain
   admitted the session is recorded as its runner and runs it; on a
   distributed install the session is announced to the workers.

On a single-process install the scheduler tick first runs the release
check (see Restarts), then the drain, then the approval hold sweep (see
Approvals). A failing release check is logged ("session release check
failed") and the drain still runs; a failing drain or sweep is logged
("session queue scheduler tick failed"); the next tick runs on time.

```mermaid
flowchart TD
  A["Next queued session in drain order"] --> B{"Queue wait expired?"}
  B -->|"yes"| C["cancelled, queue expired notice"]
  B -->|"no"| D{"Incident open and unacknowledged?"}
  D -->|"no"| E["cancelled, incident handled notice"]
  D -->|"yes"| F{"A candidate model has a free slot?"}
  F -->|"no"| G["Stays queued"]
  F -->|"yes"| H["active, run starts"]
```

*In the code:* `backend/services/session_orchestration.py`
(`drain_session_queue`, `schedule_queue_drain`, `SessionQueueScheduler`,
`release_sessions_of_gone_processes`),
`backend/db/repos.py` (`SessionRepo.list_queued_for_drain`,
`SessionRepo.admit_queued`)

### When an admin reorders, force-starts, cancels or purges the queue

**Who can do it:** admins on the Session Orchestration page; removing one
queued session is also open to its incident's owner.

**What happens:**
- **Move to front / Move to back** (`POST /sessions/{id}/queue/reprioritize`
  with `front`, `up`, `back` or `down`): the session gets a rank one below
  the lowest rank in the queue (front, up) or one above the highest (back,
  down); with no ranked session the rank is -1 or 1. Ranked sessions drain
  before every unranked one, so moving a session "to back" while the others
  are unranked moves it ahead of them. `up` and `down` jump to the ends;
  they do not move one place.
- **Force-start now** (`POST /sessions/{id}/queue/force-start`): the session
  becomes `active` on the incident's first candidate model past its cap,
  marked force-started with the occupancy and cap at that moment, with this
  process recorded as its runner on a single-process install, and its run
  starts. It ignores the queue expiry, the incident's status and a
  requested model. It writes no audit entry, no Inbox notice and no channel
  post.
- **Cancel one** (`POST /sessions/{id}/queue/cancel`): `cancelled` with
  `queue_reason` "Removed from queue by {username}". No notice, no post.
  (The session page's **Cancel queued session** button uses Stop instead,
  which notifies; see Stop.)
- **Purge** (`POST /sessions/queue/purge`): every queued session of the
  workspace becomes `cancelled` with "Queue purged by {username}". The
  response is `{"cancelled": n}`. No notices.

**What you should see:** the queue on the Session Orchestration page
reorders, or the session leaves it.

**When it is refused or does nothing:** 409 "Session is not queued" (also
for an unknown session id on cancel, reorder and force-start); 422 "No active
model is configured to start this session" on force-start; 422 for a
direction other than front, back, up or down; 403 on the role check for an
operator on reorder, force-start and purge; 403 "Take the incident first..."
for an operator who does not own the incident on cancel.

*In the code:* `backend/api/routes/sessions.py`
(`reprioritize_queued_session`, `force_start_queued_session`,
`cancel_queued_session`, `purge_session_queue`), `backend/db/repos.py`
(`SessionRepo.set_queue_rank`, `SessionRepo.queue_rank_bounds`)

## What a running session does

### When a session's run starts

**Who can do it:** the app, once a session is admitted (and again after an
Override or a takeover).

**What happens:**
1. **A turn in this process.** Each process runs at most
   `OPSMENDER_INCIDENT_SESSION_CONCURRENCY` session runs at once (default
   1, between 1 and 5). Others wait their turn while their row already says
   `active` and holds its model slot. When its turn comes on a
   single-process install, the run records this process as the session's
   runner if the session is `active` or `awaiting_approval` and has none
   (see Restarts).
2. **The model:** the session's model config. A session with none and no
   provider uses the workspace default model (even a disabled one), else
   the stand-in that
   answers "[workflow offline: no model configured]". A session that names
   a provider and model uses the saved config with that pair, else that
   provider and model with default settings.
3. **The incident and the chat:** the incident's description, plus every
   chat message from a person that no run has read yet, added under
   "Operator context:". Those messages are then marked read.
4. **Tools:** the active MCP servers on the service's MCP allowlist, in
   order; the run connects to the first one only and offers its listed
   tools (the plan prompt still names every allowed server). Integration
   connector actions come only from the service's allowed connectors. An
   incident with no service gets no tools.
5. **The Skill:** the first allowed server's own Skill, else the Global
   fallback Skill, else the file at `OPSMENDER_SKILL_DEFINITION`, else
   `examples/SKILL.md`. A service whose allowlist yields no usable server
   gets an empty policy (every MCP call refused) instead. The Skills bound
   to the allowed connectors are merged in, with their per-tier Custom
   Instructions labelled.
6. **Service context:** the service's name, priority, description, allowed
   MCP servers and connector kinds are appended to the incident text.
7. With no tool source at all, the transcript gets "No MCP servers and no
   integration tools are available for this service, so the session runs
   advisory-only." or, with no service, "This session has no service, so no
   MCP servers and no integration tools are attached and it runs
   advisory-only.".
8. At Tier 0 the sandbox is built and the time limits are set.
9. The audit log gets `session_start` and the incident timeline gets "AI
   session started.". The graph runs.

**When it is refused or does nothing:** any error during setup (the MCP
server not reachable, a Tier 0 per-step limit set above the session limit)
ends the run as `failed` (see the run's end).

*In the code:* `backend/api/session_runner.py` (`run_session_workflow`,
`_run_session_workflow_inner`, `_resolve_llm`, `_resolve_mcp_context`,
`_build_incident_description`, `_record_advisory_only_status`),
`backend/api/app.py` (`_workflow_concurrency_from_env`)

### The stages of a run

The graph's nodes run in the Session workflow's node order (default
`recall`, `observe`, `diagnose`, `plan`, `tier_gate`, `execute`, `verify`,
`summarize`, `remember`). A saved order must keep `tier_gate` right before
`execute` and `plan` before `tier_gate`. Each node's start and end streams to
the session page.

| Stage | What it reads | What it does and writes |
|---|---|---|
| Recall | The incident's title and severity, the service | Finds up to five past lessons (see Memory). |
| Observe | The incident text (marked as untrusted data), recalled lessons | One model call: what is known, affected, worth gathering. |
| Diagnose | The observations | One model call: likely cause, severity, confidence. |
| Plan | The diagnosis, the offered tools with their marks and arguments, operator guidance from redirects | One model call. The answer is read only if it is nothing but a JSON array of actions (or one action, or one code fence holding it). Any other answer is no plan: nothing runs and the transcript says "The model's plan could not be read, so no action was taken.". Text fields are kept to one line of 500 characters. |
| Tier gate | Each planned action | Checks each in plan order (see the tier gate), asks for approvals one at a time, records each blocked action in the audit log. |
| Execute | The approved actions | Sends each through the audited executor, which writes `tool_call_start`, checks the tier again, then writes `tool_call_end` after the call, or `tool_call_blocked` when the check refuses it. A tool that answers with an error is recorded as failed. |
| Later round | What the calls returned | When a call of the round returned a result and a round is left, the graph plans again (see below). |
| Verify | Outcomes and result excerpts | One model call, or, when nothing ran, "No actions were executed in this session, so there is nothing to verify. The incident state is unchanged by this session." with no model call. |
| Summarize | A facts block from the record, result and error excerpts | One model call. Status becomes `completed` unless it is already `failed` or `timed_out`. |
| Remember | The finished state | May write one lesson (see Memory). |

**Later planning rounds.** After `execute`, the graph goes back to `plan`
when the session has not failed or timed out, a round is left, and a call of
the round just run returned a result. The number of later rounds is
`OPSMENDER_SESSION_FOLLOW_UP_ROUNDS` (default 1, at most 3, 0 turns them
off). There are none when nothing can run or when a Skill workflow runs. At
Tier 0 a later round starts only while every call that ran was a read. In a
later round only `safe` calls that need no approval run; at Tier 1 an action
that needs approval is still asked for, with the evidence it was written
from. Anything else is blocked and recorded. A call the session already
proposed is dropped. An unreadable or empty later plan ends the rounds. The
[Operator Guide](operator-guide.md) describes what the model is shown in a
later round and in the summary.

**Tier 1 redirect.** When a person redirects a request, the gate drops the
rest of the plan pass and goes back to `plan` with the guidance (see
Redirect), up to 15 times in one run.

*In the code:* `backend/agent/graph.py` (`build_graph`,
`validate_workflow_node_order`, `DEFAULT_WORKFLOW_NODE_ORDER`),
`backend/agent/nodes.py` (`_build_observe`, `_build_diagnose`,
`_build_plan_with_tool_names`, `parse_plan`, `_build_tier_gate`,
`_gate_in_rounds`, `_execute_in_rounds`, `wants_follow_up`,
`_build_verify`, `_build_summarize`), `backend/audit/executor.py`
(`audited_tool_call`), `backend/config_loader.py`
(`SessionOrchestrationConfig`)

### When the Skill defines its own workflow

**Who can do it:** a Skill author, with a `## Workflow` section. It runs when
the session's workflow profile has **Workflow enabled** and the session has
a tool source to call.

**What happens:** the workflow replaces the model's plan. Steps run in
order:
1. Templates such as `{{incident.title}}` or `{{steps.<id>.output...}}` are
   filled in. A template that cannot be filled fails the step
   (`workflow.step.failed`) and the next step runs.
2. The step's tool is checked at the session tier, made stricter by a
   `tier_override` of `T0`, `T1` or `T2` (the stricter of the two tiers
   wins). `blocked` or `advisory` overrides block the step; `approval`
   forces an approval when the tool is permitted.
3. A blocked step is recorded `workflow.step.blocked`. A step that needs
   approval asks (the request names the step). A rejection or an expiry
   blocks it with the gate's reasons ("Approval rejected by human
   operator", "Approval timed out before human response"); a redirect
   blocks it with "Workflow step approval redirected: {guidance}" (or
   "Workflow step approval redirected" with no guidance) and does not
   re-plan.
4. The call goes through the audited executor. An error fails the step;
   with `on_failure: abort` the workflow stops there, with `continue` the
   next step runs. A completed step's output is available to later steps.

**What you should see:** while the session page is open, Tool Activity
lists each step with its status (after a reload, the step entries are plain
rows named after their entry type); the session's saved progress holds the
workflow result.

**When it is refused or does nothing:** the workflow's own outcome (a failed,
aborted or expired step) does not change the session's final status: the
session still ends `completed` (only an error in the run or a Tier 0 limit
changes it).

*In the code:* `backend/agent/workflow_executor.py` (`WorkflowExecutor`,
`resolve_templates`, `_effective_enforcement`), `backend/agent/nodes.py`
(`_build_workflow_plan`), `backend/skills/parser.py` (`WorkflowStep`)

### When a session's run ends

**Who can do it:** it happens by itself.

**What happens on a normal end:**
1. At Tier 0, when the run ended `failed` or `timed_out` and an MCP server
   is attached, the automatic rollback runs (see Rollback).
2. The summary is grounded: the stored incident status and owner are put
   first, and a correction is added when the model's text claims a
   resolution, an acknowledgement or actions the record does not show.
3. The session row gets its final status, the summary, `ended_at` and its
   progress (observations, diagnosis, plan, workflow result, rollback),
   and the queue drains.
4. Notification Channels get "AI session completed" (with up to 500
   characters of the summary) or "AI session failed" (for `failed` and
   `timed_out`).
5. The audit log gets `session_end`; the incident timeline gets "AI session
   ended.".

**What happens on an error:** the session becomes `failed` with the summary
"Workflow failed: {error}", the queue drains, channels get "AI session
failed", and the session page gets the error. No `session_end` entry, no
"AI session ended." note and no rollback are written, at any tier: the
Tier 0 automatic rollback runs only for a run that returns, which in
practice means a Tier 0 run that timed out.

*In the code:* `backend/api/session_runner.py`
(`_run_session_workflow_inner`, `_set_session_terminal_state`,
`_grounded_summary`, `_progress_snapshot`), `backend/agent/grounding.py`
(`ground_summary`), `backend/bots/notifier.py` (`_format_session_event`)

### When a time limit is hit

- **Tier 0:** each stage may take `OPSMENDER_TIER0_MAX_NODE_SECONDS`
  (default 120) and the whole run `OPSMENDER_TIER0_MAX_SESSION_SECONDS`
  (default 600). A stage over its limit returns `timed_out` with "Node
  '{stage}' exceeded Tier 0 time limit of {n}s" and the graph goes on
  without its output; a model call already running is not stopped. A run
  over its limit is cancelled and ends `timed_out` with "Session exceeded
  Tier 0 wall-clock limit of {n}s"; what the graph had reached is lost from
  the result, so the session keeps no summary, and no progress beyond the
  automatic rollback's counts. At Tier 0
  the approval wait counts against the tier gate's stage limit: if answers
  take longer, the gate's stage times out, nothing in that plan runs, and
  the request it was waiting on is left `pending` until the hold sweep
  expires it.
- **Tier 1 and Tier 2:** no clock on the run. Each approval request expires
  after the approval hold (default 900 seconds).

*In the code:* `backend/agent/timeouts.py` (`wrap_node_with_timeout`,
`ainvoke_with_session_timeout`, `Tier0TimeConfig`)

## Approvals

### When the session asks for an approval

**Who can do it:** the tier gate (or a Skill workflow step) asks, for an
action the check permits only after approval: an `approval` policy at the
session's tier, a generic command tool at Tier 1, or a workflow step with
`tier_override: approval`.

**What happens:**
1. For an integration connector action whose target the connector reads
   first, the target is read and its facts added to the parameters. Nobody
   is asked, and the action is blocked with a reason that starts with the
   connector kind and action and ends "the approval was not asked", when
   the connector cannot be loaded, the call does not fit the action ("the
   call does not fit the action ({problem})"), the connector's credentials
   cannot be read, the target cannot be read, or the model's value for it
   differs from what the target holds.
2. The request is saved with the action (tool, parameters, justification,
   and for a later round the evidence it was written from) and an expiry of
   `OPSMENDER_APPROVAL_HOLD_TTL_SECONDS` (default: the value of
   `OPSMENDER_APPROVAL_TIMEOUT_SECONDS`, default 900 seconds).
3. The session becomes `awaiting_approval`, unless a person has stopped or
   cancelled it: then the request is discarded, nobody is asked, and the
   action is blocked with "the session was stopped; the approval was not
   asked".
4. Every admin and operator of the workspace gets an Inbox notice "Approval
   needed for an AI action", whose text is the justification (or "Tool:
   {name}", or "Review the proposed action." when the action names no
   tool), led by "Written after reading tool results. " for a later
   round, unless they muted the approval category. Its link is
   `/dashboard/incidents/{id}`, a path the dashboard does not have (its
   incident page is `/dashboard/incidents/detail?id={id}`).
5. Notification Channels get "AI session awaiting approval"; the session
   page shows the request.
6. The run checks the request every second until it is answered, the
   session is ended by a person, or it expires. Requests of one plan are
   asked one after another, and nothing in the plan runs until every one of
   them is settled.

**What you should see:** the request on the **Approvals** page, the session
page and the incident's session panel; `/approvals` in chat lists the five
most recent pending requests. The list (`GET /approvals`) is open to any
signed-in user, a viewer included, and shows each request's stored action
with its parameters.

*In the code:* `backend/approvals/service.py` (`ApprovalService.request_and_wait`),
`backend/integrations/tools.py` (`IntegrationToolRuntime.pin_action`),
`backend/agent/nodes.py` (`_build_tier_gate`)

### Who may answer

The Approve, Reject and Redirect routes take admins and operators. For a
request from an incident's session, the answer must also come from an admin,
the incident's owner, or an operator on the team handling the incident (any
operator when it has no team). A request from a session with no incident can
be answered by any admin or operator. Everyone else gets 403 "Only the
incident's owner, an operator of the team handling it or an admin can answer
this approval.". The CLI checks neither rule. Every admin and operator is
notified of a request, including those who may not answer it.

*In the code:* `backend/approvals/decisions.py` (`can_decide`),
`backend/paging/reassign.py` (`can_approve`, `APPROVAL_FORBIDDEN`)

### When a person approves

**Who can do it:** see above, from the Approvals page, the session page,
the incident's session panel, `/approve <id>` in chat, or `opsmender
approvals approve`.

**What happens:**
1. The request is checked in this order: it exists, it is `pending`, the
   person may answer it, it has not expired.
2. The answer is recorded (status `approved`, who, when) in one write that
   also requires that no person stopped or cancelled the session.
3. A session in `awaiting_approval` becomes `active`.
4. An answer by the incident's owner extends their acknowledgement lock, and
   the audit log gets `approval_decision`.
5. The run reads the answer, sends "AI session active" to channels, and the
   action joins the approved list. It runs with the parameters the request
   holds, after the rest of the plan is gated.

**What you should see:** the request shows approved; when the plan pass is
done, the call appears in Tool Activity.

**When it is refused or does nothing:**
- 404 "Approval request not found"
- 409 "Approval request is already {status}"
- 403 "Only the incident's owner, an operator of the team handling it or an
  admin can answer this approval."
- 409 "Approval request expired before it could be resolved": the request is
  expired and a waiting session becomes `timed_out`.
- 409 "Approval request expired because the session was stopped" (or
  "cancelled"): nothing is recorded as the answer.
- 409 "Approval request could not be resolved" when another answer won.
- A later redirect in the same plan pass drops this approved action: it does
  not run.

```mermaid
flowchart TD
  A["Answer"] --> B{"Request exists?"}
  B -->|"no"| R1["404"]
  B -->|"yes"| C{"Still pending?"}
  C -->|"no"| R2["409 already answered or expired"]
  C -->|"yes"| D{"May this person answer?"}
  D -->|"no"| R3["403"]
  D -->|"yes"| E{"Past its expiry?"}
  E -->|"yes"| R4["Expired, a waiting session timed_out, 409"]
  E -->|"no"| F{"Session stopped or cancelled?"}
  F -->|"yes"| R5["Expired with that reason, 409"]
  F -->|"no"| G["Recorded, session active, audited"]
```

*In the code:* `backend/approvals/decisions.py` (`decide`),
`backend/approvals/service.py` (`answer_approval`,
`set_waiting_session_status`), `backend/api/routes/approvals.py`
(`approve_request`, `_resolve_request`)

### When a person rejects

**Who can do it:** as for approve, from the same places (the Approvals page,
the session page, the incident's session panel, `/reject <id>` in chat, or
`opsmender approvals reject`).

**What happens:** the same steps as approve, with status `rejected`. The run
blocks the action with "Approval rejected by human operator", records it as
`tool_call_blocked`, remembers it as rejected (a later round's prompt and
evidence name it), and goes on with the rest of the plan.

**When it is refused or does nothing:** the refusals of approve.

*In the code:* `backend/api/routes/approvals.py` (`reject_request`),
`backend/agent/nodes.py` (`_build_tier_gate`, `rejected_record`)

### When a person redirects

**Who can do it:** as for approve, on the Approvals page or the session page
(not from chat or the CLI), with guidance text of 1 to 4,000 characters.

**What happens:**
1. The request is recorded `redirected` with the guidance (trimmed) as its
   note; the session becomes `active`; `approval_decision` is audited.
2. The run drops the rest of this plan pass: actions approved earlier in the
   same pass do not run, and actions after this one are not asked.
3. The guidance is added to the list of operator guidance and the graph
   goes back to `plan`, which plans again with it. A Skill workflow step
   does not re-plan: the step is blocked with "Workflow step approval
   redirected: {guidance}".
4. From the sixteenth redirect in one run of the session on (an Override or
   a takeover starts a new run, and with it the count), a redirect is not
   followed: the action is blocked with "Maximum Tier 1 redirects reached
   (15); redirect loop stopped.".

**When it is refused or does nothing:** the refusals of approve; 422 for
empty or overlong guidance. Guidance of only spaces passes the length check
and leads to a new plan with no new guidance.

*In the code:* `backend/api/routes/approvals.py` (`redirect_request`),
`backend/agent/nodes.py` (`_build_tier_gate`, `MAX_TIER1_REDIRECTS`),
`backend/agent/graph.py` (`_make_redirect_router`)

### When an approval is answered from chat

**Who can do it:** for `/approve <id>` and `/reject <id>`, a person whose
chat account is verified-linked to an active OpsMender admin or operator,
on a Notification Channel that has the **approvals** capability.
`/approvals` (the list) needs only that capability: anyone in an allowed
chat of the channel can list, linked or not. These are read from the
inbound messages a channel's
webhook delivers (for example a Telegram or Mattermost message, a Discord
slash command, or a message event on the Slack message webhook). Microsoft
Teams channels take no inbound messages, so an approval cannot be answered
from Teams on main.
Slack's slash commands handled by OpsMender are `/ack`, `/take`,
`/release`, `/resolve`, `/snooze` and `/status`; they do not include
`/approve`.

**What happens:** the same decision path as the web (same order of checks,
same audit `approval_decision`), with the note "Approved in chat." or
"Rejected in chat.". A `/approve` or `/reject` that reaches the decision is
recorded in the bot action audit as `ok`, `noop`, `not_found` or
`role_denied`; one refused before that is recorded as `chat_not_allowed`,
`rate_limited`, `unauthorized`, `role_denied`, `capability_denied` or
`bad_args`.

**What you should see:** "Approval request `{id}` approved." (or rejected).

**When it is refused or does nothing:** "This chat is not allowed to use
OpsMender."; "Rate limit hit ({n}/min). Please wait a moment."; "Approvals
is not enabled for this connector."; "This user is not linked to an
OpsMender account. Ask an admin to link platform user `{id}` via `POST
/bot-connectors/<id>/user-links`."; "Your OpsMender role `{role}` cannot run
`/approve`. Required: admin, operator."; "Usage: /approve <approval-id>";
"Approval ID must be a valid UUID."; "Approval request not found.";
"Approval request is already {status}."; "Only the incident's owner, an
operator of the team handling it or an admin can answer this approval.";
"Approval request expired before it could be resolved." (or "... because
the session was stopped."); "Approval request could not be resolved.".

*In the code:* `backend/bots/dispatcher.py` (`dispatch_inbound`,
`_resolve_approval_from_bot`, `_format_approval_list`)

### When an approval is answered from the CLI

**Who can do it:** anyone who can run `opsmender approvals approve|reject
<id>` against the database. No role or approver rule is checked; `--user-id`
names the resolver (optional).

**What happens:** the request is looked up in the oldest organization; the
expiry and a person's Stop or cancel are handled as on the web; when another
answer won, it prints "Approval request is already {status}: {id}" (the web
says "could not be resolved"); otherwise a waiting session becomes
`active`. The CLI writes no
`approval_decision` audit entry, does not extend the owner's acknowledgement
lock and sends nothing to the session page (the run sees the answer at its
next one-second check).

**When it is refused or does nothing:** "Approval request not found: {id}",
"Approval request is already {status}: {id}", "Approval request expired
before it could be resolved: {id}", "Approval request expired because the
session was stopped: {id}" (or "cancelled"), "Invalid UUID: ...", "Approval
command failed: database unavailable. ...", "Approval command failed:
{error}". Each exits with code 1.

*In the code:* `cli/opsmender.py` (`_run_approvals`)

### When an approval hold nears its end, is extended or expires

**Who can do it:** the sweep runs by itself on each queue scheduler tick,
every `OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS` (default 30), and only in a
process that runs the schedulers (a single-process install or the
scheduler role), so a warning or an expiry can come up to one tick late;
**Extend session** (on the Approvals page) is for anyone who may answer the
request.

**What happens:**
1. **Warning.** When a pending request has `OPSMENDER_APPROVAL_EXTENSION_WARNING_SECONDS`
   (default 60) or less left and has not been warned about, every admin and
   operator gets an Inbox notice "Extend AI session approval hold?" ("This
   approval will expire in about a minute and release its model slot."),
   linking to the Approvals page. One warning per hold.
2. **Extend** (`POST /approvals/{id}/extend`): the expiry becomes now plus
   the approval hold, the extension count goes up, and the warning can come
   again. No audit entry.
3. **Expiry.** A request past its expiry is marked `expired` by the sweep,
   by the run's own check (within a second), or by an answer that comes too
   late. A session still `awaiting_approval` becomes `timed_out` with
   `ended_at`, its slot is freed, and the queue drains.
4. The run blocks the action with "Approval timed out before human
   response" and sets the run's status to `timed_out`, but it does not stop
   there: the rest of the plan is still gated (a later request moves the
   session back to `awaiting_approval`), actions approved earlier in the
   plan still run, no later round starts, and the run then verifies,
   summarizes and ends `timed_out`.

**What you should see:** the request shows expired; the session
`timed_out`. When a run is waiting on the request, channels get "AI session
failed" when the run reads the expiry, and again when the run ends. The
sweep itself posts nothing to channels, so a request with no run waiting
on it (for example one of a crashed process's session not yet released,
one left from before processes were recorded, or one whose distributed
worker stopped) expires with no channel post.

**When it is refused or does nothing (Extend):** 404 "Approval request not
found"; 403 "Only the incident's owner, an operator of the team handling it
or an admin can answer this approval."; 409 "Approval request is already
{status}"; 409 "Approval request has expired"; 409 "Approval request could
not be extended". A session that is no longer `awaiting_approval` (stopped,
cancelled, completed, failed) keeps its status when its request expires.

*In the code:* `backend/services/session_orchestration.py`
(`sweep_approval_holds`), `backend/api/routes/approvals.py`
(`extend_request`), `backend/approvals/service.py`
(`ApprovalService.request_and_wait`, `_sync_session_status`)

### When an answer comes after the session ended

- **The session was stopped or cancelled by a person** (or by a resolve
  that stops sessions):
  its pending requests were expired by the Stop. A request the Stop missed
  (written as the Stop committed) is expired by the answer, with the note
  "Expired because the session was stopped.", and the person gets "Approval
  request expired because the session was stopped". An answer the run reads
  after a Stop is not acted on: the action is blocked with "the session was
  stopped during the approval wait", even when it was an approval.
- **The session ended any other way** while a request was still pending (a
  run that failed during the wait, or a Tier 0 run whose time limit ran out
  during it): the answer is recorded and audited (not by the CLI), the
  session keeps its status, and nothing runs.
- **The session was released** because its process was gone (an orderly
  shutdown or restart, a crash, a killed CLI run, or a live process judged
  gone, on a single-process install; see Restarts): the release expired
  its pending requests and stopped it, so an answer is refused as after a
  Stop, with 409 "Approval request is already
  expired" on the web ("Approval request is already expired." in chat,
  "Approval request is already expired: {id}" from the CLI), and an
  Override gets 409 "Session is not running (status=stopped)". Until a
  crashed process's session is released it still shows `awaiting_approval`:
  an answer then is recorded, the session becomes `active` with no run
  behind it, and the release later stops it as an `active` session; the
  approved action never runs.
- **A waiting session with no process recorded whose run is gone** (one
  from before processes were recorded, or from the demo seed) is never
  released while it waits: an answer makes it `active` with no run behind
  it, and the next start of a single-process app stops it. On a distributed
  install nothing is released, and a worker's run still waiting on the
  request acts on the answer.

*In the code:* `backend/approvals/service.py` (`answer_approval`,
`session_end_reason`, `ApprovalService._ended_resolution`),
`backend/approvals/decisions.py` (`decide`),
`backend/services/session_orchestration.py` (`_release`)

## Override, Stop and cancel

### When a person overrides a running session

**Who can do it:** an admin or the incident's owner (any admin or operator
for a session with no incident), on a session that is `active` or
`awaiting_approval`. The session page offers **Override → Tier 1** on a
Tier 0 session and **Override → Tier 2** on a Tier 0 or Tier 1 session.

**What happens:**
1. The session's run in this process is cancelled and its pending requests
   are expired.
2. The same session row becomes `active` at the chosen tier, with this
   process recorded as its runner (on a distributed install, none is
   recorded).
3. If the incident has no owner, the person who overrode becomes its owner
   (timeline "Acknowledged the incident (via session)."); an owner keeps it,
   and a different owner is never replaced.
4. The audit log gets `tier_override` with the actor and the tier before and
   after.
5. The incident's channel cards are refreshed when the owner changed; the
   session page gets the override.
6. The run starts again from the beginning in this process, at the new
   tier: recall, observe and the rest, reading any chat messages no run has
   read. What the earlier run did is not undone.

**What you should see:** the session at its new tier, a new "AI session
started." on the timeline, new approvals where Tier 1 asks.

**When it is refused or does nothing:**
- 404 "Session not found"
- 403 "Take the incident first. Only its owner or an admin can start, stop or
  steer its AI session."
- 409 "Session is not running (status={status})" (a queued session included)
- 400 "Override can only reduce autonomy. Choose a tier less autonomous than
  the current Tier {n}."
- 422 for a tier other than 1 or 2.
- A run in another process than the one that took the Override (on a
  distributed install the worker's run; with several single-process app
  processes on one database, a run in another of them) is not cancelled,
  and its tool calls are not refused (only a stopped or cancelled session's
  are), so it keeps working at the old tier while the new run works in the
  process that took the Override. If that run was waiting on an approval,
  the Override's expiry of the request ends its wait as an expiry: it
  writes `timed_out` and `ended_at` over the overridden, now `active`,
  session, posts "AI session failed" to channels and drains the queue,
  while the new run goes on.

*In the code:* `backend/api/routes/sessions.py` (`override_session`),
`backend/paging/escalation.py` (`acknowledge`),
`backend/services/app_processes.py` (`runner_id`)

### When a person stops a session

**Who can do it:** an admin or the incident's owner (any admin or operator
for a session with no incident), with **Stop** (or **Cancel queued
session**) on the session page, on a session that is `queued`, `active` or
`awaiting_approval`.

**What happens:**
1. The session's run is cancelled at once if it runs in the process that
   took the Stop. A tool call already sent may still finish on the target
   system.
2. Its pending approval requests are expired.
3. The session becomes `stopped` (or `cancelled` when it was queued) with
   `ended_at` now. Its summary is not changed.
4. For a queued session: Inbox "Queued AI session cancelled" ("Cancelled by
   {username}.") to the owner and paged people (or admins and operators),
   and channels get "Queued AI session cancelled".
5. The queue drains when the session was queued or had a model.
6. The session page gets the end, "Session stopped by {username}".

What the run does afterwards:
- **In the process that took the Stop:** nothing; it was cancelled. No
  `session_end` entry, no "AI session ended." note, no rollback.
- **In another process** (a distributed worker, or another single-process
  app process on the same database): the Stop does not reach it. That run
  reads
  the session before every tool call and refuses each one from the Stop on:
  the call is recorded as ended with "the session was stopped; the call was
  not sent", and no rollback ever undoes it. It asks no new approval and
  does not act on an answer it reads after the Stop. Its model calls go on;
  at its end it writes its own status (for example `completed`), summary and
  `ended_at` over `stopped`, posts that status to channels, and writes
  `session_end` and "AI session ended.". A Tier 0 run that times out after
  the Stop still rolls back what it ran before.
- A tool call whose check of the session cannot read the database is sent
  (a warning is logged).

No audit entry records the Stop itself, and channels get no post for a
stopped running session.

**When it is refused or does nothing:**
- 404 "Session not found"
- 403 "Take the incident first. Only its owner or an admin can start, stop or
  steer its AI session."
- 409 "Session is not running (status={status})"

```mermaid
flowchart TD
  A["Stop"] --> B{"Status"}
  B -->|"queued"| C["cancelled, notices, drain"]
  B -->|"active or awaiting_approval"| D["Expire requests, stopped"]
  D --> E{"Where is the run?"}
  E -->|"the process that took the Stop"| F["Run cancelled"]
  E -->|"another process"| G["Run goes on, refuses tool calls"]
  G --> H["Writes its own end status over stopped"]
```

*In the code:* `backend/api/routes/sessions.py` (`stop_session`,
`_expire_pending_approvals`), `backend/api/session_runner.py`
(`cancel_session_workflow`, `_refused_once_ended`),
`backend/approvals/service.py` (`SessionStoppedError`, `NOT_SENT`)

### When an incident is resolved, combined or deleted while its session runs

**Who can do it:** whoever may resolve, combine or delete the incident.

**What happens:** resolving from the incident page, a bulk resolve, a
phone page, a clearing alert or ticket sync stop every in-progress session
of the incident as a Stop does, and combining an incident into another stops
those of the incident being combined:
queued ones become `cancelled` (with an Inbox notice carrying the reason,
for example "Incident resolved by {username}"), running ones `stopped`,
pending requests expired, the session page told. Deleting an incident
cancels its sessions' runs in this process before the sessions are deleted
with it. A run in another process (a distributed worker, or another
single-process app process on the same database) is not cancelled; it
refuses every further tool call with "the session no longer exists; the
call was not sent".

**When it is refused or does nothing:** resolving from a chat card (Slack,
Discord), a signed action link or Slack's `/resolve` does not stop a
running session: the card buttons and links cancel only queued sessions, and
`/resolve` not even those (the drain cancels them later). The session keeps
working on the resolved incident.

*In the code:* `backend/api/session_runner.py` (`stop_incident_sessions`,
`cancel_session_workflows`), `backend/api/routes/incidents.py`,
`backend/api/routes/ingest.py` (`_stop_sessions_on_resolve`),
`backend/api/routes/ticket_sync.py`, `backend/api/routes/voice.py`,
`backend/bots/actions.py` (`execute_incident_action`),
`backend/api/routes/slack_paging.py` (`_handle_slash`)

## Rollback

Rollback replays the **compensating inverse** a Skill names for a tool,
with the original call's parameters, in reverse order of the calls. Which
calls are candidates, for both kinds of rollback:

- A call is a candidate when the audit log holds its `tool_call_start`
  and an end for the same tool. This includes a call whose end records an
  error or a server's rejection, and, on a second rollback, the inverse
  calls the first rollback made. Ends are matched to starts by tool name,
  earliest start first, so a start with no end of its own (a call the
  executor refused, a failed rollback attempt, a call cut off midway) can
  take the end of a later call of the same tool, and its parameters are
  the ones replayed.
- Never undone: an action the tier gate refused (it has no
  `tool_call_start`), a call recorded as not sent after a Stop, and a call
  whose tool names no inverse (recorded as `tool_call_blocked` with
  "rollback skipped: no compensating inverse declared"). The automatic
  rollback only ever runs for Tier 0 sessions.
- An inverse runs through the Tier 0 sandbox, so an inverse that is not
  permitted at Tier 0 fails. One failure does not stop the others.
- Each attempt is audited: `tool_call_start` with `_rollback_of` naming the
  original tool, then `tool_call_end` ("succeeded") or `tool_call_blocked`
  ("rollback failed: {error}").

### When a Tier 0 session times out (automatic rollback)

**Who can do it:** it runs by itself at the end of a Tier 0 run whose result
status is `failed` or `timed_out` and that had an MCP server. A run that
stops on an error never returns a result, so in practice this is a Tier 0
run that timed out.

**What happens:** the session's audit history is rebuilt into candidates,
the server is connected again, and the inverses are replayed under the
sandbox. The counts (attempted, succeeded, failed, skipped) are saved in the
session's progress and sent with the session's end.

*In the code:* `backend/api/session_runner.py` (`_auto_rollback_tier0`),
`backend/workflow/rollback.py` (`reconstruct_tool_calls`,
`replay_compensating_inverses`)

### When an admin asks for a rollback

**Who can do it:** admins, with `POST /sessions/{id}/rollback`, on a session
of any tier and any status (a running one included). No session-control
check applies.

**What happens:**
1. The session's audit history is rebuilt into candidates. With none, the
   answer is all zeros.
2. The Skill is the one bound to the named MCP server, else the Global
   fallback Skill.
3. With `dry_run: true`, the inverses are resolved and listed, nothing is
   called and nothing is audited.
4. Otherwise the server is connected, its tools listed, the Tier 0 sandbox
   built from that Skill, and the inverses replayed and audited at the
   session's tier.

**What you should see:** the report: attempted, succeeded, failed, skipped,
and each step's original tool, inverse, parameters, status and error. Who
asked is not recorded.

**When it is refused or does nothing:**
- 404 "Session not found"
- 400 "mcp_server is required unless dry_run is true"
- 400 "MCP server not found: {name}"
- 409 "No skill definition available, so compensating inverses can't be
  resolved"
- 403 on the role check for operators.

```mermaid
flowchart TD
  A["Rollback request"] --> B{"Session exists?"}
  B -->|"no"| R1["404"]
  B -->|"yes"| C{"Server named or dry run?"}
  C -->|"neither"| R2["400"]
  C -->|"yes"| D{"Calls to undo?"}
  D -->|"none"| Z["All zeros"]
  D -->|"some"| S{"Named server found,<br/>or none named?"}
  S -->|"no"| R4["400 server not found"]
  S -->|"yes"| E{"Skill found?"}
  E -->|"no"| R3["409"]
  E -->|"yes"| F{"Dry run?"}
  F -->|"yes"| G["Plan listed, nothing called"]
  F -->|"no"| H["Inverses replayed under the sandbox"]
```

*In the code:* `backend/api/routes/sessions.py` (`rollback_session`),
`backend/workflow/rollback.py`

## Session chat

### When a person sends a message to a session

**Who can do it:** an admin or the incident's owner (any admin or operator
for a session with no incident), in the session's chat on the web (`POST
/sessions/{id}/messages`, 1 to 10,000 characters), or
with `/chat <session-id> <message>` from a Notification Channel that has the
**copilot_chat** capability. Anyone with the Admin or Operator role can read
the chat. Messages are taken whatever the session's status, after it ended
too.

**What happens:**
1. The message is saved as the person's (a chat message is saved as
   "[{platform} chat {chat id}] {message}") and shown to everyone watching
   the session. A web message from the incident's owner extends their
   acknowledgement lock.
2. The **co-pilot** answers it in the background: one model call with the
   incident's title, status, severity and description, the session's tier,
   status and summary, and the whole chat so far. The co-pilot runs no tool.
   Its answer is saved and shown, and sent to every chat that used `/chat`
   on this session.
3. The session's workflow does not read the message while it runs. A run
   reads only the messages no run has read yet, when it starts; so a message
   sent during a run reaches the workflow only if the session runs again
   (Override or takeover). The initial briefing of a start is read by the
   first run.

**What you should see:** the message, then the co-pilot's answer. With no
model, the answer is "[co-pilot offline: no model configured]". A failure
is shown as a co-pilot chat error.

**When it is refused or does nothing:** 404 "Session not found"; 403 "Take
the incident first. Only its owner or an admin can start, stop or steer its
AI session."; 422 for an empty or overlong message; 500 "Failed to persist
session message". From chat: "Copilot Chat is not enabled for this
connector.", "Usage: /chat <session-id> <message>", "Session ID must be a
valid UUID.", "Session not found.", the session-control message, and on
success "Message relayed to session `{id}`. The co-pilot reply will appear
in the OpsMender dashboard.".

*In the code:* `backend/api/routes/sessions.py` (`create_session_message`),
`backend/chat/responder.py` (`respond_to_user_message`),
`backend/bots/dispatcher.py` (`dispatch_inbound`),
`backend/bots/notifier.py` (`deliver_copilot_relay`),
`backend/api/session_runner.py` (`_resolve_incident_and_messages`)

### When a person switches a session's model

**Who can do it:** an admin or the incident's owner (any admin or operator
for a session with no incident). The choices are the active models of the
incident's service and the workspace default when it is active.

**What happens:** the session's model is changed. A run already working
keeps the model it started with; the new model is used by the co-pilot and
by the next run of the session. No status check applies. Because a model's
occupancy is counted from the sessions recorded on it, switching an
`active` or `awaiting_approval` session moves its slot to the new model
with no cap check (the new model can go past its cap) and no queue drain
for the slot freed on the old one.

**When it is refused or does nothing:** 404 "Session not found"; 403 the
session-control message; 422 "Model is not available for this session".

*In the code:* `backend/api/routes/sessions.py` (`switch_session_model`,
`_allowed_model_config_ids_for_session`)

## Restarts

A run lives in the app process that runs it, and nothing resumes it once
that process is gone. So that a slot is not held by a session no process
runs any more, a single-process app (`OPSMENDER_DEPLOYMENT_MODE`
`monolith`, the default) records which process runs each session and
**releases** the sessions whose process is gone.

**Which process runs a session.** When a single-process app starts, before
anything else that touches sessions, it records itself: a row in
`app_processes` with a new id, kind `server`. If that first write fails,
the app does not start. It then writes the row's last-seen time, with the
database's clock, every 15 seconds. Every session it makes `active` (a
start, an auto-start, a chat start, the queue drain, a force start, a
takeover, an Override) carries its id as the session's runner, written in
the same change (a takeover writes only the runner and leaves the status
as it is), and a run that starts in it records it on a running session
that has none. Each process that runs the app records itself, so an
install that runs the app in several processes on one database (several
instances, or several `uvicorn` worker processes) has one row per process,
and each session names the one process that runs it. A Tier 1 `opsmender
run` records its own process (kind `cli`) with its session row, writes it
every 15 seconds while it runs and deletes it when it ends, on any
deployment. On a distributed install the app records no process, so the
sessions it runs carry none; a Tier 1 `opsmender run` still records its
own, but nothing there ever releases its session.

### When an app process stops or the app restarts

**Who can do it:** it happens by itself: when a single-process app shuts
down, when it starts, and on every tick of its queue scheduler.

**What happens:**
1. **Orderly shutdown.** The process cancels its running session runs
   (their status is not changed), then stops writing its row and deletes
   it, giving a write in flight and then the delete at most 5 seconds each.
   Its sessions now name a process that has no row. If the delete fails or
   takes longer than 5 seconds (logged as "app_process.delete_failed"), the
   row stays and its sessions are released as after a crash. A session the
   queue drain admits during the shutdown, after the row is deleted, names
   the deleted process too and is released the same way as the others.
2. **Startup.** Before any scheduler starts, the starting process releases
   every `active` or `awaiting_approval` session whose recorded process has
   no row, and every `active` session with no process recorded (one from
   before processes were recorded, or from a distributed install). It
   leaves a session whose process still has a row, even a row that is no
   longer written (a crash), and an `awaiting_approval` session with no
   process recorded.
3. **The periodic check.** On every tick of the queue scheduler (every
   `OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS`, default 30), before the queue
   drain, every single-process app releases the `active` and
   `awaiting_approval` sessions of a process whose row is gone. It also
   releases those of a process whose row was not written for 90 seconds by
   the database's clock, but only while it may judge that: its own writes
   have each succeeded within 15 seconds and come within 30 seconds of the
   one before, on its own clock and the database's, for at least 90
   seconds, and its own last write is within 30 seconds of the database's
   time. These conditions are there so that a database outage, a stalled
   process or a host that slept does not make live processes stop each
   other's sessions. While it may judge, it first deletes rows not written
   for a day. The check never touches a session with no process recorded.
4. **A process never releases its own sessions**, at startup or in the
   check.
5. **A release**, one session at a time, each in its own transaction:
   - its pending approval requests expire;
   - it becomes `stopped` with the summary "Stopped: the app restarted
     while this session was running." and `ended_at` now, but only if it is
     still in the status, and with the recorded process, it was chosen
     with: a Stop, an answer, a takeover or an Override that came first
     wins, and the release then changes nothing, its requests included;
   - its incident's timeline gets "The app restarted while an AI session
     was working on this incident, so the session was stopped. Nothing it
     was doing was retried." for an `active` session, or "The app restarted
     while an AI session on this incident was waiting for an approval, so
     the session was stopped and its approval request can no longer be
     answered. The action it asked for was not run." for one awaiting
     approval.

   Nothing is retried. The log gets "session.startup_release stopped={n}
   active={n} awaiting_approval={n}" at startup, or
   "session.gone_process_release ..." from the check. A session whose
   release fails is logged ("session.release_failed") and left for the
   next check (one with no process recorded, for the next start); the
   others go on.
6. `queued` sessions stay queued; the drain that follows the check starts
   them as slots allow.

**What you should see:**
- After an orderly shutdown of a single-process app process, with or
  without a restart, the sessions it was running or holding for an approval
  are `stopped` as soon as a new process starts, or at the next tick of
  another live app process sharing the database, whichever comes first,
  without waiting the 90 seconds; their slots are then free.
- After a crash, the old process's row stays, so the new process's start
  leaves its sessions. They keep their status and their slots until the old
  row has gone 90 seconds unwritten and a live single-process app has been
  writing on time for 90 seconds; the first tick of that app's scheduler
  after both releases them. When the restarted process is the only one,
  that is, with the defaults, about 90 to 120 seconds after it starts.
- An answer to the request of a released session is refused as after a
  Stop: 409 "Approval request is already expired"; an Override gets 409
  "Session is not running (status=stopped)".
- A Tier 1 CLI run's session is left by a start and by the check while the
  CLI keeps writing its row, so a server restart does not stop it. If the
  CLI process is killed without its cleanup, its row stops being written
  and a single-process app's check releases the session once the row has
  gone 90 seconds unwritten. If the CLI's writes stop reaching the
  database for 90 seconds while it still runs, the session is released the
  same way, and the run, finding its session stopped, ends at its first
  check whose read of the session succeeds (a read that fails counts as
  not stopped).
- A live server process is judged gone in the same way when its writes do
  not reach the database for over 90 seconds, or its host slept that long,
  while another single-process app can judge: that app releases the
  process's sessions while their runs go on. Those runs then behave as
  after a Stop taken in another process: they refuse every further tool
  call and approval, and at their end write their own status over
  `stopped` (see Stop).
- On a single-process install, an `awaiting_approval` session with no
  process recorded (one from before processes were recorded, or from the
  demo seed) is left waiting. If nobody answers, the hold sweep expires
  its request and it becomes `timed_out`. If someone answers, it becomes
  `active` with no run behind it and no process recorded, keeps its slot,
  and is stopped by the next start of a single-process app.

**When it is refused or does nothing:**
- If the startup release fails as a whole, the log gets "sessions: startup
  release failed: {error}" and startup continues. A failing periodic check
  logs "session release check failed", and the drain and the approval
  hold sweep still run.
- A release writes no audit entry, no Inbox notice and no channel post.
- On a distributed install the app records and releases nothing: a
  session whose worker stopped mid-run stays `active` and keeps its slot;
  one in `awaiting_approval` keeps it until the hold sweep (run by the
  scheduler role) expires its request and it becomes `timed_out`.

```mermaid
flowchart TD
  A["Session active or awaiting_approval"] --> M{"Deployment mode"}
  M -->|"distributed"| N["Never released"]
  M -->|"monolith"| B{"Process recorded?"}
  B -->|"none"| C{"Status"}
  C -->|"active"| D["Released at the next start"]
  C -->|"awaiting_approval"| E["Left waiting"]
  B -->|"this process"| F["Never released by it"]
  B -->|"another process"| G{"That process row"}
  G -->|"deleted"| H["Released at a start or a check"]
  G -->|"unwritten 90 seconds"| I["Released by a check<br/>whose process may judge"]
  G -->|"fresh"| J["Left"]
```

*In the code:* `backend/services/app_processes.py` (`ProcessHeartbeat`,
`start_runner`, `stop_runner`, `record_runner`, `HEARTBEAT_SECONDS`,
`STALE_SECONDS`, `STOP_WAIT_SECONDS`, `FORGET_SECONDS`),
`backend/services/session_orchestration.py`
(`release_interrupted_sessions`, `release_sessions_of_gone_processes`,
`_release`, `INTERRUPTED_SUMMARY`, `INTERRUPTED_NOTES`,
`SessionQueueScheduler`), `backend/api/app.py` (`_lifespan`),
`cli/opsmender.py` (`_run_incident`), migration `09b7b422d190`

## Memory and postmortem drafts

Managing memories by hand is described in the [Memory Guide](memory-guide.md),
and the postmortem editor in the [Postmortem Guide](postmortem-guide.md).

### When a session recalls lessons

**Who can do it:** the `recall` stage of every app run (not CLI runs).

**What happens:**
1. A query is made from the incident's title (lower-cased, words of three
   or more letters, common words dropped) and a tag from its severity.
2. Every memory of the workspace is scored: 2 when it belongs to the
   incident's service, 0.5 when it has no service, 1 per shared tag, 0.5
   when the whole query appears in its title or summary (else 0.25 when one
   query word does). Memories scoring above 0 are ranked and the top five
   are taken.
3. Each one is logged against the session (the **Memories used** list) and
   its last-used time is updated.
4. The lessons are put before the incident in the `observe` prompt as "Past
   lessons from similar incidents", each summary cut at 1,200 characters,
   as advisory context.

**When it is refused or does nothing:** any failure is logged and the run
goes on without memory. Memory never changes what the tier gate allows.

*In the code:* `backend/memory/retrieval.py` (`recall_for_session`,
`derive_query`, `format_memories_as_markdown`), `backend/db/repos.py`
(`IncidentMemoryRepo.find_relevant`), `backend/agent/nodes.py`
(`_build_recall`, `_build_observe`)

### When a session writes a lesson

**Who can do it:** the `remember` stage at the end of an app run.

**What happens:**
1. A lesson is written only when the run's status is `completed`, no error
   is set, no tool call failed, and the summary or the diagnosis has at least
   20 characters. Blocked actions do not prevent it.
2. One model call distills a title, up to five tags and a summary, as JSON.
   An answer that is not that JSON is skipped.
3. The memory is saved for the incident's service (or as a global memory
   when the incident has none), with the incident as its source. It can be
   recalled at once.
4. When the service's memories (or the global ones) number more than 50,
   one compaction pass deletes older memories with the same title, then,
   only if more than 50 remain, lets one model call delete up to five
   near-duplicates. Compaction does not spare pinned memories. With
   `OPSMENDER_MEMORY_EVICTION_ENABLED` on, memories past
   `OPSMENDER_MEMORY_MAX_PER_SERVICE` (default 500) are deleted least
   recently used first, pinned ones never.

**When it is refused or does nothing:** a run cancelled in its own process
(by a Stop, an Override, a takeover, a resolve that stops sessions or an
incident deletion) never reaches this stage, and neither does a run cut off
by its process stopping; any failure is logged and the session is
unaffected. Neither writing nor compaction writes an audit entry.

*In the code:* `backend/memory/writeback.py` (`should_remember`,
`remember_for_session`, `maybe_compact`, `maybe_evict`),
`backend/agent/nodes.py` (`_build_remember`)

### When a postmortem draft is made from the sessions

**Who can do it:** admins and operators, from the postmortem editor
(`POST /incidents/{id}/postmortem/draft`).

**What happens (the session side):** the draft is built without a model
from the incident's sessions as their runs saved them: the latest summary
becomes the Summary; the latest diagnosis the Root cause; the latest
observations go under Impact; the planned actions of the latest session
that saved a plan (every planned action, blocked ones included) become the
Resolution list, while a session that ran a Skill workflow saves no plan,
so its steps are not listed; and each session's start, end and final status
go on the Timeline. Nothing is saved until the person saves the editor. A Tier 0
session that hit its session time limit saved no summary, observations,
diagnosis or plan, so it adds only its times.

*In the code:* `backend/services/postmortem_draft.py` (`draft_postmortem`),
`backend/api/routes/incidents.py` (`draft_incident_postmortem`)

## Secret masking

A masked value reads `[redacted secret]` (a private key block reads
`[redacted private key]`). One masking function serves tool results and the
chat line; the log file has its own rules and then runs the same last step
(see The log file). Every example below was run through the masking code;
all values are fakes.

### What is masked

**Shapes anywhere in text:** PEM private key blocks; AWS access key ids
(`AKIA` and 16 characters); JSON Web Tokens; keys starting `sk-` (with 16
or more characters after it); tokens starting `ghp_`, `gho_`, `ghu_`,
`ghs_` or `ghr_` with 20 or more characters after it; tokens starting
`glpat-`, `ntn_` or `github_pat_` with 12 or more; Slack `xoxa-`, `xoxb-`,
`xoxp-` and `xoxs-` tokens; `Bearer` followed by 16 or more characters;
`Basic` followed by credentials that decode to `user:password`.

**A value after a name in text.** The value must have 8 or more
characters, after the name and `=` or `:` (no other separator).

| Name | Masked | Shown |
|---|---|---|
| `password`, `passwd`, `pwd`, `token`, `secret`, `api_key`, `api-key` or `apikey` as a word of its own; the value may be on the next line | `password=fixture-pw-0101`, `token:` with the value on the next line | `password=short12` (7 characters) |
| A longer name ending in `password`, `passwd`, `token` or `secret`, in `_pwd` or `-pwd`, or in `api`, `access`, `private` or `secret` followed by `key` (`_`, `-` or nothing between); the value on the same line | `DB_PASSWORD=fixture-pw-0101`, `dbpassword=...`, `mytoken=...`, `api_token: ...`, `AWS_SECRET_ACCESS_KEY=...`, `secretKey=...`, `DB_PWD=...`, `--password=...` | `OLDPWD=fixture-pw-0101`, `DBPWD=...`, `DB_PASSWORD:` with the value on the next line |
| `SECRET_KEY_BASE`, `FERNET_KEY`, `ENCRYPTION_KEY` | `FERNET_KEY=fixture-pw-0101`, `ENCRYPTION_KEY: ...` | `FERNET_KEYS=...`, `ENCRYPTION_KEY_2=...`, `MASTER_KEY=...` |
| A name of the first two rows with a number right after it or after `_` (`pwd` only alone or after `_`) | `DB_PASSWORD2=fixture-pw-0101`, `TOKEN_3=...`, `secret_key_2=...`, `DB_PWD2=...` | `mypwd2=...`, `TOKEN-3=...`, `DB-PASSWORD-2=...`, `DB_PASSWORD_V2=...` |
| A name ending in `_PASS` in capitals, with or without a number | `DB_PASS=fixture-pw-0101`, `SMTP_PASS=...`, `DB_PASS2=...` | `db_pass=...`, `PASS=...`, `DbPass=...`, `X_PASSPHRASE=...` |

After the names of the last three rows, a reference is kept: a value that
starts with `${`, `$(`, `{{`, `arn:` or `projects/` (`FERNET_KEY:
${FERNET_KEY}` is shown). After the names of the first two rows it is
masked (`SECRET_KEY: ${SECRET_KEY}` is masked).

**A flag's value in the next word,** of 8 or more characters, with one or
two dashes before the flag:

| Flag | Masked | Shown |
|---|---|---|
| A flag whose name is, or ends after `-` or `_` in, `password`, `passwd`, `token`, `api-key`, `access-key` or `secret-key` (`-`, `_` or nothing before `key`), or ends in `-secret` or `_secret` after a prefix | `--password fixture-pw-0109`, `--db-password ...`, `--auth-token ...`, `--client-secret ...`, `--api_key ...`, `--secretkey ...`, `-password ...`, `--password "fixture pw 0109"` | `--dbpassword ...`, `--authtoken ...`, `--clientsecret ...` |
| Flags not read | | `--pass`, `-p`, `--secret`, `--pwd`, `--private-key`, `--passphrase`, `--no-password` |
| Values taken for help text or kept | | `--password secretpass` (letters only), `--password PASSWORD` (capitals), `--token <token>`, `--password ${DB_PASSWORD}` (a reference) |

**A URL's password:** `scheme://user:password@host`, 8 or more characters
up to the first `@`, also when it is a reference.
`postgresql://app:fixture-pw-0101@db:5432/app` becomes
`postgresql://app:[redacted secret]@db:5432/app`; a port (`host:5432/`) is
not read as a password.

**Fields, keys and environment entries.** These are read in a result's
JSON, in a string that is wholly JSON (read as JSON, and written back as
JSON when anything in it is masked), as a quoted `"NAME": "value"` field in
text, and as an environment entry (`{"name": ..., "value": ...}`, whose
`value` is masked when its `name` is read) in a result's JSON or in a
string that is wholly JSON. A name is first folded: it is split where a
lower-case letter or digit meets a capital (`dbPassword` becomes
`db_password`), lower-cased, and every other separator becomes `_`. A run
of capitals joined to the next word is not split (`DBPassword` folds to
`dbpassword`). The `_PASS` rule reads the name as written.

| Name, after folding | Value masked | Masked | Shown |
|---|---|---|---|
| `accesstoken`, `apikey`, `clientsecret`, `docker_auth_config`, `pgpassword`, `privatekey`, `refreshtoken`, or a name that is, or ends in `_` followed by, `password`, `passwd`, `pwd`, `token`, `secret`, `api_key`, `access_key`, `private_key`, `authorization` or `cookie` | As a dict key or environment entry: any value but null, however short. As a quoted field in text: a quoted string, however short | `DB_PASSWORD`, `dbPassword`, `x-api-key`, `Authorization`; `"password": "abc"` in text | `dbpassword`, `mytoken`, `DBPassword`, `APIToken`, `MYSQLPassword`, `AWSSecret` |
| `secret_key`, `secret_key_base`, `fernet_key`, `encryption_key`, a name of the row above with a number after it, or a name ending in `_PASS` in capitals (as written) | A string of 8 or more characters that is not a reference and holds no `[` or `…`; as a quoted field in text, also no raw control character, DEL or bad escape | `secret_key`, `secretKey`, `SECRET_KEY`, `FERNET_KEY`, `DB_PASSWORD2`, `DB_PASS` | `db_pass`; `SECRET_KEY` with a 7-character value; `FERNET_KEY` with a number |

### What is still shown in tool results and the chat line

**Short values.** Under 8 characters in text after a name (except an older
name's quoted `"NAME": "value"` field, which is masked at any length),
after a flag, or in a URL (`postgres://app:fake-07@db/app`); under 8
characters under the newer names as a field, key or entry.

**Shapes not read:**
- a flag and its value as separate list items, such as a container's
  `args` (`["--password", "fixture-pw-0109"]`), as a dict and as JSON text;
- an environment entry inside other text (`pod spec: "env": [{"name":
  "DB_PASSWORD", "value": "fixture-pw-0101"}]`, or cut-off JSON);
- an `Authorization` header other than `Bearer` or `Basic`
  (`Authorization: Token fixture-tok-0101`, a raw key, `Digest`,
  `Proxy-Authorization`), and `Cookie` and `Set-Cookie` headers;
- the separators `=>` and ` := ` (`password => 'fixture-pw-0101'`), and a
  quoted name with an unquoted value (`"DB_PASS": fixture-0101`);
- a value on the next line after a longer name (`DB_PASSWORD:` then a line
  break), a Python repr's quoted names (`{'FERNET_KEY': '...'}`), YAML
  block scalars, and a YAML environment entry written as text;
- a name, flag or scheme right after `]` (`[x]DB_PASS=...`,
  `]postgres://...`), a scheme right after a digit (`1postgres://...`), a
  scheme after a word holding a character no scheme holds
  (`TESTS_PASSpostgres://...`), and `user:password@host` with no scheme.

**Values kept whole or in part:**
- a URL password holding `,`, `;`, `/`, `<`, `>`, a quote, a backslash,
  `[`, `…`, whitespace or a control character, or with a quote in its user
  part; one holding `@` is masked only up to its first `@` when that part
  has 8 or more characters (`postgres://app:fixture-pw@0101@db/app` becomes
  `postgres://app:[redacted secret]@0101@db/app`);
- after a newer name or a flag, a double-quoted value that starts, spaces
  aside, with `:`, `,`, `]` or `}` (`DB_PASS="}fixture-0101"`; the same
  value after `DB_PASSWORD` is masked);
- after a newer name or a flag, a quoted value holding the other quote, a
  backslash, `[`, `…` or a control character: its first run of 8 or more
  characters is masked when that run ends at whitespace (a space, a tab, a
  line break, `\x1c` to `\x1f`), a comma or a semicolon, and the rest is
  shown
  (`DB_PASS="fixturehorse battery it's"` becomes
  `DB_PASS="[redacted secret] battery it's"`); when its first word is
  shorter, or a backslash, `[`, `…` or another control character follows
  it, the whole value is shown (`DB_PASS="fixturehorse[battery]"`);
- after a newer name or a flag, an unquoted value holding a backslash,
  `[`, `…` or a control character that is not whitespace
  (`DB_PASS=fixture[horse01`);
- a newer name's quoted field in text whose value holds a raw control
  character (a tab included), DEL or a bad escape.

**Names and keys:** the names in the Shown columns above; every dict's
`name` string, which is masked only by the shapes and the older names'
rules, so `{"name": "Run psql postgresql://app:fixture-pw-0101@db/app"}`
keeps the password; a dict key that holds a secret itself
(`{"DB_PASS=fixture-pw-0101": "x"}`); and a newer name written with an
escape in a quoted field in text (`"DB_PASS": "..."`; an older name
with an escape is read).

### Where masking happens, and how many times
- **When a call is recorded,** its result (or the error of a call that
  raised) is masked once. That masked result is what the `tool_call_end`
  row stores, what the live event on the session page carries, what the
  session's state holds for a planned call and what the model's prompts
  show. A result over 64 KiB of JSON (65,536 bytes) is replaced by "Tool
  result omitted because it exceeds 65536 bytes.", one that cannot be
  encoded by "Tool result omitted because it could not be safely
  encoded.". The size is measured again after masking. A mask is 17
  characters, so masking a shorter value adds bytes, and JSON text inside
  a result that has a mask in it is written back with its spacing and
  escapes changed, which can add bytes. So a result just under the limit
  can be left out; its receipt then gives the size before masking.
- **On read,** Activity, the session page when it loads its history, and
  the audit CSV export mask a stored `tool_call_end` or workflow step
  result again. Activity shows results to admins and operators only. The
  incident page's timeline returns the stored result as it is, without
  masking it again.
- **A Skill workflow step's** output and error are masked a second time,
  and its inputs for the first time, before they enter the session's
  state: its tool calls, its workflow result and the saved progress. The
  model writes its verification and summary from them; the postmortem
  draft does not use them.
- **Once only:** a planned tool call's result, the live event's result and
  the chat approval line (the tool name and the facts it shows).

A second masking can mask more than the first: text the first masking made
into valid JSON is then read field by field. In rare shapes of malformed
JSON text, what a second masking adds can also differ from what it added
before the newer forms were masked, and leave shown a value that the first
masking showed too. Nothing a first masking hides is ever shown by a second:
the hidden text is no longer there.

### What is not masked
- **Prompts:** the incident description, the operator's chat messages, the
  planned parameters and the co-pilot's prompt.
- **Audit rows and live events:** the parameters in `tool_call_start`,
  `tool_call_blocked`, workflow step entries and rollback entries, the
  same parameters in the live events, the inputs of a workflow step's
  audit row, a workflow step's template error, and the action stored on an
  approval request (which the Approvals page shows).
- **Errors:** the summary "Workflow failed: {error}" of a failed run and the
  live error event that carries the same text; a failed rollback's
  exception text, stored in `tool_call_blocked` as "rollback failed:
  {error}" and returned in the rollback report.
- **The model's own summary,** stored as written.

### The log file
The log file the server keeps (`OPSMENDER_LOG_FILE`, or `off` for none; by
default `opsmender.log` beside the audit log, `opsmender-{role}.log` on a
distributed install) is masked with its own rules first: the token shapes
and quoted secret fields above; SQL parameters (`[parameters: masked]`);
the user and password of a URL and everything after a URL's host; intake
path tokens past their first eight characters (cut with `…`); `token` and
`access_token` query values (`[redacted]`); every `Authorization` and
`Cookie` header value; any value after a name ending like a secret's (any
length, so `OLDPWD=` too); bearer tokens that contain a digit; and Slack
`xapp-` tokens. Then the same last step tool text gets masks a flag's
value, a value of 8 or more characters after a newer name, and a newer
name's quoted JSON field (a URL is already cut to its host by then). The
log never reads environment entries. `opsmender doctor` masks each log
line again when it shows it. The console output is not masked, except that
the access log masks intake path tokens and `token` and `access_token`
query values.

*In the code:* `backend/agent/hygiene.py` (`redact_value`, `redact_secrets`,
`_redact_text_fields`, `_secret_key`, `_normalized_key`, `_BARE_NAME`,
`_SECRET_PATTERNS`, `_mask_more`, `_MORE_PATTERNS`, `_MORE_VALUE`,
`_MORE_FIELD`, `_more_secret_key`, `_new_name_value`, `untrusted`),
`backend/audit/tool_results.py` (`protect_tool_result`),
`backend/audit/executor.py` (`audited_tool_call`),
`backend/api/routes/audit.py` (`_visible_result`),
`backend/api/routes/incidents.py` (`get_incident_timeline`),
`backend/agent/nodes.py` (`_build_workflow_plan`),
`backend/agent/workflow_executor.py` (`WorkflowExecutor._log_step`),
`backend/api/session_runner.py` (`LiveAuditLogger`,
`_run_session_workflow_inner`), `backend/workflow/rollback.py`
(`_log_attempt_blocked`, `replay_compensating_inverses`),
`backend/logging_config.py` (`redact_log_text`, `_MaskingFormatter`,
`AccessSecretFilter`), `backend/bots/dispatcher.py` (`_chat_text`),
`cli/opsmender.py` (`_say`)

## Audit log entries a session writes

All of these appear on the Activity page except those of CLI runs, which go
to the JSONL file at `OPSMENDER_AUDIT_LOG`.

| Entry type | Written when | What it holds |
|---|---|---|
| `session_start` | A run begins, after its tools are set up | Session, tier |
| `tool_call_start` | Before each call the executor is given, ahead of its own tier check (so also for a call it then refuses and a call held back after a Stop), and before each rollback attempt | Tool, parameters as sent (for an approved action, those the request holds), unmasked; `_rollback_of` for a rollback attempt |
| `tool_call_end` | After each call | Masked result or omission receipt (masked again when Activity, the session page or the CSV export reads it; returned as stored on the incident timeline), duration; `not_sent: true` for a call held back after a Stop |
| `tool_call_blocked` | The gate refuses a planned action; the executor's own check refuses a call; a rollback skips or fails | Tool, parameters, `block_reason`, the class as the result |
| `workflow.step.completed`, `workflow.step.blocked`, `workflow.step.failed` | Each Skill workflow step | Step id, description, inputs (unmasked), output or error (a call's output or error masked as the call was recorded, a template error unmasked; both masked again on read), block reason |
| `session_end` | A run ends normally (not on an error, not when a Stop, an Override, a takeover, a resolve that stops sessions or an incident deletion cancelled it in its own process, not when its process stopped under it) | Session, tier |
| `approval_decision` | An approval, rejection or redirect from the web or chat (not the CLI) | `tool_name` `approval.decide`, actor, request id, route, status before and after |
| `tier_override` | An Override | Actor, route, tier before and after |
| `session_takeover` | A start on an incident whose session is in progress | Actor |
| `session_force_start` | A start with `force` past a model's cap (not the Session Orchestration Force-start button) | Actor, incident, model, occupancy, cap, `from_queue` |
| `action_link` | A signed action link is confirmed or refused | Action, incident, channel, user, result or refusal code (recorded at tier 0) |

Not audited: Stop, queue cancel, purge, reorder and the Force-start button,
approval extension and expiry, a release (see Restarts), a model switch, who
asked for a rollback, CLI approval answers, and memory writes. Chat commands
and card presses are recorded in the bot action audit instead.

*In the code:* `backend/api/session_runner.py` (`LiveAuditLogger`),
`backend/audit/logger.py` (`AuditEntryType`), `backend/audit/executor.py`,
`backend/approvals/decisions.py` (`decide`), `backend/api/routes/sessions.py`,
`backend/services/session_orchestration.py` (`admit_session`),
`backend/api/routes/action_links.py`
