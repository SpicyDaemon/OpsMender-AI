import { vi } from "vitest";
import table from "./route-roles.json";

/**
 * A stand-in for the server in role tests: the page runs on the real API
 * client, and every GET it makes is answered as the server would answer that
 * role, from route-roles.json (which tests/test_frontend_route_roles.py holds
 * to the routes' role checks). A route the role may not call answers 403 and
 * is recorded in `refused`; a request the table does not know is recorded in
 * `unknown`, so a new call has to be added to the table first.
 */
export type Role = "admin" | "operator" | "viewer";

type Route = { path: string; roles: string[]; pattern: RegExp; params: number };

// A literal path wins over a pattern (/sessions/orchestration over
// /sessions/{session_id}).
const ROUTES: Route[] = table.routes
  .map((route) => ({
    ...route,
    pattern: new RegExp(`^${route.path.replace(/\{[^}]+\}/g, "[^/]+")}$`),
    params: (route.path.match(/\{/g) ?? []).length,
  }))
  .sort((a, b) => a.params - b.params);

export function routeFor(pathname: string): Route | undefined {
  return ROUTES.find((route) => route.pattern.test(pathname));
}

type Body = unknown | ((url: URL) => unknown);

export interface RoleServer {
  /** Route templates the page called, in order. */
  calls: string[];
  /** Route templates that answered 403 to this role. */
  refused: string[];
  /** Requests the table does not list, as "METHOD /path". */
  unknown: string[];
  /** Answer a route with this status until cleared with `fail(path, null)`. */
  fail: (path: string, status: number | null) => void;
}

function answer(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

/** Install the stand-in for `role`. `bodies` gives the answer for a route
 *  template ("/teams" or "/rosters/{roster_id}/on-call"); a route without
 *  one answers an empty list. */
export function serveAs(role: Role, bodies: Record<string, Body> = {}): RoleServer {
  const failures = new Map<string, number>();
  const server: RoleServer = {
    calls: [],
    refused: [],
    unknown: [],
    fail: (path, status) => {
      if (status === null) failures.delete(path);
      else failures.set(path, status);
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      const method = (init?.method ?? "GET").toUpperCase();
      const route = method === "GET" ? routeFor(url.pathname) : undefined;
      if (!route) {
        server.unknown.push(`${method} ${url.pathname}`);
        return answer(404, { detail: "Not served in this test" });
      }
      server.calls.push(route.path);
      if (!route.roles.includes(role)) {
        server.refused.push(route.path);
        return answer(403, {
          detail: `Role '${role}' not in allowed roles: ${route.roles.join(", ")}`,
        });
      }
      const failure = failures.get(route.path);
      if (failure) return answer(failure, { detail: "Service unavailable" });
      const body = bodies[route.path];
      return answer(
        200,
        typeof body === "function" ? body(url) : (body ?? { items: [], total: 0 }),
      );
    }),
  );
  return server;
}
