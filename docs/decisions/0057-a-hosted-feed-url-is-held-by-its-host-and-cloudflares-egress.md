---
status: accepted
date: 2026-12-01
decision-makers: ""
---

# A hosted tenant's feed URL is held by how its host is written, and Cloudflare's egress refuses a private address

## Context and Problem Statement

[ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md) holds a tenant's feed
URL, at the save and at every hop of the hosted poll, to rules on how its host is written: http(s)
on a standard port, no user name or password, a domain and not an IP literal, and no local or
service name (`urlRefusal`, `workers/app/src/hosted_settings_rules.js`). It looks up no name, and
its consequences named the gap that left: a public name that resolves to a private address passes,
bounded only by the claim that Cloudflare's egress does not reach a private network. Cloudflare's
documentation states that bound for a TCP socket and not for `fetch()`, so the claim was
unverified, and a security review asked that the URL accept only public addresses.

Does the hosted Worker have to resolve a feed's name itself to keep a tenant's feed off private
addresses?

## Decision Drivers

* A tenant names the URLs the hosted Worker fetches every hour, from inside Cloudflare's network.
* A check the Worker makes must hold for the address its `fetch()` actually connects to.
* Each hop of a poll is one subrequest of the tenant's Durable Object invocation; a lookup per hop
  doubles them.
* [ADR-0053](0053-a-teasers-page-read-does-not-resolve-names.md) already settles the same question
  for the run container's page reads: refuse by how the host is written, resolve no name.

## Considered Options

* Resolve no name, and rely on `fetch()`'s egress refusing a private address, measured once
* Resolve each hop's name over DNS-over-HTTPS first, and refuse one that points at a private or
  reserved address

## Decision Outcome

Chosen option: "resolve no name, and rely on `fetch()`'s egress", which the owner chose on
2026-12-01 after the measurement below. The rules of ADR-0040's *Sources* and *At every poll* stand
as they are. This record replaces ADR-0040's consequence that "a public name that resolves to a
private address passes the check": it passes the check, and `fetch()` then refuses it.

**The measurement.** On 2026-12-01 a throwaway Worker on the hosted Worker's account, with the
hosted Worker's `compatibility_date` (2026-06-01), fetched nine URLs with `redirect: "manual"` from
the SJC colo, and was deleted afterwards. Five public names that a public resolver answered with a
private address (`127.0.0.1.sslip.io`, `localtest.me`, `10.0.0.1.sslip.io`,
`192.168.1.1.sslip.io` and `169.254.169.254.sslip.io`) each got Cloudflare's own 530 with
`error code: 1016`, an
[origin DNS error](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1016/),
and reached no host. Three IP literals (`127.0.0.1`, `10.0.0.1`, `169.254.169.254`) got 403 with
`error code: 1003`,
[direct IP access not allowed](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1003/).
`example.com`, the control, got 200.

### Consequences

* Good, because no lookup is added to any hop, and the hosted poll and the run container's page
  reads (ADR-0053) answer the question the same way.
* Good, because the refusal is made where the connection is made, so a name whose answer changes
  between a lookup and the fetch gains nothing.
* Bad, because the bound is Cloudflare's behaviour, measured once, not a documented guarantee for
  `fetch()`: the documentation states it only for
  [TCP sockets](https://developers.cloudflare.com/workers/runtime-apis/tcp-sockets/). A change on
  Cloudflare's side would reopen the gap with no test in this repository to notice.
* Bad, because the measurement did not cover a fetch made inside a Durable Object, where the hosted
  poll runs, nor other colos, nor a name resolving to a private IPv6 address.
* Neutral, because a hosted Worker bound to a private network (a Workers VPC binding or a Tunnel)
  would change the premise, and this decision would need revisiting before such a binding is added.

## Pros and Cons of the Options

### Resolve no name, and rely on `fetch()`'s egress

* Good, because nothing to build, and the check holds where the connection is made.
* Bad, because it rests on a measured behaviour, not a documented one.

### Resolve each hop's name over DNS-over-HTTPS first

* Good, because the refusal would be the Worker's own, named in its log.
* Bad, because `fetch()` resolves the name again on its own, so a name answering with a short TTL
  passes the lookup and points elsewhere at the fetch: the check looks like a guarantee and is not.
* Bad, because it adds a subrequest per hop: up to 30 feeds of 6 hops each per tenant per tick.

## More Information

* Supersedes in part [ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md):
  its consequence on a public name that resolves to a private address, and the "DNS-based
  private-address checks" its *More Information* left out of that decision. The rest of ADR-0040
  stands.
* A run container is not bound the same way: one started with `enableInternet: true` reaches any
  host unless an outbound interception blocks it
  ([outbound traffic](https://developers.cloudflare.com/containers/configuration/outbound-traffic/)).
  Its page reads are ADR-0053's.
