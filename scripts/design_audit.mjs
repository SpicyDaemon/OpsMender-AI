// Design-audit harness for the OpsMender dashboard.
//
// Drives a real Chromium (Playwright) through every operator-facing route at
// desktop/tablet/mobile viewports in dark + light themes, runs axe-core
// (WCAG 2.1 AA) on each page, records console errors and horizontal
// overflow, and writes screenshots + a machine-readable results file.
//
// After the administrator's pages, an Operator pass and a Viewer pass sign
// in as those roles and open the same dashboard pages, plus a few only they
// open (ROLE_ONLY_PAGES), at one desktop viewport (no screenshots, no axe).
// Once signed in, a pass reads the signed-in user (GET /auth/me through the
// page's own session) and requires the expected role, no pending password
// change and no pending MFA enrolment. A refused request is an answer of 401
// or 403 while a role's page loads, from the app: the base URL's origin, the
// origin the sign-in was sent to (the built frontend's API origin), and the
// same port on localhost, 127.0.0.1 or [::1]. HTTP requests of every method
// count, and so does a WebSocket whose handshake is answered 401 or 403. The
// summary lists each by role, page, method, path (no query string) and
// status, and it fails the gate. A page the role guard keeps from the role
// is listed as access denied, and must not make a refused request either.
// Not covered: 404 and 5xx answers; third-party origins; a WebSocket closed
// after it was accepted (Playwright gives no close code); and an answer that
// arrives after the page has settled (at most about 9 s after it was
// opened), which the next page's navigation cuts off.
//
// This is the harness behind docs/DESIGN_AUDIT_2026-07-03.md. Re-run it after
// remediation work; the exit code is the pass/fail gate:
//   exit 0  →  at least one page captured; 0 axe-critical violations, 0
//              axe-serious violations, no unexpected console errors, no
//              accessibility-checker failures, no capture failures, no
//              refused requests in the role passes and no role failures
//   exit 1  →  anything above found (details in .design-audit/results.json)
// A page that needs a record the environment doesn't have is listed as NOT
// RUN; it doesn't fail the gate, but it isn't counted as checked either. A
// role whose sign-in is answered 401 (no such user, wrong password) is NOT
// RUN in the same sense. A role failure fails the gate: any other sign-in
// that does not reach the dashboard (a 5xx, a 429, no answer, a timeout); a
// role that signed in but is not the expected role, must change its
// password or set up MFA, or is asked for an MFA code; a read of the
// signed-in user that fails or takes over 10 s; and a role page that ends
// anywhere but its own path (or where the administrator's desktop pass
// ended for that page, unless that is a sign-in page), for example on
// /login after the session ended half way.
//
// Setup (one-time):   cd frontend && npm install    (playwright + axe-core are frontend devDeps)
// Run (full):         node scripts/design_audit.mjs
// Run (smoke):        node scripts/design_audit.mjs --smoke      # login page only
// Env:
//   OPSMENDER_BASE_URL  default http://localhost:8000
//   OPSMENDER_EMAIL     default admin            (seeded demo admin)
//   OPSMENDER_PASSWORD  default admin123
//   OPSMENDER_OPERATOR_EMAIL, OPSMENDER_OPERATOR_PASSWORD
//                       default john@example.com (seeded demo operator)
//   OPSMENDER_VIEWER_EMAIL, OPSMENDER_VIEWER_PASSWORD
//                       default sam@example.com  (seeded demo viewer)
//
// Output: .design-audit/shots/<viewport-theme>/<page>.png
//         .design-audit/results.json
//         .design-audit/summary.txt (same table as stdout)

import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";

// Resolve deps from frontend/node_modules explicitly so this works even where
// the scripts/node_modules symlink doesn't materialize (core.symlinks=false).
const require = createRequire(new URL("../frontend/node_modules/", import.meta.url));
const { chromium } = require("playwright");

function readDotEnv() {
  const envPath = path.resolve(".env");
  if (!fs.existsSync(envPath)) return {};
  return Object.fromEntries(
    fs
      .readFileSync(envPath, "utf8")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith("#") && line.includes("="))
      .map((line) => {
        const i = line.indexOf("=");
        return [line.slice(0, i), line.slice(i + 1)];
      }),
  );
}

