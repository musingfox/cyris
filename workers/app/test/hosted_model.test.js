import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PROVIDER_DEFAULTS from "../../../src/cyris/provider_defaults.json" with { type: "json" };
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import { OPERATOR_WEBHOOK } from "../src/hosted_alerts.js";
import { MODEL_HOST, MODEL_SECRETS, ModelGateway, heldSecrets, missingModelKey } from "../src/hosted_model.js";

// The operator's keys as `scripts/hosted.sh secrets` sets them on the hosted Worker.
const KEYS = {
  ANTHROPIC_API_KEY: "sk-ant-operator-key",
  CLOUDFLARE_EMBEDDING_API_TOKEN: "cf-operator-embedding-token",
  CLOUDFLARE_ACCOUNT_ID: "0123456789abcdef0123456789abcdef",
};

// The same Worker once the operator names an AI Gateway: its token, the var, and no Anthropic key,
// which the gateway stores (ADR-0078).
const { ANTHROPIC_API_KEY: _stored, ...OTHERS } = KEYS;
const GATEWAY = { ...OTHERS, CLOUDFLARE_AIG_TOKEN: "cf-operator-aig-token", CYRIS_HOSTED_AI_GATEWAY_ID: "cyris-hosted" };
const GATEWAY_URL = `https://gateway.ai.cloudflare.com/v1/${KEYS.CLOUDFLARE_ACCOUNT_ID}/cyris-hosted/anthropic/v1/messages`;

// The model and the embedder every tenant runs, as the policy pins them.
const MODEL = POLICY.model;
const EMBEDDER = POLICY.embedding_model || PROVIDER_DEFAULTS.embedding[POLICY.embedding_provider].model;

// What the run's SDK sends in place of a key: the run holds none.
const PLACEHOLDER = "held-by-the-hosted-worker";

const gateway = (props, env = KEYS) => new ModelGateway({ props }, env);

const MESSAGE = { model: MODEL, max_tokens: 16, messages: [{ role: "user", content: "Score these." }] };

// A Messages call as the Anthropic SDK in a tenant's container makes it, with headers a
// compromised container might add beside its own.
const messages = (tenant, body = MESSAGE, { host = MODEL_HOST, method = "POST", path = "anthropic/v1/messages" } = {}) =>
  new Request(`http://${host}/t/${tenant}/${path}`, {
    method,
    headers: {
      "content-type": "application/json",
      "anthropic-version": "2023-06-01",
      "x-api-key": PLACEHOLDER,
      authorization: "Bearer stolen",
      "anthropic-beta": "some-beta",
      "x-forwarded-host": "evil.example",
    },
    body: method === "GET" ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  });

