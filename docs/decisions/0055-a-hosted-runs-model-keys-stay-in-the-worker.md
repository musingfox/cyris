---
status: proposed
date: 2026-11-30
decision-makers: "the owner"
---

# A hosted run's model keys stay in the Worker, which adds them on an intercepted host

## Context and Problem Statement

Every hosted tenant's run container is started with the operator's model keys in its environment.
`hostedContainerEnv` spreads `handedSecrets(env)`, the names of `HOSTED_SECRETS` the Worker holds,
into the container's `env` (`workers/app/src/hosted_container.js:31-39`, `:75`), and
`workers/app/test/hosted.test.js:113-141` asserts that it does. The container is started with
`enableInternet: true` (`workers/app/src/container.js:113`). It reads third-party content: the
newsletter mail and feed items the Worker buffers for it, and the article pages it fetches itself
(`lengthen_articles`, `src/cyris/bootstrap.py:755-759`). A code-execution bug in any of those parsers
would read the environment. That environment holds keys every tenant shares, and the container can
send them to any host.

`docs/architecture.md:672-674` and `docs/hosted-tenants.md:104` say that a run container holds no
credential. The code contradicts both. The hosted security review (a planning note outside this
repo) lists this as a gate for the closed beta.

Some of the pieces already exist:

* Before every `start()`, the run object registers three gateways: `db.cyris`, `ops.cyris` and
  `spend.cyris`. Each is a `WorkerEntrypoint` with `props.tenant` set to the object's own name
  (`hosted_container.js:98-107`). `Lifecycle` runs that hook before each start
  (`container.js:21-32`, `:112`). Each gateway answers only `/t/<props.tenant>/...` and refuses
  any other tenant (`SpendGateway`, `workers/app/src/hosted_spend.js:21-30`; ADR-0028, ADR-0035,
  ADR-0038).
* Hosted mode runs one model and one embedder. Every run is pinned to `anthropic` and
  `claude-haiku-5-5` (ADR-0040). Its embedder is pinned to `workers_ai` on the operator's account
  (ADR-0049). The pinned values are in `workers/app/src/hosted_settings_policy.json`, and
  `pin_tenant_settings` puts them back as the settings load (`src/cyris/adapters/hosted.py:77-101`).
* The run meters its own spend and reports it to the registry through `spend.cyris` (ADR-0038).

The card sets four acceptance criteria for the implementation:

1. No LLM key and no Cloudflare token is in the container's environment, and a test holds that.
2. A tenant run's LLM calls still succeed, with the key added on the Worker side.
3. A tenant's container cannot use this path to spend another tenant's allowance, and cannot use it
   to call any host other than the provider's. Tests hold both.
4. This ADR records the injection mechanism and the rejected options, and `docs/architecture.md`
   §5's secret locations are updated.

### What a hosted run uses of `HOSTED_SECRETS`

| Name | What reads it | Does a hosted run use it today? | Proposed |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | `LLMProviderConfig.inject_api_key` (`src/cyris/config.py:235-250`), then `AnthropicClient` | Yes. It is the pinned provider's key. | Kept on the Worker. The gateway adds it. |
| `CLOUDFLARE_EMBEDDING_API_TOKEN` | `make_embedder` (`bootstrap.py:117-139`); Clef's fallback (`bootstrap.py:239-250`) | Yes, when vote similarity is on or a topic is tracked (`build_embedder`, `bootstrap.py:142-155`; ADR-0049). | Kept on the Worker. The gateway adds it. |
| `CLOUDFLARE_ACCOUNT_ID` | The Workers AI URL (`src/cyris/adapters/embedding.py:254`) | Yes, next to the token. It is an identifier, not a credential. | The gateway puts it in the upstream URL, so no container gets it. |
| `GEMINI_API_KEY` | The `gemini` LLM and embedder | No. The provider and the embedder are both pinned. | Dropped |
| `OPENAI_API_KEY` | The `openai` LLM | No | Dropped |
| `CLOUDFLARE_AI_TOKEN` | The `workers_ai` LLM; Clef's first choice (`bootstrap.py:245`) | No. The provider is pinned, and Clef is pinned off (ADR-0049). | Dropped |
| `CLOUDFLARE_AIG_TOKEN` | The `ai_gateway` LLM (`config.py:241`) | No | Dropped |

