// Runs design_audit.mjs's own capture and gate code in a VM with controlled
// inputs, so the exit rules are checked without a browser.
// Run: node --test scripts/design_audit_gate.test.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "design_audit.mjs"), "utf8");
const capture = source.slice(source.indexOf("async function capture("), source.indexOf("function wireConsole("));
const gate = source.slice(source.indexOf("let criticals = 0;"));
assert.ok(capture.startsWith("async function capture(") && gate.includes("process.exit("));

function runGate(results) {
  let exitCode;
  let summary = "";
  const context = vm.createContext({
    results,
    console: { log() {} },
    fs: {
      writeFileSync(file, data) {
        if (String(file).endsWith("summary.txt")) summary = data;
      },
    },
    path,
    OUT: "controlled-design",
    process: {
      exit(code) {
        exitCode = code;
      },
    },
  });
  vm.runInContext(gate, context);
  return { exitCode, summary };
}

// One page through the real capture(); `checks` is what the accessibility
// checker returns, or null to make it throw.
async function captured(checks) {
  let evaluations = 0;
  const page = {
    async evaluate() {
      evaluations += 1;
      if (evaluations === 1) return { scrollH: 844, innerH: 844, scrollW: 390, innerW: 390, title: "Controlled" };
      if (evaluations === 2) return undefined;
      if (checks === null) throw new Error("Injected checker failure");
      return checks;
    },
    async screenshot() {},
    url() {
      return "http://controlled.example.test";
    },
  };
  const context = vm.createContext({
    results: [],
    page,
    path,
    OUT: "controlled-design",
    AXE_SRC: "controlled checker",
    EXPECTED_ERROR_PAGES: new Set(),
    slug: (s) => s,
    console: { log() {} },
    fs: { mkdirSync() {}, writeFileSync() {} },
    process: { stdout: { write() {} }, exit() {} },
  });
  await vm.runInContext(`${capture}; capture(page, "controlled-design", "controlled");`, context);
  return JSON.parse(JSON.stringify(context.results));
}

const notRunPage = { name: "34-people-detail", viewport: "desktop-dark", shot: null, url: null, notRun: "missing record id" };

test("a clean capture passes", async () => {
  assert.equal(runGate(await captured([])).exitCode, 0);
});

test("a checker that throws fails the gate", async () => {
  const { exitCode, summary } = runGate(await captured(null));
  assert.equal(exitCode, 1);
  assert.match(summary, /TOTAL checker failures: +1/);
});

test("a critical violation fails the gate", async () => {
  assert.equal(runGate(await captured([{ id: "controlled-critical", impact: "critical", nodes: 1 }])).exitCode, 1);
});

test("a page that could not be captured fails the gate", async () => {
  const failed = { name: "02-incidents", shot: null, url: "/dashboard/incidents", error: "TimeoutError: page.goto" };
  const { exitCode, summary } = runGate([...(await captured([])), failed]);
  assert.equal(exitCode, 1);
  assert.match(summary, /CAPTURE FAILED: TimeoutError/);
});

test("nothing captured fails the gate", () => {
  assert.equal(runGate([]).exitCode, 1);
  assert.equal(runGate([notRunPage]).exitCode, 1);
});

test("a page without its record is listed as NOT RUN and does not fail a clean run", async () => {
  const { exitCode, summary } = runGate([...(await captured([])), notRunPage]);
  assert.equal(exitCode, 0);
  assert.match(summary, /desktop-dark\/34-people-detail +NOT RUN \(missing record id\)/);
  assert.match(summary, /NOT RUN \(missing record id\): 1/);
});

// The role passes: the same code the audit runs, on a stand-in browser.
// `answers` maps a page path (or "path#Tab" for a tab's button) to the
// [method, address, status] answers its load gets; a relative address goes
// to the API, and the method WEBSOCKET is a handshake answered with status.
// `signIn` is "ok", the sign-in POST's status when it does not reach the
// dashboard (401, 429, 500), "silent" for no answer, or the page it ends on.
const roleCode =
  source.slice(source.indexOf("async function settle("), source.indexOf("async function capture(")) +
  source.slice(source.indexOf("async function login("), source.indexOf("const browser = await chromium.launch();"));
assert.ok(roleCode.includes("function refusedRequest(") && roleCode.includes("async function rolePass("));

