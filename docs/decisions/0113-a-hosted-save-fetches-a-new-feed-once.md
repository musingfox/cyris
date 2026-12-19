---
status: accepted
date: 2026-12-19
decision-makers: "the owner"
---

# A hosted save fetches a new feed once and refuses it unless it answers RSS or Atom

## Context and Problem Statement

[ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md) holds a hosted tenant's
feed URL to rules of its shape alone at the save: "The URL is not fetched at the save", and its
*More Information* leaves "a live fetch of a feed when it is saved" out of that decision.
[ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md) counts the same as a cost
of the wizard: a home page or a dead address is saved, and only a run shows that it gives nothing.

That cost was paid on 2026-12-18. A reader saved a government site's RSS help page, an HTML page and
not a feed, and the site's real feeds answer Cloudflare's egress with HTTP 403 and
`cf-mitigated: challenge`. The page said the source was saved; four runs over two days found no
article, and nothing told the reader why.

The hosted Worker has three ways to write a feed: the settings page's `POST /api/sources`, the MCP
tool `add_sources`
([ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md)), and the wizard's
`POST /api/onboarding/feed-check`. The question is whether a save should read the feed first.

## Decision Drivers

* A reader learns at the save, in their own words, why a feed will give nothing.
* The fetch is the poll's own, held to the same rules at every hop
  ([ADR-0057](0057-a-hosted-feed-url-is-held-by-its-host-and-cloudflares-egress.md)), so a save
  opens no address the poll would refuse.
* A save the reader waits on ends in bounded time.

## Considered Options

* A. Fetch a new feed once at the save, through the poll's held fetch, and refuse it unless it
  parses as RSS or Atom.
* B. Keep saving unfetched, and show a failing feed's health on the Sources tab after its polls.
* C. Fetch at the save, and replace a page that links a feed with that feed.

## Decision Outcome

Chosen option: A.

All three ways call one check (`workers/app/src/hosted_feed_check.js`). It fetches the address
with `fetchHeld` and `textWithin` from `workers/rss/src/buffer.js` under the hosted poll's
`heldPoll` (each hop held to `urlRefusal`, at most 5 redirects, a body of at most 5 MiB), parses
it with the poll's `parseFeed`, and bounds the whole by a deadline of 15 s (grade A, beside the
constant: under the 20 s the poll gives one fetch). The outcome:

* RSS or Atom, with entries or none: saved as before.
* An HTTP status outside 2xx: refused with the status; a 403 is told apart, saying the site refused
  Cyris's server.
* A body that is no feed: refused as not RSS. When it is an HTML page that links a feed with
  `<link rel="alternate">` of an RSS or Atom type (`feed_check.json`), the refusal names that
  feed's address. The address is not swapped in: the reader saves it if they want it.
* A body past the poll's 5 MiB cap: refused as too large to be a feed.
* No answer by the deadline, or no connection: refused, saying so. The deadline aborts the fetch
  itself, so a timed-out check spends nothing more.

The settings page refuses on its URL field; `add_sources` names each failing feed with its reason
and writes nothing; the wizard answers 422 with the reason. The words are `hosted_settings.refused_url_*`
keys in the UI catalogs.

Not fetched: a feed the onboarding catalog lists, and an address the tenant already holds (a new
lane or name for it, or `add_sources` naming it again). A source saved before this decision is not
checked again.

Rejected: B, because a reader who has just pasted the address is the one placed to fix it, and a
health note reaches them only after a run has failed; C, because a page can link several feeds or
the wrong one, and the reader should choose.

This is a new decision, not a reversal of ADR-0040, which left a fetch at the save out of its
scope; ADR-0040 and ADR-0064 carry a banner pointing here. The self-hosted and cloud settings page
(TriageServer `_handle_post_source`) is unchanged.

### Consequences

* Good, because a page that is no feed, or a site that refuses Cloudflare's egress, is refused at
  the save with its reason, rather than leaving every issue empty.
* Good, because the check is the poll's own fetch and parse, so a feed that passes is one the poll
  reads, and the save opens no address the poll would not.
* Bad, because every new feed costs one more subrequest, up to six with redirects, and up to 15 s
  of the reader's wait. `add_sources` checks its feeds six at a time (workerd's limit on open
  connections, so none waits for a connection on its own deadline) and an address spelt twice
  once, so a call of 30 feeds that all hang waits up to five deadlines.
* Bad, because a site that is down for a moment is refused, and the reader must try again later.
* Bad, because the wizard checks a pasted feed and then saves it, so that feed is fetched twice.
* Neutral, because a site that answers a feed to the save may still refuse a later poll; the
  Sources tab's health shows that, as before.
