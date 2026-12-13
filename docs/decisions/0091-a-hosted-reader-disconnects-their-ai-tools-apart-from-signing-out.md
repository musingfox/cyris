---
status: accepted
date: 2026-12-12
decision-makers: "the owner"
---

# A hosted reader disconnects their AI tools apart from signing out

## Context and Problem Statement

[ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) made *Sign out of all devices* end three things in one synchronous turn: every
session of the tenant, its connection stamp, so every OAuth grant, and its MCP token. A reader who
signs out to end a browser's access loses every AI tool with it, and has to connect each again.

On 2026-12-12, after using it, the owner decided that an AI tool's sign-in and a person's sign-in are
separate:

* *Sign out of all devices* ends the web sessions alone;
* a new *Disconnect all AI tools*, in Settings > AI tools, ends every OAuth grant and the MCP token,
  and leaves the web sessions;
* each says, beside its button, that a reader who suspects someone else uses the account presses both:
  first *Sign out of all devices*, then *Disconnect all AI tools*;
* no list of tools and no way to end one tool; the 90-day idle lifetime stays.

## Decision Drivers

* The owner's points.
* Neither action alone ends all access. Disconnecting alone leaves a signed-in device that can press
  *Allow* and connect a tool again, or make a key; signing out alone leaves a tool someone else
  allowed. Done in that order, nothing is left: the second needs a new sign-in, which needs the
  reader's mailbox.
* The registry still decides on every request whom a grant reaches (ADR-0084, ADR-0088).

## Considered Options

* Two actions, each ending one kind of sign-in
* One action, as in ADR-0088
* Sign out of all devices with a choice to keep the AI tools

## Decision Outcome

Chosen: "two actions, each ending one kind of sign-in", because it is what the owner asked for, and
each action is still one press over one registry call.

### Sign out of all devices

`signOutEverywhere` deletes the tenant's sessions and nothing else. The stamp and the MCP token
stay, so every OAuth grant and the key keep working. Its button keeps no confirm, as before.

### Disconnect all AI tools

A new registry method deletes the tenant's `connection_stamps` row and its `mcp_tokens` row in one
synchronous turn, and answers how many of each it ended. It checks no session: ending access is never
unsafe, so a session that ended while the request was read changes nothing. A new
`POST /api/account/disconnect-tools`, beside `/api/account/sign-out`, calls it after the same origin
and form-token checks, and leaves the cookie alone.

In Settings it is a field in AI tools, after the caution line and before the *Advanced: connection
key* fold: a label, its help, and a danger button that takes the destructive confirm
(docs/design/ui-language.md §4). The next Allow makes a new stamp, as after ADR-0088's rotate; the
guide and Advanced show the key as gone, as after a revoke.

*Revoke connection key* in Advanced stays: it ends the key alone and leaves the OAuth tools.

### What ends a connection

| Event | ADR-0088 | Now |
| - | - | - |
| Sign out of all devices | every web session, every OAuth tool and the MCP token | every web session; no tool |
| Disconnect all AI tools | not there | every OAuth tool and the MCP token; no web session |
| Sign out in one browser, session expiry | no tool | the same |
| 90 days without a refresh | that tool | the same |
| Reader taken off the tenant, deletion | every session and tool | the same |
| Pause, pending deletion | refused, kept | the same |

Everything else in ADR-0088 stands: the stamp, the checks on every request with a grant, the
lifetimes, and the session checks in Allow and in a reader's request for a key, which still keep an
ended session from making either.

### What the reader is told

* Settings > Account (`account.sign_out_all_help`): it ends the sign-in on every browser, this one
  included, and leaves the AI tools connected. If you think someone else uses your account, sign out
  of all devices, sign in again, then disconnect all AI tools in AI tools.
* Settings > AI tools, the new field: it disconnects every AI tool and revokes the connection key, and
  leaves you signed in. If you think someone else uses your account, sign out of all devices first,
  since a device still signed in could connect a tool again.
* The consent card (`oauth.lasts`): the tool works until it goes 90 days unused or the reader
  disconnects all AI tools in Settings; signing out does not end it.
* Both catalogs, `en.json` and `zh-Hant.json`, carry each change.

Grants and keys made before this need nothing: their stamp and token are unchanged.

### Consequences

* Good, because signing out, on one browser or on all, no longer costs the reader their tools.
* Good, because a reader can end every tool without signing out.
* Bad, because ending all access is two presses in an order, and only the help says so. A reader who
  presses one believes they are done while a door stays open.
* Bad, because a reader who signs out of all devices after losing a phone, and does nothing more,
  leaves every tool that phone allowed connected until it idles 90 days.

### Confirmation

`workers/app/test/hosted_oauth.test.js`, over the real routes, registry and library, checks that:

* after *Sign out of all devices*, the old access token, refresh token and MCP token still work;
* after *Disconnect all AI tools*, the old access token, refresh token, unexchanged code and MCP token
  are each refused, the session that pressed it still opens settings, another tenant's grants and key
  still work, and a new approval works while the old grant stays refused;
* ADR-0088's other checks still pass.

The settings probe covers the new field, its destructive confirm and the key's state after it, and
`tests/test_catalog_coverage.py` holds the changed and new keys.

On the deployed Worker, a real client keeps working after *Sign out of all devices*, is refused after
*Disconnect all AI tools*, and reconnects only when a person presses Allow.

## Pros and Cons of the Other Options

### One action, as in ADR-0088

* Good, because one press ends all access, and no order has to be explained.
* Bad, because every sign-out of all devices costs every tool, which is the case the owner hit.

### Sign out of all devices with a choice to keep the AI tools

* Good, because the help and the choice sit at one button.
* Bad, because a checkbox on a single press is one more control, and still leaves no way to end the
  tools without signing out.

## More Information

* Supersedes [ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) in part: what *Sign out of all devices* ends, and what the reader is
  told. Its stamp, checks and lifetimes stand.
* Amends [ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) and
  [ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md) as ADR-0088 did, the
  other way: *Sign out of all devices* no longer ends the MCP token or any OAuth connection;
  *Disconnect all AI tools* does.
* ADR-0087 is held by an open proposal, and 0089 and 0090 were taken while this one was open, so this record is 0091.
