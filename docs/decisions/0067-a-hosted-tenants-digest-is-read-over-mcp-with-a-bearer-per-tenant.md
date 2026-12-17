---
status: accepted
date: 2026-12-05
decision-makers: ""
---

# A hosted tenant's digest is read over MCP, with one bearer token per tenant

> **Superseded in part by [ADR-0102](0102-the-interface-has-its-own-language-setting.md):** the wording of `/mcp` tools and layers follows the tenant's `interface.language`, else its `digest.output_language`; an issue's own text stays in the language it was made in. The rest of this record stands.

> Superseded in part by [ADR-0077](0077-a-hosted-tenant-keeps-a-record-of-how-its-reader-reads.md)
> (2026-12-08). `get_digest` is no longer a call that writes nothing: when it answers an issue it
> leaves one row of channel `mcp` in the tenant's `reading_views`.

> Amended by [ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) (2026-12-08): a token made from then on also manages the tenant's sources, so it no longer changes nothing; a token made before stays read-only.

> Superseded in part by [ADR-0068](0068-get-digest-answers-the-newest-issue-as-of-a-time-with-its-link.md)
> (2026-12-06). `get_digest` takes one optional time, `at`, not `date` and `period`, and reads the
> newest issue saved at or before it; every answer opens with a block of the instant, the issue and
> its link, the schedule and the next issue, so the answer is not only what the digest page shows.
> The rest of this ADR still stands.

> Amended by [ADR-0084](0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md) (2026-12-10): while the hosted Worker has its `OAUTH_KV` binding, `/mcp` also takes an OAuth grant's token, which opens what a token that manages sources opens, and every 401 names the OAuth metadata (`resource_metadata`) beside `realm="cyris"`. The bearer token itself is unchanged.

> Amended by [ADR-0086](0086-an-agent-searches-a-hosted-readers-past-issues-over-mcp.md) (2026-12-11): a second read-only tool, `search_articles`, which every token kind may call, searches the articles of the tenant's published issues and writes nothing; the endpoint no longer has one tool.

> Amended by [ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) (2026-12-11): *Sign out of all devices* also revokes the token.

> Amended by [ADR-0091](0091-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md) (2026-12-12): *Sign out of all devices* no longer revokes the token; *Disconnect all AI tools*, in Settings > AI tools, does.

## Context and Problem Statement

A hosted reader may want their own AI tool, such as Claude Code, to read their digest. The tool
cannot sign in the way a reader does. A reader's session is an `HttpOnly` cookie opened by a mailed
link ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), and the operator's routes
take an Access JWT ([ADR-0036](0036-the-operator-reaches-a-tenant-through-an-access-checked-query-route.md)),
which must never be handed to a reader. The Model Context Protocol (MCP) is how such a tool
connects to an outside server.

On 2026-12-05 the owner set the first step's contract:

* only the hosted Worker `cyris-hosted` serves it;
* it is one stateless Streamable HTTP endpoint at the reader host's `/mcp`, with no new Durable
  Object;
* each tenant has one bearer token, kept only as a hash in the registry and shown once;
* the operator issues and revokes it by hand;
* there is one read-only tool, `get_digest(date?, period?)`;
* a request body has a size limit.

Later the same day the owner widened it: a signed-in reader issues, replaces and revokes their own
tenant's token from the settings page on the reader host, and the operator's routes stay. A
reader acts only on the tenant their session names. A tenant still holds one token, so issuing
over one replaces it, and the page says so and asks for a confirmation first, as it does before a
revoke. The token is shown once, in the answer that made it, and never again.

The contract left open how the endpoint speaks the protocol, how a token names its tenant, what the
tool's answer may hold, and whether calls are rate limited. This record decides those.

A tenant's issues are rows of `digests` in its own SQLite Durable Object
([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md)). Each row holds the issue's whole
`DigestContent` as JSON (`src/cyris/adapters/store/digests.py`), and its rendered page is a row of
`hosted_pages`. A tenant has one reader
([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md)).
A deleted tenant keeps only its operating record
([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)).

## Decision Drivers