const DOTENV = readDotEnv();
const BASE = process.env.OPSMENDER_BASE_URL || "http://localhost:8000";
const EMAIL =
  process.env.OPSMENDER_EMAIL ||
  DOTENV.OPSMENDER_BOOTSTRAP_ADMIN_EMAIL ||
  "admin";
const PASSWORD =
  process.env.OPSMENDER_PASSWORD ||
  DOTENV.OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD ||
  "admin123";
// The lower roles of the role passes; the defaults are the demo seed's users
// (scripts/seed_demo.py).
const ROLE_USERS = [
  {
    role: "operator",
    email: process.env.OPSMENDER_OPERATOR_EMAIL || "john@example.com",
    password: process.env.OPSMENDER_OPERATOR_PASSWORD || "john123",
  },
  {
    role: "viewer",
    email: process.env.OPSMENDER_VIEWER_EMAIL || "sam@example.com",
    password: process.env.OPSMENDER_VIEWER_PASSWORD || "sam123",
  },
];
// How long a role pass waits for its read of the signed-in user.
const ME_TIMEOUT_MS = 10000;
// Pages only the role passes open, after the administrator's list: a page
// the route table in frontend/components/Sidebar.tsx gates that the list
// misses, and the Paging Notifications sub-tabs, opened by their button.
const ROLE_ONLY_PAGES = [
  ["38-analytics", "/dashboard/analytics"],
  ["39-paging-routing-summary", "/dashboard/paging/notifications", "Routing Summary"],
  ["40-paging-notification-channels", "/dashboard/paging/notifications", "Notification Channels"],
];
const SMOKE = process.argv.includes("--smoke");

const OUT = path.resolve(".design-audit");
const SHOTS = path.join(OUT, "shots");
const AXE_SRC = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");

// Console errors that are part of a deliberately-exercised error state and
// must NOT fail the gate (keyed by capture name).
const EXPECTED_ERROR_PAGES = new Set([
  "00-invite-bad-token", // 400 from the bogus invite token we visit on purpose
  "00-login-error", // 401 from the wrong-password submission we make on purpose
]);

const results = [];

const slug = (s) => s.replace(/[^a-z0-9]+/gi, "-").replace(/^-|-$/g, "").toLowerCase();

