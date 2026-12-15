---
status: proposed
date: 2026-12-02
decision-makers: ""
---

# A hosted reader sees their newsletter address and the mail waiting there, on their settings page

> Amended by [ADR-0101](0101-a-hosted-tenant-is-given-its-newsletter-address-when-the-registry-creates-it.md) (2026-12-15): a tenant is given its address when the registry creates it, so a new reader no longer waits for the operator to issue one.

## Context and Problem Statement

A hosted tenant's newsletters arrive at a random address the registry holds
([ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md)). Only the operator
could read that address (`GET /hosted/tenants/<tenant>/address`) and the mail queued at it
(`scripts/hosted.sh check`, which lists sender and subject and never the body). So a reader could
not subscribe to a newsletter alone: they did not know the address, and a subscription's
confirmation mail, or Gmail's forwarding confirmation code, reached them only through the operator.
The owner decided on 2026-11-23 that the closed beta needs a help page and that a reader sees their
own address; the review of that card found the confirmations had to be readable too, or the reader
still could not finish a subscription without the operator.

The questions this record answers: where a signed-in reader sees the address and the mail, how a
mail's body is shown without letting the mail's own markup run in the page, how the Worker writes a
whole address when it holds only its local part, and where the help page lives.

## Decision Drivers

* The reader finishes a newsletter subscription and a Gmail forward without the operator.
* Mail that reached one tenant's address is shown inside that tenant's session alone.
* Nothing a sender wrote runs in the page: no HTML, script, style, image or tracking pixel of a
  mail is rendered.
* Nothing new is kept, and nothing is kept longer: the privacy policy's `privacy.kept_newsletters`
  already says what the queue holds and for how long.
* The settings page is one page every edition shares
  ([ADR-0043](0043-one-settings-page-an-edition-locks-a-key.md)), and the reader's account already
  lives there ([ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md)).
* The owner decided on 2026-11-23 that readers' addresses are `<random>@readcyris.com`, on a
  catch-all of the apex routed to `cyris-hosted`, which settles the domain ADR-0034 left open.

## Considered Options

Where the address and the mail are shown:

* An Inbox category on the hosted settings page, after Sources
* A panel in the Account category
* A page of its own, `/inbox`, rendered by the Worker

How a mail's body is shown:

* The text part, or the HTML part's text, with the links and codes read out of it, every value set
  as text in the page
* The HTML part in a sandboxed `<iframe srcdoc>`
* The subject and the sender alone

## Decision Outcome

Chosen: "an Inbox category on the hosted settings page" and "the text, with the links and codes
read out of it".

* **The category.** The hosted build of the settings page gains Inbox after Sources, built only with
  the hosted Worker's `account` terms, as Account is; a local or cloud page has neither. It shows the
  address with a Copy button, or, with none, a line naming the support address; then the newest
  `INBOX_SHOWN` (20) messages the tenant's `newsletters` queue holds, which is the mail no run has
  read yet, newest first. Account is the account's lifecycle (export, sign-out, deletion); the inbox
  is intake, beside the sources its mail becomes, so it is a category of its own rather than an
  Account panel. A page of its own would be a second signed-in page with its own policy, site bar and
  form token, where the settings page already has all three and is where a reader looks for their
  sources.
* **The route.** `GET /api/inbox` (`workers/app/src/hosted_inbox.js`) is a route of the settings
  page: the router has checked the session, and the tenant is the session's; no path, body or header
  names one ([ADR-0029](0029-a-hosted-tenants-pages-live-in-its-durable-object.md)). It reads the
  registry's `inboundAddress` and `TenantDb.inbox`, the tenant's own object. While the tenant's
  deletion is pending it is refused 409, as every settings route is (ADR-0061).
* **The body.** The Worker answers each message as `{sender, subject, received_at, text, cut, links,
  codes, confirm}`, read from the first `MAIL_READ` (200,000) characters of each part, so a sender's
  unclosed tag, comment or quote costs one pass: the HTML part is scanned once, front to back, with
  `indexOf`, and no pattern backtracks over an unbounded run. The text is the text part, or the HTML
  part's text with its `head`, `script`, `style`, `template` and `noscript` blocks, its comments and
  every tag dropped (an unclosed one ends the part), cut at `TEXT_SHOWN` (4000) characters; the anchors of the
  HTML part and the URLs written in the text, http(s) only, each once, at most `LINKS_SHOWN` (20);
  and the runs of 6 to 10 digits standing alone in the subject or the text with its links taken out,
  at most `CODES_SHOWN` (5), so a Gmail code in a subject such as `(#123456789)` is read and a year
  is not. `confirm` is Gmail's forwarding verification link and nothing else (2026-12-04): the first link
  of a mail whose sender is Gmail's verification sender, an https link on `google.com` or a
  subdomain of it whose path holds `vf-`; the sender, host and path hint are data in
  `hosted_inbox_hints.json`. Any other mail has `confirm: null`, so a stranger's "Verify your
  account" link or a newsletter's own confirm link is never put under the page's "Confirmation
  link" label. A verification message that holds a link and no code (zh-Hant) then shows that link
  first when the mail has no code. A link written in the text ends at its first full-width stop
  (`。，、；！？`) or full-width bracket, as an ASCII bracket ends it, and a code is never read from
  what is written against a link, so the digits of a cut-off URL are none.
  The page (`src/cyris/entrypoints/static/inbox.js`) sets each value with `textContent` and a
  link's `href` only after checking again that it is http(s), opened in a new tab with `rel="noopener
  noreferrer"` and `referrerpolicy="no-referrer"`, with the link's host shown beside words the mail
  chose. The settings page's policy, `img-src 'self'`, would refuse a remote image anyway.
