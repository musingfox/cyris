import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import worker from "../src/hosted.js";
import { SETTING_UPSERT, seedTenant } from "../src/hosted_seed.js";
import { MCP_LIST_TTL_MS } from "../src/hosted_mcp.js";
import { MAX_TOPIC } from "../src/hosted_mcp_prompts.js";
import { SOURCE_TOOLS } from "../src/hosted_mcp_sources.js";
import { translator } from "../src/hosted_settings.js";
import { tokenHash } from "../src/hosted_session.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The prompts of the hosted Worker's /mcp, over the real Worker entry, registry and tenant objects;
// only the runtime's waitUntil is a stand-in. A reader's AI tool lists them and fetches one filled in.
const ORIGIN = "https://app.cyris.example";
const MODERN = "2026-07-28";
const INVALID_PARAMS = -32602;
const HEADER_MISMATCH = -32020;
const TOPIC = "tide pools";
const en = translator("en");
const zh = translator("zh-Hant");

let bound;
let ctx;
let logged;

beforeEach(async () => {
  logged = [];
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    vi.spyOn(console, level).mockImplementation((...args) => logged.push(args));
  }
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace() };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: crypto.randomUUID() + ".team.example",
    CYRIS_ACCESS_AUD: "AUD-MCP-PROMPTS",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: "app.cyris.example",
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  await registry.register("alpha");
  await seedTenant({
    db: bound.TENANT_DB.getByName("alpha"),
    tenant: "alpha",
    schemaSql: SCHEMA_SQL,
    hostedSchemaSql: HOSTED_SCHEMA_SQL,
    startingValues: STARTING_VALUES,
    seed: SEED,
    catalog: FEED_CATALOG,
    schedule: { times: ["08:00"], timeZone: "UTC" },
  });
  await registry.invite("alpha", "ana@example.com");
});

