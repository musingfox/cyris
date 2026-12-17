---
status: accepted
date: 2026-12-17
decision-makers: "the owner"
---

# A hosted reader may sign in with Google, bound to their address through a mailed link

## Context and Problem Statement

[ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md) signs a hosted reader in with a
single-use link mailed to an address on the operator's list, and nothing else. A session lasts 14
days, so a reader opens a mail every fortnight and on every new device, and a mail that is late or
filtered keeps them out until it arrives. Readers asked for a way in that needs no mail each time,
and most of them already hold a Google account.

Google's OpenID Connect answers who signed in with a stable subject (`sub`) and an email address. The
question is what makes a Google account a reader of a tenant: nothing in Google's answer is on the
operator's list, which names addresses.

## Decision Drivers

* Only an address the operator invited enters a tenant, and only the operator decides which
  ([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md));
  an outside account never makes a tenant of its own.
* A reader whose Google address differs from the invited one can still use Google.
* No rule about whose email Google vouches for (`email_verified`, `hd`, Workspace domains) should be
  load-bearing.
* The mailed link stays the way in that always works, including for a reader with no Google account.
* The registry keeps no credential: its rows are exported with backups and must open nothing.
* Off unless the operator sets it up: a Worker without the settings is as it was.

## Considered Options

* Bind a Google account to an address through a mailed link: the reader opens a link, chooses
  Google there, and the link's address is bound to Google's `sub`
* Match Google's email to the invite list
* Keep the mailed link alone

## Decision Outcome

Chosen option: "bind a Google account to an address through a mailed link", because the mail already
proves the address, so the binding asks nothing of Google but a stable `sub`, and an account no link
bound opens nothing.

ADR-0033's driver "no new external service" is given up for this: a Worker with the two settings
sends a reader to Google and calls Google's token endpoint. ADR-0033 otherwise stands, and its text
is not changed.

