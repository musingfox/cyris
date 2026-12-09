---
status: accepted
date: 2026-12-09
decision-makers: "the owner"
---

# A hosted run's Messages call can go through the operator's AI Gateway, which holds the Anthropic key

## Context and Problem Statement

The operator pays for every hosted tenant's model calls. What holds that bill down is each tenant's
monthly allowance, which the run reports itself ([ADR-0038](0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md))
and the Worker checks only as a run starts
([ADR-0055](0055-a-hosted-runs-model-keys-stay-in-the-worker.md)). Nothing counts money where the
call leaves. The owner decided to add a cap there, with AI Gateway.

ADR-0055 weighed AI Gateway as its option C, rejected it as a path from the container, and noted it
could sit behind the chosen gateway as an upstream. This record does that.

## Decision Drivers

* A cap on money that does not depend on what a container reports.
* No credential in a container (ADR-0055).
* No prompt or answer, which hold tenants' article and newsletter text, kept in the gateway's log.
* A merge that changes nothing until the operator has set the gateway up.

## Considered Options

* Keep the direct call to Anthropic.
* The Worker sends the Messages call to the gateway's Anthropic endpoint, with a token.
* The Worker calls the gateway through a Workers AI binding, with no token.

## Decision Outcome

Chosen option: "the gateway's Anthropic endpoint", because it is the same `fetch` the Worker already
makes, with another URL and other headers: the redirect rule and the answer passed back as it came
stay as they are.

* The var `CYRIS_HOSTED_AI_GATEWAY_ID` (grade B, `workers/app/src/router.js`) turns it on. Unset, which
  is how `wrangler.hosted.toml` ships, the call goes to Anthropic as ADR-0055 says.
* Set, `ModelGateway` posts to
  `https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/anthropic/v1/messages` with
  `cf-aig-authorization` from the Worker's `CLOUDFLARE_AIG_TOKEN`, `cf-aig-metadata: {"tenant":"<id>"}`
  and `cf-aig-collect-log-payload: false`. It sends no `x-api-key`, so the gateway uses the Anthropic
  key stored in it (BYOK).
* Set without the token or the account id, the call is answered 503 and the run is not started
  (`missingModelKey`). It never goes to Anthropic instead: that call would pass the cap.
* The embedding route does not change. Each tenant's monthly allowance stays; the gateway's cap is a
  second line.

### Consequences

* Good, because a cap the container cannot skip stands in front of every Messages call, and the
  gateway's log can split cost by tenant.
* Bad, because the cap is loose. Cost is recorded after a call ends, so concurrent calls can pass it;
  a model the gateway has no price for does not count; and a policy the gateway cannot evaluate lets
  the call through ([policies](https://developers.cloudflare.com/ai-gateway/features/policies/)).
* Bad, because a capped call gets a 429, which the run's client retries twice before the stage falls
  back to excerpts. The issue is published degraded, and no run alert is sent for that.
* Bad, because `AI Gateway Run` cannot be scoped to one gateway: the token on the hosted Worker can
  spend the stored keys of every gateway in the account
  ([authentication](https://developers.cloudflare.com/ai-gateway/configuration/authentication/)).
* Bad, because the log keeps each call's metadata, the tenant id among them, outside cyris. A gateway
  of an account whose first gateway predates 2026-09-24 keeps it until it is deleted
  ([legacy logs](https://developers.cloudflare.com/ai-gateway/observability/logging/legacy-logs/)).
* Bad, because a gateway with no stored key falls back to Cloudflare's Unified Billing unless
  "Require provider credentials" is on
  ([credential precedence](https://developers.cloudflare.com/ai-gateway/features/unified-billing/#credential-precedence)).
  That setting is the operator's, not the code's.

### Confirmation

`workers/app/test/hosted_model.test.js` holds the URL and headers, the refusal without the token, and
the direct call while the var is unset; `workers/app/test/hosted.test.js` that no container starts.
Not yet checked on a real gateway: that it prices `claude-haiku-5-5`, answers 429 past the cap and
stores no payload. The operator checks all three before setting the var.

## Pros and Cons of the Options

### Keep the direct call

* Good, because no second service holds the key or sees the calls.
* Bad, because no cap stands where the call leaves.

### The gateway through a Workers AI binding

* Good, because no token is needed, so none can reach another gateway
  ([binding methods](https://developers.cloudflare.com/ai-gateway/integrations/worker-binding-methods/)).
* Bad, because it is a second way to call, with a binding of its own, where the Worker passes a
  request and its answer through today.

## More Information

* Supersedes ADR-0055 in part: only "the Messages call goes to `api.anthropic.com` with the Worker's
  `x-api-key`", and only while the var is set.
* [Anthropic provider](https://developers.cloudflare.com/ai-gateway/usage/providers/anthropic/),
  [BYOK](https://developers.cloudflare.com/ai-gateway/configuration/bring-your-own-keys/),
  [custom metadata](https://developers.cloudflare.com/ai-gateway/observability/custom-metadata/),
  [logging](https://developers.cloudflare.com/ai-gateway/observability/logging/), all read 2026-12-09.
  The same day, the [spend limits](https://developers.cloudflare.com/ai-gateway/features/spend-limits/)
  page called them deprecated in favour of policies, so the setup uses a policy.
