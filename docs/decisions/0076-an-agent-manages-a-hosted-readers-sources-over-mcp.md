---
status: accepted
date: 2026-12-08
decision-makers: "the owner"
---

# An agent manages a hosted reader's sources over MCP

> Amended by [ADR-0097](0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md) (2026-12-14): the sources step offers the AI tool first, and its confirm leads to the first issue.
>
> Amended by [ADR-0124](0124-an-agent-gets-a-hosted-readers-newsletter-address-over-mcp.md) (2026-12-25): behind a flag, a token that manages sources may also get the tenant's newsletter address and the steps to forward to it; still no tool reads mail.

## Context and Problem Statement

Choosing sources is the step of the hosted onboarding
([ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)) that asks the most of a
reader. An AI tool they already use may know what they read, and can search for feeds the catalog
lacks. The hosted MCP endpoint
([ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)) only reads:
that record counts on an injected line having nothing there to act on.

A throwaway server, tried by the owner in claude.ai on 2026-12-08, showed that Claude can ask with
its own tappable choices, pick from the 148 catalog feeds, find feeds outside it, and save them in
one call. Nothing of it was wired to a tenant.

The owner decided the same day that an agent may go on managing sources after the first issue, that
it may change and remove them as well as add, and that a removal is confirmed twice. What is left is
how, and what limits a misled agent.

## Decision Drivers

* A reader can tend their sources by talking to their agent, at any time.
* An issue's text comes from outside, and the same agent reads it.
* A token handed out as one that "cannot change anything" keeps to that.
* An agent spends no AI allowance and casts no vote.
* The wizard works whole for a reader with no agent.

## Considered Options

* A new token for the tenant manages sources for as long as it lives
* Write tools only until the tenant's first issue
* Cyris's own model picks from a sentence the reader writes

## Decision Outcome

Chosen option: "a new token for the tenant manages sources for as long as it lives", because it is
what the owner asked for, and since it replaces the old token, the tenant still has only one.

* **Which tokens.** The registry marks a token made from this change on as one that manages sources.
  One made before has no mark and stays read-only until the reader replaces it.
* **What it reaches.** Sources alone, by the settings page's own rules (`rssSource`, `urlRefusal`,
  `max_sources`). No tool writes another setting or a vote, starts a run, reads mail, or touches the
  account or a token.
* **`list_sources`** answers the tenant's sources and the catalog.
* **`add_sources`** adds RSS sources, all of one call or none, and leaves one already held as it is.
* **`update_source`** changes a source's lane or address, or restores a stopped newsletter.
* **`remove_sources`** removes RSS sources and stops newsletters, as the settings page does.
* **A removal takes two calls.** The first changes nothing: it names what would go and answers a code
  made from those sources as they stand. Only a second call with that code removes them, and a code
  from before a change to them is refused. The tool tells the agent to ask the reader between the two
  and is annotated destructive, so a client that asks before such a tool asks as well. A new address
  for a source goes the same way, since it drops the old feed.
* **`check_feeds`** takes up to 10 public addresses and says, for each, the feed found, its newest
  date, how many posts it shows for 30 days, and three titles, labelled as outside content. The
  Worker fetches by the poll's rules (each hop checked, the body bounded, four at a time) and refuses
  an address with a query. It has a rate limit of its own. No address or title is stored or logged.
* **A check is advice.** `add_sources` does not fetch, as no hosted save does
  ([ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md)). Substack answers some
  of Cloudflare's polls 429 (`workers/rss/README.md`), so a refused check says "could not tell", never
  "no feed".
* **The wizard's own list stays.** The sources step offers the catalog until the first issue, not only
  while the tenant has no source, so a reader can pick by hand before or after an agent adds.

### Consequences

* Good, because a reader can ask for a source, or to be rid of one, whenever they think of it.
* Bad, because a line in an issue written to look like an instruction now has something to act on: an
  agent it misleads can add, change or remove the tenant's sources.
* Bad, because the second call proves the agent asked twice, not that a person answered: Cyris cannot
  see who agreed. Only a confirmation on Cyris's own page would, at the cost of leaving the chat.
* Neutral, because the harm in Cyris stops at sources: a stopped newsletter can be restored, and the
  removal's answer names each feed and address, so it can be added again.
* Bad, because `check_feeds` fetches an address an agent chose. A misled agent that also reads the
  reader's mail could write a secret into an address's host or path. Refusing a query and limiting
  the rate narrow this and do not close it.
* Bad, because connecting takes a pasted token, and ChatGPT takes no such token.

### Confirmation

Tests over the real registry and tenant objects hold: a token from before refused every write;
another tenant untouched; an add over the cap, or with one bad address, writing nothing; a removal's
first call changing nothing, its second removing exactly what the first named, and a stale or made-up
code refused; a new address held to the same; every hop of a check held to the rules; a 429 answered
as unknown; and no checked address in a log line. A hosted tenant's first issue, made from sources an
agent added, is the check on the deployment.

## Pros and Cons of the Options

### Write tools only until the first issue

* Good, because no issue's text and no write tool are ever open to one token at once.
* Bad, because a reader past their first issue could not ask an agent to change anything. The owner
  chose otherwise.

### Cyris's own model picks from a sentence

* Good, because nothing is connected and every reader can use it.
* Bad, because it knows only that sentence and searches nothing. It may still be added beside this.

## More Information

Once accepted, it amends ADR-0067 (one read-only tool; a token that changes nothing), adds a path
beside ADR-0064's sources step, and amends
[ADR-0020](0020-new-deployments-start-from-onboarding.md), which shows the list only while `sources` is
empty. The pages' words that say a token cannot change anything, and the privacy policy's line on
MCP, change with the code.
