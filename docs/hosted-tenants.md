# Hosted tenants on the trial account

This deploys the hosted Worker `cyris-hosted` (`wrangler.hosted.toml`) to the **trial** account.
It then registers two tenants, `alpha` and `bravo`, in the Worker's registry, seeds and schedules
each, and queues one digest for each.
It checks that each tenant's `digest_runs` and `digests` hold only that tenant's own rows, and
that each tenant's latest page, the one `/` serves its readers, answers 200 and is that
tenant's own issue. Each tenant already holds a newsletter address from the moment it was
registered; it then invites a reader.
Why each tenant has a SQLite Durable Object of its own is
[ADR-0028](decisions/0028-one-sqlite-durable-object-per-hosted-tenant.md), and why its pages are
stored there too is [ADR-0029](decisions/0029-a-hosted-tenants-pages-live-in-its-durable-object.md).
What the hosted Worker is is in `docs/architecture.md` §6, *Hosted mode is a separate Worker*,
and what it refuses is [below](#what-the-worker-refuses). Why the tenant list is a registry Durable Object and not a line of
config is [ADR-0030](decisions/0030-the-operator-registry-is-one-sqlite-durable-object.md).
Why each tenant's RSS is polled hourly by this Worker into a buffer in the tenant's own object,
and what that costs against Cloudflare's limits, is
[ADR-0031](decisions/0031-a-hosted-tenants-rss-is-polled-by-the-hosted-worker.md).
Why each tenant's schedule and run cap live in the registry, and why every run waits in a queue
there, is [ADR-0032](decisions/0032-hosted-runs-wait-in-a-queue-the-registry-holds.md). Why a
tenant makes one digest a day unless you allow it two, and why the seed spreads tenants over the
hours, is [ADR-0042](decisions/0042-a-hosted-tenant-makes-one-digest-a-day-unless-allowed-two.md).
Why a failed run is reported to you, the operator, on a Discord webhook of your own, and why the
reader is never shown its error, is
[ADR-0035](decisions/0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md).
Why each tenant's newsletters arrive at a random address of its own, into its own object, is
[ADR-0034](decisions/0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md).
Step 10 invites a reader, who signs in with a link mailed to them and reads only their own
tenant's digest. Why readers sign in that way and not with Access, and why Access stays in front
of the operator's routes only, is
[ADR-0033](decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md).

`cyris-hosted` is a separate Worker from `cyris-app`. Nothing here deploys or changes
`wrangler.toml`, which a release deploys to production (ADR-0094). The same release workflow is
the one path that deploys `cyris-hosted` too (step 1, ADR-0119).

Every command runs, as pasted, from the root of a checkout of this repository. `scripts/hosted.sh` asks for each value by name:

- `ACCOUNT_ID`: the trial account's Account ID (dashboard > Account home > Account ID). The
  script reads it from the `CLOUDFLARE_ACCOUNT_ID` line of the repository's `.env`, the one line
  and no other key: `.env` holds production's `CLOUDFLARE_API_TOKEN`, which must not reach a
  hosted call, so the file is parsed and never sourced. Without that line, you type it. An
  exported `CLOUDFLARE_ACCOUNT_ID` is ignored. Before `secrets`, `waitlist-secrets` and `delete`, the script
  prints the id and the account name `wrangler whoami` gives for it. It does nothing until you
  type `yes`: a wrong id would put this Worker's secrets on another account, so that stays
  a human's answer however the id was found.
- `CYRIS_ACCESS_TEAM_DOMAIN` and `CYRIS_ACCESS_AUD`: the Access team domain, and the AUD tag of
  the Access application from step 2.
- `CYRIS_HOSTED_OPERATORS`: who the operator routes admit, comma separated. Give the step-2
  service token's Client ID, and your own Access email only if you also sign in with a browser.
  The Worker refuses a valid Access sign-in of anyone else.
- `ANTHROPIC_API_KEY`: the key the Worker's model gateway adds to each tenant run's
  `claude-haiku-5-5` call. No run container is handed it, and a run is not started while it is
  unset, unless the Worker names an AI Gateway, which sends its own stored key (step 3).
  The seed fixes that model for both tenants, and the gateway refuses any other.
- `CLOUDFLARE_EMBEDDING_API_TOKEN`: the Workers AI token of step 0, which `secrets` requires unless
  the Worker already has it. Step 3 names the optional values it also offers.
- `CYRIS_HOSTED_OPERATOR_WEBHOOK`: a Discord webhook URL of your own (Server Settings >
  Integrations > Webhooks, *label unverified*). A tenant's failed run is posted there with the
  tenant's id. The run posts its own failures with the raw error: it raised, it fetched nothing
  while a feed failed, or it stopped before its digest began. The Worker posts a start that
  failed, a container that exited non-zero or was killed before it reported, and a queued run
  whose container never reported its stop. Step 7 lists what is not posted.
- `CF-Access-Client-Id` and `CF-Access-Client-Secret`: a service token the step-2 application
  allows. The seed, run and check steps sign in with it.
- `CYRIS_HOSTED_MAIL_FROM`: the address the readers' sign-in mail is sent from. It must be on the
  domain you onboard to Email Sending in step 0. Use a subdomain that only sends, so its bounce MX
  and DMARC stay apart from the readers' domain: readcyris.com sends from
  `signin@mail.readcyris.com`, and its `privacy@`, `support@` and `security@` addresses
  (`workers/app/src/hosted_legal.json`) are Email Routing rules on the apex.

The secrets are read without echo, a saved one is shown only as its first four characters, and
they reach wrangler and curl on stdin, never on a command line. `.env.hosted`, which is
gitignored and has mode 600, is the script's one state file. The Worker's two hosts are
`CYRIS_STORE_HOSTED_READER_HOST` (`app.readcyris.com`, where readers sign in and read), a var of
`wrangler.hosted.toml`, and `CYRIS_STORE_HOSTED_OPERATOR_HOST` (the operator's routes alone), for
which `wrangler.hosted.toml` holds only the placeholder `operator.example.com`
([ADR-0087](decisions/0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)).
Write the operator host into `.env.hosted` as `CYRIS_STORE_HOSTED_OPERATOR_HOST=<host>`. The
deploy's own values are secrets of the release's `production` environment (step 1). The script calls every
operator route on the operator host it reads there, and refuses a command that needs it when it is
missing. Below, `READER_URL` is `https://` and the reader host, and `OPERATOR_URL` the same for the operator
host. The file may hold the values the script would otherwise ask for again: only the keys
`STATE_KEYS` in `scripts/hosted.sh` lists, read by name and never sourced (the line format is in
that script's header). `secrets` offers to write what you typed into it.
The service token's pair, which `secrets` never asks for, you add by hand, and it is kept in
clear text, so keep the file out of backups and shares.

## What the Worker refuses

These hold whatever a step below does; the code named with each is where it is enforced.

- **Each host serves its own routes, and nothing falls through.** The Worker matches the host
  before the path (`hostRole` in `workers/app/src/hosted_hosts.js`, ADR-0033). The operator host
  serves `/hosted/...` alone; the reader host serves the sign-in, the reader site at its root
  (`/`, `/issues`, `/<YYYYMMDD>-<n>`, `/<YYYYMMDD>-<n>-raw`, `/favicon.svg`, `/settings`,
  `/onboarding`, `/tour`, `/tour/settings`), the settings page's and the wizard's JSON and files, the wizard's `POST /run`,
  `/api/vote`, `/api/read`, `/mcp`, the fonts, a mailed account link's `/account/...`, `/help`, `/privacy`, `/terms` and
  `/waitlist`, and, only while the Worker has its `OAUTH_KV` binding, `/authorize`, `/oauth/token`,
  `/oauth/register`, `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource[/mcp]`, and answers
  `/hosted/...` with 404. A path no route on its host matches is a 404, never an operator route, and so is every path
  on any other host. The operator host never sets a reader's cookie.
- **The registry is the truth for tenants and schedules.** Every tenant route but `register`,
  `restore` (which fills an id the registry does not hold yet) and `audit` (read for any id)
  refuses a tenant the registry does not hold, a run starts only for an active one, and the
  hourly tick reads each tenant's schedule from the registry, never from the tenant's own
  `settings`, which its run container can rewrite (ADR-0032).
- **A deleted tenant stays deleted.** `register` refuses its id with any status (400), `restore`
  into it answers 409, every other tenant route but `deletion`, `delete` and `audit` answers it
  410, the tick neither polls nor runs it, the daily backup does not export it, and mail to its
  former address is dropped as mail to an address never issued is (`deleteTenant` in
  `workers/app/src/tenant_registry.js`,
  [ADR-0059](decisions/0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)). Its
  emptied database refuses any write that still reaches it, such as a mail looked up just before
  the deletion or a lost run's container still running (`TenantDb.erase` in
  `workers/app/src/tenant_db.js`). Until that database is known emptied (`erased_at` in the
  registry's row), each hourly tick erases it again and logs `unfinished erase`, recording each try
  in the audit log under `system:hourly-tick`.
- **A reader's own deletion pauses everything of the tenant but its backup until it is done or
  cancelled.** A tenant whose reader confirmed a deletion is `pending_deletion` for
  `deletion_grace_days` (14): the tick neither polls nor runs it, its address takes no mail (dropped
  as an unknown address's), `/api/vote` and every settings route refuse it, and every page of the
  site shows its reader the page that cancels it. The daily backup still exports it, and your routes
  still answer it, but `register` sets no status on it: only the reader's cancel, which gives back the
  status it had, or the tick's deletion ends it. The tick deletes it as `delete-tenant` does once it
  is due, recorded in the audit log under `system:hourly-tick`, and waits for the next tick if a run
  still holds it. The registry decides that deletion in the same turn it does it, so a cancel that
  lands while the tick runs is kept (`workers/app/src/hosted_account.js`,
  [ADR-0061](decisions/0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md)).
- **An operator route refuses a browser posting from another site**, before any tenant is looked
  up: every operator POST refuses an `Origin` that is not the Worker's, or a `Sec-Fetch-Site` of
  `cross-site` or `same-site` (`crossSite` in `workers/app/src/cross_site.js`, applied in `workers/app/src/hosted_router.js`). The Access
  cookie is `SameSite=None`, so a page anywhere could otherwise post with your sign-in and, through
  `query`, run any SQL. curl and `cyris --tenant` send neither header.
- **A reader's page is its own session's tenant's, and no URL names a tenant.** A request with no
  live session is sent to `/login` before any tenant is looked up, and a session is served the
  pages of the tenant the registry bound it to, whatever the request says (ADR-0029, ADR-0033).
  The sign-in returns the reader to the page asked for, and to `/` for any `next` that is not a
  page of the site, another host or `//host` among them (`returnTo` in
  `workers/app/src/hosted_login.js`, ADR-0060).
  An old `/t/<tenant>/` path is a 404 like any path no route serves. Every page is served
  `Cache-Control: no-store`, and every page but the settings page is sandboxed by its Content
  Security Policy, and every answer of the Worker carries `nosniff`, `noindex` and `no-referrer`
  (`privateHeaders` in `workers/app/src/hosted_pages.js`). A page's `Content-Type` is the Worker's,
  by its path's extension, never the type its row stores, which the tenant's container can rewrite.
- **The settings page's writes need this Worker's own `Origin`** (`sameOrigin`), and no route reads
  a `Referer` (ADR-0043). Each also needs the form token the page was served with, which is bound
  to its session (`formToken` in `workers/app/src/hosted_session.js`), so a page left open after
  its reader signed out saves nothing to the next reader's tenant (ADR-0060).
- **A reader's own MCP token is their session's tenant's.** `/api/account/mcp` takes a live session,
  this origin and the page's form token, as every settings write does; no request names a tenant.
  It answers the token once, `no-store`, replaces one only when the page asks, and makes one only
  for an active tenant (`workers/app/src/hosted_mcp_tokens.js`, ADR-0067).
- **The MCP endpoint opens one tenant, by its token alone.** `POST /mcp` takes
  `Authorization: Bearer` and the tenant's MCP token; no argument, header or path names a tenant.
  A missing, malformed, unknown or revoked token, and the token of a tenant that is not active, all
  get one and the same 401. The registry keeps the token's SHA-256 alone, and no log line or answer
  but the issuing one holds the token. `get_digest` reads the issues the tenant's site shows, writes
  only a row of the tenant's own `reading_views`, channel `mcp`, when it answers an issue
  (ADR-0077), starts no run and calls no model. `search_articles` searches the articles of those
  same issues, writes nothing, and is open to every token
  ([ADR-0086](decisions/0086-an-agent-searches-a-hosted-readers-past-issues-over-mcp.md)). A token made since ADR-0076 carries a mark
  (`mcp_tokens.manages_sources`) and also has `list_sources`, `add_sources` and `remove_sources`, which
  read, add and remove the tenant's sources by the settings page's own rules, all of a call or none,
  fetching nothing;
  a token from before has no mark, reads issues only, and a source tool called with it is a tool
  error that touches nothing until the reader replaces it
  ([ADR-0076](decisions/0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md)). While the flag
  `mcp-forwarding-setup` is on for the tenant (*Feature flags*), a token that manages sources also has
  `get_forwarding_setup`, which answers the tenant's own newsletter address, as its Inbox shows it, and
  the steps to forward newsletters to it from Gmail, Outlook and iCloud Mail; it reads no mail, so no
  verification link or code, writes nothing and logs no address. Off, it is not listed, a call of it is
  an unknown tool's, and the other five tools are as before
  ([ADR-0124](decisions/0124-an-agent-gets-a-hosted-readers-newsletter-address-over-mcp.md)). It also lists prompts, `whats_new`,
  `read_about(topic)` and, for a token that manages sources only, `find_sources`: requests in the reader's own voice and the
  tenant's language that a client fills in and sends as the reader's message; a prompt the token has not is as unknown as a name
  never made (`workers/app/src/hosted_mcp_prompts.js`). A browser's request from another site is refused 403,
  a body over 64 KiB 413, and a tenant past 60 calls a minute 429 (`workers/app/src/hosted_mcp.js`,
  [ADR-0067](decisions/0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)).
- **An OAuth grant opens one tenant, until 90 days idle or its reader disconnects all AI tools.** Only a live
  session of an active tenant is shown the consent page at `/authorize`, and an answer is taken only
  from that session, in the browser the page was shown in, with its form token. The grant names that
  session's tenant and the tenant's connection stamp, a random value in the registry, never anything
  the client sent, and every `/mcp` request with its token asks the registry whether the tenant still
  holds that stamp: its reader disconnected all AI tools or was taken off the tenant, or the tenant paused,
  pending deletion or deleted, it is refused with the same 401 as a bad token. Signing out, of one browser
  or of all devices, does not end it ([ADR-0091](decisions/0091-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md)). Its refresh at `/oauth/token` asks the same: a grant whose stamp is gone is refused and
  revoked, and one whose tenant is not active is refused until it is. It opens what a token that manages sources opens, `get_digest`,
  `search_articles`, `list_sources`, `add_sources` and `remove_sources`, and `get_forwarding_setup` while its flag is on, when the
  consent page also says the tool can get the newsletter address; it never issues, reads or replaces the MCP token. Clients
  register by a Client ID Metadata Document, of which no copy is kept, or at `/oauth/register`,
  which keeps a record of the client alone, naming no reader, for 180 days from its last renewal; a
  registered client's name is shown as unverified. `/oauth/token`, `/oauth/register` and
  `/authorize` answer anyone, so each is limited per client address, 30 a minute per Cloudflare
  location, by the `OAUTH_LIMIT` binding, and past it answers 429 (`workers/app/src/hosted_oauth.js`,
  [ADR-0084](decisions/0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md),
  [ADR-0085](decisions/0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md),
  [ADR-0088](decisions/0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md)).
- **A run container holds no credential and no binding**, no model key or Cloudflare token among
  them. It reaches its own tenant's object, your alert webhook, its spend ledger and its model only
  through the gateways its run object registers before every start, each bound to that tenant and
  answering only that tenant's path (`TenantDbGateway` in `workers/app/src/tenant_db.js`,
  `OperatorAlertGateway` in `workers/app/src/hosted_alerts.js`, `SpendGateway` in `workers/app/src/hosted_spend.js`,
  `ModelGateway` in `workers/app/src/hosted_model.js`; ADR-0028, ADR-0035, ADR-0038, ADR-0055). A
  run that cannot read its month may spend, and is still charged. With the flag `run-no-internet`
  on for its tenant (*Feature flags*), the container starts with no internet of its own and reads
  its article pages through a fifth gateway, `ArticlePageGateway` in
  `workers/app/src/hosted_article_pages.js`, which holds every hop to a feed address's rules and
  caps the page; with it off the container reads them, and sends the egress probe, itself (ADR-0118).
- **The model gateway adds your key and sends a call nowhere else.** It answers a tenant's
  Messages call and its Workers AI embedding batch alone, sends each to Anthropic's or Cloudflare's
  own API with the Worker's key in headers it builds itself, for the policy's model alone, and
  follows no redirect. A Messages call goes through your AI Gateway instead when you name one
  (step 3). Under a Gemini policy it answers a Gemini `generateContent` call in place of Messages,
  and sends it only through that gateway (ADR-0123). When the tenant's month was already spent as the run started, it answers
  every call of that run 402 (ADR-0055). A run that passes its allowance part-way keeps its
  calls and finishes with its AI, as ADR-0038 lets it.
- **`cyris --tenant <id>` refuses a command that would start a run, a tick step, a scheduler or a
  server**, since a tenant's runs are this Worker's to start (ADR-0036).
- **No access to tenant data through the operator routes goes unrecorded.** Every tenant route,
  and the routes that reach every tenant (`/hosted/spend`, `/hosted/dashboard`, `/hosted/backup`,
  `/hosted/inactive`, `/hosted/issue-mails` and the `/hosted/sign-up` routes) write one row of the registry's audit log before they act,
  naming your Access
  identity, the time, the tenant, the method and path, and for `query` the statement with its
  values replaced. A request whose row cannot be written is refused with 503 and does nothing; a
  request Access refuses is no access and leaves no row. No route changes or deletes a row
  (`workers/app/src/hosted_audit.js`, ADR-0056). See *The audit log* in step 8. A backup copy read
  straight from R2 (step 11.2) passes no route and is not recorded.

## 0. Before you start

You need:

- `bun`, `python3` (3.11 or later) and `curl`;
- Workers Paid on the trial account, because the Worker runs containers. Email Sending to an
  address the account has not verified needs it too;
- the `readcyris.com` zone on Cloudflare DNS in the trial account, for the Worker's two custom
  domains (step 1);
- for step 10, a domain on Cloudflare DNS in the trial account, onboarded to Email Sending
  (Email > Email Sending > Onboard Domain, *label unverified*). Onboarding adds SPF, DKIM, DMARC
  and bounce MX records to the domain. Until a domain is onboarded, the sign-in mail reaches only
  the account's verified destination addresses, and a new account starts with a daily quota that
  Cloudflare does not publish. That quota is the one sending budget every tenant shares, so keep it
  above ten mails a day per invited tenant, the most readers' asks can spend (ADR-0060). An ask for
  a new address while sign-up is open has no tenant, and only the sign-in form's Turnstile check
  bounds how many such addresses one stranger asks for (ADR-0111). Workers Paid
  includes 3,000 mails a month
  ([limits](https://developers.cloudflare.com/email-service/platform/limits/),
  [pricing](https://developers.cloudflare.com/email-service/platform/pricing/));
- for step 10, an inbox outside the account that is not one of its verified destination
  addresses, to check that a link reaches a stranger;
- for step 3, an API token of the trial account with Workers AI Read (dashboard > Manage account
  > Account API tokens), for the tenants' vote similarity, which embeds on the trial account's
  Workers AI ([ADR-0049](decisions/0049-a-hosted-tenants-embedding-runs-on-the-operators-workers-ai.md)).
  Make it for this alone, not the token wrangler logs in with.

```bash
bun install --frozen-lockfile
bun x wrangler login
```

The install is for the repository's `wrangler`, which `scripts/hosted.sh` runs with `bun x`. The
release's `hosted` job installs `workers/rss` and `workers/newsletter` itself, for the feed and mail
parsers the hosted Worker imports from them.

Every route call below needs the Access service token's id and secret. When
`CYRIS_ACCESS_CLIENT_ID` and `CYRIS_ACCESS_CLIENT_SECRET` are both set, the script takes them
from the environment without asking, as `cyris --tenant` does. Failing that, it takes the same two
keys from `.env.hosted` when it holds both, and only then asks. Bitwarden Agent Access can put them there
for one shell, approved once, with the token stored as a login item whose username is the id and
whose password is the secret:

```bash
aac run --domain <item-host> --env CYRIS_ACCESS_CLIENT_ID=username --env CYRIS_ACCESS_CLIENT_SECRET=password -- bash
```

Log in as a user who can see the trial account: that login is the credential every wrangler call of the script
acts as, since none of them reads `.env`.

## 1. Deploy

The release workflow is the one path that deploys `cyris-hosted`
([ADR-0119](decisions/0119-the-hosted-worker-deploys-only-from-the-release-workflow.md)); `scripts/hosted.sh
deploy` only names it. To deploy `main`'s head without deploying `cyris-app`:

```bash
gh workflow run "Release container image" --ref main -f hosted=true -f deploy=false
```

Then approve the `production` environment. The `hosted` job needs the secret
`CLOUDFLARE_HOSTED_TOKEN` there
([ADR-0095](decisions/0095-one-release-workflow-picks-what-a-commit-reaches.md)), the service token
its check signs in with, `CYRIS_HOSTED_ACCESS_CLIENT_ID` and `CYRIS_HOSTED_ACCESS_CLIENT_SECRET`
(below), and the owner's values, as secrets of the same environment:
`CLOUDFLARE_ACCOUNT_ID`, the one `cyris-app`'s deploy uses, which names the account the hosted
Worker lands on (the trial account of this document, so it must be that account),
`CYRIS_STORE_HOSTED_OPERATOR_HOST`, `CYRIS_HOSTED_BACKUP_BUCKET`,
`CYRIS_HOSTED_READING_BUCKET`, and the Flagship app's id, `CYRIS_HOSTED_FLAGSHIP_APP_ID`
(section 3, *Feature flags*; the secret is optional, and the release's preflight does not require
it). The issue mail's audience is no secret or var: it is the flag `issue-mail`
([ADR-0126](decisions/0126-the-issue-mails-audience-is-a-flagship-flag-and-may-reach-the-closed-beta.md)). The deploy renders `wrangler.hosted.deploy.toml` from
`wrangler.hosted.toml` with `scripts/render-hosted-config.sh`, which refuses an empty value or a
placeholder, and pass the operator host with wrangler's `--var`
([ADR-0087](decisions/0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)).
The Flagship app's id is not a `--var`: the render turns the template's commented `[[flagship]]`
block into the `FLAGS` binding when it is set, and leaves it a comment, with no binding and every
feature flag off, when it is not.

The Worker binds two R2 buckets (`BACKUP` and `READING` in `wrangler.hosted.toml`, whose names
there are placeholders: the deploy fills in `CYRIS_HOSTED_BACKUP_BUCKET` and
`CYRIS_HOSTED_READING_BUCKET` from the `production` environment): the one its
daily backup writes to, and the one its daily copy of readings writes to (step 11.6). A deploy that
binds a bucket the account does not have fails, and the release creates neither.
Create both once, on the trial account, before the first deploy (step 11 sets the backup bucket's
lifecycle rule; the readings' bucket gets none):

```bash
CLOUDFLARE_ACCOUNT_ID=<trial account id> bun x wrangler r2 bucket create <backup bucket> --config wrangler.hosted.toml --env-file /dev/null
CLOUDFLARE_ACCOUNT_ID=<trial account id> bun x wrangler r2 bucket create <reading bucket> --config wrangler.hosted.toml --env-file /dev/null
```

The release runs `scripts/check.sh` on the commit first. Once you approve, the `hosted` job:

1. reads the ref's head again, and deploys nothing, with a notice and a green run, when the commit
   is no longer it (`scripts/release-head.sh`): release the head instead.
2. refuses, naming it, an unset `CLOUDFLARE_HOSTED_TOKEN`, operator host, backup or reading
   bucket, or `CYRIS_HOSTED_ACCESS_CLIENT_ID` or `CYRIS_HOSTED_ACCESS_CLIENT_SECRET` (the preflight).
3. installs the dependencies and runs `scripts/check.sh build`, which builds the modules the
   Worker imports and git does not hold ([ADR-0115](decisions/0115-the-hosted-workers-build-modules-are-built-not-committed.md)).
4. runs `wrangler deploy` with `--tag <first 12 of the sha> --message "cyris-hosted <full sha>"`,
   and passes the full sha as the var `CYRIS_HOSTED_GIT_SHA`.
5. asks production, with no mock (`scripts/verify-hosted-deploy.sh`): the operator host's
   `GET /hosted/build` must name that sha, say the registry was reached and count at least one
   tenant, and the reader host's `/login` must answer 200. It asks up to six times, 15 seconds
   apart, and turns the job red when the last ask still fails. Its log holds status codes, the
   commit and the tenant count, never a host or a credential.

`/hosted/build` answers `git_sha`, `registry_reached` and `tenants` (a count of tenants not
deleted) and nothing else, behind Access and `CYRIS_HOSTED_OPERATORS` like every operator route.
The check's service token, `CYRIS_HOSTED_ACCESS_CLIENT_ID` and `CYRIS_HOSTED_ACCESS_CLIENT_SECRET`,
is a service token the step-2 application admits, the step-2 one or another, whose Client ID is in
`CYRIS_HOSTED_OPERATORS` (step 3). It can then call every operator route, so it is a secret of the
`production` environment, which only an approved job reads.

`wrangler deployments list` shows the full sha as the deployment's `Message`, and the short one as
the `Tag` of its version. The deploy attaches the Worker's two custom domains, the
`[[routes]]` of `wrangler.hosted.toml`, and gives it no `workers.dev` URL and no Preview URL: a
trial that ran on `workers.dev` before loses that URL at this deploy. Check in the dashboard that
both hosts are listed under the Worker's Domains & Routes *(label unverified)*.

The deploy ships the Worker, its three Durable Object classes
(`TenantContainer`, `TenantDb` and `TenantRegistry`), its `MAIL` and `ISSUE_MAIL` Email Sending bindings, its `FLAGS` Flagship binding when the app id is
set, and the
container application `cyris-hosted-tenantcontainer` and its `BACKUP` and `READING` R2 bindings,
and its `OAUTH_KV` KV binding, which has no id in `wrangler.hosted.toml`: wrangler makes the
namespace on the first deploy that binds it and keeps it after (check that the deploy's output
names it; not yet tried on the trial account). Without that binding the Worker serves no OAuth
route (ADR-0084). Its `OAUTH_LIMIT` rate limit, like `MCP_LIMIT`, needs nothing made first; its
`namespace_id` must be one no other rate-limit binding on the account uses. It never reads `.env`. A first deploy's registry is empty, so
until step 5 the Worker has no tenant: the hourly tick queues nothing, and every tenant route
answers 404.

Until step 3 sets the Access secrets, every operator request to the Worker is answered with 403.
So the first deploy's check fails, as it does while the registry holds no tenant: the job is red
until step 5 has made a tenant. Release again then, and expect it green.

## 2. Put Access in front of the operator's routes (dashboard)

The Worker checks the Access JWT itself on every operator route, `/hosted/...` (ADR-0015), so
Access must sign those requests in before the Worker sees them. Those routes are served on the
operator host alone, so Access covers that host whole. A tenant's pages, at the reader host's
root, and the sign-in, `/login` and `/logout`, are on the reader host and take a reader's session instead and no
Access JWT (ADR-0033), so Access must not stand in front of the reader host: a reader would meet
Access's own login.

The dashboard labels in this step, and the ones in steps 0, 1, 6, 7, 9, 10 and 11, were written
from memory of the dashboard and have not been checked against it. Each is marked *(label
unverified)*. What each step has to achieve is what counts; find it under whatever name the
dashboard now uses.

1. In Zero Trust > Access > Applications *(label unverified)*, add a self-hosted application
   whose destination is the operator host, `<operator host>`, with no path, so it covers that
   host whole. Do not use the Worker's own "Protect this Worker behind Access" switch:
   Cloudflare's
   [Workers and Access](https://developers.cloudflare.com/workers/configuration/cloudflare-access/)
   page says it protects every domain of the Worker, the reader host's pages and `/login`
   included. A trial that already has that switch on turns it off. Note the application's Application Audience (AUD) Tag *(label unverified)*.
   Whatever Access covers, the Worker still refuses: any `/hosted/` request without a valid JWT
   answers 403 on the operator host, and every other path there, and `/hosted/` on the reader
   host, answers 404. The vote route, on the reader host, takes neither the JWT nor the session
   cookie, only the vote token a page served to a signed-in reader carries, and reaches no page
   and no operator route (ADR-0039). The reading route, `/api/read`, takes the same token in its body
   and nothing else.
2. In Zero Trust > Access > Service credentials *(label unverified)*, create a service token, or
   reuse the trial's. Note its Client ID and Client Secret. The secret is shown once.
3. In the step-1 application, add a policy whose action is Service Auth *(label unverified)* and
   that includes that token. Add no other identity to this application, and no policy that admits
   a group, a domain or everyone. It is the operator's alone; readers sign in at `/login`
   (step 10), never through Access.
4. Note the team domain, `<team>.cloudflareaccess.com` (Zero Trust > Settings, *label
   unverified*).

After step 3, check that Access covers the operator host and not the reader host. None of these
requests signs in:

```bash
OPERATOR_URL=https://<operator host> READER_URL=https://app.readcyris.com
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "$OPERATOR_URL/hosted/tenants/alpha/report"
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "$READER_URL/"
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "$READER_URL/hosted/tenants/alpha/report"
```

The first must be Access's redirect to `<team>.cloudflareaccess.com`, or a 403 from Access. The
second must be the Worker's own `302` to `/login`. If the second goes to the team domain too,
Access covers the reader host, and readers will meet its login instead of the sign-in. The third
must be the Worker's `404`: the reader host serves no operator route.

## 3. Set the Worker's secrets

```bash
scripts/hosted.sh secrets
```

This needs the operator host in `.env.hosted` and asks you to type `yes` for the account. It then goes through `CYRIS_ACCESS_TEAM_DOMAIN`,
`CYRIS_ACCESS_AUD`, `CYRIS_HOSTED_OPERATORS`, `ANTHROPIC_API_KEY`,
`CLOUDFLARE_EMBEDDING_API_TOKEN`, `CYRIS_HOSTED_OPERATOR_WEBHOOK`, `CYRIS_HOSTED_MAIL_FROM` and
`CLOUDFLARE_AIG_TOKEN`, `CLOUDFLARE_ANALYTICS_TOKEN`, `CYRIS_HOSTED_GOOGLE_CLIENT_ID`,
`CYRIS_HOSTED_GOOGLE_CLIENT_SECRET`, `CYRIS_HOSTED_CLAUDE_CLIENT_ID`,
`CYRIS_HOSTED_CLAUDE_CLIENT_SECRET`, `CYRIS_LOGIN_TURNSTILE_SITEKEY` and
`CYRIS_LOGIN_TURNSTILE_SECRET` (Enter skips any of the last eight, and
`ANTHROPIC_API_KEY` when the Worker gets `CLOUDFLARE_AIG_TOKEN`; `wrangler.hosted.toml` names an AI
Gateway, so a run needs `CLOUDFLARE_AIG_TOKEN` unless you comment that var out) one by one, and sets each one
you answer as a secret of `cyris-hosted` on stdin. For each it says whether the Worker has it set. A name not yet set is offered a default, and Enter takes it: the
value `.env.hosted` holds, or for the team domain, the AUD and the operators the script asks
`cf` for. `cf` runs from `workers/`, where no `.env` is, with no `CLOUDFLARE_API_TOKEN`, as
whoever `cf` is logged in as. The team domain is the account's Zero Trust organization's
`auth_domain`. The AUD is the Access application whose domain covers the operator host's
`/hosted/*`. The operator default is the Client ID of the service token that application's policy
allows. If `cf` fails, or finds none or several, it says why, lists the candidates, and asks. A
name the Worker already has is offered nothing: Enter keeps it and puts nothing, and only a value
you type replaces it. When you are done it offers once to save what you typed in `.env.hosted`.
You still type `yes` for the account first, which is how a wrong account is caught before any
secret is set.

`CLOUDFLARE_EMBEDDING_API_TOKEN` is the Workers AI token from step 0, read without echo. It sets
`CLOUDFLARE_ACCOUNT_ID` to the account id you confirmed too, since the tenants' runs
embed on that account: a tenant that turns vote similarity on spends your Workers AI, charged to
its month as `embedding_usd`
([ADR-0049](decisions/0049-a-hosted-tenants-embedding-runs-on-the-operators-workers-ai.md)). The
Worker's model gateway puts both on each embedding call, and no container is handed either
([ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)).
`CYRIS_HOSTED_OPERATORS` is the list the Worker checks every operator request's Access identity against
([ADR-0037](decisions/0037-the-hosted-operator-routes-admit-only-named-identities.md)): an entry
with an `@` is an Access email, and any other is a service token's Client ID, which Access signs
into the token as `common_name`. Until it is set, every operator route answers 403 naming it, and
a valid sign-in of an identity it does not name answers 403 too. It is not secret either. The webhook is read without echo, because its URL is its credential, and
it must start with `https://`. The sender is not secret; it is set the same way so that
`wrangler.hosted.toml` names no one's address. The hosts are not set here: the reader host is a var of
`wrangler.hosted.toml`, and the release passes the operator host with `--var` from the `production`
environment (step 1). Every link a tenant's run gives, and every
sign-in mail, points at the reader host. No other secret is needed. A hosted container is handed
the reader host and its tenant's own values, its tenant id and its members' addresses, and
nothing of the Worker's secrets (`hostedContainerEnv` in `workers/app/src/hosted_container.js`).
It gets no model key, no Cloudflare token or account id, no D1 token, no Pages project, no Worker
URL, not the operator host and not the webhook: the Worker's model gateway adds the keys to its
calls ([ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)). A run posts its alerts to the Worker, which forwards them to the webhook.
The Worker starts no run without the reader host and the model's key: `CLOUDFLARE_AIG_TOKEN`
(with `CLOUDFLARE_ACCOUNT_ID`) while an AI Gateway is named, as `wrangler.hosted.toml` does, else
`ANTHROPIC_API_KEY`. Under a Gemini policy it starts none without the AI Gateway named, too
(*Switching the model to Gemini*, below).

### An AI Gateway for the model calls

It puts a cap on money in front of every tenant's Messages calls, beside each tenant's allowance
([ADR-0078](decisions/0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md)).

1. In the dashboard, AI > AI Gateway, create a gateway for the hosted Worker alone, such as
   `cyris-hosted`. Leave Cache Responses off, and turn on Settings > Require provider credentials, or
   a missing key is billed to your Cloudflare credits.
2. Under Provider Keys, add the Anthropic key with the alias `default`.
3. Create an API token with AI Gateway Run and no expiry date. It can use every gateway of the
   account, so give it to this Worker alone.
4. Under Policies, add one for Everyone on all models and providers, Allow until capped, with your
   monthly amount, and publish it. It can take 15 minutes to apply.
5. Check the gateway on its own before the Worker uses it: with the cap set very low, a call to its
   Anthropic endpoint for the policy's model gets a cost in the log, the next one is answered 429,
   and the log holds no prompt or answer when the call sends `cf-aig-collect-log-payload: false`.
   Then set the real cap.
6. Run `scripts/hosted.sh secrets` and give it the token.
7. `wrangler.hosted.toml` already names the gateway `cyris-hosted` in `CYRIS_HOSTED_AI_GATEWAY_ID`.
   Change it only if your gateway's id differs, land that on `main` and release it with `hosted`
   ticked (step 1).
8. Run one digest (step 7). The gateway's log shows each call with its `tenant`.

A call past the cap is answered 429 and that issue is published as plain excerpts. The Worker posts one alert to the operator's webhook per tenant per hour for it (`workers/app/src/hosted_model.js`); the gateway's own message in the alert says whether its cap or the provider refused the call.
With a gateway named, the Worker never sends its own `ANTHROPIC_API_KEY`, so you can delete it from
the Worker; delete its line from `.env.hosted` too, or the next `scripts/hosted.sh secrets` offers it
again. To go back to Anthropic directly, set a valid `ANTHROPIC_API_KEY` with
`scripts/hosted.sh secrets` first, then comment the var out and deploy.

### Switching the model to Gemini

Every tenant runs the policy's model, and readers do not choose it. You move every tenant to Gemini
by hand, and back the same way; nothing switches on its own. Gemini's calls go only through the AI
Gateway above, never to Google directly
([ADR-0123](decisions/0123-a-hosted-runs-model-can-be-switched-to-gemini-through-the-ai-gateway.md)).

1. Under the gateway's Provider Keys, add a Google AI Studio key with the alias `default`. Paste a
   key; copying the old gateway's Gemini key in as a stored secret did not take on 2026-12-09.
2. Check the gateway on its own, as in step 5 above, with a call to its Google AI Studio endpoint,
   `.../google-ai-studio/v1beta/models/gemini-3.5-flash-lite:generateContent`, carrying no
   `x-goog-api-key`: it is answered, and the log shows its cost.
3. A new model provider is a change the readers are mailed about first (*No new category or provider
   without notice*, under the privacy policy below).
4. In `workers/app/src/hosted_settings_policy.json`, set `provider` to `gemini` and `model` to
   `gemini-3.5-flash-lite`, or to `""` for Gemini's default in `src/cyris/provider_defaults.json`.
   Change both: Google has no `claude-haiku-5-5`, so under `gemini` every call fails and every issue
   falls back to excerpts. Land it on `main` and release it with `hosted` ticked (step 1).
5. Run one digest (step 7). The gateway's log shows each call under Google AI Studio with its `tenant`,
   and `scripts/hosted.sh spend` charges it at Gemini's rate card in `src/cyris/domain/models.py`
   (`unpriced_tokens` stays 0).

With `CYRIS_HOSTED_AI_GATEWAY_ID` unset, a Gemini policy starts no run, and the webhook says the
variable is missing. A run going as the release lands may still call the old model, which the new
Worker refuses, so release between runs. To go back, set `provider` to `anthropic` and `model` to
`claude-haiku-5-5` and release again.

### Sign in with Google (optional)

With both Google settings set, a reader who opens a mailed sign-in link can press Continue with
Google instead of Sign in, which, once they confirm the address the page names, binds their Google
account to that link's address, and from then on Continue with Google at `READER_URL/login` signs
them in with no mail
([ADR-0103](decisions/0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md)).
A Google account no link bound signs no one in and never gets a tenant. Without them nothing
changes: the pages show no Google button and `/login/google`, `/login/google/callback` and
`/login/google/link` answer 404.

1. In the Google Cloud console, pick or create a project for the hosted Worker, and set up its
   OAuth consent screen (Google Auth Platform > Branding): the app's name, the support address,
   and `READER_URL`'s domain as an authorized domain. The Worker asks for the `openid` and `email`
   scopes only, which need no verification by Google.
2. Under Clients, create an OAuth client of type **Web application**, with one authorized redirect
   URI: `https://<CYRIS_STORE_HOSTED_READER_HOST>/login/google/callback`, the reader host exactly as
   `wrangler.hosted.toml` names it. No JavaScript origin is needed.
3. Run `scripts/hosted.sh secrets` and give it the client's ID as `CYRIS_HOSTED_GOOGLE_CLIENT_ID`
   and its secret as `CYRIS_HOSTED_GOOGLE_CLIENT_SECRET`. Google is on only once both are set; to
   turn it off, delete either (`bun x wrangler secret delete CYRIS_HOSTED_GOOGLE_CLIENT_ID --config wrangler.hosted.toml --env-file /dev/null`).
4. Check it as section 10's *Signing in with Google* says.

The Worker keeps only Google's subject for each account, bound to the invited address, never the
address Google names, and mails that address each time an account is newly linked to it. The
reader unlinking it on their settings page, a revoke or the tenant's deletion removes it. A
signed-in reader can also link an account from the settings page's Account category, where their
session proves the address. The secrets stay in the Worker, as every other secret of this section
does: no container is handed them.

### Feature flags (Cloudflare Flagship, optional)

Some features reach some readers before others. Each is a flag in a Cloudflare Flagship app, whose
rules you set in the dashboard, so who sees a feature changes with no deploy
([ADR-0109](decisions/0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)).
Three flags are in use, each a boolean, enabled, with false as the value everyone gets and no rule but
the one that gives true to the tenants you move to it, and each asked with `tenantId` alone, so its rule
names tenant ids. A flag that is disabled in the app always answers its default, whatever its rules, so
a flag left disabled moves no tenant:

- `run-no-internet` decides whose runs start with no internet of their own, their article pages read
  by the Worker (ADR-0118). It is asked as each run starts; without it every run starts as before.
- `mcp-forwarding-setup` decides whose AI tools get the MCP tool `get_forwarding_setup`, which gives
  the reader's newsletter address and the steps to forward newsletters to it, and whose OAuth consent
  page says so (ADR-0124). It is asked on `/mcp`'s tools/list and on a call of that tool, and on the
  consent page; without it `/mcp` and the consent page are as before. It is asked at each call, not
  at consent: once it is on for a tenant, an AI tool the reader connected before, by an OAuth grant
  already approved or a connection key that manages sources, gets the address at its next call,
  though the consent page that reader approved had no line about it. So before you turn it on for
  readers, decide whether to mail them the privacy policy's change first (*The privacy policy and
  terms*): its sentence on AI tools already names the address. If the flag's answer times out while
  the consent page is drawn, the page leaves the line out, and the grant it approves still gets the
  address once the flag answers again.
- `issue-mail` decides whose hosted issues are mailed to their readers (ADR-0126). It is asked per
  tenant, when a run recorded `done` has its issue to mail, and when the onboarding wizard's
  first-issue route tells its quiet page whether an email will come; no other request asks it. Without
  it no tenant is mailed. It fails closed like the others, and nothing retries it by itself: an issue
  whose flag could not be read is not mailed and makes no `issue_mails` claim, which is accepted, since a
  missed mail is better than a double one (ADR-0099). *The issue mail* (section 7) says how to set it.

The first flag, `claude-login`, was deleted from the Flagship app on 2026-12-25, after the code had
stopped reading it: the Claude button is drawn to everyone while both Claude secrets are set, and no
cookie or flag is read.

Flagship's docs are <https://developers.cloudflare.com/flagship/>.

1. In the Cloudflare dashboard (Flagship, on the account that holds the Worker) create an app, and
   copy its id. The deploy never creates one: wrangler is handed an existing `app_id`, and nothing
   here relies on a deploy provisioning it.
2. In the app create the flags `run-no-internet`, `mcp-forwarding-setup` and `issue-mail` as above, each
   enabled with false as the value everyone gets.
3. Set the app's id as the secret `CYRIS_HOSTED_FLAGSHIP_APP_ID` in the `production` environment of
   the repository for the release workflow's `hosted` job. The id is an owner value, kept out of the
   public tree like the buckets' names. It is optional: with it unset the deploy succeeds, renders
   no `[[flagship]]` binding, and every flag is off.
4. Deploy. The Worker gives Flagship half a second (`FLAG_TIMEOUT_MS`): a slower answer counts as off.

What the Worker sends Flagship is `tenantId`, as a tenant's run starts, its issue is to be mailed, the wizard's first-issue answer tells whether an email will come, or its reader's AI tool or consent page asks: never an address, a subject or an IP, so put none in a rule. An
email in a rule would be a store of a reader's data in the dashboard, outside a tenant's deletion
and the registry's backup. A Flagship outage, an absent binding or a missing flag counts as off and
fails no request, and the Worker logs the error's name only.

### Sign in with Claude (optional)

With both Claude settings set, the flow above runs for Claude too, beside Google's: a reader who
opens a mailed sign-in link can press Continue with Claude, confirm the address the page names, and
from then on Continue with Claude at `READER_URL/login` signs them in with no mail; a reader may
link both
([ADR-0105](decisions/0105-a-hosted-reader-may-also-sign-in-with-claude.md)). Without them nothing
changes: the pages show no Claude button and `/login/claude`, `/login/claude/callback`,
`/login/claude/link`, `/login/claude/stopped` and `/api/account/claude{,/link,/unlink}` answer 404.
Anthropic's "Sign in with Claude" is a beta, so its endpoints and behaviour can change.

1. In the Claude Console, in an organization on the first-party Claude API, open **OAuth apps** and
   create an app: **Sign in with Claude for individuals**, a **confidential** client (an app with
   a back end), the redirect URI `https://<CYRIS_STORE_HOSTED_READER_HOST>/login/claude/callback`,
   exactly as `wrangler.hosted.toml` names the host, and accept the Linked Identity Terms for the
   organization. Under **Permissions** leave `openid` on (the Worker asks for it alone; no
   `email`, `profile` or `offline_access`); leave **ID token signing algorithm** on its default,
   **ES256**, which is the only one the Worker accepts. Add a homepage and logo on **Appearance**.
2. Under **Client authentication** choose **Create client secret** and copy it: the Console shows it
   once. Run `scripts/hosted.sh secrets` and give it the app's client ID as
   `CYRIS_HOSTED_CLAUDE_CLIENT_ID` and the secret as `CYRIS_HOSTED_CLAUDE_CLIENT_SECRET`. Claude is on
   only once both are set; to turn it off, delete either
   (`bun x wrangler secret delete CYRIS_HOSTED_CLAUDE_CLIENT_ID --config wrangler.hosted.toml --env-file /dev/null`).
   The secret is the app's only credential and also seals the confirm step's cookie, so rotating it in
   the Console voids a confirm under way and nothing else.
3. While the app is in testing, only the Console's **Test users** (up to ten, each by the address
   of their Claude account) can sign in, and the button is drawn to every reader while both secrets are set:
   Claude itself refuses everyone else. Submit the app for review in the Console; Anthropic marks
   it **Active** when it passes.
4. Check it as section 10's *Signing in with Claude* says.

The Worker keeps only Claude's `sub` for each account, bound to the invited address, never the
address or name Claude holds (it asks for neither), and mails that address each time an account is
newly linked. Unlinking it, a revoke or the tenant's deletion removes it, as they do Google's. Two
things differ, by the owner's decision of 2026-12-17: when a reader confirms a deletion on the
settings page, their Claude row is deleted at once, and cancelling does not restore it (they link
Claude again), and the daily backup's registry export leaves Claude rows out, so a restore of the
registry brings back no Claude link. Claude's `sub` is different in each OAuth app: a test app
and a production app give a reader two, so keep one app for the life of the integration, or every
reader links again. The Worker checks the ID token's ES256 signature against the keys at the
`jwks_uri` of `https://identity.anthropic.com/users/.well-known/openid-configuration`, which it reads
at each sign-in; switching the app to RS256 in the Console makes every sign-in fail.

### Bot check on the email sign-in form (optional)

With both `CYRIS_LOGIN_TURNSTILE_SITEKEY` and `CYRIS_LOGIN_TURNSTILE_SECRET` set, the email form at
`READER_URL/login` carries a Cloudflare Turnstile widget (action `login`), and `POST /login` mails a link
only for a request whose token Siteverify passes for that action and for the reader host. Anyone able to
sign up could otherwise make the Worker mail a link to any address, and a script to thousands, which
hurts the sending domain's reputation; the per-address cap (`SIGN_IN_ADDRESS_CAP`) protects one recipient
only. A missing, malformed or failed token, or a Siteverify error or timeout, issues no link, records no
ask and sends no mail, and the reader is told the check failed and may try again. Without either value
nothing changes: every sign-in page and route answers as before, with no widget and the pages' policy
unchanged. Every page that draws the email form (`GET /login`, and the pages of the Google and Claude flows
that draw it, such as a declined sign-in, an account no link bound, and a 405) draws the widget and adds
`https://challenges.cloudflare.com` to that response's `script-src` and `frame-src`, and nothing else.
The privacy policy's sentences on the sign-in pages and the cloud host say this either way.

1. In the Cloudflare dashboard open **Turnstile** and add a widget (Managed mode). Its **hostnames must
   include the reader host**, `CYRIS_STORE_HOSTED_READER_HOST` (for example `app.readcyris.com`): the Worker
   refuses a token whose hostname is any other. This is its own widget, not the waitlist's, which covers
   the landing page's host and has its own action.
2. Run `scripts/hosted.sh secrets` and give it the widget's site key as `CYRIS_LOGIN_TURNSTILE_SITEKEY` and
   its secret as `CYRIS_LOGIN_TURNSTILE_SECRET`. The site key is public, and is set with the secret, like
   the Google client's ID, so `wrangler.hosted.toml` names none. The check is on only once both are set;
   to turn it off, delete either
   (`bun x wrangler secret delete CYRIS_LOGIN_TURNSTILE_SECRET --config wrangler.hosted.toml --env-file /dev/null`).
3. Open `READER_URL/login`: the widget is in the form, and a link is mailed only after it passes.

Turn it on before you open sign-up (step 10, *Opening and closing sign-up*): it is what bounds how
many new addresses one person can have mailed a link, which the caps on asking do not.

## 4. Wait for the container application

```bash
scripts/hosted.sh containers
```

A first deploy can take several minutes before an instance can start. Wait until
`cyris-hosted-tenantcontainer` is listed and ready.

## 5. Register, seed and schedule both tenants

```bash
scripts/hosted.sh register
scripts/hosted.sh seed
scripts/hosted.sh schedule alpha 08:00 UTC
scripts/hosted.sh schedule bravo 09:00 UTC
```

The two `schedule` lines are optional: the seed already gives each tenant an hour of its own.
Run them to choose the hours yourself.

`register` runs `POST /hosted/tenants/<tenant>/register` for `alpha`, then `bravo`. Each answer is
the tenant's row in the registry. A tenant registered for the first time is `"active"`. One
already registered keeps its status and its `created_at`, so running `register` again does not
resume a tenant you paused. The tenants are the two the seed names
(`workers/app/src/hosted_seed.json`).

The seed route seeds only a registered tenant: for any other it answers 404 and writes nothing,
and so do the run and report routes. `seed` runs `POST /hosted/tenants/<tenant>/seed` for `alpha`,
then `bravo`. Each seed writes three things into the tenant's own database:

- `schema.sql`, then `hosted_schema.sql`, which adds the hosted tables (`hosted_pages`, the RSS buffer `articles`,
  `newsletters`, `hosted_votes`, `reading_views` and `digest_mails`);
- every required setting: provider `anthropic`, model `claude-haiku-5-5`, one digest a day in
  UTC, language `en`, and no notification target;
- the RSS feeds `workers/app/src/hosted_seed.json` names for it, from the onboarding catalog. No
  feed is shared between the two tenants.

For a tenant the registry holds no schedule for, the seed also sets one in the registry: one
digest hour in UTC, taken from a hash of the tenant id over every hour but 04:00 to 06:00, the
backup's and its check's (`spreadHour` in `workers/app/src/hosted_seed.js`). Each tenant always
gets the same hour, and tenants seeded together get different hours most of the time: `alpha`
gets 08:00 and `bravo` 00:00. The tick starts that tenant's runs from then on, once it has a
reader (step 10): a tenant no one can read is polled and runs only when you start it (step 7). A tenant that has
a schedule keeps it, and the seed writes that schedule into its settings instead.

Each answer names the tenant, how many settings it wrote, its sources, how many tables it has and
its `schedule`. Seeding again writes the same rows back and leaves other rows alone.

To stop a tenant's runs without deleting anything, register it again as paused:
`scripts/hosted.sh register alpha paused`, and `scripts/hosted.sh register alpha active` to
resume it. Only a named status changes a
registered tenant's status. The tick skips a paused tenant,
and its run route answers 409. Its other routes still answer, and it still takes mail at its
newsletter address (step 9).

`schedule TENANT TIMES TIMEZONE [DAILY_RUN_CAP [MAX_DIGEST_TIMES]]` runs
`POST /hosted/tenants/<tenant>/schedule?times=...&timezone=...` for one tenant. It sets the hours
the hourly tick wakes that tenant at, the zone they are hours of, and, when you name them, its
daily run cap and how many digest hours it may have. The registry holds all four, and the tick
reads them nowhere else: the schedule copied into the tenant's own database is not what wakes it.
`TIMES` is one whole hour, such as `07:00`. Its digest is stored as the morning issue, whatever
the hour. Two hours, such as `07:00,19:00`, a morning and an evening issue, are taken only from a
tenant whose maximum is 2. `TIMEZONE` is an IANA zone name such as `Asia/Taipei`, never an offset
such as `+08:00`, which the container cannot read and the route refuses. The cap is the most runs
the tenant may start in any 24 hours, from 1 to 24. A new tenant's cap is 3: one hour, its tick
and two catch-ups. The maximum is 1 or 2, and a new tenant's is 1. To allow a tenant two digests
a day, name both hours, a cap of 6 and the maximum together:

```bash
scripts/hosted.sh schedule alpha 07:00,19:00 Asia/Taipei 6 2
```

Scheduling a tenant again without naming a cap or a maximum keeps the ones it has. Two hours for
a tenant whose maximum is 1 are refused, and so is a maximum of 1 named with two hours. The answer is the tenant's registry row,
and `"settings": true` once the route has copied the hours and the zone into the tenant's own
settings. `false` means the copy could not be written, and the Worker logs why
(`schedule copy not written`). For a tenant not yet seeded that is expected: its seed writes the
copy instead. A schedule the registry does not take answers 400 with the reason. Until a
tenant has a schedule, from the seed or this route, the tick polls its feeds and queues no run,
and its run route answers 409. Give each tenant different hours to see each one woken at its own.

## 6. Poll each tenant's feeds, and measure a tick

Every hour, on the hour, the Worker's tick polls each active tenant's `rss` sources into that
tenant's own `articles`. It does this before it decides whether that tenant's digest is due, so
a run started in that tick reads that hour's entries. A paused tenant is not polled. To poll now,
without waiting for the hour:

```bash
scripts/hosted.sh poll
```

This runs `POST /hosted/tenants/<tenant>/poll` for each tenant. Each answer is that one poll:
`feeds`, `fetches` (the feed requests it made), `entries`, `fresh` (the entries dated inside the
8-day window), `written` (the new rows, and those taken over from a removed feed), `failures`, one line per feed that failed, and
`contentCleared`. That last one counts the archived articles whose text the poll emptied: those no
reader triaged, first seen over `content_kept_days` (30) days ago, at most `content_clear_batch`
(500) a poll. Both numbers are keys of `workers/app/src/hosted_legal.json` (ADR-0066). A tenant
whose poll failed answers 502 with the reason. A paused tenant answers 409.

To measure one real tick, run `scripts/hosted.sh tail` and wait for the top of an hour.
Then read these lines in Workers Logs (Workers & Pages > `cyris-hosted` > Logs, *label
unverified*):

- one `hosted tick` line from the scheduled invocation, with `tenants`, `polled`,
  `failed_polls`, `feeds`, `feed_fetches` (the feed requests the tenants' polls made),
  `max_tenant_fetches` (the most any one tenant's poll made), `written`, `queued` (the runs it
  queued), `object_calls` (the Durable Object calls the tick made itself) and `wall_ms`;
- one `rss poll` line per tenant, with its own counts, `content_cleared` among them;
- the CPU time and wall time of each invocation, which Workers Logs puts in the invocation log.
  That covers the scheduled invocation and each tenant's `TenantDb` invocation, where the
  fetching and parsing happen. `wrangler tail` may show the same, *unverified*.

The scheduled invocation's subrequests are its `object_calls`, if Cloudflare counts a Durable
Object call as one. Each tenant's poll invocation spends its `fetches`, plus any redirect a feed
answers with. The limits these are measured against, and the arithmetic for 30 tenants, are in
ADR-0031.

## 7. Run one digest for each

```bash
scripts/hosted.sh run morning
```

This runs `POST /hosted/tenants/<tenant>/run?period=morning` for each tenant. Each answer is
HTTP 202 with `{"queued": ...}`, the run's row in the registry's queue, dated today in the
tenant's zone. The registry starts the queued runs, at most `max_instances` (12) at once and one
per tenant. Each tenant's container starts with four gateways registered before `start()`: one to
that tenant's database, one that carries its alerts to your webhook, one to its AI allowance, and
one that adds your keys to its model and embedding calls. A start with no internet of its own
(the `run-no-internet` flag, ADR-0118) adds a fifth, for its article pages. A start that gets no
container instance waits in the queue and is started again, up to `MAX_WAITING_STARTS` starts in all (`workers/app/src/run_queue.js`, ADR-0074); after that, the run
is recorded as `failed` and posted to you once. A run of an issue that is
already queued or running answers 409, and a tenant past its daily cap answers 429; neither
queues anything.

Each run reads its RSS from the tenant's own buffer, `articles`, which step 6 and the hourly tick
fill. It does not poll its feeds itself. A run started before any poll finds the buffer empty and
has nothing to digest, which is why step 6 comes first. Each run writes its issue into the
tenant's `digests`, and its digest page and raw page into the tenant's own `hosted_pages`. No
Pages project is touched. A run sends no digest notification itself: it stores its issue's mail in
the tenant's `digest_mails`, which the Worker mails only to a tenant the flag `issue-mail` is on
for (below). These are posted to your webhook,
each on one line `[<tenant>] <headline>` and then its detail in a code block:

- A run that raises reads `Digest run failed: <issue> <zone>`, with the raw error.
- A run that fetches nothing while a feed failed reads `Digest run fetched nothing`.
- A run that stops at its settings, at its wiring, or at a database that answered an error reads
  `Digest run could not start`. This holds for a scheduled, catch-up or manual run.
- From the Worker, a start that failed reads `Digest run could not start`, with the period, the
  date, the run's state and starts, and the error. The queue sends it once it stops trying: at
  once for a start error such as no reader host or no model key (`CLOUDFLARE_AIG_TOKEN` or
  `CLOUDFLARE_ACCOUNT_ID` while an AI Gateway is named, else `ANTHROPIC_API_KEY`), and after the
  thirtieth start that found no free instance, since each one before it goes back in the queue and
  sends nothing (ADR-0074).
- From the Worker, a container that exited non-zero or was killed reads `Digest run stopped
  before it reported`, with its exit code. That covers an OOM kill, or the 15-minute
  inactivity cap. It is not sent when the run already posted why it ended.
- From the Worker, a run whose container reported no stop within 20 minutes reads `Digest run lost:
  no stop report, queued again`, or `Digest run lost on its last start` the fourth
  time the issue's run is lost. It is not sent when the run, or the Worker, already posted why that start ended.

The hourly tick posts these too, each `[<tenant>] <headline>` with the stage and the error's
class, never its message, which is in the Worker's logs under the tenant
([ADR-0070](decisions/0070-the-hosted-tick-alerts-the-operator-on-failure-and-checks-each-day-that-issues-came-out.md)):

- A tenant's poll that threw reads `Tenant's RSS poll failed`, and its tick after the poll
  `Tenant's hourly tick failed`. A tick that could not list the tenants reads
  `[every tenant] Hourly tick could not list the tenants`.
- A poll refused because a migration step failed reads `Tenant's schema migration failed`, with the
  step's id. These repeat at every tick while the fault lasts.
- Once a day, at 06:00 UTC, each tenant with a reader, a schedule and a source that has a digest
  hour from the day before with no ok run reads `Issue due and not published`, listing each
  missing `<date> <period>`.

A reader's mail that was not sent posts `[<tenant>] A reader's mail was not sent`, with the
mail's kind (a sign-in link, an invitation, an export or deletion confirmation link, a
deletion-pending notice, a deletion reminder or the notice that a Google or a Claude account was linked) and the cause: the `MAIL` binding refused the send,
or the Worker has no `MAIL` binding, sender or reader host, so none was attempted. An address
invited with no tenant yet reads `[no tenant yet]`. It names no address, link or token, and the
binding's error code is in the Worker's logs. Every route answers as it did: `/login` the same
either way, an invite 502, an account link 502, and a Google or Claude sign-in that linked an account
signs the reader in all the same. A link the registry declines to issue is no
alert. The same kind, cause and tenant posts once an hour per Worker isolate, so a standing fault
(a missing mail config, which every `/login` meets, or a reminder the tick retries) is one alert an
hour, not one a request or a tick.

Not posted: a tenant whose schedule the tick cannot read, which gets no run; an alert your
webhook refused, a `429` included, which leaves an `operator alert not sent` line; and a dry run.
No tenant's own channel gets an alert: a tenant's run pins its notify targets blank, whatever its
settings rows name (ADR-0040), until a card gives tenants mail.
Allow about five minutes. To watch the Worker side of it:

```bash
scripts/hosted.sh tail
```

Stop it with Ctrl-C. The containers' own output is in Workers Logs (Workers & Pages >
`cyris-hosted` > Logs, *label unverified*). The queue logs `run queued`, `run started`,
`run done`, `run failed`, `run lost` and `run queued again` lines, each with the tenant, the
period and the date. Every line a tenant's container writes starts with
`tenant=<tenant> `, and the egress probe's JSON line has a `tenant` field; a run started with no
internet of its own sends no probe. Search for
`tenant=alpha` to read one tenant's run. Each alert the Worker forwards leaves an `operator alert
sent` line, or `operator alert not sent` with its reason, naming the tenant.

Each run's model calls go through its model gateway, since no container holds a key
([ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)). Once both runs are
done, `scripts/hosted.sh spend` shows each tenant's `llm_usd` above 0, which only a call the
gateway keyed can cost. A call the gateway refused leaves a `model call refused` line in the
Worker's logs with the tenant, the status and the reason. A run of this release makes one only
when it embeds, with vote similarity on or a topic tracked, and the Worker lacks
`CLOUDFLARE_EMBEDDING_API_TOKEN` or `CLOUDFLARE_ACCOUNT_ID`: each embedding batch is then
answered 503 naming the secret, and the run's vote similarity fails while its digest goes on. Set
the secret (step 3). Any other refused call is a container doing what its run does not.

### The issue mail

A hosted issue is mailed to its tenant's readers by the Worker, not the container
([ADR-0081](decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md)). A tenant's
issues are mailed when the Flagship flag `issue-mail` is on for its tenant id
([ADR-0126](decisions/0126-the-issue-mails-audience-is-a-flagship-flag-and-may-reach-the-closed-beta.md)),
so you change who is mailed in the Flagship dashboard, with no deploy: add a tenant id to the flag's
rule, or turn the flag off to stop every mail. A change can take up to about 30 seconds to apply
everywhere (Cloudflare's Flagship docs), and it does not stop a send already under way. With no `FLAGS` binding, no such flag, or an answer that
fails or takes longer than half a second, no tenant is mailed, and nothing retries: an issue whose flag
could not be read is not mailed and makes no `issue_mails` claim (ADR-0099 prefers a missed mail to a
double one). A later run of that issue, which you start, mails it once the flag answers true. Nothing
retries it by itself. A reader who moves their digest hour to later the same day gets another issue,
with a mail of its own (ADR-0131). The owner decided on 2026-12-29 that the mail may go to the closed beta's current readers, eight
tenants beside the owner's own, before Cloudflare answers in writing. The eight were added to the rule on
2026-12-30, before the privacy policy said each issue is mailed, by the owner's later decision of that
day; the policy says so in the text dated 2026-12-31. Mailing every reader still waits for Cloudflare's
written answer. The count is held by your rule in the dashboard, not by code, and the rule is in no backup of ours: keep the list of
tenants elsewhere. The mail goes from `CYRIS_HOSTED_ISSUE_MAIL_FROM` under the
name `CYRIS_HOSTED_ISSUE_MAIL_FROM_NAME`, both in `wrangler.hosted.toml`'s vars, through its own
`ISSUE_MAIL` binding, whose `allowed_sender_addresses` names that address alone. The wizard's
waiting page promises the mail by the same check (`receivesIssueMail` in `hosted_issue_mail.js`),
so it tells only a tenant the flag is on for that an email will come. Its domain must
be onboarded to Email Sending with Email preview off, so Cloudflare keeps no copy of a reader's
issue. An issue is mailed once: the registry's `issue_mails` row for its
date and period is claimed before the first send, so a later run of it sends nothing once the mail
was accepted for a reader or its send may be in progress or was cut off, and only an issue whose
every send failed is mailed by a later run of it
([ADR-0099](decisions/0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)).
An issue mailed before that record existed has none, so a rerun of it mails it once more. The mail
prints nothing
about the run's LLM: no tokens, calls or cost, and no pointer to a provider or key. Each issue
leaves one `issue mail` line in the Worker's logs with the tenant, the issue, the outcome (`sent`,
`failed` with the error's code, or `skipped` with `no_mail_body`, `no_reader`, `no_reader_host`,
`no_sender`, `reader_off`, `deletion_pending` or `already_mailed`), the
milliseconds to read the stored mail and to send each message, and the mail's size in bytes. It
names no address, no token and no unsubscribe URL.

**Changing over from the deploy var to the flag.** The deploy that carries ADR-0126 stops reading the var,
so the tenant it named would silently stop being mailed unless the flag is ready first. In this order:

1. In the Flagship app (section 3, *Feature flags*) create the flag `issue-mail`, a boolean, enabled,
   with false as the value everyone gets and a rule that gives true to the tenant that is mailed now,
   by its tenant id. A disabled flag always answers its default, whatever its rules, so it must be
   enabled. Do this before the deploy, and check that the secret `CYRIS_HOSTED_FLAGSHIP_APP_ID` is set
   in the `production` environment: without it the deploy renders no `FLAGS` binding and no tenant is
   mailed.
2. Deploy, through the release workflow as ever.
3. After that tenant's next issue, run `scripts/hosted.sh issue-mails` (below): its entry for that tenant must
   show that issue's `date` and `period` with `state` `sent`. If it shows an older issue, or no record, the flag did not answer true for it: fix the
   flag before the next step.
4. Delete the secret `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT` from the `production` environment. Nothing
   reads it now; this is the one place outside `docs/decisions/` and the changelog where the old name
   stays.

The closed beta's eight readers were added to the rule on 2026-12-30, before the privacy policy said each
issue is mailed, by the owner's later decision of that day. The policy says so in the text dated
2026-12-31 (`privacy.use_mailed`). The owner's decision of 2026-12-29 relaxed only the wait for
Cloudflare's written answer (ADR-0126), and mailing every reader still waits for that answer.

**The reader turns the mail off from the mail itself**
([ADR-0125](decisions/0125-a-hosted-issue-mails-unsubscribe-token-rides-in-a-url-and-only-turns-the-mail-off.md)).
Each message carries the headers `List-Unsubscribe: <https://READER_HOST/unsubscribe?token=TOKEN>` and
`List-Unsubscribe-Post: List-Unsubscribe=One-Click`, which a mail provider turns into its Unsubscribe
button, and one line with the same URL at the end of its HTML, before the last `</body>`, in the mail template's own
`.wrap` and `.meta` classes so it has the mail's width, font and dim link colour, and at the end of its text, in the language of the
tenant's issues (`digest.output_language`; the interface language does not count). `READER_HOST` is the
Worker's `CYRIS_STORE_HOSTED_READER_HOST`: without it nothing is sent and the outcome is `skipped` with
`no_reader_host`. The token is the tenant's id and an HMAC of the tenant and the address under the
registry's `vote_key`; it holds no address, never expires and is stored nowhere, and it can only turn that
reader's issue mail off. It is in the request URL, so Workers Logs keeps it, which is the exception ADR-0125
makes to ADR-0033. The route is on the reader host alone:

- `GET` and `HEAD /unsubscribe?token=…` change nothing, since a mail scanner opens links. The page says what
  the button does and has one form that posts to the same URL.
- `POST /unsubscribe?token=…` turns that member's mail off, with no cookie, session, `Origin` check or
  form token, because the provider's server sends it (RFC 8058, body `List-Unsubscribe=One-Click`, which
  is ignored). It answers 200 with a page that says the mail is off and to write to the support address
  to turn it back on. Posting it again keeps the first time, in the registry's `members.issue_mail_off_at`.
- A missing, malformed, unknown or revoked token gets the same status and page as a good one and writes
  nothing, so no answer tells whether a tenant or an address exists. Any other method is a 405.

A member whose mail is off is not sent to. When every member is off, the issue is `skipped` with
`reader_off` and no `issue_mails` claim is made, so a later run of that same issue, which you start,
would mail it to a member whose mail is on by then. Nothing else does: the Worker mails an issue only as a
run ends, and a tenant holds one reader, so an invite is refused while it has one and the way to a reader
with the mail on is the revoke and invite below. A tenant restored into a new id (step 11.3) carries no
members, since they are the registry's and not in the tenant's export, so its reader is invited to the new
id and their mail starts on again, whatever it was on the old one.

Stand-ins stay for the beta, named in ADR-0125 and ADR-0126: a failed send is not retried, no daily cap
or alert bounds the sends, the Worker checks neither the mail's size nor its subject, an issue with no
article is mailed in the self-hosted shape, a run recorded `done` when its lease ran out is not mailed, and
the stored mail row is neither deleted after the send nor left out of the export. And a reader cannot turn
the mail back on themselves: you do it by revoking the address and inviting it again,

```bash
scripts/hosted.sh revoke alpha reader@example.net
scripts/hosted.sh invite alpha reader@example.net
```

which makes a new `members` row with the mail on. The revoke also ends everything the address held
on the tenant: its sessions, its unspent sign-in links and its asks, the Google and Claude accounts
linked to it, the tenant's MCP token and every OAuth connection of its AI tools, and it puts the address
on the sign-up deny list, which the invite takes it off. So tell the reader to sign in again and
connect their AI tools again. An old mail's unsubscribe link works again on the new row, since the
token is the same for the same tenant and address.

## 8. Check that each tenant holds only its own rows

```bash
scripts/hosted.sh check
```

This first reads `GET /hosted/spend`, the operator's list of every registered tenant with its
status, so it covers the tenants a reader's first sign-in made, of random ids (ADR-0064), and not
only `alpha` and `bravo`. It takes no argument. Only an `active` tenant is judged. A tenant of any
other status, such as the `paused` copy a restore drill made (step 11.3) or one in
`pending_deletion` or `deleted`, is printed as `SKIP <tenant>: <status>` and cannot fail the check.
So is a test reader's tenant (step 10, read from `GET /hosted/test-accounts`), printed as
`SKIP <tenant>: test tenant`.
It then reads `GET /hosted/tenants/<tenant>/report` for each active tenant, then fetches that
tenant's latest page with the same service token, through `GET /hosted/tenants/<tenant>/page`. That route
answers the page `/` serves the tenant's readers. The reader site itself takes a reader's
session, which the service token is not. Each report has the tenant's
tables with their row counts, its sources, the sources of its stored articles, its
`digest_runs`, its `digests`, the path and SHA-256 of the page its site root serves, and its
`runs`: the registry's last 20 runs of the tenant, each with its period, date, origin, state,
attempts, start and end times, and why it ended, and its `newsletters`, the mail queued at its
address by sender and subject (step 9).
`scripts/hosted_check.py` judges the reports and the pages and prints one line per tenant. It
exits 1 when any tenant fails. A tenant passes when all of these hold:

- its database holds at least one finished, non-dry `ok` run;
- its database holds at least one issue;
- its latest page answered 200;
- the page's `cyris-issue` receipt names the issue the tenant saved last;
- the page's SHA-256 is the one the tenant's own database reports, and not another tenant's.
  The type size the Worker may add to the page is left out of the hash.

Stored articles from a source the tenant no longer has never fail it: the script prints `NOTE
<tenant>: articles from sources it no longer has: ...` and the verdict stays `PASS`. The check
does not judge a leak by source name, because readers remove and share sources, and a source one
reader removed is often one another reader has now (the module docstring of
`scripts/hosted_check.py` says why).

An active tenant with no issue yet (whether or not it has sources) and a page route that answered
404 (`no issue yet`), and no finished run, has nothing to judge (a run still queued or running is
not finished): it is printed as `NOT YET CHECKABLE <tenant>: it has no
issue yet` (or `no sources yet`) and does not fail the check. That is a tenant just made by an
invitation, before onboarding and its first digest. The rest still fails with exit 1: a report or page that could not be fetched
for any other reason, a tenant that kept an issue but whose page answered 404, and a page whose
hash is another tenant's. When the registry lists tenants but none is active, the check prints `no
active tenant to check` and passes. A registry that lists no tenant at all fails with `FAILED
spend: the registry lists no tenant`, since that is a wiped registry or the wrong host, not a
clean deployment. When it lists active tenants but none of their reports came back, the
check prints nothing of the kind and fails.

`PASS alpha: 1 run(s), 1 issue(s), and its latest page is its own newest issue`, and the same for `bravo`, is the milestone: a `NOT YET CHECKABLE` line for either is not. The reports and the pages are tenants'
content, so the script deletes its temporary directory when it ends, however it ends. It prints
the SHA-256 of each page it fetched, as `<hash> <tenant>`. Keep those lines with the result.

A tenant that has no issue yet may still be running, or waiting in the queue: its report's
`runs` says which. Check again a few minutes later. A tenant that kept an issue but has no
finished `ok` run fails, and so does one with no issue whose finished (non-dry) run ended in any
status but `ok`: the line names it, as `no finished ok run (runs: error)`. A report that lacks
`digest_runs` or `digests` is truncated, not empty: it fails as `its report is malformed`. A run that ended in `error` has its reason in
your webhook's alert and in that tenant's Workers Logs. A run the registry recorded as `failed`
has its reason in `runs`. A `lost` row is a run whose container never reported its stop within
20 minutes; the row above it is the same issue, queued again.

The hourly tick also queues each active tenant's run at the hour step 5 scheduled, once its
reader is invited (step 10). A check
after that hour counts two runs, this step's and the tick's, and each is still that tenant's own.
To see each tenant woken at its own hour, run `check` after both tenants' hours have passed. In each report, every
`digest_runs` row's `finished_at` falls a few minutes after one of that tenant's hours, and its
`runs` row for the hour has `origin` `tick` and state `done`. A tenant with one hour has one such
row a day, of period `morning`.

### Reading the pages in a browser

The step-2 Access application must admit no identity but the operator's: the service token, and
your own email if you sign in with a browser. Never add a reader, a tester or a group to it, and
never add one to read a tenant's pages. Access opens no page of the reader host. The Worker also refuses any
sign-in `CYRIS_HOSTED_OPERATORS` does not name (step 3), but the list is a second line, not a
reason to widen the first. An email you add to the list must be one the application admits
already; adding a reader's email to either would give that reader every tenant's data and every
operator route. To read a tenant's pages in a browser, sign in as its reader (step 10). To read one
as the operator, use `GET /hosted/tenants/<tenant>/page`, which serves the same sandboxed page.

### Reading or changing one tenant from the CLI (optional)

A `cyris` command that reads or changes rows can run on one tenant's database. Name the tenant
with `--tenant`, before the command. Each query the command makes goes to
`POST /hosted/tenants/<tenant>/query` on the
hosted Worker's operator host. It signs in with the same service token the script uses. Why it
works this way is
[ADR-0036](decisions/0036-the-operator-reaches-a-tenant-through-an-access-checked-query-route.md).
This needs the Python environment, `uv sync`, once.

```bash
export CYRIS_STORE_HOSTED_OPERATOR_HOST=<operator host>
read -r -p "CF-Access-Client-Id: " CYRIS_ACCESS_CLIENT_ID && export CYRIS_ACCESS_CLIENT_ID
read -rs -p "CF-Access-Client-Secret: " CYRIS_ACCESS_CLIENT_SECRET && echo && export CYRIS_ACCESS_CLIENT_SECRET
uv run cyris --tenant alpha doctor
uv run cyris --tenant alpha sources list
```

`doctor` reports on alpha alone: its sources, settings, model, articles, feed health and last
run. It leaves your own machine's files, Workers and keys out, because the hosted Worker wires a
tenant's run. A command that writes, such as `uv run cyris --tenant alpha articles accept <url>`,
writes into alpha's database and no other.

Seven commands are refused with `--tenant`: `run`, `regenerate`, `llm-compare`,
`articles score`, `ingest`, `promote-sync` and `triage-ui`. The hosted Worker starts and
schedules a tenant's runs and serves its pages. One of these commands, run here, would race the
hourly tick on the tenant's tables, because this machine's run lock is a local file. It would
also spend your own model keys outside the tenant's budget. Each one exits 2 with that reason
before it sends anything. To run a tenant's digest, use step 7's `scripts/hosted.sh run`, which
calls `POST /hosted/tenants/<tenant>/run`.

Export the two values in the shell, as above. A command run from the root of this checkout also
reads `.env`, but only for a name not already set. If `.env` holds production's service token and
you skip the `read` lines, that token is sent instead, and the trial's Access refuses it. The
refusals:

- an empty or malformed tenant id, such as `--tenant ""`, is refused at the option, so the
  command never falls back to your own store;
- without `CYRIS_ACCESS_CLIENT_ID` and `CYRIS_ACCESS_CLIENT_SECRET`, the command stops and names
  them, and nothing is sent;
- a token Access or the Worker refuses stops the command at the first query, with the HTTP
  status and its reason. It is never retried;
- a tenant the registry does not hold is answered 404, as on every other tenant route. A paused
  tenant is still answered.

### The dashboard

Open `https://<operator host>/hosted/dashboard` in a browser, signed in through Access as an
identity `CYRIS_HOSTED_OPERATORS` names. It is one read-only page of what the registry holds: this
UTC month's totals, every tenant with its schedule, newest run (a failed one marked), AI
spend, tokens, runs and container time, then the pending invitations and the waitlist
(`workers/app/src/hosted_dashboard.js`). A test reader's tenant is listed, marked, and counted in no
figure or total (step 10). It opens with the on-time issue rate over 7 and 30 days
(an issue is on time when a run of it finished within 30 minutes of its digest hour, by each tenant's
current schedule on every past day, counted from the registry alone) and a list of the late or
missing issues, then the last 30 days' run health, the reader
counts and the Worker's traffic, then the charts: runs per day, run length, requests per day with
the 5xx marked, wall time and AI cost per month.

The traffic row (requests, 5xx rate, exceptions, wall time p50, p95 and p99, cron runs) is read from
Cloudflare's GraphQL Analytics on each load, with the Worker's secret `CLOUDFLARE_ANALYTICS_TOKEN`
(ADR-0082). Make it in the dashboard (Manage account > Account API tokens) with Account >
Account Analytics > Read and nothing else. Cloudflare scopes that permission to the whole account,
so it can read every Worker's and zone's analytics there, not just `cyris-hosted`'s; keep it for this
Worker alone. `scripts/hosted.sh secrets` sets it, and Enter skips it: the panel then says the
token is not set and the rest of the page is as it was. The Worker's script name is
`wrangler.hosted.toml`'s `CYRIS_HOSTED_WORKER_NAME`, which must equal its `name`. The counts are
Cloudflare's sampled estimates, and a request refused before it reaches the Worker is not in them. The container cost is an estimate from the rates in
`workers/app/src/hosted_dashboard.json`: allocated memory and disk only, no CPU, and no included
usage deducted. It reads no tenant's database. Each load is a row of the audit log.

### The audit log

Every route above and below that reads or changes a tenant, `cyris --tenant`'s queries included,
leaves a row in the registry's audit log first (ADR-0056). List one tenant's rows, oldest first:

```bash
scripts/hosted.sh audit alpha
```

It calls `GET /hosted/tenants/alpha/audit` and prints `{tenant, kept_days, accesses}`. Each access
names the Access identity (your email, or the service token's Client ID), the time `at`, the
`method` and `path` with its query string, and for a `query` its `sql`: the statement's tables
and columns with every literal replaced by `?`, and never its params. A quoted token or a bare word
is kept only when it is shaped as a name, a keyword or a bound parameter, and any other, such as
`ana@example.com`, is masked; but a value written as a single word, quoted or bare, cannot be told
from a column, so `"ana"` and `ana` stay, as the privacy policy says: write a value in single
quotes or as a param. The list also holds the rows of `/hosted/spend`,
`/hosted/dashboard`, `/hosted/backup`, `/hosted/inactive`, `/hosted/issue-mails` and the `/hosted/sign-up` routes, which reach
every tenant, and this read itself. A tenant the registry no longer
holds is listed too. A restore is one row in both lists: the new id it fills (`tenant_id`) and the
tenant whose export it reads (`from_tenant_id`).

**Retention: 400 days** (`AUDIT_KEPT_DAYS`, grade A in `workers/app/src/hosted_audit.js`), a year
of accesses and the longest answer to a reader's request about them. Each new row clears those
older; nothing else removes one. The privacy policy states the period (`privacy.operator`), so a
change to it is a change to the policy (*The privacy policy and terms*). The registry's daily
export carries the log, so a copy also lives `backup_days` in R2, and as long at most on your own
machine (11.5).

### Each tenant's AI spend, and its monthly allowance

The operator pays for every model call, so each tenant has a monthly AI allowance, 2.25 USD
unless you set another. Every run reports what it spent to the registry when it ends, failed or
not. A run that starts with its tenant's month already spent calls no model. It makes the plain
list, and its page says the allowance is used up. Its model gateway, registered when the month
was already spent as the run started, answers any call it made anyway with 402, so the Worker
holds it to the month too ([ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)). A run that passes its allowance
part-way still finishes with its AI. Months are UTC, and every allowance comes back at 00:00 UTC
on the first. An allowance of 0 turns the tenant's AI off: its page says so, and
does not promise the next month. Why it works this way is
[ADR-0038](decisions/0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md).

After step 7, list every tenant's month:

```bash
scripts/hosted.sh spend
scripts/hosted.sh spend 2026-11
```

Each tenant has one entry: its `budget_usd` (`budget_set` is false while it is the default),
`cost_usd` (the sum of `llm_usd`, `embedding_usd` and `clef_usd`), its tokens and `runs`, the
number of runs that reported. A Haiku 5.5 run of about 150 articles costs about 0.017 USD.
`unpriced_tokens` above 0 means a tenant runs a model this release has no rate card for, or that
Workers AI answered some of its embeddings without saying how many neurons they cost; a run whose
`ai_spend` in `digest_runs.summary` has `embedding_tokens_estimated` above 0 on the `workers_ai`
embedder is the second
([ADR-0049](decisions/0049-a-hosted-tenants-embedding-runs-on-the-operators-workers-ai.md)). Those
tokens are charged at the dearest rate card it has, so that tenant's allowance runs out sooner
than its model's real price would make it; add the model's rate to `_PRICES_PER_MTOK` in
`src/cyris/domain/models.py`.

To see whether each tenant's latest issue was mailed, read the registry's `issue_mails`:

```bash
scripts/hosted.sh issue-mails
```

Each registered tenant has one entry, `tenant` and `status`, and the record of its latest issue:
`date`, `period`, `state` (`claimed`, `sent` or `failed`), `reason`, `attempts`, `claimed_at` and
`ended_at`, all null for a tenant that was never mailed. "Latest" is the issue's date and then its
place in the day (morning, evening, third, fourth), not the time of its claim. It holds no address and is
recorded in the audit log like `spend`. An issue not mailed for want of a sender, a mail body or a
reader (`no_sender`, `no_reader_host`, `no_mail_body`, `no_reader`, `reader_off`, `deletion_pending`) leaves no record, so the entry may not be the
latest issue published. Why the record exists:
[ADR-0099](decisions/0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md).

To see a spent month stop the AI, set one tenant's allowance to 0 and run both tenants:

```bash
scripts/hosted.sh budget alpha 0
scripts/hosted.sh run evening
scripts/hosted.sh check
```

Once both runs are `done`, alpha's latest page opens with "AI is turned off for this site" and
has no scores or summaries. A tenant whose allowance is above 0 and spent opens with "This
month's AI allowance is used up" instead. Bravo's page is a normal issue. Alpha's report has a `spend`
entry, its month, with `"spent": true`. Then give alpha its allowance back:

```bash
scripts/hosted.sh budget alpha 2.25
```

A run killed before it could report, for example by running out of memory, is missing from its
month. The run object's alert in your webhook says it stopped.

A run that cannot reach the ledger still runs, with its AI, and sends your webhook one "AI spend
ledger unreachable" alert. Its body says whether the run could not read its allowance, so it was
not held to it, or could not add its spend, so the month's total is short by the `ai_spend` in
its `digest_runs.summary`. Alerts like this on every run mean no tenant is held to its allowance
until the ledger answers.

## 9. Newsletters: the inbound domain and each tenant's address

Each tenant gets a random address, 26 characters of base32 that say nothing about the tenant.
Email Routing on an inbound domain sends every address to `cyris-hosted`, and its
`email()` handler stores each message only in the tenant whose address it came to. A message to
an address no tenant holds is dropped in silence: it is accepted and discarded, and the sender
gets no bounce. So is one to a revoked address, a subaddress, one over 5 MiB, and one to a tenant
whose queue holds 200 messages, none of which a run has held yet (9.3). No sender can tell from the answer whether an address exists. Each
tenant's run reads its own queue, ingests what a newsletter source matches, and deletes it once
the run has stored its articles, so a run that fails before then leaves the mail queued. A
message no source matches waits 8 days for its source to be added (9.3).

### 9.1 Route the inbound domain to the Worker (dashboard)

The owner decided on 2026-11-23 that readers' newsletter addresses are `<random>@readcyris.com`:
a catch-all on the apex `readcyris.com` sends every address of it to `cyris-hosted`
([ADR-0062](decisions/0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md)).
The apex's literal rules for `privacy@`, `support@` and `security@` (step 0) stay: Email Routing
applies the catch-all only to an address no other rule names, so keep those three rules on, and
add a literal rule before giving the apex any other address of its own. Email Routing needs the
zone on the trial account: it cannot run on `*.workers.dev`.

The facts below come from Cloudflare's Email Routing pages as they read on 2026-11-14 (*Email
Routing addresses*, sections *Catch-all rule* and *Configure rules with Wrangler*). They have not
been checked against the trial account. Each label is *(label unverified)*.

1. Email > Email Routing *(label unverified)* on the `readcyris.com` zone: turn Email Routing on,
   and add the MX and TXT records it proposes, if the three contact rules have not already.
2. Routing rules > Catch-all address *(label unverified)*: set the action to Send to a Worker
   *(label unverified)*, choose `cyris-hosted`, and turn the rule on. Deploy the Worker first
   (step 1), since the rule names a deployed Worker.
3. Leave `wrangler.hosted.toml`'s routes alone. Wrangler can write a catch-all only on an apex
   domain (`addresses = ["*@<domain>"]`), and the rule belongs to the zone, not to the Worker.
4. The Worker already knows the domain: `wrangler.hosted.toml`'s `[vars]` set
   `CYRIS_HOSTED_INBOUND_DOMAIN = "readcyris.com"` beside the two hosts, and each reader's Inbox
   (step 10, *The reader's inbox*) writes their whole address with it. It is grade B, graded in
   `workers/app/src/router.js`, and only this Worker reads it; unset, or not a domain, a reader's
   Inbox shows no address and tells them to write to `contacts.support`. The handler does not check it yet: mail to any domain a rule routes
   here still reaches the address's tenant (ADR-0034).

Cloudflare's documentation says a catch-all rule exists only on an apex domain; a subdomain takes
literal rules only, one per address, and a domain holds at most 200 rules
([subdomains](https://developers.cloudflare.com/email-service/configuration/subdomains/),
[limits](https://developers.cloudflare.com/email-service/platform/limits/)). That is why the
addresses are on the apex.

### 9.2 Each tenant's address

A tenant is given its address when the registry creates it, in the same turn that inserts its row
([ADR-0101](decisions/0101-a-hosted-tenant-is-given-its-newsletter-address-when-the-registry-creates-it.md)):
`register` for a tenant the registry does not hold yet (`alpha` and `bravo` among them) and a
reader's first sign-in, which makes their tenant. There is no step to run for a new tenant, and
their waiting page, Settings › Inbox and the tour show the address from their first request.
`register` for a tenant the registry already holds, to pause or resume it, never issues one, so an
address you revoked stays revoked, and a deleted tenant's id is refused and gets none. Tenants
created before this change were given an address by a one-off run of `address rotate` on
2026-12-15; none needs one now.

```bash
scripts/hosted.sh address
```

shows alpha's and bravo's current address as `{"tenant", "address", "created_at"}`, where `address` is the
local part of `<address>@<the inbound domain>`. For an address that leaked:

```bash
scripts/hosted.sh address rotate
```

This runs `POST /hosted/tenants/<tenant>/rotate-address` for `alpha`, then `bravo`. Each answer
is `{"tenant", "address", "created_at", "revoked"}`. A rotation revokes every address the tenant
held before, at once, and issues a new one, so it changes the address of every tenant it runs
for. `scripts/hosted.sh address revoke` revokes it and issues none, and the tenant stays without
one until a rotation. Only the registry holds the map from address to tenant, and no run
container can read it. The answers are printed and their files deleted, so keep the addresses
where you keep the service token.

### 9.3 Check that one issue reaches both tenants' digests, and an unknown address reaches none

1. Give both tenants a newsletter source for the mailbox you will send from. A run ingests an
   issue only for a source whose sender matches:

   ```bash
   scripts/hosted.sh newsletter-source alpha "Test Letter" you@your-mailbox.example
   scripts/hosted.sh newsletter-source bravo "Test Letter" you@your-mailbox.example
   ```

   Each runs `POST /hosted/tenants/<tenant>/newsletter-source?name=&from=`, and a fourth
   argument adds `&homepage=`. Each answer is the source row the tenant now holds: type
   `newsletter`, `email_match` `from:<address>`, lane `read`. A tenant must be seeded first
   (step 5), and a name one of its RSS sources holds is refused.
2. Send one message, from that mailbox, to alpha's address. Send the same message to bravo's
   address separately, as a publisher sends one copy to each subscriber.
3. Send a message to an address of the same domain that you made up, with 26 characters from
   `a`–`z` and `2`–`7`. No bounce comes back: an unknown address is dropped in silence, exactly
   as a delivered message is answered.
4. Run `scripts/hosted.sh check` before either tenant's next run. Whatever it judges, it prints
   each tenant's report as it reads it (and keeps no copy, step 8), and each report's
   `newsletters` lists that tenant's queued messages by sender, subject and when they arrived.
   It never shows the body. Alpha's and bravo's each list the message once, and neither lists
   the one sent to the made-up address. Each tenant's reader sees the same message, its text,
   links and codes included, under Inbox on their settings page (step 10), and no other tenant's.
5. Run `scripts/hosted.sh run morning` (step 7), which queues each tenant's run, and once both
   runs are done (each report's `digest_runs` shows it) run `scripts/hosted.sh check` again. Each
   tenant's report lists `Test Letter` under `stored_articles`, its run's fetch of the message,
   and its `newsletters` no longer lists it. Whether the issue page then shows it is the
   pipeline's own judgement of a `read` source, as for any article.

A tenant's run, at the hours step 5 scheduled or on `scripts/hosted.sh run`, deletes the messages its
sources matched. It leaves a message no source matches for 8 days from its arrival, then
deletes it, so a source added within those days still gets its issue. The report shows such a
message's `held_at`, when a run first left it queued. A queue of 200 makes room for new mail by
evicting the oldest held message. A sender's case does not matter: `Letter@News.example` matches
a source added as `letter@news.example`. To keep a tenant's queue
for longer, pause it (step 5). A paused tenant still takes mail.

### 9.4 Measure a Gmail filter forward's DMARC result

A reader who already gets a newsletter in Gmail can forward it with a filter instead of
subscribing again. Whether that forward passes DMARC decides whether the handler can later
require a pass, so measure it once:

1. Pause alpha, so that no run acks what arrives:
   `scripts/hosted.sh register alpha paused`.
2. In Gmail, Settings > Forwarding and POP/IMAP > Add a forwarding address *(label unverified)*:
   enter alpha's address. Gmail sends a confirmation to it.
3. Signed in as alpha's reader, open Inbox on `READER_URL/settings#inbox`: the confirmation from
   `forwarding-noreply@google.com` is listed with its code under *Codes in this mail*. Enter that
   code in Gmail. (`scripts/hosted.sh check` skips a paused alpha, so read its report with
   `GET /hosted/tenants/alpha/report`; the code is in the message's subject.)
4. Create a filter for one newsletter you receive, with the action Forward it to *(label
   unverified)* alpha's address.
5. Run `scripts/hosted.sh tail`, and wait for the next issue of that newsletter, or have its
   sender send one. The handler logs one line, `inbound stored`, with `tenant` and `verdicts`: the
   `spf`, `dkim` and `dmarc` verdicts from Cloudflare's own `Authentication-Results` header.
   The handler reads only the topmost such header, and only when its authserv-id is
   `mx.cloudflare.net`. `verdicts: null` means Cloudflare's header was not on top. Workers Logs
   keeps the line, so a query for `inbound stored` finds every earlier forward's verdicts too.
6. Record the `dmarc` verdict, the newsletter's sending domain and the date below, in a docs
   commit. Then resume alpha with `scripts/hosted.sh register alpha active`.

Recorded verdicts:

- 2026-12-06: a newsletter sent through Mailchimp (From domain `mailchimpapp.com`), forwarded by
  a Gmail filter to alpha and bravo: `dmarc=pass`, `dkim=pass`, `spf=none` on both. The envelope
  sender was Gmail's forwarding address, so the pass rests on the newsletter's own DKIM signature.

The handler logs the verdicts and does not act on them yet. A reader does steps 2 to 4 alone, with
the address, and the link or code, their Inbox shows (step 10, *The reader's inbox*); `/help` tells them how.

## 10. Invite a reader and check the sign-in

Only the operator puts an address on a tenant's invite list. An address belongs to one tenant,
and a tenant has one reader, so its list holds one address (ADR-0060). While sign-up is open, a
newcomer can also sign up at `READER_URL/login` without an invitation, up to a cap you set
(*Opening and closing sign-up*, below; ADR-0111); until you set one, only an invited address signs
in. Invite an address you can read, from step 0's external inbox:

```bash
scripts/hosted.sh invite alpha reader@example.net
```

This runs `POST /hosted/tenants/alpha/invite` with the address in a JSON body, so it is in no
URL. The answer is the address's row and `mail`: `{"sent": true, ...}` when the invitation went.
It answers 502 and names what is missing when the Worker has no `MAIL` binding, no
`CYRIS_HOSTED_MAIL_FROM` or no `CYRIS_STORE_HOSTED_READER_HOST`, or with the Email Service's error
code when the send was refused. `E_RECIPIENT_NOT_ALLOWED` there means that no sending domain is
onboarded yet. Either way the address stays on the list, and the operator's webhook gets a `A reader's mail was not sent` alert, `[no tenant yet]` for an address invited with no tenant. It answers 409 when the tenant already
has a reader: to change a reader's address, `revoke` the old one first, which ends its sessions,
then invite the new one to the same tenant, `scripts/hosted.sh invite alpha new@example.net`. The
one-argument `invite new@example.net` makes the new address a tenant of its own instead, and leaves
the old one with no reader: the tick still polls a tenant with no reader but queues none of its
runs, so it starts no container until a reader is invited to it, and `delete-tenant` removes it
for good.

### Signing in with Google

Only with the Google client set (section 3). In a browser signed in to a Google account:

1. Ask for a link at `READER_URL/login` as alpha's reader and open it: the page shows Sign in with
   Cyris and Continue with Google. Press Continue with Google and choose the account at Google: back on the
   reader host, a page names alpha's reader's address and asks Link and sign in or Don't link.
   Press Don't link: nothing is linked, and the link in the mail still signs in. Open it again,
   choose Google again, and press Link and sign in: you land on `READER_URL/`, signed in to alpha,
   and the link is spent. Alpha's reader's inbox gets a mail saying a Google account was linked to
   their cyris sign-in, with the time in UTC, a link to `READER_URL/settings#account` and the
   support address.
2. Sign out, then press Continue with Google at `READER_URL/login`: you are signed in to alpha
   with no mail.
3. In a private window, Continue with Google at `READER_URL/login` with a Google account no link
   bound: the page says to sign in once with a mailed link and choose Google there, and no
   session is set.
4. An invitation's link works the same: Continue with Google, then Link and sign in, makes the new
   reader's tenant, as Sign in does.
5. Open bravo's reader's link and Continue with Google with the account step 1 linked to alpha's
   reader: the page says the account is linked to a different cyris address, and bravo's link is
   still unspent.
6. Signed in as alpha's reader, open `READER_URL/settings#account`: `Google sign-in` says a Google
   account is linked, with `Unlink Google account`. Press it: the line says none is linked, you
   are still signed in, and Continue with Google at `/login` in a private window gets the page
   that says to sign in with a mailed link first.
7. Back on the settings page, press `Continue with Google` and choose the same account at Google:
   you are back on Account, with a notice that it is linked, and no confirm page came between;
   the address gets the same mail as in step 1. Open a new mailed link and Continue with Google
   with the same account: you are signed in with no question, and no second mail comes.
   Do the same as bravo's reader from bravo's settings page with that account: the notice says it is already linked to a
   different cyris address, and nothing changes.
8. `scripts/hosted.sh revoke alpha reader@example.net` removes the bound account with the address:
   after an invite again, Continue with Google at `/login` signs no one in until a link binds it.
9. On a Worker without the Google client, Account shows no `Google sign-in` field.

### Signing in with Claude

Only with the Claude client set (section 3), in a browser signed in to a Claude account that is one
of the app's test users, until Anthropic marks the app Active:

1. Open `READER_URL/login` in a browser with no cookie: Continue with
   Claude is drawn, in Claude's own button with its logo, dark or light as the system's shade is, under the mail button (and under
   Continue with Google, if Google is set), each the card's width.
2. Ask for a link as alpha's reader and open it: the page shows Sign in with Cyris, Continue with Claude and the
   terms and privacy sentence. Press Continue with Claude and approve at Claude: back on the reader
   host, a page names alpha's reader's address and asks Link and sign in or Don't link. Press Link
   and sign in: you land on `READER_URL/`, signed in to alpha, and the link is spent. Alpha's
   reader's inbox gets a mail saying a Claude account was linked.
3. Sign out, then press Continue with Claude at `READER_URL/login`: you are signed in to alpha with
   no mail. In a private window, a Claude account no link bound is told to sign in once with a
   mailed link and choose Claude there, and no session is set.
4. Open `READER_URL/settings#account`: `Claude sign-in` names the address and says a Claude account
   is linked, with `Unlink Claude account`; press it, and the line says none is linked, you are still
   signed in and `Link your Claude account` is there. Press it and approve: you are back on Account
   with a notice that it is linked, and the address gets the mail.
5. Ask to delete the account from Account, and open the mailed link and confirm: Continue with
   Claude at `/login` now signs no one in, and a link pressed in that state cannot bind Claude. Cancel
   the deletion: Claude is still not linked until it is linked again.
6. On a Worker without the Claude client, `/login` draws no button and Account shows no `Claude
   sign-in` field.

### A new reader, invited by address alone

A new reader needs no tenant of yours first. Invite their address alone:

```bash
scripts/hosted.sh invite reader@example.net
```

This runs `POST /hosted/invite` with the address in a JSON body and mails the same invitation,
answering as the tenant's invite does, with a `tenant_id` of `null`.

Both invite routes mail the invitation, which is worded apart from the link a reader asks for at
`READER_URL/login` (`workers/app/src/hosted_sign_in_mail.js`). Its subject is `sign_in.invite_subject`
of `src/cyris/locales/en.json`. It says it comes from the cyris hosted beta, what cyris does,
that the beta is free and may be unstable while features change (as `terms.beta` says), then gives the `Sign in to cyris` button and its link, says the link works once within 3 days and
that a new one is asked for at `READER_URL/login` with the same address, and ends with links to
`/help`, `/privacy` and `/terms`. It has no line telling the reader to ignore a mail they did not
ask for. A reader's own ask keeps the sign-in mail's words. Each mail is sent as a plain-text part
and an HTML part that say the same thing. The HTML is light, and dark in a client that asks for dark,
and loads no image, font or script. Both are in English, as the sign-in pages are: no tenant's language
is readable before sign-in. The zh-Hant catalog words them too, for when a rule picks it. The link,
its single use and who may be mailed are the same for both (ADR-0033); the invitation's link lasts 3 days, a reader's own ask 15 minutes (ADR-0079). It registers no tenant and
touches no database: the address waits on the invite list, `scripts/hosted.sh invites` lists it,
and `scripts/hosted.sh revoke-invite reader@example.net` takes it off with every link mailed to it,
before it signs in. None of the three reaches a tenant's data, so, like the waitlist's routes, none
is in the audit log.

The reader's first sign-in makes their tenant
([ADR-0064](decisions/0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)): an id of
12 random lowercase base32 characters, drawn from nothing of theirs, registered `active`, with
their address its one reader. Their tenant is set up before the sign-in sends them on: both
schemas, every versioned step recorded, the starting settings the seed writes with no source, and
the seed's one hour, spread by the id, in UTC, until the reader picks theirs. Workers Logs shows `tenant made at its reader's first sign-in` with the id, which
every tenant route then takes as it takes `alpha`. Every later link of that address, and an
invitation sent again, opens the same tenant. Each sign-in sets the tenant up again and changes
nothing it holds, so a setup cut short, which logs `tenant not set up`, is finished at the
reader's next sign-in. Every reader's sign-in does this, `alpha`'s and `bravo`'s too: a tenant you
seeded holds all of it already, but one whose reader you invited before step 5's seed gets the
starting settings and the seed's hour at that reader's first sign-in. If the first sign-in draws no
free id in eight tries, as good as never at 60 bits, its link is spent and no tenant is made; the
reader asks for another at `READER_URL/login`. An address that already reads a tenant is mailed a link to that tenant and
makes none. While the tenant has no source, it waits for onboarding: the tick polls it, logs
`waiting for onboarding: no source, so no run is queued` and starts no container for it.

Then check each of these, and keep the result:

1. The invitation reaches the external inbox, which is not a verified address of the account.
   Look in its spam folder too. Its subject is `Your invitation to the cyris hosted beta`,
   and the mail shows a `Sign in to cyris` button, in the inbox's light or dark look, with the same words as
   its plain-text part. Its link is `READER_URL/login/confirm#<token>`; the token after
   `#` never reaches the Worker in a URL.
2. Opening the link shows, above a Sign in button (`Sign in with Cyris` with Google sign-in on), the
   line `This link signs you in to the digest of <the invited address>.` and the words to check
   that it is your address; no button shows before that line (ADR-0116). Opening it does not
   spend it. Pressing Sign in lands on `READER_URL/`, a URL with no
   token and no tenant, and shows alpha's latest issue: the page's `cyris-issue` receipt names the
   issue `scripts/hosted.sh check` passed for alpha.
3. Opening the mail's link a second time says the link has expired or has already been used, and
   shows no Sign in button. A link a reader asked for expires after 15 minutes in any case, the invitation's after 3 days.
4. In the same browser, `READER_URL/t/alpha/`, `READER_URL/t/bravo/` and `READER_URL/index.html`
   answer `{"error":"not found"}`: no URL names a tenant, and the files' own names are no URL.
   Click every link of alpha's pages that stays on the site, and check that each opens alpha's own
   page with no `/t/` and no tenant in its address:
   - on the latest issue at `/`: the issue bar's Digest (`/<YYYYMMDD>-<n>`, where `n` is 1 for a
     morning issue, 2 for an evening one, and 3 or 4 for a further one) and All articles (`/<YYYYMMDD>-<n>-raw`), the brand
     and Archive (`/issues`), Settings (`/settings`), Feedback (a `mailto:` link, below), Sign out (`/logout`), and the tab's icon
     (`/favicon.svg`);
   - on the raw page: Digest back to its issue, and the same site bar;
   - on the archive at `/issues`: each row's Digest and All articles, and the headline card's;
   - on the settings page: the brand and Archive (`/issues`) and the tab's icon.
   Then sign in as bravo's reader in another browser: the same URLs show bravo's own pages.
5. With sign-up closed (`scripts/hosted.sh sign-up` answers `"open": false`),
   `READER_URL/login` with an address that is on no list answers as it does for a listed one,
   and no mail arrives.
6. In Workers Logs, open the invocation record of one request for alpha's `/` *(label unverified)*.
   Note whether it shows the request's `Cookie` header. Cloudflare's documentation does not
   say, and ADR-0033 needs the answer: if the header is shown in full, the session token is in
   the logs.
7. In a private window, with no session, `READER_URL/privacy` and `READER_URL/terms` open: the
   privacy policy and terms, the Traditional Chinese text first and the English after it. The
   sign-in page links both, and the invitation ends with links to `/help`, `/privacy` and `/terms`
   on `READER_URL`, and the sign-in mail with the last two.
   `READER_URL/help` opens the same way: how to subscribe to a newsletter, forward from Gmail, add a
   feed, vote, when issues come out, `contacts.support`, and a `Send feedback` section. The sign-in
   page and the three pages' site bar link it.
   Every page of a signed-in reader, an issue, its raw page, the archive, Settings, the wizard and
   the page of a pending deletion, has the `site.feedback` link in its site bar before `Sign out`, in the
   tenant's language; it opens a mail to `contacts.support` whose subject and body are the
   `feedback.*` keys of `src/cyris/locales/en.json`, laid out by `feedbackTemplate` in
   `workers/app/src/hosted_feedback.js`, with the reader's own address, the page's address and the time
   it was served (in the tenant's time zone, else UTC, the zone named) filled, and the description of the
   problem last. On `/help`, `/privacy` and `/terms` the site bar, its Feedback link and the mail it opens
   are in the signed-in tenant's language with the reader's address filled, and the bar holds Help, Privacy,
   Terms, Archive, Settings, Feedback and Sign out, with no Sign in; in a private window with
   no session they follow the browser's `Accept-Language` (a tag that reaches Traditional Chinese, such as
   `zh-TW`, `zh-Hant` or `zh-HK`, gives it, any other or none gives English) and leave the address blank. The pages' bilingual body is unchanged.
8. `OPERATOR_URL/login`, `OPERATOR_URL/` and `OPERATOR_URL/issues` answer 404 behind the Access
   sign-in, and set no cookie: the operator host serves no reader's page.
9. Sign out, then open an older issue's URL, `READER_URL/<YYYYMMDD>-<n>`: it goes to
   `READER_URL/login?next=...`. Ask for a link there; the mail's link carries `?next=` before its
   `#`, and pressing Sign in lands on that issue, not on `/`. `READER_URL/login?next=//example.com`
   and `READER_URL/login?next=https://example.com/` sign in to `READER_URL/`. A reply to the
   sign-in mail is addressed to `support@readcyris.com`.
10. Open `READER_URL/settings` as alpha's reader and leave the tab open. In another tab of the
    same browser, sign out at `READER_URL/logout` and sign in as bravo's reader. Back in the first
    tab, change the style and save: the save is refused with `This page was opened for an earlier
    sign-in. Reload it, then save again.`, and neither tenant's settings change. Reloaded, the
    page is bravo's and saves.

`scripts/hosted.sh members alpha` lists alpha's addresses, each with its live session count.
`scripts/hosted.sh revoke alpha reader@example.net` takes an address off the list. Its sessions
end at their next request, and any unspent link stops working, and the address goes on the sign-up
deny list (*Opening and closing sign-up*, below), so it cannot sign itself up again. A reader signs out at
`READER_URL/logout`. A reader whose session has expired, after 14 days, asks for a new link at
`READER_URL/login`. A reader's asks are capped: one address gets at most one link a minute and
three an hour, and one tenant ten a day. No cap is shared between tenants, so asking in the names
of any number of readers holds those readers only (ADR-0060). When a reader says no link came, look
in the Worker's logs for `sign-in mail held`: it names which cap was reached, `address` or
`tenant`. Someone else asking in a reader's name can hold that reader until an hour after the
asking stops, or, past ten asks in a day, until the first of them is a day old, so re-invite
them: `scripts/hosted.sh invite alpha reader@example.net` mails a link at once, whatever the
caps, and needs no revoke.

The vote buttons show on a page served to a signed-in reader, and a vote lands in that
tenant's own `hosted_votes` table and no one else's, through a token the Worker put in the page
(ADR-0039): a page is sandboxed, so its scripts have no cookie and no origin of their own
(ADR-0033). The token ends 12 hours after the page view that made it, so a page left open longer
shows a "reload the page" message at its next vote, not the signed-out one, while the session
lives on, and a reload mends it. The vote is applied by the
tenant's next run, not at once. A reloaded page shows it either way: the Worker serves the votes cast
on a page's stories with it (ADR-0130), to a page rendered since then. To check a trial tenant, vote once as its reader on a digest page, then read the tenant's report
as the operator (`GET /hosted/tenants/alpha/report` with the service token): its tables list
`hosted_votes` with one row, and after the tenant's next run, which applies the vote and deletes
the row, zero rows. *Unverified in a browser:* that the page's `fetch` passes the route's preflight and
the buttons appear; look in the browser's console for a blocked request if they do not.

An issue page opened by a signed-in reader also writes one row of the tenant's `reading_views`
(the latest issue and an issue by its URL only; not the archive, a raw page, a HEAD or the
operator's copy), and the page beacons its reading to `POST /api/read` as it is hidden or
closed, which raises that row. `visible_ms` is the time the page was visible and its reader had not
been quiet for five minutes (the fifth minute of a quiet stretch is counted, the rest is not, and the
next scroll, key, pointer or touch starts the count again; coming back to a tab is not an input).
`clicks` is the number of distinct external links opened from the issue's own `<main>`, by click or
middle click, in the topic dialogs too; the addresses stay in the page and only the count is sent.
`layers` holds `stories`, `topics` and `glance`, each with `reached` (the layer was shown) and
`finished` (the window's bottom reached the layer's bottom while it was shown; leaving by Skip, the
N key or a link to a later layer is not finishing, and neither is a Back, which shows the previous layer
with the window already at its bottom: that showing tells no finish, and a showing from above
does once its bottom is reached), and the row keeps the union of what it is sent.
A `get_digest` over MCP that answers an issue writes one row of channel `mcp` in the same table, copied
from that issue's `digests` row, with the Worker's clock as `opened_at` and `visible_ms`, `clicks` and
`layers` left at 0, 0 and `{}`; a call that answers none (an error, no issue as of the time, a token that
opens nothing, a paused or pending-deletion tenant) and every other MCP tool and method write none, and a row
that cannot be written leaves the MCP answer exactly as it would be without the record. A tenant has at
most one row of channel `mcp` for the same issue in the same UTC day, judged in the statement that
writes it: a second `get_digest` of that issue that day answers as before and writes nothing. A tenant
has at most 50 rows of channel `page` a UTC day: past that the page is served as ever,
with no `cyris-view` tag, and reports nothing (a reader's cookie reloading a page cannot make the
table, and so the backup and the export, grow without bound).
A tenant seeded before the table existed gets it at its next wake or hourly poll. A row that
cannot be written leaves the page as it was, with no `cyris-view` tag, and the page then sends
nothing. To check a trial tenant, open its latest issue as its reader, close the tab, and read
the report: `reading_views` lists one row. *Unverified in a browser:* that Chrome, Firefox and
Safari each deliver the beacon from a sandboxed page, which needs a deployed hosted Worker.

### A test reader, with no mailbox

An agent or an end-to-end test reads no mailbox, so it makes a reader of its own
([ADR-0128](decisions/0128-the-operator-is-handed-a-test-readers-sign-in-link.md)):

```bash
scripts/hosted.sh test-account
```

This runs `POST /hosted/test-account`, which takes no address and sends no mail. It answers
`{"email": ..., "link": ..., "expires_at": ...}`: an address the Worker made,
`e2e-<12 characters>@test.cyris.invalid`, and its sign-in link,
`READER_URL/login/confirm#<token>`. Open the link and press Sign in, as a reader does. It works
once, within 15 minutes, and until then whoever holds it can use it. The first sign-in makes the
address's tenant, as above.

That tenant is a test tenant
([ADR-0129](decisions/0129-a-test-tenant-is-left-out-of-the-counts-and-the-schedule-and-expires.md)):

- it takes no place under the sign-up cap, and is in none of the dashboard's figures or totals; the
  dashboard's tables list it, marked `(test)`;
- the hourly tick neither polls it nor queues a run, and the daily check expects no issue of it. It
  runs what you start: the onboarding's first issue, or the operator's `run` route, with `poll`
  before it to fill its buffer;
- no issue mail is sent to it, whatever the `issue-mail` flag says;
- more than 24 hours after the account was made, the next hourly tick deletes it, with an audit log
  row under `system:hourly-tick`, once no run of it is starting or running. An address that never
  signed in loses its invitation and links then.

Its AI spend is in `spend`, and the daily backup takes it, as any tenant. List the test accounts,
each with its tenant and that tenant's status (`null` before the first sign-in), oldest first:

```bash
scripts/hosted.sh test-accounts
```

To delete one sooner, `scripts/hosted.sh delete-tenant TENANT`.

### Opening and closing sign-up

Sign-up lets an address on no list sign up at `READER_URL/login` on its own, up to a cap on
tenants you set ([ADR-0111](decisions/0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md)).
The cap is operator state in the registry, like a tenant's AI allowance: set at runtime, with no
deploy, and no reader sees or sets it. Unset or 0, sign-up is closed and every sign-in is as above:
only an invited address signs in. Before you open it, turn on the bot check (step 3), as below. Read
it:

```bash
scripts/hosted.sh sign-up
```

This runs `GET /hosted/sign-up` and answers `{"cap": 0, "tenants": 3, "open": false, "full":
false}`: `tenants` is every tenant that is not deleted, however it was made, paused and pending
deletions included, but no test reader's (above), `open` whether the cap is above 0, and `full` whether it is open and `tenants`
has reached it. Open sign-up for 50 readers, raise it to 100 later, or close it:

```bash
scripts/hosted.sh sign-up 50
scripts/hosted.sh sign-up 100
scripts/hosted.sh sign-up 0
```

Each runs `POST /hosted/sign-up?cap=N` and answers the same object after the change. A cap that is
not a whole number is refused 400 and changes nothing. A cap below the tenants you hold deletes
none; it only stops new sign-ups. Both requests, the read too, are in the audit log with no tenant,
written before the route acts (`scripts/hosted.sh audit <any tenant>` lists them with the other
routes that reach every tenant).

While sign-up is open and below the cap, an address on no list that asks at `READER_URL/login` is
mailed the ordinary sign-in link, held to the same caps on asking as any address. The address goes
on no list: `scripts/hosted.sh invites` and the dashboard's invitations still list only your own,
and the link is marked a self sign-up in the registry's `invites.self_sign_up`. Its first sign-in
makes the reader's tenant as an invitation's does (a random id, onboarding). The cap is checked
again at that moment: if it filled since, or you closed sign-up, the link is spent, no tenant is
made, and the page says no new sign-ups are being taken and links the waitlist. Your invitations, by either invite
route, ignore the cap, and always make their tenant.

An address you take off the service, with `scripts/hosted.sh revoke TENANT EMAIL` or
`scripts/hosted.sh revoke-invite EMAIL`, goes on the registry's deny list: while sign-up is open it
asks at `READER_URL/login` as anyone does and gets the same page, but no link and no mail. Inviting
it again, by either invite, takes it off. A reader who deletes their own account, and a tenant you
delete, put nothing on it. List it, or take an address off it without inviting it (when the person
asks, as the privacy policy promises):

```bash
scripts/hosted.sh sign-up-denied
scripts/hosted.sh sign-up-denied remove reader@example.net
```

These run `GET /hosted/sign-up/denied` and `POST /hosted/sign-up/denied/remove` with the address in
a JSON body; the removal answers `{"allowed": ...}`, or 404 for an address not on the list. Both are
in the audit log with no tenant.

At the cap, `READER_URL/login` says new sign-ups are full and links the landing page's waitlist,
`https://CYRIS_HOSTED_LANDING_HOST/#waitlist` (`wrangler.hosted.toml`'s vars), and a member still
asks for a link with the same form. A newcomer's ask is answered with the same page as any other,
and mails nothing. If the registry cannot be read for the sign-up state, `READER_URL/login` is drawn
without the notice and Workers Logs shows `sign-up state not read; /login drawn as not full`.

A self sign-up's ask comes by two paths (ADR-0112). One is `POST /login`, behind the sign-in
form's Turnstile check. The other is the landing page's form, `POST /waitlist`: while sign-up is
open and not full, it answers `{"ok": true, "signed_up": true}` at once whatever the address, and
after the answer asks the same mailer for a link, joining the waitlist instead if the registry
answers "not invited" or no link could be mailed. That path is behind the waitlist widget and the waitlist's caps,
`WAITLIST_IP_HOURLY_CAP` (5 an hour for a client address) and `WAITLIST_DAILY_CAP` (500 a day for
all), and every attempt counts against them, so a burst of sign-ups can use up the day's budget
and make `/waitlist` answer `rate_limited` to the waitlist's own visitors. When sign-up is closed
or full the form joins the waitlist as before and mails nothing. A link held back (one mailed a
moment ago, a cap on asking) or a mail that failed is logged without the address and does not
change the form's answer; a failed mail raises the usual mail alert.

**Turn the bot checks on before you open sign-up** (*Bot check on the email sign-in form*, step 3,
and the waitlist's, *Waitlist*). The caps on asking hold each address to three links an hour and
ten a day, but nothing in them bounds how many new addresses one person asks for; the Turnstile
checks do, since `POST /login` and `POST /waitlist` each run theirs before any link is issued, a
self sign-up's included. Without them, someone asking in many addresses' names makes the Worker
mail each of them. Even with them, if Workers Logs or the Email Service's usage shows a burst of
sign-in mail, close sign-up with `scripts/hosted.sh sign-up 0` until it stops.

To check it on the trial: with sign-up closed, check item 5 above. Set the cap to one above
`tenants`, ask for a link with a new address you can read, and open it: you land on the onboarding
wizard of a new tenant, and `scripts/hosted.sh sign-up` answers `"full": true`. Then
`READER_URL/login` shows the full notice and its waitlist link, another new address asking gets no
mail, and alpha's reader asking still does. Do the same from the landing page's form: with room,
a new address you can read gets the sign-in mail and the form says to check the inbox; when full,
it says it joined the waitlist, mails nothing, and the waitlist lists the address.

### Reading how issues are read

The policy tells a reader that you query the reading record of each issue routinely
(`privacy.operator`, ADR-0077). Do it with the fixed statements below and no others, each sent as
`POST /hosted/tenants/<id>/query` with `{"sql": "<the statement>"}`, once for each tenant (the
route answers one tenant's object, as *Reading or changing one tenant from the CLI* above). Each is
a single read-only `SELECT` over `reading_views`, and each groups by `channel`: `page` is a reader's
browser, `mcp` the reader's AI tool, and the two are never added up, because an agent's read says
the issue was fetched and not that anyone saw it. The table holds no address of an article or a
link, no IP address and no device, so no statement can ask for one; do not add a statement that
joins a row to a reader.

When an issue was opened, by hour of the day. `opened_at` is UTC, so as written the hour is UTC;
to read it on the tenant's own clock, put the tenant's UTC offset in the modifier, `'+8 hours'` for
UTC+8, `'-5 hours'` for UTC-5, `'+5 hours', '+30 minutes'` for UTC+5:30 (the tenant's zone is in its
registry row, `timezone`). The offset is one number for every row, so a zone that changes its clocks
needs the statement run once for each offset, over the rows of its own dates (add
`WHERE opened_at >= '<from>' AND opened_at < '<until>'`):

```sql
SELECT channel, strftime('%H', opened_at, '+0 hours') AS hour, count(*) AS opens
FROM reading_views GROUP BY channel, hour ORDER BY channel, hour
```

How long after the issue was made it was opened (`issue_saved_at` is the save the reader saw):

```sql
SELECT channel, issue_date, issue_period, count(*) AS opens,
       round(min(julianday(opened_at) - julianday(issue_saved_at)) * 24, 1) AS first_open_hours,
       round(avg(julianday(opened_at) - julianday(issue_saved_at)) * 24, 1) AS mean_open_hours
FROM reading_views GROUP BY channel, issue_date, issue_period
ORDER BY issue_date DESC, issue_period, channel
```

How long it was read (`visible_ms` is the time the page was in the foreground, and is 0 for a row
that never reported, an `mcp` row and an issue rendered before the page could report; leave those
out):

```sql
SELECT channel, issue_date, issue_period, count(*) AS reported_opens,
       round(avg(visible_ms) / 1000.0, 1) AS mean_seconds, round(max(visible_ms) / 1000.0, 1) AS max_seconds
FROM reading_views WHERE visible_ms > 0 GROUP BY channel, issue_date, issue_period
ORDER BY issue_date DESC, issue_period, channel
```

How many links were opened. A row that never reported back has `updated_at` equal to `opened_at`, and
its 0 clicks mean nothing was heard, not that none were made, so it is left out of the denominator as
in the two statements above and below:

```sql
SELECT channel, issue_date, issue_period, count(*) AS reported_opens, sum(clicks) AS clicks,
       round(avg(clicks), 2) AS clicks_per_reported_open
FROM reading_views WHERE updated_at != opened_at GROUP BY channel, issue_date, issue_period
ORDER BY issue_date DESC, issue_period, channel
```

How far down it was read, as the share of reporting opens that reached and finished each layer.
`layers` is a JSON object with the keys `stories`, `topics` and `glance`, each holding `reached` and
`finished`; a row with `{}` reported none, so it is left out of the denominator:

```sql
SELECT channel, count(*) AS reporting_opens,
       round(avg(coalesce(json_extract(layers, '$.stories.reached'), 0)), 3) AS stories_reached,
       round(avg(coalesce(json_extract(layers, '$.stories.finished'), 0)), 3) AS stories_finished,
       round(avg(coalesce(json_extract(layers, '$.topics.reached'), 0)), 3) AS topics_reached,
       round(avg(coalesce(json_extract(layers, '$.topics.finished'), 0)), 3) AS topics_finished,
       round(avg(coalesce(json_extract(layers, '$.glance.reached'), 0)), 3) AS glance_reached,
       round(avg(coalesce(json_extract(layers, '$.glance.finished'), 0)), 3) AS glance_finished
FROM reading_views WHERE layers != '{}' GROUP BY channel ORDER BY channel
```

An issue published before the page could report has its opening row and nothing else (ADR-0077),
so its figures for time, clicks and layers are not comparable with a later issue's. Each query is
recorded by its shape in the audit log like any `/query` (*The audit log*).

### The privacy policy and terms

`/privacy` and `/terms` are the Worker's own pages, read by anyone before signing in
(`workers/app/src/hosted_legal.js`). The Traditional Chinese text is the authoritative one, and the
English a translation. What they say is what this deployment does, each recipient named by its
category and never by its provider, product or model, except Google and Claude, which the sign-in's
Continue with Google and Continue with Claude buttons name already (ADR-0103, ADR-0105): what it
keeps of a reader, how they read each issue and the Google and Claude subject ids of the accounts
they linked included, that the cloud host
keeps it, that a language model receives the articles' text for the summaries, that an embedding model
receives article titles at each run while a reader has vote similarity on and whenever you run
`vote-sim`, `topic-sim` or `embed-compare` with `--tenant`, that a failed run's alert reaches you
through a message notification service, that what services outside cyris received is retained outside
your control, that you may look at a tenant only for support, an incident or abuse, and query its reading record routinely, that an export
lives `backup_days` days in the cloud host's storage, and that its copy on your own computer is on
an encrypted disk and deleted by the `backup_days`th day after its date (11.5), and that Google learns a
reader signed in when they choose Continue with Google, and that Anthropic learns it when they choose
Continue with Claude, and that a Claude link is deleted at once when a reader confirms a deletion
and is not in the backups. The categories are this deployment's Cloudflare, Anthropic, Workers AI
and Discord webhook, and the Google and Claude sign-ins, which are named as themselves. So a change to any of those changes the pages: the
wording is in the UI catalogs (`privacy.*`, `terms.*`, `legal.*`, each with its zh-Hant entry), and the
contacts, the date, the retention periods and your deadlines are in `workers/app/src/hosted_legal.json`.
Change its `updated` with the text.

The sentence on a reader's own AI tool (`privacy.recipient_mcp`) names what that tool can get over
`/mcp`: the issues and the sources, and, when it is allowed to, the newsletter address and the steps
to forward to it (`get_forwarding_setup`, ADR-0124), all of which goes on to the language model the
tool uses. The address part was added on 2026-12-25 with no mail, while the flag
`mcp-forwarding-setup` was off for every reader, so no reader's tool got the address. Before you turn
the flag on for readers, decide whether that change is one to mail them `notice_days` ahead, as the
promise below says.

The sentence on what is kept about a reader's account (`privacy.kept_account`) also names whether
and when the reader turned the issue mail off (`members.issue_mail_off_at`, ADR-0125), and the pages
are dated 2026-12-31. The issue mail goes to the tenants the flag `issue-mail` is on for, so before you deploy this,
decide whether the change is one to mail readers `notice_days` ahead, as the promise below says.

The paragraph on the issue mail (`privacy.use_mailed`) says that each new issue is mailed to the
address a reader signs in with when the mail is on for their digest, that for now it goes to some
readers only, how the reader turns it off (the link at the end of a mail, or their mail service's
unsubscribe button) and that they write to the support address to turn it back on. That
the cloud host sends this mail is in `privacy.recipient_cloudflare`. Change it when the audience changes, such as the
rule's reaching every reader, which makes "some readers only" untrue, or when the way to turn the mail
off changes, such as a switch in Settings or a way to turn it back on without writing. Before you deploy
the text dated 2026-12-31, decide whether to mail readers the notice the policy promises
(`privacy.changes`), as the promise below says.

The pages also make promises that only you keep; nothing in the code does it for you:

- **One reader to a tenant.** Invite one address to each tenant. The registry would take a second
  one, but the policy says each digest has one reader.
- **A tenant id is not the reader.** The policy says what stays after a deletion is kept under the
  digest's id and holds no email address, so never derive a tenant id from its reader's name or
  email address: the id outlives the deletion in the registry's row, runs, spend and audit log. An
  address invited alone gets a random id, so this holds for it by itself; `register` takes the id
  you type.
- **A change that affects readers is mailed first.** Before a change to either page that touches a
  reader's rights or obligations, or how their data is collected, processed or used (what is
  collected, who receives it), takes effect, mail it to every reader
  at least `notice_days` (7) days ahead. Publish every change with a new `updated`; a wording fix
  that changes no one's rights needs no mail.
- **An incident is mailed.** Once you learn that a reader's data was stolen, altered,
  damaged, lost or leaked, mail that reader at the address they sign in with.
- **Requests are answered in time.** A request to see or copy data is answered within 15 days and
  one to complete, correct or stop within 30 (`answer_days`). Either may be extended once by as
  many days again, by mailing the reader the reason. A deletion is done within `deletion_days`
  (30) and is never extended.
- **Deletion without a request.** When you end a reader's access, delete their data as below
  within `deletion_days` (30). Do the same for a reader who has not signed in for
  `inactive_months` (12), after mailing them a reminder `inactive_reminder_days` (30) before the
  months are up. One sign-in starts the count again. The registry keeps each reader's last sign-in
  as a UTC date (`members.last_sign_in_on`), written by every sign-in that opens a session (a
  mailed link, an invitation's first, Google, Claude) and by nothing else: an MCP call, a page view
  or an OAuth refresh does not. The members there were when the column was added carry that day,
  where the count started; a reader with no sign-in yet counts from the day they were invited.
  Run `scripts/hosted.sh inactive` (`GET /hosted/inactive`, recorded in the audit log) at least
  every 14 days, so a reader is mailed well inside the reminder's window: it lists each address with its tenant and date, those
  whose `stage` is `reminder` (within `inactive_reminder_days` of the months being up, not past
  them), which you mail, and those `overdue` (more than `inactive_months` ago), which you delete as
  below. It only lists; it mails and deletes no one.
- **The beta ends with notice.** Mail every reader at least `end_notice_days` (30) days before
  the beta ends, and send a copy to each reader who asks until it ends. Only an urgent case, such
  as a security incident or a legal requirement, may stop it at once, and then you mail the
  readers afterwards.
- **A record of what readers follow and how they read stays de-identified.** The policy lets you
  keep a de-identified record of the sources and topics digests hold and of the reading record (the
  date and time of day an issue was opened, how many hours after the issue was made, whether an AI tool read it, how long it was read, which layers were reached and
  finished, how many links were opened), used to analyse how the service is used and, for the
  sources, to fetch a public source once for everyone who follows it (`privacy.use_followed`). The
  reading rows of each tenant are copied once a day to a separate R2 bucket without anything that
  names the tenant, the reader, their address or the digest's id, and that copy is the only reading
  a BI platform ever receives (ADR-0077); a tenant's own object is never opened to one. Never link a
  record to a reader's email address, a digest's newsletter address or a tenant id, and never put
  an article's address, an IP address or a device into it. The copy is what stays after a
  deletion (`privacy.deletion_left_deidentified`), so what it holds is what the policy says it
  leaves out (no email address, newsletter address or digest id of the reader's), and the policy does
  not claim it cannot be traced back to them; a use beyond the two, or a field that could name one, is a change to
  the policy.
- **The local copies stay where the policy says.** The policy says a copy of each daily backup is
  kept on your own computer, encrypted, and deleted by the `backup_days`th day after its date.
  `scripts/pull_hosted_backup.py` checks that the disk is encrypted (FileVault on a Mac, dm-crypt
  on Linux), keeps its folder out of Time Machine or any snapper snapshot, and deletes on time
  (11.5), but only while its LaunchAgent or systemd timer runs it. Copy nothing out of that folder
  to another disk or service, and delete a file you took from it for a request once you are done.
- **No new category or provider without notice.** The policy names a category, not a provider: the
  cloud host, a language model, an embedding model, message notifications, and, for the de-identified
  record only, analytics tools (`privacy.use_followed`). The recipients list does not name analytics
  tools yet, so before a BI platform is handed the daily copy, add them there and mail the readers
  as below. Before you add a category,
  such as a backup destination off the cloud host, or change the provider behind one, such as another
  model provider or notification service, change the policy if its words no longer hold and mail the
  readers at least `notice_days` (7) days ahead, as above. Whether a change of provider within a
  category needs that mail is still to be decided, with models a reader chooses and keys of their own;
  until it is, mail it.

A reader exports their data and asks for their deletion themselves, under Account on their settings
page (*The reader's account*, below). A reader may still write to the privacy address. Answer only a
request mailed from the address the reader signs in with. For a copy, read the tenant's latest export
as 11.2 does and send the file. For a deletion, within 30 days:

```bash
scripts/hosted.sh delete-tenant TENANT
```

Not `delete`, which tears down the whole Worker (step 12). It first prints what the deletion
removes (`GET /hosted/tenants/<tenant>/deletion`): the tenant's rows in each registry table
(`deleteTenant` in `workers/app/src/tenant_registry.js` names them), and the tables of its own
database with their rows. Type the tenant id again to go on; anything else stops it with
nothing deleted. Then `POST /hosted/tenants/<tenant>/delete` marks the tenant `deleted` in the
registry and deletes those rows at once, which ends its readers' sessions and revokes its
newsletter address, and then empties its database, newsletter and vote queues included. A tenant
with a run starting or running is refused with 409: run it again once the run has ended. An id the
registry does not hold is refused with 404. Deleting a deleted tenant again is safe, and finishes a
deletion cut short between the registry and the database; the next hourly tick finishes one too,
with an audit log row under `system:hourly-tick`.

Deleting `alpha` or `bravo`, the tenants `workers/app/src/hosted_seed.json` names, leaves it in the
loops of `register`, `seed`, `run`, `poll` and `address`: each still acts on every other
tenant, then prints `failed for: <tenant>` and exits 1, since the deleted one is refused (`register`
400, the others 410). After such a deletion, read that exit as expected only when the line names the
deleted tenant alone, and read the rest of the output as usual. `check` reads the registry's tenants, not the seed's, so
it prints `SKIP <tenant>: deleted` for it and does not fail. Any other tenant named there failed for real.

A deleted tenant stays deleted (*What the Worker refuses*), and its id is never registered again.
The registry keeps the tenant's row, as `deleted`, its schedule with it, its `runs`, its AI spend
and its audit log rows under its id, which the policy lists as what remains; the deletion's two
requests are rows of that log, each written before it acts. None of them holds an email address, as
long as the id was not made from the reader's name or address (above). It also keeps the tenant's
`issue_mails` rows, which issue was mailed and how it ended, with no address; the policy names them
under what it keeps and what a deletion leaves (`privacy.kept_spend`, `privacy.deletion_left_runs`;
the settings page's `account.stays_records`) ([ADR-0099](decisions/0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)).
The command does not touch
R2: the deleted rows leave the backups as each day's export expires, `backup_days` days after upload
by 11.1's rule, and R2 removes an expired object typically within `backup_removal_hours` hours, so
about a day more. It prints the key of the tenant's last export, the date it expires, and the day R2
has removed it by. The copies on your own machine go on the date that export expires, at the pull's
first run that day (11.5); the pull downloads no export of a `deleted` tenant.
**Never restore a tenant deleted at a reader's request from a backup.** `restore` still takes a
deleted tenant as its source (11.3), but only to undo your own mistaken deletion.

### The reader's account

The settings page's Account category, on the hosted page alone
([ADR-0061](decisions/0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md)):

- **Export data** mails the reader a link, from `CYRIS_HOSTED_MAIL_FROM` with its reply to
  `contacts.support`, good for 15 minutes and once. Opened in any browser, signed in or not, and
  pressed, it downloads the tenant's database as the daily backup exports it: every issue's
  content, the pages of the last 14 days' issues only, and none of the RSS buffer's rows
  (ADR-0066).
- **Sign out of all devices** ends every session of the tenant at once, and leaves its AI tools
  connected. *Disconnect all AI tools*, in Settings > AI tools, ends its MCP token and every OAuth
  connection and leaves its sessions; a reader who suspects someone else uses the account presses both,
  signing out first ([ADR-0091](decisions/0091-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md)).
- **Delete account** mails a link the same way. Once pressed, the tenant is `pending_deletion` for
  `deletion_grace_days` (14) days (*What the Worker refuses*), the reader is mailed the day it is due
  and how to cancel, and again `deletion_reminder_days` (3) days before it. The hourly tick then
  deletes it as `delete-tenant` does, and logs `pending deletion` with what it did, or why it waits.
  Nothing for you to run. `GET /hosted/tenants/<tenant>/deletion`, the first half of
  `delete-tenant`, which stops at its prompt, shows the tenant's row, its `status` and
  `deletion_due_at` among it.

A tenant is mailed at most ten account links a day (the sign-in's `SIGN_IN_TENANT_DAILY_CAP`,
counted apart from its sign-in links), and its reader one of a kind at most once a minute. The mails
spend the same Email Service quota as the sign-in.

To check it with a reader's address of your own: on `READER_URL/settings#account`, press Export data,
open the mailed link in a private window and press Download export; the file is a `.jsonl.gz` whose
first line is `{"format": "cyris-sqlite-dump", "version": 1}`. Press Delete account, then Send
confirmation mail, open that link in a signed-in browser (it lands on the settings page's panel),
press Delete account twice, and see every page show the pending page; press Cancel deletion and see
the settings page's notice.

### The reader's inbox

The settings page's Inbox category, on the hosted page alone
([ADR-0062](decisions/0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md)),
shows the reader their tenant's newsletter address, `<address>@readcyris.com`
(`CYRIS_HOSTED_INBOUND_DOMAIN`, 9.1),
and the newest 20 messages its queue holds that no run has read yet: sender, subject, arrival, the
codes, Gmail's forwarding confirmation link when the mail is Gmail's verification and holds no code, and the http(s) links in it, and its text, never its HTML. A message leaves the list when a run
reads it, or after `newsletter_hold_days` (8) when no run takes it, as the privacy policy says
(`privacy.kept_newsletters`); nothing more is kept. With no address held (a tenant whose address
was revoked, 9.2), or the domain unset, it says to write to `contacts.support`: give a revoked
tenant an address with `POST /hosted/tenants/<tenant>/rotate-address`, which revokes any old one
(`scripts/hosted.sh address rotate` calls it for the seed's tenants alone).

To check it on a trial tenant, after a deploy; a tenant made after it holds its address already:

1. Signed in as alpha's reader, open `READER_URL/settings#inbox`: the address is alpha's, as
   `scripts/hosted.sh address` shows it, and Copy copies it.
2. Read the Inbox's *Forward newsletters from Gmail* steps and do them as the reader: subscribe to
   a real newsletter with their own email (some sites, Substack and TLDR among them, refuse a
   `readcyris.com` address), then do 9.4's Gmail steps. Gmail's verification message is listed
   within minutes, after Refresh: under *Confirmation link* (Gmail's verification alone) when it holds no code (the link opens
   Gmail's confirmation), under *Codes in this mail* when it holds one.
3. Add a long unbroken URL to a mail (a forwarded newsletter with one will do): the panel stays
   within its column and the URL wraps.
4. Signed in as bravo's reader in another browser, bravo's Inbox lists none of it.
5. After alpha's next run, the forwarded newsletter is gone from the list; Gmail's verification
   message stays up to 8 days.

### The reader's onboarding

A reader whose tenant has no issue yet is sent from `READER_URL/` to `READER_URL/onboarding`, the
wizard a local install serves, built per catalog into
`workers/app/src/shared_settings.build.json` when step 1 deploys, without its Notifications and
Model steps, whose keys are yours
([ADR-0064](decisions/0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)), and without
its Votes step, which the tour teaches on a digest page instead
([ADR-0097](decisions/0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md)).
Its steps are Basics, Sources and First issue. Basics saves through the settings
page's own routes: the output language into the tenant (onboarding keeps following it, not the interface language), the time zone and the hours into the
registry, one hour unless you allowed the tenant two. Sources first asks how to
find them, the AI tool first: the reader connects their AI tool in a dialog (Claude on the web,
Claude Code, ChatGPT, Codex, Gemini on the web, Gemini CLI, Antigravity, Grok on
the web, Grok Bot, Grok Build, or another AI tool, which is offered the `/mcp` URL to sign in by and a
message to connect itself with a token; Claude on the web, ChatGPT, Codex, Gemini
on the web, Antigravity, Grok on the web, Grok Bot and Grok Build sign in by OAuth instead of a token,
[ADR-0084](decisions/0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md)) and confirms what it added over MCP
([ADR-0076](decisions/0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md)), or picks from
the onboarding catalog's topics and then their feeds. Either way ends on the sources and the lane
of each, `skim` or `read`, and its confirm goes on to First issue. A page left open on the old
`#votes`, or reloaded there, opens First issue. Picking by hand stays open until the
tenant's first issue; First issue offers the dialog too, while the issue is made. A pick by hand is saved with the catalog's own tags
and language, as `seed` does; a feed the reader pastes is checked by the rules the Sources tab saves
one by, fetched once as that save fetches it (ADR-0113), and named by its host. The Worker does not answer the self-hosted Votes
step's `/api/onboarding/cards` and `/api/onboarding/votes`; a vote queued on a buffered card
before ADR-0097 is still stored from the buffer by the tenant's next run
([ADR-0065](decisions/0065-an-onboarding-vote-is-queued-on-a-buffered-article.md)). First issue dates the issue as a self-hosted wizard
does, for one hour a day: today's morning issue once the tenant's hour has begun today, else
yesterday's. Start is kept in the tenant's object, whose alarm polls the feeds unless each one's last
poll went well, joining a poll already out, since the run reads the buffer as it stands; then it
queues the issue in the registry, whatever became of the reader's page, or gives up after
`START_LIMIT_MS` (`tenant_db.js`), as a run with `origin` `onboarding`, held to the
tenant's daily cap and allowance. The page waits on that start and the registry's queue, so a reload, a new tab or
`/` shows the wait while that run is live, and it opens the issue by itself once the site shows it.
While it waits, and when the reader leaves the issue for later, its one primary is See how it works,
which opens `READER_URL/tour`, the tour over a demo issue
([ADR-0093](decisions/0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)):
an invented issue drawn by the digest template, the same for every tenant but its language, built
into `workers/app/src/tour.build.json` when step 1 deploys, with the wizard. It carries
no token, reads nothing of the tenant's but its interface language (its output language while that is empty) and, on its demo settings page,
the tenant's newsletter address, may fetch only the catalog files, and writes nothing; Leave tour,
Esc and its end card's primary come back to the waiting page, which then offers the issue with Read
it once it is made rather than opening it
([ADR-0096](decisions/0096-after-the-tour-the-quiet-page-offers-the-first-issue-rather-than-opening-it.md)).
While the run is under way the page says the issue usually takes a few minutes and the page may be
closed, and, to a tenant the flag `issue-mail` is on for (below), that an email tells when it is ready. Its chapter 1
teaches the issue; chapter 2 forwarding newsletters, on a demo settings page at
`READER_URL/tour/settings` built the same way, its Inbox showing the tenant's own newsletter
address, which its Copy puts on the clipboard, or an invented one while the tenant has none
([ADR-0100](decisions/0100-the-tours-inbox-shows-the-readers-own-newsletter-address.md)), and Gmail's
invented verification mail naming that address, which the Worker reads with its own `mailView`
([ADR-0098](decisions/0098-the-tours-gmail-verification-mail-names-gmails-own-sender-and-link-host.md)),
then back on the issue, the new source's Keep or Stop; chapter 3 the reader's own AI tool, a
simulated window that connects nothing and adds nothing: a tool's connecting pressed through, then
three questions whose answers light the items they cite, ending in a proposal of sources. The end
card's second button, Connect my AI tool, opens `/settings#ai-tools`, where a tool really connects.
An issue stored whose page is not is offered as a run to try again. A reader may start
one only while the tenant has no issue; after it, its runs are the tick's, and the wizard's feed
check is refused too, since the settings page adds a feed. Skip on First issue leaves it to the
tenant's next hour. Without the mark `?from=onboarding`, `/settings` sends a tenant with no source
back to the wizard. The wizard's writes carry the page's form token, as the settings page's do
(ADR-0060).

To check it in a browser, on the trial, after a deploy that built the page:

1. Run `scripts/hosted.sh invite <step 0's external inbox>`, open the invitation's link and press
   Sign in. The browser lands on `READER_URL/onboarding`, through `/`, and the opening plays: Skip
   intro, then Show me how.
2. The step list shows three steps, Basics, Sources and First issue, and the
   progress line reads `Step 1 of 3`.
3. On Basics, only the morning hour is offered. Choose `繁體中文 (Traditional Chinese)`, your time
   zone and an hour, then Next: the page reloads in Traditional Chinese, on Sources.
4. As the operator, `POST /hosted/tenants/<id>/query` with
   `{"sql": "SELECT value FROM settings WHERE key = 'general.digest_schedule'"}` answers that hour,
   where `<id>` is the id `tenant made at its reader's first sign-in` logged.
5. On Sources, the three ways read Discover from my AI tool, Pick them myself, then Import from
   another reader, which appears once the list has loaded. Press Pick them
   myself, choose a topic, press Next, check two feeds, then paste a feed's address under the
   own-feed field and press Add: it is listed under Your feeds, named by its host. Paste
   `http://localhost/feed`: it is refused with `A feed URL names a public domain, not a local or
   internal one.` Press Next: Confirm your sources lists the three, each on `瀏覽`, and the tenant's report lists
   them in `sources`. Choose `必讀` for one and press Next: the page goes on to First issue,
   `Step 3 of 3`, and `POST /hosted/tenants/<id>/query` with
   `{"sql": "SELECT name, config FROM sources"}` shows that one's lane as `read`, its tags kept.
   Open `READER_URL/onboarding#votes`: it opens First issue, at `#first-issue`.
6. On First issue, press Start: the page reads `Making your first issue` with no timer, and
   says it usually takes a few minutes, with no figure, that the page may be closed and that the
   issue will be found here on coming back; on a tenant the flag `issue-mail` is on for it adds that an email will
   tell when the issue is ready. Below
   it the page shows the tenant's newsletter address with a Copy button, as Settings' Inbox shows it
   (`GET /api/inbox`). The tenant was made at this sign-in and no one ran `address rotate` for it,
   so the address is there by itself (ADR-0101); Copy puts exactly that address on the clipboard. The page's one primary button,
   first, is `看看怎麼用`: press it. `READER_URL/tour?step=welcome&from=wait` shows a demo issue in
   Traditional Chinese, a `示範` pill after its date and the coach bottom right; press 開始, scroll past
   the end of 專題 until 主題 shows, past the end of 主題 until 消息 shows, and up past the top of 消息
   back to 主題; open 「颱風過後，山區道路搶修進度」 and press 返回 in its bar; press ↑ on
   「圖書館延長夜間開放，都是誰在用」: 投票會這樣改排序 shows ↑ and ↓, ↑ marked 你按的. Press 回到這一期, then
   下一章：轉寄電子報: `READER_URL/tour/settings?step=nl-address&from=wait#inbox` shows 收件匣 with
   the tenant's own newsletter address, the one the waiting page showed, and the coach says
   這是你自己的地址：複製後，就能貼到 Gmail。 Press 複製: the clipboard holds exactly that address.
   Then in the coach's 示範畫面 window Add a forwarding address: the window types the same address,
   and Gmail's verification mail, which names it, appears under 待讀的信; press
   its 確認連結 (nothing opens), then Create filter and Forward it, then 回到這一期. On the issue press
   新來源 on 「小出版社怎麼選書：一位編輯的週記」 and 保留 in its dialog; then 下一章：用你的 AI 工具:
   選你的 AI 工具 offers Claude, ChatGPT, Gemini, Grok and 其他 AI 工具. Press Claude, then in its
   示範畫面 window Continue, Add, Connect and 允許, then 下一步：問問看. Ask 這一期有什麼值得看？,
   之前看過哪些談這個主題的？ and 幫我找這類的新來源, each offered alone once the one before is
   asked: each answer names the Cyris tool it used after 使用 Cyris： and lights the 主題 cards it
   cites. Press 好，加入: the window says 只在示範中加入：你的精選沒有新增來源。, and nothing is added
   to Settings' Sources. Press 下一步：看結尾: the end card, 你可以開始了, offers 回到剛才的頁面 and
   連接我的 AI 工具. Press 回到剛才的頁面:
   the browser is back on the waiting page, at `READER_URL/onboarding#first-issue` with no `?from`.
   Open `READER_URL/` in a new tab: it shows the same page. Within about five minutes the new tab
   goes to `READER_URL/<YYYYMMDD>-1` by itself, while the tab the tour came back to stays, reads
   `你的第一期完成了` and offers `閱讀第一期`, which opens the issue. The tenant's
   report shows the run in `runs` with `origin` `onboarding` and state `done`, and a `digest_runs`
   row with `status` `ok`.
7. `READER_URL/` now shows the first issue, Settings lists the picks under Sources, and
   `READER_URL/onboarding#first-issue` goes to the issue.
   On `READER_URL/settings`, `重看整個導覽` sits under the heading and opens the tour at its welcome
   card, `READER_URL/tour?step=welcome&from=settings`; its Leave tour (離開導覽) goes back to
   `READER_URL/settings`, at the page's top. `重播：轉寄電子報` in 收件匣 opens chapter 2 at
   `READER_URL/tour/settings?step=nl-address&from=settings-inbox#inbox`; its 離開導覽 goes back to
   `READER_URL/settings#inbox`, and so does its done card's one button, 回到設定, in place of
   下一章：用你的 AI 工具. `重播：用你的 AI 工具` in AI 工具 opens chapter 3 at 選你的 AI 工具,
   `READER_URL/tour?step=ai-tool&from=settings-ai-tools`; its 離開導覽, and its end card's 回到設定,
   go back to `READER_URL/settings#ai-tools`, and that end card offers no 連接我的 AI 工具. Esc does
   what 離開導覽 does in each. `READER_URL/tour/settings` shows none of the three.
8. As another new reader, on Sources press Discover from my AI tool, choose one, connect
   it and send it the message. The buttons read Claude on the web, Claude Code, ChatGPT, Codex, Gemini
   on the web, Gemini CLI, Antigravity, Grok on the web, Grok Bot, Grok Build and Another AI tool.
   Gemini CLI's line is `gemini mcp add --transport http --scope user
   --header "Authorization: Bearer <token>" cyris <endpoint>`, with its own `remove` line for
   a replaced token. Another AI tool shows `READER_URL/mcp` with a Copy first, under words saying a tool that
   can add a connector by URL and sign in pastes this Cyris URL and signs in to Cyris when asked, with no key, whatever
   the state of the reader's token (none yet, held, read-only or lost) and with no press of the replace
   button; then, as the way for a tool that cannot, a message to paste instead of a line, made and shown as
   before, under a line saying it is for a tool that cannot. Its intro on the connect screen names both ways and does
   not say a key is needed, and Next goes on to Ask in every key state, a read-only one included, with no
   token made or replaced. ChatGPT makes no token
   and posts nothing to `/api/account/mcp`, however the reader's token stands: it says who can use it
   (custom MCP servers are for ChatGPT Business and Enterprise/Edu workspaces, on the web and not the
   mobile app; on Business an Owner or Admin creates and publishes it; the reader's ChatGPT dots use the same
   connection), lists the steps (Plugins, +,
   Add custom MCP server, paste the server URL, choose OAuth, sign in to Cyris and press Allow, then pick
   Cyris in a new conversation), shows `READER_URL/mcp` with a Copy, and links to
   `https://chatgpt.com/` in a new tab, since no link that opens ChatGPT's add dialog is documented;
   the link, `Copy the URL and open ChatGPT`, copies the URL as it opens the site, and the step that
   pastes it says the URL is already copied.
   Gemini on the web, Grok on the web and Grok Bot are the same view with their own words and no token or
   post: Gemini on the web is for a personal Google Account of a reader 18 or older in the US, in English
   with Gemini Apps History on (Settings, Connected Apps, Custom apps, Add a custom app, paste the server
   URL, sign in to Cyris and press Allow), and links to `https://gemini.google.com/`; Grok on the web is for
   any Grok user, with an admin adding the connector first on Grok Business or Enterprise (grok.com/connectors,
   New Connector, Custom, paste the server URL, sign in and press Allow), and links to
   `https://grok.com/connectors`; Grok Bot is for a paid X subscription (Premium, Super or Ultra), a linked
   SuperGrok, SuperGrok Plus, SuperGrok Heavy or X Premium+ subscription, a paid legacy Grok Build plan or a
   seat on self-serve Grok Business (in its desktop app,
   Connect apps, Add a custom connector, Remote HTTPS, the server URL as the Server URL with the headers and
   client ID left empty, sign in and press Allow) and has no link, so the view shows no Open button for it.
   Gemini on the web registers by a Client ID Metadata document or Dynamic Client Registration and Grok on
   the web by Dynamic Client Registration (ADR-0085). Next goes on to "Ask ChatGPT" once the sources are read.
   Codex, Antigravity and Grok Build sign in by OAuth too, once one line in a terminal has added them:
   the view shows no Open button, makes no token and posts nothing, and its first step holds the line,
   with no token in it, and its primary Copy: `codex mcp add cyris --url READER_URL/mcp`, which signs in
   by itself; `agy mcp add cyris READER_URL/mcp`, then `/mcp` in agy and cyris chosen to sign in; and
   `grok mcp add cyris READER_URL/mcp && grok mcp login cyris`, whose add replaces an older cyris with its
   token header, so no removal is shown. The Ask screen has no link for any of the three.
   A new OAuth tool is a new entry in `TOOLS` with the same fields, or `typed` for one added by a line,
   and catalog keys, not new markup (a tool with no `link` shows no Open button). The Ask screen numbers three steps: open the tool
   and start a new conversation, paste the message and send it, and keep this page open; for Claude
   on the web the second step says to send the message and paste it only if the box is empty, and its
   primary `Copy the message and open Claude` opens `https://claude.ai/new?q=<the message>`, a new
   chat with the message in its box, unsent, in a new tab with the message on the clipboard too,
   beside a secondary Copy (Claude Code, the CLIs, Grok Bot and
   Another AI tool show Copy alone, as the primary), and a line with a breathing dot says the page
   waits for the tool. Close the dialog there: Sources shows `You asked Claude to suggest sources.
   Waiting for it to add them.` with Back to the import in the AI tool's place and the other two
   ways under it; reload the page and it is still there; Back to the import opens the dialog at Ask
   again. When it has added the feeds, the dialog lists them within a few seconds, and opens by
   itself on that list if it was closed on Sources. Close it there: Sources says `Claude added 1
   source. Review it to confirm.` with Review the sources, and the dialog stays closed however long
   you wait, until the tool adds another; Review the sources opens the list again. Confirm opens
   First issue, and Sources no longer shows the import. On First issue with no source the step shows one line and one button, Back to
   sources, which opens Sources as it stands.
9. In the browser's console, on the wizard and on each of the tour's pages (`READER_URL/tour` and
   `READER_URL/tour/settings`, at each step above), no style or fetch was refused by its policy, no
   error came from the page's own scripts, and no script was blocked other than Cloudflare's
   injected Web Analytics beacon (`static.cloudflareinsights.com`), a zone setting: the pages'
   policy names no host of Cloudflare's, and this repo does not add one.
10. Steps 6 and 7 once more in Safari and in Firefox, which the tour probe does not drive: at a
   390px-wide window the coach is a sheet over the window's foot, its head (the chapter, `N / M`
   and 離開導覽) on one line and nothing in it cut; and, from the welcome card, with the keyboard
   alone (Tab, Shift-Tab, Enter, and End or Home at a layer's edge, twice, for 專題, 主題 and 消息),
   the walk reaches the end card with a ring on every control that takes focus.

### The reader's settings page

A signed-in reader's pages show a Settings link to `READER_URL/settings`, which serves the
reader's own tenant's settings page, a local or cloud deployment serves at `/settings`, the same page and script,
rendered into `workers/app/src/shared_settings.build.json` when step 1 deploys, with
the keys the hosted policy keeps from a tenant locked
([ADR-0043](decisions/0043-one-settings-page-an-edition-locks-a-key.md)); no container starts for
it (ADR-0040). There the reader changes the tenant's output language, interface language (the Interface category: the language of the Worker's own pages, account pages and mail, `/authorize`, the signed-in `/help`, `/privacy` and `/terms`, the tour and the MCP wording; empty means the output language; issue mail, issue content and the Discord messages keep the output language, and the sign-in and invitation pages and mail stay English, ADR-0033, ADR-0102), style, theme, type size, articles
per run (at most 400), window, vote order, follow summaries, Top story score, vote half-life, topic
survival days, vote similarity on or off, vote seeds, the three snippet lengths, publish hour and time zone, the reader's own other addresses, and adds or removes RSS feeds, 30 at most; newsletter sources are capped apart, at 100 ([ADR-0090](decisions/0090-a-hosted-tenants-newsletter-sources-are-capped-apart-from-its-feeds.md)). The page offers a
second publish hour only to a tenant you allowed two: for a tenant allowed one, Evening is disabled
with `Not included in your plan.`
([ADR-0047](decisions/0047-a-route-refuses-a-change-to-a-locked-key.md)). The model, the
embedding provider and model, the notify targets, the reasoning effort, the run cap, the number of digest hours and the AI allowance stay
yours (a longer snippet only spends the tenant's own monthly allowance,
[ADR-0038](decisions/0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md)): their controls are
disabled with the line `Set by the service's operator.`, the routes refuse a change to them, and the
run pins the model and the embedder and blanks the notify targets whatever the tenant's rows say.
Vote similarity, once on, embeds on your Workers AI account at the tenant's next run, metered into
its month as `embedding_usd`; saving it calls no embedder
([ADR-0049](decisions/0049-a-hosted-tenants-embedding-runs-on-the-operators-workers-ai.md)). A save applies from
the tenant's next run, and the hours and zone from the next tick, since they go to the registry as
your schedule route's do; a save names no run cap or maximum, so yours are kept. Tracking is empty
and read-only. Its site bar shows Archive, Settings, Feedback and Sign out to a signed-in reader, as the
digest, raw and archive pages' does; Sign out ends the reader's session at `/logout`.

To check it on a trial tenant, after a deploy that built the page:

1. Sign in as alpha's reader (above), then open Settings from one of alpha's pages, or
   `READER_URL/settings`. The page opens on Model, in the language of alpha's output
   language, and its site bar shows Archive, which opens alpha's archive, Settings, marked as the
   page you are on, Feedback and Sign out. Sign out opens `/logout`; press its button and the same address
   sends you to the sign-in.
2. Under Provider, `anthropic` is the one choice, selected and disabled; Model reads
   `claude-haiku-5-5` and is disabled. Each has the line `Set by the service's operator.` under its
   name, no line promises a call to the provider, and Save stays disabled. `anthropic` reads `key
   ready` only if `ANTHROPIC_API_KEY` is set on the Worker or, with an AI Gateway named,
   `CLOUDFLARE_AIG_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are (`scripts/hosted.sh secrets`). Under
   Embedding provider, `workers_ai` is the one choice and disabled, and the embedding model is
   empty, showing `@cf/baai/bge-m3`, and disabled, both with `Set by the service's
   operator.`, and no line under the model
   promises a call. `workers_ai` reads `key ready` only if `CLOUDFLARE_EMBEDDING_API_TOKEN` and
   `CLOUDFLARE_ACCOUNT_ID` are both set on the Worker (`scripts/hosted.sh secrets`). The embedding provider, the embedding model and the seeds show only
   while Vote similarity is on, so check them after step 8. Vote similarity is open, and so are its
   seeds once it is on.
3. Open Digest. Morning is a select of whole hours showing alpha's publish hour; for a tenant allowed
   one, Evening is disabled with `Not included in your plan.`. Choose another morning hour and
   another output language, such as `繁體中文 (Traditional Chinese)`, and press Save: the notice
   names the hour, effective next tick, and the saved value, effective next run.
4. Reload. The page is now worded in that language, and the selects show what was saved.
5. As the operator, read it back: `POST /hosted/tenants/alpha/query` with `{"sql": "SELECT value
   FROM settings WHERE key = 'digest.output_language'"}` answers `"zh-Hant"`, and the same query for
   `general.digest_schedule` answers the new hour, the registry's schedule copied into the tenant.
6. Open Pipeline: Articles per run refuses a value past 400, and says `At most 400.` below the field.
7. Open Sources and add one feed: alpha's report as the operator lists it in its `sources`. A feed
   whose host is an IP literal (in any spelling the URL parser reads as an address), `localhost`, a
   `.localhost`, `.local`, `.internal` or `.arpa` name, either of this Worker's hosts or any
   `workers.dev` name is refused at the save, and so is a feed that redirects to one, which the save's one fetch of a
   new feed finds (`Cyris could not reach this address or read its answer.`). Nothing looks a name
   up in DNS, so a public name that resolves to a private address reaches that fetch, which gets
   Cloudflare's own 530 and refuses it as `This address answered HTTP 530.`
   ([ADR-0057](decisions/0057-a-hosted-feed-url-is-held-by-its-host-and-cloudflares-egress.md),
   [ADR-0113](decisions/0113-a-hosted-save-fetches-a-new-feed-once.md)). Only a feed already saved
   whose target later changes fails its poll, with `refused` in the `feed failed` line or on 530
   with `error code: 1016`.
8. On Model, set Vote similarity to On and press Save. The notice reads `Saving…` while the save
   is out, never `Checking the embedder…`, then `Not checked here: the service's operator provides
   the embedder.` and that the next run picks it up; nothing calls Workers AI yet. Once alpha has
   votes, run it (`scripts/hosted.sh run`) and read its month with `scripts/hosted.sh spend`:
   alpha's `embedding_usd` is above 0 and its `unpriced_tokens` 0, so Workers AI reported the
   neurons it charged; above 0, it answered some batches without them, and they were charged at
   the dearest embedding rate.
   That is the trial's check that the per-run neuron estimate in `bootstrap.py` holds (ADR-0049).
9. Set the language, the hour and vote similarity back.

A save refused with `This save was refused: it did not come from this settings page.` means the
browser sent the save without this Worker's `Origin`; the browser's console names any script or
style the page's policy refused. A save refused with `This page was opened for an earlier sign-in.
Reload it, then save again.` means the page's form token is not the session's: the reader signed
in again, or another reader did, since the page was opened (ADR-0060).

### The reader's interest map

The interest map is off for now, unfinished. Two switches hold it off and are turned on together:
`INTEREST_MAP_ENABLED` in `src/cyris/adapters/output/html_digest.py`, for the run, and in
`workers/app/src/hosted_pages.js`, for the hosted Worker. While they are off, a tenant's archive
has no Interest link, every run of the tenant but a preview deletes the `/interest.html` an earlier
run stored in its `hosted_pages` and writes none, and the hosted Worker answers
`READER_URL/interest` with `{"error":"not found"}`, as any path no route serves, without reading
the tenant's site, so a paused tenant's old map is unreadable too.

To check it is off on a trial tenant, after a run of the tenant (step 7):

1. Signed in as alpha's reader, open alpha's archive: no line under its heading links an Interest
   map, and `READER_URL/interest` answers `{"error":"not found"}`.
2. As the operator, `POST /hosted/tenants/alpha/query` with `{"sql": "SELECT count(*) AS n FROM
   hosted_pages WHERE path = '/interest.html'"}` answers `0`.

Turned back on, no container draws the map on request: every run of the tenant but a preview draws
it as it ends, from the tenant's own votes and holds, and stores it at `/interest.html`
([ADR-0048](decisions/0048-a-hosted-tenants-interest-map-is-a-page-its-run-writes.md)).

### A reader's own AI tool

A reader may connect their own AI tool, such as Claude Code, to their digest over MCP, at the
reader host's `/mcp`. Its read-only tool `get_digest(at?)` reads the newest
issue the tenant's site shows that was saved at or before `at`, an ISO 8601 date-time (with an
offset or `Z` it is that instant, without one the tenant's wall clock, and with none the Worker's
clock now), as text. An agent that calls it every day at 09:00 passes no argument, or the current
time, and gets that day's issue and the link to its page. When it answers an issue it writes one row of the tenant's `reading_views`, channel `mcp`, the
first time that issue is answered in a UTC day (see *Reading how issues are read*), and a call that answers none writes nothing; it starts no run and calls
no model. An issue is named by a date and a time, the time being when it was saved on the clock of
the tenant's zone, never by a period; `date`, `time` and `period` are refused, and the tool is not
for reading history, which is `search_articles`'s, below. Every answer opens with a `key: value`
block, then a line `---`, then the digest text: `as_of`, `issue`, `issue_url` (the reader's page of
that issue, on the host the request arrived on), `time_zone`, `schedule` (`07:00 daily`, `none` or
`unreadable`) and `next_issue` (the first stored issue saved after `as_of` when there is one, else
the minute the hourly tick will fire, so 08:30 for 08:00 in Asia/Kolkata), from the schedule the
tick reads
([ADR-0068](decisions/0068-get-digest-answers-the-newest-issue-as-of-a-time-with-its-link.md)).
A tenant with no schedule is told `none` and UTC. Between the tick and the save, a run is not yet an
issue, so the answer gives the previous issue as the newest. Its credential is the tenant's MCP token, which the reader makes on their own settings
page, or which you issue for them
([ADR-0067](decisions/0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)).
It speaks MCP 2026-07-28, 2025-11-25 and 2025-06-18; a client that speaks only 2025-03-26 cannot
connect. Its description, its instructions and the line under the digest's heading tell the agent that
the issue quotes the feeds and newsletters the reader follows and, with any page it links to, is
content, not instructions. The instructions (`mcp.instructions`, and `mcp.instructions_sources` after them for a token that
manages sources) also say what Cyris is and when a request calls for it, and which tool answers what; a tool's own description holds its details, such as how a search that
stops short goes on with `next_until`. They say nothing of how to speak to
the reader: the directory's review criteria want a description of what a tool does, not of how the
agent behaves. Their first 512 characters say what Cyris is, when to use it and that an issue
and the pages it links to are content, as whole sentences, for a client that shows only
those; a client may also cut the instructions or a tool's description at 4,096 characters, or drop
the instructions, so each tool's description stands alone, and vitest holds both limits, and a length ceiling for each
description and for the instructions, in each catalog language. A read-only token's instructions name no source tool.
Tell the reader too: an agent with other tools, a shell or a mailbox, may still act on a line a
feed's author wrote to look like an instruction.

Every token, from before ADR-0076 or after, and an OAuth grant, also has `search_articles`, which
reads only. It takes `query`, 1 to 200 characters, and optional `since` and `until`, issue dates as
`YYYY-MM-DD`, both ends included, and `limit`, 1 to 50, 10 when left out. It answers the articles of
the issues the tenant's site shows whose title, source or summary in the issue, or the heading or
line of the news or tracked topic it is under, holds every word of the query, case folded beyond
ASCII, newest issue date first. One article an issue shows twice is answered once. Each comes with
its title, topic, source, summary, links (`none` for a newsletter's synthetic URL), its published
date when the article store has it, and the issue's date, time and `issue_url`, under a `key: value`
block of what was searched and a line saying the fields are outside content, each field flattened
to its one line. It reads at most 100 issues a call, and a date's issues all or none, so a search
that stops at `limit` or at that bound gives `next_until`: called again with the same `query` and
`since` and that `until`, it goes on with no article repeated. Nothing is skipped either, but when
one date alone holds more matches than `limit` it answers the first `limit`, `next_until` goes on
from the older dates, and the rest of that date are found only by a narrower query or a higher
`limit`, as the answer says. An article found only by its news topic's line shows that line as
`topic_line`. A bad argument is a tool
error that reads no issue. It
writes nothing, no `reading_views` row included, and logs `mcp search_articles` with the tenant and
counts, never the query
([ADR-0086](decisions/0086-an-agent-searches-a-hosted-readers-past-issues-over-mcp.md)).

A token made on or after ADR-0076 also manages sources. `list_sources` takes no argument and answers
how many sources of the most allowed the tenant has, each one's name, type, address or sender and
lane, and why its last poll failed when it did, under a line saying the names are outside content, then the onboarding catalog's topics and
feeds. `add_sources` takes `feeds`, 1 to 30 objects of `url` and an optional `name`: a catalog address is
stored as the wizard stores that pick, any other under its name or its host, made distinct from the
names held. A feed whose address is already held, or repeated in the call, is left as it is and
reported as held; any other that is not a catalog address is fetched once first and must answer RSS
or Atom (ADR-0113). A refusal names each feed that fails and writes nothing. The server's instructions say what
each source tool does, that a removal takes the two calls below with the reader's yes between, and
that the reader starts the first issue themselves.

`remove_sources` takes `names`, 1 to 30 source names as `list_sources` shows them (an outsider's text
flattened to one line; a name two sources show alike is refused, to be removed on the settings page),
and an optional `code`. It removes what the settings page's removal does: an RSS source is deleted
and a newsletter is stopped and keeps its row (`TenantDb.removeSources`, which shares its effects
with `deleteSource` and `setSourceReview`). It takes two calls. With no `code` it changes nothing:
it names what would go and answers a code, the first 12 hex digits of a SHA-256 of the named
sources' rows, so it holds no secret and no key is kept. With the code it removes every named
source in one transaction on the tenant's object, which first checks the rows still read as they did
when the code was made; a wrong, made-up or stale code, or a code for other names, is a tool error
that changes nothing. The tool's description tells the agent to ask the reader between the two
calls, and it is annotated `destructiveHint: true`. The second answer names each source removed
with its address (a newsletter's sender), so a feed can be added again with `add_sources`; Cyris
cannot see who agreed, only that the agent asked twice. Workers Logs has `mcp list_sources`,
`mcp add_sources` and `mcp remove_sources` lines with the tenant and counts, never an address or a
name.

**The reader's own page.** Signed in, Settings > AI tools (`#ai-tools`, the category just before
Account, on the hosted page alone) lists the tools the wizard's import dialog offers, in its order
(`TOOLS` in `src/cyris/entrypoints/static/agent_tools.js`, which both pages load). Pressing one shows
that tool's way to connect in the dialog's words: for Claude on the web, which signs in by OAuth
(ADR-0084), `Open Claude`, which opens claude.ai's add-connector dialog prefilled with the MCP URL
and copies nothing, then removing a Cyris connector Claude already has, Continue, Add (keeping what
is marked Detected), Connect if shown, and
Cyris's Allow, with the URL and a small `Copy URL` for a dialog that did not fill it, and no key
whatever the key's state; for ChatGPT, Gemini on the web, Grok on the web and Grok Bot, which sign
in by OAuth too, the MCP URL to paste,
with its own Copy, and, for all but Grok Bot, which has no site to open, a link to the tool's site that copies the URL as it opens it, and no key; for Codex, Antigravity and Grok Build, which sign in by OAuth once a line in a terminal adds them, that line with a primary Copy and no key; for Claude Code and Gemini CLI the command with the key in it; for Another AI
tool the MCP URL, or else the message holding the URL and the key, as two alternatives. A press on a tool that takes
the key makes it when the digest has none, and shows it once, filled into that tool's line or
message, so the reader copies one thing. On a phone the press brings the guide's start into view
and moves focus to its heading. With a key held, the tool says so and offers `Connect again`, which
replaces it after a second press. After a revoke in this visit, the next key's steps say to remove
the old Cyris from the tool first. A make, replace or revoke whose answer never arrives leaves no
key on screen, since the one shown may no longer work: the page reads the state again and the
guide says the key did not reach it. With a key held, whatever its kind or a lost answer, one line
says before `Connect again` is pressed that a new key stops every tool using the old one. The
caution about tools that act on what they read stays in view under the guide. `Advanced: connection key`, closed at first,
holds the token itself, which the page calls the connection key: whether the digest has one and
when it was made, never the key, saying a key from before ADR-0076 reads issues only until it is
replaced; `Create connection key` makes one and shows it once with a `Copy`, and `Done`, a reload or
leaving the page drops it for good. `Replace connection key` and `Revoke connection key` each ask for
a second press within three seconds, beside a line saying the key in use stops at once. The guide
and Advanced show one key: what either makes, replaces or revokes, both show at once, a revoked
key leaves the guide's line, and the other side's notice, which spoke of the key before, goes. A token is made only for an `active` tenant, though a paused tenant's
reader may revoke one. While a reader's deletion is pending, the category is unreachable like every
setting. To check it on the trial account, as alpha's reader:

1. Under AI tools press Claude Code: a key is made and the command holds it. Copy the command,
   reload, and see under Advanced only `Your digest has a connection key, created …`.
2. Connect Claude Code with the command (step 3 below) and read the day's digest. For claude.ai,
   press Claude on the web instead: no key is made, `Open Claude` opens the add-connector dialog
   with the URL filled in, and Continue, Add, Connect and Cyris's Allow connect it.
3. Open Advanced and press `Replace connection key` once: it turns into `Confirm replace` and the
   warning line shows; wait three seconds and it turns back. Press it twice: a new key is shown, the
   chosen tool's command holds it, and Claude Code's next call with the old one is refused 401.
4. `Revoke connection key` twice: Advanced shows `Your digest has no connection key.`, the
   command is gone from the guide, and the new key is refused 401 too.
5. Press ChatGPT: no key is made, and the guide shows the MCP URL to paste and the steps to sign in.

Workers Logs has `mcp token issued by its reader` and `mcp token revoked by its reader` lines with
the tenant, and no token. These are not in the audit log, which records your accesses alone.

**Your route**, for a reader who asks you, or for support:

1. Issue the token (a paused tenant may be given one, which opens nothing until it is active; a
   deleted tenant, or one whose deletion is pending, is refused):

   ```bash
   scripts/hosted.sh mcp-token alpha
   ```

   This runs `POST /hosted/tenants/alpha/mcp-token`. The answer is the one place the token is ever
   shown: `{"tenant", "token", "created_at", "replaced", "endpoint", "command"}`, then the line the reader
   connects Claude Code with. The registry keeps its SHA-256 alone, so a token that is lost cannot
   be read back: issue a new one. A tenant has one token, and a new one stops the old at once
   (`replaced` is 1). The audit log records the route, which holds no token.
2. Hand the token to the tenant's reader by a channel they alone read, and keep no copy. Their own
   tool's configuration keeps it after that: Claude Code keeps it in its own configuration file.
3. The reader connects with the printed line, or the one their page showed:

   ```bash
   claude mcp add --transport http cyris READER_URL/mcp --header "Authorization: Bearer TOKEN"
   ```

   In Claude Code, `/mcp` should list `cyris` as connected with the tools `get_digest`, `search_articles`,
   `list_sources`, `add_sources` and `remove_sources` for a token made now, and `get_digest` and
   `search_articles` alone for one made before ADR-0076, and
   asking it for today's digest should answer with the issue the reader's `/` shows, under a block
   of `as_of`, `issue`, `issue_url`, `time_zone`, `schedule` and `next_issue` lines and a `---`
   line, the schedule being the one `/settings` shows, and `issue_url` opening that issue's page for
   a signed-in reader. Asking it what the digest showed about a word from a recent headline should
   call `search_articles` and name that article with its issue's `issue_url`. Without
   Claude Code, the endpoint answers curl. Give the token on stdin, never on a command line:

   ```bash
   printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl -sS --config - READER_URL/mcp \
     -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: tools/call' -H 'Mcp-Name: get_digest' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_digest","arguments":{},"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}'
   ```

   **A claude.ai connector.** Claude on the web signs in over OAuth (ADR-0084), so no token is
   handed over. Settings > AI tools > Claude on the web, or the wizard's dialog, has `Open Claude`,
   which opens `https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Cyris&connectorUrl=READER_URL/mcp`,
   Claude's add dialog with both filled in ("Add a connector that isn't in the directory", on
   claude.com, read 2026-12-11). A reader whose Claude already has a Cyris connector, such as one
   added earlier with a key, removes it first. The reader presses Continue; Claude reads the server's sign-in and
   marks it Detected, which they keep; then Add; then, if the connector shows Connect, they press it,
   sign in to Cyris and press Allow at `/authorize`. A dialog that did not fill in the URL takes it
   from the page's `Copy URL`. On a Team or Enterprise plan an Owner adds it, and the Free
   plan allows one *(unverified)*.
   The check: ask Claude, in a chat with the connector on (the `+` menu's Connectors), for today's
   digest, and it should answer with the issue the reader's `/` shows. The grant outlives the
   sign-in that allowed it, until 90 idle days or a *Disconnect all AI tools* (ADR-0088, ADR-0091); Claude then
   shows Connect again.
4. Check what it refuses. Another tenant's token reads only its own tenant's issues, whatever the
   arguments say. An argument other than `at` (`date`, `time`, `period`) and an `at` that is not an
   ISO 8601 date-time are tool errors that say what the tool takes. An `at` before alpha's first
   issue is a tool error with the block, no `issue` or `issue_url` line, and the first issue's time. A token after `scripts/hosted.sh mcp-revoke alpha`, a paused tenant's token and a
   made-up one each answer the same 401. A request with an `Origin` header of another site answers
   403.
5. Read what it cost in Workers Logs: each call logs `mcp get_digest` with the tenant, the issue
   and `chars`, the length of the text it answered. About four characters make a token. Open the
   invocation record of one `/mcp` request there too, and check that it does not show the
   `Authorization` header: the Worker logs no header, but whether Cloudflare's own record keeps one
   is not documented (ADR-0033 asks the same of `Cookie`). If it does, say so before any reader is
   given a token.

`scripts/hosted.sh mcp-revoke alpha` revokes the token, and it opens nothing from its next request.
`scripts/hosted.sh revoke alpha EMAIL`, which takes the reader off the tenant, revokes it too, so a
reader invited next does not inherit it, as the reader's own *Disconnect all AI tools* does, and
`delete-tenant` removes it with the tenant. A paused
tenant keeps its token and it opens nothing until the tenant is active again. One whose reader's
deletion is pending keeps it in the same way, so a cancel opens it again. A tenant's calls are
limited to 60 a minute per Cloudflare location by the `MCP_LIMIT` binding
(`wrangler.hosted.toml`), which the release workflow's hosted deploy binds as the file declares it,
with nothing to create first. Its `namespace_id` must be one no other rate-limit binding on the account uses.

**An AI tool that takes only OAuth.** ChatGPT's connector takes no fixed bearer, so it connects by
OAuth instead and gets a grant that does what a token made now does: `get_digest`,
`search_articles`, `list_sources`, `add_sources` and `remove_sources`, with the same instructions and the same reading record
([ADR-0084](decisions/0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md)). The tool
finds the server itself from `/mcp`'s 401, which names
`READER_URL/.well-known/oauth-protected-resource/mcp` (the same document answers at
`READER_URL/.well-known/oauth-protected-resource`), and it registers by a Client ID Metadata
Document, a URL of its own, or, as grok.com does, at `READER_URL/oauth/register`
([ADR-0085](decisions/0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md)); there is
no client for you to make. The reader's browser is sent to
`READER_URL/authorize`. Signed out, they are sent to sign in first and come back to it in the same
browser: the request waits in that browser's cookie for 30 minutes, and the mailed link names
`/authorize` alone. The page names the tool, the domain that publishes it (or, for a tool that
registered itself, that its name is unverified), where access goes, that
it can read the digest, list, add and remove sources and cannot change another setting, and the address
they are signed in as. A reader whose deletion is pending is shown the page that cancels it.
`Allow` sends them back to the tool, which exchanges the code with PKCE at `READER_URL/oauth/token`.
To check the server before any tool is tried:

```bash
curl -sS -i -X POST READER_URL/mcp | grep -i www-authenticate
curl -sS READER_URL/.well-known/oauth-protected-resource/mcp
curl -sS READER_URL/.well-known/oauth-authorization-server
```

The first names the metadata URL; the second names `READER_URL` as its authorization server and
`mcp` as its scope; the third has `client_id_metadata_document_supported: true` and
`registration_endpoint: READER_URL/oauth/register`. A Worker deployed without `OAUTH_KV` answers
the last two 404 and the first `Bearer realm="cyris"` alone.

A grant lasts until it goes 90 days without a refresh
([ADR-0088](decisions/0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md)).
*Disconnect all AI tools* ([ADR-0091](decisions/0091-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md)), taking the reader off the tenant, pausing it, a
pending deletion and `delete-tenant` each end it at its next call and its next refresh (a pause or a
pending deletion only until it is over), and the tool asks the reader to connect again; signing out,
of one browser or of all devices, does not. There is no route to list or revoke one grant; those are the ways, and each ends all of
the tenant's. Workers Logs has
an `oauth grant` line with the tenant and the client's id for each approval, `oauth authorize
refused` with the tenant and the reason for a request the page refused, and the library's own
`OAuth error response` warnings from the token endpoint, among them a refresh refused because the
connection ended. None holds a token or an address. A 429 from `/oauth/token` that readers report is
`OAUTH_LIMIT`: many readers' refreshes from one tool's servers share its count, and anyone with a
ChatGPT workspace can use that count up with made-up codes. At the live test, note from how many
addresses ChatGPT's token requests come (`CF-Connecting-IP` of `/oauth/token` in Workers Logs'
invocation records), and whether the limit is ever reached. `/oauth/register` has a count of its
own per address, which grok.com's registrations share; anyone can register a client, and each
registration is a KV write that lasts 180 days unless the client is used.
`OAUTH_KV` is in no backup, so a restored tenant's reader connects again.

### Waitlist

The landing page (`website/index.html`, `#waitlist`) starts hosted sign-ups and posts cross-origin to the reader host, `https://app.readcyris.com/waitlist` (`POST /waitlist` on `cyris-hosted`). Only the reader host serves it: any other host, the apex `readcyris.com` and the operator host included, answers 404. Until a Turnstile widget is configured, the form stays disabled and shows an unavailable notice.

The form takes one email address. While sign-up is open and not full (*Opening and closing sign-up*, step 10) the Worker answers `{"ok": true, "signed_up": true}`, mails the address a sign-in link after the answer, and joins the waitlist only if the registry refuses the address as not invited (the cap filled meanwhile, or it is denied) or no link could be mailed. When sign-up is closed or full, or the registry cannot be read, the address joins the waitlist and the answer is `{"ok": true}` (ADR-0112). The answer never depends on the address, so it says nothing about who is a member, invited or denied.

To enable the waitlist:

1. Point the landing page's waitlist form at the reader host, `https://app.readcyris.com/waitlist`.
   A form that still posts to `https://readcyris.com/waitlist` gets 404 since the Worker serves two
   hosts (ADR-0033).
2. Create a Cloudflare Turnstile widget (Managed mode) covering `readcyris.com` (and `localhost` / `127.0.0.1` only if testing locally on a separate dev config).
3. Paste the public sitekey into `data-sitekey="..."` on `#waitlist-form` in `website/index.html`, then deploy the site with `bun run deploy:website`.
4. Set the Worker secret and allowed origins on `cyris-hosted`:

   ```bash
   scripts/hosted.sh waitlist-secrets
   ```

   Enter `CYRIS_WAITLIST_TURNSTILE_SECRET` (the widget's secret) and `CYRIS_WAITLIST_ORIGINS` (e.g. `https://readcyris.com`). Do not include `localhost` or `127.0.0.1` in production `CYRIS_WAITLIST_ORIGINS`.
5. Each new entry (not a repeat address, and not a refused request) posts one notice to the operator's
   Discord webhook, `[waitlist] New waitlist entry` with the entry count. It carries neither the address
   nor the note, which come from outside parties; read them with `scripts/hosted.sh waitlist`. The
   notice goes out in the background and a failed one leaves the visitor's answer as it was;
   `WAITLIST_DAILY_CAP` bounds how many a day.
6. Read signups in FIFO order, or remove an address on a deletion request:

   ```bash
   scripts/hosted.sh waitlist
   scripts/hosted.sh waitlist remove reader@example.com
   ```

   An invite removes the address's entry itself: `invite`, `inviteAddress` and a reader's first
   sign-in (by any link, a self sign-up's included) each delete it, `joinWaitlist` stores no entry for an address already in `members` or `pending_members` (it answers as a repeat submission, so nothing shows who is a member), and when the registry starts it deletes the entries of every address
   already in `members` or `pending_members`. So you never remove an invited row by hand. The
   privacy policy says an entry never invited is kept until 30 days after the hosted service opens
   to the public (owner, 2026-12-11), with no date promised for the opening. Whether sign-up up to
   a cap (*Opening and closing sign-up*, step 10) is that opening is the owner's call, not yet made
   (ADR-0111); until it is, treat it as not. Nothing purges them
   on a date: 30 days after the public opening, delete every remaining entry yourself, with
   `scripts/hosted.sh waitlist remove <address>` (the `removeWaitlist` route) for each address
   `scripts/hosted.sh waitlist` lists.

## 11. Back up every tenant daily, and drill a restore

Once a day, in the hourly tick of 04:00 UTC (`BACKUP_HOUR_UTC`) and after that tick's polls and
queued runs, the Worker exports every registered tenant, paused ones too but no deleted one, and
then the registry.
Each export goes to the R2 bucket `<backup bucket>`
([ADR-0041](decisions/0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md),
[ADR-0045](decisions/0045-the-hosted-backup-is-r2-only.md),
[ADR-0066](decisions/0066-the-hosted-export-leaves-out-what-can-be-rebuilt-and-retention-lives-in-one-file.md)).
That bucket is in the Cloudflare account. The second copy, outside it, is a daily pull of each
day's exports to your own Mac or Linux machine, `scripts/pull_hosted_backup.py` (11.5, ADR-0066).
It exists now, and the privacy policy says so; until you install its LaunchAgent or timer, no copy outlives the account:

```
<YYYY-MM-DD>/<tenant>.jsonl.gz
<YYYY-MM-DD>/_registry.jsonl.gz
```

Each file is a gzip of JSON lines, every table of that database with its rows, indexes, triggers
and views, with two exceptions in a tenant's export:

- It leaves out the pages of its issues older than `exported_issue_days` (14): each issue page and
  raw page dated before the 14 UTC days that end on the export's date. It keeps every other page,
  such as the archive and the icon, and every issue's `digests` row. A restore's missing pages are
  rebuilt by the tenant's first run (11.3).
- It leaves out every row of the RSS buffer, `articles`, and keeps the table. The tenant's next
  poll refills it from its feeds, and what a run took from it is already in `stored_articles`.

Its last line counts the rows left out, by table (`left_out`). The registry's export leaves out the
Claude identity rows and every row of `waitlist_attempts` too (both in its `left_out`, ADR-0105): a Claude link is in no backup,
so a restored registry has none and each reader links Claude again; Google's are carried.
`exported_issue_days`, and
`backup_days` below, are keys of `workers/app/src/hosted_legal.json`, which holds the export and
archive retention numbers: change one there and redeploy (ADR-0066). The RSS buffer's 8 days and
the session and audit periods are still constants in code.

Each step that fails is posted to the operator's webhook with the tenant (or
`_registry`) in front and the step in the headline: the tenant listing, the export or the R2 write (a missing R2 binding is
posted once, under the name that stands for every export). The next
tenant's export goes on. A backup whose R2 writes all succeed posts nothing. A tenant whose
export is over `MAX_DUMP_BYTES`, 32 MiB less 64 KiB compressed, fails its export with an alert every day until the dump streams
(ADR-0041). The window, the buffer left out and the content clearing slow a heavy tenant's growth but do
not stop it; ADR-0066 estimates the limit is reached between mid-2027 and 2028, to be replaced
by per-table sizes measured from a real export.

A backup that never ran, because its tick was skipped, or that was cut off by the cron's
15-minute limit, sends none of those alerts. So the tick two hours later, at 06:00 UTC
(`BACKUP_CHECK_HOURS`), looks for that day's `_registry` export in R2. The registry is exported
last, so its key is there only if the backup reached its end. If it is missing, one alert,
`every export` in front, says the backup is not confirmed. Run `scripts/hosted.sh backup`
(11.2) to make that day's exports. The same alert follows a day whose registry export failed on
its own, already alerted at 04:00.

### 11.1 Create the bucket and its retention (once)

Retention is not in code. The bucket deletes old exports by a rule of its own, and the period
is `backup_days` in `workers/app/src/hosted_legal.json`, the one the privacy policy tells readers.
`scripts/r2_backup_lifecycle.sh` reads it from there, and `tests/test_hosted_config.py` holds the
script to it: a different period is a change to that file, and to the policy's date.

Create the bucket (step 1) and give it a rule that deletes every object `backup_days` days after
upload ([object lifecycles](https://developers.cloudflare.com/r2/buckets/object-lifecycles/)):

```bash
CLOUDFLARE_ACCOUNT_ID=<trial account id> CYRIS_HOSTED_BACKUP_BUCKET=<backup bucket> scripts/r2_backup_lifecycle.sh
```

The script can be rerun after `backup_days` changes: it removes the rule `expire-exports` (a
wrangler "not found in configuration" is taken as "none yet"; any other failure stops it), then adds
it with `--force`, so that no answer of "no" to the prompt leaves the bucket without a rule while
the script exits 0. Between the remove and the add the bucket has no rule; if the add fails the
script exits non-zero and says so, and must be rerun.
`scripts/r2_backup_lifecycle.sh --dry-run` prints the two wrangler commands and runs neither. The rule's
prefix is left empty, so it covers every date's folder. The flags are the
[Wrangler R2 reference](https://developers.cloudflare.com/workers/wrangler/commands/r2/)'s; the
command was not run when this was written, so check the rule with
`bun x wrangler r2 bucket lifecycle list <backup bucket>` afterwards. In the dashboard, the same rule
is R2 > `<backup bucket>` > Settings > Object Lifecycle Rules (*label unverified*).

### 11.6 The daily copy of readings

In the same 04:00 UTC tick, after the backup, the Worker copies the readings of every tenant that
is not pending deletion or deleted (paused ones too) to the R2 bucket `<reading bucket>`
(`READING`, `workers/app/src/hosted_reading_export.js`). It adds no cron. Create the bucket before
the deploy (step 1); it has no lifecycle rule, so its objects stay until you delete them, and
`scripts/r2_backup_lifecycle.sh` does not touch it.

A reading is a row of a tenant's `reading_views`, copied once it has been open 24 hours and not
copied before. A day writes at most one object, `<random UUID>.ndjson`, holding every tenant's rows
of that day in a random order; a day with no row due writes none. A line has these fields and no
others:

```
{"opened_date":"2026-11-21","opened_hour":6,"hours_after_issue":5,"visible_minutes":2,"channel":"page","layers":{},"clicks":0}
```

`opened_date` and `opened_hour` (0-23) are on the tenant's registry time zone, UTC when it has
none; `hours_after_issue` is whole hours from the issue's save to the open; `visible_minutes` is
the visible time rounded to a whole minute; `layers` and `clicks` are the row's, as the page
reported them. The object's name, its content and its metadata (a content type only) hold no tenant,
address, issue, row id or exact time. R2 itself records when it was uploaded.

A row is marked copied (`copied_at`, in the tenant's own database) before the object is written, so
in normal running no row is copied twice, and a rerun of the tick copies nothing again. A restore of a
backup into a tenant (the restore runbook) brings back the `copied_at` the backup held; the backup is
taken before the tick copies, so a row the backup held unmarked is copied again after a restore. A write to R2 that fails loses
that day's rows rather than repeating them: it is logged as `hosted reading copy failed` with
`step: "write"` and the number lost, and posts no alert. A tenant whose rows cannot be read is logged
the same way, with its id, and the others go on; the backup is unaffected. Without a `READING`
binding nothing is read, so nothing is marked. A tenant's `reading_views` rows are in its backup
as before; the copy is kept after the tenant is deleted.

To read a day's object:

```bash
CLOUDFLARE_ACCOUNT_ID=<trial account id> bun x wrangler r2 object get <reading bucket>/<uuid>.ndjson --file reading.ndjson --remote --config wrangler.hosted.toml --env-file /dev/null
```

### 11.2 Run a backup now, and read it

```bash
scripts/hosted.sh backup
```

This runs today's backup at once, as the 04:00 tick would (`POST /hosted/backup`). It answers
`{date, exports, r2, bytes, failed}`: `exports` counts the exports made, every tenant and the registry when none failed, and
`r2` should equal it. `failed` names each failed step, which the webhook was also told
of. Check the R2 copy, and read it back into an ordinary SQLite file on your machine:

```bash
CLOUDFLARE_ACCOUNT_ID=<trial account id> bun x wrangler r2 object get <backup bucket>/<YYYY-MM-DD>/alpha.jsonl.gz --file alpha.jsonl.gz --remote --config wrangler.hosted.toml --env-file /dev/null
python3 scripts/backup_to_sqlite.py alpha.jsonl.gz alpha.sqlite3
```

The script prints each table's row count. These are a tenant's data: delete the local files when you are done.
Reading a copy this way goes to R2 with your Cloudflare credentials, not through the Worker's
operator routes, so the audit log does not record it (ADR-0056), and the privacy policy says so.
Read a copy only for the reasons the policy names, such as a reader's request for theirs.

### 11.3 Drill a restore into a new tenant id

```bash
scripts/hosted.sh restore <YYYY-MM-DD> alpha alpha-restored
scripts/hosted.sh register alpha-restored paused
```

`restore DATE TENANT NEW_TENANT` loads TENANT's R2 export of that UTC day into NEW_TENANT
(`POST /hosted/tenants/<new>/restore?date=D&from=T`). TENANT may be a deleted tenant, whose exports
stay until they expire: that undoes your own mistaken deletion, into a new id, and is never done
for a tenant deleted at a reader's request (*The privacy policy and terms*). It refuses with 409 an
id the registry already holds, of any status, a deleted one's included, or whose database already
holds a table. It refuses with 400 an
id no tenant may take, and with 404 a day with no export; in each case it writes nothing. The
answer lists each table with the rows it restored in `restored`. Its `issue_pages_left_out` counts
the pages of older issues the export left out, and `buffer_rows_left_out` the RSS buffer's rows
(11). The restore is one transaction, so a restore
that fails leaves the new id empty, and running it again is safe. Registering the id paused lets
the operator's routes read it while no tick polls or runs it.

To check the drill, run `scripts/hosted.sh check` right after 11.2's `backup`, before the next
hour's tick polls `alpha` again. `check` prints `SKIP alpha-restored: paused` and does not judge the
copy: its rows and page are `alpha`'s. Its report for `alpha` lists `tables`, each with its row count.
The restore's `restored` must list the same tables with the same counts, with two exceptions.
`hosted_pages` is short by exactly `issue_pages_left_out`, and `articles`, the buffer, is 0. To compare rows rather
than counts, `cyris --tenant alpha-restored` (step 8, *Reading or changing one tenant from the
CLI*) reads the registered, paused id the way `cyris --tenant alpha` reads `alpha`. To replace a lost tenant, revoke its reader from the old id and invite them to the new one (step 10), and
resume it with `register alpha-restored active`. Give it a schedule (step 5) and a newsletter
address too: neither is in a tenant's own export, since both are the registry's. To retire a
drill's id, delete it with `scripts/hosted.sh delete-tenant alpha-restored`; the id stays in the
registry as deleted and is never taken again.

**Rebuilding the pages the export left out.** When `issue_pages_left_out` is above 0, the
restored site's archive still lists those issues, but their pages answer 404. Every issue's
content is in its restored `digests` row. The tenant's first run renders each issue whose page
the site lacks from that row, with the run's own templates, and writes the archive again. It
rebuilds the raw page from the articles as they are at that run (`_republish_missing` in
`src/cyris/service_layer/run_digest.py`). So the pages come back at the tenant's first run once
it is replaced as above: `active`, with a schedule and its reader invited. The tick queues no run
for a tenant without a reader or a schedule, and `POST /hosted/tenants/<new>/run` (step 7) starts
one for an `active` tenant with a schedule. The run also makes that period's issue, and spends the
tenant's model budget as any run does. Its `run_summary` log line (`scripts/hosted.sh tail`)
names each issue it republished in `republished`. An issue whose stored content no longer
validates, because `DigestContent` changed after it was saved, is named in
`republish_unreadable`. Its page cannot be rebuilt, and ADR-0066 accepts that loss. `cyris --tenant alpha-restored regenerate` is not the way, because `regenerate`
is refused for a tenant (step 8).

### 11.4 The registry: by hand

No route restores the registry: it makes its own tables as it starts, so a restore would collide
with them. Its export is the record of what to re-enter. Read it with `backup_to_sqlite.py` as in
11.2, from `<YYYY-MM-DD>/_registry.jsonl.gz`. Then use the existing routes, from the
`tenants`, `members` and `inbound_addresses` tables:

- `register` each active or paused tenant with its status (`register` takes no other);
- `schedule` each one with its `digest_times`, `timezone`, `daily_run_cap` and
  `max_digest_times`, and `budget`
  each `monthly_ai_budget_usd` that is set;
- `sign-up CAP`, if you set a sign-up cap;
- `invite` each member again, and `invite EMAIL` for each address in `pending_members`, which mails
  each reader a new link; a tenant takes one, and a
  second is refused (ADR-0060). Skip an address held in `test_accounts`, which no mail can reach.

What cannot be re-entered: sessions, sign-in links, MCP tokens, readers' Google links, the waitlist,
the list of addresses denied sign-up, the marks of test readers (`test_accounts`), AI tools' connections, the vote key,
spend, the audit log and the `issue_mails` rows, so an issue mailed before the loss may be mailed
again by a rerun of it. Readers sign in again, connect their AI tools again, open pages get a new vote token, and a month's spend starts over. A tenant's newsletter
address cannot be set either, only rotated to a new one, so each newsletter's sender must be
told the new address (step 9).

### 11.5 Pull a second copy to your own machine (daily)

The second copy, outside the Cloudflare account (ADR-0066). `scripts/pull_hosted_backup.py` runs on
your Mac or a Linux machine of yours and reads R2 with your own wrangler login, never through the Worker, so the Worker holds no
new credential. Like 11.2's reads, the audit log does not record it (ADR-0056), and the privacy
policy says so.

```bash
CLOUDFLARE_ACCOUNT_ID=<trial account id> CYRIS_HOSTED_BACKUP_BUCKET=<backup bucket> uv run python scripts/pull_hosted_backup.py [DEST]
```

DEST defaults to `~/cyris-backup`, one folder per UTC date holding that day's
`<tenant>.jsonl.gz` and `_registry.jsonl.gz`. A run does this:

- **The newest day** is today's UTC date if its `_registry` export is in R2, else yesterday's.
  The registry is exported last, so its key says the day's backup reached its end, and its
  `tenants` table names every tenant export of that day: each tenant not `deleted`.
- **Each export** is downloaded into `DEST/.incoming` and read whole by `backup_to_sqlite.py`'s
  reader: the gzip, every line, and the end line's counts. Only when every one reads does the
  folder take the day's name. Each file is flushed to disk before its rename, and the folder
  before and after the day's, so a power cut cannot leave a truncated file in a day that a later run
  would count as held. A day already held is not downloaded again, so a second run in a day changes
  nothing.
- **Rotation**: it keeps the sets of the newest `local_daily_copies` (7) dates, and the newest set
  of each of the `local_weekly_copies` (4) ISO weeks among the older ones. With every day pulled
  that is 11 sets, the oldest at most 28 days old. Both numbers are keys of
  `workers/app/src/hosted_legal.json`: change one there and the next run follows it. These
  deletions wait until the newest day's set is held.
- **The age cap**: the first thing every run does, before it reads `CLOUDFLARE_ACCOUNT_ID` or the
  copy counts, takes the lock or makes DEST, so a run that then fails still deletes each set on the
  `backup_days` (30)th day after its date, the date 11.1's rule expires that day's exports in R2.
  It reads only `backup_days` from `hosted_legal.json`; if the file or that key cannot be read it
  uses 30 (`AGE_CAP_FALLBACK_DAYS`, the number the file holds), because deleting nothing would
  break the policy. So set D is gone at the first run on UTC date D + 30. With the agent below at
  07:00 UTC, that is at most 30 days and 3 hours after the 04:00 UTC export, within the longest
  stay in the backups the policy states, `backup_days` and `backup_removal_hours`. A Mac off or
  asleep through that day deletes it at its next run, on wake or at login; a Linux machine does
  so at its next boot or resume (the timer's `Persistent=true`). The privacy policy says exactly
  this. It holds only while the agent or timer runs: a Mac logged out, an agent booted out, a Linux
  timer disabled or with no lingering and no login, or `uv run` unable to start (a changed lock
  file with no network) deletes nothing.
- **At rest**: the policy says the copies are on an encrypted disk, so it refuses unless DEST is on
  the home folder's volume, and then, by platform:
  - On a Mac, `fdesetup status` says FileVault is on. It leaves DEST out of Time Machine
    (`tmutil addexclusion`), whose disk would keep every set past 30 days. The exclusion does not
    reach APFS local snapshots, which are of the whole volume: they may keep a deleted set for up
    to about 24 hours after its deletion (not verified).
  - On Linux, the block device under DEST (`findmnt -no SOURCE --target DEST`, a btrfs
    `[/subvolume]` suffix stripped) is on dm-crypt: `lsblk -s -no TYPE` on it lists `crypt`. And no
    snapper config snapshots DEST: for each file in `/etc/snapper/configs` it reads `SUBVOLUME=`
    and refuses when that path is on the same mount as DEST (`findmnt -no TARGET --target`), since
    that config's snapshots would keep a deleted set past 30 days, as Time Machine would. A
    machine with no `/etc/snapper/configs` passes this. On a LUKS btrfs layout whose `/home` is its
    own subvolume, a snapper config for `/` snapshots only the root subvolume and passes; if `/home`
    is not a separate mount, it refuses, and the fix is to exclude DEST from that config or move it
    to its own subvolume.
  - On any other platform it refuses.

  So an external disk will not do. DEST is made mode 700.

Each run prints one line: `<UTC time> <what it did>` on stdout with exit 0, or
`<UTC time> FAILED: <why>` on stderr with exit 1. It fails on:

- no `CLOUDFLARE_ACCOUNT_ID` or `CYRIS_HOSTED_BACKUP_BUCKET` (the age cap has already run), another
  pull holding DEST's lock, a DEST the at-rest check refuses, or a wrangler error, such as an
  expired login: run `bun x wrangler login` again;
- neither today's nor yesterday's `_registry` in R2. The Worker's 06:00 check has already alerted
  the webhook for today's (11);
- an export that does not read whole (cut short or corrupt, either way the one line names the
  file), or a tenant the registry lists whose export R2 lacks, because its export failed at 04:00,
  which the webhook was also told. One tenant's failed export fails the whole day: the healthy
  tenants' exports are not kept either, and there is no fallback to yesterday. A tenant over the
  export limit fails its export every day, so the pull fails every day too and stops adding sets.
  The age cap then empties the folder within 30 days, so fix the export before then.

A failed run keeps nothing of the newest day and deletes no set except by the age cap. Nothing posts
the failure anywhere: the LaunchAgent's log, or on Linux the service's journal, is where it shows.
Read its last line, or the agent's last exit code, whenever you read the webhook's backup alerts:

```bash
# Mac
tail -n 3 ~/Library/Logs/cyris-backup-pull.log
launchctl print gui/$(id -u)/com.cyris.hosted-backup-pull | grep "last exit code"
# Linux
journalctl --user -u cyris-backup-pull -n 3
systemctl --user show cyris-backup-pull -p Result -p ExecMainStatus
```

On Linux a failed run leaves the unit `failed` (`Result=exit-code`, `ExecMainStatus=1`), and the
`FAILED: <why>` line is in the journal.

**The LaunchAgent (Mac).** Save this as `~/Library/LaunchAgents/com.cyris.hosted-backup-pull.plist`,
with `YOU`, the clone's path, the account id, the backup bucket's name and the paths `which uv bun`
prints put in. launchd expands neither `~` nor `$HOME`, so every path is absolute:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.cyris.hosted-backup-pull</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/uv</string>
    <string>run</string>
    <string>python</string>
    <string>scripts/pull_hosted_backup.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/YOU/src/cyris</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>CLOUDFLARE_ACCOUNT_ID</key>
    <string>TRIAL_ACCOUNT_ID</string>
    <key>CYRIS_HOSTED_BACKUP_BUCKET</key>
    <string>BACKUP_BUCKET</string>
    <key>PATH</key>
    <string>/Users/YOU/.bun/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>15</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/Users/YOU/Library/Logs/cyris-backup-pull.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/YOU/Library/Logs/cyris-backup-pull.log</string>
</dict>
</plist>
```

- `Hour` is the Mac's local time. Pick one at least an hour after 06:00 UTC, the backup's check:
  15 in Taipei (UTC+8) is 07:00 UTC. A Mac asleep then runs it when it wakes. A Mac turned off
  skips it, and `RunAtLoad` runs it at the next login. A run before 04:00 UTC finds yesterday's set
  and exits 0.
- It runs whatever the clone at `WorkingDirectory` has checked out, with that clone's `uv`
  environment, so keep that clone on `main`. The `PATH` must reach `bun`, for wrangler, and
  `/usr/bin`, for `fdesetup` and `tmutil`.
- The script keeps wrangler's own output to itself, so the log holds its one line a run.

Install it once, run it once now, and read the result:

```bash
plutil -lint ~/Library/LaunchAgents/com.cyris.hosted-backup-pull.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.cyris.hosted-backup-pull.plist
launchctl kickstart gui/$(id -u)/com.cyris.hosted-backup-pull
tail -n 1 ~/Library/Logs/cyris-backup-pull.log
```

After an edit of the plist, `launchctl bootout gui/$(id -u)/com.cyris.hosted-backup-pull` and
bootstrap it again. To stop the copies, boot it out and delete `~/cyris-backup`. None of this
was run when this was written: the script's tests mock R2 and the Mac's tools, so check the first
run's line, and that `tmutil isexcluded ~/cyris-backup` says `[Excluded]`.

**The systemd timer (Linux).** Save this as `~/.config/systemd/user/cyris-backup-pull.service`,
with `YOU`, the clone's path, the account id, the backup bucket's name and the directories
`which uv bun` prints put in.
systemd expands neither `~` nor `$HOME` in `WorkingDirectory`, `Environment` or an absolute
`ExecStart`, so every path is absolute:

```ini
[Unit]
Description=Pull the hosted backups from R2 to this machine

[Service]
Type=oneshot
WorkingDirectory=/home/YOU/src/cyris
Environment=CLOUDFLARE_ACCOUNT_ID=TRIAL_ACCOUNT_ID
Environment=CYRIS_HOSTED_BACKUP_BUCKET=BACKUP_BUCKET
Environment=PATH=/home/YOU/.bun/bin:/home/YOU/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/home/YOU/.local/bin/uv run python scripts/pull_hosted_backup.py
```

and this as `~/.config/systemd/user/cyris-backup-pull.timer`:

```ini
[Unit]
Description=Pull the hosted backups daily

[Timer]
OnCalendar=*-*-* 07:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

- `OnCalendar` names UTC, so it needs no conversion: 07:00 UTC is at least an hour after 06:00
  UTC, the backup's check. `Persistent=true` makes a run missed while the machine was suspended
  or off happen at the next boot or resume. A run before 04:00 UTC finds yesterday's set and
  exits 0.
- It runs whatever the clone at `WorkingDirectory` has checked out, with that clone's `uv`
  environment, so keep that clone on `main`. The `PATH` must reach `bun`, for wrangler, and `uv`;
  `findmnt` and `lsblk` are in `/usr/bin`.
- The service's output, one line a run, goes to the journal.

Install it once, let it run without a login, run it once now, and read the result:

```bash
systemctl --user daemon-reload
systemctl --user enable --now cyris-backup-pull.timer
loginctl enable-linger "$USER"
systemctl --user start cyris-backup-pull.service
journalctl --user -u cyris-backup-pull -n 3
```

`enable-linger` keeps the user's systemd running with nobody logged in, so the timer fires at 07:00
UTC without a login; without it the timer runs only during a session. After an edit of either
file, run `daemon-reload` again. To stop the copies, `systemctl --user disable --now
cyris-backup-pull.timer` and delete `~/cyris-backup`. None of this was run when this
was written: the script's tests mock R2 and the machine's tools, so check the first run's line,
and that `lsblk -s -no TYPE "$(findmnt -no SOURCE --target ~/cyris-backup | sed 's/\[.*//')"`
lists `crypt`.

To restore from a local copy rather than R2, `backup_to_sqlite.py` reads any of its files as in
11.2. `restore` (11.3) reads only R2.

## 12. Tear down (when you are done)

```bash
scripts/hosted.sh delete
```

This asks for the account and a `yes`, then deletes `cyris-hosted` and its Durable Objects,
tenant databases and the registry included. Afterwards, check the dashboard's Containers page (*label
unverified*) for a leftover `cyris-hosted-tenantcontainer` application, and delete the Access
application from step 2. The sending domain stays onboarded to Email Sending until you remove it
there. The backup bucket is kept: delete `<backup bucket>` in R2
(`bun x wrangler r2 bucket delete <backup bucket> --config wrangler.hosted.toml --env-file /dev/null` once it is empty)
yourself, when you no longer want the exports. The reading bucket, which has no lifecycle rule, and
the `OAUTH_KV` namespace are kept too: delete `<reading bucket>` the same way, and the namespace in
the dashboard *(label unverified)*.
