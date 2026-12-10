---
status: proposed
date: 2026-12-10
decision-makers: "the owner"
---

# The operator dashboard reads the hosted Worker's traffic from Cloudflare's GraphQL Analytics, with a token of its own

## Context and Problem Statement

The operator's dashboard shows run health, users and AI cost, all from the registry's own tables.
The registry knows nothing about HTTP: how many requests the hosted Worker answers, how many end in
a 5xx or an uncaught exception, and how long a request takes. The owner wants those on the same
page, for the last 30 days, to see the service as a reader does.

Where does the page read them from, and what does that read hold?

## Decision Drivers

* The page must stay read-only and its Content-Security-Policy unchanged: no script, no new origin
  for the browser.
* A new credential must be as narrow as Cloudflare lets it be, and the existing Worker tokens
  (embedding, AI Gateway) must not be widened to carry it.
* A merge that changes nothing until the operator has set the token, and a page that renders
  whole without it.
* No new place for state, and no cost on every reader request.

## Considered Options

* No traffic panel.
* Workers Analytics Engine: the Worker writes a data point per request and the dashboard queries it.
* Workers Logs / observability query: the dashboard reads the Worker's own logs.
* GraphQL Analytics: the dashboard queries the `workersInvocationsAdaptive` dataset.

## Decision Outcome

Chosen option: "GraphQL Analytics", because Cloudflare already counts every invocation, so the
Worker writes nothing and no request pays for it, and one query returns the daily requests,
5xx, exceptions and wall-time quantiles the owner asked for.

* `workers/app/src/cf_analytics.js` makes one GraphQL POST to
  `https://api.cloudflare.com/client/v4/graphql` with four aliases of the same dataset over the last
  30 UTC days: the `fetch` invocations of the hosted Worker by day, those of them that ended in a
  5xx by day, the window's own requests and wall-time quantiles (no day dimension, so the
  quantiles are the window's, not a merge of the days'), and the Worker's `cron` outcomes. It sends
  the Worker's secret `CLOUDFLARE_ANALYTICS_TOKEN` (grade C) and the account id the Worker already
  holds as `CLOUDFLARE_ACCOUNT_ID`. It never throws: no token, a non-2xx answer, a GraphQL `errors`
  array, a body it cannot read, a body that lacks an alias it asked for or holds a count or quantile
  that is not a non-negative number, or a timeout makes it answer `{unavailable: <reason>}`, and the dashboard says so
  in the panel and renders the rest of the page.
* The script name is `CYRIS_HOSTED_WORKER_NAME` (grade B, `workers/app/src/router.js`, set in
  `wrangler.hosted.toml`'s `[vars]`): the deployment's identity, which a test holds equal to that
  file's `name`.
* Wall time reaches the page in milliseconds, converted from the API's microseconds. A day with no
  traffic has no row in the answer and is filled with zeros, its latency empty.
* The read happens on each dashboard request, by the operator route, after the audit record of the
  access is written and before the page is built ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)'s
  order is unchanged). No tenant's data is in the query or the answer: they hold counts and
  quantiles of the whole Worker.
* The dashboard's Content-Security-Policy is unchanged: the charts are inline SVG drawn by the
  Worker, and the browser contacts no Cloudflare API.

### Consequences

* Good, because the Worker's request path is untouched: no write per request, no new binding, no
  new table.
* Good, because the panel degrades alone: an unset or refused token leaves the registry's panels as
  they were.
* Bad, because the token is account-wide. The permission it needs is *Account > Account Analytics >
  Read*, which Cloudflare lists as "Grants read access to account analytics" with the scope
  `com.cloudflare.api.account`
  ([API token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/),
  read 2026-12-10). So the token can read the analytics of every Worker and zone of the account, not
  just `cyris-hosted`. Neither that page nor
  [Configure an Analytics API token](https://developers.cloudflare.com/analytics/graphql-api/getting-started/authentication/api-token-auth/)
  documents any narrower scope for it, such as one script; that it cannot be narrowed is therefore
  read from their silence, not stated by Cloudflare. It reads only numbers about requests, and cannot
  deploy or change anything, so its worst use is to read the account's traffic figures. It is a
  separate token from `CLOUDFLARE_EMBEDDING_API_TOKEN` and `CLOUDFLARE_AIG_TOKEN`, which stay as
  narrow as they were.
* Bad, because the figures are estimates. The dataset's `Adaptive` suffix marks adaptive sampling,
  where the rate falls as volume grows and Cloudflare returns "an estimate derived from the sampled
  value" ([Sampling](https://developers.cloudflare.com/analytics/graphql-api/sampling/), read
  2026-12-10). The panel's note says so.
* Bad, because the window's totals and the daily rows are separate aggregates of a sampled dataset,
  so the page's 5xx rate divides the days' 5xx by the window's requests and the two may differ a
  little from the sum of the days.
* Bad, because a request that never reaches the Worker (Access refusing it at the edge, a
  Cloudflare outage) is not counted: the panel measures the Worker, not the site.
* Bad, because one more secret is set by the operator, and each dashboard view makes one call to a
  third party, with a time limit, on the operator's own page.

### Confirmation

`workers/app/test/cf_analytics.test.js` holds the mapping from the answer (microseconds to
milliseconds, zero fill, 5xx merged by date, the window's quantiles, cron failures) and each way it
answers `unavailable`, a missing alias and a count or quantile that is not a number included, with a
stubbed `fetch`. `workers/app/test/hosted_dashboard.test.js` holds that the
page renders the panel from stub data, renders the reason and still answers 200 when it is
unavailable, and keeps its policy. `tests/test_hosted_config.py` holds that the name var equals the
hosted file's `name` and that no run container is handed the token. Not yet checked against a real
account's answer to this record's query beyond the probe that fixed its shape.

## Pros and Cons of the Options

### No traffic panel

* Good, because it adds no credential.
* Bad, because the operator cannot see errors or latency a reader meets without opening
  Cloudflare's own dashboard.

### Workers Analytics Engine

* Good, because the Worker chooses the dimensions, such as a tenant or a route, and the query is
  SQL over data the Worker wrote.
* Bad, because the Worker must write a point on every request, which is new code on the path every
  reader takes, and the dataset starts empty, so it shows nothing about the days before it ships.
* Bad, because reading it still takes an API token with the same account-wide permission.

### Workers Logs / observability query

* Good, because the Worker's `[observability]` is already on.
* Bad, because the logs are events, not aggregates: counts and quantiles would be computed from
  sampled lines, and the dashboard would take on parsing, which Cloudflare's analytics already does.

## More Information

* [Metrics and analytics](https://developers.cloudflare.com/workers/observability/metrics-and-analytics/)
  (read 2026-12-10) says Worker metrics are powered by GraphQL and can be looked back on for up to
  three months, so the 30-day window is inside it.
* [ADR-0078](0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md) is the closest
  precedent: a Cloudflare token the hosted Worker holds that cannot be scoped to one resource, set
  by `scripts/hosted.sh secrets`, optional.
