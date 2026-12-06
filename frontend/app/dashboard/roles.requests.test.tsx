import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { serveAs, type Role, type RoleServer } from "@/test/roleServer";

// Each page a role can open, signed in as that role, on the real API client.
// The stand-in server answers from the table of who may call each route
// (test/route-roles.json, held to the server by
// tests/test_frontend_route_roles.py), so a page that asks for data its
// user's role cannot read fails here (M1-194).
const state = vi.hoisted(() => ({
  role: "viewer",
  path: "/dashboard",
  search: "",
}));
const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("@/context/auth", () => ({
  useAuth: () => ({
    user: {
      id: "u-me",
      username: "me",
      email: "me@example.test",
      role: state.role,
      phone: null,
    },
    loading: false,
  }),
}));
vi.mock("@/context/liveEvents", () => ({
  useLiveEvents: () => undefined,
  usePendingApprovalsCount: () => 0,
}));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));
vi.mock("next/navigation", () => ({
  usePathname: () => state.path,
  useSearchParams: () => new URLSearchParams(state.search),
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    prefetch: vi.fn(),
    back: vi.fn(),
  }),
}));

import { RouteRoleGuard } from "@/components/RouteRoleGuard";
import DashboardIndex from "@/app/dashboard/page";
import OnCallSchedulePage from "@/app/dashboard/on-call-schedule/page";
import ActivityPage from "@/app/dashboard/activity/page";
import IncidentsPage from "@/app/dashboard/incidents/page";
import IncidentDetailPage from "@/app/dashboard/incidents/detail/page";
import SessionDetailPage from "@/app/dashboard/sessions/detail/page";
import PagingServicesPage from "@/app/dashboard/paging/services/page";
import PagingEscalationChainsPage from "@/app/dashboard/paging/escalation-chains/page";
import PagingRostersPage from "@/app/dashboard/paging/rosters/page";
import PagingTeamsPage from "@/app/dashboard/paging/teams/page";
import PagingMaintenanceWindowsPage from "@/app/dashboard/paging/maintenance-windows/page";
import PagingNotificationsPage from "@/app/dashboard/paging/notifications/page";
import { NotificationChannelsPage } from "@/components/NotificationChannelsPage";

const created = "2026-11-01T00:00:00Z";
const today = new Date().toISOString().slice(0, 10);

const TEAM = { id: "t-1", name: "Platform", slug: "platform", description: null, created_at: created };
const ROSTER = {
  id: "r-1",
  team_id: "t-1",
  name: "Platform primary",
  time_zone: "UTC",
  rotation_type: "weekly",
  is_active: true,
  created_at: created,
};
const SERVICE = {
  id: "s-1",
  team_id: "t-1",
  name: "Checkout API",
  slug: "checkout-api",
  description: null,
  priority: "P1",
  alert_grouping: "inherit",
  mcp_server_ids: [],
  model_config_ids: [],
  allowed_integration_connector_ids: [],
  integration_action_overrides: {},
  intake_url: null,
  intake_url_hint: "/ingest/s-1/****",
  external_refs: null,
  is_active: true,
  created_at: created,
};
const CHAIN = {
  id: "c-1",
  team_id: "t-1",
  name: "Platform chain",
  description: null,
  is_active: true,
  created_at: created,
};
const ONCALL = {
  id: "u-oncall",
  username: "olive",
  email: "olive@example.test",
  first_name: "Olive",
  last_name: "Oncall",
  role: "operator",
  is_active: true,
  auth_source: "local",
  created_at: created,
};
const STEP = {
  id: "st-1",
  chain_id: "c-1",
  step_index: 0,
  target_type: "user",
  target_id: ONCALL.id,
  timeout_seconds: 300,
  notify_channels: null,
};
const INCIDENT = {
  id: "i-1",
  title: "Checkout latency",
  description: "p99 above target",
  status: "open",
  severity: "high",
  service_id: "s-1",
  service_name: "Checkout API",
  team_id: "t-1",
  team_name: "Platform",
  external_id: null,
  external_source: null,
  correlated_count: 0,
  flapping: false,
  created_at: created,
  updated_at: created,
  responder_user_id: ONCALL.id,
  responder_display_name: "Olive Oncall",
  responder_state: "assigned",
};
const SESSION = {
  id: "x-1",
  incident_id: null,
  workflow_profile_id: null,
  model_config_id: null,
  allowed_model_config_ids: [],
  tier: 1,
  model_provider: null,
  model_id: null,
  status: "completed",
  summary: null,
  queued_at: null,
  queue_expires_at: null,
  queue_reason: null,
  force_started: false,
  capacity_warning: null,
  started_at: created,
  ended_at: created,
  tier0_max_session_seconds: null,
};
const LEVEL = {
  level: 1,
  target_type: "user",
  target_id: ONCALL.id,
  target_name: "Olive Oncall",
  resolved_user_id: ONCALL.id,
  resolved_user_name: "Olive Oncall",
  resolved_user_email: ONCALL.email,
  status: "covered",
  warnings: [],
};