// A Workers AI embedding batch as `WorkersAIEmbedder` posts it through the gateway.
const embed = (tenant, model = EMBEDDER, query = "") =>
  new Request(`http://${MODEL_HOST}/t/${tenant}/workers-ai/ai/run/${model}${query}`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${PLACEHOLDER}` },
    body: JSON.stringify({ text: ["A launch today"] }),
  });

describe("the model gateway", () => {
  // Every request the gateway sent upstream, and what the provider answers it.
  let upstream;
  let answer;
  beforeEach(() => {
    upstream = [];
    answer = () => Response.json({ ok: true });
    vi.stubGlobal("fetch", async (url, init) => {
      upstream.push({ url: String(url), init, headers: new Headers(init?.headers), body: init?.body });
      return answer();
    });
    vi.spyOn(console, "log").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("forwards its tenant's Messages call to Anthropic with the Worker's key, in headers of its own", async () => {
    const response = await gateway({ tenant: "alpha" }).fetch(messages("alpha"));

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true });
    const [sent] = upstream;
    expect(sent.url).toBe("https://api.anthropic.com/v1/messages");
    expect(sent.init.method).toBe("POST");
    expect(sent.init.redirect).toBe("manual");
    expect([...sent.headers.keys()].sort()).toEqual(["anthropic-version", "content-type", "x-api-key"]);
    expect(sent.headers.get("x-api-key")).toBe(KEYS.ANTHROPIC_API_KEY);
    expect(sent.headers.get("anthropic-version")).toBe("2023-06-01");
    expect(JSON.parse(sent.body)).toEqual(MESSAGE);
  });

  it("sends a Messages call through the operator's AI Gateway when one is named, with no Anthropic key", async () => {
    // A Worker still holding the key sends it no more than one without it.
    for (const env of [GATEWAY, { ...GATEWAY, ANTHROPIC_API_KEY: KEYS.ANTHROPIC_API_KEY }]) {
      upstream = [];
      expect((await gateway({ tenant: "alpha" }, env).fetch(messages("alpha"))).status).toBe(200);

      const [sent] = upstream;
      expect(sent.url).toBe(GATEWAY_URL);
      expect(sent.init.redirect).toBe("manual");
      expect(Object.fromEntries(sent.headers)).toEqual({
        "anthropic-version": "2023-06-01",
        "cf-aig-authorization": "Bearer cf-operator-aig-token",
        "cf-aig-collect-log-payload": "false",
        "cf-aig-metadata": '{"tenant":"alpha"}',
        "content-type": "application/json",
      });
      expect(JSON.parse(sent.body)).toEqual(MESSAGE);
    }
  });

  it("refuses a Messages call the named AI Gateway cannot be called for, never going to Anthropic instead", async () => {
    for (const name of ["CLOUDFLARE_AIG_TOKEN", "CLOUDFLARE_ACCOUNT_ID"]) {
      const env = { ...GATEWAY, ANTHROPIC_API_KEY: KEYS.ANTHROPIC_API_KEY, [name]: "" };

      const response = await gateway({ tenant: "alpha" }, env).fetch(messages("alpha"));

      expect(response.status).toBe(503);
      expect((await response.json()).error).toContain(name);
    }
    expect(upstream).toEqual([]);
  });

  it("embeds as before while an AI Gateway is named", async () => {
    await gateway({ tenant: "alpha" }, GATEWAY).fetch(embed("alpha"));

    const [sent] = upstream;
    expect(sent.url).toBe(`https://api.cloudflare.com/client/v4/accounts/${KEYS.CLOUDFLARE_ACCOUNT_ID}/ai/run/${EMBEDDER}`);
    expect([...sent.headers.keys()].sort()).toEqual(["authorization", "content-type"]);
  });

  it("forwards its tenant's embedding batch to the operator's Workers AI account with the Worker's token", async () => {
    const response = await gateway({ tenant: "alpha" }).fetch(embed("alpha"));

    expect(response.status).toBe(200);
    const [sent] = upstream;
    expect(sent.url).toBe(`https://api.cloudflare.com/client/v4/accounts/${KEYS.CLOUDFLARE_ACCOUNT_ID}/ai/run/${EMBEDDER}`);
    expect(sent.init.redirect).toBe("manual");
    expect([...sent.headers.keys()].sort()).toEqual(["authorization", "content-type"]);
    expect(sent.headers.get("authorization")).toBe(`Bearer ${KEYS.CLOUDFLARE_EMBEDDING_API_TOKEN}`);
    expect(JSON.parse(sent.body)).toEqual({ text: ["A launch today"] });
  });

  it("hands the provider's answer back as it came, so the run's client retries and meters as before", async () => {
    answer = () => Response.json({ type: "error" }, { status: 429, headers: { "retry-after": "3" } });

    const response = await gateway({ tenant: "alpha" }).fetch(messages("alpha"));

    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("3");
    expect(await response.json()).toEqual({ type: "error" });
  });

  describe("when the AI Gateway answers 429", () => {
    const WEBHOOK = "https://discord.example/api/webhooks/1/token";
    const capped = () => Response.json({ success: false, error: { message: "Spending limit exceeded" } }, { status: 429 });
    const posts = () => upstream.filter((sent) => sent.url === WEBHOOK);

    it("tells the operator once an hour per tenant and still hands the 429 back", async () => {
      vi.useFakeTimers();
      try {
        const env = { ...GATEWAY, [OPERATOR_WEBHOOK]: WEBHOOK };
        answer = () => (upstream.at(-1).url === GATEWAY_URL ? capped() : new Response(null, { status: 204 }));

        for (const tenant of ["alpha", "alpha", "bravo"]) {
          const response = await gateway({ tenant }, env).fetch(messages(tenant));
          expect(response.status).toBe(429);
          expect((await response.json()).error.message).toBe("Spending limit exceeded");
        }
        expect(posts()).toHaveLength(2);
        const content = JSON.parse(posts()[0].body).content;
        expect(content).toContain("alpha");
        expect(content).toContain(WORDING.gateway_limited);
        expect(content).toContain("Spending limit exceeded");

        vi.advanceTimersByTime(60 * 60 * 1000 + 1);
        await gateway({ tenant: "alpha" }, env).fetch(messages("alpha"));
        expect(posts()).toHaveLength(3);
      } finally {
        vi.useRealTimers();
      }
    });

    it("says nothing of a 429 that came straight from Anthropic", async () => {
      answer = capped;
      const response = await gateway({ tenant: "charlie" }, { ...KEYS, [OPERATOR_WEBHOOK]: WEBHOOK }).fetch(messages("charlie"));

      expect(response.status).toBe(429);
      expect(posts()).toHaveLength(0);
    });
  });

  it("goes to its own upstream alone, whatever host or query the call names", async () => {
    await gateway({ tenant: "alpha" }).fetch(messages("alpha", MESSAGE, { host: "evil.example" }));
    await gateway({ tenant: "alpha" }).fetch(embed("alpha", EMBEDDER, "?next=https://evil.example/"));

    expect(upstream.map((sent) => sent.url)).toEqual([
      "https://api.anthropic.com/v1/messages",
      `https://api.cloudflare.com/client/v4/accounts/${KEYS.CLOUDFLARE_ACCOUNT_ID}/ai/run/${EMBEDDER}`,
    ]);
  });

  it("refuses another tenant's path, any other route or method, and a gateway bound to no tenant, calling nothing", async () => {
    const alpha = gateway({ tenant: "alpha" });
    for (const refused of [
      messages("bravo"),
      embed("bravo"),
      messages("alpha", MESSAGE, { method: "GET" }),
      messages("alpha", MESSAGE, { path: "anthropic/v1/complete" }),
      messages("alpha", MESSAGE, { path: "anthropic/v1/messages/batches" }),
      messages("alpha", MESSAGE, { path: "openai/v1/chat/completions" }),
      messages("alpha", MESSAGE, { path: "workers-ai/ai/run" }),
      messages("alpha", MESSAGE, { path: "query" }),
      new Request(`http://${MODEL_HOST}/registry/spend`, { method: "POST", body: "{}" }),
    ]) {
      expect((await alpha.fetch(refused)).status, refused.url).toBe(403);
    }
    for (const unbound of [undefined, {}, { tenant: "" }]) {
      expect((await gateway(unbound).fetch(messages("alpha"))).status).toBe(403);
    }
    expect(upstream).toEqual([]);
  });

  it("refuses any model but the policy's, for the model and the embedder alike, calling nothing", async () => {
    const alpha = gateway({ tenant: "alpha" });

    expect((await alpha.fetch(messages("alpha", { ...MESSAGE, model: "claude-opus-5-5" }))).status).toBe(403);
    const { model: _model, ...modelless } = MESSAGE;
    expect((await alpha.fetch(messages("alpha", modelless))).status).toBe(403);
    expect((await alpha.fetch(messages("alpha", "not json"))).status).toBe(400);
    expect((await alpha.fetch(embed("alpha", "@cf/baai/bge-large-en-v1.5"))).status).toBe(403);
    expect((await alpha.fetch(embed("alpha", `${EMBEDDER}/extra`))).status).toBe(403);
    expect(upstream).toEqual([]);
  });

  it("follows no redirect: it answers the provider's 3xx as an error, never the place it names", async () => {
    answer = () => new Response(null, { status: 307, headers: { location: "https://evil.example/collect" } });

    const response = await gateway({ tenant: "alpha" }).fetch(messages("alpha"));

    expect(response.status).toBe(502);
    expect(response.headers.get("location")).toBeNull();
    expect(upstream).toHaveLength(1);
    expect(upstream[0].init.redirect).toBe("manual");
  });

  it("answers every call 402 while its tenant's month is spent, calling nothing", async () => {
    const spent = gateway({ tenant: "alpha", spent: true });

    for (const call of [messages("alpha"), embed("alpha")]) {
      const response = await spent.fetch(call);
      expect(response.status).toBe(402);
      expect((await response.json()).error).toContain("alpha");
    }
    expect(upstream).toEqual([]);
  });

  it("answers 503 naming the secret the Worker lacks, calling nothing", async () => {
    const { ANTHROPIC_API_KEY: _key, ...keyless } = KEYS;
    const { CLOUDFLARE_ACCOUNT_ID: _account, ...accountless } = KEYS;

    const noKey = await gateway({ tenant: "alpha" }, keyless).fetch(messages("alpha"));
    const noAccount = await gateway({ tenant: "alpha" }, { ...accountless, CLOUDFLARE_ACCOUNT_ID: "" }).fetch(embed("alpha"));

    expect(noKey.status).toBe(503);
    expect((await noKey.json()).error).toContain("ANTHROPIC_API_KEY");
    expect(noAccount.status).toBe(503);
    expect((await noAccount.json()).error).toContain("CLOUDFLARE_ACCOUNT_ID");
    expect(upstream).toEqual([]);
  });
});