* **The address.** The registry holds an address's local part alone. The domain is a new grade-B,
  Worker-only setting, `CYRIS_HOSTED_INBOUND_DOMAIN` (graded in `workers/app/src/router.js`,
  `HOSTED_INBOUND_DOMAIN`, which the hosted Worker reads it by), which `wrangler.hosted.toml`'s `[vars]` set
  to `readcyris.com` beside the two hosts, as the owner decided on 2026-11-23. Unset, or not a
  domain, the inbox names no address and says to write to support. The email() handler does not
  check the recipient's domain yet; that check is a change of its own.
* **The help page.** `/help` is a public page of `workers/app/src/hosted_legal.js`, beside `/privacy`
  and `/terms` and laid out as they are, both languages on one URL, no script; it is no legal text,
  so it names no authoritative language and no date. It tells a reader (as amended 2026-12-04, since newsletter platforms refuse a `readcyris.com`
  address) to subscribe with their own email, how to set up a Gmail forward and filter with the
  confirmation link or code read from Inbox, which the Inbox category states too, how to add a feed, how votes work, when issues come out, and to write to support. The
  three pages' site bar starts with Help, and every sign-in page links it.

### Consequences

* Good, because a reader subscribes to a newsletter and verifies a Gmail forward without the
  operator.
* Good, because no markup a sender wrote is rendered, and the only remote request a mail can cause
  is a link the reader chooses to open.
* Good, because nothing new is stored, and the policy's account of the queue still holds: a message
  leaves the inbox when a run reads it, or after `newsletter_hold_days` (8) when no run takes it.
* Bad, because a subscription's confirmation from a sender the tenant has not had becomes a new
  source and an article at the next run (ADR-0050) and leaves the inbox; a reader who has not
  confirmed by then finds its link only in the raw page, if anywhere. The help page and the category
  both say to confirm before the next issue.
* Bad, because a mail with neither a text part nor readable HTML shows only its links, and a code
  shorter than 6 digits or written with separators is not read out; it is still in the text.
* Bad, because until the operator issues a tenant an address (`scripts/hosted.sh address rotate`)
  its reader sees none, only the line to write to support.
* Neutral, because the operator's report still lists the queue without its bodies.

### Confirmation

* `workers/app/test/hosted_inbox.test.js` drives `hosted.js`: each reader sees their own tenant's
  address and mail and never another's; no session is sent to the sign-in; no address while the
  tenant has none or the domain is unset; newest first, at most `INBOX_SHOWN`, and a message a run
  deleted gone; refused while a deletion is pending; `mailView` dropping markup, scripts, styles,
  non-http(s) links, a year and a link's digits; and a whole record of an unclosed anchor, quote,
  script, comment, tag or entity read in well under a second.
* `workers/app/test/inbox_card.test.js` holds the card to text alone and http(s) links, with a DOM
  stand-in that throws on any markup; `tests/test_build_shared_settings.py` holds that stand-in's
  slots to the built template and Inbox to the hosted page alone; `tests/test_ui_spec.py` the
  categories' order.
* `workers/app/test/hosted_help.test.js` holds `/help`: public, no script, both languages, the six
  topics, the source cap and the hold the Worker holds, and the links to it.
* Unverified here: the page in a real browser, the clipboard, and a real newsletter's and Gmail's
  confirmation through the inbox on the trial deployment, which is the owner's step after deploy.

## Pros and Cons of the Options

### An Inbox category on the hosted settings page

* Good, because the session, the form token, the policy and the site bar are the settings page's.
* Good, because a reader finds it beside Sources.
* Bad, because the shared page gains a second hosted-only category.

### A panel in the Account category

* Good, because Account is already hosted-only.
* Bad, because Account is about leaving: an export, signing out everywhere and deleting.

### A page of its own, `/inbox`

* Good, because the Worker could render it whole on the server, testable without a browser.
* Bad, because it is a second signed-in page with its own policy and chrome, outside the one
  settings page the owner chose (ADR-0043).

### The HTML part in a sandboxed `<iframe srcdoc>`

* Good, because a reader sees the mail as sent.
* Bad, because the mail's images and tracking pixels load, which tells the sender the mail was
  opened and from where, and a sandbox's rules are one mistake from running the mail's script.

### The subject and the sender alone

* Bad, because a confirmation link or code is in the body, so the reader still needs the operator.

## More Information

* ADR-0034 carries a banner pointing here.
* `docs/hosted-tenants.md` §9.1 routes the `readcyris.com` catch-all to the Worker, and §10
  the checks of the inbox and `/help` on the trial deployment.
