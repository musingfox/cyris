# cyris-rss — hourly feed buffer on Cloudflare

Polls every RSS/Atom feed once an hour into **D1**, so the 24h digest window has
something to read. The feed list is the app's D1 `sources` table, which `/settings`
and `cyris sources push` write, and nothing else. This Worker therefore shares the
app's database, and it creates only its own tables, `articles` and `feed_health` (the app's
`schema.sql` has `feed_health` too): against a D1 the app has
never reached, every poll fails with `could not read sources from D1: … no such
table`, and with the `sources` table present but empty it logs `sources table is empty`.

Part of the Cloudflare install; the whole order is in
[docs/install-cloudflare.md](../../docs/install-cloudflare.md#optional-workers).

```
cron 0 * * * *
  → scheduled(): fetch every feed, 4 at a time → parse → insert once by URL → prune 8d after entry
  → cyris run → GET /articles?after=&before= (Bearer) → CloudflareRssSource
       → Articles → D1ArticleStore (dedups by URL again, harmlessly)
```

**Needs Workers Paid.** `wrangler.toml` raises the CPU ceiling to 300s because on
Free the scheduled handler died with *Exceeded CPU Limit* on every tick — parsing
~50 feeds of XML is far past what Free allows.

## Why this exists

Fetching at digest time misses much of a 24h window, and a buffer that is read
rather than drained loses nothing when a digest crashes:
[ADR-0001](../../docs/decisions/0001-rss-arrives-through-an-hourly-buffer.md).

## Endpoints (Bearer `RSS_TOKEN`)

| Method | Path | Purpose |
|--------|------|---------|
| GET  | `/articles?after=&before=&limit=` | Read a window; `after` and `before` are UTC in `Date#toISOString()` form (`YYYY-MM-DDTHH:MM:SS.sssZ`), compared to each row's buffer-entry time (`fetched_at`) as strings, so an offset or a missing fraction shifts the window. Newest-buffered first. Idempotent — no ack |
| POST | `/poll` | Trigger a poll manually (same code path as cron) |
| GET  | `/stats` | Row count and the oldest/newest `published_at` |

There is deliberately **no ack endpoint**: this is a retention buffer, not a
queue (ADR-0001 above). Rows age out 8 days after they entered the buffer, matching the D1ArticleStore's dedup scan.

## Deploy

Deploy it after the app has booted once against its D1 (so the tables exist) and holds
at least one source.

```bash
cd workers/rss
bun install

# 1. Point wrangler.toml at the app's D1: set both database_name and database_id
#    under [[d1_databases]] to the database whose UUID is the app's
#    CYRIS_STORE_DATABASE_ID. The committed values belong to another account.

# 2. Deploy, then set the bearer. It becomes the app's CYRIS_WORKER_TOKEN, the
#    token the rss and newsletter Workers share (promote has its own). Secrets
#    cannot be read back, so keep this value: the app and newsletter need it too.
#    If newsletter already has one, export CYRIS_WORKER_TOKEN=<it> first.
TOKEN=${CYRIS_WORKER_TOKEN:-$(openssl rand -hex 32)}; echo "$TOKEN"
bunx wrangler deploy
printf '%s' "$TOKEN" | bunx wrangler secret put RSS_TOKEN
```

Then, from the repo root, point the app at it:

```bash
bunx wrangler secret put CYRIS_RSS_WORKER_URL --env-file /dev/null   # https://cyris-rss.<subdomain>.workers.dev
bunx wrangler secret put CYRIS_WORKER_TOKEN --env-file /dev/null     # same value as RSS_TOKEN
```

Both must be set, or the app keeps polling feeds directly. Check the buffer with
`POST /poll` and then `GET /stats`, each with `Authorization: Bearer <RSS_TOKEN>`.

The Deploy to Cloudflare button below provisions a **fresh** D1 database and writes
its id into the `wrangler.toml` of the repository it clones for you. Edit
`database_name` and `database_id` there to the app's database and push, so Workers
Builds redeploys it; then set `RSS_TOKEN` and the two app secrets as above.

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/musingfox/cyris/tree/main/workers/rss)

For a local install, the app side is `[rss] worker_url` in
`cyris.toml` plus `CYRIS_WORKER_TOKEN` in `.env`; the Worker reads its feed list from Cloudflare D1,
so it has to be there even on a SQLite install (`cyris sources push` writes D1, whatever the backend).

## Local development

```bash
# The local D1 starts empty: apply the app's schema first, or /poll fails with
# "no such table: sources"
npx wrangler d1 execute DB --local --file ../../src/cyris/adapters/store/schema.sql
npx wrangler dev --local --port 8799 --var RSS_TOKEN:devtoken

curl -X POST -H 'Authorization: Bearer devtoken' localhost:8799/poll
curl -H 'Authorization: Bearer devtoken' localhost:8799/stats
```

`bun run test` (`node --test`) covers the parser (RSS 2.0, Atom, tracking-param stripping,
date normalisation), the poll and the routes without the Workers runtime. It needs Node
22.13 or newer, for `node:sqlite`.

## Notes

- URLs are stripped of `utm_*`/`fbclid`-style params before insert, mirroring
  `cyris/adapters/fetch/email_parser.py`. The URL is D1's primary key, so an
  unstripped one would store the same article twice.
- Entries the feed dates more than 8 days back are dropped *before* insert. Blogs
  keep months of history in their feeds, and because reads go by buffer entry,
  inserting those would put that history in the next digest.
- A newly added feed's entries from its last 8 days all enter the buffer on its
  first poll, so they reach the next digest once.
- `published_at` is normalised to ISO8601 UTC at write time so the insert filter
  against the retention cutoff is a string comparison.
- Email-only newsletters do **not** belong here — they arrive via
  `workers/newsletter`.
- **Substack rate-limits Cloudflare's egress.** 8 of the 9 Substack feeds returned
  HTTP 429 on the first cloud poll; concurrency was dropped from 10 to 4 and some
  still fail. Because the buffer accumulates, a 429'd feed usually lands on a later
  tick. A persistently blocked one is not silent: every poll upserts each feed's
  outcome into D1 `feed_health` (failure streak, last error, last success), and
  `cyris doctor` and the Sources category of `/settings` name a feed that has
  failed three polls in a row or stored no article in 30 days.
