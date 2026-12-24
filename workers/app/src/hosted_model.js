// A hosted tenant's run reaches its model and its embedder here, and holds no key for either. Its
// container posts each Messages call to `http://model.cyris/t/<tenant>/anthropic/v1/messages` and
// each embedding batch to `http://model.cyris/t/<tenant>/workers-ai/ai/run/<model>`; its own Durable
// Object intercepts that host before start() and hands it to ModelGateway with `props.tenant` set
// to its name, as it does `db.cyris`, `ops.cyris` and `spend.cyris`. The gateway sends each call to
// a fixed upstream with the Worker's own credential, for the policy's model alone, and follows no
// redirect. A run object that finds its tenant's month spent registers it with `props.spent`, and
// it then answers every call 402.
// docs/decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md.
// When the operator names an AI Gateway, a Messages call goes through it instead, and the gateway's
// stored key calls Anthropic: docs/decisions/0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md.
// When the policy names Gemini, the container posts each generateContent call to
// `http://model.cyris/t/<tenant>/google-ai-studio/v1beta/models/<model>:generateContent` instead,
// which goes only through that gateway, whose stored key calls Google:
// docs/decisions/0123-a-hosted-runs-model-can-be-switched-to-gemini-through-the-ai-gateway.md.

import { WorkerEntrypoint } from "cloudflare:workers";
import PROVIDER_DEFAULTS from "../../../src/cyris/provider_defaults.json";
import POLICY from "./hosted_settings_policy.json";
import { alertOperator, workerAlert } from "./hosted_alerts.js";
import { HOSTED_AI_GATEWAY_ID } from "./router.js";

// The host a run container calls. `MODEL_ORIGIN` in src/cyris/adapters/hosted_spend.py names the
// same host; tests/test_hosted_config.py holds the two together.
// grade A: a name the run object intercepts, so it is not a setting (ADR-0055).
export const MODEL_HOST = "model.cyris";

// Where each route goes: the provider's own API, or for a model call the operator's AI Gateway
// in front of it. A tenant chooses neither.
// grade A: Anthropic's and Cloudflare's own API addresses (ADR-0055, ADR-0078, ADR-0123).
const ANTHROPIC_MESSAGES = "https://api.anthropic.com/v1/messages";
const AI_GATEWAY_ROOT = "https://gateway.ai.cloudflare.com/v1";
const WORKERS_AI_ACCOUNTS = "https://api.cloudflare.com/client/v4/accounts";

// How long a tenant's 429 from the AI Gateway stays quiet after it was reported: a capped month
// makes every call and every retry of it answer 429, and one post an hour is enough to act on.
// A Worker isolate keeps its own count, so a restart may post once more.
// grade A: an alert pace, not a setting (ADR-0078).
const LIMIT_ALERT_QUIET_MS = 60 * 60 * 1000;
const limitAlerted = new Map();

// The model and the embedder every tenant runs, as the policy pins them (ADR-0040, ADR-0049); an
// empty model is its provider's default, as the run reads it. Null when the policy names a
// provider this gateway has no route to: every call for it is then refused. Only the policy's
// provider has a route: Anthropic's Messages, or Gemini's generateContent (ADR-0123).
const ROUTED_PROVIDERS = ["anthropic", "gemini"];
const LLM_MODEL = ROUTED_PROVIDERS.includes(POLICY.provider) ? POLICY.model || PROVIDER_DEFAULTS.llm_models[POLICY.provider] : null;
const GEMINI = POLICY.provider === "gemini";
const EMBEDDING_MODEL =
  POLICY.embedding_provider === "workers_ai" ? POLICY.embedding_model || PROVIDER_DEFAULTS.embedding.workers_ai.model : null;

// The Worker's secrets each route sends with. `scripts/hosted.sh secrets` sets them; none reaches
// a container.
const ANTHROPIC_SECRETS = ["ANTHROPIC_API_KEY"];
const AI_GATEWAY_SECRETS = ["CLOUDFLARE_AIG_TOKEN", "CLOUDFLARE_ACCOUNT_ID"];
const WORKERS_AI_SECRETS = ["CLOUDFLARE_EMBEDDING_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"];
export const MODEL_SECRETS = [...new Set([...ANTHROPIC_SECRETS, ...AI_GATEWAY_SECRETS, ...WORKERS_AI_SECRETS])];

const held = (env, name) => env[name] != null && env[name] !== "";

// What a Messages call is sent with. A named gateway never falls back to Anthropic's own key: a
// call made that way would pass the gateway's spend cap.
const messagesSecrets = (env) => (held(env, HOSTED_AI_GATEWAY_ID) ? AI_GATEWAY_SECRETS : ANTHROPIC_SECRETS);

