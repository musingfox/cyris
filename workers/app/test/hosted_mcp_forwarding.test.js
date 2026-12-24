import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import FORWARDING from "../src/hosted_forwarding.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import worker from "../src/hosted.js";
import { SETTING_UPSERT, seedTenant } from "../src/hosted_seed.js";
import { CATALOGS, translator } from "../src/hosted_settings.js";
import { tokenHash } from "../src/hosted_session.js";
import { MCP_FORWARDING_FLAG } from "../src/hosted_flags.js";
import { FORWARDING_TOOL } from "../src/hosted_mcp_forwarding.js";
import { SOURCE_TOOLS } from "../src/hosted_mcp_sources.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The tool that gives a reader's own AI tool their newsletter address and the steps to forward
// newsletters to it (ADR-0124), over the hosted Worker's real /mcp, the real registry and the real
// tenant objects. Flagship is a stand-in that answers the flag for the tenants in `flagged`.
const DOMAIN = "app.cyris.example";
const ORIGIN = "https://" + DOMAIN;
const INBOUND = "in.cyris.example";
const MODERN = "2026-07-28";
const ALPHA = "a".repeat(26);
const BRAVO = "b".repeat(26);
const t = translator("en");

let bound;
let ctx;
let logged;
let flagged;
let asked;

beforeEach(async () => {
  logged = [];
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    vi.spyOn(console, level).mockImplementation((...args) => logged.push(args));
  }
  flagged = new Set(["alpha", "bravo"]);
  asked = [];
  const FLAGS = {
    getBooleanValue: async (key, fallback, context) => (asked.push([key, context]), key === MCP_FORWARDING_FLAG && flagged.has(context.tenantId)),
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), FLAGS };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: crypto.randomUUID() + ".team.example",
    CYRIS_ACCESS_AUD: "AUD-MCP-FORWARDING",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    CYRIS_HOSTED_INBOUND_DOMAIN: INBOUND,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) {
    await registry.register(tenant);
    await seedTenant({
      db: bound.TENANT_DB.getByName(tenant),
      tenant,
      schemaSql: SCHEMA_SQL,
      hostedSchemaSql: HOSTED_SCHEMA_SQL,
      startingValues: STARTING_VALUES,
      seed: SEED,
      catalog: FEED_CATALOG,
      schedule: { times: ["08:00"], timeZone: "UTC" },
    });
  }
  await registry.rotateInboundAddress("alpha", { address: ALPHA });
  await registry.rotateInboundAddress("bravo", { address: BRAVO });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

const registrySql = () => bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql;
const db = (tenant) => bound.TENANT_DB.getByName(tenant);

