# Running a trial deployment

A trial is one tester's own cyris on a Cloudflare account you hold: its own app Worker,
container application, D1 database, two KV namespaces, Pages project, vote Worker, rss
Worker and newsletter Worker, behind Cloudflare Access at `<slug>.<domain>`, with the archive private. On an account of
its own, it is also the manual, non-button half of the deploy button's clean-account run
(ADR-0012).

`scripts/trial-wizard.sh` provisions one, stage by stage. This page says why the stages
are shaped the way they are; the commands themselves live only in the script.

## Running it

From the checkout that deploys production:

```sh
bash scripts/trial-wizard.sh <slug>
```

The slug is a short code, 2 to 20 lowercase letters or digits starting with a letter. It
becomes part of every resource name and of the tester's login address, so it is not a
person's name; `trial1`, `trial2` work. The wizard prints each command that creates or
deploys something and runs it only after you answer `y`. Read-only commands run directly.

Run it again with the same slug to continue after a stop: the stages already done are
skipped, and `<slug> --from N` redoes stage N and every one after it. `<slug> receipts`
runs only the closing checks; use it after the next scheduled publish hour to see the first scheduled
run, and once a week to read what the trial spent.

## Which account

Either works; the first trial (2026-10-06) runs on production's.

- **An account of its own** keeps everything apart, at the price of a second Workers
  Paid plan, since a container needs one.
- **Production's account** needs no second plan. Check three things before you start:
  - No Zero Trust Access policy covers `<slug>.<domain>`, a wildcard such as
    `*.<domain>` included. Stage 11 has you create the trial's own Access application.
  - No resource name the wizard prints in stage 3 equals a production name.
    `scripts/provision_trial.py` derives them so, and this is the receipt.
  - The trial token carries only the permissions listed below. Cloudflare grants them
    account-wide, so on this account a leaked trial token reaches production's D1 and
    Pages project too.

## Why it is shaped this way

- **Every wrangler deploy names a `wrangler.trial-<slug>.toml`.** The trial runs from the
  same checkout as production, so one `wrangler deploy` without the trial's own config
  redeploys production's Worker. `scripts/provision_trial.py` renders the four trial
  configs, gitignored, and guarantees no trial name equals a production one.