function standIn({
  base = "http://audit.example.test",
  api = base,
  signIn = "ok",
  me = { role: "operator" },
  meStatus = 200,
  meHangs = false,
  missingTabs = false,
  answers = {},
  redirects = {},
  denied = [],
  throws = {},
} = {}) {
  const handlers = { response: [], websocket: [] };
  const seen = { visits: [], clicks: [], meUrl: null };
  let at = "/";
  const emit = (method, where, status) => {
    const address = where.startsWith("http") ? where : `${api}${where}`;
    if (method === "WEBSOCKET") {
      const socket = {
        url: () => address.replace(/^http/, "ws"),
        on(event, handler) {
          if (event === "socketerror") handler(`Error during WebSocket handshake: Unexpected response code: ${status}`);
        },
      };
      for (const handler of handlers.websocket) handler(socket);
      return;
    }
    for (const handler of handlers.response) {
      handler({ status: () => status, url: () => address, request: () => ({ method: () => method }) });
    }
  };
  const answer = (key) => {
    for (const [method, where, status] of answers[key] || []) emit(method, where, status);
  };
  const page = {
    on(event, handler) {
      handlers[event]?.push(handler);
    },
    url: () => `${base}${at}`,
    async goto(url) {
      const asked = url.slice(base.length).split(/[?#]/)[0];
      at = asked;
      if (asked === "/login") emit("GET", "/auth/me", 401);
      else seen.visits.push(asked);
      answer(asked);
      if (throws[asked]) throw new Error(throws[asked]);
      at = redirects[asked] || asked;
    },
    async fill() {},
    async click() {
      if (typeof signIn === "number") emit("POST", "/auth/login", signIn);
      else if (signIn !== "silent") emit("POST", "/auth/login", 200);
      at = signIn === "ok" ? "/dashboard" : typeof signIn === "string" && signIn.startsWith("/") ? signIn : "/login";
    },
    async waitForURL() {
      if (signIn !== "ok") throw new Error("TimeoutError: page.waitForURL");
    },
    async waitForLoadState() {},
    async waitForTimeout() {},
    // The audit's own function runs, on a stand-in fetch.
    evaluate: (fn, arg) => fn(arg),
    fetch: async (url, { signal }) => {
      seen.meUrl = url;
      if (meHangs) return new Promise((_, reject) => signal.addEventListener("abort", () => reject(signal.reason)));
      return { status: meStatus, ok: meStatus === 200, json: async () => me };
    },
    getByRole(role, { name }) {
      const found = {
        count: async () => (role === "heading" && name === "Access denied" && denied.includes(at) ? 1 : 0),
        first: () => found,
        click: async () => {
          if (missingTabs) throw new Error(`TimeoutError: locator.click: no button ${name}`);
          seen.clicks.push(`${at}#${name}`);
          answer(`${at}#${name}`);
        },
      };
      return found;
    },
  };
  const browser = {
    async newContext() {
      return { newPage: async () => page, close: async () => {} };
    },
  };
  return { browser, seen, base, page };
}

async function rolePassResults(options, pages, { role = "operator", landings = [] } = {}) {
  const { browser, seen, base, page } = standIn(options);
  const context = vm.createContext({
    BASE: base,
    EMAIL: "admin",
    PASSWORD: "controlled",
    ME_TIMEOUT_MS: 20,
    URL,
    AbortSignal,
    fetch: page.fetch,
    localStorage: { getItem: () => "controlled-token" },
    Map,
    Set,
    results: [],
    browser,
    console: { log() {} },
  });
  vm.runInContext(roleCode, context);
  context.user = { role, email: `${role}@example.test`, password: "controlled" };
  context.pages = pages;
  context.landed = new Map(landings);
  await vm.runInContext("rolePass(browser, user, pages, landed)", context);
  return { results: JSON.parse(JSON.stringify(context.results)), seen };
}

async function gateWith(roleResults) {
  return runGate([...(await captured([])), ...roleResults]);
}

test("a 401 or 403 to any method or WebSocket while a role's page loads is a refused request that fails the gate", async () => {
  const { results } = await rolePassResults(
    {
      answers: {
        "/dashboard/paging/services": [
          ["GET", "/integrations?limit=50&token=not-kept", 403],
          ["GET", "/services", 200],
          ["POST", "/incidents", 403],
          ["PUT", "/teams/1", 401],
          ["DELETE", "/memories/1", 403],
          ["WEBSOCKET", "/notifications/stream?token=not-kept", 403],
        ],
        "/dashboard/activity": [["GET", "/audit/export.csv", 401]],
      },
    },
    [
      ["24-paging-services", "/dashboard/paging/services?tab=all"],
      ["08-activity", "/dashboard/activity"],
    ],
  );
  const page = "24-paging-services";
  assert.deepEqual(results[0].refused, [
    { page, method: "GET", path: "/integrations", status: 403 },
    { page, method: "POST", path: "/incidents", status: 403 },
    { page, method: "PUT", path: "/teams/1", status: 401 },
    { page, method: "DELETE", path: "/memories/1", status: 403 },
    { page, method: "WEBSOCKET", path: "/notifications/stream", status: 403 },
  ]);
  assert.equal(results[0].url, "/dashboard/paging/services");
  assert.deepEqual(results[1].refused, [{ page: "08-activity", method: "GET", path: "/audit/export.csv", status: 401 }]);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 1);
  assert.match(summary, /operator\/24-paging-services +opened refused=5/);
  assert.match(summary, /operator +24-paging-services +GET \/integrations 403/);
  assert.match(summary, /operator +24-paging-services +DELETE \/memories\/1 403/);
  assert.match(summary, /operator +24-paging-services +WEBSOCKET \/notifications\/stream 403/);
  assert.match(summary, /operator +08-activity +GET \/audit\/export\.csv 401/);
  assert.match(summary, /TOTAL refused requests: +6/);
  assert.doesNotMatch(summary, /not-kept|limit=/);
});

test("400, 402, 404, 5xx, other origins and the signed-out sign-in are not refused requests", async () => {
  const { results } = await rolePassResults(
    {
      answers: {
        "/dashboard": [
          ["GET", "/bad-request", 400],
          ["GET", "/payment", 402],
          ["GET", "/incidents/missing", 404],
          ["GET", "/sla-summary", 500],
          ["WEBSOCKET", "/notifications/stream", 404],
          ["GET", "https://elsewhere.example.test/avatar.png", 403],
          ["GET", "http://elsewhere.example.test/same-scheme-and-port", 403],
          ["GET", "http://audit.example.test:9999/other-app", 403],
        ],
      },
    },
    [["01-dashboard", "/dashboard"]],
  );
  assert.deepEqual(results[0].refused, []);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 0);
  assert.match(summary, /TOTAL role pages checked: +1/);
  assert.match(summary, /TOTAL refused requests: +0/);
  assert.match(summary, /TOTAL role failures: +0/);
});