* **Settings.** `CYRIS_HOSTED_GOOGLE_CLIENT_ID` and `CYRIS_HOSTED_GOOGLE_CLIENT_SECRET` (grade C, the
  hosted Worker's own secrets, set by `scripts/hosted.sh secrets` as optional steps). Google is on
  only when both are set; otherwise no page shows a Google button and the Google routes answer 404.
* **Binding.** The confirm page a mailed link opens (an invitation or an ordinary link) has a second
  button, "Continue with Google". It does not spend the link; it sends the reader to Google with the
  link's raw token held in a short-lived cookie, after checking the link would still open a
  session, so a spent one fails before the detour. An invitation's link makes the tenant as it
  always does.
* **Confirming the address.** Google's return from a link's page spends and binds nothing. It shows
  the address the link was mailed to, read from the registry without spending the link, and asks
  "Link and sign in" or "Don't link". Only the Link answer redeems the link as Sign in does, and
  that redeem binds Google's `sub` to the link's address in the registry's `identities`. "Don't
  link" spends and binds nothing, and the mailed link still signs in. Why: a link opens whatever
  address it was mailed to, and a link is easily forwarded, or sent to someone to trick them. Without
  the question, whoever opened someone else's link and pressed Continue with Google tied their own
  Google account to that address for good. Their later Continue with Google landed in that
  address's tenant, where anything they added went, and their own address could no longer bind the
  account. Naming the address lets them see it is not theirs. An account bound to the link's address
  already is not asked, since linking it changes nothing; one bound to another address is told that
  its account belongs to a different cyris address, which is never named, and that the mailed link
  still signs them in, and nothing is spent.
* **Signing in.** "Continue with Google" on `/login` opens a session for the address a `sub` is bound
  to, in the tenant that address is a member of. An account bound to no address gets a page that
  says to sign in once with a mailed link and choose Google there, and no tenant and no session.
* **What is read of Google's answer.** The ID token from Google's token endpoint is checked for
  `iss`, `aud` and `exp`, and only `sub` is taken. Its signature is not checked: Google's
  documentation says a token received directly from the token endpoint over HTTPS, authenticated with
  the client secret, can be trusted
  ([OpenID Connect, "Obtain user information from the ID token"](https://developers.google.com/identity/openid-connect/openid-connect)).
  Google's email is not read or stored.
* **The flow's cookie.** `state`, a PKCE verifier (S256), the page to return to and, from the confirm
  page, the link's raw token ride in a `__Host-` cookie that lasts ten minutes, `HttpOnly`, `Secure`,
  `SameSite=Lax`, `Path=/`, cleared by the callback whatever it answers. The cookie carries the token
  and never its hash: the registry keeps only hashes so that its rows open nothing, and a hash taken
  from a cookie would make them credentials again.
* **The confirm step's cookie.** Between Google's answer and the reader's, a random binding id, the
  link's raw token, Google's verified `sub`, the page to return to and an expiry ten minutes on wait
  in a second `__Host-` cookie of the same attributes, sealed with an HMAC-SHA-256 keyed with the
  Worker's Google client secret, under a label of its own. What it carries was checked at Google's
  answer, so unlike the flow's cookie it must not be the reader's to write: no reader can put another
  `sub` or another link in it without the secret. The secret is not the Worker's alone, though: the
  Worker sends it to Google's token endpoint with every exchange, and members of the Google Cloud
  project can view it in the console. Whoever holds it, with a live link of their own, can seal a
  binding of that link to any Google account's `sub`, the same in every app, and so bind someone
  else's Google account to their own address before its owner does; a leaked secret is rotated in
  the console, which also voids any confirm under way. The key is the secret itself, not a key
  derived from it with HKDF, since a derived key is open to whoever holds the secret all the same; a
  dedicated grade C key would separate the two, at the cost of a third setting. The seal was chosen
  over a registry row of pending bindings because it adds no state to declare or clean up.
* **Answering the confirm page.** The page's form carries the binding id, and a Link answer whose id
  is not the cookie's links nothing: a browser holds one confirm cookie, so with two links' pages
  open the second's replaced the first's, and without the id the first page's Link bound the account
  to the second page's address. The Link answer asks the registry again, so a confirm posted a second
  time finds its link spent. Don't link clears the cookie of the binding its page was drawn for, and
  the cookie is cleared whatever the Link answer is. Nothing on the server marks a binding declined:
  a copy of the sealed value taken before the decline still links until its ten minutes end. That
  window is accepted as the reader's own, since the cookie is `HttpOnly` and only the browser that
  saw the page held it.
* **Linking from the settings page.** A signed-in reader can link an account from the Account
  category of their settings page: their session proves the address, as a mailed link does, so no
  confirm page comes between, and Google's return binds the account to that session's address and
  goes back to the settings page. The flow's cookie carries a hash, under a label of its own, of
  the session's form token, and the callback binds only when the request's own session makes the
  same hash, so a flow one session started cannot bind to another session's address; a reader who
  signed out and back in as someone else meanwhile binds nothing. The settings page's policy lets no
  form leave it, so its button posts with `fetch` and its form token as its other account buttons
  do, and its script goes to the address at Google the route answers. An account bound to another
  address binds nothing, and the settings page says so in words of its own: the sign-in page's tell
  a signed-out reader to use their mail.
* **Telling the address.** Each time an account is newly bound to an address, by a link's confirm
  step or from the settings page, the Worker mails that address, through the sign-in's own binding
  and sender, that a Google account was linked at that time, in UTC, and that if it was not them,
  they unlink it on their settings page and write to support. The registry says whether its row
  was added, so binding an account the address held already mails nothing. The mail is not awaited:
  a send that fails never changes the sign-in's answer and is told to the operator as a failed
  sign-in mail is, naming no address. It is what is left to the owner of an address whose link
  someone else pressed Link on.
* **Unlinking.** From the same category a reader unlinks every Google account bound to their
  address; Continue with Google at `/login` then signs them in no more, and their sessions stay.
* **Leaving.** Unlinking, a revoke or the tenant's deletion deletes the address's identities, the
  last two with its member row, so an address invited again is signed in by no account its earlier
  reader bound.

### Consequences

* Good, because a reader with a bound account signs in with no mail, on any device.
* Good, because no rule about Google's email decides anything, and a Google address that differs from
  the invited one works.
* Good, because an account no link bound never gets a tenant or a session: open sign-up stays closed.
* Good, because the mailed link is unchanged and always present.
* Bad, because the hosted sign-in depends on a second outside service, and its pages send the reader
  to `accounts.google.com`, so their form-action policy names that host.
* Bad, because the registry now holds a Google subject for each bound reader, exported with the
  registry's backup until the reader unlinks it or the member's row goes. The privacy policy says so, and names Google as a
  recipient that learns a reader signed in: the one provider it names, since the button names it.
* Good, because a reader sees on their settings page whether an account is linked, and can link or
  unlink one there.
* Good, because a reader who opens someone else's link is shown that address before their Google
  account is tied to it, and can decline with nothing spent.
* Bad, because binding takes one more press, and a reader who presses Link on an address that is not
  theirs is still bound to it, until the address's owner, whom a mail tells, unlinks it.
* Neutral, because the first Google sign-in still needs one mail, which a reader who signs in once a
  fortnight needed anyway.

### Confirmation

`workers/app/test/tenant_registry.test.js` ("the registry's outside accounts") and
`workers/app/test/hosted_google_login.test.js` show, with Google faked: an invitation link plus
Google makes the tenant and binds; an ordinary link plus Google binds an existing member; Google on
`/login` signs a bound reader in to their tenant and runs the tenant's setup; an unbound `sub` gets
403, no tenant and no session; a state mismatch, a wrong `aud`, a wrong `iss` and an expired token are
refused; an identity bound to another address is told so and leaves the link unspent; deleting a
member deletes its identities; the flow cookie's attributes; and with the settings unset, no button
and 404s. "the confirm step between Google and the link" shows that nothing is bound or spent until
the Link answer, that a decline leaves the link unspent and nothing bound, and that a confirm posted
again, forged, sealed under another secret or past its time is refused. "linking and unlinking
Google from the settings page" shows that a link from settings binds to the session's address and
returns to the settings page, that a flow one session started binds nothing for another or for
none, that an account bound elsewhere binds nothing and gets its own words, that unlinking removes
every account of the address so `/login` then answers 403, that both routes refuse a cross-site
post, one without the form token and one with no session, and that without the settings the three
routes answer 404. "the mail that tells an address a Google account was linked to it" shows that a
new binding, from a link's confirm step, an invitation or the settings page, mails the bound address
once with the time, the settings page and the support address, that a rebind, a sign-in and an
account bound elsewhere mail nothing, and that a failed send, or no mail binding, still signs the
reader in and alerts the operator without the address.

## Pros and Cons of the Options

### Bind through a mailed link

* Good, because the address is proven by the mail, as it is today, and Google proves only that the
  same person is back.
* Good, because it needs no knowledge of which Google addresses Google is authoritative for.
* Bad, because the first Google sign-in needs a mail.

### Match Google's email to the invite list

* Good, because a reader could use Google with no mail at all.
* Bad, because Google is authoritative only for some addresses: `email_verified` alone does not prove
  a non-Gmail address is the reader's, and the rules (`hd`, Workspace, consumer accounts on other
  domains) would have to be right for a stranger never to enter another reader's tenant.
* Bad, because a reader whose Google address differs from the invited one could not use it.

### Keep the mailed link alone

* Good, because nothing changes and no outside service is added.
* Bad, because every sign-in on every device waits on a mail.

## More Information

* `docs/architecture.md` §4 has the `identities` table; `docs/hosted-tenants.md` has the operator's
  Google Cloud setup.
* Left to later work: other providers. Claude is the second, run through this ADR's flow, with its own
  retention for its rows ([ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md)).
* Amended on 2026-12-17, before the first deploy, after an independent review found the forwarded
  link case: the confirm step, the dedicated answer for an account bound elsewhere, the check of
  the link before the detour, and HEAD on the callback answering 405 so it spends no code.
  A second review that day found two confirm pages in one browser binding to the later page's
  address, which the binding id closes, and that the client secret does leave the Worker, which the
  confirm cookie's bullet now says.
* Amended on 2026-12-17, still before the first deploy, with what the first version left open:
  the privacy policy's words, linking and unlinking from the settings page, and the mail that tells
  an address an account was linked to it.
