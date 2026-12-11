---
status: proposed
date: 2026-12-10
decision-makers: "the owner"
---

# A hosted reader's AI tool can register itself for OAuth

> Amended by [ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) (2026-12-11): a registered client's record lasts 180 days, not 90, and a grant is no longer bound to the session that approved it.

## Context and Problem Statement

[ADR-0084](0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md) lets a hosted reader's AI tool
connect to `/mcp` over OAuth, with the grant bound to the signed-in session that approved it. A
client could only identify itself by a Client ID Metadata Document (CIMD): dynamic client
registration (DCR, RFC 7591) was off, and whether to open it for Gemini's web app and grok.com was
left to the owner.

What those tools do, as read on 2026-12-10:

* **Gemini on the web** adds a custom MCP server under Settings → Connected Apps → Custom apps,
  by its URL, for a personal Google Account in the US, 18 or older, with Gemini Apps History on, in
  English. "If the server doesn't support Dynamic Client Registration", the user enters credentials
  by hand; there is no field for a bearer (Google's help article *Connect custom apps to Gemini*,
  answer 17209137). It has been seen registering by CIMD, with a client id under
  `https://accountlinking.google.com/clientidmetadata/user_bound_provider/` and a callback on
  another Google host, which Google does not document (homeassistant-ai/ha-mcp issue 1787; *State of
  CIMD adoption*, gofranz.com). Google's Connected Apps callbacks are
  `https://oauth-redirect.googleusercontent.com/r/*` and `/a/*` (Google's *Connected apps: MCP
  OAuth* guide).
* **grok.com** adds a custom connector at grok.com/connectors by its URL "and complete[s] any
  required authentication", for every Grok user; on Grok Business and Enterprise an admin adds it
  first (docs.grok.com, *Connectors* and *Connector management*). Integrators, not xAI, report that
  it takes OAuth alone, no fixed bearer, and registers by DCR as a public client with PKCE and the
  callback `https://grok.com/connectors-oauth-exchange-code/` (dinglebear-ai/unraid issue 390;
  twentytwohundred/wiki, *grok-connector-setup*). No CIMD was found.
* **Grok Bot**, xAI's desktop agent app, takes a server URL with optional headers, a bearer among
  them, and OAuth 2.1 with PKCE, by a pre-registered client, DCR or CIMD (docs.grok.com, *Grok Bot:
  computer and apps*, *MCP*).

On 2026-12-10 the owner decided that Gemini on the web and grok.com get OAuth, so the hosted
authorization server enables DCR beside CIMD, and that Grok Bot is offered too. A grant keeps
ADR-0084's contract unchanged: it opens what a token that manages sources opens, is bound to the
session that approved it, opens nothing once that session ends or the tenant is not `active`, and
the routes that answer anyone are limited per address.

This record writes that down and settles how registration is fitted: which redirect URIs a client
may register and use, how long a registration lasts, what it keeps, what the consent card says of
a registered client, and what limits the endpoint.

## Decision Drivers

* The owner's decision of 2026-12-10, and ADR-0084's grant contract, unchanged.
* A route that answers anyone does not let a stranger write to KV without bound (ADR-0084).
* A deletion erases everything that holds a reader's address or lets a reader in
  ([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)).
* A name a client gives itself is not shown as checked.
* With no `OAUTH_KV` binding, every route answers as before.
* The MCP specification of 2026-07-28 deprecates DCR for new implementations in favour of CIMD
  (`@cloudflare/workers-oauth-provider` 1.4.2, `docs/authorization-server.md`, *Dynamic Client
  Registration*); the tools above still use it.

## Considered Options

How a client registers:

* CIMD alone
* CIMD and DCR
* A static client per tool, made by the operator

Which redirect URIs a registered client may list:

* The library's rules, with no `clientRegistrationCallback`
* A callback that refuses any listed URI the library would not send a code to
* A callback that admits only known callback hosts

How long a registration lasts:

* The library's default, 90 days, renewed while the client is used
* A session's lifetime, 14 days

## Decision Outcome

Chosen: "CIMD and DCR", "the library's rules, with no `clientRegistrationCallback`", and "the
library's default, 90 days, renewed while the client is used".

### The route

