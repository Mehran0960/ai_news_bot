import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const source = await readFile(new URL("./worker.js", import.meta.url), "utf8");
const { default: worker } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));

function mockD1({ fail = false } = {}) {
  const rows = new Map();
  return {
    rows,
    prepare(sql) {
      assert.match(sql, /INSERT INTO affilio_conversion_events/);
      assert.match(sql, /ON CONFLICT \(conversion_id, status\) DO NOTHING/);
      return {
        bind(...values) {
          return {
            async run() {
              if (fail) throw new Error("storage unavailable");
              const [id, type, status, timestamp, affSub, payout, amount, items, receivedAt] = values;
              const key = id + ":" + status;
              if (rows.has(key)) return { success: true, meta: { changes: 0 } };
              rows.set(key, { id, type, status, timestamp, affSub, payout, amount, items, receivedAt });
              return { success: true, meta: { changes: 1 } };
            }
          };
        }
      };
    }
  };
}

function request(payload, token = "secret", headers = {}) {
  return new Request("https://example.workers.dev/postback/affilio", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "X-Affilio-Token": token,
      ...headers
    },
    body: JSON.stringify(payload)
  });
}

const base = {
  conversion_id: "conv-2026-1",
  type: "sale",
  status: "pending",
  timestamp: "2026-12-31T00:00:00Z",
  aff_sub: "oc_dkp-123456_telegram",
  payout: null,
  amount: 125000,
  items: [{ quantity: 1, price: 125000 }]
};

test("health exposes no account or configuration details", async () => {
  const response = await worker.fetch(new Request("https://example.workers.dev/health"), {});
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, service: "affilio-conversion-inbox" });
});

test("postback remains closed until Affilio token is installed", async () => {
  const response = await worker.fetch(request(base), { DB: mockD1() });
  assert.equal(response.status, 503);
  assert.equal((await response.json()).error, "postback_not_configured");
});

test("invalid token is rejected without storage", async () => {
  const DB = mockD1();
  const response = await worker.fetch(request(base, "wrong"), { DB, AFFILIO_POSTBACK_TOKEN: "secret" });
  assert.equal(response.status, 401);
  assert.equal(DB.rows.size, 0);
});

test("invalid payloads are rejected", async () => {
  const DB = mockD1();
  const cases = [
    { ...base, aff_sub: "bad sub id" },
    { ...base, status: "approved", payout: null },
    { ...base, status: "declined", payout: 100 },
    { ...base, items: [{ quantity: 0, price: 100 }] }
  ];
  for (const payload of cases) {
    const response = await worker.fetch(request(payload), { DB, AFFILIO_POSTBACK_TOKEN: "secret" });
    assert.equal(response.status, 400);
  }
  assert.equal(DB.rows.size, 0);
});

test("pending, approved and declined events are stored idempotently", async () => {
  const DB = mockD1();
  const send = async (status, payout) => worker.fetch(
    request({ ...base, status, payout }),
    { DB, AFFILIO_POSTBACK_TOKEN: "secret" }
  );
  const pending = await send("pending", null);
  assert.equal(pending.status, 202);
  const duplicate = await send("pending", null);
  assert.equal(duplicate.status, 200);
  assert.equal((await duplicate.json()).duplicate, true);
  assert.equal((await send("approved", 18000)).status, 202);
  assert.equal((await send("declined", 0)).status, 202);
  assert.equal(DB.rows.size, 3);
  assert.equal(DB.rows.get("conv-2026-1:approved").payout, 18000);
  assert.equal(DB.rows.get("conv-2026-1:approved").affSub, "oc_dkp-123456_telegram");
});

test("persistence failure returns retryable 503", async () => {
  const response = await worker.fetch(request(base), { DB: mockD1({ fail: true }), AFFILIO_POSTBACK_TOKEN: "secret" });
  assert.equal(response.status, 503);
});

test("only POST is accepted on the postback route", async () => {
  const response = await worker.fetch(new Request("https://example.workers.dev/postback/affilio"), {
    DB: mockD1(), AFFILIO_POSTBACK_TOKEN: "secret"
  });
  assert.equal(response.status, 405);
  assert.equal(response.headers.get("allow"), "POST");
});