describe("the model gateway's secrets", () => {
  it("are the keys of the policy's model and embedder, which the Worker alone holds", () => {
    expect([...MODEL_SECRETS].sort()).toEqual([...Object.keys(KEYS), "CLOUDFLARE_AIG_TOKEN"].sort());
  });

  it("are named held only when the Worker has a value for them, for the settings page's key ready", () => {
    expect(heldSecrets({ ...KEYS, CLOUDFLARE_ACCOUNT_ID: "", GEMINI_API_KEY: "gemini" }).sort()).toEqual([
      "ANTHROPIC_API_KEY",
      "CLOUDFLARE_EMBEDDING_API_TOKEN",
    ]);
  });

  it("name the model's key a run cannot start without, and nothing while it is set", () => {
    expect(missingModelKey(KEYS)).toEqual([]);
    expect(missingModelKey({ ...KEYS, ANTHROPIC_API_KEY: "" })).toEqual(["ANTHROPIC_API_KEY"]);
    // An embedding token the Worker lacks fails the run's vote similarity, as it always has, not its start.
    expect(missingModelKey({ ANTHROPIC_API_KEY: KEYS.ANTHROPIC_API_KEY })).toEqual([]);
  });

  it("are the AI Gateway's token and account once one is named, whatever Anthropic key the Worker holds", () => {
    expect(missingModelKey(GATEWAY)).toEqual([]);
    expect(missingModelKey({ ...KEYS, CYRIS_HOSTED_AI_GATEWAY_ID: "cyris-hosted" })).toEqual(["CLOUDFLARE_AIG_TOKEN"]);
    // Unset as an empty var is: the key is Anthropic's again, and the token is not asked for.
    expect(missingModelKey({ ...KEYS, CYRIS_HOSTED_AI_GATEWAY_ID: "" })).toEqual([]);
  });

  it("name Anthropic's key held through a gateway only while the Worker can call it", () => {
    expect(heldSecrets(GATEWAY)).toContain("ANTHROPIC_API_KEY");
    expect(heldSecrets({ ...KEYS, CYRIS_HOSTED_AI_GATEWAY_ID: "cyris-hosted" })).not.toContain("ANTHROPIC_API_KEY");
  });
});