`POST /oauth/register` on the reader host, the library's RFC 7591 endpoint
(`clientRegistrationEndpoint`, `workers/app/src/hosted_oauth.js`), only while the Worker has OAuth,
as ADR-0084's other routes; without the `OAUTH_KV` binding it is the fixed 404. The authorization
server's metadata names it as `registration_endpoint`, and still says
`client_id_metadata_document_supported: true`. A client registers as a public client
(`token_endpoint_auth_method: "none"`, which grok.com uses) or a confidential one, whose secret the
library keeps as a hash. Registering makes no fetch and needs no session; a registered client gets
nothing until a reader approves it at `/authorize`, and from there the grant is ADR-0084's: consent
for a live session of an active tenant, the code exchanged with PKCE, and every request and refresh
asking the registry for the session. Nothing the client registered decides the tenant.

### The redirect URIs

The library's rules stand, and nothing tightens or loosens them. A redirect URI with a dangerous
scheme (`javascript:`, `data:` and the like), a fragment or userinfo is refused, and so is a
registration none of whose URIs is `https` or `http` on a loopback host. A registration that lists
such a URI beside a remote `http` or private-use one (`com.example.app:/callback`) is stored as
sent, but an authorization request naming the non-compliant one is refused before any card, with
`oauth.invalid`, since the library takes a request's URI only when it is `https` or loopback `http`.
Such URIs can be stored, and never used. A client such as Cursor lists a private-use callback
beside its web one, and refusing the whole registration would lock it out for a URI no code is ever
sent to.

Private-use schemes stay off (no `allowPrivateUseRedirectUris`). Any app on a device can claim such
a scheme, so a code sent there may reach another app than the one the reader meant, and its URI has
no host for the card to name or for the card's `form-action` to allow. Neither Gemini's web app nor
grok.com needs one: both have `https` callbacks.

### The consent card

A registered client's name is the one it gave itself. The card says so (`oauth.unverified`) and
never says it is published by a domain, since a registration has none; the library gives a
`clientDomain` only for a CIMD client. It names the host access goes to, `grok.com` for grok.com,
as it does for every client, so that is what the reader can check. A CIMD client whose callback is
on another host than its document, as Gemini's is, keeps its card: published by its client id's
host, access sent to its callback's host.

### What OAUTH_KV holds for a registration

One record per registered client, under `client:<id>`, the id a random value the library makes: the
metadata the client sent (its name, redirect URIs, its own URLs, its contacts, grant and response
types and authentication method), its registration date and expiry, and for a confidential client
the hash of its secret. It is written by whoever registers, before any reader is involved, and
nothing a reader does writes to it except its renewal, which writes the same record again. So it
holds no reader's address, tenant or session: what names a tenant is still only inside a grant's
encrypted `props` (ADR-0084), and a tenant's deletion leaves nothing in a client record that lets
its reader in.

A record expires by its KV TTL, the library's `clientRegistrationTTL`, left at its default of 90
days. Once a registration has passed half of that, the next successful token request with its
client renews it for 90 days more, so a client in use keeps its id, and one nobody uses goes. A
client that registers again gets a new record; the old one expires. Neither the daily backup nor
any export reads `OAUTH_KV`, as before.

### The limit

`/oauth/register` is one of `OAUTH_LIMITED_PATHS`, counted by `OAUTH_LIMIT` under its path and
`CF-Connecting-IP` as `/oauth/token` and `/authorize` are (ADR-0084, 30 requests in 60 seconds per
Cloudflare location). Past it, the answer is `/oauth/token`'s: 429, `Retry-After: 60`, and the body
`{"error": "temporarily_unavailable", "error_description": ...}`, since a client reads it.

### Consequences

* Good, because grok.com, which reportedly registers by DCR alone, and Gemini's web app, whichever
  of DCR or CIMD it uses, can connect without a token pasted anywhere, as can Grok Bot.
* Good, because a grant is ADR-0084's whichever way its client registered: bound to the session
  that approved it, refused once that ends or the tenant is not active.
* Good, because a client record holds no reader data, so a deletion leaves nothing of the reader in
  it.
* Bad, because anyone can write to `OAUTH_KV`: one record per registration, each up to the
  library's 1 MiB cap on a registration's body, bounded only by `OAUTH_LIMIT` (per address and
  location, not worldwide) and the 90-day TTL. A caller with many addresses has many limits, and
  each write is a billed KV write.
