---
status: accepted
date: 2026-12-15
decision-makers: "the owner"
---

# The tour's Inbox shows the reader's own newsletter address

> **Superseded in part by [ADR-0102](0102-the-interface-has-its-own-language-setting.md):** the tour's catalog is picked by the tenant's `interface.language`, else its `digest.output_language`; the Worker reads those two settings and the newsletter address, and nothing else of the tenant's. The rest of this record stands.

## Context and Problem Statement

[ADR-0093](0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)
makes the tour's demo data invented throughout and has the Worker read nothing of the tenant's but
the output language its catalog is picked by. Chapter 2 of the tour starts on the demo settings
page's Inbox (step `nl-address`): it points at the newsletter address and asks the reader to press
`Copy`. With an invented address (`reader-7f3k@inbox.cyris.invalid`), Copy gave the reader nothing
they could use, so the tour wrote nothing to the clipboard and said the address was the demo's. The
reader then has to find the same field again on their own page to do what the chapter just taught.

## Decision Drivers

* The chapter teaches forwarding newsletters to Gmail; what it has the reader copy should be what
  they paste into Gmail.
* The demo still writes nothing to the tenant and the page's policy stays as it is.
* The exception is as narrow as the rule it bends: one datum, read the way the real Inbox reads it.
* A reader with no address yet still walks the chapter.

## Considered Options

* The reader's own address, put in by the Worker as it serves the page
* The invented address, as before
* A link from the step to the reader's own Inbox

## Decision Outcome

Chosen option: "the reader's own address, put in by the Worker as it serves the page", because it
lets Copy give the reader the address they will paste into Gmail without leaving the tour. This
supersedes ADR-0093's "every address is invented" and "reads nothing of the tenant's but the output
language" in part, for this one datum.

* The build still holds the invented address (`inbox_address` in `src/cyris/tour_issue.json`, under
  `.invalid`), and writes it into `workers/app/src/tour.build.json` as the placeholder the Worker
  replaces. The reader's address is never written into the build or any committed file.
* When the Worker serves `/tour/settings`, it reads the address as `GET /api/inbox` does
  (`inboxAddress` in `workers/app/src/hosted_inbox.js`, over the same registry read and inbound
  domain), puts it in the page as data nothing runs, and writes it into the Gmail verification mail's
  text in place of the placeholder before its own `mailView` reads the mail. `/tour` reads nothing
  more than before.
* With an address, the page's Inbox shows it, the simulated Gmail window types it, the step's line
  says it is the reader's own, and Copy writes exactly that address to the clipboard: the page's
  stand-in lets that one write through and no other.
* With none (no address yet, or no inbound domain to write it on), everything is as it was: the
  invented address in the field, the window and the mail, the line that says the address is the
  demo's, and Copy writes nothing. The step stays walkable as before.
* Nothing else of the tenant is read; the Gmail account (`reader@mail.demo.invalid`), the mail's
  sender and its `vf-` link stay as ADR-0098 set them.

### Consequences

* Good, because the reader leaves chapter 2 with their own address on the clipboard, the one their
  Settings › Inbox and the waiting page show.
* Bad, because the demo settings page now reads one datum of the tenant's, from the registry, on
  every request for it.
* Neutral, because the address is the reader's own and the page goes to that reader's live session
  only, served no-store, under the same page policy as before; it is not a secret from them.

### Confirmation

`workers/app/test/hosted_tour.test.js` holds that `/tour/settings` for a tenant with an address
serves it in the page's data and the mail's text and not the placeholder, that a tenant with none
gets the build's page, and that nothing else of the tenant is read; `tests/test_build_tour.py`
holds the placeholder under `.invalid` as the one address the Worker swaps; the tour probe's
`ch2-clipboard-gets-the-address` holds that Copy writes exactly the served address, and
`ch2-clipboard-gets-nothing` that a reader with none gets nothing written.

## Pros and Cons of the Options

### The reader's own address, put in by the Worker as it serves the page

* Good, because Copy gives the reader the address they paste into Gmail, without leaving the tour.
* Good, because the address is read as `GET /api/inbox` reads it, so the demo and the reader's own
  Inbox cannot show different addresses.
* Good, because the build and every committed file keep only the invented placeholder.
* Bad, because the demo settings page reads one datum of the tenant's, and its page differs per
  tenant.
* Bad, because a reader with no address yet still sees the invented one, so the page has two states
  the tour must walk.

### The invented address, as before

* Good, because the demo reads nothing of the tenant's but its language.
* Bad, because Copy gives the reader nothing they can use, and the chapter ends without the one
  thing it set out to hand them.

### A link from the step to the reader's own Inbox

* Good, because the demo stays wholly invented.
* Bad, because it takes the reader out of the tour in the middle of a chapter, to a page whose
  controls write for real.
