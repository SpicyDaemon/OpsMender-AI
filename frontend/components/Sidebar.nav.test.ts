/**
 * Sidebar nav role gating.
 * Tests the pure nav model + role filter, not the rendered component.
 */

import { describe, expect, it } from "vitest";

import {
  applyApprovalsBadge,
  buildNavGroups,
  navItemVisibleForRole,
  requiredRolesForPath,
} from "@/components/Sidebar";

function visibleHrefs(role: string): string[] {
  return buildNavGroups()
    .flatMap((g) => g.items)
    .filter((item) => navItemVisibleForRole(item, role))
    .map((item) => item.href);
}

describe("Sidebar nav model", () => {
  it("no longer includes multi-org management", () => {
    const all = buildNavGroups().flatMap((g) => g.items.map((i) => i.href));
    expect(all).not.toContain("/dashboard/organizations");
  });

  it("admin sees admin/config surfaces", () => {
    const hrefs = visibleHrefs("admin");
    expect(hrefs).toContain("/dashboard/config");
    expect(hrefs).toContain("/dashboard/people");
    expect(hrefs).toContain("/dashboard/models");
    expect(hrefs).toContain("/dashboard/paging");
    expect(hrefs).toContain("/dashboard/analytics");
    expect(hrefs).not.toContain("/dashboard/paging/services");
    expect(hrefs).toContain("/dashboard/integrations");
  });

  it("labels the skills surface 'MCP Skills'", () => {
    const skillsItem = buildNavGroups()
      .flatMap((g) => g.items)
      .find((i) => i.href === "/dashboard/skills");
    expect(skillsItem?.label).toBe("MCP Skills");
  });

  it("operator does NOT see admin/global config items", () => {
    const hrefs = visibleHrefs("operator");
    for (const adminOnly of [
      "/dashboard/config",
      "/dashboard/people",
      "/dashboard/organizations",
      "/dashboard/skills",
      "/dashboard/models",
      "/dashboard/mcp-servers",
      "/dashboard/integrations",
    ]) {
      expect(hrefs).not.toContain(adminOnly);
    }
    // Operators CAN see the Paging hub in read-only mode.
    expect(hrefs).toContain("/dashboard/paging");
    expect(hrefs).not.toContain("/dashboard/paging/services");
    expect(hrefs).not.toContain("/dashboard/paging/teams");
    // Memories: their teams' and global ones (M1-19).
    expect(hrefs).toContain("/dashboard/memories");
    // Keeps incident-response surfaces.
    expect(hrefs).toContain("/dashboard/incidents");
    expect(hrefs).toContain("/dashboard/approvals");
    expect(hrefs).toContain("/dashboard/analytics");
  });

  it("viewer is limited to read-only surfaces", () => {
    // Exactly the O-07 set (narrowed by O-17), so a new entry fails here. No
    // Approvals (the Operator Approval queue for Tier 1 actions), admin or
    // config pages, Paging, Memories, Reports or Analytics. Viewers read
    // Activity; the export control is role-gated on the page. The Inbox is
    // the top bar's bell, not an entry.
    expect(visibleHrefs("viewer").sort()).toEqual([
      "/dashboard",
      "/dashboard/activity",
      "/dashboard/incidents",
      "/dashboard/on-call-schedule",
    ]);
  });

  it("adds and caps the pending approvals badge", () => {
    const withBadge = applyApprovalsBadge(buildNavGroups(), 12)
      .flatMap((g) => g.items)
      .find((i) => i.href === "/dashboard/approvals");
    expect(withBadge?.badge).toEqual({ label: "9+", tone: "warn" });

    const withoutBadge = applyApprovalsBadge(buildNavGroups(), 0)
      .flatMap((g) => g.items)
      .find((i) => i.href === "/dashboard/approvals");
    expect(withoutBadge?.badge).toBeUndefined();
  });
});

