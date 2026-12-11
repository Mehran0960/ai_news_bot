import { chromium } from "playwright";

const ORIGIN = "https://publisher.affilio.ir";
const REPORT_PAGES = ["/performance", "/performance/overview", "/performance/links", "/performance/products"];
const API_HOST = "api.affilio.ir";
const safeHeaders = (headers) => Object.fromEntries(
  Object.entries(headers || {}).filter(([k]) =>
    ["authorization", "accept", "x-csrf-token", "x-xsrf-token"].includes(k.toLowerCase())
  )
);
const n = (v) => Number.isFinite(Number(v)) ? Number(v) : 0;
const sum = (xs, key) => xs.reduce((a, x) => a + n(x?.[key]), 0);
const dataOf = (payload) => payload?.data ?? payload ?? {};

function summarizeDashboard(payload) {
  const d = dataOf(payload);
  const out = {};
  for (const metric of ["clicks", "conversions", "revenue"]) {
    const node = d?.[metric];
    if (!node || typeof node !== "object") continue;
    out[metric] = {
      total: n(node.total),
      breakdown: Array.isArray(node.breakdown)
        ? node.breakdown.map((x) => ({ type: String(x?.type ?? "unknown").slice(0, 60), value: n(x?.value) }))
        : []
    };
  }
  return out;
}

function summarizeLinks(payload) {
  const d = dataOf(payload);
  const rows = Array.isArray(d?.items) ? d.items : [];
  return {
    returned_rows: rows.length,
    reported_total_rows: n(d?.total),
    clicks: sum(rows, "click_count"),
    income_items: sum(rows, "income_items_count"),
    total_income: sum(rows, "total_income"),
    coverage_complete: typeof d?.total === "number" && !Boolean(d?.total_is_capped) && rows.length >= n(d?.total)
  };
}

function summarizeWallet(payload) {
  const d = dataOf(payload);
  return {
    finalized_income_amount: n(d?.finalized_income_amount),
    wallet_balance_amount: n(d?.wallet_balance_amount),
    days_until_next_invoice: n(d?.days_until_next_invoice)
  };
}

function dateDaysAgo(days) {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - days);
  return d.toISOString().slice(0, 10);
}
const today = () => new Date().toISOString().slice(0, 10);

