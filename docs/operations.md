# Operating a Cloudflare deployment

For a deployment that is already running. Installing it is
[install-cloudflare.md](install-cloudflare.md); the Worker itself is described in
[workers/app/README.md](../workers/app/README.md).

## Two ways to ship a new image

**`wrangler deploy` from a checkout.** The same command as the first install, from the
repo root:

```sh
bunx wrangler deploy --env-file /dev/null
```

It rebuilds the image locally and rolls the container. A deploy leaves an instance started in
the last fifteen minutes running (`rollout_active_grace_period`), so it does not stop a digest run.

**The GitHub Actions release path.** A person starts the release, and
merging to `main` deploys nothing
([ADR-0094](decisions/0094-a-release-is-dispatched-by-hand.md)). To put `main`'s head live:

```
gh workflow run "Release container image" --ref main
```

The run takes three choices
([ADR-0095](decisions/0095-one-release-workflow-picks-what-a-commit-reaches.md)): `deploy`
(`cyris-app`, on by default), `hosted` (`cyris-hosted`) and `publish` (the git tag and GitHub
Release of the version in `pyproject.toml`; no image, [ADR-0120](decisions/0120-a-release-publishes-no-public-image.md)). Pass each as
`-f hosted=true`. A deploy waits until the owner approves it in the `production` environment.

The deploy lands whatever the hour, a publish hour included. Two workflows do it:

- `.github/workflows/release-image.yml` ("Release container image") runs
  `scripts/check.sh`, builds a `linux/amd64` image with the commit baked in
  (`GIT_SHA`), pushes it to the account's Cloudflare registry as `:<sha>` and
  `:release`, and records the image digest in a git tag `image/<short-sha>`. It
  skips the build and push for a commit it has already published, because the image
  is not reproducible. If the registry still answers the previous `:release` after a
  minute, the run ends with a warning and records the digest anyway; nothing deploys
  from `:release`. It runs only when started by hand (`workflow_dispatch`). When the release succeeds and the `current` job finds its commit still
  the head, the `deploy` job runs `deploy.yml` on the same commit. A run
  gets that job unless its `deploy` box is unticked, which publishes the image without
  deploying it. A red check stops the release, so the deploy never runs.
- `.github/workflows/deploy.yml` ("Deploy the container Worker") deploys an image that
  is already in the registry. The release calls it, and it can also be started by hand.
  With its `image_tag` input left empty, it deploys the digest recorded in that
  commit's `image/<short-sha>` tag, and fails if that commit has not been released. A
  `sha256:…` digest pins one exact image instead. It refuses a tag name such as
  `release`.

Releases run one at a time, and each run's deploy finishes before the next release
starts. Only one release waits at a time: any release that queues behind it replaces
it, even one with `deploy` unticked or on another branch. A replaced release never runs, so
it never deploys. To recover, start "Release container image" by hand on `main` with `deploy` ticked; it
releases and deploys `main`'s head.

GitHub's docs say the queue runs first-in-first-out by when each run started waiting,
"Since the actual start time of a job or run may vary, ordering is not guaranteed." That
no longer decides what reaches production. A release checks that its commit is still the head of
the ref (branch or tag) it ran for before it asks for approval, and each deploying job, `deploy`
and `hosted`, checks again as its first step once approved (`scripts/release-head.sh`,
[ADR-0119](decisions/0119-the-hosted-worker-deploys-only-from-the-release-workflow.md)): an
approval given after `main` moved, even by a docs-only commit, deploys nothing. If the ref has moved on, the run
skips its deploy with a notice naming both commits and stays green; the newer commit
deploys from its own release, and if that release fails, neither deploys and production
keeps what it had. Re-running an old release run skips its deploy the same way, because
a re-run keeps the commit it first ran on. "Deploy the container Worker" started by hand is never
held to the head: whoever starts it chose what to deploy.

To retry a deploy that failed, re-run all jobs of the newest release run, or start
"Deploy the container Worker" by hand. Re-running only the failed `deploy` job skips it,
with no notice: the head check counts only from the attempt that made it.

