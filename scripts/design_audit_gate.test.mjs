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

// The role passes: the same code the audit runs, on a stand-in browser whose
// pages answer as `answers` says (page path to [method, url, status] rows).
const roleCode =
  source.slice(source.indexOf("async function settle("), source.indexOf("async function capture(")) +
  source.slice(source.indexOf("async function login("), source.indexOf("const browser = await chromium.launch();"));
assert.ok(roleCode.includes("function refusedRequest(") && roleCode.includes("async function rolePass("));

const BASE = "http://audit.example.test";

function roleRun({ signIn = true, answers = {}, denied = [] } = {}) {
  const handlers = [];
  const emit = (method, url, status) => {
    for (const handler of handlers) {
      handler({ status: () => status, url: () => url, request: () => ({ method: () => method }) });
    }
  };
  let at = null;
  const page = {
    on(event, handler) {
      if (event === "response") handlers.push(handler);
    },
    async goto(url) {
      at = url.slice(BASE.length).split("?")[0];
      // Signed out, the app's first look at the session is refused.
      if (at === "/login") emit("GET", `${BASE}/auth/me`, 401);
      for (const [method, where, status] of answers[at] || []) {
        emit(method, where.startsWith("http") ? where : `${BASE}${where}`, status);
      }
    },
    async fill() {},
    async click() {
      emit("POST", `${BASE}/auth/login`, signIn ? 200 : 401);
    },
    async waitForURL() {
      if (!signIn) throw new Error("TimeoutError: page.waitForURL");
    },
    async waitForLoadState() {},
    async waitForTimeout() {},
    getByRole(role, { name }) {
      const shown = role === "heading" && name === "Access denied" && denied.includes(at);
      return { count: async () => (shown ? 1 : 0) };
    },
  };
  const browser = {
    async newContext() {
      return { newPage: async () => page, close: async () => {} };
    },
  };
  const context = vm.createContext({
    BASE,
    EMAIL: "admin",
    PASSWORD: "controlled",
    URL,
    results: [],
    browser,
    console: { log() {} },
  });
  vm.runInContext(roleCode, context);
  return context;
}

async function rolePassResults(options, pages) {
  const context = roleRun(options);
  context.pages = pages;
  await vm.runInContext(
    'rolePass(browser, { role: "operator", email: "operator@example.test", password: "controlled" }, pages)',
    context,
  );
  return JSON.parse(JSON.stringify(context.results));
}

test("a 401 or 403 while a role's page loads is a refused request that fails the gate", async () => {
  const results = await rolePassResults(
    {
      answers: {
        "/dashboard/paging/services": [
          ["GET", "/integrations?limit=50&token=not-kept", 403],
          ["GET", "/services", 200],
        ],
        "/dashboard/activity": [["GET", "/audit/export.csv", 401]],
      },
    },
    [
      ["24-paging-services", "/dashboard/paging/services?tab=all"],
      ["08-activity", "/dashboard/activity"],
    ],
  );
  assert.deepEqual(results[0].refused, [{ page: "24-paging-services", method: "GET", path: "/integrations", status: 403 }]);
  assert.equal(results[0].url, "/dashboard/paging/services");
  assert.deepEqual(results[1].refused, [{ page: "08-activity", method: "GET", path: "/audit/export.csv", status: 401 }]);
  const { exitCode, summary } = runGate([...(await captured([])), ...results]);
  assert.equal(exitCode, 1);
  assert.match(summary, /operator\/24-paging-services +opened refused=1/);
  assert.match(summary, /operator +24-paging-services +GET \/integrations 403/);
  assert.match(summary, /operator +08-activity +GET \/audit\/export\.csv 401/);
  assert.match(summary, /TOTAL refused requests: +2/);
  assert.doesNotMatch(summary, /not-kept|limit=/);
});

test("404, 5xx, other origins and the signed-out sign-in are not refused requests", async () => {
  const results = await rolePassResults(
    {
      answers: {
        "/dashboard": [
          ["GET", "/incidents/missing", 404],
          ["GET", "/sla-summary", 500],
          ["GET", "https://elsewhere.example.test/avatar.png", 403],
        ],
      },
    },
    [["01-dashboard", "/dashboard"]],
  );
  assert.deepEqual(results[0].refused, []);
  const { exitCode, summary } = runGate([...(await captured([])), ...results]);
  assert.equal(exitCode, 0);
  assert.match(summary, /TOTAL role pages checked: +1/);
  assert.match(summary, /TOTAL refused requests: +0/);
});

test("a page the guard keeps from the role is listed as access denied and passes without a refused request", async () => {
  const results = await rolePassResults({ denied: ["/dashboard/config"] }, [
    ["35-config", "/dashboard/config"],
    ["34-people-detail", null],
  ]);
  assert.equal(results[0].accessDenied, true);
  const { exitCode, summary } = runGate([...(await captured([])), ...results]);
  assert.equal(exitCode, 0);
  assert.match(summary, /operator\/35-config +access denied refused=0/);
  assert.match(summary, /operator\/34-people-detail +NOT RUN \(missing record id\)/);
});

test("a role that cannot sign in is NOT RUN, its 401 is not a refused request, and a clean run passes", async () => {
  const results = await rolePassResults({ signIn: false }, [["01-dashboard", "/dashboard"]]);
  assert.deepEqual(results, [
    { role: "operator", name: "sign-in", shot: null, url: null, notRun: "role sign-in not available" },
  ]);
  const { exitCode, summary } = runGate([...(await captured([])), ...results]);
  assert.equal(exitCode, 0);
  assert.match(summary, /NOT RUN \(role sign-in not available\): operator/);
  assert.match(summary, /TOTAL role pages checked: +0/);
  assert.match(summary, /NOT RUN \(missing record id\): 0/);
});

test("the administrator's deliberate wrong password and bad invite token stay outside the role passes", () => {
  const roleList = source.slice(source.indexOf("const pages = ["), source.indexOf('console.log("dashboard pages'));
  assert.ok(roleList.includes("01-dashboard"));
  assert.doesNotMatch(roleList, /00-login-error|00-invite-bad-token/);
  assert.match(source, /rolePass\(browser, user, pages\)/);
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