// What a Gemini call is sent with: the gateway alone, whose stored key calls Google. The Worker
// holds no Google key and never calls Google directly (ADR-0123), so the gateway's variable comes
// first: unset, it is what the call lacks.
const geminiSecrets = () => [HOSTED_AI_GATEWAY_ID, ...AI_GATEWAY_SECRETS];
const modelSecrets = (env) => (GEMINI ? geminiSecrets() : messagesSecrets(env));

// The key the AI Gateway stores for the policy's provider: the settings page names it held when
// the Worker can call the gateway. Anthropic's is stored whatever the policy; Google's only for a
// Gemini policy, the one whose calls the gateway's Google AI Studio provider takes (ADR-0123).
const GEMINI_STORED = ["GEMINI_API_KEY"];

// The names of MODEL_SECRETS the Worker holds: the shared settings page names a provider's key
// ready only when its are among them. Through a gateway Anthropic's key is the one it stores, so
// its name counts as held when the Worker can call the gateway, and under a Gemini policy so does
// Google's.
export function heldSecrets(env) {
  const names = MODEL_SECRETS.filter((name) => held(env, name));
  if (!held(env, HOSTED_AI_GATEWAY_ID)) return names;
  const others = names.filter((name) => !ANTHROPIC_SECRETS.includes(name));
  const stored = GEMINI ? [...ANTHROPIC_SECRETS, ...GEMINI_STORED] : ANTHROPIC_SECRETS;
  return AI_GATEWAY_SECRETS.every((name) => held(env, name)) ? [...others, ...stored] : others;
}

// The model's secrets the Worker lacks, which a run is not started without: every model call it
// made would be refused. The embedder's are not among them; without them the run's vote
// similarity fails and the run goes on, as it always has (ADR-0049).
export const missingModelKey = (env) => (LLM_MODEL ? modelSecrets(env).filter((name) => !held(env, name)) : []);

// What the operator does about one name `missingModelKey` answers: the gateway's variable is a var
// of wrangler.hosted.toml, which a Gemini policy cannot run without; the others are secrets.
export const missingModelKeyFix = (name) =>
  name === HOSTED_AI_GATEWAY_ID
    ? `the policy's provider ${POLICY.provider} is called only through the AI Gateway (ADR-0123); set it in wrangler.hosted.toml's vars`
    : "run: scripts/hosted.sh secrets";

const ROUTES_ANSWERED =
  "this gateway answers only POST /t/<tenant>/anthropic/v1/messages, POST /t/<tenant>/google-ai-studio/v1beta/models/<model>:generateContent under a Gemini policy, and POST /t/<tenant>/workers-ai/ai/run/<model>";

const answer = (status, body) => Response.json(body, { status });

export class ModelGateway extends WorkerEntrypoint {
  async fetch(request) {
    const [, named, provider, rest] = new URL(request.url).pathname.match(/^\/t\/([^/]+)\/([^/]+)\/(.+)$/) ?? [];
    // A gateway registered without a tenant is a wiring fault, never a gateway for every tenant.
    const tenant = this.ctx.props?.tenant;
    if (!tenant || named !== tenant) return refused(tenant, 403, `tenant ${named} is not this run's`);
    if (this.ctx.props.spent) return refused(tenant, 402, `tenant ${tenant}'s AI allowance is spent this month`);
    // Each model route is answered only under its own provider's policy.
    if (!GEMINI && request.method === "POST" && provider === "anthropic" && rest === "v1/messages") return this.#anthropic(request, tenant);
    const generate = GEMINI && request.method === "POST" && provider === "google-ai-studio" ? /^v1beta\/models\/([^/]+):generateContent$/.exec(rest) : null;
    if (generate) return this.#gemini(request, tenant, generate[1]);
    const run = request.method === "POST" && provider === "workers-ai" ? /^ai\/run\/(.+)$/.exec(rest) : null;
    if (run) return this.#workersAi(request, tenant, run[1]);
    return refused(tenant, 403, ROUTES_ANSWERED);
  }

