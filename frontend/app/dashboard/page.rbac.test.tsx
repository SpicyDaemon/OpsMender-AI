import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const authState = vi.hoisted(() => ({ role: "viewer" }));
const toastSpies = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));
const apiMocks = vi.hoisted(() => ({
  listApprovals: vi.fn(),
  listAudit: vi.fn(),
  listIncidents: vi.fn(),
  listRosters: vi.fn(),
  listServices: vi.fn(),
  listSessions: vi.fn(),
  listTeams: vi.fn(),
  listUsers: vi.fn(),
  resolveOnCall: vi.fn(),
}));

vi.mock("@/context/auth", () => ({
  useAuth: () => ({
    user: { id: "user-1", username: "member", role: authState.role },
  }),
}));
vi.mock("@/context/liveEvents", () => ({ useLiveEvents: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toastSpies }));
vi.mock("@/components/SetupChecklist", () => ({
  SetupChecklist: () => <div>Setup checklist</div>,
}));
vi.mock("@/lib/api", () => apiMocks);

import DashboardIndex from "./page";

const EMPTY = { items: [], total: 0 };

beforeEach(() => {
  vi.clearAllMocks();
  authState.role = "viewer";
  apiMocks.listIncidents.mockResolvedValue(EMPTY);
  apiMocks.listApprovals.mockResolvedValue(EMPTY);
  apiMocks.listAudit.mockResolvedValue(EMPTY);
  apiMocks.listRosters.mockResolvedValue(EMPTY);
  apiMocks.listServices.mockResolvedValue(EMPTY);
  apiMocks.listSessions.mockResolvedValue(EMPTY);
  apiMocks.listTeams.mockResolvedValue(EMPTY);
  apiMocks.listUsers.mockResolvedValue(EMPTY);
  apiMocks.resolveOnCall.mockResolvedValue({ user_id: null });
});