async function fetchWorker(request) {
  const response = await worker.fetch(request, env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

async function issue(tenant, { marked = true } = {}) {
  const token = "cyris_mcp_" + btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  expect(tenantRegistry(env).issueMcpToken(tenant, await tokenHash(token)).refused).toBeUndefined();
  if (!marked) registrySql().exec("UPDATE mcp_tokens SET manages_sources = 0 WHERE tenant_id = ?", tenant);
  return token;
}

function post(body, { token, headers = {} } = {}) {
  const sent = new Headers({ "Content-Type": "application/json", Accept: "application/json", ...headers });
  if (token) sent.set("Authorization", "Bearer " + token);
  return fetchWorker(new Request(ORIGIN + "/mcp", { method: "POST", headers: sent, body: JSON.stringify(body) }));
}

// One request of the current revision, or, with era "legacy", of 2025-11-25.
function rpc(method, params, { token, era = "modern" }) {
  if (era === "legacy") return post({ jsonrpc: "2.0", id: 1, method, params }, { token, headers: { "MCP-Protocol-Version": "2025-11-25" } });
  const meta = { "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {} };
  const mirrored = { "MCP-Protocol-Version": MODERN, "Mcp-Method": method };
  if (method === "tools/call") mirrored["Mcp-Name"] = params.name;
  return post({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta: meta } }, { token, headers: mirrored });
}

async function call(token, args = {}, era = "modern") {
  const response = await rpc("tools/call", { name: FORWARDING_TOOL, arguments: args }, { token, era });
  const body = await response.json();
  return { status: response.status, body, result: body.result, text: body.result?.content?.[0]?.text ?? "" };
}
const names = async (token, era) => (await (await rpc("tools/list", {}, { token, era })).json()).result.tools.map((tool) => tool.name);
const toolOf = async (token, era) => (await (await rpc("tools/list", {}, { token, era })).json()).result.tools.find((tool) => tool.name === FORWARDING_TOOL);
const instructionsOf = async (token) => (await (await rpc("server/discover", {}, { token })).json()).result.instructions;

// One message as Email Routing hands it to email(), to `to`.
function message(to, { subject, body }) {
  const raw = [`From: Gmail Team <forwarding-noreply@google.com>`, `To: ${to}`, `Subject: ${subject}`, "Date: Tue, 01 Dec 2026 06:00:00 +0000", "Content-Type: text/plain; charset=utf-8", "", body, ""].join("\r\n");
  return { from: "forwarding-noreply@google.com", to, raw, rawSize: raw.length, headers: new Headers(), setReject() {}, async forward() {}, async reply() {} };
}

// Each provider's lines, as the answer gives them.
const PROVIDER_LINES = {
  gmail: ["mcp.forwarding_gmail_heading", "mcp.forwarding_gmail_add", "mcp.forwarding_gmail_verify", "mcp.forwarding_gmail_filter", "mcp.forwarding_gmail_notice"],
  outlook: ["mcp.forwarding_outlook_heading", "mcp.forwarding_outlook_rule", "mcp.forwarding_outlook_redirect", "mcp.forwarding_outlook_work"],
  icloud: ["mcp.forwarding_icloud_heading", "mcp.forwarding_icloud_rule", "mcp.forwarding_icloud_limits"],
};

describe.each(["modern", "legacy"])("the forwarding tool, flag on, by the %s protocol", (era) => {
  it("is listed after the five tools for a token that manages sources, read-only and saying when to use it", async () => {
    const token = await issue("alpha");
    const listed = await names(token, era);
    const tool = await toolOf(token, era);

    expect(listed).toEqual(["get_digest", "search_articles", ...SOURCE_TOOLS, FORWARDING_TOOL]);
    expect(tool.title).toBe(t("mcp.forwarding_title"));
    expect(tool.description).toBe(t("mcp.forwarding_description"));
    expect(tool.description).toMatch(/Use it when the reader/);
    expect(tool.description).toMatch(/only to set up/);
    expect(tool.inputSchema).toEqual({ type: "object", properties: {}, additionalProperties: false });
    expect(tool.annotations).toEqual({ readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false });
    expect(asked).toContainEqual([MCP_FORWARDING_FLAG, { tenantId: "alpha" }]);
  });

  it("answers the token's own tenant's address and the steps for Gmail, Outlook and iCloud, each led by the reminder to subscribe with the reader's own address", async () => {
    const answered = await call(await issue("alpha"), {}, era);
    const address = `${ALPHA}@${INBOUND}`;

    expect(answered.status).toBe(200);
    expect(answered.result.isError).toBe(false);
    expect(answered.text).toContain(t("mcp.forwarding_address", { address }));
    expect(answered.text).toContain(t("mcp.forwarding_private"));
    expect(answered.text).toContain(t("mcp.forwarding_later"));
    const at = (line) => answered.text.indexOf(line);
    for (const provider of FORWARDING.providers) {
      const [heading, ...steps] = PROVIDER_LINES[provider.id].map((key) => t(key));
      const reminder = t("mcp.forwarding_subscribe", { mailbox: t(`mcp.forwarding_${provider.id}_mailbox`) });
      expect(at(heading), provider.id).toBeGreaterThan(-1);
      expect(at(reminder), provider.id).toBeGreaterThan(at(heading));
      for (const step of steps) expect(at(step), provider.id).toBeGreaterThan(at(reminder));
      expect(answered.text).toContain(t("mcp.forwarding_help", { url: provider.help }));
    }
    expect(at(t("mcp.forwarding_gmail_heading"))).toBeLessThan(at(t("mcp.forwarding_outlook_heading")));
    expect(at(t("mcp.forwarding_outlook_heading"))).toBeLessThan(at(t("mcp.forwarding_icloud_heading")));
    // Outlook's step redirects, which keeps the sender; a work account's block is named.
    expect(t("mcp.forwarding_outlook_redirect")).toMatch(/Redirect to/);
    expect(t("mcp.forwarding_outlook_work")).toMatch(/work or school/);
    expect(t("mcp.forwarding_later")).toMatch(/after/);
  });

  it("is refused to a read-only token as a source tool is, and reads no address", async () => {
    const token = await issue("alpha", { marked: false });
    const reads = vi.spyOn(tenantRegistry(env), "inboundAddress");

    const answered = await call(token, {}, era);

    expect(await names(token, era)).toEqual(["get_digest", "search_articles"]);
    expect(answered.result.isError).toBe(true);
    expect(answered.text).toBe(t("mcp.forwarding_old_token"));
    expect(answered.text).not.toContain(ALPHA);
    expect(reads).not.toHaveBeenCalled();
  });
});

describe("the forwarding tool, flag off", () => {
  it.each(["modern", "legacy"])("is not listed and a call is an unknown tool, by the %s protocol, while the five tools are as they were", async (era) => {
    flagged.delete("alpha");
    const token = await issue("alpha");

    const answered = await call(token, {}, era);

    expect(await names(token, era)).toEqual(["get_digest", "search_articles", ...SOURCE_TOOLS]);
    expect(answered.result).toBeUndefined();
    expect(answered.body.error.message).toBe(`Unknown tool: ${FORWARDING_TOOL}`);
    expect(JSON.stringify(answered.body)).not.toContain(ALPHA);
  });

  it("is not listed and a call is refused on a Worker with no FLAGS binding", async () => {
    delete env.FLAGS;
    const token = await issue("alpha");

    const answered = await call(token);

    expect(await names(token)).toEqual(["get_digest", "search_articles", ...SOURCE_TOOLS]);
    expect(answered.body.error.message).toBe(`Unknown tool: ${FORWARDING_TOOL}`);
    expect(JSON.stringify(answered.body)).not.toContain(ALPHA);
  });

  it("leaves the instructions as they were, flag on or off", async () => {
    const token = await issue("alpha");
    const on = await instructionsOf(token);
    flagged.clear();

    expect(on).toBe(t("mcp.instructions") + " " + t("mcp.instructions_sources"));
    expect(await instructionsOf(token)).toBe(on);
  });
});

describe("whose address the tool answers", () => {
  it("is the token's own tenant's, never another's, whichever tenant is asked about", async () => {
    const bravo = await call(await issue("bravo"));
    const alpha = await call(await issue("alpha"), { tenant: "alpha" });

    expect(bravo.text).toContain(`${BRAVO}@${INBOUND}`);
    expect(bravo.text).not.toContain(ALPHA);
    // The tool takes no argument, so none can name another tenant.
    expect(alpha.result.isError).toBe(true);
    expect(alpha.text).toBe(t("mcp.forwarding_refused_argument", { name: "tenant" }));
    expect(alpha.text).not.toContain(ALPHA);
  });

  it("is none while the tenant has no address, which the answer says, with no steps", async () => {
    await tenantRegistry(env).revokeInboundAddress("bravo");
    const answered = await call(await issue("bravo"));

    expect(answered.result.isError).toBe(true);
    expect(answered.text).toBe(t("mcp.forwarding_no_address", { support: LEGAL.contacts.support }));
    for (const key of Object.values(PROVIDER_LINES).flat()) expect(answered.text).not.toContain(t(key));
  });

  it("is none while the Worker knows no inbound domain", async () => {
    delete env.CYRIS_HOSTED_INBOUND_DOMAIN;
    const answered = await call(await issue("alpha"));

    expect(answered.text).toBe(t("mcp.forwarding_no_address", { support: LEGAL.contacts.support }));
  });
});

describe("what the answer holds", () => {
  it("is to try again when the registry's address cannot be read, and the log holds the error's class alone", async () => {
    const token = await issue("alpha");
    vi.spyOn(tenantRegistry(env), "inboundAddress").mockImplementation(() => {
      throw new TypeError(`registry down near ${ALPHA}@${INBOUND}`);
    });

    const answered = await call(token);

    expect(answered.result.isError).toBe(true);
    expect(answered.text).toBe(t("mcp.forwarding_unreadable"));
    expect(logged).toContainEqual(["mcp get_forwarding_setup unreadable", { tenant: "alpha", error: "TypeError" }]);
    expect(JSON.stringify(logged)).not.toContain(ALPHA);
    expect(JSON.stringify(answered.body)).not.toContain(ALPHA);
  });

  it("is no mail, no verification link or code, and no token, even with Gmail's verification waiting", async () => {
    const token = await issue("alpha");
    await worker.email(
      message(`${ALPHA}@${INBOUND}`, {
        subject: "(#123456789) Gmail Forwarding Confirmation - Receive Mail from ana@example.com",
        body: "Confirmation code: 123456789\nhttps://mail-settings.google.com/mail/vf-secret-link-alpha",
      }),
    );
    const waiting = (await db("alpha").query("SELECT count(*) AS n FROM newsletters", [])).rows[0].n;
    expect(waiting).toBe(1);

    const answered = await call(token);
    const whole = JSON.stringify(answered.body);

    expect(answered.result.isError).toBe(false);
    for (const secret of ["123456789", "vf-secret-link-alpha", "mail-settings.google.com", "Gmail Forwarding Confirmation", "ana@example.com", token]) {
      expect(whole, secret).not.toContain(secret);
    }
    expect(JSON.stringify(logged)).not.toContain(ALPHA);
    expect(JSON.stringify(logged)).not.toContain(token);
  });
});

describe.each(Object.keys(CATALOGS))("the forwarding tool's words, in %s", (tag) => {
  it("are the tenant's language, and the description is within the ceiling the other tools keep", async () => {
    await db("alpha").query(SETTING_UPSERT, ["digest.output_language", JSON.stringify(tag), "2026-12-05T00:00:00+00:00"]);
    const tr = translator(tag);
    const token = await issue("alpha");
    const tool = await toolOf(token);
    const answered = await call(token);

    expect(tool.description).toBe(tr("mcp.forwarding_description"));
    expect(tool.description.length).toBeLessThanOrEqual({ en: 1100, "zh-Hant": 400 }[tag]);
    expect(answered.text).toContain(tr("mcp.forwarding_gmail_add"));
  });
});
