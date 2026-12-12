---
status: accepted
date: 2026-12-11
decision-makers: "the owner"
---

# A hosted reader's AI tool stays connected until it idles 90 days or every device is signed out

> Superseded in part by [ADR-0089](0089-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md) (2026-12-12): *Sign out of all devices* ends the web sessions alone; a new *Disconnect all AI tools* in Settings > AI tools ends every OAuth connection and the MCP token. The stamp, its checks and the lifetimes stand.

## Context and Problem Statement

[ADR-0084](0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md) bound each OAuth grant to the
session that approved it. A session lasts 14 days from its sign-in and is not extended by use, so a
tool is cut off within 14 days, sooner when it was approved late in a session, and at once when the
reader signs out of that browser. ADR-0084 accepted that cost. The MCP token, which opens the same
tools, never expires and outlives *Sign out of all devices*;
[ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) left whether it
should to the owner.

On 2026-12-11 the owner decided:

* a connection ends after 90 days idle, counted again from each refresh;
* old connections are ended by rotating one value, not by keeping a row per connection;
* a registered client's record lasts 180 days, so that it outlasts an idle grant;
* *Sign out of all devices* stays a single press, since a tool it disconnects only has to be
  connected again and nothing is lost.

## Decision Drivers

* The owner's points.
* The registry decides on every request whom a grant reaches; an unexpired access token opens
  nothing once its access is taken away (ADR-0084).
* A reader who lost a device, or suspects a tool, has one action that ends everything.
* A reader's consent is not stretched: today's grants were allowed "for as long as this sign-in
  lasts".

## Considered Options

* One random value per tenant, which each grant carries
* A registry row per connection
* A second `sessions` row per grant, lasting 90 days
* The library's `listUserGrants` and `revokeGrant`
* The session binding, kept

## Decision Outcome

Chosen: "one random value per tenant", because it gives the lifetime and one action that ends every
connection, with no list to keep and no extra read per request.

### The connection stamp

The registry gets a table `connection_stamps`: `tenant_id`, its key, and `stamp`, 32 random bytes.
A tenant has one row or none. The stamp is no credential: knowing it opens nothing.

* **Allow.** One synchronous registry call takes the approving session's hash and, only while that
  session is live, answers its tenant's stamp, making one if there is none. The grant's `props`
  become `{tenant, stamp}`. Because that call checks the session and reads the stamp together, a
  sign out of all devices that lands during an approval either stops it or leaves it a dead stamp.
* **Rotate.** Deletes the row. The next Allow makes a new one, so no old grant matches again.

### Every request with a grant

`/mcp`, the code exchange and the refresh each ask the registry, never a cache:

* the tenant has no stamp, or another than the grant's, or the `props` have another shape: the grant
  has ended. `/mcp` answers its 401; the token endpoint answers `invalid_grant`, and the library
  revokes the grant;
* the stamp matches and the tenant is not `active`: refused for now and kept
  (`temporarily_unavailable`), as in ADR-0084;
* otherwise the grant opens its tenant.

### What ends a connection

| Event | Before | Now |
| - | - | - |
| Sign out in one browser | ends the tools approved there | ends no tool |
| Session expires after 14 days | ends the tools approved in it | ends no tool |
| Sign out of all devices | ends every OAuth tool, keeps the MCP token | ends every OAuth tool **and the MCP token** |
| 90 days without a refresh | not reachable | ends that tool |
| Reader taken off the tenant, deletion | ends every tool | the same: the stamp is deleted |
| Pause, pending deletion | refused, kept | the same |

*Sign out of all devices* deletes the sessions, the stamp and the MCP token in one synchronous turn.
Rotating alone is not enough: a device still signed in could press Allow again, or make a new MCP
token. A reader's request for an MCP token checks its session again in the turn that writes the
token, so one still open when the session ended makes none. A tool cannot reconnect by itself, since `/authorize` always shows its card to a signed-in
reader and waits for Allow.

There is no list of connections and no way to end one: the reader's one action ends all of them.

