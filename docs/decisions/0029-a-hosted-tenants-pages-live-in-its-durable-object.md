---
status: accepted
date: 2026-11-18
decision-makers: ""
---

# A hosted tenant's pages live in its Durable Object, and the hosted Worker serves them as a reader site at its root

> Amended by [ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md) (proposed, 2026-12-02): a tenant whose reader asked for its deletion is served one Worker page, the one that cancels it, on every page of its site.

> Rewritten 2026-12-01: the reader site is at the reader host's root, and no URL names a tenant
> (the owner's decision of 2026-11-23). Until then the Worker served each tenant's site under
> `/t/<tenant>/`. Where the pages live is unchanged; where and how they are served is
> "Where the reader site is" below.

## Context and Problem Statement

A self-hosted run publishes its pages to one Cloudflare Pages project
([ADR-0004](0004-publish-over-pages-rest-without-r2.md)), and the app Worker proxies that project
to readers ([ADR-0010](0010-the-digest-stays-static-behind-the-app-worker.md)). Until this
decision a hosted tenant's run published nothing: its issue stayed in its `digests` table
([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md)).

Hosted mode runs many tenants from one Worker. Pointing their runs at the one Pages project would
push every tenant's manifest into the same site, where each full-snapshot deploy would fight the
others. The pages are rendered in the container with Jinja (`adapters/output/html_digest.py`),
which the Worker cannot run. Where a hosted tenant's pages live, and what serves them, was
undecided.

Once each tenant had its own sign-in
([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), the tenant id in the reader's URL
was a second answer to a question the session already answered: which tenant a request is for.

## Decision Drivers

* A tenant's pages must be readable only by that tenant's readers, and only after sign-in.
* No reader URL names a tenant: the session alone decides whose pages a request reads, so a URL a
  reader shares, or one left in a log or a referrer, says nothing of which tenants exist.
* A tenant's data should have one home, which keeps deleting, backing up, and later sharing or
  searching it simple.
* Serving a page must not wake a container (ADR-0010's reason).
* The self-hosted deployment must keep publishing to Pages as it does.
* `service_layer/` and `domain/` stay unchanged (`docs/architecture.md` §8).
* A Durable Object statement is at most 100 KB, and a raw page is about 105 KB. One value is at
  most 8 MiB.

## Considered Options

* Store the rendered pages in the tenant's Durable Object, and serve them from the hosted Worker
* One Pages project per tenant
* Render each page in the Worker on request

## Decision Outcome

Chosen option: "store the rendered pages in the tenant's Durable Object", decided by the human on
2026-11-18. The cost is small. An issue is about 45 KB and a raw page about 105 KB, so 100
tenants for a year is about 11 GB, about US$1.2 a month of Durable Object storage. The data then
has one home. The other two options each need something hosted mode lacks: an account-level
resource per tenant, or Jinja in the Worker.

How it is built:

* `HostedPages` (`src/cyris/adapters/output/hosted_pages.py`) fills the seam the Pages publisher
  fills: `publish_site`, `page_serves` and `site_filenames`. `bootstrap.build_deps` wires it
  whenever the store carries a tenant id, whatever `html_output` and `promote` say, and wires no
  Pages publisher. A hosted run renders its pages as every run does and writes each one through
  the gateway (ADR-0028) into the tenant's `hosted_pages` table. The body is always a bound
  parameter, never part of the statement. The digest page is written last, so its raw page and
  the archive are in the table before it is. A write that changes no row fails the publish, and
  so does a file that is not HTML or SVG, or bytes that are not UTF-8.
* `hosted_pages` is created by `src/cyris/adapters/store/hosted_schema.sql`, a file of its own and
  not part of `schema.sql`. A self-hosted D1 or a local install's file therefore never gains a
  table it does not use. Two paths apply the file, as two apply `schema.sql`: the operator's seed
  (`workers/app/src/hosted_seed.js`) and a hosted container's first load
  (`bootstrap.load_effective_config`). So a tenant seeded before this change gets the table on
  its next run.
* The hosted Worker serves the site at its reader host's root ("Where the reader site is" below,
  `workers/app/src/hosted_pages.js`), to a reader's session, from the object of the tenant the
  registry bound that session to. Nothing in the request names a tenant, so no path can return
  another tenant's page. The rows keep their file names (`/<date>-<period>.html`, its `-raw`
  page, `/index.html`, `/favicon.svg`), and `digests` keeps its key `(date, period)`: only the
  URL maps to them. `/` is the latest issue: the most recently saved issue in `digests` whose
  digest page the site holds, which is also the issue the archive leads with.
* The reader's type size ([ADR-0013](0013-reader-type-size-is-injected-by-the-worker.md)) carries
  over unchanged. Each tenant's `digest.type_scale` is read from its own object and injected by
  the same `sized` that the default Worker uses. A stored page has no validators to drop, and it
  is served `Cache-Control: no-store`: one URL serves each tenant's reader their own page, and an
  HTML page carries the session's vote token
  ([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md)), so no cache,
  the browser's included, keeps one.
* The digest link is `https://<reader host>/<YYYYMMDD>-<n>`. The reader host is one grade-B
  setting, `CYRIS_STORE_HOSTED_READER_HOST` (`[store] hosted_reader_host`); until 2026-11-30 it
  was `CYRIS_STORE_HOSTED_DOMAIN`, one host for readers and operator alike
  ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md) has the split).
  `wrangler.hosted.toml` sets it in its vars, beside the custom-domain route that attaches it. The
  Worker hands it to every tenant container, and it does not start a run without it. In the
  container, a tenant id needs it and it needs a tenant id. `bootstrap` answers `run_digest`'s
  Worker-domain lookup with the reader host, and `Deps.issue_path` with the issue's reader URL
  (`ReaderSiteLinks.issue`); None, as in every other edition, keeps the slug.
