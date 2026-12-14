---
status: accepted
date: 2026-12-13
decision-makers: "the owner"
---

# After the tour, the quiet page offers the first issue rather than opening it

## Context and Problem Statement

[ADR-0093](0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)
ends the tour, or lets it be left, on the hosted wizard's quiet page, "which opens a published issue
by itself as it does today". A reader who comes back from the tour has just been taught the digest
page on a demo issue, and the owner decided on 2026-12-13 that this reader should be prompted to
open the first issue, not moved to it: a page that changes under them right after the tour reads as
one more step of the tour. Every other arrival, and a page that waits on the run from the start,
still opens a published issue by itself.

The page must know that it came back from the tour with nothing stored: the tour stores nothing
(ADR-0093), and neither does the quiet page, which finds the run on the server.

## Considered Options

* A mark in the address the tour goes back to, read and taken out by the page (chosen)
* A flag in `sessionStorage` set by the tour
* Never open the issue by itself, for any arrival

## Decision Outcome

Chosen option: "a mark in the address". The tour's way back to the quiet page is
`/onboarding?from=tour#first-issue` (`static/tour.js` `BACK.wait`). The page reads `from=tour` once,
takes it out of the address with `history.replaceState`, and keeps it for its whole life: a made
issue, whether it was made before the reader came back or while they stay, turns the page to its
done state with `Read it` as its one primary, and the page never navigates. A reload is an ordinary
arrival. This supersedes only ADR-0093's clause that the waiting page opens a published issue by
itself after the tour; the rest of ADR-0093 stands.

### Consequences

* Good, because the reader the tour brought back chooses when to leave the waiting page.
* Good, because nothing is stored, and the mark leaves no trace a reload or a shared address keeps.
* Neutral, because a reader who reloads the page after the tour is moved to a made issue, as any
  other arrival is.
* Bad, because a reader who comes back from the tour to a made issue presses once more to read it.

### Confirmation

`scripts/onboarding_probe.py` holds both arrivals with a made issue (`waiting-page-opens-a-made-issue-on-arrival`,
`waiting-page-back-from-the-tour-offers-a-made-issue`), a run that ends while the page that came back
from the tour waits (`waiting-page-back-from-the-tour-offers-the-issue-its-run-made`), and the mark
leaving the address (`waiting-page-back-from-the-tour-drops-the-mark`). `scripts/tour_probe.py`
`tour-skeleton-walk` holds the mark on the tour's way back.

## Pros and Cons of the Options

### A flag in `sessionStorage`

* Good, because the address stays plain.
* Bad, because it is stored, against ADR-0093's tour that stores nothing, and outlives the page it
  was meant for: a later visit in the same tab would still read it.

### Never open the issue by itself

* Good, because one behaviour for every arrival.
* Bad, because a reader who waited on the page, or opened it anew once the issue was made, would
  press for what they came for; the owner kept that behaviour for them.
