---
status: accepted
date: 2026-12-21
decision-makers: "the owner"
---

# A sign-in link's page names the link's address before it shows any button

## Context and Problem Statement

A hosted reader signs in with a mailed single-use link
([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)). The link opens
`/login/confirm#<token>`, whose one script moves the token into a form, and the reader presses
Sign in. Nothing binds the link to the browser that asked for it. Whoever asks for a link for their
own address can hand it to someone else, by a forward or a message made to look like Cyris's mail.
If that person opens it and presses Sign in, they are signed in to the asker's digest. Mail they
then forward in, and anything they add, lands in the asker's tenant. Since
[ADR-0111](0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md) opened sign-up,
the asker need not have been invited.

The Google and Claude paths from a link's page are guarded already.
[ADR-0103](0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md) (and
[ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md) for Claude) asks before binding
an account, on a page that names the address the link was mailed to. The plain Sign in button names
nothing. This record closes that gap: how does a reader who presses Sign in learn whose digest they
are entering, without taking away the ways a link is meant to be used?

## Decision Drivers

* A link the operator mails, a link the landing form signs a visitor up with
  ([ADR-0112](0112-the-landing-form-signs-a-visitor-up-while-there-is-room.md)), and a link asked
  for on a phone and opened on a laptop must all still sign in.
* No new cookie, table or privacy-policy change.
* No more presses for a reader who opens their own link.
* The page that already guards the provider paths does it by naming the address and leaving the
  judgement to the reader (ADR-0103). One rule for every button is easier to reason about than two.
* The check must not become a way to learn addresses: only a request holding a live link may be
  told one.

## Considered Options

* A. Name the link's address on the confirm page, above every button, before any button is shown.
* B. Bind the link to the browser that asked for it with a cookie, and refuse it anywhere else.
* C. Set the same cookie, and let a browser without it sign in only after a further page that names
  the address.
* D. Two steps for every link: a first press shows the address, a second signs in.

## Decision Outcome

Chosen option: A, because it gives every sign-in button the defence ADR-0103 gave the provider
buttons, at no cost to any of the ways a link is used, and with no cookie, no press and no table.

* **The look-up.** Once the page's script has the token, it asks this site which address the link
  signs in to: a `POST /login/confirm` with the token and the field `lookup=1`. The Worker answers
  it with the registry's `signInLink`, the read ADR-0103 added, which spends and writes nothing. The
  answer is the line `sign_in.confirm_address` with the address, as JSON. A link that is spent, past
  its time or no link at all gets one 400 answer that names nothing. The look-up is a POST, so the
  same-origin check that guards every sign-in form refuses one sent from another site. A POST
  without the field spends the link exactly as before.
* **The page.** The form, and every button in it (Sign in, Google, Claude), is drawn hidden. The
  script writes the address line, and under it `sign_in.confirm_yours`, which asks the reader to
  check that the address is theirs, and only then shows the form. The address goes in as
  text, never as markup. A link that opens nothing shows the existing words that it has expired or
  been used. A look-up that fails on the way, or at the Worker with a 5xx, shows those same words
  and no button: they tell the reader to ask for a new link, which is a way on either way.
  A browser that runs no script sees the title and the legal links, as before, and never a button.
* **The policy.** The confirm page's Content Security Policy adds `connect-src 'self'` for the
  look-up. No other page's policy changes, and no other page may connect anywhere.

This changes what ADR-0033 says of the confirm page (*The token rides in the fragment*): the page
now asks the Worker for the link's address before it offers the press. ADR-0033's text is not
changed; a banner at its top points here.

### Consequences

* Good, because a reader handed someone else's link sees whose digest it opens before any button
  is there to press, on every path, in the same words for each.
* Good, because the operator's invitation, the landing form's sign-up and a link opened on another
  device sign in as before, with the same one press.
* Good, because nothing new is stored: no cookie, no column, no log of the look-up.
* Neutral, because the page makes one more request before it is ready. It is the size of a token,
  and its answer is one line.
* Bad, because the defence is the reader's attention. A reader who presses Sign in without reading
  the line is signed in to the asker's digest as before.
* Bad, because an address that looks like the reader's own (a letter swapped, a look-alike domain)
  may pass a quick glance. A disguise made of characters that are not letters is handled: an
  address with a Unicode control or format character (Cc or Cf, such as U+202E, which turns the
  text after it around, or U+200B, which draws nothing) is not an address to `isEmail`, so no link
  is mailed to one, and the operator's invite, sign-up and the waitlist refuse it too.
* Bad, because a browser that blocks the look-up, or a network that drops it, shows no button, and
  the words that the link has expired or been used, which is not what happened. The reader can open
  the link again, or ask for a new one from `/login` as those words say.

### Confirmation

`workers/app/test/hosted_login.test.js`, under *signing in to a hosted tenant*, holds it. The page
is drawn with every button hidden, its policy allows its script by that script's own hash and
connects to `'self'`, and no other sign-in page's policy has a `connect-src`. A look-up with a live
link answers its address and spends nothing, so the link still signs in once. A spent link, one
past its time, and a token that is no link get one answer that names no address. A look-up from
another site is refused. The page's own script is run against the Worker: it shows the buttons only
once the address is written above them, the failure words for a spent link, and the same words for a
look-up that fails. *The shape of an address* holds that `isEmail` refuses a control or format
character and takes an address in any script, and *sign-up up to the operator's cap* that no link
is mailed to, and no operator's invite made for, an address with one.

## Pros and Cons of the Options

### A. Name the address before any button

* Good, because it costs no press, no cookie and no table, and breaks no way of using a link.
* Good, because it is the defence the provider paths already have (ADR-0103).
* Bad, because it relies on the reader reading the address.

### B. A cookie that binds the link to the browser that asked

* Good, because a link opened in any other browser opens nothing, read or not.
* Bad, because it breaks every link no reader's browser asked for: the operator's invitation, the
  landing page's sign-up, which another site asks for, and a link asked for on one device and
  opened on another.
* Bad, because it adds a cookie the privacy policy would have to name.

### C. The cookie, and a further page that names the address without it

* Good, because a reader in the browser that asked signs in with no page that names anything.
* Bad, because the browser without the cookie gets the same defence as A, a page that names the
  address, so the attack it is meant to stop is stopped no better.
* Bad, because it costs a cookie and a page on top of A.

### D. Two presses for every link

* Good, because the address is on screen before the press that signs in, with no script needed for
  the look-up.
* Bad, because every reader pays a second press at every sign-in, to defend against an attack that
  needs someone else's link.
* Bad, because a reader who presses through without reading is no better guarded than under A.

## More Information

The gap was found in a review of the hosted sign-in (item M1: the link is not bound to the browser
that asked for it). The owner chose this option on 2026-12-21: no cookie, no further press, no
refusal of a link opened on another device, and the address named so the reader can judge, as
ADR-0103 does.

The page's words are `sign_in.confirm_address` and `sign_in.confirm_yours` in
`src/cyris/locales/en.json`. The sign-in pages are drawn in English, so no other catalog words them.
