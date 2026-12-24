---
status: accepted
date: 2026-12-17
decision-makers: "the owner"
---

# Hosted feature flags are on Cloudflare Flagship, behind one function that knows only a tenant id and a preview bit

> Carried out in part (2026-12-24). The first flag, `claude-login`, had been on for everyone and was
> removed with its calls, its tests and the cookie `__Host-claude_preview`, as *A flag is removed
> once its feature is stable for everyone* below prescribes. The Claude button and Settings field are
> drawn whenever the Claude client is configured, and `/login?claude=preview` is gone. No caller
> passes `preview` any more: the one flag left, `run-no-internet`
> ([ADR-0118](0118-a-hosted-runs-container-has-no-internet-of-its-own.md)), is asked with the tenant
> id alone. `flagOn`, its failing closed and the limit on what a context may hold still stand.

## Context and Problem Statement

[ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md) hides the Claude sign-in's button
from everyone but the app's testers until Anthropic approves the app, and then shows it to everyone
by a var, `CYRIS_HOSTED_CLAUDE_PUBLIC`, which only a deploy changes. That is one feature with one
audience rule written in code. The next feature that must reach some readers before others would
need its own var, its own cookie and its own deploy, and "some readers" has no home: no place says
which tenants are in.

Cloudflare Flagship is a feature-flag service with a Workers binding. A flag is a value the owner
switches in a dashboard, with rules that choose who gets which value, and the Worker asks it per
request: `env.FLAGS.getBooleanValue(key, defaultValue, context)`
(<https://developers.cloudflare.com/flagship/binding/>). Its docs do not say whether the app id is
sensitive, and they say `cf deploy` provisions a new app for the binding by default while a
Wrangler config names an existing one by `app_id`.

## Decision Drivers

* Change who sees a feature without a deploy, and name an audience by tenant.
* Whatever sits in the flag service's dashboard is data this project keeps, outside the registry's
  deletion and the registry's backup. A rule that names a reader keeps that reader there.
* A flag must never be the reason a page fails, and a feature that is not decided is off.
* The sign-in pages have no session and are the first thing every reader meets.
* The code stays public and the owner's identifiers do not
  ([ADR-0087](0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)).

## Considered Options

* Flagship, behind one function, with a context of a tenant id and a preview bit alone.
* One grade B var per feature, as ADR-0105 did.
* Flags the project keeps itself, in the registry, with its own dashboard.

## Decision Outcome

Chosen option: "Flagship, behind one function, with a context of a tenant id and a preview bit
alone", because it gives the owner an audience by tenant with no deploy and no new place for state in
§4's list, and because narrowing what the Worker may send it keeps the one thing the vars could not
do, a store of readers, out of it.

* **One function.** `flagOn(env, key, context)` in `workers/app/src/hosted_flags.js` is the only
  code that reads `env.FLAGS`, and answers a boolean. It calls `getBooleanValue(key, false,
  context)` and answers `true` only for `true`. It answers `false` when the binding is absent, when
  the flag does not exist (the binding's own default), when the call throws or rejects, and when it
  has not answered in `FLAG_TIMEOUT_MS`, 500 ms, a grade A constant beside it: an evaluation is one
  call inside Cloudflare's network, and a hung one must cost a reader a hidden button, not a held
  sign-in page. The timer is cleared on any answer, and a rejection that comes after the limit is
  handled and ignored, as is a late `true`. It never throws, so no request fails for a flag. A
  failure is logged by the error's name, or by the key alone for a timeout, never the message and
  never the context, which an error might echo. `tests/test_hosted_config.py` holds
  that no other module names the binding.
* **The context is `{ preview, tenantId }` and nothing else.** `preview` is whether the browser
  holds `__Host-claude_preview` (ADR-0105's cookie, which keeps its name and its 30 days and is now
  the preview bit of every flag's context); `tenantId` is the session's tenant, present only when
  the request is signed in. Never an email, an address, a subject or an IP. An email in a rule would
  be a store of reader data in Cloudflare's dashboard, outside a tenant's deletion and outside the
  registry's backup and its restore, so the Worker cannot send one and a rule cannot match one.
* **Boolean flags, exact-match rules, no percentage rollout.** A flag is on or off. Its rules match
  `preview` or a tenant id exactly, or take everyone. A percentage rollout needs a stable key per
  reader, which could only be an identifier of the reader, and which makes two requests of one
  reader disagree.
* **Fail closed.** Absent, missing, thrown, rejected and not-`true` all answer off. A deploy with no
  Flagship app renders no `[[flagship]]` binding and succeeds, and every flag is off. The binding
  is declared with the app's id as an owner value, `CYRIS_HOSTED_FLAGSHIP_APP_ID`: a line of
  `.env.hosted` for `scripts/hosted.sh` and a secret of the production environment of the release
  workflow, rendered by `scripts/render-hosted-config.sh` into `wrangler.hosted.deploy.toml`
  (ADR-0087). The app and its flags are created by hand in the dashboard; the deploy provisions
  nothing.
* **The first flag is `claude-login`**, boolean, default off. It replaces `CYRIS_HOSTED_CLAUDE_PUBLIC`,
  which goes (the var, its constant `HOSTED_CLAUDE_PUBLIC`, its comment in `wrangler.hosted.toml`
  and the docs). The Claude button on `/login` and on the link's page, and the link field on
  Settings, are drawn exactly when the flag is on for that request. `/login?claude=preview` still
  sets the cookie whenever the Claude client is configured, and judges that same response with
  `preview` true. A reader with Claude linked still sees unlink, whatever the flag says, and the
  flag is not asked for them. Claude's routes answer as before: hiding is no access control
  (ADR-0105). The dashboard's rules decide the audience: `preview` true for the testers,
  chosen tenant ids, or everyone once Anthropic approves.
* **Where a tenant id reaches a rule.** The sign-in pages (`/login`, `/login/confirm`, the provider
  callback and the 405 pages) never have a session, and no session or registry lookup is added to
  them: there the context is `preview` alone. A rule on tenant ids therefore affects signed-in pages
  only, which is the Settings link field. A reader a tenant rule targets opens `/login?claude=preview`
  to be drawn the sign-in button, and a rule that is `preview` true or everyone reaches both.
* **Asked only where it could matter.** The flag is evaluated only where a Claude button or field
  could be drawn, and only when the Claude client is configured: the pages above at most once each,
  and `GET /api/account/claude` for a reader with no Claude linked. No other request calls
  Flagship.
* **A flag is removed once its feature is stable for everyone.** When Anthropic approves the app and
  `claude-login` has been on for everyone, the next change deletes the flag, its call and its
  tests, and the cookie with them. A flag that stays is a branch nobody tests.
* **When this becomes self-built.** The Worker keeps its own flags, in the registry (§4), if a flag
  must target by email, because that is the one thing this decision keeps out of Flagship, or if a
  flag must gate a route every sign-in needs, because a flag service that is down or slow would then
  sit in front of every sign-in, and failing closed would hide the way in.

### Consequences

* Good, because the owner changes a feature's audience in a dashboard, by tenant, with no deploy.
* Good, because the flag service holds no reader's data: a tenant id is an opaque random string and
  `preview` a bit.
* Good, because no Flagship app, binding or call is needed for the Worker to run, and a failure
  there costs a hidden button, not a request.
* Bad, because a tenant id rule does not reach the sign-in page, so a targeted reader needs the
  preview address once.
* Bad, because the dashboard's audience is operator state outside the repo and outside the registry's
  backup. Losing the app loses the audience, and the flags are off until it is made again.
* Bad, because it is not verified that a rule made in the dashboard's editor stores `true` as a
  boolean and not as the string `"true"`, which an exact match on a boolean would not match. Flagship's
  CLI reference shows a rule with a boolean value
  (`{"attribute":"beta","operator":"equals","value":true}`), so a boolean is a value a rule can hold.
  The runbook asks the operator to check the `preview` rule on the first deploy
  (`docs/hosted-tenants.md`, *Feature flags*), and a rule that never matches reads as off.
* Neutral, because `CYRIS_HOSTED_CLAUDE_PUBLIC` is retired: the deploy that ships this must find
  the app and `claude-login` made first, or testers lose the button until it is.

### Confirmation

`workers/app/test/hosted_flags.test.js` holds the function over a fake binding: the arguments, the
ways it answers off (no binding, a throw, a rejection, a flag that never settles, a rejection or an
answer after the limit), the timer cleared on an answer, and what it logs. `workers/app/test/hosted_claude_login.test.js` holds the
context on each page and on Settings (a tenant id on signed-in requests only, never an address, a
subject or an IP), the calls made and not made, `/login?claude=preview` judged with `preview`,
and each failure leaving the pages whole. `tests/test_hosted_config.py` and
`tests/test_hosted_script.py` hold the binding rendered with the app id and absent without it, and
the app id as an owner value in `scripts/hosted.sh` and the release workflow.
