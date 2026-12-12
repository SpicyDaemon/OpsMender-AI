/**
 * M1-215: a save of an MCP server from the MCP Servers page keeps its
 * stored token. The page has no token field, so a save sends neither a
 * token nor clear_token, and the server keeps the stored token (or refuses
 * the save while it cannot read it). Removing the token is an explicit
 * choice: "Remove the stored token" in the edit dialog, behind a
 * confirmation.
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

const WITH_TOKEN: MCPServerResponse = {
  id: "mcp-1",
  name: "kube",
  transport: "http",
  command: null,
  args: null,
  url: "https://mcp.example.test/mcp",
  env_vars: { API_KEY: "fake-env-value" },
  env_keys: ["API_KEY"],
  is_active: true,
  created_at: "2026-12-12T00:00:00Z",
  has_token: true,
  token_unreadable: false,
  env_vars_unreadable: false,
  oauth_status: null,
};

const REMOVE = "Remove the stored token";

function renderSection(server: MCPServerResponse) {
  const onReload = vi.fn(async () => {});
  render(
    <MCPSection
      servers={[server]}
      statuses={[]}
      onReload={onReload}
      onStatusReload={async () => {}}
      canEdit
    />,
  );
  return onReload;
}

function openEdit() {
  fireEvent.click(screen.getAllByRole("button", { name: /Edit/ })[0]);
}

afterEach(() => {
  updateMCPServerMock.mockReset();
  vi.restoreAllMocks();
});

describe("a save of an MCP server from the page", () => {
  it("keeps a readable token when other fields change", async () => {
    updateMCPServerMock.mockResolvedValue({ ...WITH_TOKEN });
    const onReload = renderSection(WITH_TOKEN);
    openEdit();
    fireEvent.change(screen.getByLabelText("URL"), {
      target: { value: "https://mcp2.example.test/mcp" },
    });
    fireEvent.click(screen.getByRole("checkbox", { name: /Active/ }));
    fireEvent.click(screen.getByRole("button", { name: /Save Changes/ }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
    const [id, payload] = updateMCPServerMock.mock.calls[0];
    expect(id).toBe("mcp-1");
    // Neither token nor clear_token: the server keeps the stored token.
    expect(payload).toEqual({
      name: "kube",
      transport: "http",
      command: null,
      args: null,
      url: "https://mcp2.example.test/mcp",
      env_vars: { API_KEY: "fake-env-value" },
      is_active: false,
    });
    await waitFor(() => expect(onReload).toHaveBeenCalled());
  });

  it("says a token is stored and offers to remove it", () => {
    renderSection(WITH_TOKEN);
    openEdit();
    expect(
      screen.getByText(
        /A bearer token is stored for this server, and a save keeps it\./,
      ),
    ).toBeTruthy();
    // A kept token follows a URL change.
    expect(
      screen.getByText(
        /It is sent to the server's URL, so after a URL change it goes to the new address; remove it first if that is not wanted\./,
      ),
    ).toBeTruthy();
    // Where it is set: not by this page's import.
    expect(
      screen.getByText(/its Import from JSON does not read headers/),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: REMOVE })).toBeTruthy();
  });

  it("does not say a save keeps a token it cannot read", () => {
    renderSection({ ...WITH_TOKEN, token_unreadable: true });
    openEdit();
    expect(
      screen.getByText(/A bearer token is stored for this server\./),
    ).toBeTruthy();
    expect(screen.queryByText(/a save keeps it/)).toBeNull();
    expect(screen.queryByText(/after a URL change/)).toBeNull();
    expect(screen.getByRole("button", { name: REMOVE })).toBeTruthy();
  });

  it("offers no removal when no token is stored", () => {
    renderSection({ ...WITH_TOKEN, has_token: false });
    openEdit();
    expect(screen.queryByText(/A bearer token is stored/)).toBeNull();
    expect(screen.queryByRole("button", { name: REMOVE })).toBeNull();
  });

  it("removes the token on request, after a confirmation", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    updateMCPServerMock.mockResolvedValue({ ...WITH_TOKEN, has_token: false });
    const onReload = renderSection(WITH_TOKEN);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
    expect(confirm).toHaveBeenCalledWith(
      expect.stringContaining(
        'Remove the stored token of MCP server "kube"?',
      ),
    );
    expect(confirm.mock.calls[0][0]).not.toMatch(/cannot be read/);
    expect(confirm.mock.calls[0][0]).toContain(
      "This page and its Import from JSON cannot set it again",
    );
    const payload = updateMCPServerMock.mock.calls[0][1];
    expect(payload.clear_token).toBe(true);
    expect("token" in payload).toBe(false);
    // The environment values shown are saved as they are.
    expect(payload.env_vars).toEqual({ API_KEY: "fake-env-value" });
    expect("clear_env_vars" in payload).toBe(false);
    await waitFor(() => expect(onReload).toHaveBeenCalled());
  });

  it("removes nothing when the confirmation is declined", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    renderSection(WITH_TOKEN);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await Promise.resolve();
    expect(updateMCPServerMock).not.toHaveBeenCalled();
  });

  it("cannot be pressed again while the removal is saving", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let finish: (value: MCPServerResponse) => void = () => {};
    updateMCPServerMock.mockReturnValue(
      new Promise<MCPServerResponse>((resolve) => {
        finish = resolve;
      }),
    );
    renderSection(WITH_TOKEN);
    openEdit();
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() =>
      expect(
        (screen.getByRole("button", { name: REMOVE }) as HTMLButtonElement)
          .disabled,
      ).toBe(true),
    );
    finish({ ...WITH_TOKEN, has_token: false });
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(1));
  });

  it("does not drop a token it cannot read; removing it is asked for", async () => {
    const refused =
      "The stored token of MCP server kube cannot be read with this " +
      "server's secret key; enter it again.";
    updateMCPServerMock.mockRejectedValueOnce(new Error(refused));
    renderSection({ ...WITH_TOKEN, token_unreadable: true });
    openEdit();
    expect(
      screen.getByText(/A save is refused while it is stored/),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Save Changes/ }));
    expect((await screen.findAllByText(refused)).length).toBeGreaterThan(0);
    expect("clear_token" in updateMCPServerMock.mock.calls[0][1]).toBe(false);

    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    updateMCPServerMock.mockResolvedValueOnce({
      ...WITH_TOKEN,
      has_token: false,
      token_unreadable: false,
    });
    fireEvent.click(screen.getByRole("button", { name: REMOVE }));
    await waitFor(() => expect(updateMCPServerMock).toHaveBeenCalledTimes(2));
    expect(confirm.mock.calls[0][0]).toContain(
      "It cannot be read with this server's secret key",
    );
    expect(updateMCPServerMock.mock.calls[1][1].clear_token).toBe(true);
  });
});
