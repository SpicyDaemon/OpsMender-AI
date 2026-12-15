# Product behavior reference

This reference says what OpsMender does at each action and event, and
what result to expect: who may do it, the steps in the order the product
performs them, what you should see afterwards, and every case in which it
is refused, with the exact response. Where a flow branches, a flow chart
shows the branches.

The task guides in this wiki explain how to set things up and how to work
an incident. This reference answers a different question: "what exactly
happens when I do this?" It is written from the code, not from the
guides, and it describes the product as it is, including the places where
two ways of doing the same thing behave differently.

## How to read it

Every flow has the same shape:

- **Who can do it:** the roles and conditions.
- **What happens:** the steps, in order.
- **What you should see:** the status, the timeline entry, the
  notifications and the Activity entry that result.
- **When it is refused or does nothing:** each condition, with its status
  code and message.
- **In the code:** the files and functions the flow lives in, for anyone
  who wants to check a sentence or change the behavior.

Status codes and messages are those of the REST API. The web app shows
the same messages unless a flow says otherwise.

## The three parts

| Part | What it covers |
|---|---|
| [Alerts, incidents and paging](product-behavior-incidents.md) | How an alert becomes an incident, every action on an incident (Acknowledge, Take, Release, Snooze, Escalate, Resolve, Reopen and the rest) from the web, the API, chat, signed links and the phone, Escalation Chains, notifications and SLA timers. |
| [AI sessions, approvals and what the AI may do](product-behavior-ai-sessions.md) | The AI Autonomy Tiers and the tier gate, when a session starts, the capacity queue, what a run does, approvals, Override, Stop, rollback, session chat, restarts, memory, secret masking and the audit entries a session writes. |
| [Signing in, people and administration](product-behavior-administration.md) | First start, password sign-in and MFA, OIDC and SAML, roles and what each may do, invites, API tokens, teams, services, Rosters, model configurations, MCP servers and Skills, integrations, Notification Channels, Maintenance Windows, reports, Activity, reliability checks, postmortems and settings. |

## From alert to resolution, in one chart

The chart below is the usual path of one incident, without the
exceptions. Each box is a flow described in full, with its exceptions, in
the parts above.

```mermaid
flowchart TD
    A["Alert arrives"] --> B{"An open incident has<br/>the same fingerprint?"}
    B -->|"yes"| C["Recorded on that incident,<br/>nobody is paged"]
    B -->|"no"| D["New incident,<br/>priority and Response Mode set"]
    D --> E{"Response Mode is page<br/>and a chain matches?"}
    E -->|"yes"| F["Escalation Chain pages level 1,<br/>then the next level when time is up"]
    E -->|"no"| G["Nobody is paged,<br/>the incident is on the list"]
    D --> H{"Tier 0?"}
    H -->|"yes"| I["AI session starts by itself"]
    H -->|"no"| J["No AI session yet"]
    F --> K["Someone acknowledges,<br/>becomes owner, chain held"]
    G --> K
    K --> L["Owner starts the AI session<br/>at Tier 1 or Tier 2"]
    J --> L
    I --> M{"Tier gate, for each<br/>planned tool call"}
    L --> M
    M -->|"allowed"| N["Call runs and is audited"]
    M -->|"needs approval"| O["A person approves,<br/>rejects or redirects"]
    M -->|"blocked"| P["Call is not sent,<br/>recorded as blocked"]
    N --> Q["Session ends with a summary"]
    O --> Q
    P --> Q
    Q --> R["A person resolves the incident,<br/>or a clearing alert does"]
```

Where to find each step:

- The alert, de-duplication and the new incident:
  [How an incident is created](product-behavior-incidents.md#how-an-incident-is-created).
- Paging and its timing:
  [Paging and escalation](product-behavior-incidents.md#paging-and-escalation).
- Acknowledge and every other action on an incident:
  [Acting on an incident](product-behavior-incidents.md#acting-on-an-incident).
- When a session starts and at which tier:
  [Starting a session](product-behavior-ai-sessions.md#starting-a-session).
- What a tool call may do at each tier:
  [AI Autonomy Tiers and what a tool call may do](product-behavior-ai-sessions.md#ai-autonomy-tiers-and-what-a-tool-call-may-do).
- Approvals: [Approvals](product-behavior-ai-sessions.md#approvals).
- Who may do what:
  [People](product-behavior-administration.md#people).

## Contents

### Alerts, incidents and paging

* [Alerts, incidents and paging: the words this part uses](product-behavior-incidents.md#alerts-incidents-and-paging-the-words-this-part-uses) (1 flows)
* [How an incident is created](product-behavior-incidents.md#how-an-incident-is-created) (6 flows)
* [Acting on an incident](product-behavior-incidents.md#acting-on-an-incident) (20 flows)
* [The same actions from other surfaces](product-behavior-incidents.md#the-same-actions-from-other-surfaces) (7 flows)
* [Paging and escalation](product-behavior-incidents.md#paging-and-escalation) (7 flows)
* [Notifications](product-behavior-incidents.md#notifications) (3 flows)
* [SLA timers and the SLA poller](product-behavior-incidents.md#sla-timers-and-the-sla-poller)

### AI sessions, approvals and what the AI may do

* [AI sessions at a glance](product-behavior-ai-sessions.md#ai-sessions-at-a-glance)
* [AI Autonomy Tiers and what a tool call may do](product-behavior-ai-sessions.md#ai-autonomy-tiers-and-what-a-tool-call-may-do) (2 flows)
* [Starting a session](product-behavior-ai-sessions.md#starting-a-session) (5 flows)
* [The capacity queue](product-behavior-ai-sessions.md#the-capacity-queue) (3 flows)
* [What a running session does](product-behavior-ai-sessions.md#what-a-running-session-does) (5 flows)
* [Approvals](product-behavior-ai-sessions.md#approvals) (9 flows)
* [Override, Stop and cancel](product-behavior-ai-sessions.md#override-stop-and-cancel) (3 flows)
* [Rollback](product-behavior-ai-sessions.md#rollback) (2 flows)
* [Session chat](product-behavior-ai-sessions.md#session-chat) (2 flows)
* [Restarts](product-behavior-ai-sessions.md#restarts) (1 flows)
* [Memory and postmortem drafts](product-behavior-ai-sessions.md#memory-and-postmortem-drafts) (3 flows)
* [Secret masking](product-behavior-ai-sessions.md#secret-masking) (5 flows)
* [Audit log entries a session writes](product-behavior-ai-sessions.md#audit-log-entries-a-session-writes)

### Signing in, people and administration

* [At a glance: accounts, roles and administration objects](product-behavior-administration.md#at-a-glance-accounts-roles-and-administration-objects)
* [First start](product-behavior-administration.md#first-start) (4 flows)
* [Signing in with a password](product-behavior-administration.md#signing-in-with-a-password) (10 flows)
* [Signing in through OIDC and SAML](product-behavior-administration.md#signing-in-through-oidc-and-saml) (5 flows)
* [People](product-behavior-administration.md#people) (10 flows)
* [API tokens](product-behavior-administration.md#api-tokens) (4 flows)
* [Teams, services and rosters as administration objects](product-behavior-administration.md#teams-services-and-rosters-as-administration-objects) (2 flows)
* [Model configurations](product-behavior-administration.md#model-configurations) (5 flows)
* [MCP servers and skills](product-behavior-administration.md#mcp-servers-and-skills) (7 flows)
* [Integrations and notification channels](product-behavior-administration.md#integrations-and-notification-channels) (4 flows)
* [Maintenance windows as an administration object](product-behavior-administration.md#maintenance-windows-as-an-administration-object) (2 flows)
* [Reports and exports](product-behavior-administration.md#reports-and-exports) (3 flows)
* [Activity (the audit log)](product-behavior-administration.md#activity-the-audit-log) (4 flows)
* [Reliability checks (uptime targets)](product-behavior-administration.md#reliability-checks-uptime-targets) (5 flows)
* [Postmortems](product-behavior-administration.md#postmortems) (2 flows)
* [Settings that change behavior](product-behavior-administration.md#settings-that-change-behavior)
* [License and edition gates](product-behavior-administration.md#license-and-edition-gates)
