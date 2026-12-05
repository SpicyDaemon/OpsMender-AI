import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

// Paging > Services as an operator and as an admin (M1-185). The integration
// lists, the MCP servers and the model configs feed only the admin's create
// and edit form, and GET /integrations and GET /integrations/kinds answer 403
// to anyone but an admin.
const api = vi.hoisted(() => ({
  getConfig: vi.fn(),
  getEscalationChainCalendar: vi.fn(),
  listEscalationChains: vi.fn(),
  listIncidents: vi.fn(),
  listIntegrationConnectors: vi.fn(),
  listIntegrationKinds: vi.fn(),
  listMCPServers: vi.fn(),
  listModelConfigs: vi.fn(),
  listRosters: vi.fn(),
  listServiceEscalationChains: vi.fn(),
  listServices: vi.fn(),
  listTeams: vi.fn(),
  listUsers: vi.fn(),
  resolveOnCall: vi.fn(),
}));
vi.mock("@/lib/api", () => api);
vi.mock("@/lib/api_reliability", () => ({
  listMaintenanceWindows: vi.fn(async () => ({ items: [], total: 0 })),
}));
vi.mock("@/components/NotificationChannelsPage", () => ({
  NotificationChannelsPage: () => null,
}));
vi.mock("@/components/RosterCalendarModal", () => ({
  RosterCalendarModal: () => null,
}));
// One toast object for the whole run, as the real provider gives: the shell's
// loaders depend on it.
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
const auth = vi.hoisted(() => ({
  user: { id: "u-me", role: "operator" } as { id: string; role: string },
}));
vi.mock("@/context/auth", () => ({ useAuth: () => ({ user: auth.user }) }));

import { PagingShell } from "@/components/paging/PagingShell";

const created = "2026-11-01T00:00:00Z";

const TEAM = { id: "t-1", name: "Platform", slug: "platform", description: null, created_at: created };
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
  external_refs: null,
  is_active: true,
  created_at: created,
};
const ROSTER = { id: "r-1", team_id: "t-1", name: "Platform primary", is_active: true, created_at: created };
const ON_CALL = { id: "u-oncall", username: "olive", first_name: "Olive", last_name: "Oncall" };
const CONNECTOR = {
  id: "c-jira",
  org_id: "o-1",
  kind: "jira",
  name: "Prod Jira",
  base_url: null,
  auth_type: "token",
  auth_keys: [],
  has_auth: true,
  config: {},
  is_enabled: true,
  status: "healthy",
  last_checked_at: null,
  last_error: null,
  created_at: created,
  updated_at: created,
};
const JIRA_KIND = {
  kind: "jira",
  label: "Jira",
  capabilities: [
    { action: "test_connection", mutating: false },
    { action: "get_issue", mutating: false },
    { action: "search_issues", mutating: false },
    { action: "create_issue", mutating: true },
  ],
};
const MCP_SERVER = { id: "m-1", name: "Cluster tools MCP" };
const MODEL = { id: "mc-1", name: "Primary model", provider: "anthropic", model_id: "x", is_active: true };

function list<T>(items: T[]) {
  return Promise.resolve({ items, total: items.length });
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listTeams.mockImplementation(() => list([TEAM]));
  api.listServices.mockImplementation(() => list([SERVICE]));
  api.listRosters.mockImplementation(() => list([ROSTER]));
  api.listEscalationChains.mockImplementation(() => list([]));
  api.getConfig.mockResolvedValue({ public_base_url: null });
  api.listIncidents.mockImplementation(() => list([]));
  api.listUsers.mockImplementation(() => list([ON_CALL]));
  api.listServiceEscalationChains.mockImplementation(() => list([]));
  api.resolveOnCall.mockResolvedValue({ user_id: ON_CALL.id });
  api.listIntegrationConnectors.mockImplementation(() => list([CONNECTOR]));
  api.listIntegrationKinds.mockImplementation(() => list([JIRA_KIND]));
  api.listMCPServers.mockImplementation(() => list([MCP_SERVER]));
  api.listModelConfigs.mockImplementation(() => list([MODEL]));
});

// The on-call name shows once the shell's lists have arrived and the panel has
// resolved who is on call for them, the last of its loading.
async function renderSettled(role: string) {
  auth.user = { id: "u-me", role };
  render(<PagingShell initialTab="services" />);
  expect((await screen.findAllByText("Checkout API")).length).toBeGreaterThan(0);
  expect((await screen.findAllByText("Olive Oncall")).length).toBeGreaterThan(0);
  await waitFor(() => expect(api.resolveOnCall).toHaveBeenCalled());
}

describe("Paging > Services for an operator (M1-185)", () => {
  it("never asks for the admin form's lists and still shows the services", async () => {
    await renderSettled("operator");

    expect(api.listIntegrationConnectors).not.toHaveBeenCalled();
    expect(api.listIntegrationKinds).not.toHaveBeenCalled();
    expect(api.listMCPServers).not.toHaveBeenCalled();
    expect(api.listModelConfigs).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /new service/i })).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe("Paging > Services for an admin (M1-185)", () => {
  it("asks for each list once per load", async () => {
    await renderSettled("admin");

    expect(api.listIntegrationConnectors).toHaveBeenCalledTimes(1);
    expect(api.listIntegrationKinds).toHaveBeenCalledTimes(1);
    expect(api.listMCPServers).toHaveBeenCalledTimes(1);
    expect(api.listModelConfigs).toHaveBeenCalledTimes(1);
    expect(api.listIncidents).toHaveBeenCalledTimes(1);
    expect(api.listUsers).toHaveBeenCalledTimes(1);
  });

  it("gives the service form the integrations, their kinds, MCP servers and models", async () => {
    await renderSettled("admin");

    fireEvent.click(screen.getByRole("button", { name: /new service/i }));

    const mcp = screen.getByLabelText("MCP server") as HTMLSelectElement;
    expect(Array.from(mcp.options).map((o) => o.textContent)).toContain(
      "Cluster tools MCP",
    );
    expect(screen.getByRole("checkbox", { name: /Primary model/ })).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox", { name: /Prod Jira/ }));

    // The kind's capabilities, without test_connection: two reads, one action.
    expect(
      screen.getByText(/Agent can read 2 resource types during a session/),
    ).toBeTruthy();
    expect(screen.getByText("create_issue")).toBeTruthy();
  });
});

// Paging > Teams and Rosters (M1-189). The users feed only the admin's member
// pickers, and GET /auth/users answers 403 to a viewer.
describe("Paging > Teams and Rosters ask for users only for an admin (M1-189)", () => {
  it.each([
    ["teams", "Platform"],
    ["rosters", "Platform primary"],
  ] as const)("a viewer's %s tab makes no users request", async (tab, shown) => {
    auth.user = { id: "u-me", role: "viewer" };
    render(<PagingShell initialTab={tab} />);
    expect((await screen.findAllByText(shown)).length).toBeGreaterThan(0);

    expect(api.listUsers).not.toHaveBeenCalled();
  });

  it.each(["teams", "rosters"] as const)(
    "an admin's %s tab still loads the users for its member picker",
    async (tab) => {
      auth.user = { id: "u-me", role: "admin" };
      render(<PagingShell initialTab={tab} />);
      await waitFor(() => expect(api.listUsers).toHaveBeenCalledTimes(1));
    },
  );
});