function list(items: unknown[]) {
  return { items, total: items.length };
}

const BODIES = {
  "/teams": list([TEAM]),
  "/rosters": list([ROSTER]),
  "/services": list([SERVICE]),
  "/escalation-chains": list([CHAIN]),
  "/escalation-chains/{chain_id}/steps": list([STEP]),
  "/services/{service_id}/escalation-chains": list([
    { id: "l-1", service_id: SERVICE.id, chain_id: CHAIN.id, applies_when: null },
  ]),
  "/escalation-chains/{chain_id}/calendar": {
    chain_id: CHAIN.id,
    chain_name: CHAIN.name,
    team_id: TEAM.id,
    team_name: TEAM.name,
    start: today,
    end: today,
    range: "today",
    days: [{ date: today, levels: [LEVEL] }],
  },
  "/teams/{team_id}/on-call-calendar": (url: URL) => ({
    team_id: TEAM.id,
    team_name: TEAM.name,
    start: url.searchParams.get("start") ?? today,
    end: today,
    days: [
      {
        date: today,
        chains: [{ chain_id: CHAIN.id, chain_name: CHAIN.name, levels: [LEVEL] }],
        maintenance: [],
        suppressed: false,
      },
    ],
  }),
  "/rosters/{roster_id}/on-call": { roster_id: ROSTER.id, at: created, user_id: ONCALL.id },
  "/auth/users": list([ONCALL]),
  "/config": { public_base_url: "https://opsmender.example.test" },
  "/incidents": list([INCIDENT]),
  "/incidents/{incident_id}": INCIDENT,
  "/incidents/{incident_id}/paging": null,
  "/incidents/{incident_id}/chain": null,
  "/sessions/{session_id}": SESSION,
  "/users/me/notification-preferences": {
    user_id: "u-me",
    org_id: "o-1",
    channels: {},
    routing: {},
    quiet_hours: null,
    updated_at: created,
  },
  "/api/v1/paging/channel-availability": { sms: false, voice: false },
};

class QuietSocket {
  onmessage: unknown = null;
  onclose: unknown = null;
  onopen: unknown = null;
  onerror: unknown = null;
  readyState = 0;
  close() {}
  send() {}
}

let server: RoleServer;

function signIn(role: Role, path: string, search = "") {
  state.role = role;
  state.path = path;
  state.search = search;
  server = serveAs(role, BODIES);
}

