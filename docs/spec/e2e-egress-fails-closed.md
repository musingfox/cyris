---
id: e2e-egress-fails-closed
status: accepted
scope:
  - "tests/e2e/**"
  - "tests/test_e2e_*.py"
verify: check:uv run pytest tests/test_e2e_digest.py::TestSelfChecks tests/test_e2e_fakes.py -q
related: [outbound-http-honours-environment, e2e-asserts-what-the-fakes-received]
source: e2e-fake-edges
adr: null
---

An end-to-end run must be able to reach only the fakes, and any request no fake claims
must fail the test.

The run is a `cyris` subprocess whose environment is built from nothing, never copied
from the developer's shell or CI. It holds the proxy variables pointing at the local
proxy, `SSL_CERT_FILE` naming a bundle that contains only the test CA, and fake
credentials. Its `cyris.toml` and `.env` sit together in a temporary directory, because
cyris reads the `.env` beside its config file, so the repo's real `.env` is never loaded.
A Worker edition's run is a Node process holding the Worker under wrangler's test
harness, its environment built the same way: the proxy variables, which wrangler applies
to every fetch the Worker and its Durable Objects make (loopback addresses aside, which it
never proxies), `SSL_CERT_FILE` with Node told to read it, and fake secrets handed to the
harness. Its Wrangler config is copied into the temporary directory, so no `.env` beside
the repo's config is loaded. A container the Worker starts holds no proxy and no address
of the fakes, so it must have no internet of its own: the test turns on the flag that
starts the hosted run container closed (ADR-0118), and whatever the run reaches it asks of
the Worker, whose fetch is proxied. A request the container sends past the Worker is
refused by the runtime and shows in no record, so the receipts catch it only by what it
leaves undone. One exception to reaching only the fakes: building the image and pulling
the runtime's sidecar reach the real registries, since they make the environment rather
than run cyris; the Docker CLI wrangler runs gets the engine's address and where its
plugins are, no login and no proxy.
The proxy hands each request to the fake that claims its host and path, answers every
other request with an error, and records it. After the run, the test asserts that this
record is empty.

Out of scope: which APIs each fake mirrors. That list lives in the fake module beside
the code that answers, not here.

A violation is silent. A copied environment carries a real token or the system CA
bundle, so a request no fake claims can still reach the real service: it posts to the
real Discord, spends real LLM credit or writes to the production D1. An adapter that
swallows errors lets a missing fake pass the same way. Either way the run ends ok and
the suite is green.

`verify` runs the suite's self-tests and the proxy's own tests. One run drops the
Discord fake and must report the unclaimed request rather than pass; the proxy tests
send a request the addon cannot parse, and one under a connection strategy that would
dial out, and a local listener must receive neither.
