---
status: accepted
date: 2026-12-01
decision-makers: ""
---

# A run container's egress to a private address is left to Cloudflare's network, with no interception

> Superseded in part by [ADR-0118](0118-a-hosted-runs-container-has-no-internet-of-its-own.md) (2026-12-21): where its flag is on, a hosted run's container starts with no internet, and its article pages are fetched by the Worker.

## Context and Problem Statement

A hosted run reads each teaser's page (`adapters/fetch/article_page.py`), and the address is a link
in a feed the tenant chose. [ADR-0053](0053-a-teasers-page-read-does-not-resolve-names.md) refuses an
address by how its host is written and resolves no name, on the premise that the run container has
nothing listening locally and no private network. That premise was not measured, and the container
starts with `enableInternet: true` (`workers/app/src/container.js`), which Cloudflare documents as
reaching any host unless an outbound interception blocks it
([outbound traffic](https://developers.cloudflare.com/containers/configuration/outbound-traffic/)).

Should a hosted run container intercept its outbound HTTP and refuse private and reserved address
ranges?

## Decision Drivers

* A tenant's feed decides which addresses a run's page reads ask.
* A run container holds no model key
  ([ADR-0055](0055-a-hosted-runs-model-keys-stay-in-the-worker.md)), and runs as `CYRIS_ROLE=run`
  (`workers/app/src/hosted_container.js`): one pass, no server listening.
* [`docs/spec/outbound-http-honours-environment.md`](../spec/outbound-http-honours-environment.md)
  governs how the run's outbound HTTP is routed.

## Considered Options

* No interception: leave a private address to Cloudflare's container network, measured once
* Intercept outbound HTTP before each start and refuse private and reserved ranges

## Decision Outcome

Chosen option: "no interception", which the owner chose on 2026-12-01 after the measurement below.
ADR-0053's rule for the page read stands.

**The measurement.** On 2026-12-01 a throwaway container application on the hosted account, a
`lite` instance started with `enableInternet: true` and the hosted Worker's
`compatibility_date`, was asked from inside to connect to private and reserved addresses, and was
deleted with its images afterwards. The container's own address was `10.0.0.1/24` with the gateway
at `10.0.0.254`, and its resolvers public ones, which answer a name like `10.0.0.1.sslip.io` with
the private address it names.

* `169.254.169.254`, and a name resolving to it, timed out: no metadata service answered.
* `172.16.0.1`, `192.168.0.1`, `100.64.0.1`, the gateway on ports 22, 53, 80, 443 and 8080,
  and `fd00::1` accepted the TCP connection within 25 ms and reset it as soon as any data was sent,
  HTTP or TLS alike: no answer came back.
* The container's own addresses refused port 80, where nothing listened.
* `example.com` answered 200.

### Consequences

* Good, because nothing is added to the start path or the run, and the page read keeps to the
  outbound-HTTP spec.
* Good, because no private service or metadata endpoint answered a run container, and a run
  container has no server of its own for a name resolving to loopback to reach.
* Bad, because the bound is Cloudflare's network behaviour, measured once, from one location, on a
  `lite` instance where hosted runs use `basic`, and for TCP only; a change on Cloudflare's side
  would reopen it with no test in this repository to notice.
* Neutral, because a run container that one day serves a port, or a container bound to a private
  network, changes the premise, and this decision needs revisiting before either.

## Pros and Cons of the Options

### No interception

* Good, because no code, and the page read keeps one rule with the hosted poll
  ([ADR-0057](0057-a-hosted-feed-url-is-held-by-its-host-and-cloudflares-egress.md)).
* Bad, because it rests on a measured behaviour, not a documented one.

### Intercept outbound HTTP and refuse private ranges

* Good, because the refusal would be the deployment's own, whatever Cloudflare's network does.
* Bad, because every start registers an interception and every page read passes through a Worker
  entrypoint, for ranges that answered nothing when measured.
* Bad, because only HTTP and HTTPS can be intercepted, so the guarantee would still not cover
  everything a container could send.

## More Information

* Adds to [ADR-0053](0053-a-teasers-page-read-does-not-resolve-names.md): the measured basis of its
  premise for a hosted run container. ADR-0053's decision is unchanged.