test("the app is the base URL on any loopback name and the API the sign-in went to", async () => {
  const { results, seen } = await rolePassResults(
    {
      base: "http://localhost:8021",
      api: "http://api.example.test/v1",
      answers: {
        "/dashboard": [
          ["GET", "http://127.0.0.1:8021/auth/users", 401],
          ["GET", "http://[::1]:8021/config", 403],
          ["GET", "/config", 403],
          ["GET", "http://127.0.0.1:9000/another-app", 403],
        ],
      },
    },
    [["01-dashboard", "/dashboard"]],
  );
  assert.equal(seen.meUrl, "http://api.example.test/v1/auth/me");
  assert.deepEqual(
    results[0].refused.map((r) => r.path),
    ["/auth/users", "/config", "/v1/config"],
  );
});

test("a sign-in sent elsewhere after the role signed in does not make that address the app", async () => {
  const { results } = await rolePassResults(
    {
      answers: {
        "/dashboard": [["POST", "http://elsewhere.example.test/auth/login", 200]],
        "/dashboard/incidents": [["GET", "http://elsewhere.example.test/data", 403]],
      },
    },
    [
      ["01-dashboard", "/dashboard"],
      ["02-incidents", "/dashboard/incidents"],
    ],
  );
  assert.deepEqual(
    results.map((r) => r.refused),
    [[], []],
  );
});

test("a page the guard keeps from the role is listed as access denied and passes without a refused request", async () => {
  const { results } = await rolePassResults({ denied: ["/dashboard/config"] }, [
    ["35-config", "/dashboard/config"],
    ["34-people-detail", null],
  ]);
  assert.equal(results[0].accessDenied, true);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 0);
  assert.match(summary, /operator\/35-config +access denied refused=0/);
  assert.match(summary, /operator\/34-people-detail +NOT RUN \(missing record id\)/);
  assert.match(summary, /NOT RUN \(missing record id\): 1 \(administrator 0, role passes 1\)/);
});

