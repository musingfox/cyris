---
status: accepted
date: 2026-12-24
decision-makers: "the owner"
---

# The operator can switch every hosted run's model to Gemini, which goes only through the AI Gateway

## Context and Problem Statement

Every hosted tenant runs the model the policy pins (`provider` and `model` in
`workers/app/src/hosted_settings_policy.json`, [ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md)),
and that has been Anthropic's `claude-haiku-5-5`. On 2026-12-06 the owner decided a reader does not
choose the model. On 2026-12-09 the owner decided how the operator moves off Anthropic when they
need to: by hand, changing the policy and deploying, with Gemini as the other model. Nothing falls
back on its own, and Gemini's calls go through the same AI Gateway as Anthropic's
([ADR-0078](0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md)).

The run container holds no key and reaches its model only through the Worker's model gateway
([ADR-0055](0055-a-hosted-runs-model-keys-stay-in-the-worker.md)), and ADR-0055 lets that gateway
answer two routes and nothing else: Anthropic's Messages and Workers AI's run. A Gemini run needs a
route of its own.

## Decision Drivers

* No credential in a container (ADR-0055).
* The AI Gateway's spend cap in front of every model call, whichever provider (ADR-0078).
* A tenant's spend metered where it is now, in the run, at the model's own rate card
  ([ADR-0038](0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md)); the Worker still
  meters nothing, which ADR-0055 leaves to another decision.
* An Anthropic policy that behaves exactly as before.

## Considered Options

* Gemini's own `generateContent`, through the AI Gateway's Google AI Studio endpoint.
* Gemini through the AI Gateway's OpenAI-compatible endpoint.
* Gemini straight to Google with a `GEMINI_API_KEY` on the Worker.

## Decision Outcome

Chosen option: "Gemini's own `generateContent` through the AI Gateway's Google AI Studio endpoint",
because the run's `GeminiClient` already speaks it: the client only needs a different root, and the
Worker makes the same `fetch` as for a Messages call through the gateway, with another path.

* **The switch is the policy.** The operator sets `provider` to `gemini` and `model` to the Gemini
  model, or leaves `model` empty for Gemini's default in `src/cyris/provider_defaults.json`, and
  releases the hosted Worker. The two fields change together: under a Gemini provider, a Claude model
  left in `model` is one Google does not have, so every call fails. The run (`pin_tenant_settings`) and the Worker read
  the same file.
* **One model route per policy.** Under a Gemini policy the gateway answers
  `POST /t/<tenant>/google-ai-studio/v1beta/models/<model>:generateContent`, for the policy's model
  alone, and refuses the Messages route with 403. Under an Anthropic policy it answers Messages as
  before and refuses the Gemini route. The embedding route does not change. No other Gemini method,
  streaming included, is answered.
* **Only through the AI Gateway.** The Worker posts the call to
  `https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/google-ai-studio/v1beta/models/<model>:generateContent`
  with the three `cf-aig-*` headers ADR-0078 set out, `content-type`, and nothing else: no
  `x-goog-api-key`, so the gateway uses the Google AI Studio key stored in it (BYOK). The Worker
  holds no Google key. With `CYRIS_HOSTED_AI_GATEWAY_ID` unset, or the gateway's token or account
  missing, `missingModelKey` names what is missing, the run is not started, and a call is answered 503;
  it never goes to Google directly, which would pass the cap.
* **The run.** `build_deps` sends a Gemini policy's calls to its model gateway's
  `google-ai-studio` route (`GEMINI_ROUTE` in `src/cyris/adapters/hosted_spend.py`) with the same
  stand-in key it sends Anthropic. `MeteredLLM` meters each answer's `usageMetadata`, thinking as
  output, at `_PRICES_PER_MTOK` in `src/cyris/domain/models.py`: `gemini-3.5-flash-lite` at 0.30 USD
  in and 2.50 USD out per million tokens, read on Google's pricing page on 2026-11-12 and again on
  2026-12-24.
* **The settings page.** Under a Gemini policy, `heldSecrets` names `GEMINI_API_KEY` held while the
  Worker can call the gateway, as it names `ANTHROPIC_API_KEY`, so no reader's page says the key is
  missing.

### Consequences

* Good, because one edit and one release move every tenant, and one more moves them back.
* Good, because the gateway's cap and its per-tenant log cover Gemini's calls as they cover
  Anthropic's.
* Bad, because a run that is going as the release lands may call the old provider's route on the new
  Worker, which refuses it: that issue falls back to excerpts.
* Bad, because the switch needs the gateway's Google AI Studio provider key, which the operator adds
  by hand, and nothing checks it before a run does. A gateway with no stored key falls back to Unified
  Billing unless "Require provider credentials" is on (ADR-0078).
* Bad, because changing the provider behind a category still needs the readers mailed first, which
  `docs/hosted-tenants.md` asks for; the code does not hold the operator to it.

### Confirmation

`workers/app/test/hosted_model.test.js` (*the model gateway under a Gemini policy*) holds the URL and
headers, the refusals, the 503 and the refused start with no gateway named, and `heldSecrets`; the
tests above it hold the Anthropic policy unchanged. `tests/test_hosted_model_gateway.py` runs a
tenant's digest under a Gemini policy and checks that every call goes to its gateway and that the
ledger is charged Gemini's rates; `tests/test_hosted_config.py` holds the run's route to the Worker's.
Not yet checked on a real gateway: that its Google AI Studio provider takes the stored key, prices
`gemini-3.5-flash-lite`, answers 429 past the cap, and stores no payload. The operator checks these
before switching.

## Pros and Cons of the Options

### The OpenAI-compatible endpoint

* Good, because one request shape could serve every provider the gateway has.
* Bad, because the run would need a new client for it, and `GeminiClient`'s JSON mode, thinking
  level and billed-error handling would have to be redone in that shape.

### Straight to Google with a Worker key

* Good, because nothing new is set up on the gateway.
* Bad, because no cap stands in front of the call, against the owner's decision of 2026-12-09.

## More Information

* Supersedes ADR-0055 in part: only "two routes, nothing else". The gateway now has three, of
  which a policy answers two: its provider's model route and the embedding route.
* [Google AI Studio provider](https://developers.cloudflare.com/ai-gateway/usage/providers/google-ai-studio/),
  read 2026-12-24; [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) and
  [generateContent](https://ai.google.dev/api/generate-content), both now served from
  `aistudio.google.com`, read 2026-12-24.