- **Every wrangler call carries `--env-file /dev/null`.** Without it wrangler reads this
  checkout's `.env` and may send production's stale token instead of your login (see
  [the wrangler rule](install-cloudflare.md#run-wrangler-from-the-repo-root-always-with---env-file-devnull)).
  The wizard also unsets a `CLOUDFLARE_API_TOKEN` your shell exported, since that beats
  both. `tests/test_trial_wizard_guard.py` refuses a wizard that drops either flag.
- **Nothing is generated twice.** The slug, the Pages suffix, the image digest and each
  id and token are saved the first time and reused on every later run. A new suffix would
  name a Pages project that was never created; a new digest would deploy a different
  image from the first deploy's. Only `scripts/deploy_trial.py` moves the saved digest,
  to the release it deployed (see [After each release](#after-each-release)).
- **The first image is production's.** The wizard takes the newest `image/*` tag the
  release workflow writes (see [operations.md](operations.md)) and asks you to confirm
  it is the one production runs, so the trial tests the code the tester will keep
  getting. After that, a push to `main` deploys production first, and a trial staged on
  gets each release after it.
- **The trial has its own API token**, with the permissions of
  [install step 3](install-cloudflare.md#3-create-an-api-token) and no more, so it can be
  revoked alone. Only on an account of its own does a leak reach nothing but the trial.
  The wizard asks the API what the token may do before saving it: the first trial's
  token lacked Cloudflare Pages → Edit, and its first run got as far as publishing before
  that showed.
- **The secrets file holds what
  [install step 4](install-cloudflare.md#4-write-the-secrets-file) lists, with two
  exceptions.** `GEMINI_API_KEY` is the only LLM key a trial gets. `CYRIS_PRIVATE_ARCHIVE`
  and `CYRIS_APP_WORKER_NAME` stay out of it, because the rendered config sets them and a
  secret of the same name would shadow the value.
- **The vote Worker's token is its own value**, never the one the rss Worker gets.
- **A trial shares nothing with production.** Its rss Worker binds the trial's own D1, the one
  its app uses, and its newsletter Worker the trial's own `NEWSLETTERS` KV namespace.
- **The wizard state's `TRIAL_NEWSLETTER_KV_ID` alone says whether a trial has a newsletter
  Worker**, in `provision_trial.py`, `deploy_trial.py` and `reset_trial.py` alike. A rendered
  config on disk with no id is a state to report, never to act on, and a config whose KV id
  differs from the state's stops `reset_trial.py` before any KV delete.
- **`deploy_trial.py` runs `cyris doctor` on the trial's D1 once the deploy answers**, because a
  D1 missing a required key serves the new commit while every run exits at once. Doctor applies
  the schema to the database its `.env` names, so the script first checks that this is the
  state's `TRIAL_D1_ID`, and stops before any deploy when it is not.
- **The first boot runs from a scratch directory with an empty environment**, so this
  checkout's production `.env` is never read; see
  [running the CLI](install-cloudflare.md#running-the-cli-against-the-deployment) for why
  the files are named the way they are. Its first line names the database it wrote to,
  and the wizard stops unless that is the trial's.
- **The wizard gives the trial no source and starts no digest.** The tester picks their
  feeds in `/onboarding`, whose last step builds the first issue
  ([ADR-0020](decisions/0020-new-deployments-start-from-onboarding.md)): a trial seeded with
  someone else's feeds starts on articles the tester does not read. The first boot pushes
  the settings alone, so the trial waits for onboarding until the tester signs in.
- **A newsletter source is added on `/settings`**, since `/onboarding` picks feeds only. It
  needs `email_match`, the sender to match, not the trial's address.
  [docs/sources.md](sources.md) and the newsletter Worker's README
  (`workers/newsletter/README.md`) say how a source is matched.
- **The rss Worker and the newsletter Worker come after the first boot**, and the app is
  pointed at them only after each answers `401` without the bearer and the rss Worker's
  first poll answers with a feed count, `0` until the tester's onboarding. The two Workers
  share the rss Worker's token. See
  [Optional Workers](install-cloudflare.md#optional-workers) for why the order matters and
  why the app and the Workers share one token.
- **Access is the trial's only sign-in.** Stage 11 creates the application, its two
  policies and the service token, and the Worker checks Access's JWT. The reason is in
  [ADR-0015](decisions/0015-cloudflare-access-is-the-only-sign-in-and-the-worker-checks-its-jwt.md).
- **A new custom domain can take minutes to answer**; the install guide's
  [notes on it](install-cloudflare.md#6-log-in-and-fill-settings) apply.

## After each release

A push to `main` deploys production first, and the trial gets the release after it; the
flow is in [operations.md](operations.md#the-trial-deployment-after-production). From the checkout that
provisioned the trial, `scripts/deploy_trial.py` puts the release on it, and
`scripts/reset_trial.py` first clears it back to waiting for onboarding when the release
is to be checked from the wizard's first step. `scripts/seed_trial.py` instead restores
it to a seed copied from production, so a check can run again from the same content.
What each does and refuses is in its `--help`.

Seeds live in `~/cyris-trial-seeds/`, outside the repo: they hold production's real
articles, and the repo is public. An offsite copy goes to a private R2 bucket, never the
public `musingfox-media`. `seed_trial.py save` reads production, so the owner runs it. A
`restore` never writes a trial's `settings` or `pages_*` rows, which name production's
notification targets and Pages project.

A seed does not replace D1 Time Travel, which restores a database to any minute of the
last 30 days: `wrangler d1 time-travel restore <database> --timestamp=<RFC 3339>`
([docs](https://developers.cloudflare.com/d1/reference/time-travel/)).

## Files to keep

The wizard writes these at the repo root, all gitignored:

- `.env.trial-<slug>`, `.env.trial-<slug>-promote`, `.env.trial-<slug>-rss` and
  `.env.trial-<slug>-newsletter` hold the secrets. Cloudflare cannot read them back, so losing one means rotating it.
- `.env.trial-<slug>.access` holds the service token the scripts sign in with (mode 600).
- `.env.trial-<slug>-wizard` holds the inputs, the ids, the image the trial runs and the
  commit its rss and vote Workers were last deployed from.

## What stays by hand

- Creating the Access application for `<slug>.<domain>` in stage 11, with its two
  policies and a service token.
- The tester's own `/onboarding`: sources, votes, notifications and the first issue; then
  `/settings` for anything else.
- The Email Routing rule from `<slug>@<domain>` to the trial's newsletter Worker in stage
  15, enabling Email Routing for the domain first if it is not on yet.
- The tester's Gmail forwarding, which stage 15 walks through:
  [workers/newsletter/README.md](../workers/newsletter/README.md#gmail-forwarding-per-newsletter)
  has the steps. The tester adds `<slug>@<domain>` as a forwarding address. Gmail's
  confirmation lands in the newsletter Worker's queue, and you read it with
  `GET /newsletters` and the bearer before the tester's first issue or the next scheduled
  run, because that run ACKs unmatched mail away. Then the tester adds one filter per newsletter sender.
- The vote round trip: the tester votes, you run `cyris promote-sync` against the trial,
  and the article's `triaged_at` is set in the trial's D1.

A trial started before the newsletter Worker existed re-runs from stage 5, with `--from 5`,
to create its newsletter KV namespace. Without it, stages 8, 9, 14 and 15 skip the
newsletter Worker and print that command, and `deploy_trial.py` and `reset_trial.py` leave it
out too. Its stage 13 pushes the settings alone, and
`cyris settings push` never overwrites a row, so the tester's sources and `/settings` edits
stay as they are. `trial1` was wired by hand before then and is left as it is, with no
migration path.

## Spend controls

- `GEMINI_API_KEY` is the only LLM key in the trial's files, and the key's own budget is
  the hard stop.
- `digest.max_articles_per_digest` is agreed with the tester below the example's 400, and
  so is a limit on the number of sources. The tester can change the cap and the Gemini
  model on `/settings`, so both are an agreement, not a lock.
- Each trial adds a fixed container cost and an hourly rss poll to your bill; see
  [hosting-and-cost.md](hosting-and-cost.md).