test("a tab page opens its tab and records what the tab is refused; a denied page clicks nothing", async () => {
  const tabPage = ["40-paging-notification-channels", "/dashboard/paging/notifications", "Notification Channels"];
  const answers = { "/dashboard/paging/notifications#Notification Channels": [["GET", "/bot-connectors", 403]] };
  const opened = await rolePassResults({ answers }, [tabPage]);
  assert.deepEqual(opened.seen.clicks, ["/dashboard/paging/notifications#Notification Channels"]);
  assert.deepEqual(opened.results[0].refused, [
    { page: "40-paging-notification-channels", method: "GET", path: "/bot-connectors", status: 403 },
  ]);
  const deniedRun = await rolePassResults(
    { answers, denied: ["/dashboard/paging/notifications"], me: { role: "viewer" } },
    [tabPage],
    { role: "viewer" },
  );
  assert.deepEqual(deniedRun.seen.visits, ["/dashboard/paging/notifications"]);
  assert.deepEqual(deniedRun.seen.clicks, []);
  assert.equal(deniedRun.results[0].accessDenied, true);
});

test("a tab page whose tab button is missing fails the gate", async () => {
  const { results } = await rolePassResults({ missingTabs: true }, [
    ["39-paging-routing-summary", "/dashboard/paging/notifications", "Routing Summary"],
  ]);
  assert.match(results[0].error, /no button Routing Summary/);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 1);
  assert.match(summary, /operator\/39-paging-routing-summary +CAPTURE FAILED/);
});

test("a role whose sign-in is answered 401 is NOT RUN, its 401 is not a refused request, and a clean run passes", async () => {
  const { results, seen } = await rolePassResults({ signIn: 401 }, [["01-dashboard", "/dashboard"]]);
  assert.deepEqual(results, [
    { role: "operator", name: "sign-in", shot: null, url: null, notRun: "role sign-in not available" },
  ]);
  assert.deepEqual(seen.visits, []);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 0);
  assert.match(summary, /NOT RUN \(role sign-in not available\): operator/);
  assert.match(summary, /TOTAL role pages checked: +0/);
  assert.match(summary, /NOT RUN \(missing record id\): 0/);
});

for (const [state, options, expected] of [
  ["is asked for an MFA code at sign-in", { signIn: "/mfa-challenge" }, "asked for an MFA code"],
  ["is sent to MFA setup at sign-in", { signIn: "/mfa-setup" }, "must set up MFA"],
  ["must change its password", { me: { role: "operator", must_change_password: true } }, "must change its password"],
  ["must set up MFA", { me: { role: "operator", mfa_enrollment_required: true } }, "must set up MFA"],
  ["signs in as another role", { me: { role: "admin" } }, "signed in as admin"],
  ["cannot read its signed-in user", { meStatus: 401 }, "could not read the signed-in user, status 401"],
  [
    "gets no answer when it reads its signed-in user",
    { meHangs: true },
    "could not read the signed-in user, TimeoutError: The operation was aborted due to timeout",
  ],
  [
    "gets a server error at sign-in",
    { signIn: 500 },
    "sign-in answered 500 and did not reach the dashboard: Error: TimeoutError: page.waitForURL",
  ],
  [
    "is throttled at sign-in",
    { signIn: 429 },
    "sign-in answered 429 and did not reach the dashboard: Error: TimeoutError: page.waitForURL",
  ],
  ["gets no answer at sign-in", { signIn: "silent" }, "no answer to the sign-in: Error: TimeoutError: page.waitForURL"],
]) {
  test(`a role that ${state} is a role failure that fails the gate, with no page counted as checked`, async () => {
    const { results, seen } = await rolePassResults(options, [["01-dashboard", "/dashboard"]]);
    assert.deepEqual(results, [{ role: "operator", name: "sign-in", shot: null, url: null, roleFailure: expected }]);
    assert.deepEqual(seen.visits, []);
    const { exitCode, summary } = await gateWith(results);
    assert.equal(exitCode, 1);
    assert.match(summary, new RegExp(`operator/sign-in +NOT SIGNED IN AS EXPECTED \\(${expected}\\)`));
    assert.match(summary, /TOTAL role pages checked: +0/);
    assert.match(summary, /TOTAL role failures: +1/);
  });
}

