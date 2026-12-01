// End-to-end walkthrough of the demo script in README.md, in a real browser.
// Prerequisites: backend on :8000 and `npm run dev` on :5173.
// Run:  npm run e2e            (uses Chrome at CHROME_PATH, default /usr/bin/google-chrome)
// Exit code 0 = every step passed. Screenshots go to E2E_SHOTS (default ../.screenshots/e2e).
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";

const UI = process.env.UI_URL ?? "http://localhost:5173";
const API = process.env.API_URL ?? "http://localhost:8000";
const SHOTS = process.env.E2E_SHOTS ?? new URL("../../.screenshots/e2e", import.meta.url).pathname;
const CHROME = process.env.CHROME_PATH ?? "/usr/bin/google-chrome";
const AI_WAIT_MS = 45_000;
// Real accounts from the database's users table, listed by the app for the login screen.
const demo = await (await fetch((process.env.API_URL ?? "http://localhost:8000") + "/auth/demo-accounts")).json();
const PASSWORD = process.env.DEMO_PASSWORD ?? demo.password;
const account = (role, station) => {
  const a = demo.staff.find((x) => x.role === role && (!station || x.station === station));
  if (!a) throw new Error(`no demo account for ${role}@${station}`);
  return a.email;
};
const CONTROLLER = account("controller");
const STAFF = account("ground_staff", "MAN");          // passenger service at Manchester (queue customer_service @ MAN)
const ENGINEER = account("engineer");
mkdirSync(SHOTS, { recursive: true });

const t0 = Date.now();
const errors = [];
let stepNo = 0;
const log = (msg) => console.log(`[${((Date.now() - t0) / 1000).toFixed(1).padStart(5)}s] ${msg}`);
async function step(name, fn) {
  stepNo += 1;
  const started = Date.now();
  try {
    await fn();
    log(`✔ ${stepNo}. ${name} (${((Date.now() - started) / 1000).toFixed(1)}s)`);
  } catch (e) {
    log(`✘ ${stepNo}. ${name}: ${e.message.split("\n")[0]}`);
    throw e;
  }
}
// Direct API calls (checks and setup) run as the controller, with that session's cookie.
let apiCookie = "";
const api = async (path, init) => {
  const r = await fetch(API + path, { ...init, headers: { "content-type": "application/json", cookie: apiCookie } });
  if (!r.ok) throw new Error(`${path} -> HTTP ${r.status}: ${await r.text()}`);
  return r.json();
};
async function apiLogin() {
  const r = await fetch(API + "/auth/login", { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ email: CONTROLLER, password: PASSWORD }) });
  if (!r.ok) throw new Error(`API login failed: HTTP ${r.status} ${await r.text()}`);
  apiCookie = r.headers.getSetCookie().map((c) => c.split(";")[0]).join("; ");
}

const browser = await chromium.launch({ executablePath: CHROME, headless: process.env.HEADED ? false : true });
// One browser context (= one signed-in session) per person.
const newCtx = () => browser.newContext({ viewport: { width: 1500, height: 950 } });
/** Sign a context in through the app's own API (same cookie the login page sets). */
async function signIn(ctx, email) {
  const r = await ctx.request.post(UI + "/api/auth/login", { data: { email, password: PASSWORD } });
  if (!r.ok()) throw new Error(`login ${email}: HTTP ${r.status()} ${await r.text()}`);
}
const page = async (name, ctx) => {
  const p = await ctx.newPage();
  p.on("console", (m) => { if (m.type() === "error" && !m.text().includes("favicon")) errors.push(`${name}: ${m.text()}`); });
  p.on("pageerror", (e) => errors.push(`${name} pageerror: ${e.message}`));
  return p;
};
const shot = (p, file, full = false) => p.screenshot({ path: `${SHOTS}/${file}`, fullPage: full });

/** Wait until the AI review of the open incident page is no longer pending (works with AI off too). */
async function waitForAiReview(p) {
  await p.getByText("AI reviewing").waitFor({ state: "detached", timeout: AI_WAIT_MS }).catch(() => {});
}

