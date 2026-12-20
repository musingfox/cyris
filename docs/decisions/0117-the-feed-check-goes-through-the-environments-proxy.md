---
status: accepted
date: 2026-12-21
decision-makers: "the owner"
---

# The feed check goes through the environment's proxy, and is strict only when it connects itself

## Context and Problem Statement

A reader who pastes a feed's address in the wizard has it fetched once before it is saved
(`src/cyris/adapters/fetch/feed_check.py`). The address is the reader's, so the check must not be
made to fetch the server's own host or network. It resolves the name, refuses an address that is
not public, and connects to the address it resolved, on a transport of its own that reads no proxy
and no CA file from the environment.

Two rules of the project meet there and cannot both hold.

* `docs/spec/outbound-http-honours-environment.md` forbids a custom transport and `trust_env`
  anywhere under `src/cyris`, so that an end-to-end run can send every request through its
  recording proxy. The check has broken that rule since it was written, with no decision recorded,
  and the gate never ran the spec's verify command, so nothing said so.
* The check's own defence needs that transport: only by connecting to the address it resolved can
  it refuse a public name that resolves to a private address.

The end-to-end reader journeys now need the wizard's real path: paste, check, save. Under the
recording proxy the check cannot run at all. The fake host's name does not resolve; resolved to
loopback it is refused; and past both, the request would go around the proxy and trust no test CA.

## Decision Drivers

* An end-to-end test runs Cyris whole, with nothing inside the process patched, and every request
  answered by the proxy that records it.
* The defence against a reader's address reaching the server's own network must not weaken where
  Cyris connects for itself. The Cloudflare edition's container listens on a local port.
* No setting that exists only for tests: it fits none of the four grades, and one that reached
  production would turn the defence off without a sign.
* Behind a forward proxy the client does not choose the address that is connected to: the proxy
  resolves the name. A client-side test of the resolved address says nothing there.

## Considered Options

* A. Through the environment's proxy when it sets one; strict when it does not
* B. Read how the address is written, in every edition, and drop the strict transport
* C. Move the Cloudflare edition's check into its Worker, beside the hosted one
* D. A switch in the environment that turns the address test off
* E. Replace the check inside the test's subprocess

## Decision Outcome

Chosen option: A. The spec gives way for this one file, by this record; the defence does not.

* **Which path a request takes.** Only the process's own environment variables say whether there is
  a proxy (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`). The operating system's proxy
  settings are never read: a reader with a proxy app running must not be moved to the looser path
  unasked. The strict transport stays the default of the one client; a proxy is mounted only for
  what those variables name. A request that matches no mount, a host `NO_PROXY` names, and a
  redirect to a scheme with no proxy all fall to the strict transport.
* **Every hop is judged again.** The first address, each redirect, and a feed linked from a page:
  each has its scheme checked, its path chosen, and the written-form test run before it is sent.
* **The written-form test runs on both paths.** It refuses a scheme that is not http or https, an
  address with a user or password in it, a host written as an address that is not public in any
  spelling (`127.1`, `2130706433`, `0x7f.1`, an IPv4-mapped IPv6 one), a host of one label, and
  the local names and suffixes. What a local reader may subscribe to today stays allowed: a public
  address written as numbers, and a port other than 80 and 443. The hosted Worker's rule is
  stricter and is not copied here.
* **Through a proxy, the name is not resolved here.** The proxy resolves it. What is refused there
  is what the written-form test refuses.
* **The spec.** `outbound-http-honours-environment.md` names this file as its one exception and
  its verify command leaves that file out. The verify command joins `scripts/check.sh`, so the
  next adapter that copies the exception fails the gate.

### Consequences

* Good, because the end-to-end journey runs the shipped check: its parsing, its redirects, its size
  limit, with every request recorded.
* Good, because where Cyris connects for itself nothing changes: the Cloudflare container and the
  compose file set no proxy.
* Good, because the standing break of the spec ends as a recorded exception the gate now holds.
* Bad, because a deployment that sets a proxy relies on that proxy to keep requests from its own
  network. A public name that resolves to a private address is no longer refused there.
* Bad, because the end-to-end run takes the proxy path, so the strict transport is never run by it.
  Its unit tests are the only thing that holds it.
* Bad, because the client now has two paths, and the choice between them leans on how httpx matches
  a proxy to an address.
* Bad, because proxy settings httpx cannot use (a SOCKS proxy without its package, an unknown
  scheme, a `NO_PROXY` entry it cannot read, a missing CA file) fail every feed check as
  unreachable, with a warning in the log. The server still starts, and no check goes around the
  proxy the environment names.

### Confirmation

Unit tests of the check: with no proxy in the environment, a name that resolves to a private
address is refused and the connection goes to the resolved address; with a proxy, the request goes
to it and a local name, a one-label host and each spelling of a private address are refused before
anything is sent; a host `NO_PROXY` names, and a redirect to a scheme with no proxy, take the
strict transport; the operating system's proxy settings change nothing. The reader journey adds a
feed by the wizard's own two requests, and the feed's fake records the check's request and the
run's. A self-check removes the feed's fake and the run fails on an unclaimed request.

## Pros and Cons of the Options

### B. Read how the address is written, in every edition

* Good, because it is one path and no transport of our own; the spec holds with no exception.
* Bad, because a public name that resolves to loopback is fetched. Nobody has measured what the
  Cloudflare container can reach on its own host. With that measured and found empty, this is the
  simpler end state, and A can become it.

### C. Move the Cloudflare edition's check into its Worker

* Good, because the request leaves from the Worker, never from beside the container's listener.
* Bad, because it is two implementations to keep answering alike, and far more than this needs.

### D. A switch in the environment that turns the address test off

* Bad, because it is a setting for tests alone, and one that reached production would remove the
  defence with nothing to show it.

### E. Replace the check inside the test's subprocess

* Bad, because what is tested is then not what ships, and it does nothing for the other editions.

## More Information

Reading only how an address is written has a precedent in the teaser's page read
([ADR-0053](0053-a-teasers-page-read-does-not-resolve-names.md)), and the hosted Worker's feed
check does the same ([ADR-0113](0113-a-hosted-save-fetches-a-new-feed-once.md)); this decision
changes neither. What a run container can reach was measured for
[ADR-0058](0058-a-run-containers-private-egress-is-left-to-cloudflares-network.md); the app
container's own host has not been.
