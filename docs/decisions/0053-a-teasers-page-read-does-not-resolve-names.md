---
status: accepted
date: 2026-11-29
decision-makers: ""
---

# A teaser's page read refuses a non-public address by how the host is written, and resolves no name

> Amended by [ADR-0058](0058-a-run-containers-private-egress-is-left-to-cloudflares-network.md)
> (2026-12-01): the premise below, that a run container has nothing listening and no private
> network, was measured for a hosted run container there, and the container's egress is left
> without an interception.

## Context and Problem Statement

After the holds and before the pipeline, a run reads each teaser's page
(`Deps.lengthen_articles`, `adapters/fetch/article_page.py`): an RSS article whose text is shorter
than `digest.summarize_snippet_length` has its own page fetched, and the longer of the two texts
goes to the pipeline. The read follows redirects, so it asks the article's address and every hop
after it.

Which addresses does the read refuse, and does it resolve a hostname to find out where it points?

## Decision Drivers

* The Cloudflare run container has nothing listening locally and no private network.
* Resolving names here would break
  [`docs/spec/outbound-http-honours-environment.md`](../spec/outbound-http-honours-environment.md).

## Considered Options

* Refuse by how the host is written, and resolve no name
* Also resolve each hostname, and refuse one whose DNS points at a private address

## Decision Outcome

Chosen option: "refuse by how the host is written, and resolve no name", which the owner accepted
on 2026-11-03.

On the first address and every redirect hop, only `http(s)` is asked, and a host written as a
non-public IP address (in any IPv4 spelling a resolver reads, such as `127.1` or `2130706433`), or
as `localhost` or a name under it, is refused.

### Consequences

* Good, because the read keeps to `docs/spec/outbound-http-honours-environment.md`.
* Bad, because a hostname whose DNS points at a private address is still asked. The owner accepted
  that risk, since the Cloudflare run container has nothing listening locally and no private
  network.

## Pros and Cons of the Options

### Refuse by how the host is written, and resolve no name

* Good, because it keeps to the outbound-HTTP spec.
* Bad, because a name that resolves to a private address passes.

### Also resolve each hostname

* Good, because a name pointing at a private address would be refused too.
* Bad, because resolving names here would break `docs/spec/outbound-http-honours-environment.md`.

## More Information

Extracted on 2026-11-29 from `docs/architecture.md` at commit `c1279186`: lines 537–548 (§3.2,
the paragraph on a teaser's page), the decision and its reason at lines 542–548.