* Every link a page makes to its own site, and the mail's raw-page and archive links, come from one
  URL builder, `html_digest.SiteLinks`, which `HtmlDigestWriter`, the settings page renderer and
  the mail take as `links`, as they take `settings_path`. Its default is the file names a
  self-hosted page has always linked, byte for byte. A hosted run's is `ReaderSiteLinks`
  (`src/cyris/adapters/output/hosted_pages.py`), and the shared settings page is built with it
  (`scripts/build_shared_settings.py`). The self-hosted URLs move in a card of their own.

### Where the reader site is

The owner decided on 2026-11-23 that a reader's URL names no tenant, and that the site starts at
the reader host's root, `app.readcyris.com/`:

| URL | What it serves |
|---|---|
| `/` | the latest issue; with no session, a 302 to `/login` |
| `/issues` | the archive (stored as `/index.html`) |
| `/<YYYYMMDD>-<n>` | one issue; `n` is its period's fixed number, morning 1 and evening 2, always present |
| `/<YYYYMMDD>-<n>-raw` | that issue's raw page, which the issue links |
| `/favicon.svg` | the site's icon |
| `/settings`, `/api/settings`, `/api/sources`, `DELETE /api/sources/<name>` | the settings page and its JSON ([ADR-0043](0043-one-settings-page-an-edition-locks-a-key.md)) |
| `POST /api/vote` | a vote, by the page's token and no cookie (ADR-0039) |

The root is split by shape: a path of a page's shape (an issue number, `/issues`, `/favicon.svg`,
`/`) is the site's, `/settings` is the shared page, and every other path is one of the Worker's own
routes (the sign-in, the legal pages, the waitlist, the vote, the settings JSON) or the one 404. An
issue number fixed per period keeps an issue's URL the same whichever periods a tenant's schedule
runs. `ISSUE_ROUTE`, `ISSUE_PERIODS`, `ARCHIVE_PAGE` and `ASSET_PAGES` in `hosted_pages.js` and
`ISSUE_NUMBERS` and `ReaderSiteLinks` in `hosted_pages.py` are the two sides, and
`tests/test_hosted_config.py` holds them to one shape. The hosted pages under `/t/<tenant>/` were
never announced, so no old URL is redirected: each is a 404.

What hosted mode replaces of the earlier decisions:

* Of ADR-0004, hosted mode replaces the destination: no Pages project, no Pages REST call, and no
  `pages_manifest` or `pages_deploy_receipt` rows. ADR-0004's reason for keeping only the file
  list does not apply to a tenant, because the tenant's own object holds the bytes themselves.
  The archive guards (the live index check and the shortfall tolerance) exist to stop a wrong
  database from deploying over a live site. A tenant's site has no separate store that could
  disagree with its database, so hosted mode has no such guard.
* Of ADR-0010, hosted mode keeps the reason, that a page view must not wake a container, and
  replaces the means. The Worker reads a stored page from a Durable Object instead of proxying
  Pages. It also replaces the stance on access: a tenant's pages are never public, because every
  hosted path sits behind sign-in.
* The self-hosted deployment is unchanged. `wrangler.toml`, `index.js` and the Pages publisher
  wiring for a store without a tenant id are as before, and a self-hosted D1 has no
  `hosted_pages` table.

### Consequences

* Good, because each tenant's pages, issues and rows live in one object. Deleting the tenant's
  object deletes all of them, and a later backup or export has one place to read.
* Good, because a page view costs one Worker request and one or two Durable Object reads. It
  never wakes a container, and no shared Pages project or per-tenant account resource is needed.
* Good, because `digests` still holds each issue's `DigestContent`, so a page can be rendered
  again from it. A run already republishes any issue its site lacks (`_republish_missing`), and a
  tenant's issues stored before this change reach its site on its next run.
* Good, because `service_layer/` and `domain/` did not change. The page store is an adapter
  behind the publisher seam.
* Good, because no URL names a tenant, and the site's links are short and the same for every
  reader.
