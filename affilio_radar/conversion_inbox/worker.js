const MAX_BODY_BYTES = 65_536;
const encoder = new TextEncoder();
const VALID_TYPES = new Set(["sale", "lead", "action"]);
const VALID_STATUSES = new Set(["pending", "approved", "declined"]);
const AFF_SUB_PATTERN = /^[A-Za-z0-9_-]{1,255}$/;
const CONVERSION_ID_PATTERN = /^[A-Za-z0-9._:-]{1,128}$/;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store, private",
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer"
    }
  });
}

function constantTimeEqual(expected, provided) {
  const left = encoder.encode(String(expected || ""));
  const right = encoder.encode(String(provided || ""));
  const length = Math.max(left.length, right.length);
  let difference = left.length ^ right.length;
  for (let i = 0; i < length; i++) {
    difference |= (left[i] || 0) ^ (right[i] || 0);
  }
  return left.length > 0 && difference === 0;
}

function validMoney(value, nullable = false) {
  return (nullable && value === null) ||
    (Number.isSafeInteger(value) && value >= 0);
}

function validatePayload(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return { error: "invalid_payload" };
  }

  const conversionId = String(payload.conversion_id || "").trim();
  const type = String(payload.type || "").trim();
  const status = String(payload.status || "").trim();
  const timestamp = String(payload.timestamp || "").trim();

  if (!CONVERSION_ID_PATTERN.test(conversionId) ||
      !VALID_TYPES.has(type) ||
      !VALID_STATUSES.has(status) ||
      !timestamp.endsWith("Z") ||
      !Number.isFinite(Date.parse(timestamp))) {
    return { error: "invalid_conversion_fields" };
  }

  const payout = payload.payout;
  if (!validMoney(payout, true)) return { error: "invalid_payout" };
  if (status === "approved" && payout === null) return { error: "approved_payout_required" };
  if (status === "declined" && payout !== 0) return { error: "declined_payout_must_be_zero" };

  if (type === "sale" && !validMoney(payload.amount)) {
    return { error: "invalid_sale_amount" };
  }

  const affSub = payload.aff_sub == null ? "" : String(payload.aff_sub);
  if (affSub && !AFF_SUB_PATTERN.test(affSub)) return { error: "invalid_aff_sub" };

  const items = [];
  if (type === "sale" && payload.items != null) {
    if (!Array.isArray(payload.items) || payload.items.length > 100) {
      return { error: "invalid_sale_items" };
    }
    for (const item of payload.items) {
      if (!item || !Number.isSafeInteger(item.quantity) || item.quantity < 1 ||
          !validMoney(item.price)) {
        return { error: "invalid_sale_item" };
      }
      items.push({ quantity: item.quantity, price: item.price });
    }
  }

  return {
    value: {
      conversionId,
      type,
      status,
      timestamp,
      affSub: affSub || null,
      payout,
      amount: type === "sale" ? payload.amount : null,
      items
    }
  };
}

async function receivePostback(request, env) {
  if (!env.AFFILIO_POSTBACK_TOKEN) {
    return json({ ok: false, error: "postback_not_configured" }, 503);
  }
  if (!env.DB || typeof env.DB.prepare !== "function") {
    return json({ ok: false, error: "conversion_store_unavailable" }, 503);
  }
  if (!String(request.headers.get("content-type") || "").toLowerCase().includes("application/json")) {
    return json({ ok: false, error: "content_type_must_be_json" }, 415);
  }

  const declaredLength = Number(request.headers.get("content-length") || 0);
  if (Number.isFinite(declaredLength) && declaredLength > MAX_BODY_BYTES) {
    return json({ ok: false, error: "payload_too_large" }, 413);
  }

  const supplied = request.headers.get("X-Affilio-Token") || "";
  if (!constantTimeEqual(env.AFFILIO_POSTBACK_TOKEN, supplied)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }

  let payload;
  try {
    const raw = await request.arrayBuffer();
    if (raw.byteLength > MAX_BODY_BYTES) return json({ ok: false, error: "payload_too_large" }, 413);
    payload = JSON.parse(new TextDecoder().decode(raw));
  } catch {
    return json({ ok: false, error: "invalid_json" }, 400);
  }

  const validated = validatePayload(payload);
  if (validated.error) return json({ ok: false, error: validated.error }, 400);
  const event = validated.value;
  const receivedAt = new Date().toISOString();

  try {
    const result = await env.DB.prepare(
      `INSERT INTO affilio_conversion_events (
        conversion_id, event_type, status, event_timestamp, aff_sub,
        payout_toman, amount_toman, items_json, received_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT (conversion_id, status) DO NOTHING`
    ).bind(
      event.conversionId,
      event.type,
      event.status,
      event.timestamp,
      event.affSub,
      event.payout,
      event.amount,
      JSON.stringify(event.items),
      receivedAt
    ).run();

    if (result?.success === false) throw new Error("D1 rejected conversion event");
    const changes = Number(result?.meta?.changes);
    if (!Number.isFinite(changes)) throw new Error("D1 affected-row count unavailable");
    const duplicate = changes === 0;
    return json({ ok: true, accepted: true, duplicate }, duplicate ? 200 : 202);
  } catch {
    // A non-2xx response makes Affilio retry instead of losing the conversion.
    return json({ ok: false, error: "conversion_persistence_failed" }, 503);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health" && (request.method === "GET" || request.method === "HEAD")) {
      return json({ ok: true, service: "affilio-conversion-inbox" });
    }
    if (url.pathname !== "/postback/affilio") return new Response("Not found", { status: 404 });
    if (request.method !== "POST") {
      return new Response("Method not allowed", {
        status: 405,
        headers: { "Allow": "POST", "cache-control": "no-store" }
      });
    }
    return receivePostback(request, env);
  }
};