async function settle(page, ms = 900) {
  await page.waitForLoadState("domcontentloaded").catch(() => {});
  await page.waitForLoadState("networkidle", { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(ms);
}

async function capture(page, dir, name, { runAxe = true, errBuf } = {}) {
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${slug(name)}.png`);
  const dims = await page.evaluate(() => ({
    scrollH: document.documentElement.scrollHeight,
    innerH: window.innerHeight,
    scrollW: document.documentElement.scrollWidth,
    innerW: window.innerWidth,
    title: document.title,
  }));
  const fullPage = dims.scrollH > dims.innerH + 80 && dims.scrollH <= 3400;
  await page.screenshot({ path: file, fullPage }).catch(() => {});

  let axe = null;
  if (runAxe) {
    try {
      await page.evaluate((src) => {
        if (!window.axe) {
          const s = document.createElement("script");
          s.textContent = src;
          document.head.appendChild(s);
        }
      }, AXE_SRC);
      axe = await page.evaluate(async () => {
        const res = await window.axe.run(document, {
          runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa"] },
          resultTypes: ["violations"],
        });
        return res.violations.map((v) => ({
          id: v.id,
          impact: v.impact,
          help: v.help,
          nodes: v.nodes.length,
          sample: v.nodes.slice(0, 2).map((n) => n.html.slice(0, 160)),
        }));
      });
    } catch (e) {
      axe = [{ id: "axe-failed", impact: "critical", help: String(e).slice(0, 120), nodes: 1 }];
    }
  }

  results.push({
    name,
    shot: path.relative(OUT, file),
    url: page.url(),
    title: dims.title,
    overflowX: dims.scrollW > dims.innerW + 2,
    consoleErrors: errBuf ? errBuf.splice(0) : [],
    expectedErrors: EXPECTED_ERROR_PAGES.has(name),
    axe,
  });
  process.stdout.write(`  ✓ ${name}\n`);
}

// A page whose record id is missing is not captured; record it so the gate
// lists it as NOT RUN instead of dropping it silently.
function notRun(dir, name) {
  results.push({ name, viewport: path.basename(dir), shot: null, url: null, notRun: "missing record id" });
  console.log(`  - ${name}: NOT RUN (missing record id)`);
}

function wireConsole(page, buf) {
  page.on("console", (m) => {
    if (m.type() === "error") buf.push(m.text().slice(0, 300));
  });
  page.on("pageerror", (e) => buf.push("pageerror: " + String(e).slice(0, 300)));
}

async function login(page, email = EMAIL, password = PASSWORD) {
  await page.goto(`${BASE}/login`);
  await settle(page, 400);
  await page.fill('input[type="email"], input[name="email"], input[autocomplete*="username"]', email);
  await page.fill('input[type="password"]', password);
  await page.click('button[type="submit"]');
  await page.waitForURL("**/dashboard**", { timeout: 15000 });
  await settle(page);
}

// ---------------------------------------------------------------- role passes
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

// The app an address belongs to: its scheme (ws as http), its host (every
// loopback name as one) and its port.
function appKey(address) {
  const url = new URL(address);
  const scheme = url.protocol.replace(/^ws/, "http");
  const host = LOOPBACK.has(url.hostname) ? "loopback" : url.hostname;
  return `${scheme}//${host}:${url.port || (scheme === "https:" ? "443" : "80")}`;
}

// A request the app refused to the signed-in role: an answer of 401 or 403,
// to a request of any method or a WebSocket handshake, from one of the app's
// addresses (`appKeys`) while one of the role's pages loads. Only the page,
// method, path (no query string) and status are kept. Any other answer
// (400, 404, 5xx) is not a refused request; the role passes do not judge it.
function refusedRequest(pageName, { method, url, status }, appKeys) {
  if (!pageName || (status !== 401 && status !== 403)) return null;
  if (!appKeys.has(appKey(url))) return null;
  return { page: pageName, method, path: new URL(url).pathname, status };
}

// Where the dashboard sends someone who is not signed in, or who is and
// cannot use it yet.
const SIGN_IN_STATES = {
  "/login": "signed out",
  "/password-change-required": "must change its password",
  "/mfa-setup": "must set up MFA",
  "/mfa-challenge": "asked for an MFA code",
};

// The path each page of the administrator's desktop dark pass ended on, so
// a redirect the administrator takes too is not a role page left early.
function adminLandings(list) {
  return new Map(
    list
      .filter((p) => p.shot && p.url && p.shot.includes("desktop-dark"))
      .map((p) => [p.name, new URL(p.url).pathname]),
  );
}

// One role signs in and opens every page of `pageList`, at one desktop
// viewport, without screenshots or axe. The page's own role guard decides
// what the role sees; a page it keeps from the role is listed as access
// denied, and must not make a refused request on the way either. Requests
// made while signing in are not recorded. A role whose sign-in is answered
// 401 (credentials this environment does not have) is NOT RUN; any other
// sign-in that does not reach the dashboard (an error, a 429, no answer) is
// a role failure, as is a role that signs in as anything but itself, ready
// to use the dashboard, and a page that ends elsewhere than its own path or
// where the administrator's pass ended for it (never a sign-in page).
async function rolePass(browser, { role, email, password }, pageList, landings = new Map()) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "dark" });
  const page = await context.newPage();
  let current = null;
  let apiBase = BASE;
  let signInStatus = null;
  const appKeys = new Set([appKey(BASE)]);
  const refused = [];
  const record = (answer) => {
    const request = refusedRequest(current, answer, appKeys);
    if (request) refused.push(request);
  };
  page.on("response", (response) => {
    const answer = { method: response.request().method(), url: response.url(), status: response.status() };
    // The sign-in goes to the app's API, wherever the frontend was built to
    // send it; that address belongs to the app too.
    const sent = new URL(answer.url);
    if (!current && answer.method === "POST" && sent.pathname.endsWith("/auth/login")) {
      apiBase = sent.origin + sent.pathname.slice(0, -"/auth/login".length);
      appKeys.add(appKey(apiBase));
      signInStatus = answer.status;
    }
    record(answer);
  });
  page.on("websocket", (socket) => {
    socket.on("socketerror", (error) => {
      const status = Number((String(error).match(/Unexpected response code: (\d{3})/) || [])[1]);
      record({ method: "WEBSOCKET", url: socket.url(), status });
    });
  });
  const roleFailure = async (state) => {
    await context.close();
    results.push({ role, name: "sign-in", shot: null, url: null, roleFailure: state });
    console.log(`  ✗ ${role}: NOT SIGNED IN AS EXPECTED (${state})`);
  };
  console.log(`${role} pass (desktop dark):`);
  try {
    await login(page, email, password);
  } catch (e) {
    const state = SIGN_IN_STATES[new URL(page.url()).pathname];
    if (state && state !== SIGN_IN_STATES["/login"]) return roleFailure(state);
    if (signInStatus !== 401) {
      const cause = String(e).split("\n")[0].slice(0, 120);
      return roleFailure(
        signInStatus === null
          ? `no answer to the sign-in: ${cause}`
          : `sign-in answered ${signInStatus} and did not reach the dashboard: ${cause}`,
      );
    }
    await context.close();
    results.push({ role, name: "sign-in", shot: null, url: null, notRun: "role sign-in not available" });
    console.log(`  - ${role}: NOT RUN (role sign-in not available)`);
    return;
  }
  const me = await page.evaluate(
    async ({ url, ms }) => {
      try {
        const headers = { Authorization: `Bearer ${localStorage.getItem("opsmender_token")}` };
        const res = await fetch(url, { headers, signal: AbortSignal.timeout(ms) });
        return { status: res.status, user: res.ok ? await res.json() : null };
      } catch (e) {
        return { status: 0, error: String(e).slice(0, 120), user: null };
      }
    },
    { url: `${apiBase}/auth/me`, ms: ME_TIMEOUT_MS },
  );
  const user = me.user;
  if (!user) return roleFailure(`could not read the signed-in user, ${me.error || `status ${me.status}`}`);
  if (user.role !== role) return roleFailure(`signed in as ${user.role}`);
  if (user.must_change_password) return roleFailure(SIGN_IN_STATES["/password-change-required"]);
  if (user.mfa_enrollment_required) return roleFailure(SIGN_IN_STATES["/mfa-setup"]);
  for (const [name, url, tab] of pageList) {
    if (!url) {
      results.push({ role, name, shot: null, url: null, notRun: "missing record id" });
      console.log(`  - ${name}: NOT RUN (missing record id)`);
      continue;
    }
    const pagePath = url.split(/[?#]/)[0];
    current = name;
    try {
      await page.goto(`${BASE}${url}`);
      await settle(page);
      const at = new URL(page.url()).pathname;
      const landedLikeAdmin = at === landings.get(name) && !SIGN_IN_STATES[at];
      if (at !== pagePath && !landedLikeAdmin) {
        const notReached = `ended on ${at}${SIGN_IN_STATES[at] ? `: ${SIGN_IN_STATES[at]}` : ""}`;
        results.push({ role, name, shot: null, url: pagePath, notReached, refused: refused.splice(0) });
        console.log(`  ✗ ${name}: NOT REACHED (${notReached})`);
        continue;
      }
      const accessDenied = (await page.getByRole("heading", { name: "Access denied" }).count()) > 0;
      if (tab && !accessDenied) {
        // The tab bar comes first; a panel may link to the same tab below it.
        await page.getByRole("button", { name: tab, exact: true }).first().click({ timeout: 5000 });
        await settle(page);
      }
      results.push({ role, name, shot: null, url: pagePath, accessDenied, refused: refused.splice(0) });
      console.log(`  ✓ ${name}${accessDenied ? " (access denied)" : ""}`);
    } catch (e) {
      results.push({ role, name, shot: null, url: pagePath, error: String(e).slice(0, 200), refused: refused.splice(0) });
      console.log(`  ✗ ${name}: ${e}`);
    }
  }
  await context.close();
}

const browser = await chromium.launch();

// ---------------------------------------------------------------- desktop dark
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "dark" });
const page = await ctx.newPage();
const errBuf = [];
wireConsole(page, errBuf);

