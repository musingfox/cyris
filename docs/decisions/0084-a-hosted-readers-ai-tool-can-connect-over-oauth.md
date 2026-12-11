---
status: proposed
date: 2026-12-10
decision-makers: "the owner"
---

# A hosted reader's AI tool can connect over OAuth, for as long as the reader's sign-in lasts

> Superseded in part by [ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) (2026-12-11): a grant is no longer bound to the session that approved it. It lasts until 90 days idle, and signing out of all devices ends it.

> Amended by [ADR-0089](0089-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md) (2026-12-12): signing out of all devices no longer ends a grant; *Disconnect all AI tools*, in Settings > AI tools, does.

> Amended by [ADR-0085](0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md) (2026-12-10): dynamic client registration is on beside CIMD, at `POST /oauth/register`, which the authorization server's metadata names as `registration_endpoint` and `OAUTH_LIMIT` limits as it does `/oauth/token`; a registered client's card says its name is unverified. The grant's contract is unchanged.

## Context and Problem Statement

A hosted reader's own AI tool reaches the reader host's `/mcp` with the tenant's MCP token, a
bearer sent in an `Authorization` header
([ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)). A token
made since [ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) also manages the
tenant's sources, which is how the onboarding's "find sources from your AI tool" dialog works.

ChatGPT cannot use it. Its custom MCP servers take OAuth, no authentication, or a choice of the
two, and never a fixed bearer. It finds the authorization server from a 401's
`WWW-Authenticate: Bearer resource_metadata=...` or from `/.well-known/oauth-protected-resource`,
and registers as a static client, by a Client ID Metadata Document (CIMD), or by dynamic client
registration (DCR). Only its web app, on the Business and Enterprise/Edu plans, adds one, and on
Business an Owner or an Admin creates and publishes it (OpenAI's help article *Connecting custom
MCP servers in ChatGPT*, and its developer guides *custom MCP server* and *plugins: auth*, read
2026-12-10).

On 2026-12-09 the owner decided:

* the bearer token stays for the tools that take it, and OAuth is added beside it, never in its
  place;
* an OAuth grant opens `list_sources` and `add_sources` alone, and cannot read the digest;
* the reader approves it in a signed-in hosted session, and every OAuth request goes back to the
  registry for that same session: once the session ends, or the tenant is not `active`, the grant
  opens nothing, even with an access token that has not expired;
* `@cloudflare/workers-oauth-provider` does discovery, PKCE and the tokens, and keeps them in the
  hosted Worker's `OAUTH_KV`, which no tenant export carries; which tenant a grant reaches, and what
  it may do, is decided by Cyris, never by what the client says;
* no dynamic client registration. Whether to open it for Gemini's web app and grok.com is still the
  owner's to weigh.

On 2026-12-10 the owner reversed the second point: a grant opens what a token that manages sources
opens, `get_digest`, `list_sources` and `add_sources`, with the same server instructions, and
`get_digest` leaves the same reading row. Both ways of connecting should be able to do the same; a
reader who can only use ChatGPT should not get less than one who can paste a token. The other points
stand.

This record writes that down and settles what the decisions left open: where an authorization
request waits while the reader signs in, what a grant holds, how the library is fitted around the
existing endpoint, what limits the routes that answer anyone, and what a tenant's deletion does to
the grants.

## Decision Drivers

* The owner's points above, as amended on 2026-12-10.
* A mailed sign-in link carries no path or query a stranger chose, only a page's path
  (`returnTo`, `workers/app/src/hosted_login.js`,
  [ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md)).
* A deletion erases everything that holds a reader's address or lets a reader in
  ([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)).
* With no `OAUTH_KV` binding, every route, `/mcp` and its bearer path included, answers exactly as
  it did before.
* The bearer's contract (ADR-0067, ADR-0076) is kept: OAuth never issues, reads or rotates the
  tenant's MCP token.
* A route that answers anyone does not let a stranger make the Worker fetch, or write to KV, without
  bound.

## Considered Options

Where an authorization request waits while its reader signs in:

* A cookie of this host, holding the request's query
* `OAUTH_KV`, under a random key a cookie names
* The mailed link's query

The grant's user, which the library writes into its KV keys and its tokens:

* A random value made for each grant
* The tenant id
* A value made from the session

How the library is fitted to the Worker:

* Its two roles apart: `OAuthAuthorizationServer` for discovery and tokens, `OAuthResourceServer`
  for the metadata of `/mcp`, and `handleMcp` keeping `/mcp`