* Bad, because the registration limit is another bucket shared by the readers behind one address,
  as ChatGPT's token requests already share theirs (ADR-0084); grok.com registers from its own
  servers, so anyone can use up the bucket of the addresses it registers from. Like the token
  endpoint's, this is to be watched at the live test, not redesigned now.
* Bad, because a stranger can register a client named after a known tool with a callback of their
  own, and send a signed-in reader a link to its card. The card says the name is unverified and
  names the host access goes to, as it does for a CIMD document anyone can host; the reader has to
  read it.
* Neutral, because a client whose registration lapsed after 90 days unused is refused at
  `/authorize` and must register again; whether grok.com does is not known.
* Neutral, because the MCP specification deprecates DCR for new implementations; it is kept for
  the clients that use it, and CIMD stays on beside it.
* Neutral, because what Gemini's web app and grok.com actually do against the deployed Worker is
  checked only when each connects.

### Confirmation

`workers/app/test/hosted_oauth.test.js` drives `hosted.js` over the real registry and tenant objects
and the library itself, and checks:

* the authorization server metadata names `registration_endpoint` and CIMD support both;
* a public client registered with grok.com's callback approved on the card by a signed-in reader of
  an active tenant, the code exchanged with PKCE, and `get_digest` and `add_sources` reaching that
  reader's tenant and no other; its record names no reader and expires in 90 days;
* the card for a registered client says `oauth.unverified`, never the published line, and names
  `grok.com`; a CIMD client whose callback is on another host than its document, as Gemini's, is
  published by its document's host with access sent to its callback's host;
* a registration whose only redirect URI is remote `http`, or that lists a `javascript:` URI,
  refused; one listing an `https` URI beside a remote `http` and a private-use one, stored, and a
  request using either of those refused before any card;
* `/oauth/register` limited per path and address, its 429 answered as `/oauth/token`'s;
* with no `OAUTH_KV`, `/oauth/register` the fixed 404.

`tests/test_hosted_config.py` holds that `hosted_oauth.js` sets `clientRegistrationEndpoint` to
`/oauth/register`, sets no `clientRegistrationCallback` and no `allowPrivateUseRedirectUris`, and
keeps `clientIdMetadataDocumentFallback: false`.

## Pros and Cons of the Options

### CIMD alone

* Good, because nothing is stored for a client no reader approved.
* Bad, because grok.com, by every report, cannot connect, and Gemini's web app documents DCR, not
  CIMD.

### CIMD and DCR

* Good, because each of the tools the owner named can connect by what it uses.
* Bad, because anyone can write a client record to KV, within the limit and the TTL.

### A static client per tool, made by the operator

* Good, because nothing is written by a stranger.
* Bad, because grok.com documents no field for credentials, and on Gemini the reader would have to type
  an id and a secret the operator gives them.

### The library's rules, with no `clientRegistrationCallback`

* Good, because a client that lists a callback for another surface beside a web one can still
  register, and the URI a request uses is still held to `https` or loopback `http`.
* Bad, because a stored record may list URIs that are never used.

### A callback that refuses any listed URI the library would not send a code to

* Bad, because it refuses a client for a URI that could never receive a code anyway.

### A callback that admits only known callback hosts

* Good, because a stranger's callback could not be registered.
* Bad, because every other tool, Grok Bot among them, whose callback is not documented, could not
  connect, and the list would need keeping up for every tool's change of host.

### The library's default, 90 days, renewed while the client is used

* Good, because a tool that keeps its client id across grants keeps working while it is used.
* Bad, because an abandoned or a stranger's record stays up to 90 days.

### A session's lifetime, 14 days

* Good, because a stranger's record goes sooner.
* Bad, because a tool used less often than every week would find its client gone, and may not
  register again.

## More Information

* Amends ADR-0084: DCR is on beside CIMD, at `/oauth/register`, limited as `/oauth/token` is. The
  rest of ADR-0084 stands.
* `docs/architecture.md` §4 has what `OAUTH_KV` holds, and §6 the route.
* `docs/hosted-tenants.md`, *A reader's own AI tool*, has the operator's checks.
* What the onboarding offers a reader for Gemini, grok.com and Grok Bot is not part of this record.
