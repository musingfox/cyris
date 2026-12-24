---
status: accepted
date: 2026-12-17
decision-makers: "the owner"
---

# A hosted reader may also sign in with Claude, as a second provider beside Google

> Superseded in part by [ADR-0109](0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)
> (2026-12-17). `CYRIS_HOSTED_CLAUDE_PUBLIC` is gone. Until 2026-12-24 the Flagship flag
> `claude-login` decided who was drawn the Claude button and Settings field, and the preview cookie
> below was that flag's `preview`. On 2026-12-24, with the flag on for everyone, the flag and the
> cookie were removed as ADR-0109 prescribes: the button and the field are drawn whenever the Claude
> client is configured, and `/login?claude=preview` and `__Host-claude_preview` no longer exist.
> Everything else here still stands.

> Superseded in part by [ADR-0122](0122-the-sign-in-buttons-take-their-providers-light-or-dark-style-by-the-palette.md)
> (2026-12-24). The button is no longer the Dark variant on every page: under the light palettes it is
> Claude's Light variant. Everything else here still stands.

## Context and Problem Statement

[ADR-0103](0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md) lets a hosted
reader sign in with Google once a mailed link has bound their Google account to their address, and
left other providers to later work. Cyris's readers use AI tools, and most of them hold a Claude
account. Anthropic's "Sign in with Claude" (a beta, an OpenID Connect provider at `auth.claude.com`)
answers who signed in with a stable subject (`sub`), as Google does, so the same binding fits it.