* `OAuthProvider`, both roles in one, with `/mcp` as its API route

How a client registers:

* CIMD alone
* CIMD and DCR
* A static client for ChatGPT, made by the operator

What the rate limit on `/oauth/token` and `/authorize` counts by:

* The client's address (`CF-Connecting-IP`)
* The client id the request names
* Nothing: no limit

## Decision Outcome

Chosen: "a cookie of this host, holding the request's query", "a random value made for each
grant", "its two roles apart", "CIMD alone", and "the client's address".

### The routes

On the reader host, and only while the Worker has the `OAUTH_KV` binding and a reader host
(`oauthServer`, `workers/app/src/hosted_oauth.js`); without either each is the fixed 404:

* `GET /.well-known/oauth-protected-resource/mcp`: RFC 9728 metadata of `/mcp`, naming the reader
  host as its one authorization server and `mcp` as its scope (the library's resource server). The
  same document answers at `/.well-known/oauth-protected-resource`, the root, which ChatGPT's
  documentation names.
* `GET /.well-known/oauth-authorization-server`: RFC 8414 metadata, with
  `client_id_metadata_document_supported: true`, PKCE by `S256`, and no `registration_endpoint`
  (the library's authorization server).
* `POST /oauth/token`: the code exchange with PKCE, refresh and revocation (the library's).
* `GET` and `POST /authorize`: the consent page, Cyris's own (`handleAuthorize`).
* `POST /mcp`: `handleMcp` still, which takes a grant's token as well as the MCP token.

The issuer is `https://<reader host>` and the one resource `https://<reader host>/mcp`. The one
scope a grant carries is `mcp`, whatever the client asked for.

### What a grant opens

What a token that manages sources opens (ADR-0076), and nothing else: `tools/list` answers
`get_digest`, `list_sources` and `add_sources`; `server/discover` and `initialize` answer the same
instructions, the label that an issue and a source's name are outside content included; and a
`get_digest` that answers an issue leaves one `reading_views` row of channel `mcp`
([ADR-0077](0077-a-hosted-tenant-keeps-a-record-of-how-its-reader-reads.md)). The tenant's call
limit (`MCP_LIMIT`) is the bearer's, keyed by the same tenant. A grant never sees, issues, replaces
or revokes the tenant's MCP token, and the token never sees a grant.

### The consent page

`/authorize` is served only to a live session, for the tenant the registry bound it to; nothing in
the request names a tenant. The library validates the client, its redirect URI, the response type,
the resource and PKCE (`parseAuthRequest`). A client whose document cannot be read, or a request the
library refuses before it has checked the client's callback, is told on Cyris's page; one it refuses
after is sent back to that callback with the error.

The card is the sign-in page's (docs/design/ui-language.md §6 *account*), in the tenant's catalog
(`oauth.*`). It names the client and, for a CIMD client, the domain that publishes it; the host
access goes to, with a warning when that is the reader's own computer; that the tool can read the
digest, list the sources and add RSS feeds, as a token that manages sources can, and that it cannot
change another setting, start an issue or see the reader's address; the address the reader is
signed in as; and that the access lasts as long as this sign-in. `Allow` and `Deny` post back to
`/authorize`. The form carries the library's handle, which its cookie binds to this browser and
which works once within ten minutes, and the session's form token (`formToken`,
`workers/app/src/hosted_session.js`), so an answer is taken only from the session the card was shown
to. A post from another site is refused 403. Its Content Security Policy allows the form to go to
this origin and to the client's callback, which a form's redirect is held to as its action is, and
nothing else.

A paused tenant's reader gets no card, but a page that says the account is paused: a grant would
open nothing. A reader whose deletion is pending gets the page that cancels it, as every page of the
site shows them ([ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md)). A
`HEAD` gets the status and headers its `GET` would, with no body, and goes no further than the
`GET`'s checks: no lookup of the client, no consent written to KV, and the resume cookie neither set
nor cleared; a stale session cookie is cleared, as a `GET` clears it. Where the `GET` would show the
card, the `HEAD` answers 200, since whether the library would refuse the client is not known
without the lookup.

### While the reader signs in

A reader who opens `/authorize` signed out is sent to `/login?next=/authorize`, and the request's
query waits in a cookie of this host, `__Host-cyris_authorize`: `Secure`, `HttpOnly`,
`SameSite=Lax`, for `RESUME_TTL_MS` (30 minutes), and only while the query, as the cookie encodes
it, is at most `RESUME_MAX_CHARS` (2,048) characters, well under a browser's cookie limit. Nothing of the client is fetched for a visitor with no
session. The mailed link names `/authorize` and nothing more, since `returnTo` keeps a path alone,
and it accepts `/authorize` only while the Worker has OAuth. Once signed in, `/authorize` with no
query takes the cookie's query, clears the cookie, and sends the reader to `/authorize?<query>`,
rebuilt through `URLSearchParams` so it stays a query of this path. With no cookie it says no tool
is waiting. A link opened in another browser has no cookie, so the reader starts again from their
tool.

### What a grant holds

The grant's `props`, which the library encrypts under the token, are the session's tenant and the
session's hash, the registry's key for it. Its `userId` is a fresh random value, so the library's
keys and tokens hold neither the tenant, the session nor an address. Its `metadata`, stored in the
clear, is empty. Its scope is `mcp`.

### Every request with a grant

`handleMcp` takes a token that is not the MCP token's shape as a grant's, while the Worker has
OAuth (`grantTenant`): the library checks the token for `/mcp` and its expiry, then the registry is
asked for the session the grant names, never from a cache. The grant opens its tenant only while
that session is live, its tenant is the one the grant names, and that tenant is `active`. Signing
out, signing out of every device, the reader taken off the tenant, a pause, a pending deletion and a
deletion each end it at its next request.

The token endpoint holds the grant to the same rule, through the library's `tokenExchangeCallback`,
which runs at every code exchange and refresh (`grantRefusal`). A grant whose session has ended, or
is bound to another tenant than the grant names, is refused `invalid_grant`, and the library then
revokes it with its tokens, since nothing later mends it. A grant whose tenant is not `active` is
refused `temporarily_unavailable` and kept, since a resume or a cancel opens it again.

While the Worker has OAuth, every 401 of `/mcp`, the bearer's included, is
`WWW-Authenticate: Bearer realm="cyris", resource_metadata="<the metadata URL>", scope="mcp"`, the
same bytes whatever was wrong. Without OAuth it is ADR-0067's `Bearer realm="cyris"`. So a bearer
client whose token was revoked may be steered into OAuth by its 401; since a grant opens what a token
that manages sources opens, the reader loses nothing by it.

### The limit on the routes that answer anyone

`/oauth/token` and `/authorize` are each limited per client address by the Workers Rate Limiting
binding `OAUTH_LIMIT` (`[[ratelimits]]` in `wrangler.hosted.toml`, 30 requests in 60 seconds),
keyed by the path and `CF-Connecting-IP`; past it the answer is 429 with `Retry-After: 60`. At
`/oauth/token`, which a client reads, its body is an OAuth error,
`{"error": "temporarily_unavailable", "error_description": ...}`, RFC 6749 §5.2's shape with the
code the library itself answers a transient refusal with. At `/authorize`, which a browser opens, it
is the consent card saying to wait a minute (`oauth.limited`), in the catalog the request's
`Accept-Language` reaches, since the limit is asked before any session is read. The
address is the one thing known of a caller before a token or a session is read: a client id is
whatever the caller writes, so a key of it is no limit on a caller who writes many. Like `MCP_LIMIT`,
it counts in each Cloudflare location apart. ChatGPT's refreshes come from OpenAI's servers, which
many readers share; thirty a minute is far past one reader's handful of requests and an hourly
refresh per grant, and a beta of a hundred tenants stays under it from one address. The metadata
documents are not limited: they are the same few bytes for everyone and reach no tenant and no KV.

### Lifetimes and storage

The library's defaults, except two: an access token lasts an hour, a consent handle and a code ten
minutes; a grant's refresh token lasts `GRANT_TTL_SECONDS`, a session's own 14 days, since no grant
opens anything once its session is over; and no last good copy of a CIMD document is kept
(`clientIdMetadataDocumentFallback: false`), since anyone can name a document at `/oauth/token`, and
a copy would be a KV write a stranger chose. A client's document is still cached by the Cache API
for its own `Cache-Control` lifetime, which writes nothing to KV. `OAUTH_KV` is the hosted Worker's
alone (`wrangler.hosted.toml`). Neither the daily backup nor any export reads it, so a restored
tenant has no grants and its reader connects again.

### A tenant's deletion

`deleteTenant` removes the tenant's sessions, so each of its grants opens nothing from its next
request, and is refused and revoked at its next refresh, like any grant whose session ended. Its
entries in `OAUTH_KV` that no refresh reaches are left to expire: within 14 days of their last
refresh, and an hour for an access token. They hold no address. What names the tenant is inside the
grant's encrypted `props`, which only the token's holder can unwrap, and the session hash there
opens nothing once the session row is gone. A deletion therefore leaves nothing that lets a reader
in, as ADR-0059 requires.

### CIMD and the runtime

CIMD is on (`clientIdMetadataDocumentEnabled`). The library fetches a client's document only under
the `global_fetch_strictly_public` compatibility flag, which `wrangler.hosted.toml` sets. With it, a
`fetch()` to a host of the Worker's own zone goes through Cloudflare's front door like any public
request, Workers routes included, possibly to this Worker again; without it, such a fetch goes
straight to the zone's origin, behind the front door
([Cloudflare's compatibility flags](https://developers.cloudflare.com/workers/configuration/compatibility-flags/),
"Global fetch() strictly public"). So a document URL a client names on this zone is fetched as a
stranger would fetch it. No other fetch of the hosted Worker goes to its own zone: a feed on its own
hosts is refused before it is fetched. DCR is off: no `clientRegistrationEndpoint`.

A document is fetched when a signed-in reader opens a request at `/authorize`, and also when anyone
posts a code, a refresh token or a revocation at `/oauth/token` naming a client id: the library
resolves the client before it checks the code. So a stranger can make the Worker fetch a URL they
name, within the library's 5 KB and 10 second caps, the compatibility flag, and `OAUTH_LIMIT`.

### Consequences

* Good, because ChatGPT's connector, which takes no fixed bearer, can connect without a token
  pasted anywhere, and does all a token that manages sources does.
* Good, because a grant lives no longer than the sign-in that approved it, and the registry, read on
  every request and at every refresh, ends it as it ends a session.
* Good, because without `OAUTH_KV` nothing changes, so the code can ship before the namespace does.
* Bad, because a grant lasts at most 14 days, and signing out of the browser that approved it ends
  it: the reader connects again in their tool.
* Bad, because a grant, like a token that manages sources, reads issues whose text outside sources
  wrote and can add sources: an injected line in an issue has the same tools to act on as with a
  token (ADR-0076).
* Neutral, because a bearer client that gets a 401 is now told where OAuth is, and a client such as
  Claude Code whose token was revoked may start OAuth. It gets what its token gave. Not checked.
* Bad, because the sign-in must be finished in the browser the tool opened.
* Bad, because `/oauth/token` and both metadata documents answer anyone. A made-up code or refresh
  token costs a KV read, and with a client id of a URL, a fetch of that URL; `OAUTH_LIMIT` bounds
  both per address and location, not worldwide, and a caller with many addresses has many limits.
* Bad, because readers whose tool refreshes from shared servers, as ChatGPT's do, share one
  address's limit; at thirty a minute that holds for the beta, and a larger one may need it raised.
* Bad, and a known limit of the closed beta, because the limit on `/oauth/token` is in practice one
  bucket for every ChatGPT reader: OpenAI's servers, not the readers' browsers, make those requests.
  Anyone with a ChatGPT workspace could point a connector at this server and use that bucket up with
  made-up codes, so that every reader's exchanges and refreshes from ChatGPT answer 429 for as long
  as they keep at it. This is not redesigned now: whether it matters, and from how many addresses
  OpenAI's requests come, is to be checked at the live test (the card's milestone 5).
* Bad, because every grant's request reads KV and the registry, one read more than a bearer's.
* Neutral, because `OAUTH_KV` is outside the backups, so a restore drops every grant.
* Neutral, because whether ChatGPT registers by CIMD, and what it does with a grant that ends with
  the session, is checked only when it connects to the deployed Worker (the card's milestone 5).

### Confirmation

`workers/app/test/hosted_oauth.test.js` drives `hosted.js` over the real registry and tenant
objects and the library itself, with a fake KV and the client document served by a stubbed fetch.
It checks:

* discovery from the 401's `resource_metadata`, the resource metadata at its path and at the root,
  and the authorization server metadata with CIMD on and no registration endpoint;
* the consent page for a signed-in reader, its lines and its policy, approval, a code that a wrong
  verifier cannot exchange and the right one can, and then `tools/list` answering `get_digest`,
  `list_sources` and `add_sources`, and `add_sources` writing to the reader's tenant and no other;
* the token's instructions, and `get_digest` answering the grant's tenant's issue and leaving its
  `mcp` reading row there and nowhere else;
* that a grant naming another tenant than its session's is refused at the code exchange and revoked,
  and, should one get past it, refused at `/mcp` while the same props naming the session's own
  tenant open it;
* refusal once the session ends, once the tenant is paused (and opening again once it is active),
  once the reader is taken off the tenant, and after the tenant's deletion;
* a refresh refused `invalid_grant` once the session ends, and `temporarily_unavailable` while the
  tenant is paused, then granted once it is active;
* no CIMD document kept in KV after a stranger's token request, and no address, tenant id or session
  hash in KV, and no token in a log line;
* a denial sent back to the client, and an answer refused from another session, browser or site;
* a pending deletion's page at `/authorize`, and a `HEAD` that writes nothing, answers the status its
  `GET` would (302 signed out, 400 with nothing waiting, 409 for a paused tenant) and clears a stale
  session cookie;
* the sign-in that starts at `/authorize`: the cookie, a mail that names `/authorize` alone, and the
  way back to the card;
* the bearer path while OAuth is on, and one 401 for every refusal;
* the limit: 429 with `Retry-After` past it, an OAuth error body at `/oauth/token` and a page in the
  `Accept-Language`'s catalog at `/authorize`, counted per path and address, and not on the metadata;
* with no `OAUTH_KV`, no OAuth route, the bearer's own 401, and a sign-in's `next=/authorize` sent
  to `/` as before. Every other Worker test runs with no `OAUTH_KV` and is unchanged.

`tests/test_hosted_config.py` holds that only the hosted file binds `OAUTH_KV` and `OAUTH_LIMIT`, by
the names the code reads, with the compatibility flag, no registration endpoint and no CIMD copy.
`tests/test_catalog_coverage.py` holds the `oauth.*` keys in both catalogs.

## Pros and Cons of the Options

### A cookie of this host, holding the request's query

* Good, because nothing is written for a visitor with no session, and the link stays a page's path.
* Bad, because it is this browser's alone.

### `OAUTH_KV`, under a random key a cookie names

* Bad, because every signed-out visit to `/authorize` would write to KV, and it is still this
  browser's alone.

### The mailed link's query

* Bad, because the mail would carry a query a stranger chose, which ADR-0060 rules out.

### A random value made for each grant

* Good, because the library's KV keys and tokens name nothing of the reader.
* Bad, because the library cannot list one tenant's grants by user; nothing here needs to.

### The tenant id

* Bad, because the tenant id would be in every token and KV key, in the clear.

### A value made from the session

* Bad, because it would tie the KV keys to the registry's session rows for anyone who reads both.

### Its two roles apart

* Good, because `/mcp` stays `handleMcp`'s, so the bearer path and its refusals are untouched.
* Bad, because the resource server's own handler is never reached and serves only the metadata.

### `OAuthProvider`

* Bad, because its API route takes every request to `/mcp` and refuses a token it did not issue, the
  MCP token among them, unless it is resolved again through `resolveExternalToken`.

### CIMD alone

* Good, because a client's identity is a document at a URL it controls, and no client is stored for
  a request nobody approved.
* Bad, because a client without CIMD, possibly Gemini's web app or grok.com, cannot connect.

### CIMD and DCR

* Bad, because the owner has not decided it, and any caller could register clients.

### A static client for ChatGPT

* Bad, because each organisation's connector would need one made by the operator.

### The client's address

* Good, because it is known before anything is read, and a caller cannot change it per request.
* Bad, because callers behind one address share it, as ChatGPT's users may.

### The client id the request names

* Bad, because a caller names a new one per request, which is the fetch the limit is for.

### No limit

* Bad, because each token request with a client id of a URL is a fetch of that URL a stranger chose.

## More Information

* Amends ADR-0067: a 401 of `/mcp` names the OAuth metadata while the Worker has OAuth, and an OAuth
  grant's token opens what a token that manages sources opens.
* `docs/architecture.md` §4 has `OAUTH_KV`, and §6 the routes and the door.
* `docs/hosted-tenants.md`, *A reader's own AI tool*, has the operator's steps.
* Graded A beside their constants in `workers/app/src/hosted_oauth.js`: the scope, the grant's
  lifetime, the resume cookie's lifetime and its longest query. The limit of 30 in 60 seconds is
  graded A in `wrangler.hosted.toml`.
