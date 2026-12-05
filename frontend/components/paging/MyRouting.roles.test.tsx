import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// My routing and the Channels sub-tab as an operator, a viewer and an admin
// (M1-189). The mocked API answers as the server does: GET /bot-connectors
// and the platform schemas answer 403 to anyone but an admin, and GET
// /bot-connectors/routing-channels gives every member each chat channel's id,
// name, platform and whether it is enabled.
const auth = vi.hoisted(() => ({
  user: { id: "u-me", role: "operator", phone: null } as {
    id: string;
    role: string;
    phone: string | null;
  },
}));
const refused = vi.hoisted(() => ({ calls: [] as string[] }));

const CHANNELS = [
  { id: "c-slack", name: "Slack NOC", platform: "slack", is_enabled: true },
  { id: "c-off", name: "Old Discord", platform: "discord", is_enabled: false },
];

const api = vi.hoisted(() => {
  const adminOnly = (name: string, value: unknown) =>
    vi.fn(async () => {
      if (auth.user.role !== "admin") {
        refused.calls.push(name);
        throw Object.assign(new Error("Insufficient permissions"), { status: 403 });
      }
      return value;
    });
  return {
    adminOnly,
    getMyNotificationPreferences: vi.fn(),
    getChannelAvailability: vi.fn(),
    listRoutingChannels: vi.fn(),
    listBotConnectors: vi.fn(),
    listBotPlatformSchemas: vi.fn(),
    updateMyNotificationPreferences: vi.fn(),
    testMyNotificationPreferences: vi.fn(),
  };
});
vi.mock("@/lib/api", () => ({
  getMyNotificationPreferences: () => api.getMyNotificationPreferences(),
  getChannelAvailability: () => api.getChannelAvailability(),
  listRoutingChannels: () => api.listRoutingChannels(),
  listBotConnectors: () => api.listBotConnectors(),
  listBotPlatformSchemas: () => api.listBotPlatformSchemas(),
  updateMyNotificationPreferences: (body: unknown) =>
    api.updateMyNotificationPreferences(body),
  testMyNotificationPreferences: () => api.testMyNotificationPreferences(),
}));
vi.mock("@/components/RosterCalendarModal", () => ({
  RosterCalendarModal: () => null,
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("@/context/auth", () => ({ useAuth: () => ({ user: auth.user }) }));

import { NotificationPreferencesPanel } from "@/components/paging/PagingShell";
import { NotificationChannelsPage } from "@/components/NotificationChannelsPage";

const pref = {
  user_id: "u-me",
  org_id: "o-1",
  channels: {},
  routing: {},
  quiet_hours: null,
  updated_at: "2026-12-05T00:00:00Z",
};

function signIn(role: string) {
  auth.user = { id: "u-me", role, phone: null };
}

beforeEach(() => {
  vi.clearAllMocks();
  refused.calls = [];
  api.getMyNotificationPreferences.mockResolvedValue(pref);
  api.getChannelAvailability.mockResolvedValue({ sms: false, voice: false });
  api.listRoutingChannels.mockResolvedValue({
    items: CHANNELS,
    total: CHANNELS.length,
  });
  api.listBotConnectors.mockImplementation(
    api.adminOnly("GET /bot-connectors", { items: [], total: 0 }),
  );
  api.listBotPlatformSchemas.mockImplementation(
    api.adminOnly("GET /bot-connectors/platforms", { items: [], total: 0 }),
  );
  api.updateMyNotificationPreferences.mockImplementation(async (body) => ({
    ...pref,
    ...(body as object),
  }));
  api.testMyNotificationPreferences.mockResolvedValue({ results: [], tested: 0 });
});

describe("My routing for a member who is not an admin (M1-189)", () => {
  it.each(["operator", "viewer"])(
    "offers an enabled chat channel by name to a %s and saves it as a stage",
    async (role) => {
      signIn(role);
      render(<NotificationPreferencesPanel />);
      const addButtons = await screen.findAllByRole("button", {
        name: /add stage/i,
      });
      expect(screen.queryByText(/No notification channels are configured yet/i)).toBeNull();

      fireEvent.click(addButtons[1]); // P1
      const select = (await screen.findByLabelText(
        "P1 stage 1 channel",
      )) as HTMLSelectElement;
      const offered = within(select)
        .getAllByRole("option")
        .map((option) => option.textContent);
      expect(offered).toContain("Slack NOC");
      expect(offered).not.toContain("Old Discord");
      expect(select.value).toBe("c-slack");

      fireEvent.click(screen.getByRole("button", { name: /save routing/i }));
      await waitFor(() =>
        expect(api.updateMyNotificationPreferences).toHaveBeenCalled(),
      );
      const body = api.updateMyNotificationPreferences.mock.calls[0][0];
      expect(body.routing.P1).toEqual([
        { channel_id: "c-slack", delay_seconds: 180 },
      ]);
      expect(refused.calls).toEqual([]);
      expect(toast.error).not.toHaveBeenCalled();
    },
  );

  it("shows a failed channel list as a failure, not as no channels", async () => {
    signIn("operator");
    api.listRoutingChannels.mockRejectedValue(
      Object.assign(new Error("Service unavailable"), { status: 503 }),
    );
    render(<NotificationPreferencesPanel />);
    expect(
      await screen.findByText(/Your routing could not be loaded/i),
    ).toBeTruthy();
    expect(screen.queryByText(/No notification channels are configured yet/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /save routing/i })).toBeNull();
    expect(toast.error).toHaveBeenCalledWith("Service unavailable");
  });
});

describe("Notification Channels sub-tab (M1-189)", () => {
  it.each(["operator", "viewer"])(
    "lists each channel's name and state to a %s with no admin-only request",
    async (role) => {
      signIn(role);
      render(<NotificationChannelsPage embedded />);
      expect(await screen.findByText("Slack NOC")).toBeTruthy();
      expect(screen.getByText("Old Discord")).toBeTruthy();
      expect(screen.getByText("Enabled")).toBeTruthy();
      expect(screen.getByText("Disabled")).toBeTruthy();
      expect(
        screen.getByText(/Admin role required to manage notification channels/),
      ).toBeTruthy();
      expect(
        screen.getByText(
          "Workspace-level channels you can route your pages to in My Routing.",
        ),
      ).toBeTruthy();
      // The Notifications tab holds the one heading; the view adds none.
      expect(screen.queryByRole("heading")).toBeNull();
      expect(api.listBotConnectors).not.toHaveBeenCalled();
      expect(api.listBotPlatformSchemas).not.toHaveBeenCalled();
      expect(refused.calls).toEqual([]);
    },
  );

  it("keeps the admin's management view on the admin list", async () => {
    signIn("admin");
    render(<NotificationChannelsPage embedded />);
    await waitFor(() => expect(api.listBotConnectors).toHaveBeenCalled());
    expect(api.listRoutingChannels).not.toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: /new channel/i })).toBeTruthy();
    expect(
      screen.queryByRole("heading", { name: /notification channels/i }),
    ).toBeNull();
  });
});