Three things differ from Google and each needs a decision: how the Worker proves itself to Claude's
token endpoint, how it shows a button while Anthropic has not yet approved the app (a Claude account
that is not one of the app's ten testers is refused by Claude itself), and how long it keeps the
subject, which the owner wants shorter than anything else the registry holds about a reader.

## Decision Drivers

* Reuse ADR-0103's flow and rules, so a reader's two providers behave alike, and leave Google's
  behaviour exactly as it is.
* Anthropic's own documentation is the authority on Claude's protocol, the ID token and the button
  (<https://platform.claude.com/docs/en/manage-claude/oauth-apps/sign-in-with-claude-flow>,
  <https://platform.claude.com/docs/en/manage-claude/oauth-apps/buttons>), and its Linked Identity
  Terms, section 2, on what is kept of a person who signs in
  (<https://www.anthropic.com/legal/linked-identity-terms>).
* Keep the least of Claude's answer: no email, no name, no token.
* Until Anthropic approves the app, only its testers can use the button, and a reader who is not one
  must not be shown a button that cannot work.
* The owner's decision of 2026-12-17 on how long the Claude binding is kept.

## Considered Options

* Claude as a second provider through ADR-0103's mailed-link binding, with a client secret
* The same, with a `private_key_jwt` client assertion in place of the secret
* Match Claude's `email` to the invite list (the docs' Step 5)
* Draw the Claude button to every reader from the first deploy

## Decision Outcome

Chosen option: "Claude as a second provider through the mailed-link binding, with a client secret",
because the mail already proves the address, so Claude is asked for a stable `sub` and nothing else,
and the flow, its cookies, its confirm step and its settings row are ADR-0103's run for each provider
rather than written twice.

* **Settings.** `CYRIS_HOSTED_CLAUDE_CLIENT_ID` and `CYRIS_HOSTED_CLAUDE_CLIENT_SECRET`, grade C, set
  as Google's two are, by `scripts/hosted.sh secrets` as optional steps. Claude is on only when both
  are set; otherwise no page shows a Claude button and `/login/claude`, `/login/claude/callback`,
  `/login/claude/link`, `/login/claude/stopped` and `/api/account/claude{,/link,/unlink}` answer 404.
  The redirect URI is `<reader origin>/login/claude/callback`. `CYRIS_HOSTED_CLAUDE_PUBLIC` is a grade
  B var of `wrangler.hosted.toml`, absent by default and no secret: setting it to `"1"` after
  Anthropic approves the app draws the button to every reader, and is a deploy.
* **One flow, two providers.** `workers/app/src/hosted_login.js` keeps one `providerStart`,
  `providerFlow`, `providerCallback`, `providerLink` and `settingsLink`, each taking the provider's
  client, which carries its name, and the cookies, paths, seal label and settings notices are named
  from it. Google's cookie names, seal label and answers are the same strings they were. The
  registry's `identities` table already held a `provider`, so the binding, its mail and the unlink
  need no table of their own. A reader may have both linked.
* **What is asked and kept.** Scope `openid` alone: that returns an ID token with `sub`, and the
  docs' examples add `email`, which nothing here reads. `state`, a `nonce` and PKCE `S256` ride in the
  flow's cookie as Google's `state` and verifier do. The `sub` is stored with the invited address and
  the time it was linked. Claude's email and name are never requested, kept or logged, and neither is
  any token, code or the client secret: a log line names a status or an error's name only. The ID
  token is not stored; `access_token` is ignored.
* **What the docs say that Google's does not.** The callback's `iss` must be exactly
  `https://identity.anthropic.com/users` although the redirect comes from `auth.claude.com`, and an
  `error` is not taken for a decline, since Claude also answers `access_denied` for a person who cannot
  approve; the reader is told the sign-in did not complete. A callback that stops before the code is
  exchanged (a `state` that is not the browser's own, a wrong `iss`, an `error`) is a redirect to
  `/login/claude/stopped`, so the unspent code is not left in the address bar. Unlike Google's, whose
  guide says a token received over TLS from its token endpoint need not be validated, the Claude ID
  token's signature is checked: the key set is read from the `jwks_uri` of the discovery document
  (<https://identity.anthropic.com/users/.well-known/openid-configuration>), fresh for each sign-in so
  a rotated key is never missed and no cached set can go stale, the key chosen by the header's `kid`
  and `alg`, only ES256 accepted (the app's default; an operator who switched it to RS256 in the
  Console must not, or every sign-in fails), and `iss`, `aud`, `exp`, `nbf` and the flow's `nonce`
  checked afterwards. Calls to Claude never follow a redirect and give up after ten seconds.
* **Client secret over `private_key_jwt`.** The token request carries `client_secret` in its JSON
  body, which the docs support in place of a client assertion (HTTP Basic is not supported). A client
  assertion is a short-lived JWT that an identity provider the Worker is federated with issues
  (AWS, Google Cloud, Kubernetes), and a Cloudflare Worker has none to ask, so it would mean the
  operator running a signer and registering it with Anthropic for one button. The cost is that the
  secret is a long-lived credential that the Console shows once, shared with whoever manages the app,
  and that it keys the confirm cookie's seal, as Google's does (ADR-0103 weighs that): whoever holds
  it, with a live link of their own, could seal a binding of that link to any Claude account's `sub`.
  Rotating it in the Console voids any confirm under way.
* **The same account rules as Google.** A sign-in link's confirm page binds the Claude account to the
  invited address after the "Link and sign in" step names that address, and the mail that tells the
  address a Claude account was linked follows. `/login`'s button signs in a bound account, and an
  unbound one gets the refusal page and creates nothing. Settings › Account links and unlinks, with
  the session as the proof of the address, a flow cookie tied to that session by a hash of its form
  token, and the address shown beside the button so the reader sees which account Claude would be
  linked to (the docs ask this of a logged-in reader's link). The confirm page already shows the terms
  and privacy sentence before an account is created, and the Linked Identity Terms ask for exactly
  that.
* **The tester cookie.** While Anthropic has not approved the app, `/login` and the link's page draw
  no Claude button, and Settings no link field, except in a browser that once opened
  `/login?claude=preview`, which sets `__Host-claude_preview=1` (Secure, HttpOnly, SameSite=Lax, 30
  days) and draws the button in that very response. Once `CYRIS_HOSTED_CLAUDE_PUBLIC` is `"1"` the
  cookie matters no more. This hides a button and is no access control: the routes answer anyone who
  posts to them, and Claude refuses a person who is not a tester. A reader who already has a Claude
  account linked always sees how to unlink it, on Settings. The privacy policy names the cookie.
* **Retention, the owner's decision of 2026-12-17, for the Claude binding only.** (a) When a reader
  confirms a deletion on the settings page, which is the moment the mailed delete link is redeemed and
  the grace period starts, every Claude identity row of that tenant's members is deleted in the same
  synchronous turn, not after the 14 days; cancelling the deletion does not restore it. Binding or
  linking Claude while that tenant's deletion is pending is refused (the link stays unspent and the
  page says so), so the row is not made again. (b) Claude identity rows are left out of the daily
  registry export, which `dumpObject` counts in the trailer's `left_out`. Unlinking, a revoke and the
  tenant's deletion delete the row as they delete Google's. Google's rows are kept exactly as ADR-0103
  keeps them, in both respects: the list of providers this applies to is one constant,
  `SHORT_RETENTION` in `workers/app/src/hosted_identity.js`. This also meets the Linked Identity
  Terms' 30 days from an account's closing or a person's request, since the row is gone at the request.
* **The button.** Claude's own, Dark variant (these pages are dark only), from the buttons page: its
  HTML (a `button type="submit"` in a form, which the page allows), its CSS in
  `static/claude-button.css` and its inline SVG logo, one of its allowed phrases (`Continue with
  Claude`, and `Link your Claude account` in Settings, in English in zh-Hant, since the page lists no
  translation). Only its size is ours: the card's width on the sign-in pages, 40px, stacked 12px
  under the other two, and in the CSS the page's one `font-size` line multiplied by the reader's text
  size on Settings, which is the one change to the page's CSS. It is not restyled to the site's pill
  and its logo is not moved. `form-action` names `https://auth.claude.com` on a response that draws
  the button and no other origin is loaded; the site's own rules skip `.claude-button`, as the page
  asks. With Claude configured but hidden and no Google, a page is exactly as it was before.
* **Privacy policy and terms.** The policy says what is kept for a Claude sign-in, that it is deleted
  on unlink and at once on a deletion request, and that the backups do not carry it; it names the
  preview cookie; and it names Anthropic as a recipient that learns a reader signed in, as it names
  Google. Its `updated` date is today's.

### Consequences

* Good, because a reader can sign in with no mail with Claude, with Google or with both, on any
  device, and an account no link bound opens nothing.
* Good, because the registry holds, for Claude, one subject id with the address and a time, deleted at
  the moment a reader asks for their account's deletion.
* Good, because Google's pages, cookies, mails and answers are what they were, and the generalised
  code is held by the Google tests that were there.
* Bad, because a reader whose deletion is cancelled has to link Claude again, and so does every reader
  if the registry is ever restored from a backup, since the backups carry no Claude row. Google's
  links survive both.
* Bad, because the sign-in depends on a third outside service while it is a beta that "might not be
  suitable for production use", whose endpoints, parameters and behaviour can change, and each sign-in
  makes two calls more than Google's, to read the key set.
* Bad, because `sub` is pairwise per OAuth app: a second app, or a test app replaced by a production
  one, gives every reader a different `sub`, and every link has to be made again. The docs advise one
  production app for the life of the integration.
* Bad, because the button is hidden by a cookie and nothing else, so anyone who opens the preview
  address sees it; the cost is a button that Claude then refuses, and no data.
* Neutral, because the secret is long-lived and shared with whoever manages the Anthropic app, as
  Google's is with the Google Cloud project's members.

### Confirmation

`workers/app/test/hosted_claude_login.test.js` shows, with Claude faked at its three calls (the
discovery document, the key set and the token endpoint, the ID token signed ES256 with a key the fake
publishes): an invitation's link plus Claude makes the tenant and binds; an ordinary link binds an
existing member; `/login`'s button signs a bound reader in and an unbound one gets 403 and no
session; the authorization URL's scope is `openid` with a `nonce`, `S256` and the redirect URI; the
token request is a JSON body with `client_secret` and the verifier; a wrong `state`, a wrong or
missing `iss`, an `error`, a wrong `aud`, `iss`, `nonce`, an expired token, a signature made by another
key, an `alg` other than ES256 and an unknown `kid` bind and sign in nothing; nothing of Claude's
answer but `sub` is stored and no log line holds a token or the secret; a reader may have both
providers; the confirm step, its decline, its replaced page and its forged cookie behave as Google's;
settings link, unlink and the other session's flow; the preview cookie's attributes and its effect
on `/login`, the link's page, Settings and the policy's `form-action`; `CYRIS_HOSTED_CLAUDE_PUBLIC`;
and, with the client unset, 404s and unchanged pages. `tenant_registry.test.js` shows that a confirmed
deletion deletes Claude's rows and not Google's, that cancelling does not bring them back, that
linking is refused while it is pending, and that the registry's export carries no Claude row but
all of Google's. `hosted_legal.test.js` shows the policy's sentences, and `tests/test_claude_button.py`
holds the button to the buttons page.

## Pros and Cons of the Options

### Claude through the mailed-link binding, with a client secret

* Good, because it is ADR-0103's, which the owner has accepted, and it asks Claude for one value.
* Good, because the secret needs nothing the Worker lacks.
* Bad, because of the secret's cost above.

### The same, with a `private_key_jwt` client assertion

* Good, because no long-lived secret would exist to leak or rotate.
* Bad, because a Worker has no identity provider that issues the assertion; the operator would run one
  and keep it registered with Anthropic.

### Match Claude's `email` to the invite list

* Good, because a reader could use Claude with no mail at all.
* Bad, for ADR-0103's reasons: the address is Claude's account's, vouched for by `email_verified` only
  by how the person signed in to Claude, and it needs the `email` scope, so an email would be read and
  need keeping.

### Draw the Claude button to every reader from the first deploy

* Good, because there is no preview address or cookie.
* Bad, because until Anthropic approves the app a reader who is not a tester presses a button Claude
  refuses.

## More Information

* `docs/architecture.md` §4 has the `identities` table and its Claude exceptions;
  `docs/hosted-tenants.md` has the operator's Claude Console setup and its check;
  `docs/design/ui-language.md` records the button's exception to the site's tokens.
* The Claude app is in testing: before it is published for review, Anthropic's page says only the
  app's test users, up to ten, can sign in, and that after a review it is "Active" for any Claude
  user. `CYRIS_HOSTED_CLAUDE_PUBLIC` is set after that.