`scripts/hosted.sh secrets` sets three of these on the Worker: `ANTHROPIC_API_KEY`,
`CLOUDFLARE_EMBEDDING_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (`scripts/hosted.sh:562-577`). The other
four reach a container only if an operator sets them on the hosted Worker by hand. The allowlist
then hands them to every tenant. Once the last two embedding names stop reaching containers,
`build_ask_clef` builds nothing in a hosted run (`bootstrap.py:239-261`). Clef is then kept out of
hosted by the wiring as well as by the vote-order pin.

### What the platform and the SDK provide

All of this was read on 2026-11-30.

* **Outbound handlers can hold a secret the container never sees.** Handlers are `WorkerEntrypoint`
  classes that "run in the Workers runtime, outside the container sandbox". A handler should check
  the hostname and protocol of every request before it adds a credential. It should forward with
  `redirect: "manual"`, so that the credential does not follow a redirect to another host. A
  per-instance key can be picked through `props`
  ([outbound traffic](https://developers.cloudflare.com/containers/configuration/outbound-traffic/)).
* **An internal hostname.** `interceptOutboundHttp` maps a hostname that is not in public DNS to a
  handler. A call from the container to `http://<that name>` runs inside the Workers runtime
  (same page). `db.cyris`, `ops.cyris` and `spend.cyris` already work this way.
