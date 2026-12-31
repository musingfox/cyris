---
status: accepted
date: 2026-12-14
decision-makers: "the owner"
---

# The hosted wizard drops its votes step, offers the reader's AI tool first, and its wait offers a tour

> Superseded in part by [ADR-0127](0127-the-hosted-ways-screen-offers-an-opml-import-as-a-third-way.md)
> (2026-12-31). The sources step now has three ways, not two, the third importing an OPML file. Their
> order, the AI tool first, and the rest of this record still stand.

## Context and Problem Statement

The hosted wizard is basics, sources, votes and first issue
([ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)), its votes step dealing
older articles from the buffer and queuing the reader's answers on them
([ADR-0065](0065-an-onboarding-vote-is-queued-on-a-buffered-article.md)). A new hosted reader then
waits minutes for the first issue on a page that says only that it is being made. The owner decided
on 2026-12-12 and 2026-12-13 that the wait should teach: an interactive demo issue with a coach tour
([ADR-0093](0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)).
The tour teaches voting on a real digest page, which the votes step taught on cards, and with it the
step is one more screen between a reader and their first issue.

## Decision Drivers

* The first issue starts as early as the reader can start it.
* What a vote does is taught where votes are cast: on a digest page.
* A reader who already uses an AI tool is offered the quicker way to sources first.
* The self-hosted wizard is not changed.

## Considered Options

* Drop the votes step from the hosted wizard, reorder the sources ways, and offer the tour on the wait
* Keep the votes step and add the tour on the wait
* Move the votes step after the first issue

## Decision Outcome

Chosen option: the first, the owner's of 2026-12-12/13.

* The hosted wizard is basics, sources and first issue: `ONBOARDING_HIDDEN_STEPS` adds `votes`.
* The sources step's two ways put `Discover from my AI tool` first, `Pick them myself` second;
  the import's confirm goes on to the first issue, not to votes.
* While the first issue is made, or left for later, the quiet page's primary action opens the
  tour (ADR-0093). What the quiet page does with a published issue is ADR-0093's and
  [ADR-0096](0096-after-the-tour-the-quiet-page-offers-the-first-issue-rather-than-opening-it.md)'s.
* The hosted Worker no longer answers `POST /api/onboarding/cards` and `/votes`, and
  `TenantDb.recordVote` no longer takes `buffered`. The run's read of the buffer for a queued vote
  stays until no vote queued before the deploy can still be read from the buffer, 8 days after it.
* An address that still names the dropped step, `#votes`, opens the listed step after it, the first
  issue, so a reader on that step when the change is deployed goes on rather than back to basics.

This supersedes in part ADR-0064 ("Its steps are language, schedule, sources, votes and first
issue"), ADR-0065 whole, and
[ADR-0020](0020-new-deployments-start-from-onboarding.md) for the hosted edition (its wizard "votes on
a few older articles"), and amends
[ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) (the order of the two ways; the
import's confirm leads to the first issue).

### Consequences

* Good, because the first issue starts one step sooner.
* Bad, because the first issue is built with no vote, as ADR-0064's option C was; the reader's
  first votes shape the second.
* Bad, because some of what the wizard and the tour teach overlaps (accepted by the owner).
* Neutral, because the self-hosted wizard keeps its votes step.

### Confirmation

`tests/test_build_shared_settings.py` holds the hosted wizard's steps to basics, sources and
first issue; `tests/test_onboarding_page.py` holds the hidden step's markup;
`workers/app/test/hosted_onboarding.test.js` holds the removed routes as 404. The onboarding probe
(`scripts/onboarding_probe.py`) walks the hosted wizard's three steps (`hosted-three-steps`), the
order of the two ways (`agent-way-first`), the import's confirm on to the first issue
(`import-confirm-to-first-issue`), an address left on `#votes` (`old-votes-hash-to-first-issue`),
and the quiet page's one primary, the link into the tour (`start-becomes-the-waiting-page`);
`scripts/tour_probe.py` walks the tour itself.

## Pros and Cons of the Options

### Keep the votes step and add the tour

* Good, because the first issue is shaped by votes.
* Bad, because voting is taught twice before the first issue, and the issue starts later.

### Move the votes step after the first issue

* Good, because no step stands before the first issue.
* Bad, because a vote on an old card after a real issue exists is a worse place to vote than
  the issue itself.
