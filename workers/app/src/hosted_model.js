// A hosted tenant's run reaches its model and its embedder here, and holds no key for either. Its
// container posts each Messages call to `http://model.cyris/t/<tenant>/anthropic/v1/messages` and
// each embedding batch to `http://model.cyris/t/<tenant>/workers-ai/ai/run/<model>`; its own Durable
// Object intercepts that host before start() and hands it to ModelGateway with `props.tenant` set
// to its name, as it does `db.cyris`, `ops.cyris` and `spend.cyris`. The gateway sends each call to
// a fixed upstream with the Worker's own key, for the policy's model alone, and follows no
// redirect. A run object that finds its tenant's month spent registers it with `props.spent`, and
// it then answers every call 402.
// docs/decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md.

import { WorkerEntrypoint } from "cloudflare:workers";
import PROVIDER_DEFAULTS from "../../../src/cyris/provider_defaults.json";
import POLICY from "./hosted_settings_policy.json";

// The host a run container calls. `MODEL_ORIGIN` in src/cyris/adapters/hosted_spend.py names the
// same host; tests/test_hosted_config.py holds the two together.
// grade A: a name the run object intercepts, so it is not a setting (ADR-0055).
export const MODEL_HOST = "model.cyris";

// Where each route goes: the provider's own API, which neither a tenant nor the operator chooses.
// grade A: Anthropic's and Cloudflare's own API addresses (ADR-0055).
const ANTHROPIC_MESSAGES = "https://api.anthropic.com/v1/messages";
const WORKERS_AI_ACCOUNTS = "https://api.cloudflare.com/client/v4/accounts";

// The model and the embedder every tenant runs, as the policy pins them (ADR-0040, ADR-0049); an
// empty model is its provider's default, as the run reads it. Null when the policy names a
// provider this gateway has no route to: every call for it is then refused.
const LLM_MODEL = POLICY.provider === "anthropic" ? POLICY.model || PROVIDER_DEFAULTS.llm_models.anthropic : null;
const EMBEDDING_MODEL =
  POLICY.embedding_provider === "workers_ai" ? POLICY.embedding_model || PROVIDER_DEFAULTS.embedding.workers_ai.model : null;

// The Worker's secrets each route sends with. `scripts/hosted.sh secrets` sets all three; none
// reaches a container.
const ANTHROPIC_SECRETS = ["ANTHROPIC_API_KEY"];
const WORKERS_AI_SECRETS = ["CLOUDFLARE_EMBEDDING_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"];
export const MODEL_SECRETS = [...ANTHROPIC_SECRETS, ...WORKERS_AI_SECRETS];

const held = (env, name) => env[name] != null && env[name] !== "";

// The names of MODEL_SECRETS the Worker holds: the shared settings page names a provider's key
// ready only when its are among them.
export const heldSecrets = (env) => MODEL_SECRETS.filter((name) => held(env, name));

// The model's secrets the Worker lacks, which a run is not started without: every model call it
// made would be refused. The embedder's are not among them; without them the run's vote
// similarity fails and the run goes on, as it always has (ADR-0049).
export const missingModelKey = (env) => (LLM_MODEL ? ANTHROPIC_SECRETS.filter((name) => !held(env, name)) : []);

const ROUTES_ANSWERED = "this gateway answers only POST /t/<tenant>/anthropic/v1/messages and POST /t/<tenant>/workers-ai/ai/run/<model>";

const answer = (status, body) => Response.json(body, { status });

export class ModelGateway extends WorkerEntrypoint {
  async fetch(request) {
    const [, named, provider, rest] = new URL(request.url).pathname.match(/^\/t\/([^/]+)\/([^/]+)\/(.+)$/) ?? [];
    // A gateway registered without a tenant is a wiring fault, never a gateway for every tenant.
    const tenant = this.ctx.props?.tenant;
    if (!tenant || named !== tenant) return refused(tenant, 403, `tenant ${named} is not this run's`);
    if (this.ctx.props.spent) return refused(tenant, 402, `tenant ${tenant}'s AI allowance is spent this month`);
    if (request.method === "POST" && provider === "anthropic" && rest === "v1/messages") return this.#anthropic(request, tenant);
    const run = request.method === "POST" && provider === "workers-ai" ? /^ai\/run\/(.+)$/.exec(rest) : null;
    if (run) return this.#workersAi(request, tenant, run[1]);
    return refused(tenant, 403, ROUTES_ANSWERED);
  }

  // A Messages call, whose model is in its JSON body. Only its version header goes on with it.
  async #anthropic(request, tenant) {
    const body = await request.text();
    let asked;
    try {
      asked = JSON.parse(body)?.model;
    } catch (error) {
      return refused(tenant, 400, `the body is not JSON: ${error}`);
    }
    if (!LLM_MODEL || asked !== LLM_MODEL) return refused(tenant, 403, `model ${asked} is not the policy's ${LLM_MODEL}`);
    const missing = this.#missing(tenant, ANTHROPIC_SECRETS);
    if (missing) return missing;
    const headers = new Headers({ "content-type": "application/json", "x-api-key": this.env.ANTHROPIC_API_KEY });
    const version = request.headers.get("anthropic-version");
    if (version) headers.set("anthropic-version", version);
    return forward(ANTHROPIC_MESSAGES, headers, body);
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
    return name ? refused(tenant, 503, `${name} is not set on the hosted Worker; run: scripts/hosted.sh secrets`) : null;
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