* **HTTPS to a real host.** `interceptOutboundHttp` does not intercept HTTPS. That takes
  `interceptOutboundHttps(host, …)`, which terminates TLS with a certificate signed by an ephemeral
  CA. The CA file is written at `/etc/cloudflare/certs/cloudflare-containers-ca.crt` only at
  runtime. The intercept has to be registered before `start()`, and the container has to trust
  the CA when it starts, not when the image is built. For HTTPS the intercept matches the TLS
  server name, but the request's URL comes from the `Host` header, which the container writes (same
  page; [container API](https://developers.cloudflare.com/durable-objects/api/container/)).
* **`enableInternet`.** When it is `false`, only traffic that an intercept handles leaves the
  container, and only names that an intercept covers resolve in DNS. When it is `true`, anything an
  intercept does not cover reaches the Internet directly, on any port. A container may have at most
  128 intercept entries, and an outbound request body is capped at 100 MiB by default (outbound
  traffic page). `start()` defaults `enableInternet` to `false` (container API page). The docs'
  allowlist example forwards from a handler with `fetch(request)` while the container runs with
  `enableInternet: false`. *Inferred from that example, not stated:* a handler's own `fetch()`
  reaches the Internet whatever the container's `enableInternet` is.
* **AI Gateway.** A provider key can be stored in the gateway (BYOK, kept in Secrets Store). The
  stored key is used only when the request carries no provider authorization header, and the
  gateway must be authenticated with `cf-aig-authorization`
  ([BYOK](https://developers.cloudflare.com/ai-gateway/configuration/bring-your-own-keys/)). "Any
  token with `AI Gateway Run` can send requests through every gateway in the account", including
  gateways that hold stored keys. That permission cannot be scoped to one gateway. Requests made
  through a Worker binding are pre-authenticated
  ([authentication](https://developers.cloudflare.com/ai-gateway/configuration/authentication/)).
  Anthropic's endpoint is `https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/anthropic`.
  With a stored key the request leaves out `x-api-key`
  ([Anthropic provider](https://developers.cloudflare.com/ai-gateway/usage/providers/anthropic/)).
  On the binding path, only a stored key under the `default` alias is used
  ([binding methods](https://developers.cloudflare.com/ai-gateway/integrations/worker-binding-methods/)).
* **The Anthropic SDK.** The version checked is `anthropic` 0.85.0, the one `uv.lock` pins. The
  worktree had no `.venv`, so it was installed from that wheel into a scratch environment and read
  there.
  * `AsyncAnthropic` takes `base_url`. Without it the client reads `ANTHROPIC_BASE_URL`, and then
    falls back to `https://api.anthropic.com` (`anthropic/_client.py:340-343`).
  * The key goes in `X-Api-Key` (`:401-405`), or an `auth_token` goes in `Authorization: Bearer`
    (`:408-412`).
  * The client refuses to build a request that has neither header (`:425-438`).
  * `messages.create` posts `/v1/messages` (`resources/messages/messages.py:2444`), appended to
    `base_url`'s path (`_base_client.py:474-484`).
  * The default HTTP client follows redirects (`_base_client.py:1457`).
* **httpx**, at 0.28.1 as locked, is what the SDK and every adapter use. It verifies TLS against
  `certifi`'s bundle, not the system store, unless `SSL_CERT_FILE` or `SSL_CERT_DIR` is set
  (`httpx/_config.py:31-40`).

## Decision Drivers

* No key or token in a container's environment, held by a test (criterion 1).
* The run's model calls and embedding calls keep working. The Worker adds the credential
  (criterion 2).
* The tenant comes from the run object's name, never from anything the container sends. Only the
  provider's host is reachable through this path (criterion 3).
* `service_layer/` and `domain/` stay untouched (`docs/architecture.md` §8).
* Reuse the per-tenant gateway pattern of ADR-0028, ADR-0035 and ADR-0038. Add no Cloudflare product
  and no setup step per deployment (a driver of ADR-0038).
* Nothing in the design should need to change when `enableInternet` is turned off later.

## Considered Options

* **A.** Intercept HTTPS to the provider's own host, and add the key there.
* **B.** Point the SDK's `base_url` at an internal intercepted host. The Worker adds the key and
  forwards the call to the provider.
* **C.** Route the calls through AI Gateway, with the provider's key stored in Cloudflare.
* **D.** Keep the keys in the container (the status quo), as the baseline.

## Decision Outcome

Proposed option: **"B, an internal intercepted host"**. It meets all three code criteria with
the pattern the run object already uses three times. The container reaches the host over plain
HTTP inside the Workers runtime, so the image needs no CA trust. The upstream is a constant in the
Worker, never a host the container names.

How it would be built:

* **The gateway.** A new `ModelGateway` `WorkerEntrypoint` (`workers/app/src/hosted_model.js`) is
  exported from `hosted.js` next to the other gateways (`workers/app/src/hosted.js:36-39`).
  `TenantContainer`'s `intercept` registers it for `MODEL_HOST = "model.cyris"` with
  `props: { tenant }`, next to the other three (`hosted_container.js:103-106`).
* **Two routes, nothing else.** Every other method, path or tenant is answered `403`. The tenant
  check is `SpendGateway`'s (`hosted_spend.js:28-30`), including its refusal when a gateway was
  registered without a tenant.
  * `POST /t/<tenant>/anthropic/v1/messages` goes to `https://api.anthropic.com/v1/messages` with
    `x-api-key` from the Worker's `ANTHROPIC_API_KEY`.
  * `POST /t/<tenant>/workers-ai/ai/run/<model>` goes to
    `https://api.cloudflare.com/client/v4/accounts/<CLOUDFLARE_ACCOUNT_ID>/ai/run/<model>` with
    `Authorization: Bearer` from the Worker's `CLOUDFLARE_EMBEDDING_API_TOKEN`.
* **The upstream is the Worker's choice.** Each route's origin is a constant. Nothing comes from
  `request.url`'s host or the `Host` header. The gateway builds new headers: `content-type`,
  `anthropic-version`, and the credential. Everything else the container sent is dropped,
  including its placeholder key. The gateway forwards with `redirect: "manual"` and answers an
  upstream 3xx as an error rather than following it. The provider's status and body are passed back
  unchanged. So the SDK's own retries and the adapters' token and neuron reading
  (`src/cyris/adapters/hosted_spend.py`) still work.
* **The model is the policy's.** The gateway reads the JSON body and refuses any `model` other
  than the policy's `model`. For Workers AI, it refuses any `<model>` other than the policy's
  embedder as `provider_defaults.json` resolves it. `hosted_shared_settings.js:171-174` already
  resolves it that way. So ADR-0040's pin holds at the Worker, even for a container that skips
  `pin_tenant_settings`.
* **A spent month gets a deny handler.** This part is separable, and the owner may leave it for
  later. The run object reads `registry.budget(tenant)` in `intercept`. When the month is spent, it
  registers a handler for `model.cyris` that answers every call with `402`. A container that ignores
  its own `SpendLedger.spent()` answer still cannot spend. This is ADR-0038's check, once per run as
  it starts, enforced where the container cannot skip it. A registry that cannot be read leaves
  the allowing handler in place, as the ledger fails open (ADR-0038).
* **The container gets no secret.**
  * `HOSTED_SECRETS` and `handedSecrets` go, and `hostedContainerEnv` hands no key
    (`hosted_container.js:24-43`, `:73-85`).
  * The settings page's `key ready` reads the names the Worker holds for its gateway, a list in
    `hosted_model.js` (`hosted.js:175`, `hosted_shared_settings.js:119-126`).
  * `scripts/hosted.sh` sets the same three names on the Worker as today.
* **The run's side** lives in `adapters/` and `bootstrap.py` only.
  * A grade-A `MODEL_ORIGIN = "http://model.cyris"` sits next to `SPEND_ORIGIN`
    (`src/cyris/adapters/hosted_spend.py:41`). `tests/test_hosted_config.py` holds it and
    `MODEL_HOST` together.
  * `AnthropicClient` takes an optional `base_url` and passes it to `AsyncAnthropic`
    (`src/cyris/adapters/anthropic_client.py:16-29`).
  * `WorkersAIEmbedder` takes the URL prefix that is `WORKERS_AI_ROOT/<account>` today
    (`embedding.py:225-260`).
  * The hosted wiring builds both against `MODEL_ORIGIN/t/<tenant>/…` with a placeholder key. A
    placeholder is needed because the SDK refuses a request with no auth header
    (`_client.py:425-438`), and because `build_llm` returns `None` for an empty key
    (`bootstrap.py:95-96`). `validate_required_keys` also fails a run that has no key
    (`config.py:845-857`, called at `src/cyris/entrypoints/cli.py:412`). The hosted config load
    fills the placeholder after `pin_tenant_settings` (`bootstrap.py:362-367`).
  * The base URL is not set through `ANTHROPIC_BASE_URL` in the environment, which the SDK would
    also read (`_client.py:341`). A name in code is something `tests/test_hosted_config.py` can hold
    next to the Worker's.

### Consequences

* Good, because no container holds a model key or a Cloudflare token. A code-execution bug in a
  parser gets a gateway that is bound to its own tenant, pinned to one model, and pointed at two
  fixed upstreams. It does not get a key.
* Good, because a container can no longer go around the ledger by calling the provider directly
  with the key. With the spent-month handler, the Worker enforces a spent month too.
* Good, because the Worker enforces the model pin (ADR-0040). The wiring keeps Clef out of hosted,
  not only the vote-order pin (ADR-0049).
* Good, because rotating a key is a change to a Worker secret. The next start uses it, and the
  container does not change.
* Good, because `model.cyris` resolves only through the intercept, so the design is the same under
  `enableInternet: false`.
* Bad, because `enableInternet` stays `true` in this step. A compromised container can still send
  its own tenant's data, and anything else it can read, to any host. This step removes the keys.
  It does not stop data leaving the container. That is the follow-up below.
* Bad, because the container still reports its own spend (ADR-0038). Within a month that is not
  spent, a compromised container can call through the gateway more than it reports, for as long
  as it runs. A Worker-side meter, which reads each response's usage, is a follow-up that would
  close this (*More Information*).
* Bad, because every model call and every embedding batch of up to 100 texts
  (`WorkersAIEmbedder.BATCH_SIZE`) costs one more handler invocation. *Unverified:* what an
  invocation is billed. Also unverified: whether a handler's subrequest has a wall-clock limit
  below `AnthropicClient`'s 120 s timeout (`anthropic_client.py:21`).
* Bad, because the gateway is a second place that knows the Anthropic and Workers AI paths. A
  provider path change then touches the Worker too.
* Bad, because the two adapters each gain a parameter, and the hosted wiring gains a placeholder
  key.
* Neutral, because one Worker key still serves every tenant. Revoking it stops every tenant at
  once, as ADR-0049 noted for the embedding token.
* Neutral, because the provider now sees the Worker's subrequest, not the container's.
  *Unverified:* whether it leaves from the same location. The docs say handlers run on the same
  machine as the container, and providers have refused calls by egress location before
  (`docs/architecture.md:615-618`).
* Neutral, because `GEMINI_API_KEY`, `OPENAI_API_KEY`, `CLOUDFLARE_AI_TOKEN` and
  `CLOUDFLARE_AIG_TOKEN` no longer reach any container. If an operator sets them on the hosted
  Worker, they do nothing until a later ADR routes another provider through the gateway.
* **The docs change in the same change.**
  * `docs/architecture.md:672-674` (in §6) says a run container holds no credential. After this
    change it does not. The sentence gains the model gateway in its list of gateways. Until then
    the sentence is false. If this ADR is deferred, the sentence should still be corrected to say
    that the container is handed `HOSTED_SECRETS`.
  * In `docs/architecture.md` §5, *Where each grade is listed*, the grade C entry (`:411-414`) names
    only `SECRETS` in `workers/app/src/index.js` and `.env.example`. It gains the hosted Worker's
    secrets: held by the Worker alone, listed in `hosted_model.js`, and handed to no container.
  * `docs/hosted-tenants.md:51-52` says the tenants' runs call with the key. After the change the
    Worker adds it.
  * `docs/hosted-tenants.md:104-109` has the same claim that a container holds no credential, and
    gains `ModelGateway`.

### Confirmation

* Criterion 1:
  * `hosted.test.js:113-141` sets every name of `EVERY_BINDING` and expects none of the seven names
    in `hostedContainerEnv`. A second check, like `:154-159`, finds no Worker secret's value in
    `JSON.stringify(env)`.
  * `tests/test_hosted_config.py:283-298` and `:379-394` read the `HOSTED_SECRETS` block by regex.
    They are rewritten to hold the same names out of the container's environment.
* Criterion 2:
  * A new `workers/app/test/hosted_model.test.js` checks that a messages POST through the gateway
    reaches `https://api.anthropic.com/v1/messages` with the Worker's key, without the container's
    placeholder. It checks a Workers AI batch the same way, with the bearer token and the Worker's
    account in the URL.
  * On the Python side, a hosted run's `AnthropicClient` and embedder post to
    `http://model.cyris/t/alpha/…` (an `httpx.MockTransport`).
  * `tests/test_hosted_run_wiring.py:103-109` stops setting `ANTHROPIC_API_KEY`, and the run still
    builds its LLM.
* Criterion 3, in `hosted_model.test.js`:
  * Another tenant's path is answered `403`.
  * Any other method or path is answered `403`.
  * A `model` other than the policy's is answered `403`.
  * A request whose `Host` names another host still goes only to the fixed origin.
  * An upstream 3xx is not followed.
  * A gateway registered without `props.tenant` refuses everything.
  * A spent month's handler answers `402`.
  * `hosted.test.js:168-189` gains `{ intercept: MODEL_HOST, props: { tenant: "bravo" } }` before
    `"start"`.
* By hand: the owner runs one tenant on the trial account through the gateway, and the run's
  `ai_spend` shows its `llm_usd` above 0. That step goes in `docs/hosted-tenants.md`.

## Pros and Cons of the Options

### A. Intercept HTTPS to the provider's own host

The run object registers `interceptOutboundHttps("api.anthropic.com", …)` and
`interceptOutboundHttps("api.cloudflare.com", …)` before `start()`. The handler replaces the
container's placeholder key with the Worker's.

* Key protection: the key is in the Worker's environment only.
* Criterion 3: `props.tenant` binds the handler, but the URL is the provider's own and carries no
  tenant. The handler has to ignore `Host` and forward to a fixed origin, because the intercept
  matches the TLS server name while the URL comes from `Host` (outbound traffic page). Only the
  intercepted hosts get a key. Spend attribution is the same as for B.
* Code: two HTTPS intercepts in `hosted_container.js:103-106` and a handler module.
  `docker/entrypoint.sh`'s `run` branch has to trust the CA before `cyris` starts: copy it into the
  system store, refresh the store, and export `SSL_CERT_FILE`, because httpx otherwise trusts only
  `certifi` (`httpx/_config.py:31-40`). On the Python side only the placeholder key changes. No
  `base_url` changes.
* Cost and latency: one handler invocation per call, plus TLS terminated at the intercept. Not
  measured.
* Good, because the SDK and the adapters keep their default URLs, so any client that cannot take a
  base URL still works.
* Bad, because the run then depends on the CA plumbing. If the CA is not trusted, every model call
  fails TLS. If `SSL_CERT_FILE` names the ephemeral CA alone, every other HTTPS fetch fails, the
  article pages included. *Unverified:* which trust-store paths this image's Debian base uses (the
  `Dockerfile` starts from `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`). The entrypoint has to
  write the store. It can, because the image sets no `USER` and so runs as root.
* Bad, because intercepting `api.cloudflare.com` also catches any other Cloudflare API call a run
  would make. A hosted run makes none today, but a later one would be keyed by surprise.
* Bad, because a test or a `docker compose` run cannot reproduce it without the platform's CA. The
  docs say `wrangler dev` does, through a sidecar.

### B. An internal intercepted host (proposed)

* Key protection: the key is in the Worker's environment only.
* Criterion 3: `props.tenant` is checked against the path's `/t/<tenant>/`. The two upstream origins
  are constants. Method, path and model are each held to a list, and redirects are not followed.
  Spend still goes to the tenant through `spend.cyris`, and the spent-month handler enforces the
  month.
* Code: listed in *Decision Outcome*.
* Cost and latency: one handler invocation per call. The hop from the container is plain HTTP
  inside the runtime, and the Worker's subrequest to the provider is TLS. Not measured.
* Good, because the pattern, its tests and its failure modes are the three gateways' that are
  already in place.
* Good, because if the gateway is not registered, `model.cyris` does not resolve publicly and
  the call fails. No placeholder or key leaves.
* Bad, because if the Worker lacks the secret, the gateway answers an error naming it, and the run's
  model stages fail as they would in a provider outage. Today a missing key stops the run at its
  config check, before it fetches anything (`config.py:854-857`, `cli.py:412`). The run object can
  keep that behaviour by refusing to start without the secret, as it already refuses to start
  without the hosted domain (`hosted_container.js:74`).
* Bad, because the adapters gain a parameter and the wiring gains a placeholder (above).

### C. AI Gateway with the key stored in Cloudflare

The container calls `gateway.ai.cloudflare.com/v1/{account}/{gateway}/anthropic` with
`cf-aig-authorization`, and the gateway uses the Anthropic key stored as BYOK.

* Key protection: the Anthropic key moves into Secrets Store, but the container then needs
  `CLOUDFLARE_AIG_TOKEN`, a Cloudflare token in its environment. So criterion 1 fails. Per the
  authentication page, that token can send requests through every gateway in the account and spend
  every stored key. This moves the shared credential without removing it.
* Criterion 3: the gateway does not know the tenant. Nothing binds a request to one tenant beyond
  what the container writes into it. No host is restricted, because `enableInternet` is unchanged.
* Code: `AIGatewayClient` speaks only `google/*` (`src/cyris/adapters/ai_gateway_client.py:18-19`),
  so Anthropic through the gateway still needs a base URL on `AnthropicClient`. It also needs a
  gateway, a stored key and a token set up on each deployment.
* Cost and latency: one more network hop through the gateway. *Unverified:* the gateway's price and
  added latency for this traffic.
* Good, as an upstream behind B. The Worker adds `cf-aig-authorization` and forwards to the gateway,
  which keeps the Anthropic key out of even the Worker's environment and adds the gateway's logs.
  Criteria 1 and 3 then hold through B.
* Bad, because the repo's own adapter notes that the gateway keeps a log of every request and
  response body outside cyris (`ai_gateway_client.py:10-13`). Tenants' article text would sit
  there.
* Bad, because it is a new product and a new setup step per deployment, which ADR-0038 set out to
  avoid.
* Bad, because of how it fails. Deleting the stored key stops every request that depends on it at
  once (BYOK page). A placeholder `x-api-key` left in a request makes the gateway skip the stored key,
  and the call fails with a provider authentication error (same page).

### D. Keys in the container (status quo)

* Key protection: none beyond the container. Code running in it reads `os.environ`. The key is
  shared by every tenant, and `enableInternet: true` lets it be sent anywhere.
* Criterion 3: provider calls carry no tenant. The allowance check is the container's own
  (`SpendLedger.spent`), which a compromised container skips. It can reach any host.
* Code, cost and latency: none.
* Bad, because a leaked key means an outage for every tenant when it is revoked, and unbounded
  spend for the operator until then.
* Bad, because `docs/architecture.md:672` stays false.

## More Information

* **Follow-up: turning `enableInternet` off.** This is a separate, later step, with its own card. A
  hosted run reaches only two things directly once this ADR is built:
  * Article pages, through `lengthen_articles` (`bootstrap.py:755-759`,
    `src/cyris/adapters/fetch/article_page.py`), on any publisher's host. They need a fetch gateway
    in the Worker, such as `pages.cyris`, held to the rules a feed URL is held to
    (`hosted_settings_policy.json` `source_url` and `poll`), with each redirect hop checked and a
    size cap. Alternatively, the Worker fetches the pages, as it polls the feeds (ADR-0031).
  * The `egress_probe` in `docker/entrypoint.sh:50-67`, which fetches
    `https://cloudflare.com/cdn-cgi/trace`. With the model call leaving from the Worker, the probe
    no longer measures where the model call leaves from. The hosted run can drop it, or the Worker
    can log the equivalent.

  Then:
  * `Lifecycle` gains an option for `enableInternet`, hard-coded `true` today
    (`container.js:113`). The hosted run object passes `false`, and the default Worker keeps `true`.
    `hosted.test.js:182` asserts `true` today.
  * With `enableInternet: false`, DNS resolves only intercepted names, and non-HTTP traffic is
    denied (outbound traffic page). So every host the run still needs has to be one of at most 128
    intercepts.
* **Follow-up: a Worker-side meter.** The gateway sees each Anthropic response's `usage` and each
  Workers AI answer's `meta.neurons`. It could charge the registry itself, which would close
  ADR-0038's gaps: a container that under-reports, and a run killed before its `finally`. That
  changes ADR-0038's design, so it is its own decision.
* **Follow-up: Workers AI through the `AI` binding.** The Worker could embed through its own binding
  and drop `CLOUDFLARE_EMBEDDING_API_TOKEN`. *Unverified:* whether the binding's answer carries the
  `neurons` the meter prices (ADR-0049).
* Relation to other ADRs: this extends the gateway family of
  [ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md),
  [ADR-0035](0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md) and
  [ADR-0038](0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md). The Worker enforces the
  model pin of
  [ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md). The embedding token
  of [ADR-0049](0049-a-hosted-tenants-embedding-runs-on-the-operators-workers-ai.md) moves to the
  Worker.
* Sources, read 2026-11-30:
  [Containers outbound traffic](https://developers.cloudflare.com/containers/configuration/outbound-traffic/),
  [Durable Object container API](https://developers.cloudflare.com/durable-objects/api/container/),
  [AI Gateway authentication](https://developers.cloudflare.com/ai-gateway/configuration/authentication/),
  [AI Gateway BYOK](https://developers.cloudflare.com/ai-gateway/configuration/bring-your-own-keys/),
  [AI Gateway Anthropic](https://developers.cloudflare.com/ai-gateway/usage/providers/anthropic/),
  [AI Gateway binding methods](https://developers.cloudflare.com/ai-gateway/integrations/worker-binding-methods/).
  The SDK and httpx were read in the wheels `uv.lock` pins (`anthropic` 0.85.0, `httpx` 0.28.1).
* Unverified, in one list:
  * that a handler's own `fetch()` reaches the Internet when the container's `enableInternet` is
    `false` (inferred from the docs' allowlist example);
  * what an outbound handler invocation is billed;
  * whether a handler's subrequest has a wall-clock limit below 120 s;
  * whether the Worker's subrequest leaves from the container's location;
  * AI Gateway's price and added latency;
  * the trust-store paths of this image (option A only);
  * whether the `AI` binding's answer carries neurons.