const dDark = path.join(SHOTS, "desktop-dark");

console.log("auth pages:");
await page.goto(`${BASE}/login`);
await settle(page);
await capture(page, dDark, "00-login", { errBuf });

if (SMOKE) {
  fs.mkdirSync(OUT, { recursive: true });
  fs.writeFileSync(path.join(OUT, "results.json"), JSON.stringify(results, null, 1));
  await browser.close();
  console.log("SMOKE OK");
  process.exit(0);
}

await page.goto(`${BASE}/register`);
await settle(page);
await capture(page, dDark, "00-register", { errBuf });

await page.goto(`${BASE}/password-reset`);
await settle(page);
await capture(page, dDark, "00-password-reset", { errBuf });

await page.goto(`${BASE}/invite?token=bogus-token-for-error-state`);
await settle(page);
await capture(page, dDark, "00-invite-bad-token", { errBuf });

// Deliberate wrong-password submission to exercise the login error state.
console.log("logging in…");
await page.goto(`${BASE}/login`);
await settle(page, 400);
await page.fill('input[type="email"], input[name="email"], input[autocomplete*="username"]', EMAIL);
await page.fill('input[type="password"]', "definitely-wrong");
await page.click('button[type="submit"]');
await page
  .waitForFunction(() => {
    const button = document.querySelector('button[type="submit"]');
    return button && !button.disabled;
  }, { timeout: 60000 })
  .catch(() => {});
