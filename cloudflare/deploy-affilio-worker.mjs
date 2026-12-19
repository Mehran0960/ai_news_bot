import { readFile } from "node:fs/promises";

const API_BASE = "https://api.cloudflare.com/client/v4";

function requiredMatch(source, pattern, label) {
  const match = source.match(pattern);
  if (!match) throw new Error("Missing " + label + " in cloudflare/wrangler.toml");
  return match[1];
}

async function cloudflareRequest(path, options = {}) {
  const token = String(process.env.CLOUDFLARE_API_TOKEN || "").trim();
  const response = await fetch(API_BASE + path, {
    ...options,
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/json",
      ...(options.headers || {})
    }
  });

  const text = await response.text();
  let payload;
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    throw new Error("Cloudflare API returned invalid JSON (HTTP " + response.status + ").");
  }

  if (!response.ok || payload.success !== true) {
    const details = Array.isArray(payload.errors)
      ? payload.errors.map((item) =>
          String(item.code || "") + " " + String(item.message || "")
        ).join("; ")
      : "";
    throw new Error(
      "Cloudflare API request failed (HTTP " + response.status + "): " + details
    );
  }
  return payload;
}

async function main() {
  if (!String(process.env.CLOUDFLARE_API_TOKEN || "").trim()) {
    throw new Error("CLOUDFLARE_API_TOKEN is required for a live deployment.");
  }

  const config = await readFile(new URL("./wrangler.toml", import.meta.url), "utf8");
  const source = await readFile(
    new URL("./affilio-minute-dispatcher.js", import.meta.url),
    "utf8"
  );

  const accountId = requiredMatch(
    config,
    /^account_id\s*=\s*["']([^"']+)["']/m,
    "account_id"
  );
  const scriptName = requiredMatch(
    config,
    /^name\s*=\s*["']([^"']+)["']/m,
    "Worker name"
  );
  const mainModule = requiredMatch(
    config,
    /^main\s*=\s*["']([^"']+)["']/m,
    "main module"
  );
  const compatibilityDate = requiredMatch(
    config,
    /^compatibility_date\s*=\s*["']([^"']+)["']/m,
    "compatibility_date"
  );

  const basePath = "/accounts/" + accountId + "/workers/scripts/" + scriptName;
  const versionsPayload = await cloudflareRequest(basePath + "/versions?per_page=1");
  const latestVersion = versionsPayload.result
    && versionsPayload.result.items
    && versionsPayload.result.items[0];

  if (!latestVersion || !latestVersion.id) {
    throw new Error("Could not locate the latest Worker version to inherit bindings from.");
  }

  const latestDetail = await cloudflareRequest(
    basePath + "/versions/" + latestVersion.id
  );
  const oldBindings = (((latestDetail.result || {}).resources || {}).bindings || []);

  // Preserve all existing Secret/Resource bindings without reading or exposing their values.
  const bindings = oldBindings
    .filter((binding) =>
      binding && binding.name && binding.name !== "OFFERCHIN_PUBLISHING_ENABLED"
    )
    .map((binding) => ({ type: "inherit", name: binding.name }));

  bindings.push({
    type: "plain_text",
    name: "OFFERCHIN_PUBLISHING_ENABLED",
    text: "false"
  });

  const metadata = {
    main_module: mainModule,
    compatibility_date: compatibilityDate,
    usage_model: "standard",
    bindings,
    annotations: {
      "workers/message": "Deploy version while preserving existing account Cron schedules."
    }
  };

  const form = new FormData();
  form.append(
    "metadata",
    new Blob([JSON.stringify(metadata)], { type: "application/json" }),
    "metadata.json"
  );
  form.append(
    mainModule,
    new Blob([source], { type: "application/javascript+module" }),
    mainModule
  );

  const uploaded = await cloudflareRequest(
    basePath + "/versions?bindings_inherit=strict",
    { method: "POST", body: form }
  );
  const version = uploaded.result || {};
  if (!version.id) throw new Error("Cloudflare did not return a Worker version id.");

  const deployed = await cloudflareRequest(basePath + "/deployments", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      strategy: "percentage",
      versions: [{ version_id: version.id, percentage: 100 }],
      annotations: {
        "workers/message":
          "Deployed " + scriptName + " through version API; existing Cron schedules preserved."
      }
    })
  });

  const deployment = deployed.result || {};
  console.log(JSON.stringify({
    worker: scriptName,
    version_id: version.id,
    version_number: version.number,
    deployment_id: deployment.id || null,
    inherited_bindings: bindings
      .filter((binding) => binding.type === "inherit")
      .map((binding) => binding.name),
    offerchin_publishing_enabled: false,
    cron_schedules_modified: false
  }, null, 2));
}

main().catch((error) => {
  console.error(
    "AFFILIO_WORKER_DEPLOY_FAILED: " +
    (error && error.message ? error.message : String(error))
  );
  process.exitCode = 1;
});
