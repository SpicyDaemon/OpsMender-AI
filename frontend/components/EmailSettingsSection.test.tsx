/**
 * The email settings page says the saved SMTP password cannot be read with
 * this server's secret key before any Test or save (M1-219), from the
 * read's `password_unreadable`, and asks for it again in the field.
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSettingsSection } from "@/components/EmailSettingsSection";

const apiMocks = vi.hoisted(() => ({
  getOrgEmailSettings: vi.fn(),
  updateOrgEmailSettings: vi.fn(),
  testOrgEmailSettings: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);

const SAVED = {
  org_id: "org-1",
  configured: true,
  host: "smtp.example.test",
  port: 587,
  security: "starttls" as const,
  username: "ops",
  from_name: "OpsMender",
  from_address: "ops@example.test",
  has_password: true,
  password_unreadable: false,
  source: "database" as const,
};
const NOTICE = /The stored SMTP password cannot be read with this server's secret key/;

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.updateOrgEmailSettings.mockImplementation(async (_org, body) => ({
    ...SAVED,
    host: body.host,
    password_unreadable: false,
  }));
});

async function renderWith(settings: typeof SAVED) {
  apiMocks.getOrgEmailSettings.mockResolvedValue(settings);
  render(<EmailSettingsSection orgId="org-1" />);
  await waitFor(() =>
    expect((screen.getByLabelText("Host") as HTMLInputElement).value).toBe(
      "smtp.example.test",
    ),
  );
  return screen.getByLabelText("Password") as HTMLInputElement;
}

describe("EmailSettingsSection", () => {
  it("says nothing more while the saved password can be read", async () => {
    const password = await renderWith(SAVED);

    expect(password.placeholder).toBe("Saved (leave blank to keep)");
    expect(screen.queryByText(NOTICE)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/opsmender rotate-secrets/)).toBeNull();
  });

  it("says the saved password cannot be read before a Test or a save", async () => {
    const password = await renderWith({ ...SAVED, password_unreadable: true });

    const notice = screen.getByRole("alert");
    expect(notice.textContent).toMatch(NOTICE);
    expect(notice.textContent).toContain(
      "Test fails, and a save needs the password entered again.",
    );
    expect(notice.textContent).toContain(
      "Putting back the secret key that saved the stored values makes them " +
        "readable again, and opsmender rotate-secrets --old-key-env NAME " +
        "moves them to the key in force; opsmender doctor lists every " +
        "stored value the key cannot open.",
    );
    expect(password.placeholder).toBe("Cannot be read: enter it again");
    expect(apiMocks.testOrgEmailSettings).not.toHaveBeenCalled();
    expect(apiMocks.updateOrgEmailSettings).not.toHaveBeenCalled();
  });

  it("saves as before, and the notice goes once the password is entered again", async () => {
    const password = await renderWith({ ...SAVED, password_unreadable: true });

    fireEvent.change(password, { target: { value: "fake-new-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Save SMTP" }));

    await waitFor(() =>
      expect(apiMocks.updateOrgEmailSettings).toHaveBeenCalledWith("org-1", {
        host: "smtp.example.test",
        port: 587,
        security: "starttls",
        username: "ops",
        password: "fake-new-password",
        from_name: "OpsMender",
        from_address: "ops@example.test",
      }),
    );
    await waitFor(() => expect(screen.queryByText(NOTICE)).toBeNull());
    expect(password.placeholder).toBe("Saved (leave blank to keep)");
    expect(screen.getByText("SMTP settings saved.")).toBeTruthy();
  });

  it("keeps the notice when a save without the password is refused", async () => {
    const refusal =
      "The stored SMTP password cannot be read with this server's secret key " +
      "(the key changed, or another server saved it), so it cannot be kept. " +
      "Enter it again.";
    apiMocks.updateOrgEmailSettings.mockRejectedValue(new Error(refusal));
    const password = await renderWith({ ...SAVED, password_unreadable: true });

    fireEvent.click(screen.getByRole("button", { name: "Save SMTP" }));

    expect(await screen.findByText(refusal)).toBeTruthy();
    expect(apiMocks.updateOrgEmailSettings.mock.calls[0][1].password).toBeUndefined();
    expect(screen.getByRole("alert").textContent).toMatch(NOTICE);
    expect(password.placeholder).toBe("Cannot be read: enter it again");
  });
});
