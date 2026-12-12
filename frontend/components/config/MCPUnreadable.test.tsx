/**
 * M1-211: an MCP server whose stored token or environment values this
 * server's secret key cannot read is shown as such. Its row says so, the
 * edit dialog says why and what the way out is, and an admin can remove the
 * stored environment values (clear_env_vars) behind a confirmation. A save
 * without values is refused by the server and its message is shown; values
 * entered again are saved.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const updateMCPServerMock = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api", () => ({
  updateMCPServer: updateMCPServerMock,
  createMCPServer: vi.fn(),
  deleteMCPServer: vi.fn(),
  testMCPServer: vi.fn(),
  startMCPOAuth: vi.fn(),
}));

import { MCPSection } from "@/components/config/ConfigSections";
import type { MCPServerResponse } from "@/lib/types";

const UNREADABLE: MCPServerResponse = {
  id: "mcp-1",
  name: "kube",
  transport: "http",
  command: null,
  args: null,
  url: "https://mcp.example.test/mcp",
  env_vars: null,
  env_keys: [],
  is_active: true,
  created_at: "2026-12-07T00:00:00Z",
  has_token: true,
  token_unreadable: true,
  env_vars_unreadable: true,
  oauth_status: null,
};

// Only the environment values cannot be read; the token reads.
const ENV_ONLY: MCPServerResponse = { ...UNREADABLE, token_unreadable: false };

const REFUSED =
  "The stored environment values of MCP server kube cannot be read with " +
  "this server's secret key; enter them again.";

const TOKEN_REFUSED =
  "The stored token of MCP server kube cannot be read with this server's " +
  "secret key; enter it again.";

function renderSection(server: MCPServerResponse, canEdit = true) {
  const onReload = vi.fn(async () => {});
  render(
    <MCPSection
      servers={[server]}
      statuses={[]}
      onReload={onReload}
      onStatusReload={async () => {}}
      canEdit={canEdit}
    />,
  );
  return onReload;
}

function openEdit() {
  fireEvent.click(screen.getAllByRole("button", { name: /Edit/ })[0]);
}

const REMOVE = "Remove the stored environment values";

afterEach(() => {
  updateMCPServerMock.mockReset();
  vi.restoreAllMocks();
});

describe("an MCP server whose stored values cannot be read", () => {
  it("is marked in its row, for viewers too", () => {
    renderSection(UNREADABLE, false);
    expect(
      screen.getAllByText(
        "Stored token and environment values cannot be read with this server's secret key",
      ).length,
    ).toBeGreaterThan(0);
  });

  it("names only the token when only the token cannot be read", () => {
    renderSection({ ...UNREADABLE, env_vars_unreadable: false });
    expect(
      screen.getAllByText(
        "Stored token cannot be read with this server's secret key",
      ).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText(/enter (it|them) again/)).toBeNull();
    openEdit();
    expect(screen.getByText(/this page has no token field/)).toBeTruthy();
    expect(screen.getByText(/A save is refused while it is stored/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: REMOVE })).toBeNull();
  });

  it("is not marked when its values read", () => {
    renderSection({
      ...UNREADABLE,
      token_unreadable: false,
      env_vars_unreadable: false,
    });
    expect(screen.queryByText(/cannot be read/)).toBeNull();
    openEdit();
    // No part of the notice: neither the cause nor the way out.
    expect(screen.queryByText(/cannot be read/)).toBeNull();
    expect(screen.queryByText(/Putting back the secret key/)).toBeNull();
    expect(screen.queryByText("opsmender doctor")).toBeNull();
    expect(screen.queryByText(/opsmender rotate-secrets/)).toBeNull();
    expect(screen.queryByRole("button", { name: REMOVE })).toBeNull();
  });

  it("removes the unreadable token with them, and says so", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    updateMCPServerMock.mockResolvedValue({ ...UNREADABLE });
    const onReload = renderSection(UNREADABLE);
    openEdit();
    expect(
      screen.getByText(/The stored environment values cannot be read/),
    ).toBeTruthy();
    expect(screen.getByText("opsmender doctor")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
    expect(confirm).toHaveBeenCalledWith(
      expect.stringContaining('Remove the stored environment values of MCP server "kube"?'),
    );
    expect(confirm.mock.calls[0][0]).toContain(
      "The stored token, which cannot be read either, is removed as well.",
    );
    expect(updateMCPServerMock).toHaveBeenCalledWith(
      "mcp-1",
      expect.objectContaining({
        clear_env_vars: true,
        env_vars: null,
        clear_token: true,
      }),
    );
    await waitFor(() => expect(onReload).toHaveBeenCalled());
  });

  it("leaves a readable token stored when it removes them", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    updateMCPServerMock.mockResolvedValue({ ...UNREADABLE });
    renderSection({ ...UNREADABLE, token_unreadable: false });
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
    expect(confirm.mock.calls[0][0]).not.toMatch(/token/);
    const payload = updateMCPServerMock.mock.calls[0][1];
    expect(payload.clear_env_vars).toBe(true);
    expect("clear_token" in payload).toBe(false);
    expect("token" in payload).toBe(false);
  });

  it("cannot be pressed again while the removal is saving", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let finish: (value: MCPServerResponse) => void = () => {};
    updateMCPServerMock.mockReturnValue(
      new Promise<MCPServerResponse>((resolve) => {
        finish = resolve;
      }),
    );
    renderSection(UNREADABLE);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() =>
      expect(
        (screen.getByRole("button", { name: REMOVE }) as HTMLButtonElement)
          .disabled,
      ).toBe(true),
    );
    finish({ ...UNREADABLE });
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
  });

  it("removes nothing when the confirmation is declined", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    renderSection(UNREADABLE);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await Promise.resolve();
    expect(updateMCPServerMock).not.toHaveBeenCalled();
  });

  it("shows the server's refusal of a save without values", async () => {
    // Only the environment values cannot be read: the server refuses for
    // them, and the readable token is not dropped with the save.
    updateMCPServerMock.mockRejectedValue(new Error(REFUSED));
    renderSection(ENV_ONLY);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: /Save Changes/ }));
    expect((await screen.findAllByText(REFUSED)).length).toBeGreaterThan(0);
    const payload = updateMCPServerMock.mock.calls[0][1];
    expect(payload.clear_env_vars).toBeUndefined();
    expect("clear_token" in payload).toBe(false);
  });

  it("does not drop an unreadable token beside unreadable values", async () => {
    // The server refuses for the token first.
    updateMCPServerMock.mockRejectedValue(new Error(TOKEN_REFUSED));
    renderSection(UNREADABLE);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: /Save Changes/ }));
    expect((await screen.findAllByText(TOKEN_REFUSED)).length).toBeGreaterThan(
      0,
    );
    const payload = updateMCPServerMock.mock.calls[0][1];
    expect(payload.clear_env_vars).toBeUndefined();
    expect("clear_token" in payload).toBe(false);
  });

  it("saves values entered again", async () => {
    updateMCPServerMock.mockResolvedValue({ ...ENV_ONLY });
    renderSection(ENV_ONLY);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: /Variable/ }));
    // Once values are entered, saving replaces the stored ones.
    expect(screen.queryByRole("button", { name: REMOVE })).toBeNull();
    fireEvent.change(screen.getByLabelText("Env var key 1"), {
      target: { value: "API_KEY" },
    });
    fireEvent.change(screen.getByLabelText("Env var value 1"), {
      target: { value: "fake-entered-again" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save Changes/ }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
    const payload = updateMCPServerMock.mock.calls[0][1];
    expect(payload.env_vars).toEqual({ API_KEY: "fake-entered-again" });
    expect(payload.clear_env_vars).toBeUndefined();
    // The readable token stays stored.
    expect("clear_token" in payload).toBe(false);
  });
});