### Lifetimes

`refreshTokenTTL` and `refreshTokenIdleTTL` are both 90 days, so a grant starts with 90 and each
refresh sets 90 again. There is no absolute maximum. An access token still lasts an hour, so a tool
in use refreshes.

`clientRegistrationTTL` goes from 90 days to 180. The library renews a registered client
([ADR-0085](0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md)) only on a token request
past half its term. At 90 days, a client that last refreshed on day 44 loses its registration on day
90, after 46 idle days, and its live grant then fails with `invalid_client`. At 180 the least is 90.

### Grants made before this

They carry a session and no stamp, so they end at their next request and the reader connects once
more. The library could rewrite them at a refresh, but the card they were allowed on promised that
signing out ends them.

### What the reader is told

* The consent card (`oauth.lasts`): the tool works until it goes 90 days unused or the reader signs
  out of all devices; signing out of one browser does not end it.
* Settings > Account (`account.sign_out_all_help`): the button also disconnects every AI tool and
  ends the connection key. It stays a single press.

### Consequences

* Good, because a tool in use stays connected, whatever the reader's browser does.
* Good, because *Sign out of all devices* now ends all access, which settles ADR-0067's question.
* Good, because a request still costs one registry call.
* Bad, because ending one tool means ending all of them, and reconnecting each.
* Bad, because whoever holds a reader's session or mailbox for a minute can allow a tool of their
  own, which lasts while it is used, and no page shows it. Only *Sign out of all devices* ends it. An
  MCP token made that way lasts today too, but shows in settings.
* Bad, because an injected line in an issue (ADR-0084) has a longer-lived tool to act on.
* Bad, because a dead grant's entry stays in `OAUTH_KV` up to 90 days after its last refresh, not 14,
  and an unused registered client's up to 180, not 90. Neither holds an address.
* Neutral, because a tool's use is not a sign-in. The privacy policy's count of months without one,
  not started yet, would include a reader who reads only through a tool; that is to be settled before
  it starts.

### Confirmation

`workers/app/test/hosted_oauth.test.js`, over the real routes, registry and library, checks that:

* after the approving browser signs out, and after its session expires, `/mcp` and a refresh work;
* after *Sign out of all devices*, the old access token, refresh token, unexchanged code and MCP
  token are each refused, another tenant's still work, and a new approval works while the old grant
  stays refused;
* a sign out of all devices between the card and Allow, or during Allow, leaves no working grant;
* a grant of the old shape, or with another tenant's stamp, is refused;
* a refresh moves the grant's expiry to 90 days on, and a client last refreshed just before half its
  registration's term still refreshes 89 days later;
* ADR-0084's removal, pause, resume and deletion tests still pass.

On the deployed Worker, a real client keeps working after a sign out, is refused after a sign out of
all devices, and reconnects only when a person presses Allow.

## Pros and Cons of the Other Options

### A registry row per connection

* Good, because each tool can be listed and ended alone.
* Bad, because it is a table with a write per refresh, a settings list, and client names to treat as
  untrusted, for a control the owner does not want yet. It can be added later over this.

### A second `sessions` row per grant

* Good, because every check stays as it is.
* Bad, because a `sessions` row would no longer mean a browser, which the operator's session counts
  and last sign-in dates rely on.

### The library's `listUserGrants` and `revokeGrant`

* Bad, because KV shows a delete elsewhere only after up to a minute or more, and listing needs a
  stable id of the reader in every token.

### The session binding, kept

* Good, because a lost device's access ends within 14 days with no action.
* Bad, because every reader reconnects every tool at least every 14 days.

## More Information

* Supersedes ADR-0084 in part: the session binding, what a grant holds, the 14-day lifetime and what
  ends a grant. Its routes, consent flow, scope and limits stand.
* Amends ADR-0067 and
  [ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md): *Sign out of all
  devices* also ends the MCP token and every OAuth connection.
* Amends ADR-0085: a registered client's record lasts 180 days, not 90.
