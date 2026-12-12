/**
 * The SSO settings say the saved OIDC client secret cannot be read with
 * this server's secret key before a save (M1-219), from the read's
 * `client_secret_unreadable`, and ask for it again at the field.
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { OrganizationSettingsSection } from "@/components/OrganizationSettingsSection";

const apiMocks = vi.hoisted(() => ({
  createOrganizationDomain: vi.fn(),
  deleteOrgSAMLConfig: vi.fn(),
  deleteOrgSSOConfig: vi.fn(),
  deleteOrganizationDomain: vi.fn(),
  getOrgSAMLConfig: vi.fn(),
  getOrgSSOConfig: vi.fn(),
  getOrganization: vi.fn(),
  listOrganizationDomains: vi.fn(),
  setPrimaryOrganizationDomain: vi.fn(),
  updateOrganization: vi.fn(),
  upsertOrgSAMLConfig: vi.fn(),
  upsertOrgSSOConfig: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));

const SSO = {
  configured: true,
  id: "sso-1",
  org_id: "org-1",
  provider: "oidc" as const,
  is_active: true,
  discovery_url: "https://idp.example.test/.well-known/openid-configuration",
  client_id: "opsmender-app",
  has_client_secret: true,
  client_secret_unreadable: false,
  scopes: "openid email profile",
  email_claim: "email",
  name_claim: "name",
  default_role: "operator" as const,
  allowed_email_domains: null,
  created_at: null,
  updated_at: null,
};
const NOTICE = /The stored client secret cannot be read with this server's secret key/;

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getOrganization.mockResolvedValue({
    id: "org-1",
    name: "Test Org",
    slug: "test-org",
  });
  apiMocks.listOrganizationDomains.mockResolvedValue({ items: [] });
  apiMocks.getOrgSAMLConfig.mockResolvedValue({ configured: false });
  apiMocks.upsertOrgSSOConfig.mockImplementation(async (_org, body) => ({
    ...SSO,
    client_id: body.client_id,
    client_secret_unreadable: false,
  }));
});

async function renderWith(sso: typeof SSO) {
  apiMocks.getOrgSSOConfig.mockResolvedValue(sso);
  render(<OrganizationSettingsSection orgId="org-1" />);
  return (await screen.findByLabelText(/^Client secret/)) as HTMLInputElement;
}

function clientSecretLabel(): string {
  return document.querySelector('label[for="oidc-client-secret"]')?.textContent ?? "";
}

describe("OrganizationSettingsSection, SSO", () => {
  it("says nothing more while the saved client secret can be read", async () => {
    await renderWith(SSO);

    expect(clientSecretLabel()).toBe("Client secret (saved)");
    expect(screen.queryByText(NOTICE)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/opsmender rotate-secrets/)).toBeNull();
  });

  it("says the saved client secret cannot be read before a save", async () => {
    await renderWith({ ...SSO, client_secret_unreadable: true });

    const notice = screen.getByRole("alert");
    expect(notice.textContent).toMatch(NOTICE);
    expect(notice.textContent).toContain(
      "SSO sign-in fails while it is on, and a save needs the client secret " +
        "entered again.",
    );
    expect(notice.textContent).toContain(
      "Putting back the secret key that saved the stored values makes them " +
        "readable again, and opsmender rotate-secrets --old-key-env NAME " +
        "moves them to the key in force; opsmender doctor lists every " +
        "stored value the key cannot open.",
    );
    expect(clientSecretLabel()).toBe(
      "Client secret (cannot be read: enter it again)",
    );
    expect(apiMocks.upsertOrgSSOConfig).not.toHaveBeenCalled();
  });

  it("saves as before, and the notice goes once the secret is entered again", async () => {
    const secret = await renderWith({ ...SSO, client_secret_unreadable: true });

    fireEvent.change(secret, { target: { value: "fake-new-client-secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & enable OIDC" }));

    await waitFor(() =>
      expect(apiMocks.upsertOrgSSOConfig).toHaveBeenCalledWith("org-1", {
        provider: "oidc",
        is_active: true,
        discovery_url: SSO.discovery_url,
        client_id: "opsmender-app",
        client_secret: "fake-new-client-secret",
        scopes: "openid email profile",
        email_claim: "email",
        name_claim: "name",
        default_role: "operator",
        allowed_email_domains: null,
      }),
    );
    await waitFor(() => expect(screen.queryByText(NOTICE)).toBeNull());
    expect(clientSecretLabel()).toBe("Client secret (saved)");
  });
});