await settle(page, 400);
await capture(page, dDark, "00-login-error", { errBuf, runAxe: false });

await page.fill('input[type="password"]', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL("**/dashboard**", { timeout: 60000 });
await settle(page);

// Fetch real record ids so detail pages render actual data, not error states.
const ids = await page.evaluate(async () => {
  const t = localStorage.getItem("opsmender_token");
  const h = { Authorization: `Bearer ${t}` };
  const g = async (u) => {
    try {
      return await (await fetch(u, { headers: h })).json();
    } catch {
      return null;
    }
  };
  const inc = await g("/incidents?limit=20");
  const ses = await g("/sessions?limit=10");
  const sla = await g("/sla-targets");
  const usr = await g("/auth/users");
  const resolved = (inc?.items || []).find((i) => i.status === "resolved");
  return {
    incident: inc?.items?.[0]?.id || null,
    resolvedIncident: resolved?.id || inc?.items?.[0]?.id || null,
    session: ses?.items?.[0]?.id || null,
    slaTarget: sla?.items?.[0]?.id || null,
    user: usr?.items?.[0]?.id || usr?.users?.[0]?.id || null,
  };
});
console.log("ids:", JSON.stringify(ids));

const pages = [
  ["01-dashboard", "/dashboard"],
  ["02-incidents", "/dashboard/incidents"],
  ["03-incident-detail", ids.incident && `/dashboard/incidents/detail?id=${ids.incident}`],
  ["04-postmortem", ids.resolvedIncident && `/dashboard/incidents/postmortem?id=${ids.resolvedIncident}`],
  ["05-session-detail", ids.session && `/dashboard/sessions/detail?id=${ids.session}`],
  ["06-orchestration", "/dashboard/orchestration"],
  ["07-approvals", "/dashboard/approvals"],
  ["08-activity", "/dashboard/activity"],
  ["11-models", "/dashboard/models"],
  ["12-mcp-servers", "/dashboard/mcp-servers"],
  ["13-skills", "/dashboard/skills"],
  ["14-memories", "/dashboard/memories"],
  ["15-integrations", "/dashboard/integrations"],
  ["17-reliability", "/dashboard/reliability"],
  ["18-reliability-detail", ids.slaTarget && `/dashboard/reliability/detail?id=${ids.slaTarget}`],
  ["19-reports", "/dashboard/reports"],
  ["21-paging-teams", "/dashboard/paging/teams"],
  ["22-paging-rosters", "/dashboard/paging/rosters"],
  ["23-paging-escalation-chains", "/dashboard/paging/escalation-chains"],
  ["24-paging-services", "/dashboard/paging/services"],
  ["26-paging-maintenance-windows", "/dashboard/paging/maintenance-windows"],
  ["28-paging-notifications", "/dashboard/paging/notifications"],
  ["30-on-call-schedule", "/dashboard/on-call-schedule"],
  ["31-inbox", "/dashboard/notifications"],
  ["32-notification-preferences", "/dashboard/notifications/preferences"],
  ["33-people", "/dashboard/people"],
  ["34-people-detail", ids.user && `/dashboard/people/detail?id=${ids.user}`],
  ["35-config", "/dashboard/config"],
  ["36-profile", "/dashboard/settings/profile"],
  // A signed action link (M1-99) that is not valid; a signed-in person sees why.
  ["37-action-link-invalid", "/actions/confirm#token=bogus-token-for-error-state"],
];

console.log("dashboard pages (desktop dark):");
for (const [name, url] of pages) {
  if (!url) {
    notRun(dDark, name);
    continue;
  }
  try {
    await page.goto(`${BASE}${url}`);
    await settle(page);
    await capture(page, dDark, name, { errBuf });
  } catch (e) {
    results.push({ name, shot: null, url, error: String(e).slice(0, 200) });
    console.log(`  ✗ ${name}: ${e}`);
  }
}

// ------------------------------------------------------------- interactions
console.log("interaction states:");
const dInt = path.join(SHOTS, "interactions");

await page.goto(`${BASE}/dashboard/incidents?new=1`);
await settle(page);
await capture(page, dInt, "incident-new-dialog", { errBuf });

await page.goto(`${BASE}/dashboard`);
await settle(page, 500);
const bell = page
  .locator('button:has(svg.lucide-bell), [aria-label*="otification"], [aria-label*="nbox"]')
  .first();
if (await bell.count()) {
  await bell.click().catch(() => {});
  await page.waitForTimeout(700);
  await capture(page, dInt, "bell-popover", { errBuf, runAxe: false });
  await page.keyboard.press("Escape");
}

await page.goto(`${BASE}/dashboard`);
await settle(page, 500);
for (let i = 0; i < 6; i++) await page.keyboard.press("Tab");
await capture(page, dInt, "focus-after-6-tabs", { errBuf, runAxe: false });

// ---------------------------------------------------------------- light theme
console.log("light theme:");
const dLight = path.join(SHOTS, "desktop-light");
await page.evaluate(() => localStorage.setItem("opsmender:theme", "light"));
for (const [name, url] of [
  ["01-dashboard", "/dashboard"],
  ["02-incidents", "/dashboard/incidents"],
  ["03-incident-detail", ids.incident && `/dashboard/incidents/detail?id=${ids.incident}`],
  ["05-session-detail", ids.session && `/dashboard/sessions/detail?id=${ids.session}`],
  ["30-on-call-schedule", "/dashboard/on-call-schedule"],
  ["11-models", "/dashboard/models"],
  ["36-profile", "/dashboard/settings/profile"],
  ["00-login-light", "/login"],
]) {
  if (!url) {
    notRun(dLight, name);
    continue;
  }
  await page.goto(`${BASE}${url}`);
  await settle(page);
  await capture(page, dLight, name, { errBuf });
}
await page.evaluate(() => localStorage.setItem("opsmender:theme", "system")).catch(() => {});
await ctx.close();

// -------------------------------------------------------------------- mobile
console.log("mobile 390x844:");
const mctx = await browser.newContext({
  viewport: { width: 390, height: 844 },
  colorScheme: "dark",
  isMobile: true,
  hasTouch: true,
  deviceScaleFactor: 2,
});
const mpage = await mctx.newPage();
const mErr = [];
wireConsole(mpage, mErr);
await login(mpage);

const dMob = path.join(SHOTS, "mobile-dark");
for (const [name, url] of [
  ["00-login", "/login"],
  ["01-dashboard", "/dashboard"],
  ["02-incidents", "/dashboard/incidents"],
  ["03-incident-detail", ids.incident && `/dashboard/incidents/detail?id=${ids.incident}`],
  ["05-session-detail", ids.session && `/dashboard/sessions/detail?id=${ids.session}`],
  ["07-approvals", "/dashboard/approvals"],
  ["22-paging-rosters", "/dashboard/paging/rosters"],
  ["30-on-call-schedule", "/dashboard/on-call-schedule"],
  ["33-people", "/dashboard/people"],
  ["36-profile", "/dashboard/settings/profile"],
  ["11-models", "/dashboard/models"],
]) {
  if (!url) {
    notRun(dMob, name);
    continue;
  }
  await mpage.goto(`${BASE}${url}`);
  await settle(mpage);
  await capture(mpage, dMob, name, { errBuf: mErr });
}
await mctx.close();

// -------------------------------------------------------------------- tablet
console.log("tablet 834x1112:");
const tctx = await browser.newContext({ viewport: { width: 834, height: 1112 }, colorScheme: "dark" });
const tpage = await tctx.newPage();
await login(tpage);
const dTab = path.join(SHOTS, "tablet-dark");
for (const [name, url] of [
  ["01-dashboard", "/dashboard"],
  ["02-incidents", "/dashboard/incidents"],
  ["30-on-call-schedule", "/dashboard/on-call-schedule"],
]) {
  await tpage.goto(`${BASE}${url}`);
  await settle(tpage);
  await capture(tpage, dTab, name, { runAxe: true });
}
await tctx.close();

const rolePages = [...pages, ...ROLE_ONLY_PAGES];
const landings = adminLandings(results);
for (const user of ROLE_USERS) await rolePass(browser, user, rolePages, landings);
await browser.close();

// ------------------------------------------------------------------- results
fs.mkdirSync(OUT, { recursive: true });
fs.writeFileSync(path.join(OUT, "results.json"), JSON.stringify(results, null, 1));

let criticals = 0;
let serious = 0;
let unexpectedErrors = 0;
let checkerFailures = 0;
let captureFailures = 0;
let captured = 0;
let notRunPages = 0;
let notRunRolePages = 0;
let rolePagesChecked = 0;
let roleFailures = 0;
const rolesNotRun = [];
const refused = [];
const lines = [];
for (const p of results) {
  const where = p.role || p.viewport;
  const label = (p.shot || (where ? `${where}/${p.name}` : p.name) || "?").padEnd(52);
  for (const r of p.refused || []) refused.push(`${p.role.padEnd(9)} ${r.page.padEnd(32)} ${r.method} ${r.path} ${r.status}`);
  if (p.notRun) {
    if (p.notRun === "role sign-in not available") rolesNotRun.push(p.role);
    else {
      notRunPages += 1;
      if (p.role) notRunRolePages += 1;
    }
    lines.push(`${label} NOT RUN (${p.notRun})`);
    continue;
  }
  if (p.roleFailure) {
    roleFailures += 1;
    lines.push(`${label} NOT SIGNED IN AS EXPECTED (${p.roleFailure})`);
    continue;
  }
  if (p.notReached) {
    roleFailures += 1;
    lines.push(`${label} NOT REACHED (${p.notReached})`);
    continue;
  }
  if (p.error) {
    captureFailures += 1;
    lines.push(`${label} CAPTURE FAILED: ${p.error}`);
    continue;
  }
  if (p.role) {
    rolePagesChecked += 1;
    lines.push(`${label} ${p.accessDenied ? "access denied" : "opened"} refused=${(p.refused || []).length}`);
    continue;
  }
  captured += 1;
  const failedChecks = (p.axe || []).filter((v) => v.id === "axe-failed").length;
  const ax = (p.axe || []).filter((v) => v.id !== "axe-failed");
  const c = ax.filter((v) => v.impact === "critical").reduce((n, v) => n + v.nodes, 0);
  const s = ax.filter((v) => v.impact === "serious").reduce((n, v) => n + v.nodes, 0);
  const errs = p.expectedErrors ? 0 : (p.consoleErrors || []).length;
  criticals += c;
  serious += s;
  unexpectedErrors += errs;
  checkerFailures += failedChecks;
  lines.push(
    `${label} critical=${c} serious=${s} consoleErrors=${errs} overflowX=${p.overflowX ? "YES" : "no"}` +
      (failedChecks ? " CHECKER FAILED" : ""),
  );
}
const passed =
  captured > 0 &&
  criticals === 0 &&
  serious === 0 &&
  unexpectedErrors === 0 &&
  checkerFailures === 0 &&
  captureFailures === 0 &&
  refused.length === 0 &&
  roleFailures === 0;
const summary = [
  ...lines,
  "",
  ...(refused.length ? ["REFUSED REQUESTS (role, page, method, path, status):", ...refused, ""] : []),
  `TOTAL pages captured:       ${captured}`,
  `TOTAL axe critical nodes:   ${criticals}`,
  `TOTAL axe serious nodes:    ${serious}`,
  `TOTAL unexpected console errors: ${unexpectedErrors}`,
  `TOTAL checker failures:     ${checkerFailures}`,
  `TOTAL capture failures:     ${captureFailures}`,
  `NOT RUN (missing record id): ${notRunPages} (administrator ${notRunPages - notRunRolePages}, role passes ${notRunRolePages})`,
  `TOTAL role pages checked:   ${rolePagesChecked}`,
  `TOTAL refused requests:     ${refused.length}`,
  `TOTAL role failures:        ${roleFailures}`,
  `NOT RUN (role sign-in not available): ${rolesNotRun.join(", ") || "none"}`,
  "",
  `GATE: ${passed ? "PASS" : "FAIL"}`,
].join("\n");
fs.writeFileSync(path.join(OUT, "summary.txt"), summary);
console.log("\n" + summary);
process.exit(passed ? 0 : 1);