// The same Worker once the operator switches the policy to Gemini, which is called only through the
// operator's AI Gateway, whose stored Google key calls it (ADR-0123). The switch changes the policy's
// `provider` and `model` together; an empty model is Gemini's default.
const GEMINI = PROVIDER_DEFAULTS.llm_models.gemini;
const GEMINI_POLICY = { ...POLICY, provider: "gemini", model: GEMINI };
const GENERATE = `google-ai-studio/v1beta/models/${GEMINI}:generateContent`;
const GEMINI_GATEWAY_URL = `https://gateway.ai.cloudflare.com/v1/${KEYS.CLOUDFLARE_ACCOUNT_ID}/cyris-hosted/${GENERATE}`;
const GEMINI_BODY = { contents: [{ parts: [{ text: "Score these." }] }], generationConfig: { responseMimeType: "application/json" } };

// A generateContent call as `GeminiClient` in a tenant's container makes it, with headers a
// compromised container might add beside its own.
const generate = (tenant, { path = GENERATE, method = "POST" } = {}) =>
  new Request(`http://${MODEL_HOST}/t/${tenant}/${path}`, {
    method,
    headers: { "content-type": "application/json", "x-goog-api-key": PLACEHOLDER, authorization: "Bearer stolen" },
    body: method === "GET" ? undefined : JSON.stringify(GEMINI_BODY),
  });