* Bad, because a page's paths and the Worker's routes share the root, so a new Worker route must
  not take a page's shape, and a page's shape must not take a route's. The split by shape
  (`isSitePath`) and `workers/app/test/hosted.test.js`'s list of reader paths hold that.
* Bad, because one URL serves every tenant's page, so no page may be cached, even by the browser.
* Bad, because `run_digest` learns an edition's link shape through `Deps.issue_path`, an optional
  callable that does no IO (`docs/architecture.md` §8).
* Neutral, because the hosted mail is still not sent; when it is, it takes `ReaderSiteLinks` as
  `links`, and its archive link is `/issues`.
* Bad, because a page is about 45 to 105 KB of Durable Object storage per issue, about 11 GB for
  100 tenants over a year, against nothing for the bytes a Pages project holds.
* Neutral, because a value is at most 8 MiB. A page that large would fail its own write, and that
  run's status would be `publish_failed`. No page this system renders comes close.

### Confirmation

* `tests/test_hosted_pages.py` holds `HostedPages` to the seam. It checks that each page is
  written with its type, that the digest page is written last, that a page over 100 KB is bound
  rather than written into the statement, and that `hosted_pages` is not in `schema.sql`.
* `tests/test_hosted_run_wiring.py` checks the run itself. A hosted run is wired to its own site
  and to no Pages publisher, and a self-hosted one still publishes to its Pages project. A hosted
  run writes its digest and raw page into the tenant's table and sends no request outside, and
  its links and its notifications' links point at the hosted domain. A page over 100 KB round
  trips through the gateway, and an issue the site lacks is republished into it.
* `workers/app/test/hosted_pages.test.js` checks the serving side. The latest issue, an older one,
  a raw page, the archive and the icon answer 200 at their reader URLs to the tenant's session,
  and with no session every one sends the reader to sign in. Two tenants' readers get their own
  pages at the same URLs, the old `/t/<tenant>/` paths and the files' own names are a 404, a page
  over 100 KB is served whole, the tenant's type size is injected, and every page answers
  `no-store`. `workers/app/test/hosted.test.js` holds the root's split: the pages' shapes and the
  Worker's routes are served, and any other path is a 404.
* `tests/test_html_digest.py`, `tests/test_email_digest.py` and
  `tests/test_build_shared_settings.py` hold every link of a hosted page, mail and settings page
  to the reader URLs, and the default links to a self-hosted page's own.
* `tests/test_hosted_config.py` holds the reader URL's shape, the issue numbers, the archive, the
  icon, the settings page and the interest map to one shape on both sides.
  `tests/test_residency_covers_schema.py` holds `hosted_pages` to its §4 row.
* The human's check on the trial account is `docs/hosted-tenants.md`: the runbook's check fetches
  each tenant's latest page through the operator's copy, and the sign-in check opens every link
  of a reader's pages.

## Pros and Cons of the Options

### Store the rendered pages in the tenant's Durable Object

* Good, because the data has one home, and isolation is ADR-0028's: one object per tenant.
* Good, because the pages are rendered once, by the code that renders them today.
* Bad, because pages take Durable Object storage, about US$1.2 a month for 100 tenants over a
  year.

### One Pages project per tenant

* Good, because the self-hosted publisher and its guards would run as they are.
* Bad, because every tenant would be an account-level project created through the REST API,
  which ADR-0028 avoided for tenants' databases: 1,200 requests per 5 minutes across the account.
* Bad, because a project is public at `<name>.pages.dev`, whatever the Worker in front of it
  checks.
* Bad, because a tenant's data would live in two homes, its object and its project.

### Render each page in the Worker on request

* Good, because only `digests` would be stored, and every page would follow the current
  templates.
* Bad, because the Worker cannot run Jinja. The templates would have to be ported to JavaScript
  and kept in step, or each page view would wake the container, which is what ADR-0010 avoids.

### Where the reader site is: at the root, or under `/t/<tenant>/`

At the root, by the session (chosen, 2026-11-23):

* Good, because no URL names a tenant, and the session, which already decides whose pages a
  request may read, is the one place that does.
* Bad, because the site's pages and the Worker's routes share one namespace, split by shape.
* Bad, because no page may be cached.

Under `/t/<tenant>/` (2026-11-18 to 2026-11-30):

* Good, because the site had a prefix of its own, and its pages could link each other relatively.
* Bad, because every link, shared or logged, named the tenant, and the Worker had to check the
  path's tenant against the session's, answering one fixed 404 for any other.

## More Information

* `docs/architecture.md` §4 has the row for `hosted_pages`. §5 grades the reader host, and §6
  describes hosted serving and the reader site's URLs.
* `docs/hosted-tenants.md` is the trial runbook. Its check step fetches each tenant's latest
  page.
* Tenant sessions ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)) put the
  per-tenant sign-in in front of the site. Tenant mail sends the notifications this decision only
  links, and the self-hosted edition's own move to these URLs is a card of its own.
