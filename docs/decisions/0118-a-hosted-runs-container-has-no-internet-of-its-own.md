---
status: accepted
date: 2026-12-21
decision-makers: "the owner"
---

# A hosted run's container has no internet of its own

## Context and Problem Statement

A hosted tenant's run container starts with the internet open (`enableInternet: true`). Since
[ADR-0055](0055-a-hosted-runs-model-keys-stay-in-the-worker.md) it reaches its database, the
operator's alerts, its allowance and its model through four hosts the Worker answers. Two things
still leave it directly: the article pages a run reads to lengthen a teaser, on any publisher's
host, and a probe of where its requests leave from. ADR-0055 named closing the container as its
follow-up. [ADR-0058](0058-a-run-containers-private-egress-is-left-to-cloudflares-network.md) left
the container's reach of private addresses to Cloudflare's network, as measured once.

The reader journeys now run on the hosted edition, with every request the Worker makes answered
by recorded fakes. A request the container makes for itself goes around them, so the first issue
cannot run there as an end-to-end test.

## Decision Drivers

* An end-to-end run must not reach the network, with no setting that exists only for tests.
* What a tenant's run can reach should be what the Worker lets it reach, by a documented rule, not
  by a measurement of the platform.
* The change must be small and reversible: a run that fails to read pages already falls back to
  the feed's own text.

## Considered Options

* A. Article pages through a host the Worker answers; the container closed
* B. Intercept everything the container sends and pass it on unchanged; the container closed
* C. A test image that sets a proxy; production unchanged
* D. Leave it: the hosted first issue is not an end-to-end test

## Decision Outcome

Chosen option: A, for the hosted run container alone, behind a flag that starts off.

* **Article pages.** A tenant's run asks `pages.cyris` for a page, a fifth host the Worker answers
  for that tenant alone. The Worker fetches it under the rules a feed address is held to
  (`hosted_settings_policy.json`, `source_url`), judges every redirect hop again, and caps the
  size. A page it refuses or cannot read is a page the run does without, as today.
* **The probe.** A hosted run drops it. Its model calls leave from the Worker, so where the
  container's requests leave from decides nothing.
* **The container.** It starts with `enableInternet: false`. The default Worker's containers keep
  `true`.
* **The flag.** One Flagship flag ([ADR-0109](0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)),
  asked per tenant when a run starts, turns all three on together. Off is today's behaviour. It is
  removed, with the old path, once the owner's own tenant has run on it.
* **This supersedes ADR-0058** where the flag is on: a closed container reaches no private address
  because it reaches no address at all, and the Worker's own fetch refuses private ones by
  Cloudflare's documented rule.

### Consequences

* Good, because a hosted run reaches only what the Worker answers, and the hosted first issue can
  run end to end with nothing set for the test.
* Good, because a compromised run container can no longer send anything anywhere on its own.
* Bad, because every article page now crosses the relay between container and Worker, where
  Cloudflare has an open report of response bodies arriving altered
  (cloudflare/containers#270). The database and model calls already cross it. A damaged page
  gives a wrong excerpt with no error. This is accepted, not guarded against.
* Bad, because a site that refuses requests from Workers now refuses the page; the run keeps the
  feed's own text for that article.
* Bad, because the Worker now holds a second reading of redirects and size, beside Python's.
* Neutral: the Cloudflare edition is untouched. Its containers send everything themselves, with
  their own keys, and closing them is a larger decision that waits on this one's results.

### Confirmation

The hosted reader journey "first issue" runs end to end with the flag on: the article pages are
recorded by the fakes as the Worker's requests, and the run ends ok. Worker tests hold the
gateway's rules: a private or local address, each redirect hop, the size cap, another tenant's
props. With the flag off, the container starts as it does today. In production, one run of the
owner's tenant with the flag on ends ok with its pages read.

## Pros and Cons of the Options

### B. Intercept everything and pass it on

* Good, because Python does not change.
* Bad, because the container must trust a CA the platform makes at start, and every page's HTTPS
  is ended and re-made on the relay the open report is about.

### C. A test image that sets a proxy

* Bad, because the image tested is not the image shipped, and a client that ignores the proxy
  reaches the real network: the run would not fail closed.

### D. Leave it

* Bad, because the first issue, the journey a new reader meets first, stays untested on the
  edition that has readers.