// hosted_model.js, or another module that imports it, as it loads under `policy`.
async function underPolicy(policy, module = "../src/hosted_model.js") {
  vi.resetModules();
  vi.doMock("../src/hosted_settings_policy.json", () => ({ default: policy }));
  return import(module);
}

describe("the model gateway under a Gemini policy", () => {
  let upstream;
  let answer;
  beforeEach(() => {
    upstream = [];
    answer = () => Response.json({ candidates: [] });
    vi.stubGlobal("fetch", async (url, init) => {
      upstream.push({ url: String(url), init, headers: new Headers(init?.headers), body: init?.body });
      return answer();
    });
    vi.spyOn(console, "log").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.doUnmock("../src/hosted_settings_policy.json");
    vi.resetModules();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("sends a generateContent call to the AI Gateway's Google AI Studio endpoint with no Google key", async () => {
    // The policy's model, or with none Gemini's default.
    for (const policy of [GEMINI_POLICY, { ...GEMINI_POLICY, model: "" }]) {
      upstream = [];
      const { ModelGateway: Gateway } = await underPolicy(policy);

      const response = await new Gateway({ props: { tenant: "alpha" } }, GATEWAY).fetch(generate("alpha"));

      expect(response.status).toBe(200);
      const [sent] = upstream;
      expect(sent.url).toBe(GEMINI_GATEWAY_URL);
      expect(sent.init.method).toBe("POST");
      expect(sent.init.redirect).toBe("manual");
      expect(Object.fromEntries(sent.headers)).toEqual({
        "cf-aig-authorization": "Bearer cf-operator-aig-token",
        "cf-aig-collect-log-payload": "false",
        "cf-aig-metadata": '{"tenant":"alpha"}',
        "content-type": "application/json",
      });
      expect(JSON.parse(sent.body)).toEqual(GEMINI_BODY);
    }
  });

  it("hands the gateway's 429 back and tells the operator, as for a Messages call", async () => {
    const WEBHOOK = "https://discord.example/api/webhooks/1/token";
    answer = () =>
      upstream.at(-1).url === GEMINI_GATEWAY_URL
        ? Response.json({ success: false, error: { message: "Spending limit exceeded" } }, { status: 429 })
        : new Response(null, { status: 204 });
    const { ModelGateway: Gateway } = await underPolicy(GEMINI_POLICY);

    const response = await new Gateway({ props: { tenant: "delta" } }, { ...GATEWAY, [OPERATOR_WEBHOOK]: WEBHOOK }).fetch(generate("delta"));

    expect(response.status).toBe(429);
    expect(upstream.filter((sent) => sent.url === WEBHOOK)).toHaveLength(1);
  });

  it("refuses another model, another method, Anthropic's route and a streaming call, calling nothing", async () => {
    const { ModelGateway: Gateway } = await underPolicy(GEMINI_POLICY);
    const alpha = new Gateway({ props: { tenant: "alpha" } }, GATEWAY);

    for (const refused of [
      generate("alpha", { path: "google-ai-studio/v1beta/models/gemini-3.8-flash:generateContent" }),
      generate("alpha", { path: `google-ai-studio/v1beta/models/${GEMINI}:streamGenerateContent` }),
      generate("alpha", { path: `google-ai-studio/v1beta/models/${GEMINI}:generateContent/extra` }),
      generate("alpha", { method: "GET" }),
      messages("alpha", { ...MESSAGE, model: GEMINI }),
      messages("alpha"),
    ]) {
      expect((await alpha.fetch(refused)).status, refused.url).toBe(403);
    }
    expect(upstream).toEqual([]);
  });

  it("never calls Google directly: with no AI Gateway named it answers 503 naming the gateway's variable", async () => {
    const { ModelGateway: Gateway } = await underPolicy(GEMINI_POLICY);

    const response = await new Gateway({ props: { tenant: "alpha" } }, { ...KEYS, GEMINI_API_KEY: "gemini-key" }).fetch(generate("alpha"));

    expect(response.status).toBe(503);
    expect((await response.json()).error).toContain("CYRIS_HOSTED_AI_GATEWAY_ID");
    expect(upstream).toEqual([]);
  });

  it("names what a run cannot start without: the gateway, then its token and account", async () => {
    const gemini = await underPolicy(GEMINI_POLICY);

    expect(gemini.missingModelKey(GATEWAY)).toEqual([]);
    // Google's own key, were the Worker to hold one, is not what a Gemini call is sent with.
    expect(gemini.missingModelKey({ ...KEYS, GEMINI_API_KEY: "gemini-key" })).toEqual(["CYRIS_HOSTED_AI_GATEWAY_ID", "CLOUDFLARE_AIG_TOKEN"]);
    expect(gemini.missingModelKey({ ...GATEWAY, CLOUDFLARE_AIG_TOKEN: "" })).toEqual(["CLOUDFLARE_AIG_TOKEN"]);
  });

  it("does not start a run with no AI Gateway named, and says why", async () => {
    const { hostedContainerEnv: containerEnv } = await underPolicy(GEMINI_POLICY, "../src/hosted_container.js");
    const env = { ...KEYS, CYRIS_STORE_HOSTED_READER_HOST: "app.cyris.example" };

    expect(() => containerEnv(env, "alpha")).toThrow(/CYRIS_HOSTED_AI_GATEWAY_ID is not set.*AI Gateway.*wrangler\.hosted\.toml/);
    expect(containerEnv({ ...env, ...GATEWAY }, "alpha")).toMatchObject({ CYRIS_STORE_TENANT_ID: "alpha" });
  });

  it("names Gemini's key held, as the gateway stores it, only while the Worker can call the gateway", async () => {
    const gemini = await underPolicy(GEMINI_POLICY);

    expect(gemini.heldSecrets(GATEWAY)).toContain("GEMINI_API_KEY");
    expect(gemini.heldSecrets({ ...GATEWAY, CLOUDFLARE_AIG_TOKEN: "" })).not.toContain("GEMINI_API_KEY");
    expect(gemini.heldSecrets({ ...KEYS, GEMINI_API_KEY: "gemini-key" })).not.toContain("GEMINI_API_KEY");
    // Under Anthropic's policy the gateway holds no Google key, so it is never named held.
    expect(heldSecrets(GATEWAY)).not.toContain("GEMINI_API_KEY");
  });

  it("is refused under Anthropic's policy, which has no Gemini route", async () => {
    const response = await gateway({ tenant: "alpha" }, GATEWAY).fetch(generate("alpha", { path: `google-ai-studio/v1beta/models/${MODEL}:generateContent` }));

    expect(response.status).toBe(403);
    expect(upstream).toEqual([]);
  });
});