let exitCode = 0;
try {
  const health = await api("/health");
  log(`backend ok · AI provider: ${health.llm.provider} · database: ${health.persistence?.backend ?? "?"}`);
  await apiLogin();
  const adminCtx = await newCtx(), staffCtx = await newCtx(), techCtx = await newCtx(), travCtx = await newCtx();
  const admin = await page("admin", adminCtx);
  let staff;
  let railId, stormId;

  await step("Controller signs in on the login page", async () => {
    await admin.goto(UI + "/admin");                     // protected: redirects to the login page
    await admin.waitForURL(/\/login/);
    await admin.getByLabel("Email").fill(CONTROLLER);
    await admin.getByLabel("Password").fill(PASSWORD);
    await admin.getByRole("button", { name: "Sign in", exact: true }).click();
    await admin.waitForURL(/\/admin/, { timeout: 8000 });
    await admin.getByRole("button", { name: /^Account:/ }).waitFor({ timeout: 5000 });
  });

  await step("Reset simulation from the UI", async () => {
    await admin.goto(UI + "/admin/simulator");
    await admin.getByRole("button", { name: "Reset simulation" }).click();
    await admin.getByRole("button", { name: "Reset", exact: true }).click();
    await admin.waitForLoadState("load");
    await admin.waitForTimeout(1500);
    const incs = await api("/incidents");
    if (incs.length) throw new Error(`${incs.length} incidents left after reset`);
  });

  await step("Staff tab (ground staff @ Manchester) open before anything happens", async () => {
    await signIn(staffCtx, STAFF);
    staff = await page("staff", staffCtx);
    await staff.goto(UI + "/staff");
    await staff.getByText("No tasks for").waitFor({ timeout: 5000 });
  });

  await step("Run signal_fault_bhm_cre (SIG-204) from the simulator", async () => {
    await admin.locator("li", { hasText: "signal_fault_bhm_cre" }).getByRole("button", { name: "Run" }).click();
    await admin.getByText("plan.proposed").first().waitFor({ timeout: 10_000 });
  });

  await step("Board shows the incident awaiting decision; open it", async () => {
    await admin.goto(UI + "/admin");
    await admin.getByText("Needs your decision").waitFor({ timeout: 5000 });
    await admin.locator("a", { hasText: "Rail BHM-CRE" }).first().click();
    railId = admin.url().split("/").pop();
    await admin.getByRole("button", { name: /Approve & execute/ }).waitFor({ timeout: 5000 });
  });

  await step("AI review completes and options show confidence + trade-offs", async () => {
    await waitForAiReview(admin);
    const cards = await admin.getByText("Confidence", { exact: true }).count();
    if (cards < 2) throw new Error(`expected >= 2 option cards, saw ${cards}`);
    await shot(admin, "01-rail-options.png", true);
  });

  await step("Controller approves; execution tab shows tasks and notifications", async () => {
    await admin.getByRole("button", { name: /Approve & execute/ }).click();
    await admin.getByText("Travellers notified").waitFor({ timeout: 10_000 });
    await shot(admin, "02-rail-execution.png", true);
  });

  await step("Staff tab receives its rebooking task live (no reload) and acknowledges it", async () => {
    await staff.getByText(/Reroute partner|Rebook|Bus bridge/).first().waitFor({ timeout: 8000 });
    await shot(staff, "03-staff-live.png");
    await staff.getByRole("button", { name: "Acknowledge" }).first().click();
    await staff.getByText("acknowledged").first().waitFor({ timeout: 5000 });
  });

  await step("Technician reports a longer repair: system re-plans to v2", async () => {
    await signIn(techCtx, ENGINEER);
    const tech = await page("technician", techCtx);
    await tech.goto(UI + "/staff/technician");
    await tech.getByRole("button", { name: "Report new repair estimate" }).first().click();
    await tech.locator("input[type=number]").fill("270");
    await tech.locator("textarea").fill("Damaged cable found; replacement needed");
    await tech.getByRole("button", { name: "Send update" }).click();
    await tech.getByText("Estimate sent").waitFor({ timeout: 5000 });
    await admin.goto(`${UI}/admin/incidents/${railId}`);
    await admin.getByRole("button", { name: "v2" }).waitFor({ timeout: 10_000 });
    await admin.getByRole("button", { name: "Situation" }).click();
    await admin.getByText("What changed in v2").waitFor({ timeout: 5000 });
    await waitForAiReview(admin);
    await shot(admin, "04-replan-v2.png", true);
    await tech.close();
  });

  await step("Controller approves plan v2", async () => {
    await admin.getByRole("button", { name: /^Recovery options/ }).click();
    await admin.getByRole("button", { name: /Approve & execute/ }).click();
    await admin.getByText("Travellers notified").waitFor({ timeout: 10_000 });
  });

  await step("Traveller with alternatives signs in with booking reference + surname, picks one; booking updates", async () => {
    const notes = await api(`/incidents/${railId}/notifications?recipient_type=passenger&limit=1000`);
    const withOffers = notes.items.filter((n) => n.offer_ids.length);
    let pid = null;
    for (const n of withOffers) {
      const offers = await api(`/travellers/${n.recipient_id}/offers`);
      if (offers.some((o) => o.status === "open" && o.seats_available > 0)) { pid = n.recipient_id; break; }
    }
    if (!pid) throw new Error("no traveller with an open alternative");
    const info = await api(`/travellers/${pid}`);
    const trav = await page("traveller", travCtx);
    await trav.setViewportSize({ width: 600, height: 1100 });
    await trav.goto(`${UI}/login`);
    await trav.getByRole("button", { name: "Traveller", exact: true }).click();
    await trav.getByLabel("Booking reference").fill(info.bookings[0].id);
    await trav.getByLabel("Surname").fill(info.passenger.name.split(" ").pop());
    await trav.getByRole("button", { name: "Sign in", exact: true }).click();
    await trav.waitForURL(new RegExp(`/traveller/${pid}`), { timeout: 8000 });
    const choose = trav.locator("button:enabled").filter({ hasText: /Choose this|Elegir|Choisir|Auswählen|यह चुनें/ }).first();
    await choose.waitFor({ timeout: 5000 });
    await choose.click();
    await trav.getByText("self rebooked").waitFor({ timeout: 5000 });
    await shot(trav, "05-traveller-self-service.png", true);
    await trav.close();
  });

  await step("Run thunderstorm_lhr: forecast stays on watch until delays corroborate it, then P1 plan", async () => {
    await admin.goto(UI + "/admin/simulator");
    await admin.locator("li", { hasText: "thunderstorm_lhr" }).getByRole("button", { name: "Run" }).click();
    await admin.getByText("incident.watch").first().waitFor({ timeout: 8000 });
    // The scenario sends the corroborating delay report ~2 s later; poll the storm incident itself.
    let storm;
    for (let i = 0; i < 60; i++) {
      storm = (await api("/incidents")).find((x) => x.title.startsWith("Airport capacity reduced at LON"));
      if (storm?.state === "awaiting_approval") break;
      await admin.waitForTimeout(250);
    }
    if (!storm || storm.severity !== "P1" || storm.state !== "awaiting_approval") throw new Error(JSON.stringify(storm));
    const audit = (await api(`/incidents/${storm.id}/audit`)).map((a) => a.action);
    if (!audit.includes("watch") || !audit.includes("corroborated")) throw new Error(`no watch->corroborated: ${audit}`);
    stormId = storm.id;
  });

  await step("Storm plan covers the crew duty breach with a reserve crew; approve", async () => {
    await admin.goto(`${UI}/admin/incidents/${stormId}`);
    await waitForAiReview(admin);
    await admin.getByText("All crew duty-limit breaches covered").first().waitFor({ timeout: 5000 }).catch(async () => {
      // AI-written pros may phrase it differently: fall back to the metric.
      const plan = (await api(`/incidents/${stormId}`)).plans.at(-1);
      const rec = plan.options.find((o) => o.id === plan.recommended_option_id);
      if (rec.metrics.crew_breaches_resolved !== rec.metrics.crew_breaches_total) throw new Error("crew breach not covered");
    });
    await shot(admin, "06-storm-options.png", true);
    await admin.getByRole("button", { name: /Approve & execute/ }).click();
    await admin.getByText("Travellers notified").waitFor({ timeout: 10_000 });
  });

  await step("Signal restored; controller resolves the rail incident; audit trail complete", async () => {
    await api("/scenarios/signal_restored/run?speed=100&wait=true", { method: "POST" });
    await admin.goto(`${UI}/admin/incidents/${railId}`);
    await admin.getByRole("button", { name: "Execution" }).click();
    await admin.getByRole("button", { name: "Mark incident resolved" }).click();
    await admin.getByRole("button", { name: "Resolve", exact: true }).click();
    await admin.getByText("resolved").first().waitFor({ timeout: 5000 });
    await admin.getByRole("button", { name: "Audit trail" }).click();
    await admin.getByText("plan proposed", { exact: true }).first().waitFor({ timeout: 5000 });
    // The background AI review is audited only when an AI provider is configured.
    const expected = ["plan proposed", "approve", "executed", "replan triggered"];
    if (health.llm.provider !== "none") expected.push("ai review");
    for (const t of expected) {
      if (!(await admin.getByText(t, { exact: true }).count())) throw new Error(`audit missing '${t}'`);
    }
    await shot(admin, "07-audit.png", true);
  });

  await step("Reset again: every open tab returns to a clean day", async () => {
    await admin.goto(UI + "/admin/simulator");
    await admin.getByRole("button", { name: "Reset simulation" }).click();
    await admin.getByRole("button", { name: "Reset", exact: true }).click();
    await staff.waitForLoadState("load");
    await staff.waitForTimeout(1500);
    // A reset first flushes pending writes and restores the database baseline: with a distant database this can
    // take a minute or more after a full demo run, before tabs reload.
    await staff.getByText("No tasks for").waitFor({ timeout: 180_000 }).catch(async (e) => {
      await shot(staff, "fail-staff-after-reset.png", true).catch(() => {});
      throw e;
    });
    if ((await api("/incidents")).length) throw new Error("incidents left after reset");
  });

  if (errors.length) throw new Error(`browser console errors:\n  ${errors.join("\n  ")}`);
  const h = (await api("/health")).llm;
  log(`AI: ${h.calls} calls, ${h.failures} failures, ${h.failovers} via backup, last ${h.last_latency_s}s on ${h.last_provider_used}`);
  log(`ALL ${stepNo} STEPS PASSED · screenshots in ${SHOTS}`);
} catch (e) {
  exitCode = 1;
  if (errors.length) console.error("browser console errors:\n  " + errors.join("\n  "));
  console.error(e.message);
} finally {
  await browser.close();
  process.exit(exitCode);
}