/** Render a page inside the dashboard's route guard, as the layout does. */
function open(page: ReactElement) {
  return render(<RouteRoleGuard>{page}</RouteRoleGuard>);
}

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Wait until no new request has arrived for 200 ms.
async function settle() {
  for (let seen = -1, tries = 0; tries < 25; tries += 1) {
    await pause(200);
    if (server.calls.length === seen) return;
    seen = server.calls.length;
  }
  throw new Error(`requests kept arriving: ${server.calls.join(", ")}`);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("WebSocket", QuietSocket);
  // Node 26 defines a global localStorage of its own that the page's
  // window.localStorage does not replace; give the client an empty store.
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// Each Paging tab, with routes an operator's visit reads, to show the tab
// loaded its data.
const PAGING_PAGES: [string, () => ReactElement, string[]][] = [
  [
    "/dashboard/paging/services",
    () => <PagingServicesPage />,
    ["/config", "/auth/users", "/escalation-chains/{chain_id}/calendar"],
  ],
  [
    "/dashboard/paging/escalation-chains",
    () => <PagingEscalationChainsPage />,
    ["/auth/users", "/escalation-chains"],
  ],
  ["/dashboard/paging/rosters", () => <PagingRostersPage />, ["/rosters"]],
  ["/dashboard/paging/teams", () => <PagingTeamsPage />, ["/teams"]],
  [
    "/dashboard/paging/maintenance-windows",
    () => <PagingMaintenanceWindowsPage />,
    ["/maintenance-windows"],
  ],
  [
    "/dashboard/paging/notifications",
    () => <PagingNotificationsPage />,
    ["/users/me/notification-preferences", "/bot-connectors/routing-channels"],
  ],
];

describe("a viewer's pages ask only for what a viewer may read (M1-194)", () => {
  it.each(PAGING_PAGES)(
    "%s shows Access denied and asks for nothing",
    async (path, page) => {
      signIn("viewer", path);
      open(page());
      expect(screen.getByText("Access denied")).toBeTruthy();
      await settle();
      expect(server.calls).toEqual([]);
    },
  );

  it("an AI session's page shows Access denied and asks for nothing", async () => {
    signIn("viewer", "/dashboard/sessions/detail", "id=x-1");
    open(<SessionDetailPage />);
    expect(screen.getByText("Access denied")).toBeTruthy();
    await settle();
    expect(server.calls).toEqual([]);
    expect(screen.queryByText("Session not found.")).toBeNull();
  });

  it("the On-call schedule renders with the on-call name and no refused request", async () => {
    signIn("viewer", "/dashboard/on-call-schedule");
    open(<OnCallSchedulePage />);
    expect((await screen.findAllByText(/Olive Oncall/)).length).toBeGreaterThan(0);
    await settle();
    expect(server.calls).toContain("/teams/{team_id}/on-call-calendar");
    expect(server.refused).toEqual([]);
    expect(server.unknown).toEqual([]);
    expect(toast.error).not.toHaveBeenCalled();
  });

  // The Dashboard's On-call coverage shows a viewer the start of the on-call
  // person's id, since the user list answers 403 to a viewer.
  it.each([
    ["/dashboard", () => <DashboardIndex />, "u-oncall…"],
    ["/dashboard/activity", () => <ActivityPage />, "Activity"],
    ["/dashboard/incidents", () => <IncidentsPage />, "Checkout latency"],
    ["/dashboard/incidents/detail", () => <IncidentDetailPage />, "Checkout latency"],
  ] as const)("%s makes no refused request", async (path, page, shown) => {
    signIn("viewer", path, "id=i-1");
    open(page());
    expect((await screen.findAllByText(shown)).length).toBeGreaterThan(0);
    await settle();
    expect(server.refused).toEqual([]);
    expect(server.unknown).toEqual([]);
  });
});

describe("an operator's pages ask only for what an operator may read (M1-194)", () => {
  it.each(PAGING_PAGES)(
    "%s makes no refused request",
    async (path, page, reads) => {
      signIn("operator", path);
      open(page());
      expect((await screen.findAllByText("Paging")).length).toBeGreaterThan(0);
      await settle();
      expect(server.calls).toEqual(expect.arrayContaining(reads));
      expect(server.refused).toEqual([]);
      expect(server.unknown).toEqual([]);
    },
  );

  it.each([
    ["/dashboard", () => <DashboardIndex />, "olive"],
    ["/dashboard/on-call-schedule", () => <OnCallSchedulePage />, /Olive Oncall/],
    ["/dashboard/incidents/detail", () => <IncidentDetailPage />, "Checkout latency"],
  ] as const)("%s makes no refused request", async (path, page, shown) => {
    signIn("operator", path, "id=i-1");
    open(page());
    expect((await screen.findAllByText(shown)).length).toBeGreaterThan(0);
    await settle();
    expect(server.refused).toEqual([]);
    expect(server.unknown).toEqual([]);
  });

  it("an AI session's page opens and reads the session", async () => {
    signIn("operator", "/dashboard/sessions/detail", "id=x-1");
    open(<SessionDetailPage />);
    await waitFor(() => expect(server.calls).toContain("/sessions/{session_id}"));
    await settle();
    expect(screen.queryByText("Access denied")).toBeNull();
    expect(server.refused).toEqual([]);
  });
});

describe("the admin's Notification Channels view (M1-194)", () => {
  it("says when its list could not be loaded, and retries", async () => {
    signIn("admin", "/dashboard/paging/notifications");
    server.fail("/bot-connectors", 503);
    render(<NotificationChannelsPage embedded />);

    expect(
      await screen.findByText(/Notification channels could not be loaded/),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: /new channel/i })).toBeNull();

    server.fail("/bot-connectors", null);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: /new channel/i })).toBeTruthy();
    expect(screen.queryByText(/could not be loaded/)).toBeNull();
  });
});
