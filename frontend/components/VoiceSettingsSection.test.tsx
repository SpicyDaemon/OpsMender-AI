import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { VoiceSettingsSection } from "@/components/VoiceSettingsSection";

const apiMocks = vi.hoisted(() => ({
  getVoiceSettings: vi.fn(),
  updateVoiceSettings: vi.fn(),
  testVoiceSettings: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getVoiceSettings.mockResolvedValue({
    configured: true,
    enabled: true,
    account_sid: "AC123",
    auth_token_set: true,
    sms_from_number: "+15551111111",
    voice_from_number: "+15552222222",
    source: "database",
  });
  apiMocks.updateVoiceSettings.mockImplementation(async (body) => ({
    configured: true,
    enabled: body.enabled,
    account_sid: body.account_sid,
    auth_token_set: true,
    sms_from_number: body.sms_from_number,
    voice_from_number: body.voice_from_number,
    source: "database",
  }));
});

describe("VoiceSettingsSection", () => {
  it("masks the token and preserves it when saving without a replacement", async () => {
    render(<VoiceSettingsSection />);

    await waitFor(() => {
      const accountSid = screen.getByLabelText(
        "Account SID",
      ) as HTMLInputElement;
      expect(accountSid.value).toBe("AC123");
    });
    const authToken = screen.getByLabelText("Auth token") as HTMLInputElement;
    expect(authToken.placeholder).toBe("••• configured");

    fireEvent.change(screen.getByLabelText("SMS from number"), {
      target: { value: "+15553333333" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save calling settings" }));

    await waitFor(() =>
      expect(apiMocks.updateVoiceSettings).toHaveBeenCalledWith({
        enabled: true,
        account_sid: "AC123",
        auth_token: undefined,
        sms_from_number: "+15553333333",
        voice_from_number: "+15552222222",
      }),
    );
    expect(screen.getByText("Calling and SMS settings saved.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/opsmender rotate-secrets/)).toBeNull();
  });

  // M1-219: the read's auth_token_unreadable, before any Test or save.
  it("says the saved token cannot be read and asks for it again", async () => {
    apiMocks.getVoiceSettings.mockResolvedValue({
      configured: true,
      enabled: true,
      account_sid: "AC123",
      auth_token_set: true,
      auth_token_unreadable: true,
      sms_from_number: "+15551111111",
      voice_from_number: "+15552222222",
      source: "database",
    });
    render(<VoiceSettingsSection />);

    const notice = await screen.findByRole("alert");
    expect(notice.textContent).toContain(
      "The stored auth token cannot be read with this server's secret key " +
        "(the key changed, or another server saved it). With calling on, " +
        "Test fails and a save needs the token entered again; turning " +
        "calling off keeps it as it is.",
    );
    expect(notice.textContent).toContain(
      "Putting back the secret key that saved the stored values makes them " +
        "readable again, and opsmender rotate-secrets --old-key-env NAME " +
        "moves them to the key in force; opsmender doctor lists every " +
        "stored value the key cannot open.",
    );
    const authToken = screen.getByLabelText("Auth token") as HTMLInputElement;
    expect(authToken.placeholder).toBe("Cannot be read: enter it again");
    expect(apiMocks.testVoiceSettings).not.toHaveBeenCalled();
    expect(apiMocks.updateVoiceSettings).not.toHaveBeenCalled();

    // A save sends what it sent before, and once the token is entered
    // again the notice goes.
    fireEvent.change(authToken, { target: { value: "fake-new-token" } });
    fireEvent.click(screen.getByRole("button", { name: "Save calling settings" }));
    await waitFor(() =>
      expect(apiMocks.updateVoiceSettings).toHaveBeenCalledWith({
        enabled: true,
        account_sid: "AC123",
        auth_token: "fake-new-token",
        sms_from_number: "+15551111111",
        voice_from_number: "+15552222222",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(authToken.placeholder).toBe("••• configured");
  });

  it("keeps the notice after calling is turned off without the token", async () => {
    apiMocks.getVoiceSettings.mockResolvedValue({
      configured: true,
      enabled: true,
      account_sid: "AC123",
      auth_token_set: true,
      auth_token_unreadable: true,
      sms_from_number: "+15551111111",
      voice_from_number: "+15552222222",
      source: "database",
    });
    apiMocks.updateVoiceSettings.mockImplementation(async (body) => ({
      configured: false,
      enabled: body.enabled,
      account_sid: body.account_sid,
      auth_token_set: true,
      auth_token_unreadable: true,
      sms_from_number: body.sms_from_number,
      voice_from_number: body.voice_from_number,
      source: null,
    }));
    render(<VoiceSettingsSection />);
    await screen.findByRole("alert");

    fireEvent.click(screen.getByRole("switch", { name: "Calling enabled" }));
    fireEvent.click(screen.getByRole("button", { name: "Save calling settings" }));

    await waitFor(() =>
      expect(apiMocks.updateVoiceSettings).toHaveBeenCalledWith({
        enabled: false,
        account_sid: "AC123",
        auth_token: undefined,
        sms_from_number: "+15551111111",
        voice_from_number: "+15552222222",
      }),
    );
    expect(await screen.findByText("Calling and SMS settings saved.")).toBeTruthy();
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(
      (screen.getByLabelText("Auth token") as HTMLInputElement).placeholder,
    ).toBe("Cannot be read: enter it again");
  });
});
