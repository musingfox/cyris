---
status: accepted
date: 2026-12-14
decision-makers: "the owner"
---

# The tour's Gmail verification mail names Gmail's own sender and link host

## Context and Problem Statement

[ADR-0093](0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)
makes the tour's demo data invented throughout, "every URL under a reserved TLD (`.invalid`)". The
tour's chapter on forwarding newsletters runs on the demo settings page's Inbox, where the reader
opens Gmail's verification mail by its `Confirmation link`, as they will on their own page. The
Inbox puts a mail's link under that label only for Gmail's forwarding verification: a mail from
Gmail's verification sender with an https link on `google.com` whose path holds `vf-`
(`confirmLink` in `workers/app/src/hosted_inbox.js`, its three values in
`workers/app/src/hosted_inbox_hints.json`). A mail whose sender and link are under `.invalid` is
never that mail, so the page would show no `Confirmation link` for the tour to point at.

## Decision Drivers

* The demo shows what the product draws: the Worker's own `mailView` reads the mail, and the page's
  own `mailCard` draws it (ADR-0093).
* Nothing is sent or received, and nothing in the demo leads anywhere.
* The exception is as narrow as the rule it bends.

## Considered Options

* The mail in Gmail's real shape: Gmail's verification sender and a `vf-` link on `google.com`
* A `.invalid` sender and link, with the hints extended to accept them
* A hand-drawn `Confirmation link` the tour puts into the page

## Decision Outcome

Chosen option: "the mail in Gmail's real shape", because it is the only one in which the Inbox the
reader learns is the one the product draws. This supersedes ADR-0093's "every URL is under a
reserved TLD" in part, for this one mail.

* The mail is invented and lives in `src/cyris/tour_issue.json` (`gmail_mail`): its sender is
  `forwarding-noreply@google.com`, Gmail's verification sender, and its one link is
  `https://mail.google.com/mail/vf-` followed by an invented token that names no request. Its text
  holds no code, so the Inbox puts its link first, under `Confirmation link`, as it does for such a
  mail with no code. Every other address and URL in it, and in the rest of the demo data, stays
  under `.invalid`.
* The hosted Worker runs its own `mailView` on it when it serves `/tour/settings`, and puts the
  result in the page as data that nothing runs. The page's stand-in answers `/api/inbox` with it.
* The link is inert: the page draws it from `mailView`'s output, and the tour takes its address
  (`href`) off as it is drawn, keeping its words, so no click, middle-click, context menu or drag
  has anywhere to go and the browser opens nothing; the tour takes a press on it, or Enter, to move
  its step on. The page's policy lets it fetch only `/static/i18n/`, so no request could leave in
  any case.
* `tests/test_build_tour.py` exempts exactly that sender and that link from its `.invalid` check,
  and nothing else.

### Consequences

* Good, because the tour points at the page's own `Confirmation link`, drawn by the code a reader's
  own Inbox runs, so a change to `mailView` or `mailCard` reaches the demo, and
  `workers/app/test/hosted_tour.test.js` fails if the mail stops being one `mailView` confirms.
* Bad, because one real host is named in the demo data. Nothing fetches it: the drawn link has no
  address, so a press, a middle-click or a menu opens nothing (the tour probe's
  `ch2-confirm-link-opens-nothing`, `ch2-confirm-link-has-no-address` and
  `ch2-confirm-link-middle-click-opens-nothing`), and the policy refuses any request.
* Neutral, because the token is invented and Gmail answers no such request: even opened by hand
  outside the page, the link confirms nothing.

### Confirmation

`tests/test_build_tour.py` holds every other host in `tour_issue.json` to `.invalid`, and the two
exempt values to Gmail's hints; `workers/app/test/hosted_tour.test.js` holds that the page's mail is
`mailView`'s output with a filled `confirm`; the tour probe holds that the drawn link carries no
address and that a press or a middle-click on it opens nothing, the press moving the step on with no
navigation and no request.

## Pros and Cons of the Options

### The mail in Gmail's real shape

* Good, because `mailView` and `mailCard`, the code a reader's own Inbox runs, draw the demo's
  `Confirmation link`, so the tour teaches the page the reader will use.
* Good, because the rule that keeps any other mail's link from that label is left as it is.
* Bad, because a real host and a real sender are named in the demo data, so the `.invalid` check
  carries one exception, held to exactly these two values.

### A `.invalid` sender and link, with the hints extended to accept them

* Good, because every URL stays under `.invalid`.
* Bad, because a reader's own Inbox would then confirm a mail from a `.invalid` sender: the rule
  that keeps a stranger's "Verify" link from the label would be widened for a demo.

### A hand-drawn `Confirmation link` the tour puts into the page

* Good, because no real host is named.
* Bad, because the demo would show the tour's drawing, not the Inbox's, and drift from it the
  moment `mailCard` changes.