async function main() {
  if (process.argv.includes("--self-test")) {
    const dash = summarizeDashboard({ data: { clicks: { total: 7, breakdown: [{ type: "x", value: 7 }] } } });
    const links = summarizeLinks({ data: { total: 1, items: [{ click_count: 7, income_items_count: 2, total_income: 120 }] } });
    const wallet = summarizeWallet({ data: { finalized_income_amount: 120, wallet_balance_amount: 90, days_until_next_invoice: 3 } });
    if (dash.clicks.total !== 7 || links.total_income !== 120 || wallet.finalized_income_amount !== 120) throw new Error("self_test_failed");
    console.log("AFFILIO_AGGREGATE_AUDIT_SELF_TEST=passed");
    return;
  }

  const username = process.env.AFFILIO_USER || "";
  const password = process.env.AFFILIO_PASS || "";
  if (!username || !password) throw new Error("missing_credentials");

  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ locale: "fa-IR", timezoneId: "Asia/Tehran" });
  const page = await context.newPage();
  const apiRequests = new Map();

  page.on("request", (req) => {
    let u;
    try { u = new URL(req.url()); } catch { return; }
    if (u.protocol !== "https:" || u.hostname !== API_HOST || req.method() !== "GET") return;
    if (!["/api/v1/dashboard/performance-by-link-type", "/api/v1/links/analytics", "/api/v1/users/me/wallet-summary"].includes(u.pathname)) return;
    const key = u.pathname;
    apiRequests.set(key, { url: req.url(), headers: safeHeaders(req.headers()) });
  });

  async function fetchJson(url, headers) {
    return await page.evaluate(async ({ url, headers }) => {
      const response = await fetch(url, { method: "GET", credentials: "include", headers });
      if (!response.ok) throw new Error("api_http_" + response.status);
      let payload;
      try { payload = await response.json(); } catch { throw new Error("api_json_parse_failed"); }
      if (payload?.success === false) throw new Error("api_report_rejected");
      return payload;
    }, { url, headers });
  }

  try {
    await page.goto(ORIGIN, { waitUntil: "domcontentloaded", timeout: 45000 });
    const user = page.locator('input[name="username"]');
    const pass = page.locator('input[name="password"]');
    if (await user.count().catch(() => 0)) {
      await user.fill(username);
      await pass.fill(password);
      await page.locator("form#kc-form-login").evaluate((form) => form.requestSubmit());
      await page.waitForURL((u) => u.protocol === "https:" && u.hostname === "publisher.affilio.ir", { timeout: 60000 }).catch(() => null);
    }
    await page.waitForLoadState("domcontentloaded", { timeout: 15000 }).catch(() => null);
    if (new URL(page.url()).hostname !== "publisher.affilio.ir" || await page.locator("form#kc-form-login").count().catch(() => 0)) {
      throw new Error("panel_login_not_confirmed");
    }

    for (const route of REPORT_PAGES) {
      await page.goto(ORIGIN + route, { waitUntil: "domcontentloaded", timeout: 30000 }).catch(() => null);
      await page.waitForLoadState("networkidle", { timeout: 12000 }).catch(() => null);
      await page.waitForTimeout(800);
    }

    const dashboardReq = apiRequests.get("/api/v1/dashboard/performance-by-link-type");
    const linksReq = apiRequests.get("/api/v1/links/analytics");
    const walletReq = apiRequests.get("/api/v1/users/me/wallet-summary");
    if (!dashboardReq || !linksReq) throw new Error("required_report_routes_not_observed");

    const walletSnapshot = walletReq ? summarizeWallet(await fetchJson(walletReq.url, walletReq.headers)) : null;
    if (!walletSnapshot) throw new Error("wallet_summary_route_not_observed");
    console.log(JSON.stringify({ source: "Affilio current wallet snapshot", wallet: walletSnapshot }));

    const ranges = [30, 90];
    for (const days of ranges) {
      const from = dateDaysAgo(days);
      const to = today();
      const dashboardUrl = new URL(dashboardReq.url);
      dashboardUrl.searchParams.set("from_", from);
      dashboardUrl.searchParams.set("to", to);
      const dashboard = await fetchJson(dashboardUrl.toString(), dashboardReq.headers);

      const linksUrl = new URL(linksReq.url);
      linksUrl.searchParams.set("from_", from);
      linksUrl.searchParams.set("to", to);
      linksUrl.searchParams.set("page", "1");
      linksUrl.searchParams.set("page_size", "100");
      linksUrl.searchParams.set("sort_order", "descending");

      const linksPayload = await fetchJson(linksUrl.toString(), linksReq.headers);
      const linksSummary = summarizeLinks(linksPayload);
      const linksData = dataOf(linksPayload);
      if (!Array.isArray(linksData?.items) || !Number.isFinite(Number(linksData?.total))) throw new Error("links_report_schema_unexpected");
      if (Object.keys(summarizeDashboard(dashboard)).length === 0) throw new Error("dashboard_report_schema_unexpected");
      const reportedRows = n(linksData?.total);
      const totalIsCapped = Boolean(linksData?.total_is_capped);
      const firstRows = Array.isArray(linksData?.items) ? linksData.items : [];
      let pages = firstRows.length ? 1 : 0;
      let rowCount = firstRows.length;
      let clicks = linksSummary.clicks, incomeItems = linksSummary.income_items, totalIncome = linksSummary.total_income;
      for (let p = 2; p <= 10 && rowCount < reportedRows; p++) {
        const next = new URL(linksUrl);
        next.searchParams.set("page", String(p));
        const payload = await fetchJson(next.toString(), linksReq.headers);
        const rows = dataOf(payload)?.items;
        if (!Array.isArray(rows) || !rows.length) break;
        pages++;
        rowCount += rows.length;
        clicks += sum(rows, "click_count");
        incomeItems += sum(rows, "income_items_count");
        totalIncome += sum(rows, "total_income");
      }
      console.log(JSON.stringify({
        source: "Affilio publisher panel",
        period_days: days,
        from,
        to,
        dashboard: summarizeDashboard(dashboard),
        links: {
          returned_rows: rowCount,
          reported_total_rows: reportedRows,
          total_is_capped: totalIsCapped,
          pages_read: pages,
          clicks,
          income_items: incomeItems,
          total_income: totalIncome,
          coverage_complete: !totalIsCapped && rowCount >= reportedRows
        },
        note: "Only aggregate metrics are emitted. No names, IDs, report rows, cookies, tokens, or personal profile fields are logged."
      }));
    }
  } finally {
    await context.close().catch(() => null);
    await browser.close().catch(() => null);
  }
}

main().catch((err) => {
  const code = String(err?.message || "unknown").replace(/[^a-z0-9_]/gi, "_").slice(0, 80);
  console.error("AFFILIO_AGGREGATE_AUDIT=failed:" + code);
  process.exitCode = 1;
});