describe("Dashboard role-aware loading", () => {
  it("does not fetch or render operator-only widgets for viewers", async () => {
    render(<DashboardIndex />);

    await waitFor(() => expect(apiMocks.listIncidents).toHaveBeenCalledOnce());
    expect(apiMocks.listSessions).not.toHaveBeenCalled();
    expect(apiMocks.listApprovals).not.toHaveBeenCalled();
    expect(apiMocks.listUsers).not.toHaveBeenCalled();
    expect(toastSpies.error).not.toHaveBeenCalled();
    expect(screen.getByText("Critical, open")).toBeTruthy();
    expect(screen.queryByText("Awaiting approval")).toBeNull();
    expect(screen.queryByText("Active AI sessions")).toBeNull();
    expect(screen.queryByText("Recent failures")).toBeNull();
    expect(screen.queryByText("Setup checklist")).toBeNull();
  });

  it("loads and renders operational widgets for operators", async () => {
    authState.role = "operator";
    render(<DashboardIndex />);

    await waitFor(() => expect(apiMocks.listSessions).toHaveBeenCalledTimes(4));
    expect(apiMocks.listApprovals).toHaveBeenCalledOnce();
    expect(apiMocks.listUsers).toHaveBeenCalledOnce();
    expect(screen.getByText("Awaiting approval")).toBeTruthy();
    expect(screen.getByText("Active AI sessions")).toBeTruthy();
    expect(screen.getByText("Recent failures")).toBeTruthy();
    expect(screen.queryByText("Setup checklist")).toBeNull();
  });

  it("names a pending approval by the tool that runs", async () => {
    // M1-173: the model writes the record and can add "tool" beside tool_name.
    authState.role = "operator";
    const approval = (id: string, action: Record<string, unknown>) => ({
      id,
      session_id: `session-${id}`,
      session_tier: 1,
      action,
      justification: null,
      status: "pending",
      resolution_note: null,
      requested_at: "2026-07-06T12:00:00Z",
      resolved_at: null,
      resolved_by: null,
      expires_at: "2026-07-06T12:10:00Z",
      extension_count: 0,
      extension_notified_at: null,
    });
    apiMocks.listApprovals.mockResolvedValue({
      items: [
        approval("both", { tool_name: "delete_pod", tool: "get_pods" }),
        approval("legacy", { tool: "restart_pod" }),
        approval("blank", { tool_name: " ", tool: "list_nodes" }),
        // The dashboard reads an older record as the Approvals page does.
        approval("named", { name: "legacy_tool" }),
      ],
      total: 4,
    });

    render(<DashboardIndex />);

    expect(await screen.findByText("delete_pod")).toBeTruthy();
    expect(screen.queryByText("get_pods")).toBeNull();
    expect(screen.getByText("restart_pod")).toBeTruthy();
    expect(screen.getByText("legacy_tool")).toBeTruthy();
    expect(screen.queryByText("list_nodes")).toBeNull();
    expect(screen.getByText("Pending approval")).toBeTruthy();
  });

  it("counts every pending approval, not the rows it asked for", async () => {
    // M1-172: the dashboard asks for 50 pending requests; its count is the
    // list's total.
    authState.role = "operator";
    const approval = (n: number) => ({
      id: `approval-${n}`,
      session_id: `session-${n}`,
      session_tier: 1,
      action: { tool_name: "restart_service", tool_parameters: {} },
      justification: null,
      status: "pending",
      resolution_note: null,
      requested_at: "2026-07-06T12:00:00Z",
      resolved_at: null,
      resolved_by: null,
      expires_at: "2026-07-06T12:10:00Z",
      extension_count: 0,
      extension_notified_at: null,
    });
    apiMocks.listApprovals.mockResolvedValue({
      items: Array.from({ length: 50 }, (_, n) => approval(n)),
      total: 60,
      status_counts: { pending: 60 },
    });

    render(<DashboardIndex />);

    await waitFor(() =>
      expect(screen.getByText("Awaiting approval").parentElement?.parentElement?.textContent).toBe(
        "Awaiting approval60",
      ),
    );
    expect(apiMocks.listApprovals).toHaveBeenCalledWith({ status: "pending", limit: 50 });
  });

  // M1-181: with no session active and 132 waiting for approval the card
  // said 25, the rows it had asked for. It adds the two lists' totals.
  it.each([
    [0, 132, "132"],
    [30, 132, "162"],
  ])(
    "counts every active or waiting session past its rows (%i active, %i waiting)",
    async (active, waiting, shown) => {
      authState.role = "operator";
      const session = (id: string, status: string) => ({
        id,
        incident_id: null,
        workflow_profile_id: null,
        model_config_id: null,
        allowed_model_config_ids: [],
        tier: 1,
        model_provider: null,
        model_id: null,
        status,
        summary: `Session ${id}`,
        queued_at: null,
        queue_expires_at: null,
        queue_reason: null,
        force_started: false,
        capacity_warning: null,
        started_at: "2026-07-06T12:00:00Z",
        ended_at: null,
        tier0_max_session_seconds: null,
      });
      const page = (status: string, total: number) => ({
        items: Array.from({ length: Math.min(total, 25) }, (_, n) =>
          session(`${status}-${n}`, status),
        ),
        total,
      });
      apiMocks.listSessions.mockImplementation(async ({ status }) =>
        status === "active"
          ? page("active", active)
          : status === "awaiting_approval"
            ? page("awaiting_approval", waiting)
            : EMPTY,
      );

      render(<DashboardIndex />);

      await waitFor(() =>
        expect(cardText("Active AI sessions")).toBe(`Active AI sessions${shown}`),
      );
      expect(apiMocks.listSessions).toHaveBeenCalledWith({ status: "active", limit: 25 });
      expect(apiMocks.listSessions).toHaveBeenCalledWith({
        status: "awaiting_approval",
        limit: 25,
      });
    },
  );

  // M1-181: "Open incidents" and "Critical, open" counted among the 200 most
  // recently updated incidents. They read the list's grouped counts, which
  // the same request carries.
  const COUNTS = {
    open: { critical: 9, high: 200 },
    in_progress: { critical: 3, low: 38 },
    resolved: { critical: 25, none: 4 },
  };
  const NEWEST = [
    incident("n1", "critical", "open"),
    incident("n2", "high", "in_progress"),
    incident("n3", "critical", "resolved"),
  ];
  const CRITICAL_OPEN = ["c1", "c2", "c3", "c4"].map((id) =>
    incident(id, "critical", "open"),
  );

  it("counts every open and critical open incident past the 200 rows", async () => {
    apiMocks.listIncidents.mockImplementation(async (params) =>
      params?.status
        ? { items: CRITICAL_OPEN, total: 12 }
        : { items: NEWEST, total: 260, status_severity_counts: COUNTS },
    );

    render(<DashboardIndex />);

    await waitFor(() => expect(cardText("Critical, open")).toBe("Critical, open12"));
    // The 200 rows hold one of the four most recently updated, so the card
    // asks for them.
    expect(screen.getByText("Incident c4")).toBeTruthy();
    expect(screen.queryByText("Incident n1")).toBeNull();
    expect(statText("Open incidents")).toBe("Open incidents250");
    // As on main: the critical incidents among the 200 rows, of any status.
    expect(statText("Critical severity")).toBe("Critical severity2");
    expect(apiMocks.listIncidents).toHaveBeenCalledTimes(2);
    expect(apiMocks.listIncidents).toHaveBeenCalledWith({ limit: 200 });
    expect(apiMocks.listIncidents).toHaveBeenCalledWith({
      status: ["open", "in_progress"],
      severity: "critical",
      limit: 4,
    });
  });

  it.each([
    [5, 7, 4],
    [2, 2, 2],
  ])(
    "lists critical open incidents from the 200 rows when they hold enough (%i rows, %i in all)",
    async (rows, count, shown) => {
      const items = Array.from({ length: rows }, (_, n) =>
        incident(`r${n}`, "critical", n % 2 ? "in_progress" : "open"),
      );
      apiMocks.listIncidents.mockResolvedValue({
        items,
        total: count,
        status_severity_counts: { open: { critical: count } },
      });

      render(<DashboardIndex />);

      await waitFor(() =>
        expect(cardText("Critical, open")).toBe(`Critical, open${count}`),
      );
      for (let n = 0; n < rows; n += 1) {
        const row = screen.queryByText(`Incident r${n}`);
        expect(row === null).toBe(n >= shown);
      }
      expect(apiMocks.listIncidents).toHaveBeenCalledOnce();
    },
  );

  it("keeps its count and the dashboard when the request for the four fails", async () => {
    apiMocks.listIncidents.mockImplementation(async (params) => {
      if (params?.status) throw new Error("Incidents unavailable");
      return { items: NEWEST, total: 260, status_severity_counts: COUNTS };
    });

    render(<DashboardIndex />);

    await waitFor(() => expect(cardText("Critical, open")).toBe("Critical, open12"));
    // The one among the 200 rows is listed; the rest of the page loads.
    expect(screen.getByText("Incident n1")).toBeTruthy();
    expect(statText("Open incidents")).toBe("Open incidents250");
    expect(toastSpies.error).not.toHaveBeenCalled();
  });

  it("counts the 200 rows when the answer has no counts", async () => {
    // A page of this release reaching a server of the earlier one during a
    // rolling update: no status_severity_counts in the answer.
    apiMocks.listIncidents.mockResolvedValue({ items: NEWEST, total: 260 });

    render(<DashboardIndex />);

    await waitFor(() => expect(cardText("Critical, open")).toBe("Critical, open1"));
    expect(screen.getByText("Incident n1")).toBeTruthy();
    expect(screen.queryByText("Nothing critical is open.")).toBeNull();
    expect(statText("Open incidents")).toBe("Open incidents2");
    expect(apiMocks.listIncidents).toHaveBeenCalledOnce();
  });

  it("keeps the last counts and names the error when a refresh fails", async () => {
    apiMocks.listIncidents.mockImplementation(async (params) =>
      params?.status
        ? { items: CRITICAL_OPEN, total: 12 }
        : { items: NEWEST, total: 260, status_severity_counts: COUNTS },
    );
    render(<DashboardIndex />);
    await waitFor(() => expect(statText("Open incidents")).toBe("Open incidents250"));
    const refresh = screen.getByRole("button", { name: /Refresh/ });

    apiMocks.listIncidents.mockRejectedValue(new Error("Incidents unavailable"));
    await waitFor(() => expect(refresh.hasAttribute("disabled")).toBe(false));
    fireEvent.click(refresh);
    await waitFor(() =>
      expect(toastSpies.error).toHaveBeenCalledWith("Incidents unavailable"),
    );

    apiMocks.listIncidents.mockRejectedValue("not an Error");
    await waitFor(() => expect(refresh.hasAttribute("disabled")).toBe(false));
    fireEvent.click(refresh);
    await waitFor(() =>
      expect(toastSpies.error).toHaveBeenCalledWith("Failed to load dashboard"),
    );
    expect(statText("Open incidents")).toBe("Open incidents250");
    expect(cardText("Critical, open")).toBe("Critical, open12");
  });

  it.each([
    ["critical", "1", "text-status-critical"],
    ["high", "0", "text-fg-primary"],
  ])("colours Critical severity by its count (a %s incident)", async (severity, shown, colour) => {
    apiMocks.listIncidents.mockResolvedValue({
      items: [incident("n1", severity, "resolved")],
      total: 1,
    });

    render(<DashboardIndex />);

    // Loaded once the activity feed lists the incident.
    expect(await screen.findByText("Incident opened: Incident n1")).toBeTruthy();
    expect(statText("Critical severity")).toBe(`Critical severity${shown}`);
    const value = screen.getByText("Critical severity").nextElementSibling;
    expect(value?.className).toContain(colour);
  });
});

// The label and count line of an Attention Queue card.
function cardText(label: string) {
  return screen.getByText(label).parentElement?.parentElement?.textContent;
}

// The label and value of a counter below the cards.
function statText(label: string) {
  return screen.getByText(label).parentElement?.textContent;
}

function incident(id: string, severity: string, status: string) {
  return {
    id,
    title: `Incident ${id}`,
    description: "",
    status,
    severity,
    service_id: null,
    external_id: null,
    external_source: null,
    correlated_count: 0,
    flapping: false,
    created_at: "2026-07-06T12:00:00Z",
    updated_at: "2026-07-06T12:00:00Z",
  };
}