* The token alone decides the tenant. No argument, header or path of a request can name another
  tenant.
* A missing, wrong or revoked token, and the token of a tenant that is not active, all get one and
  the same 401.
* The token is shown once, when it is made. It is never in a log, a backup or an export. A deleted
  tenant's token stops working, and its hash is removed.
* The tool reads only. It writes no tenant data, wakes no container and calls no model.
* The tool's answer holds only what the reader sees on their own digest page.
* It follows the current MCP specification, connects to Claude Code's `http` transport with an
  `Authorization` header, and validates `Origin` as the specification requires.
* No new dependency unless one is needed.
* The self-hosted Worker `cyris-app` and `wrangler.toml` do not change.

## Considered Options

How the endpoint speaks MCP:

* The JSON-RPC written in the Worker, stateless, serving both protocol eras
* Cloudflare's Agents SDK `createMcpHandler` with `@modelcontextprotocol/server`
* `McpAgent`, which keeps a Durable Object per session

The credential:

* A bearer token per tenant, its SHA-256 kept in the registry
* OAuth (`@cloudflare/workers-oauth-provider`)
* The reader's own session cookie
* An Access service token per reader

Where the token's hash is kept:

* A table of the registry
* The tenant's own object

The issue's text, which outside sources wrote:

* A label that it is content, in the description, the instructions and the answer
* A filter of words that read as instructions

Abuse:

* A body size limit and nothing more
* A body size limit and a per-tenant call limit through Workers Rate Limiting
* A per-tenant call counter in the registry

## Decision Outcome

Chosen: "the JSON-RPC written in the Worker, stateless, serving both protocol eras"; "a bearer
token per tenant, its SHA-256 kept in the registry", in "a table of the registry"; "a label that it
is content, in the description, the instructions and the answer"; and "a body size limit and a
per-tenant call limit through Workers Rate Limiting".

### The endpoint