test("a page that ends on a sign-in page is not reached, not checked, and fails the gate", async () => {
  const { results } = await rolePassResults(
    {
      answers: { "/dashboard/incidents": [["GET", "/incidents", 401]] },
      redirects: {
        "/dashboard/incidents": "/login",
        "/dashboard/activity": "/login",
        "/dashboard/approvals": "/password-change-required",
        "/dashboard/memories": "/mfa-setup",
      },
    },
    [
      ["01-dashboard", "/dashboard"],
      ["02-incidents", "/dashboard/incidents"],
      ["08-activity", "/dashboard/activity"],
      ["07-approvals", "/dashboard/approvals"],
      ["14-memories", "/dashboard/memories"],
    ],
  );
  assert.deepEqual(
    results.map((r) => r.notReached || "reached"),
    [
      "reached",
      "ended on /login: signed out",
      "ended on /login: signed out",
      "ended on /password-change-required: must change its password",
      "ended on /mfa-setup: must set up MFA",
    ],
  );
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 1);
  assert.match(summary, /operator\/02-incidents +NOT REACHED \(ended on \/login: signed out\)/);
  assert.match(summary, /operator +02-incidents +GET \/incidents 401/);
  assert.match(summary, /TOTAL role pages checked: +1/);
  assert.match(summary, /TOTAL role failures: +4/);
});

test("a redirect is a role failure unless the administrator's pass ended there too", async () => {
  const options = { redirects: { "/dashboard/paging": "/dashboard/paging/services" } };
  const pages = [["20-paging", "/dashboard/paging"]];
  const alone = await rolePassResults(options, pages);
  assert.equal(alone.results[0].notReached, "ended on /dashboard/paging/services");
  assert.equal((await gateWith(alone.results)).exitCode, 1);
  const likeAdmin = await rolePassResults(options, pages, { landings: [["20-paging", "/dashboard/paging/services"]] });
  assert.equal(likeAdmin.results[0].notReached, undefined);
  assert.equal((await gateWith(likeAdmin.results)).exitCode, 0);
  const elsewhere = await rolePassResults(options, pages, { landings: [["20-paging", "/dashboard/paging/teams"]] });
  assert.equal(elsewhere.results[0].notReached, "ended on /dashboard/paging/services");
});

test("a sign-in page is never accepted as where a page landed, even if the administrator ended there", async () => {
  const { results } = await rolePassResults(
    { redirects: { "/dashboard/incidents": "/login" } },
    [["02-incidents", "/dashboard/incidents"]],
    { landings: [["02-incidents", "/login"]] },
  );
  assert.equal(results[0].notReached, "ended on /login: signed out");
  assert.equal((await gateWith(results)).exitCode, 1);
});

test("a role page that cannot be opened fails the gate and keeps what it was refused", async () => {
  const { results } = await rolePassResults(
    {
      answers: { "/dashboard/reports": [["GET", "/reports/schedules", 403]] },
      throws: { "/dashboard/reports": "TimeoutError: page.goto" },
    },
    [
      ["19-reports", "/dashboard/reports"],
      ["01-dashboard", "/dashboard"],
    ],
  );
  assert.equal(results[0].error, "Error: TimeoutError: page.goto");
  assert.deepEqual(results[0].refused, [{ page: "19-reports", method: "GET", path: "/reports/schedules", status: 403 }]);
  assert.deepEqual(results[1].refused, []);
  const { exitCode, summary } = await gateWith(results);
  assert.equal(exitCode, 1);
  assert.match(summary, /operator\/19-reports +CAPTURE FAILED: Error: TimeoutError/);
  assert.match(summary, /operator +19-reports +GET \/reports\/schedules 403/);
});

// The audit's own lines that start the role passes, with a stand-in pass.
test("both roles run over the administrator's pages and the role-only pages", async () => {
  const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
  const code = [
    slice("const ROLE_USERS = [", "const SMOKE"),
    slice("function adminLandings(", "// One role signs in"),
    slice("const rolePages = [", "await browser.close();"),
  ].join("\n");
  const calls = [];
  const context = vm.createContext({
    process: { env: {} },
    URL,
    Map,
    browser: {},
    pages: [["01-dashboard", "/dashboard"]],
    results: [
      { name: "01-dashboard", shot: "shots/desktop-dark/01-dashboard.png", url: "http://audit.example.test/dashboard" },
      { name: "01-dashboard", shot: "shots/mobile-dark/01-dashboard.png", url: "http://audit.example.test/elsewhere" },
    ],
    rolePass: async (_browser, user, pageList, landed) => calls.push({ role: user.role, pageList, landed }),
  });
  await vm.runInContext(`(async () => {\n${code}\n})()`, context);
  assert.deepEqual(
    calls.map((c) => c.role),
    ["operator", "viewer"],
  );
  for (const call of calls) {
    const names = call.pageList.map(([name]) => name);
    assert.equal(names[0], "01-dashboard");
    assert.ok(names.includes("38-analytics") && names.includes("40-paging-notification-channels"));
    assert.equal(call.landed.get("01-dashboard"), "/dashboard");
  }
});