describe("requiredRolesForPath (route guard)", () => {
  it("restricts admin routes (incl. nested detail paths)", () => {
    expect(requiredRolesForPath("/dashboard/config")).toEqual(["admin"]);
    expect(requiredRolesForPath("/dashboard/people")).toEqual(["admin"]);
    expect(requiredRolesForPath("/dashboard/people/detail")).toEqual(["admin"]);
    expect(requiredRolesForPath("/dashboard/models")).toEqual(["admin"]);
    expect(requiredRolesForPath("/dashboard/integrations")).toEqual(["admin"]);
  });

  it("admits operators to Memories", () => {
    expect(requiredRolesForPath("/dashboard/memories")).toEqual(["admin", "operator"]);
  });

  it("paging setup is read-only for operators (admin+operator)", () => {
    // Operators can view Teams/Chains/Services/Rosters/Maintenance Windows read-only.
    for (const route of [
      "/dashboard/paging/services",
      "/dashboard/paging/teams",
      "/dashboard/paging/rosters",
      "/dashboard/paging/escalation-chains",
      "/dashboard/paging/maintenance-windows",
    ]) {
      expect(requiredRolesForPath(route)).toEqual(["admin", "operator"]);
    }
  });

  it("allows shared routes (null = everyone) and self-service settings", () => {
    expect(requiredRolesForPath("/dashboard")).toBeNull();
    expect(requiredRolesForPath("/dashboard/incidents")).toBeNull();
    expect(requiredRolesForPath("/dashboard/incidents/detail")).toBeNull();
    expect(requiredRolesForPath("/dashboard/settings/profile")).toBeNull();
    expect(requiredRolesForPath("/dashboard/activity")).toBeNull();
  });

  it("scopes operator-and-admin routes", () => {
    expect(requiredRolesForPath("/dashboard/sessions/detail")).toEqual(["admin", "operator"]);
    expect(requiredRolesForPath("/dashboard/approvals")).toEqual(["admin", "operator"]);
    expect(requiredRolesForPath("/dashboard/reliability")).toEqual(["admin", "operator"]);
    expect(requiredRolesForPath("/dashboard/analytics")).toEqual(["admin", "operator"]);
  });

  it("denies a viewer the pages O-07 keeps for admins and operators", () => {
    // The check RouteRoleGuard makes: open when no role list or the list
    // names the role, Access denied otherwise.
    const viewerCanOpen = (path: string) => {
      const roles = requiredRolesForPath(path);
      return roles === null || roles.includes("viewer");
    };
    const denied = [
      "/dashboard/paging",
      "/dashboard/paging/teams",
      "/dashboard/paging/services",
      "/dashboard/paging/escalation-chains",
      "/dashboard/paging/rosters",
      "/dashboard/memories",
      "/dashboard/reports",
      "/dashboard/analytics",
      "/dashboard/reliability",
      "/dashboard/orchestration",
      "/dashboard/approvals",
      // Admin pages, Access denied for a Viewer as the People guide says.
      "/dashboard/models",
      "/dashboard/mcp-servers",
      "/dashboard/skills",
      "/dashboard/people",
      "/dashboard/integrations",
      "/dashboard/config",
      // No nav entry, but the API refuses a session to a Viewer (M1-194).
      "/dashboard/sessions/detail",
    ];
    // Also open: the Viewer's own profile and Inbox preferences, and the
    // postmortem page, which the server keeps read-only for them.
    const open = [
      "/dashboard",
      "/dashboard/incidents",
      "/dashboard/incidents/detail",
      "/dashboard/incidents/postmortem",
      "/dashboard/on-call-schedule",
      "/dashboard/activity",
      "/dashboard/notifications",
      "/dashboard/notifications/preferences",
      "/dashboard/settings/profile",
    ];
    expect(denied.filter(viewerCanOpen)).toEqual([]);
    expect(open.filter((path) => !viewerCanOpen(path))).toEqual([]);
  });
});