afterEach(() => {
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

// A new token for alpha, marked as a token made now is, or unmarked as one from before ADR-0076 is.
async function issue({ marked = true } = {}) {
  const token = "cyris_mcp_" + btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  const made = tenantRegistry(env).issueMcpToken("alpha", await tokenHash(token));
  expect(made.refused).toBeUndefined();
  if (!marked) bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec("UPDATE mcp_tokens SET manages_sources = 0 WHERE tenant_id = ?", "alpha");
  return token;
}

async function post(body, { token, headers = {} } = {}) {
  const sent = new Headers({ "Content-Type": "application/json", Accept: "application/json", ...headers });
  if (token) sent.set("Authorization", "Bearer " + token);
  const response = await worker.fetch(new Request(ORIGIN + "/mcp", { method: "POST", headers: sent, body: JSON.stringify(body) }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

// One request of the current revision, or, with era "legacy", of 2025-11-25; the answer's status and body.
async function rpc(method, params, { token, era = "modern", headers = {} } = {}) {
  if (era === "legacy") {
    const response = await post({ jsonrpc: "2.0", id: 1, method, params }, { token, headers: { "MCP-Protocol-Version": "2025-11-25", ...headers } });
    return { status: response.status, ...(await response.json()) };
  }
  const meta = { "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {} };
  const mirrored = { "MCP-Protocol-Version": MODERN, "Mcp-Method": method };
  if (method === "prompts/get") mirrored["Mcp-Name"] = params.name;
  const response = await post({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta: meta } }, { token, headers: { ...mirrored, ...headers } });
  return { status: response.status, ...(await response.json()) };
}

const names = async (token, era) => (await rpc("prompts/list", {}, { token, era })).result.prompts.map((prompt) => prompt.name);
const get = (token, name, args, era) => rpc("prompts/get", args === undefined ? { name } : { name, arguments: args }, { token, era });
const saveLanguage = (tag) => bound.TENANT_DB.getByName("alpha").query(SETTING_UPSERT, ["interface.language", JSON.stringify(tag), "2026-12-05T00:00:00+00:00"]);

describe("the capability", () => {
  it("is advertised by initialize and by server/discover", async () => {
    const token = await issue();

    const initialized = await post({ jsonrpc: "2.0", id: 0, method: "initialize", params: { protocolVersion: "2025-11-25", capabilities: {} } }, { token });
    const discovered = await rpc("server/discover", {}, { token });

    expect((await initialized.json()).result.capabilities).toEqual({ tools: {}, prompts: {} });
    expect(discovered.result.capabilities).toEqual({ tools: {}, prompts: {} });
  });
});

describe.each(["modern", "legacy"])("prompts/list, by the %s protocol", (era) => {
  it("gives a token that manages sources whats_new, read_about with a required topic, and find_sources", async () => {
    const { result } = await rpc("prompts/list", {}, { token: await issue(), era });

    expect(result.prompts.map((prompt) => prompt.name)).toEqual(["whats_new", "read_about", "find_sources"]);
    const [whatsNew, readAbout, findSources] = result.prompts;
    expect(whatsNew).toEqual({ name: "whats_new", title: en("mcp.prompt_whats_new_title"), description: en("mcp.prompt_whats_new_description") });
    expect(readAbout).toEqual({
      name: "read_about",
      title: en("mcp.prompt_read_about_title"),
      description: en("mcp.prompt_read_about_description"),
      arguments: [{ name: "topic", description: en("mcp.prompt_read_about_topic"), required: true }],
    });
    expect(findSources).toEqual({ name: "find_sources", title: en("mcp.prompt_find_sources_title"), description: en("mcp.prompt_find_sources_description") });
  });

  it("gives a read-only token the two that read, and none that names a source tool", async () => {
    const token = await issue({ marked: false });
    const { result } = await rpc("prompts/list", {}, { token, era });

    expect(result.prompts.map((prompt) => prompt.name)).toEqual(["whats_new", "read_about"]);
    for (const tool of SOURCE_TOOLS) expect(JSON.stringify(result)).not.toContain(tool);
  });

  it("is worded in the tenant's interface language", async () => {
    await saveLanguage("zh-Hant");

    const { result } = await rpc("prompts/list", {}, { token: await issue(), era });

    expect(result.prompts.map((prompt) => prompt.title)).toEqual([zh("mcp.prompt_whats_new_title"), zh("mcp.prompt_read_about_title"), zh("mcp.prompt_find_sources_title")]);
    expect(result.prompts[1].arguments[0].description).toBe(zh("mcp.prompt_read_about_topic"));
    expect(result.prompts[0].title).not.toBe(en("mcp.prompt_whats_new_title"));
  });
});

describe("prompts/list's caching hint", () => {
  it("is private to the token on the current revision and absent on an earlier one", async () => {
    const token = await issue();

    const modern = (await rpc("prompts/list", {}, { token })).result;
    const legacy = (await rpc("prompts/list", {}, { token, era: "legacy" })).result;

    expect(modern).toMatchObject({ resultType: "complete", ttlMs: MCP_LIST_TTL_MS, cacheScope: "private" });
    expect(Object.keys(legacy)).toEqual(["prompts"]);
  });
});

describe.each(["modern", "legacy"])("prompts/get, by the %s protocol", (era) => {
  it.each([
    ["en", en],
    ["zh-Hant", zh],
  ])("answers each prompt as one user message in %s, with the topic put in", async (tag, t) => {
    await saveLanguage(tag);
    const token = await issue();

    const whatsNew = (await get(token, "whats_new", undefined, era)).result;
    const readAbout = (await get(token, "read_about", { topic: TOPIC }, era)).result;
    const findSources = (await get(token, "find_sources", {}, era)).result;

    const user = (text) => [{ role: "user", content: { type: "text", text } }];
    expect(whatsNew.messages).toEqual(user(t("mcp.prompt_whats_new_text")));
    expect(readAbout.messages).toEqual(user(t("mcp.prompt_read_about_text", { topic: TOPIC })));
    expect(findSources.messages).toEqual(user(t("mcp.prompt_find_sources_text")));
    expect(readAbout.messages[0].content.text).toContain(TOPIC);
    expect(readAbout.description).toBe(t("mcp.prompt_read_about_description"));
    if (era === "modern") expect(readAbout.resultType).toBe("complete");
    if (tag === "zh-Hant") expect(whatsNew.messages[0].content.text).not.toBe(en("mcp.prompt_whats_new_text"));
  });

  it("puts a topic in as text, not as message syntax", async () => {
    const topic = "{$topic} and {oops";

    const { result } = await get(await issue(), "read_about", { topic }, era);

    expect(result.messages[0].content.text).toBe(en("mcp.prompt_read_about_text", { topic }));
    expect(result.messages[0].content.text).toContain(topic);
  });

  it("refuses a name it has none of, with the invalid-params error", async () => {
    const refused = await get(await issue(), "delete_everything", {}, era);

    expect(refused.result).toBeUndefined();
    expect(refused.error.code).toBe(INVALID_PARAMS);
    expect(refused.error.message).toContain("delete_everything");
  });

  it.each([
    ["no arguments", undefined],
    ["an empty set", {}],
    ["a blank topic", { topic: "  " }],
    ["a topic that is not text", { topic: 7 }],
    ["another argument only", { subject: TOPIC }],
    ["an argument it does not take", { topic: TOPIC, surplus: "x" }],
    ["a topic past the most", { topic: "x".repeat(MAX_TOPIC + 1) }],
    ["arguments that are no object", [TOPIC]],
  ])("refuses read_about with %s, with the invalid-params error", async (_what, args) => {
    const refused = await get(await issue(), "read_about", args, era);

    expect(refused.result).toBeUndefined();
    expect(refused.error.code).toBe(INVALID_PARAMS);
  });

  it("takes a topic of the most characters", async () => {
    const { result } = await get(await issue(), "read_about", { topic: "x".repeat(MAX_TOPIC) }, era);

    expect(result.messages).toHaveLength(1);
  });

  it("does not know find_sources to a read-only token, as to a name it never had", async () => {
    const token = await issue({ marked: false });

    const hidden = await get(token, "find_sources", {}, era);
    const never = await get(token, "never_had", {}, era);

    expect(hidden.error.code).toBe(INVALID_PARAMS);
    expect(hidden.error.message.replace("find_sources", "")).toBe(never.error.message.replace("never_had", ""));
    for (const name of ["whats_new", "read_about"]) {
      const { result } = await get(token, name, name === "read_about" ? { topic: TOPIC } : {}, era);
      for (const tool of SOURCE_TOOLS) expect(result.messages[0].content.text).not.toContain(tool);
    }
  });
});

describe("prompts/get on the current revision", () => {
  it("checks the Mcp-Name header against the prompt named, which may be Base64-encoded", async () => {
    const token = await issue();

    const mismatched = await rpc("prompts/get", { name: "whats_new" }, { token, headers: { "Mcp-Name": "read_about" } });
    const encoded = await rpc("prompts/get", { name: "whats_new" }, { token, headers: { "Mcp-Name": "=?base64?" + btoa("whats_new") + "?=" } });

    expect([mismatched.status, mismatched.error.code]).toEqual([400, HEADER_MISMATCH]);
    expect(encoded.result.messages).toHaveLength(1);
  });
});

describe("the prompts' door", () => {
  it("is the tools' own: no token or a wrong one is the same 401", async () => {
    const strange = await post({ jsonrpc: "2.0", id: 1, method: "prompts/list" }, { headers: { "MCP-Protocol-Version": "2025-11-25" } });
    const wrong = await post({ jsonrpc: "2.0", id: 1, method: "prompts/list" }, { token: "cyris_mcp_" + "B".repeat(43), headers: { "MCP-Protocol-Version": "2025-11-25" } });

    expect(strange.status).toBe(401);
    expect(await wrong.text()).toBe(await strange.text());
  });

  it("is counted in the tenant's calls a minute, as the tools are", async () => {
    const token = await issue();
    const keys = [];
    env.MCP_LIMIT = { limit: async ({ key }) => (keys.push(key), { success: false }) };

    const limited = await rpc("prompts/list", {}, { token });

    expect([limited.status, keys]).toEqual([429, ["alpha"]]);
  });

  it("logs the prompt's name and the tenant, and no token or argument", async () => {
    const token = await issue();
    const topic = "a-topic-nobody-may-log";

    await get(token, "read_about", { topic });
    await get(token, "read_about", { topic: topic + "-refused", surplus: "x" });
    await get(token, "find_sources", { surplus: topic });
    await get(token, "unknown-" + topic);

    const text = JSON.stringify(logged);
    expect(text).toContain("mcp prompts/get");
    expect(text).not.toContain(topic);
    expect(text).not.toContain(token.slice("cyris_mcp_".length));
  });

  it("is not a tool: tools/list names no prompt, and a tool called by a prompt's name is unknown", async () => {
    const token = await issue();

    const tools = (await rpc("tools/list", {}, { token })).result.tools.map((tool) => tool.name);
    const called = await rpc("tools/call", { name: "whats_new", arguments: {} }, { token, headers: { "Mcp-Name": "whats_new" } });

    expect(tools).not.toContain("whats_new");
    expect(called.error.code).toBe(INVALID_PARAMS);
  });
});