A deploy started by hand waits for a deploy in progress. Only one deploy waits at a
time, and the release's deploy shares that queue: a deploy started by hand queued behind
a release's waiting deploy cancels it, and the other way round. That the release's
deploy joins this queue is unverified until a real run shows it (ADR-0024). If a release's deploy is
cancelled this way, production gets what the deploy started by hand deploys; to bring
`main`'s head back, start the release on `main` again.

On a fork they need, under Settings → Secrets and variables → Actions (or in the `release` and
`production` environments the jobs name, which GitHub creates on first use. An environment's
secret reaches only the jobs that name it: `release` needs `CLOUDFLARE_ACCOUNT_ID` and
`CLOUDFLARE_CONTAINERS_TOKEN`, and `production` needs those, `CYRIS_DEPLOYMENT_URL` and the two
Access secrets, and for the `hosted` job `CLOUDFLARE_HOSTED_TOKEN`, the hosted check's two
Access secrets and the hosted Worker's values below). Every one is a secret, the account id and the URL included: on a public
repository anyone can read a run's log, and GitHub masks secrets there but prints variables
([ADR-0087](decisions/0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)):

| Kind | Name | Value |
|---|---|---|
| Secret | `CLOUDFLARE_ACCOUNT_ID` | Your account id |
| Secret | `CLOUDFLARE_CONTAINERS_TOKEN` | An API token with Workers Scripts → Edit plus the Containers edit permission |
| Secret | `CYRIS_DEPLOYMENT_URL` | The app Worker's `workers.dev` URL, for the deploy's check that production serves the new image |
| Secret | `CLOUDFLARE_HOSTED_TOKEN` | The API token the `hosted` job deploys `cyris-hosted` with |
| Secret | `CYRIS_ACCESS_CLIENT_ID` | The Client ID of an Access service token; the deploy's `verify` step sends it as `CF-Access-Client-Id` |
| Secret | `CYRIS_ACCESS_CLIENT_SECRET` | The Client Secret of the same service token, sent as `CF-Access-Client-Secret` |
| Secret | `CYRIS_HOSTED_ACCESS_CLIENT_ID` | The Client ID of a service token the hosted operator host's Access application admits and `CYRIS_HOSTED_OPERATORS` lists; the `hosted` job's `verify` step sends it to `/hosted/build` |
| Secret | `CYRIS_HOSTED_ACCESS_CLIENT_SECRET` | The Client Secret of the same service token |
| Secret | `CYRIS_STORE_HOSTED_OPERATOR_HOST` | The hosted Worker's operator host: its route, and the var the deploy passes with `--var` |
| Secret | `CYRIS_HOSTED_BACKUP_BUCKET` | The R2 bucket the hosted Worker's `BACKUP` binding writes the daily backup to |
| Secret | `CYRIS_HOSTED_READING_BUCKET` | The R2 bucket the hosted Worker's `READING` binding writes the daily copy of readings to |
| Secret | `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT` | Optional: the one tenant whose readers are mailed each issue; unset, none is |
| Secret | `CYRIS_HOSTED_FLAGSHIP_APP_ID` | Optional: the id of the Cloudflare Flagship app the hosted Worker's feature flags are read from, rendered into its `FLAGS` binding; unset, the deploy has no binding and every flag is off ([ADR-0109](decisions/0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)) |

`CLOUDFLARE_CONTAINERS_TOKEN` is for CI only and never enters the container. After `wrangler deploy`, the deploy workflow waits six minutes, reads `/api/build` at `CYRIS_DEPLOYMENT_URL` with the service token and fails unless `/api/build` names the commit baked into the deployed image; it asks once more after another six minutes before giving up.

The `hosted` job's `verify` step (`scripts/verify-hosted-deploy.sh`) asks the hosted Worker the
same way: the operator host's `/hosted/build` must name the commit, with the registry reached and at
least one tenant, and the reader host's `/login` must answer 200. It asks six times, 15 seconds
apart, and nothing is rolled back when it fails. When it is red, read the indented lines under
`production does not answer as the deployed commit`, each naming one check that failed, and the
last `attempt` line above them, which gives `/hosted/build`'s HTTP status:

- Another commit: a deploy started after this one may have won; check
  `cf workers deployments list --script-name cyris-hosted` from `workers/`, then release `main`'s head again.
- 302, 401 or 403: the check's service token, not the deploy. Fix
  `CYRIS_HOSTED_ACCESS_CLIENT_ID`/`SECRET` or add the Client ID to `CYRIS_HOSTED_OPERATORS`
  (docs/hosted-tenants.md, step 3). A 403 can also be the Worker's own refusal: check its
  `CYRIS_ACCESS_TEAM_DOMAIN` and `CYRIS_ACCESS_AUD`, as the step's message says. Then release `main`'s head again with
  `-f hosted=true -f deploy=false`. Re-running only the failed `hosted` job skips it, as it does
  `deploy`.
- No tenant or the registry not reached: the deploy is live; look at the Worker's logs before
  readers do. The owner decides whether to go back: `wrangler rollback` puts `cyris-hosted`'s
  previous version back, its code and configuration but not its container image (*Going back*).
- The sign-in page not 200: the reader host's route or the Worker's start failed; same as above.

Both paths push to the same registry repository, named by `[[containers]] name` in
`wrangler.toml`, so whichever deployed last is what runs.

### The trial deployment, after production

A release deploys production straight away, so it reaches the
trial deployment ([trial-deployment.md](trial-deployment.md)) after production, not
before it. This project's trial is `trial1`.

1. Merge to `main` and start "Release container image". Its deploy job deploys production.
2. From the checkout that provisioned the trial, with that commit checked out, run
   `scripts/deploy_trial.py`. It deploys the image the release recorded, and fails
   unless the trial reports that commit and `cyris doctor`, run locally on the trial's
   `.env.trial-<slug>` against its D1, reports no error. To check onboarding from its first step,
   clear the trial with `scripts/reset_trial.py` first. To check it from real content,
   restore a seed of production's with `scripts/seed_trial.py` first. Each script
   describes itself under `--help`.
3. Check the release on the trial. If it is wrong, take production back as *Going back*
   describes.

The rss, vote and newsletter Workers deploy outside any workflow. `deploy_trial.py` deploys the
trial's copies when their code changed, and production's copies then need the same
deploy by hand.

### Deploying the `staging` Preview

`wrangler preview` builds the Dockerfile that `[[previews.containers]]` names on the machine that
runs it, and passes that entry's `image_vars` as build arguments, so the commit `/api/build`
reports has to be one of them. Render `wrangler.preview-staging.toml` at the repo root
(gitignored): a copy of `wrangler.toml` whose `[[previews.containers]]` gains
`image_vars = { GIT_SHA = "<HEAD>" }`. Then run:

```sh
wrangler preview --config wrangler.preview-staging.toml --name staging --env-file /dev/null
```

A plain `wrangler preview` from the tracked file deploys too, but its image answers
`{"git_sha": ""}`. The render is done by hand for now. `tests/test_preview_config.py` keeps
`image_vars` out of the tracked file and holds the rendered name ignored. The Preview's own
settings are `docs/architecture.md` §5, *Where a Preview's settings live*.

## Which image is running

```sh
CYRIS_ACCESS_CLIENT_ID=<client id> CYRIS_ACCESS_CLIENT_SECRET=<client secret> uv run cyris doctor --deployment https://cyris-app.<subdomain>.workers.dev
```

It sends the service token to Access, asks the deployment which commit its image was built from, and compares
that with the checkout you run it in. It also prints a `last run` line: the commit,
time and status of the last production run, read from D1 `digest_runs`. It needs the
`.env` described in
[Running the CLI against the deployment](install-cloudflare.md#running-the-cli-against-the-deployment).

- An image built by `wrangler deploy` has no commit baked in, so the check fails with
  "runs an image that cannot name its commit". Only the release workflow bakes one.
- The answer comes from whichever instance replied. A warm instance keeps reporting
  the image it started from until it sleeps after five idle minutes, and each request
  renews that timer, so asking again and again keeps the old answer alive.

## What a setting is set to, and why

```sh
uv run cyris config show
```

It prints every setting in its grade (`docs/architecture.md` §5) as three columns: the key, the
value a run would use, and where that value came from. The source is one of `code`, `default
(provider_defaults.json)`, `cyris.toml`, `D1 settings`, `.env` or `environment`; a grade-D key
its home does not hold shows `missing`. Secrets show only `set` or `unset`, and the Discord webhook
shows with its token masked, so the output can be pasted into a support chat as it is.

Run it with the `.env` that points at the deployment's D1, as for `cyris doctor`. Like every
command that opens D1, it creates the tables first if they are missing, so its token needs D1
edit. A local run
cannot see the container's own environment, so `CYRIS_GIT_SHA` and the Worker secrets show what
this machine has, not what production has.

## Running the LLM through AI Gateway

`provider = "ai_gateway"` sends every LLM call to Cloudflare, which forwards it with a provider key
stored in the gateway and logs each request and response body. A key carried in the request would
bypass the stored one, so cyris sends none and the key has to be stored there first:

1. In the Cloudflare dashboard, go to **AI** > **AI Gateway** and open the gateway named `default`.
   A request that names no gateway goes to that one.
2. Under **Provider Keys**, select **Add API Key**, choose **Google AI Studio**, paste the Gemini key,
   and keep the alias `default`.
3. Create an API token with **Account** > **AI Gateway** > **Run** and set it as
   `CLOUDFLARE_AIG_TOKEN`, next to `CLOUDFLARE_ACCOUNT_ID`. A Workers AI token is refused with 401,
   so there is no fallback.
4. On `/settings`, choose `ai_gateway` with a `google/` model. The save makes one real call, and a
   refusal names the side that refused: the gateway (a missing key or token) or the model (a name the
   catalog lacks, or one it has retired).

The gateway's log has a cost per call. It shows spend and cyris caps none of it.

## Going back

`wrangler rollback` restores the Worker's code and configuration but not the container
image; the image belongs to a separate container application that only
`wrangler deploy` updates. To put an earlier image back:

**On the release path**, deploy it by digest. The image cannot be rebuilt identically,
because the base image is a moving tag and the apt packages are unpinned, which is why
the release workflow refuses to republish a commit.

```sh
git fetch --tags
git tag -l --format='%(contents)' image/<short-sha>    # … digest=sha256:…
gh workflow run "Deploy the container Worker" -f image_tag=sha256:<digest>
```

The workflow's `verify` step confirms the rollout; `cyris doctor --deployment` answers the same question by hand, allowing for the warm-instance lag above.

A pin lasts until the next release, which deploys its own commit over it. A release started
before the fault is fixed on `main` puts the fault back.

**On the `wrangler deploy` path**, there is no recorded digest: check out the older
commit and `bunx wrangler deploy --env-file /dev/null` again. That builds a new image
from the old source, not the image that ran before.

**After `wrangler rollback` past the commit that added `CYRIS_BEHIND_APP_WORKER`**, the old
Worker starts the new image without that variable, so the next `ui` instance to start keeps its
request check on and answers `403` naming the public hostname on every container path
(`docs/architecture.md` §6). A warm instance keeps working until it sleeps. Roll forward, or
bring the image back as above.

The measurement behind this is in
[docs/spec/revert-carries-the-image.md](spec/revert-carries-the-image.md). `--containers-rollout`
exists on `wrangler deploy` and on no other command.

## Cutting over from a local install

A local install and the Cloudflare deployment run the same pipeline. Once both point at
the same D1 and the same Pages project, **two schedulers publishing one archive is the
failure mode**: each publish is a full snapshot of the site, and the two would race.

1. Stop the local scheduler first: stop `cyris triage-ui`, or `docker compose down` in
   the local checkout.
2. Verify the cloud side: `POST /run?period=morning` (or `evening`) as in
   [step 7 of the install](install-cloudflare.md#7-run-the-first-digest-now), then read
   the `run_summary` line in Workers Logs and open the issue in the archive.
3. From then on, run `cyris` locally only for commands that do not publish:
   `doctor`, `articles`, `sources`, `settings push`.

## Blind labels on the filter's candidates

Every vote lands on an article a reader already saw, so nothing measures what the filter
throws away. A blind-label round does: it draws filter candidates, kept and rejected,
news and not, shows them on `/labels` without the pipeline's verdict, and scores the
filter and the embedding preference against the answers. The draws and their answers are
D1 `blind_labels` (described in `src/cyris/adapters/store/schema.sql`). Every draw is kept
for good, with each article's title, source and content frozen at the draw, as a fixed
evaluation set (ADR-0092): nothing here deletes a draw, and `/labels` shows only the latest.

1. If the deployment's image predates `/labels`, ship one first, as in
   [Two ways to ship a new image](#two-ways-to-ship-a-new-image).
2. From a checkout whose `.env` points at the deployment's D1, as for `cyris doctor`, draw
   the sample:

   ```sh
   uv run cyris labels draw --since 2026-09-18T10:00Z --seed 1
   ```

   `--since` is the first run whose filter you trust. The draw takes about
   100 items, an equal share from each of four strata, and at least 30 the pipeline
   rejected, and prints how many of each it took. It never takes an item an earlier draw took,
   answered or skipped. A new draw is refused while the latest still has open items; `--replace`
   draws anyway, leaves those items unanswered, and deletes nothing. Once the latest is
   finished, `cyris labels draw` adds the next draw with no flag.
3. On a phone, open `https://cyris-app.<subdomain>.workers.dev/labels` and sign in
   through Cloudflare Access; the page sits behind the same Access application as `/settings`,
   on a custom domain too. Swipe right or press Up for an article you want more of, left or Down for
   one you do not, and Skip one you cannot judge. A tap on the card opens the article.
   Up and down are written at once, exactly as a digest vote: the article's state changes
   and it seeds vote similarity from the next run. A skip changes nothing on the article.
4. Once the page says every item is answered, from the same checkout:

   ```sh
   uv run cyris labels report
   ```

   It reports every draw, then the pool of them. For each draw it prints the filter's
   precision and recall against the labels, by news class and overall, each stratum weighted
   by its share of the pool, and then, each with a 95% bootstrap interval: the filter's
   precision and recall; the AUC of the embedding preference (nearest upvote minus nearest
   downvote cosine, titles only), weighted by stratum share; the preference's precision and
   recall when it keeps as many labeled items as the filter kept in that draw; and the
   preference's difference from the filter in each, resampled in pairs. The pooled section is
   the equal-weight mean of the draws' values, its interval from resampling within each draw.
   A draw's seeds are the human votes stamped before it was drawn, outside every item of every
   draw, so no label scores itself. It embeds each draw's seeds and labeled titles with the
   configured embedder and prints that spend; it writes nothing. `--draw DRAWN_AT` reports one
   draw. A report run before the last item reports on the items answered so far. A labeled item
   whose article was gone before its text was frozen (only a draw made before ADR-0092) is
   left out, and the report says how many per draw.

## Pruning old issues

Pruning removes named issues from the published archive. Back up the deployment's D1
database first: the rows the prune deletes cannot be restored from cyris.

1. From a checkout whose `.env` points at the deployment's D1, as for `cyris doctor`, dry-run
   the prune with the issues to remove:

   ```sh
   uv run python scripts/prune_archive.py 2026-10-01-morning 2026-10-01-evening
   ```

   It prints, for each issue, how many digest rows, digest input rows and manifest pages it
   holds, and writes nothing. Read the counts before going on.
2. Re-run the same command with `--yes` to delete. It deletes each named issue's `digests`
   and `digest_inputs` rows, then redeploys the site without that issue's digest and raw
   page. No other D1 table changes.

Run it away from the two digest hours on `/settings` (General → digest schedule, in its time
zone; 00:00 and 12:00 UTC on a deployment set to 08:00 and 20:00 Asia/Taipei). A scheduled
run, like any publishing run, deploys from the manifest it read when it started, and nothing
locks the two against each other: a run that read the manifest before the prune saved its own
deploys the pruned issues back, and its save puts their pages back in the manifest. Their
`digests` rows stay deleted, so the next run does not republish them again. If the site shows
a pruned issue again, re-run the same command with `--yes`: it finds the pages in the
manifest and redeploys without them.

Both the dry run and `--yes` read the live site first. The script refuses, before it deletes
anything, when the live archive lists a page the manifest lacks that you did not name, or when
the live archive cannot be read. The message names the pages and says to check
`[store] database_id`.

A failure after the delete leaves the rows deleted, and the site may still show the pruned
issues or may already have dropped them. That covers a deploy error and a refusal by the deploy
guard because the live archive changed between the check and the deploy. Re-run the same
command to finish. A re-run that finds nothing stored still reads the live archive: while it
lists a named page, the re-run refuses. The last deploy may not be live yet, so wait and
re-run. When the live archive lists none of the named pages, it prints `Nothing to prune.`

## Walking onboarding against a URL

`scripts/e2e_onboarding.py` drives headless Chromium through `/onboarding` on a deployment whose
`sources` table is empty, starts the first issue, waits for it to end and reads the store. It needs
Chromium and Node 22+.

```sh
uv run python scripts/e2e_onboarding.py --url https://cyris-app.<subdomain>.workers.dev \
  --feed https://example.com/feed.xml --d1 <database id>
```

Point it only at a deployment you can leave changed. The walk does what a reader does: it stores
settings, the feeds, one vote and a real issue, which publishes and notifies as any run does, and a
provider whose key is present is called. When the language it saves is not the one the page is
worded in, the page opens the sources step in a reload, in the saved language, and the walk
carries on in the new document; a reload under any other step fails the walk.

- **The store** is `--d1 <database id>`, with `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` set,
  or `--sqlite <path>`, and it must be the store of the deployment at `--url`. It refuses to start
  while the store's `sources` holds a row, or while the site's own `/api/onboarding/feeds` says it
  has sources, and names which. Before the browser opens it reads the store's settings and the
  site's own `/api/settings`, and picks a language, timezone and publish hours that neither holds:
  `en`, `UTC`, 08:00 and 20:00 first, else the next one along. With none left it refuses, naming
  the setting. So the basics step always saves a language and timezone, on a trial cleared by `reset_trial.py` too, where
  the shipped defaults are stored. Until the store holds exactly that language and timezone, that
  save is the one write the site receives. The walk fails at any other non-GET request to the
  `--url` origin, which it never sends, naming its method and URL; at a redirect in answer to the
  save, naming the status and where it pointed; and at a store that does not hold them, naming
  `--url`, the store flag, the setting and what the store holds instead, or naming the store flag
  alone when the store cannot be read. So a pair naming two installs leaves the site with that one
  save. A walk that passes leaves what it picked stored. To clear a trial first, see
  [The trial deployment](#the-trial-deployment-after-production).
- **The feed** must be reachable from the deployment at a public address: the wizard's own check
  refuses a private or local one. Its newest articles must fall inside the digest window, or the
  run ends `no_articles` and the walk fails. Repeat `--feed` to add several.
- **Behind Access**, set `CYRIS_ACCESS_CLIENT_ID` and `CYRIS_ACCESS_CLIENT_SECRET`. Both headers go
  only on requests to the `--url` origin, the browser's and the script's own reads of the site, so no
  third party receives them, not even through a redirect off the deployment, such as to the Access
  login when the token is refused.
- **`--break feed-check`** answers the feed check with an error in the browser, to see the walk fail.
- **`--skip-feed-checker`** is not for a run against a URL. A run against a URL with a public feed
  does not use it, and exercises the real check. It exists for `scripts/e2e_onboarding_local.py
  pass`, whose loopback feed the real check refuses by design: the browser answers the check with
  the feed's own title and address, so `FeedChecker` never runs. It has one answer per `--feed`,
  and a check past them fails the walk. The script refuses the flag unless the URL and every feed
  are on loopback.
- **`--first-issue-timeout <seconds>`** is how long it waits for the run, 1200 by default: past the
  page's own 15 minutes.

It exits 0 only when the store has a `sources` row and the first issue's `digest_runs` row has
`status=ok`, and prints that row. That row is the first of the issue's period whose run started
at or after the time the page's `POST /run` answered with, so a catch-up or scheduled run started
earlier in the walk does not count. One of the same period that starts after the page's and ends
first would, so keep the walk off a publish hour on a deployment whose schedule is on. A refusal to start exits 2. Any other failure exits 1 and prints
the step or receipt, and the last browser console errors.

## Routine

- **Revoking a reader's session** is done in the Zero Trust dashboard. The reader meets the
  Access sign-in again on the next protected page.
- **Rotating the service token** that `cyris doctor --deployment`, the deploy's `verify` step and
  the trial wizard use: in the Zero Trust dashboard, create a new service token under Access →
  Service Auth, put its Client ID and Client Secret in `CYRIS_ACCESS_CLIENT_ID` and
  `CYRIS_ACCESS_CLIENT_SECRET` (your local `.env` and the GitHub Actions secrets of the same
  names), then delete the old token there. A token also expires on the duration it was created
  with, so rotate before that date.
- **Changing a secret the container reads** reaches it only when an instance starts: the app
  Worker hands secrets over at start, and drops an empty one. A warm `ui` instance keeps the old
  environment until it sleeps, so stay off `/settings` until `bunx wrangler containers instances
  <application id> --env-file /dev/null` shows `ui` inactive (about 11 minutes after a secret
  change on 2026-10-16). `wrangler secret put` with no terminal stores an empty value and still
  reports success, so pipe the value in: `printf '%s' "$value" | bunx wrangler secret put <NAME>
  --env-file /dev/null`.
- **Logs** are in Workers Logs for 7 days; the container's own lines are under Containers →
  the application → Logs ([step 8 of the install](install-cloudflare.md#8-read-the-runs-log)).
  The permanent record of runs and spend is D1: `digest_runs` and `usage_log`.
- **A container application whose log switch was set before wrangler 4.151** keeps it in the
  legacy `configuration.observability` field, and its container lines reach no log (seen on
  2026-10-21 on production and trial1). Newer wrangler keeps writing a field it finds enabled,
  so upgrading alone moves nothing: deploy once with `[observability] enabled = false`, then
  once with it back on. `bunx wrangler containers info <application id> --env-file /dev/null`
  shows the switch at the top level when it is done.
- **Failure alerts** go to every configured channel, Discord and email, after the run is recorded, when a run raises inside `run_digest` or fetches nothing while a source failed. The alert carries the error or the failed sources, and the time the run started. A scheduled run that stops before `run_digest`, on incomplete settings or a failed build of its dependencies, sends `Digest run could not start` with the error, on a digest hour only, because every hourly tick hits the same failure. Settings that cannot name the schedule or a channel send nothing, and neither does a D1 the container cannot read or a container that never starts. A dry run, a run started by hand, and a SIGTERM-cancelled run send no alert either. A run that never reached `run_digest` leaves no `digest_runs` row, so read Workers Logs for those.
- **A missed issue** — a digest hour whose run never finished, most often because Cloudflare
  replaced the `run` container's Durable Object mid-run and the container was killed (3 of 14
  production issues in the week to 2026-10-22) — is retried by the next ticks for 3 hours
  after the digest hour began (`CATCH_UP_HOURS` in `workers/app/src/schedule.js`). A tick
  retries while `digest_runs` has no `ok`, non-dry row of that period since the hour began, so
  an `error` row is retried too, and Workers Logs shows `catching up a digest hour with no ok
  run` with the period and the issue's date. The issue costs that hour's delay, not the issue.
  When the killed run had already saved its issue, the catch-up finishes that issue instead of
  making it again: it marks the issue's articles accepted, publishes it, notifies, and records
  `ok`, with no LLM call. Its log says `Finishing the <date> <period> issue a cut run saved`, and
  its `run_summary` has `finished_saved_issue: true`. A reader the killed run had already notified
  gets the message twice ([ADR-0089](decisions/0089-a-catch-up-finishes-an-issue-a-cut-run-saved.md)).
  After those 3 hours nothing retries it: start it by hand with `POST /run?period=<period>&date=<YYYY-MM-DD>`
  as in [step 7 of the install](install-cloudflare.md#7-run-the-first-digest-now), the date
  being the missed issue's, which the Worker takes when it is today or yesterday.
- **One failing feed** sends no alert while other sources still deliver. `cyris doctor` warns
  about each RSS feed that has failed three polls in a row or stored no article in 30 days,
  from `feed_health` and `stored_articles` (D1's, or a local install's file, which `cyris ingest` writes), and `/settings` shows the same reason under
  that source's name.
