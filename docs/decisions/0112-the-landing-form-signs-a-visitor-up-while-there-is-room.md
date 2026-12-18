---
status: accepted
date: 2026-12-18
decision-makers: "the owner"
---

# The landing form signs a visitor up while there is room, and waitlists them when there is none

## Context and Problem Statement

[ADR-0111](0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md) opened
sign-up: an address on no list that asks at `/login` is mailed a link while the operator's cap has
room. The landing page's form (`website/index.html`, `#waitlist`) still only joined the waitlist, so
a visitor who came to the page was told to wait while places stood empty, and had to find `/login`
to start.

The decision needs three answers: what the form does while sign-up has room, what it says in
return, and how that fits ADR-0111's rule that no answer reveals whether an address is a member,
invited or denied.

## Decision Drivers

* One form, one email field, one Turnstile check: the page's existing waitlist widget.
* The answer reveals nothing about the address (ADR-0111): not whether it is a member, invited or
  denied, whether a link was mailed lately, or whether the mail was sent.
* A deployment that does not wire sign-up behaves as before.
* `/login`, the registry, the cap logic and the Turnstile widgets stay as they are.

## Considered Options

* A. The server decides: `POST /waitlist` signs the visitor up while sign-up is open and not full,
  and joins the waitlist otherwise.
* B. The page asks the server for the sign-up state and shows one of two forms.
* C. Keep the waitlist only, and link `/login` from the page.

## Decision Outcome

Chosen option: A.

After the origin, body, per-IP rate limit and Turnstile checks, in that order and
unchanged, `POST /waitlist` reads the registry's `signUp()`:

* **Open and not full.** The answer is at once `200 {ok: true, signed_up: true}`. In the background
  (`waitUntil`, as the operator's notice is) the `/login` mailer, `createSignIn`, is called with the
  address. If it answers `{refused: "not invited"}` (the cap filled meanwhile, or the address is
  denied), or no link could be mailed (the mailer threw or answered an error), the address joins the
  waitlist with the same entry as before, and the operator's notice follows a new one: an address
  told to check its inbox is never dropped. Any other refusal (a link mailed lately, a cap on asking,
  which that link serves) is logged without the address, and nothing else happens. A fallback join
  the full waitlist refuses is logged too. The answer never waits on, or changes with, any of this.
* **Closed or full.** Exactly as before: the entry is joined, with the same answers, codes and
  operator notice, and no mail is sent.
* **`signUp` throws, or `signUp` or `signIn` is not wired.** The same as closed, so a deployment
  without them is unchanged. A throw is logged.

The answer depends on the deployment-wide sign-up state alone, which `/login` already shows
publicly, never on the address, so the privacy rule of ADR-0111 holds. A visitor on the waitlist
because an address was denied is told they are signed up, as any address is.

**The page.** A `200` with `signed_up` shows a new copy key, `signedUp`, "Check your inbox for a
sign-in link." (the mail is English only, so the Traditional Chinese line says so); a `200` without
it shows the waitlist's own success string. The heading, lead, submit label, hero button, edition
card and nav and footer links stop promising only a waitlist, and no longer say "Coming soon". The
`#waitlist` anchor stays, so old links, `/login`'s full notice among them, still land on the form.

**What this supersedes in ADR-0111.** Its Consequences say that what bounds a stranger asking for
many addresses is the sign-in form's Turnstile check, which `POST /login` runs before any link is
issued, and the runbook built on it says self sign-up asks come only through `POST /login`. That is
no longer so: there is a second path, behind the waitlist widget, bounded by
`WAITLIST_IP_HOURLY_CAP` for each client address and `WAITLIST_DAILY_CAP` for all, and each such
attempt spends the waitlist's daily budget, which a flood of sign-ups can now use up before the
waitlist's own visitors. The rest of ADR-0111 stands, the cap, its recheck at the first sign-in and
the deny list included. ADR-0111 carries a one-line banner pointing here.

### Consequences

* Good, because a visitor starts at once while there is room, from the page they are on.
* Good, because the answer is one shape for every address, so the form is no way to learn who is a
  member, invited or denied.
* Good, because when sign-up is closed or full, or nothing is wired, nothing changes.
* Good, because the mail and the registry's work run after the answer, so its timing is the same
  whatever the address.
* Bad, because the form says "signed up" before the mail is sent: a visitor whose link is held
  (mailed a moment ago, a cap on asking) or whose mail fails sees success and gets nothing new. The
  earlier link still serves in the first case; the second reaches the operator as a failed-mail
  alert (`mailAlert`).
* Bad, because the sign-in mail is English only and the page's Chinese line has to say so.
* Bad, because the waitlist's daily cap is now shared with sign-ups: past it, `/waitlist` answers
  `rate_limited` to everyone, and a visitor can ask `/login` instead.
* Neutral, because `privacy.kept_waitlist` is left as ADR-0111 left it: the waitlist still holds
  what it held, and a visitor who signed up is no entry on it unless the registry refused them.

### Confirmation

`workers/app/test/hosted_waitlist.test.js` (*the form signs a visitor up while sign-up has room*)
holds the open answer and the mail, the fall back to the waitlist on "not invited", no row and the
same answer on another refusal or an error (with no address in the log), the earlier answers and no
mail when sign-up is full or closed, the waitlist path when `signUp` throws or either dependency is
absent, and no mail for a request that fails an earlier check.

## Pros and Cons of the Options

### A. The server decides

* Good, because there is one form and one answer shape, and the state is read after the checks.
* Bad, because the success message is sent before the mail is.

### B. The page asks for the state

* Bad, because it needs a second public endpoint and a page that changes with the state, which can
  be stale by the time the visitor submits.

### C. Link `/login`

* Bad, because a visitor has to leave the page, and `/login`'s own Turnstile is a second check.

## More Information

* `docs/hosted-tenants.md`: *Opening and closing sign-up* (step 10) and *Waitlist*.
* `workers/app/src/hosted_waitlist.js` (`handleWaitlist`) and its wiring in `workers/app/src/hosted.js`.
