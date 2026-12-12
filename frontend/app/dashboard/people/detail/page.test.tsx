import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams("id=u-1"),
}));

vi.mock("@/context/auth", () => ({
  useAuth: () => ({
    user: { id: "u-admin", username: "admin", role: "admin", primary_org_id: "org-1" },
  }),
}));

const toastMocks = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => toastMocks,
}));

const apiMocks = vi.hoisted(() => ({
  getUser: vi.fn(),
  getRosterImpact: vi.fn(),
  getUserDeletePreconditions: vi.fn(),
  mintPasswordReset: vi.fn(),
  resetUserMfa: vi.fn(),
  setTemporaryPassword: vi.fn(),
  softDeleteUser: vi.fn(),
  updateUser: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);

import PersonDetailPage from "@/app/dashboard/people/detail/page";

const ADA = {
  id: "u-1",
  username: "ada",
  email: "ada@example.com",
  auth_source: "local",
  role: "operator",
  is_active: true,
  first_name: "Ada",
  last_name: "Lovelace",
  primary_org_id: "org-1",
  created_at: "2026-01-01T00:00:00Z",
  deleted_at: null,
};

beforeEach(() => {
  apiMocks.getUser.mockResolvedValue(ADA);
});

const IMPACT = {
  items: [
    {
      roster_id: "r1",
      roster_name: "Primary",
      on_current_shift: true,
      current_shift_taken_by: "grace",
    },
  ],
};
const NOTE =
  " They leave this Roster: Primary (grace takes the current shift). The others keep their shifts.";

describe("People detail confirmations (M1-37)", () => {
  beforeEach(() => {
    apiMocks.updateUser.mockReset();
    apiMocks.getRosterImpact.mockReset();
  });

  it("lists the Rosters a demotion to Viewer takes them off", async () => {
    apiMocks.getRosterImpact.mockResolvedValue(IMPACT);
    apiMocks.updateUser.mockResolvedValue({});
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<PersonDetailPage />);

    const select = (await screen.findByLabelText("Global role")) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "viewer" } });
    fireEvent.click(screen.getByRole("button", { name: "Save role" }));

    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(1));
    expect(confirmSpy.mock.calls[0][0]).toContain("leave every Roster");
    expect(String(confirmSpy.mock.calls[0][0]).endsWith(NOTE)).toBe(true);
    expect(apiMocks.updateUser).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("lists them before a deactivation too", async () => {
    apiMocks.getRosterImpact.mockResolvedValue(IMPACT);
    apiMocks.updateUser.mockResolvedValue({});
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<PersonDetailPage />);

    fireEvent.click(await screen.findByRole("button", { name: /deactivate/i }));

    await waitFor(() =>
      expect(apiMocks.updateUser).toHaveBeenCalledWith("u-1", { is_active: false }),
    );
    expect(String(confirmSpy.mock.calls[0][0]).endsWith(NOTE)).toBe(true);
    confirmSpy.mockRestore();
  });

  it("changes nothing when the Rosters can't be listed", async () => {
    apiMocks.getRosterImpact.mockRejectedValue(new Error("Network down"));
    apiMocks.updateUser.mockResolvedValue({});
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<PersonDetailPage />);

    fireEvent.click(await screen.findByRole("button", { name: /deactivate/i }));

    await waitFor(() => expect(apiMocks.getRosterImpact).toHaveBeenCalled());
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(apiMocks.updateUser).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });
});

describe("People detail MFA reset (M1-209)", () => {
  beforeEach(() => {
    apiMocks.resetUserMfa.mockReset();
    apiMocks.getUser.mockClear();
    toastMocks.success.mockReset();
    toastMocks.error.mockReset();
  });

  it("asks first, naming the person, and resets only on yes", async () => {
    apiMocks.getUser.mockResolvedValue({ ...ADA, mfa_enabled: true });
    apiMocks.resetUserMfa.mockResolvedValue({ ...ADA, mfa_enabled: false });
    const confirmSpy = vi
      .spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    render(<PersonDetailPage />);

    const reset = await screen.findByRole("button", { name: "Reset MFA" });
    fireEvent.click(reset);
    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(1));
    expect(confirmSpy.mock.calls[0][0]).toBe(
      "Reset MFA for ada? Their authenticator and recovery codes stop working, and their password alone signs them in until they set MFA up again.",
    );
    expect(apiMocks.resetUserMfa).not.toHaveBeenCalled();

    const loads = apiMocks.getUser.mock.calls.length;
    fireEvent.click(reset);
    await waitFor(() => expect(apiMocks.resetUserMfa).toHaveBeenCalledWith("u-1"));
    expect(apiMocks.resetUserMfa).toHaveBeenCalledTimes(1);
    // The page reloads the person, so the block goes once MFA is off.
    await waitFor(() => expect(apiMocks.getUser).toHaveBeenCalledTimes(loads + 1));
    expect(toastMocks.success).toHaveBeenCalledWith("MFA reset for ada");
    confirmSpy.mockRestore();
  });

  it("shows the server's refusal, as from a stale page", async () => {
    const refusal = "ada has not set up MFA, so there is nothing to reset.";
    apiMocks.getUser.mockResolvedValue({ ...ADA, mfa_enabled: true });
    apiMocks.resetUserMfa.mockRejectedValue(new Error(refusal));
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<PersonDetailPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Reset MFA" }));

    await waitFor(() => expect(toastMocks.error).toHaveBeenCalledWith(refusal));
    expect(toastMocks.success).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("is not offered when MFA is off", async () => {
    render(<PersonDetailPage />);

    await screen.findByRole("heading", { name: "Ada Lovelace" });
    expect(screen.queryByRole("button", { name: "Reset MFA" })).toBeNull();
  });

  it("is not offered on your own page", async () => {
    apiMocks.getUser.mockResolvedValue({ ...ADA, id: "u-admin", mfa_enabled: true });
    render(<PersonDetailPage />);

    await screen.findByRole("heading", { name: "Ada Lovelace" });
    expect(screen.queryByRole("button", { name: "Reset MFA" })).toBeNull();
  });
});

describe("People detail page", () => {
  it("uses the display name in the header and shows Joined in the summary", async () => {
    render(<PersonDetailPage />);

    expect(await screen.findByRole("heading", { name: "Ada Lovelace" })).toBeTruthy();
    expect(screen.getAllByText("ada@example.com").length).toBeGreaterThan(0);

    await waitFor(() => expect(screen.getByText("Joined")).toBeTruthy());
  });
});