test("the administrator's deliberate wrong password and bad invite token stay outside the role passes", () => {
  const adminList = source.slice(source.indexOf("const pages = ["), source.indexOf('console.log("dashboard pages'));
  const roleOnly = source.slice(source.indexOf("const ROLE_ONLY_PAGES = ["), source.indexOf("const SMOKE"));
  assert.ok(adminList.includes("01-dashboard") && roleOnly.includes("38-analytics"));
  assert.doesNotMatch(adminList + roleOnly, /00-login-error|00-invite-bad-token/);
});

test("every route the dashboard's role table gates has a role page", () => {
  // The table requiredRolesForPath reads: the nav entries and the routes
  // outside the nav, in frontend/components/Sidebar.tsx. Fails loudly when
  // that function's shape changes, so the reading here is updated with it.
  const sidebar = fs.readFileSync(path.join(here, "../frontend/components/Sidebar.tsx"), "utf8");
  const part = (from, to) => {
    const start = sidebar.indexOf(from);
    const end = sidebar.indexOf(to, start);
    assert.ok(start >= 0 && end > start, `Sidebar.tsx no longer has ${from} before ${to}`);
    return sidebar.slice(start, end);
  };
  const lookup = part("export function requiredRolesForPath(", "export function buildNavGroups(");
  const sources = lookup.slice(lookup.indexOf("= ["), lookup.indexOf("];"));
  assert.deepEqual(
    [...sources.matchAll(/\.\.\.\s*([\w.]+)/g)].map((m) => m[1]),
    ["buildNavGroups", "ROUTES_OUTSIDE_NAV"],
    "requiredRolesForPath reads another table",
  );
  const table =
    part("export function buildNavGroups(", "export function applyApprovalsBadge(") +
    part("const ROUTES_OUTSIDE_NAV", "export function requiredRolesForPath(");
  // Only string literal hrefs and written-out items can be read here.
  const hrefs = [...table.matchAll(/\bhref\s*:\s*(\S)/g)].map((m) => m[1]);
  assert.ok(
    hrefs.every((q) => q === '"' || q === "'" || q === "`"),
    "an href that is not a string literal",
  );
  assert.doesNotMatch(table.slice(table.indexOf("return [")), /\.\.\./, "nav items built by a spread");
  const routes = [...table.matchAll(/\bhref\s*:\s*(["'`])([^"'`]+)\1/g)].map((m) => m[2]);
  assert.ok(routes.length >= 15 && routes.every((r) => r.startsWith("/dashboard")), "route table not read");

  const lists =
    source.slice(source.indexOf("const pages = ["), source.indexOf('console.log("dashboard pages')) +
    source.slice(source.indexOf("const ROLE_ONLY_PAGES = ["), source.indexOf("const SMOKE"));
  const rolePaths = [...lists.matchAll(/\["[^"]+",\s*(?:ids\.\w+ && )?[`"](\/[^`"?#$]*)/g)].map((m) => m[1]);
  // A gated route no role page opens, with the reason; none today.
  const notOpened = new Map([]);
  const missing = routes.filter(
    (route) => !notOpened.has(route) && !rolePaths.some((p) => p === route || p.startsWith(`${route}/`)),
  );
  assert.deepEqual(missing, []);
});

test("the role passes' default users are the demo seed's", () => {
  const seed = fs.readFileSync(path.join(here, "seed_demo.py"), "utf8");
  for (const role of ["operator", "viewer"]) {
    const upper = role.toUpperCase();
    const email = source.match(new RegExp(`OPSMENDER_${upper}_EMAIL \\|\\| "([^"]+)"`))[1];
    const password = source.match(new RegExp(`OPSMENDER_${upper}_PASSWORD \\|\\| "([^"]+)"`))[1];
    assert.ok(seed.includes(`"${email}", "${password}", "${role}"`), `${role} default is not a seeded ${role}`);
  }
});