  // A Messages call, whose model is in its JSON body. Only its version header goes on with it.
  // Through the AI Gateway it carries no `x-api-key`, which is what makes the gateway use the key it
  // stores.
  async #anthropic(request, tenant) {
    const body = await request.text();
    let asked;
    try {
      asked = JSON.parse(body)?.model;
    } catch (error) {
      return refused(tenant, 400, `the body is not JSON: ${error}`);
    }
    if (!LLM_MODEL || asked !== LLM_MODEL) return refused(tenant, 403, `model ${asked} is not the policy's ${LLM_MODEL}`);
    const missing = this.#missing(tenant, messagesSecrets(this.env));
    if (missing) return missing;
    const headers = new Headers({ "content-type": "application/json" });
    const version = request.headers.get("anthropic-version");
    if (version) headers.set("anthropic-version", version);
    if (!held(this.env, HOSTED_AI_GATEWAY_ID)) {
      headers.set("x-api-key", this.env.ANTHROPIC_API_KEY);
      return forward(ANTHROPIC_MESSAGES, headers, body);
    }
    return this.#throughGateway(tenant, "anthropic/v1/messages", headers, body);
  }

  // A Gemini generateContent call under a Gemini policy, whose model is in its path. Only through
  // the AI Gateway, with no `x-goog-api-key`, so the gateway's stored key calls Google; no other
  // header of the container's goes on with it (ADR-0123).
  async #gemini(request, tenant, model) {
    if (model !== LLM_MODEL) return refused(tenant, 403, `model ${model} is not the policy's ${LLM_MODEL}`);
    const missing = this.#missing(tenant, geminiSecrets());
    if (missing) return missing;
    const headers = new Headers({ "content-type": "application/json" });
    return this.#throughGateway(tenant, `google-ai-studio/v1beta/models/${LLM_MODEL}:generateContent`, headers, await request.text());
  }

  // A model call sent through the operator's AI Gateway to `path` under it, which tells the gateway
  // to log whose call it was but neither the prompt nor the answer.
  async #throughGateway(tenant, path, headers, body) {
    headers.set("cf-aig-authorization", `Bearer ${this.env.CLOUDFLARE_AIG_TOKEN}`);
    headers.set("cf-aig-metadata", JSON.stringify({ tenant }));
    headers.set("cf-aig-collect-log-payload", "false");
    const account = encodeURIComponent(this.env.CLOUDFLARE_ACCOUNT_ID);
    const gateway = encodeURIComponent(this.env[HOSTED_AI_GATEWAY_ID]);
    const response = await forward(`${AI_GATEWAY_ROOT}/${account}/${gateway}/${path}`, headers, body);
    if (response.status === 429) await this.#limited(tenant, response);
    return response;
  }

  // Tells the operator the gateway answered 429, once an hour per tenant; the gateway's own message
  // says whether its spend cap or the provider's rate limit refused the call. The call's answer
  // is handed back unchanged.
  async #limited(tenant, response) {
    const last = limitAlerted.get(tenant);
    if (last !== undefined && Date.now() - last < LIMIT_ALERT_QUIET_MS) return;
    limitAlerted.set(tenant, Date.now());
    let said = "";
    try {
      said = (await response.clone().json())?.error?.message ?? "";
    } catch {
      // A body that is not JSON leaves the alert with its subject alone.
    }
    await alertOperator(this.env, tenant, workerAlert("gateway_limited", String(said).slice(0, 200)));
  }

  // An embedding batch, whose model is the rest of its path, sent to the operator's account.
  async #workersAi(request, tenant, model) {
    if (!EMBEDDING_MODEL || model !== EMBEDDING_MODEL) return refused(tenant, 403, `model ${model} is not the policy's ${EMBEDDING_MODEL}`);
    const missing = this.#missing(tenant, WORKERS_AI_SECRETS);
    if (missing) return missing;
    const headers = new Headers({ "content-type": "application/json", authorization: `Bearer ${this.env.CLOUDFLARE_EMBEDDING_API_TOKEN}` });
    const account = encodeURIComponent(this.env.CLOUDFLARE_ACCOUNT_ID);
    return forward(`${WORKERS_AI_ACCOUNTS}/${account}/ai/run/${EMBEDDING_MODEL}`, headers, await request.text());
  }

  // 503 naming the first of `names` the Worker lacks, or null when it holds them all.
  #missing(tenant, names) {
    const name = names.find((secret) => !held(this.env, secret));
    return name ? refused(tenant, 503, `${name} is not set on the hosted Worker; ${missingModelKeyFix(name)}`) : null;
  }
}

// What a refused call is answered, logged for the operator: a run of today's code makes none of
// them, so each one is a wiring fault or a container doing what its run does not.
function refused(tenant, status, error) {
  console.log("model call refused", { tenant, status, error });
  return answer(status, { error });
}

// The call sent on, its redirect answered rather than followed, so the Worker's key never goes to a
// host the provider names. The provider's answer is handed back as it came: the run's client reads
// its status, its retry headers and its usage as it would read them from the provider.
async function forward(url, headers, body) {
  const response = await fetch(url, { method: "POST", headers, body, redirect: "manual" });
  if (response.status >= 300 && response.status < 400) {
    await response.body?.cancel();
    console.log("model call redirected", { status: response.status });
    return answer(502, { error: `the provider answered ${response.status}, a redirect this gateway does not follow` });
  }
  return response;
}
