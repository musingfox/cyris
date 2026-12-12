---
status: accepted
date: 2026-12-12
decision-makers: "the owner"
---

# A hosted tenant's newsletter sources are capped apart from its feeds

## Context and Problem Statement

A hosted tenant held at most 30 sources, RSS feeds and newsletters counted together
([ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md),
[ADR-0050](0050-mail-from-an-unknown-sender-becomes-a-source-the-reader-keeps-or-stops.md)). A feed
costs a fetch at every poll. A newsletter is pushed to the tenant's address and costs no fetch, so
a reader's newsletters took places a feed could use, and a full cap left a new sender's mail to be
dropped after its 8-day hold.

## Decision Drivers

* The feed cap bounds what a poll fetches.
* A forged or spam sender to a leaked address becomes a source, so newsletter sources need a bound.
* AI spend is already bounded by the monthly allowance
  ([ADR-0038](0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md)).

## Considered Options

* One cap over both kinds, as before.
* No cap on newsletter sources.
* A cap of its own for each kind.

## Decision Outcome

Chosen option: "a cap of its own for each kind": 30 RSS feeds (`max_sources`) and 100 newsletter
sources (`max_newsletter_sources`), each counted without stopped sources. They are beta values; paid
plans may set them later.

The newsletter cap holds where a newsletter source starts to count: a run making one, a restore of
a stopped one, and the operator's newsletter-source route. This replaces the 30 sources counted
together in ADR-0040 and ADR-0050.

### Consequences

* Good, because newsletters no longer take a feed's place.
* Bad, because a leaked address can now make up to 100 sources, ten a run, and their mail spends
  the tenant's AI allowance.
* Bad, because a run still checks the cap against its own copy of the sources, so a restore made
  during a run can take the tenant past it.