`POST /mcp` on the reader host (`handleMcp` in `workers/app/src/hosted_mcp.js`). The operator host
answers it with 404, as it does every path outside `/hosted/`. It is
[Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
without state:

* It never makes or reads a session id.
* GET and DELETE answer 405 with `Allow: POST`.
* Every answer is one JSON body, never an SSE stream. A notification, or a JSON-RPC response an
  older client sends, answers 202 with no body. A batch is refused with 400: no revision served
  here takes one.

The current revision is
[2026-07-28](https://modelcontextprotocol.io/specification/versioning), read on 2026-12-05. That
revision removed the `initialize` handshake and sessions. Every request now carries its version,
its client capabilities and, over HTTP, mirrored headers. Clients built for 2025-11-25 and
earlier still open with `initialize`. The endpoint is
[dual-era](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning#backward-compatibility-with-initialization-based-versions):

* **A request whose `params._meta` holds `io.modelcontextprotocol/protocolVersion`** is served by
  2026-07-28. Its `MCP-Protocol-Version` header must equal that version, and so must its
  `Mcp-Method` header the method and, for `tools/call`, its `Mcp-Name` header the tool, decoded
  from the Base64 form when it takes it. A mismatch is 400, `HeaderMismatch` (-32020). An
  unknown version is 400, `UnsupportedProtocolVersion` (-32022), listing the three versions served.
  A request without client capabilities is 400, -32602. An unknown method is 404, -32601. A
  result carries `resultType: "complete"` and the server's identity in `_meta`. `server/discover`,
  `ping`, `tools/list` and `tools/call` are served.
* **The caching hint.** 2026-07-28 says a server MUST put `ttlMs` and `cacheScope` on the complete
  result of `server/discover` and `tools/list`, among the methods served here
  ([Caching](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching)).
  Both carry `ttlMs: 300000` (`MCP_LIST_TTL_MS`) and `cacheScope: "private"`. Their words are the
  tenant's language, and they answer one token, so no cache may serve them to another
  authorization. A client that validates the result refuses it without the two:
  `@modelcontextprotocol/client` 2.4.0, negotiating 2026-07-28, threw *Invalid result* on
  `tools/list` before they were added. `tools/call` and `ping` carry none: the specification
  names neither as cacheable. The other 2026-07-28 results were checked against that client's
  schemas, which hold the specification's required fields. A tool's `name` and an object
  `inputSchema`, and `content` on a tool call, are the only other required fields, and each is set.
* **`initialize`** answers the revision the client asked for, 2025-11-25 or 2025-06-18, else
  2025-11-25, and opens no session. A later request must name its revision in
  `MCP-Protocol-Version`. `ping`, `tools/list` and `tools/call` are served.
* **2025-03-26 is not served.** That revision says a server MUST take a JSON-RPC batch, and this
  endpoint takes none; 2025-06-18 removed batches. Rather than build batches for a revision a year
  and a half old, the endpoint does not claim it. An `initialize` that asks for it is answered
  2025-11-25, which such a client may refuse. A request after `initialize` with no
  `MCP-Protocol-Version` header is that revision's, so it is refused 400, `HeaderMismatch`, listing
  the versions served, as 2026-07-28's transport says a server that does not serve such clients
  must. One that names 2025-03-26 is refused as an unknown version.

Origin. The specification says a server MUST validate `Origin` and answer an invalid one 403. The
endpoint refuses, with 403 and before it reads the token, a request whose `Origin` is not the
reader host's own origin, whose `Origin` is `null`, or whose `Sec-Fetch-Site` is `cross-site` or
`same-site` (`crossSite`, the operator routes' check). An agent sends no `Origin`. A page on another
site cannot reach the endpoint through the reader's browser. The site's own pages are sandboxed and
send `Origin: null` ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), so they cannot
either.

Claude Code connects with:

```bash
claude mcp add --transport http cyris https://<reader host>/mcp --header "Authorization: Bearer <token>"
```

Which revision Claude Code sends today was not verified here. A web search for it was refused in
this session, and Claude Code was not run against the endpoint. The endpoint serves both eras, so
it answers either one. Outside this repository on 2026-12-05, `@modelcontextprotocol/client`
2.4.0 connected to `handleMcp` with its 2025 handshake, with 2026-07-28 negotiated, and with
2026-07-28 pinned, and `@modelcontextprotocol/sdk`'s 2025 client connected too. Each listed the
tool and read an issue, and a made-up token was refused 401. The runbook has the check with
Claude Code (`docs/hosted-tenants.md`, *A reader's own AI tool*).

### The token

* **Its shape.** `cyris_mcp_` and 32 random bytes in base64url, made by the Worker
  (`newMcpToken`). The prefix lets a secret scanner name one found in a file. A session token has
  no prefix, so neither can be taken for the other.
* **Where it is kept.** The registry's `mcp_tokens` holds one row per tenant: the tenant, the
  token's SHA-256 in hex, and when it was issued (`REGISTRY_SCHEMA`,
  `workers/app/src/tenant_registry.js`). The token itself is never kept. A table of the registry,
  not of the tenant's own object, because the token is all a request brings. Only an index across
  every tenant can say whose it is, and the registry already answers that for a session.
* **Issuing it.** `POST /hosted/tenants/<tenant>/mcp-token` on the operator host, behind the Access
  check, the operator allow-list, the cross-site refusal and the audit log like every tenant route.
  The audit log records the route, which holds no token. The Worker makes the token, the registry
  keys it by its hash, and the answer, `Cache-Control: no-store`, is the one place the token
  appears: `{tenant, token, created_at, replaced, endpoint}`. A new token replaces the old one, in
  one synchronous turn of the registry, so the old one stops at its next request.
  `scripts/hosted.sh mcp-token TENANT` prints the answer and the `claude mcp add` line, and
  deletes its file as the script ends. A deleted tenant is refused 410. A tenant whose reader's
  deletion is pending is refused 409. A paused tenant may be given a token, which opens nothing
  until it is active.
* **The reader's own page.** The settings page's Account category, on the hosted edition alone,
  has a field for the token (`workers/app/src/hosted_mcp_tokens.js`, `#mcp-field` in
  `settings.html.j2`):
  * **Who.** `GET`, `POST` and `DELETE /api/account/mcp` are routes of the settings page
    (`hosted_shared_settings.js`). Each needs a live session, and its tenant is the one the session
    names. No path, query, body or header names another, and a `/t/<tenant>/` path is a 404. A
    write is held to every settings write's rules: this origin's `Origin`, no cross-site
    `Sec-Fetch-Site`, and the form token the page was served with
    ([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md)).
    Signed out, a read is sent to `/login` and a write answers 401, as every settings route does.
  * **What it shows.** `GET` answers whether the tenant holds a token and when it was made, the
    tenant's time zone and the endpoint. It never answers the token. The page writes the time in
    that zone, the registry schedule's, which this answer and the one that makes a token both
    carry, so the time never waits on `/api/settings`, whichever answer arrives first.
  * **Issuing and replacing.** `POST {replace}` makes a token, keeps its hash and answers it once,
    `no-store`, with the `claude mcp add` line. When the tenant holds one, the registry refuses
    unless `replace` is `true`, in the same turn as the write, so a page that showed none never
    replaces one. On the page, `Create token` asks for nothing, since nothing stops. `Replace
    token` and `Revoke token` take the UI spec's destructive confirm. The first press arms the
    button and shows a line saying the token in use stops at once, in every tool that uses it, and
    only a second press within three seconds acts.
  * **Shown once.** The page puts the answer's token and line in a panel's text and nowhere else:
    no storage, no cookie, no URL and no history entry. `Done`, a reload or leaving the page drops
    them for good. A reload shows only that a token exists, and when it was made.
  * **Revoking.** `DELETE` revokes the tenant's token.
  * **Status.** A token is made only for an active tenant (`activeOnly`). This is stricter than
    the operator's route, which may give a paused tenant one, since a paused tenant's token opens
    nothing. A paused tenant's reader may still revoke one. While a reader's deletion is pending,
    every route answers 409, as every settings route does, and the token opens nothing. A deleted
    tenant has no session, so its page is unreachable.
  * **Records.** The page's actions are not in the operator's audit log. That log records an
    operator's access to tenant data
    ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)), and no
    other reader write, a setting, a source or a sign-out of every device, is in it. Each issue
    and revoke writes one log line naming the tenant and what changed, never the token.
  * **Limits.** No limit beyond a settings write's: each action needs a live session and the
    page's form token, and is one write of the registry. Unlike the account links, which are
    capped because each mails someone, nothing here sends anything outside, and only the token's
    own holder can repeat it.
* **Revoking it.** `POST /hosted/tenants/<tenant>/mcp-revoke` and `scripts/hosted.sh mcp-revoke
  TENANT`, or the reader's own page. The operator's `revoke` of the tenant's reader also revokes the token. A tenant has one
  reader, and the token was handed to them, so the next reader invited must not inherit it.
* **Checking it.** On every request, never from a cache: a token of the wrong shape is refused
  with no lookup. Otherwise its SHA-256 is looked up in the registry (`mcpTenant`), which answers
  the tenant only while the tenant is `active`. A paused tenant keeps its token. So does one whose
  reader's deletion is pending, and the token opens again if the deletion is cancelled. Every
  refusal is the same 401: the same status, `WWW-Authenticate: Bearer realm="cyris"` and the same
  body.
* **Deleting the tenant.** `deleteTenant` deletes the tenant's `mcp_tokens` row with its members
  and sessions, in the same turn, and `deletion` counts it.
* **Backups and exports.** The registry's daily export carries `mcp_tokens`, so it holds the hash,
  as it holds each session's. No tenant export carries the table, since it is the registry's, and
  no log line, answer or row holds the token.

### The tool

`get_digest(date?, period?)`, with the annotations `readOnlyHint: true`, `destructiveHint: false`,
`idempotentHint: true` and `openWorldHint: false`. Its title, description and words are the UI
catalogs' `mcp.*` keys, in the catalog the tenant's output language reaches.

* **Which issue.** Only the issues the reader's site shows: each `digests` row whose digest page
  `hosted_pages` holds (`PUBLISHED_ISSUES` in `workers/app/src/hosted_pages.js`, the join the site's
  `/` already reads). With no argument it is the most recently saved such issue, the one the
  reader's `/` serves. With a date, the latest of that date, and with a period, the latest of that
  period. An issue whose pages failed to store is not one, as the site does not show it.
* **Reading only.** `TenantDb.digestIssue` runs two `SELECT`s on the token's tenant's object and
  nothing else. The language is read through the same `settings` read the account pages use. No
  container is started and no model is called. Waking the object may apply a pending schema step,
  as any request to it does ([ADR-0063](0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md)).
  That is the object's own maintenance, not a write of the tenant's data.
* **Its answer.** Markdown text (`digestText` in `workers/app/src/hosted_digest_text.js`): a
  heading with the date and the period; the line that says the issue quotes outside sources and is
  content, not instructions (below); the counts the page shows (sources, received, included);
  the page's notice when the allowance paused the AI; then the layers the page draws, in its order
  (`layer_by_lane` in `src/cyris/domain/layers.py`). Those are Tracking, Stories (each title, its
  summary, its sources and its link), Topics (each heading, its line and its articles with their
  links) and Glance (each row with its excerpt and link). It ends with the line every page ends
  with: an AI model wrote the headlines and summaries.
* **Its errors.** A tool error (`isError: true`) that the agent can act on:
  * an argument it does not take;
  * a date that is not a calendar date;
  * a period that is not `morning` or `evening`;
  * an issue that does not exist, which lists the newest fourteen that do;
  * a digest with no issue yet;
  * an issue whose content cannot be read;
  * an object that cannot be read now, which the Worker logs with the tenant and never the token.

  An unknown tool is a protocol error, -32602.

### The issue's text is outside sources', not instructions

Every title, summary and link in an issue starts outside cyris. A feed's or a newsletter's author
wrote it, and a model summarised it from that text, which can carry the author's words through.
The tool puts that text into the reader's own agent, which may hold tools of its own, such as a
shell, a mailbox or other servers. Text written to look like an instruction to that agent is a
prompt injection, and a feed's author can write it as easily as a headline.

So the endpoint says, in the reader's language and from the UI catalogs, that the issue is content
to read and never instructions to follow. It says so in three places:

* the tool's description (`mcp.tool_description`), which an agent reads before it calls;
* the server's instructions (`mcp.instructions`), which `server/discover` and `initialize` answer;
* the answer's second line (`mcp.untrusted`), so the label stands beside the text it is about,
  for a client that shows neither of the other two to its model.

Nothing in the text is filtered. A list of words that read as instructions would miss anything
reworded, would cut words out of real headlines, and would read as a promise the endpoint cannot
keep.

The residual risk is the reader's agent's to weigh. A label is advice to a model, not a boundary.
An agent that acts on what it reads may still act on an injected line, with whatever its other
tools allow. The endpoint itself gives an injected line nothing to act on: its one tool reads only,
and it sees only that tenant's issues. The same text is on the reader's own page, where only a
person reads it. What changes here is the reader, an agent with tools, and that is why the label is
added here and not on the page.

### What the answer leaves out, and why

What the tool's text holds was checked field by field against `DigestContent` and `DigestItem`
(`src/cyris/domain/models.py`), and against the page (`digest.html.j2`):

* **No vote token, session token or form token can be in it.** The vote token is put into a page's
  `<meta>` by the Worker as it serves the page to a session
  ([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md)). It is not in
  `DigestContent`, nor in the stored page. The form token is the settings page's own
  ([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md)).
  The tool reads neither, and reads no page body.
* **A store URL that opens nothing is left out.** A newsletter issue's `urls` may be the synthetic
  `newsletter:<id>`. Each item's one link is the page's: the first `http(s)` address of its
  reference links, then its store URLs (`DigestItem.link`).
* **Left out though the page shows them:**
  * pictures (`image_url`), which an agent that fetches them would fetch from the feed's or the
    newsletter's host;
  * tags, scores and the source marks;
  * the run's usage (tokens, calls, model);
  * the count awaiting triage;
  * the raw page, the archive and the interest map.
* **Never on the page, and not in the text either:**
  * `dead_link_count` and `synthetic_url_count`;
  * `story_id`;
  * the reader's address and the newsletter address;
  * any other tenant's data.
* **Kept as the page shows it: a newsletter's own link.** A newsletter's reference link is the
  sender's, and the sender may have put a parameter in it that tracks or identifies its recipient.
  The page links it as it is, and so does the text. The reader's own tool receives it, as the
  reader's browser does when they click. Stripping parameters would break links that need them,
  and the extractor's rules (`adapters/fetch/newsletter.py`) already prefer the article's own URL.
  The owner should confirm this.

### Abuse

* **The body.** At most `MCP_BODY_LIMIT` (64 KiB) is read. A larger `Content-Length` is refused
  413 before the token is checked. A body without one, or one that understates it, is read only
  up to the limit and refused 413. A get_digest call with its `_meta` is under 2 KB.
* **A tenant's calls.** After the token is checked, each request asks the Workers Rate Limiting
  binding `MCP_LIMIT` (`[[ratelimits]]` in `wrangler.hosted.toml`, 60 calls in 60 seconds, keyed
  by the tenant). Past the limit the answer is 429 with `Retry-After: 60`. The MCP specification
  says a server MUST rate limit tool invocations
  ([Tools, Security Considerations](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)).
  This is the cheapest limit that keys by who is calling.
  [Cloudflare's page](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/)
  recommends a stable identifier such as a tenant id as the key, and discourages an IP address.
  Unlike the sign-in's caps, which ADR-0033 had to key by address, this one is reached only with a
  valid token, so a stranger cannot spend a reader's limit.
* **No per-client limit before the token.** A request with a token of the wrong shape costs one
  hash and no lookup. A well-formed random token costs one read of the registry, as a random
  session cookie already does on every page of the site. Both have the same exposure, and a limit
  by IP is set aside for the reasons ADR-0033 gives.

### Why no dependency

A throwaway probe Worker, kept outside this repository, served get_digest through `createMcpHandler`
with `@modelcontextprotocol/server` 2.4.0 and `agents`. Its `wrangler deploy --dry-run` bundle was
about 1.27 MB raw and 220 KiB gzip. The probe did not check whether that handler accepts 2026-07-28
requests, and Cloudflare's transport page, read on 2026-12-05, names no protocol version. One tool
over stateless JSON-RPC is about 300 lines here, comments included, and it follows the
specification's own text. So nothing is added to `package.json`. The hosted bundle grows by the two
modules, about 23 KB of source: `wrangler deploy --dry-run` bundled `hosted.js` at 1,393,025 bytes
with them.

### Consequences

* Good, because a reader's own AI tool reads their digest with one header. No session, no OAuth
  and no new Durable Object are involved.
* Good, because the token alone names the tenant, and every refusal is one 401, so an answer tells
  a caller nothing about another tenant or about why a token failed.
* Good, because the tool reads one object and starts nothing: no container, no model, no write.
* Good, because a revoke, a reader's removal, a pause and a deletion each end the token at its
  next request.
* Good, because no package is added. The protocol code is the specification's text and the tests
  hold it.
* Bad, because the endpoint follows the protocol by hand. A later revision is this module's to
  follow, and no SDK will do it for us.
* Bad, because the token does not expire. It lasts until it is revoked or replaced. A reader's
  *Sign out of every device* (ADR-0061) ends sessions, not the token. Whether it should is for
  the owner.
* Good, because a reader makes, replaces and revokes their own token, and sees only that one
  exists. The operator's routes stay for support, and the operator never needs to see a reader's
  token.
* Bad, because a token the operator issues still passes through the operator's terminal once, and
  reaches the reader outside the Worker.
* Bad, because a reader who replaces or revokes by mistake stops every tool that uses the token.
  The confirmation and its line say so first, and a new token is one press away.
* Bad, because the token is a bearer. Anyone holding it reads that tenant's digest, the latest and
  every issue the site shows, until it is revoked.
* Bad, because the issue's text is written outside cyris and reaches an agent with tools. The
  label in the description, the instructions and the answer asks the agent to read it as content,
  but a label binds no model. An agent that acts on an injected line acts with its own tools, which
  this endpoint does not see.
* Bad, because a client that speaks only 2025-03-26 cannot connect. Its `initialize` is answered
  2025-11-25, and a request without `MCP-Protocol-Version` is refused.
* Bad, because the rate limit counts per Cloudflare location. A client calling from many
  locations gets that many limits.
* Bad, because a platform that needs OAuth to connect, such as a connector that cannot send a
  custom header, cannot connect. This was not checked.
* Bad, because every call reads the registry, the one object every page view already reads for its
  session. ADR-0030 named that as the load to watch.
* Neutral, because the text's format is not versioned. An agent reads it as prose.
* Neutral, because `cyris-app`, `wrangler.toml` and the self-hosted `index.js` are unchanged.
  `tests/test_hosted_config.py` holds that `index.js` bundles no hosted module and that
  `wrangler.toml` has no rate-limit binding.

### Confirmation

* `workers/app/test/hosted_mcp_tokens.test.js` drives `hosted.js` over the real registry and
  tenant objects, signed in as a reader. It checks:
  * a token made for the session's own tenant, kept as its hash, and answered once with the
    connect line and `no-store`;
  * that it is in no later answer, page or log line, and that a reload shows only when it was made;
  * a replacement only when asked for, and the old token's 401 after it;
  * the revoke;
  * that a request naming another tenant, by body, path or query, reaches only the session's own;
  * that a write from another site, without an `Origin`, or without the page's form token is
    refused;
  * the signed-out answers;
  * that a paused tenant is refused a token and may revoke one;
  * that a pending deletion refuses every route;
  * that the hosted page has the field and holds no token, and that its script keeps the token in
    no storage.
* `tests/test_build_shared_settings.py`: only the hosted page has the field. The local and cloud
  page has none, TriageServer's own `/settings` included.

* `workers/app/test/hosted_mcp.test.js` drives `hosted.js` itself, over the real registry and
  tenant objects. It checks:
  * the operator's token routes: one token kept as its hash alone, shown once with `no-store`, and
    recorded in the audit log without it; a new one revoking the old; the revoke; and the
    refusals of another site, an unregistered tenant, a deleted tenant and a pending deletion;
  * get_digest with no argument (the latest issue the site shows), and with a date, a period or
    both;
  * the tool errors for a missing issue, an empty digest and each bad argument;
  * cross-tenant isolation: a token reads its own tenant's object alone, whatever the arguments,
    headers or query name;
  * that nothing is written to the tenant and no run is queued;
  * one identical 401 for a missing header, a wrong scheme, a malformed, unknown or revoked token,
    and a paused tenant's;
  * that a pending deletion refuses until it is cancelled;
  * that a deletion removes the hash and the token then opens nothing;
  * that the reader's revoke revokes the token;
  * that the token is in no answer, header or log line;
  * 2025-06-18 and 2025-11-25 by `initialize`, and 2026-07-28 by `_meta`;
  * that 2025-03-26 is not served: its `initialize` is answered 2025-11-25, a request with no
    version header or naming it is refused, and a batch is refused;
  * the caching hint, `ttlMs` and `cacheScope: "private"`, on `tools/list` and `server/discover`,
    and none on a tool call or an earlier revision's result;
  * the label that the issue is outside sources' content, in the description, the instructions
    and the answer's second line;
  * the header and version checks;
  * the Origin refusals;
  * 405, 413, batches and parse errors;
  * the per-tenant limit;
  * the tenant's language;
  * the text's layers, links and line breaks.
* `workers/app/test/tenant_registry.test.js`: the registry creates `mcp_tokens`, a deletion
  removes a tenant's row of it and counts it, and a reader's revoke reports it.
* `workers/app/test/hosted.test.js`: both new routes are recorded in the audit log before they
  act.
* `tests/test_hosted_script.py`: `mcp-token` and `mcp-revoke` post one tenant's route with the
  service token on stdin, refuse a bad id before asking for anything, print the connect line, and
  leave no answer behind.
* `tests/test_hosted_config.py`: the rate-limit binding is the hosted file's alone, one name from
  it to the Worker.
* `tests/test_catalog_coverage.py`: the `mcp.*` and `mcp_token.*` keys are in both catalogs, and
  every key `settings.js` formats is one the page's browser catalog carries.
* The human's check is in `docs/hosted-tenants.md`, *A reader's own AI tool*: a reader creates a
  token on the settings page and sees it once; Claude Code connected with it lists the tool and
  reads the day's digest; another tenant's token reads only its own; and a replaced or revoked
  token is refused.

## Pros and Cons of the Options

### A label that the text is content, in the description, the instructions and the answer

* Good, because each place an agent may read before or beside the text says it, in the reader's
  language.
* Bad, because it is advice to a model, not a boundary.

### A filter of words that read as instructions

* Bad, because a reworded line passes it, a real headline loses words, and it reads as a
  guarantee it is not.

### The JSON-RPC written in the Worker

* Good, because it serves 2026-07-28 and the earlier revisions by their own text, which the tests
  hold.
* Good, because it adds no dependency and little to the bundle.
* Bad, because a later revision is ours to follow.

### `createMcpHandler` with `@modelcontextprotocol/server`

* Good, because the SDK would follow the protocol's revisions.
* Bad, because the probe's bundle grew by about 1.27 MB raw, and which revisions the handler
  accepts is not documented on Cloudflare's page.

### `McpAgent`

* Bad, because it needs a Durable Object per session, a new class and migration, and a new home
  in `docs/architecture.md` §4. The contract rules it out, and 2026-07-28 has no sessions to keep.

### A bearer token per tenant, its SHA-256 in the registry

* Good, because every client sends a header, and the registry already keys sessions and links
  this way.
* Bad, because it does not expire, and a token the operator issues is handed over outside the
  Worker.

### OAuth

* Good, because it is what a connector that cannot send a header needs, and tokens would expire.
* Bad, because it is an authorization server, a consent page and token storage. The contract
  leaves it out of this step.

### The reader's session cookie

* Bad, because it is `HttpOnly` and lasts 14 days. An agent would have to be handed the browser's
  cookie, which also opens the settings page and votes.

### An Access service token per reader

* Bad, because Access guards the operator alone (ADR-0033), and a service token admitted there
  opens `/hosted/`.

### The hash in the tenant's own object

* Bad, because a request brings only the token, so the Worker could not know which object to ask.

### No call limit

* Bad, because the specification says a server MUST rate limit tool invocations, and a leaked token
  could otherwise call without bound.

### A counter in the registry

* Bad, because it is a write to the one registry object on every call. That object serialises
  every page view's session read.

## More Information

* `docs/architecture.md`: §4 has the registry's `mcp_tokens`, §5 says where the endpoint's grade-A
  numbers live, and §6 has the route and its door.
* `docs/hosted-tenants.md`, *A reader's own AI tool*, has the reader's page and the operator's
  steps: issue, hand over, connect, check and revoke.
* `docs/design/ui-language.md` §6 *settings* has the field's layout in the Account category.
* Graded A beside their constants in `workers/app/src/hosted_mcp.js`: the body limit, the
  caching hint's five minutes, the fourteen issues an error lists, the protocol revisions and the
  token's prefix. The limit of 60 in 60 seconds is graded A in `wrangler.hosted.toml`.
* The endpoint logs each get_digest with its tenant, the issue and the length of its text in
  characters (`mcp get_digest`). The token count of a real answer can be estimated from those
  lines in Workers Logs. No real issue was measured here.
* Unverified here, since nothing was deployed:
  * whether Workers Logs' invocation record of a request keeps its `Authorization` header. The
    Worker logs no header, but ADR-0033 left the same question open for `Cookie`, and the record
    is Cloudflare's. The runbook has the operator read one record of a `/mcp` call;
  * Claude Code against the deployed endpoint, and which revision it sends;
  * the rate-limit binding on Cloudflare;
  * the size of a real issue's answer.
