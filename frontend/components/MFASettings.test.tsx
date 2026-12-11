import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MFASettings } from "@/components/MFASettings";

const apiMocks = vi.hoisted(() => ({
  confirmMFA: vi.fn(),
  disableMFA: vi.fn(),
  getMFAStatus: vi.fn(),
  setupMFA: vi.fn(),
  updateOrganizationMFASettings: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);
vi.mock("@/context/auth", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));

const UNREADABLE =
  "The pending MFA setup cannot be read with this server's secret key. " +
  "Start MFA setup again.";

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getMFAStatus.mockResolvedValue({
    enabled: false,
    required: false,
    recovery_codes_remaining: 0,
  });
  apiMocks.setupMFA.mockResolvedValue({
    secret: "FAKESECRETFORTEST",
    otpauth_url: "otpauth://totp/test",
    qr_data_url: "data:image/png;base64,AAAA",
  });
});

async function startSetupAndConfirm() {
  render(<MFASettings />);
  fireEvent.click(
    await screen.findByRole("button", { name: /Set up authenticator/ }),
  );
  fireEvent.change(await screen.findByLabelText("6-digit code"), {
    target: { value: "123456" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Verify and enable" }));
}

describe("MFASettings", () => {
  it("offers a new setup when the pending one cannot be confirmed (409)", async () => {
    apiMocks.confirmMFA.mockRejectedValue(
      Object.assign(new Error(UNREADABLE), { status: 409 }),
    );
    await startSetupAndConfirm();

    expect(await screen.findByText(UNREADABLE)).toBeTruthy();
    expect(screen.queryByAltText("Authenticator QR code")).toBeNull();
    expect(
      screen.getByRole("button", { name: /Set up authenticator/ }),
    ).toBeTruthy();
  });

  it("keeps the setup for another try after a wrong code (400)", async () => {
    apiMocks.confirmMFA.mockRejectedValue(
      Object.assign(new Error("Invalid authenticator code."), { status: 400 }),
    );
    await startSetupAndConfirm();

    expect(await screen.findByText("Invalid authenticator code.")).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByAltText("Authenticator QR code")).toBeTruthy(),
    );
    expect(
      screen.queryByRole("button", { name: /Set up authenticator/ }),
    ).toBeNull();
  });
});
