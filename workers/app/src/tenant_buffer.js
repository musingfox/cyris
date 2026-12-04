// A hosted tenant's RSS buffer: its Durable Object polls the tenant's own `sources` into its own
// `articles` table (hosted_schema.sql), by the rules workers/rss polls a self-hosted D1 with
// (workers/rss/src/buffer.js, imported, not copied). The hosted Worker's hourly tick asks each
// active tenant's object for one poll before it plans that tenant's run (hosted.js), so the
// fetches and the parsing are the object's own invocation's, not the tick's.
// docs/decisions/0001-rss-arrives-through-an-hourly-buffer.md and
// docs/decisions/0031-a-hosted-tenants-rss-is-polled-by-the-hosted-worker.md.
// No workerd-only imports: vitest runs this under Node.

import HOSTED_SCHEMA_SQL from "../../../src/cyris/adapters/store/hosted_schema.sql";
import { pollFeeds } from "../../rss/src/buffer.js";
import { loadFeeds } from "../../rss/src/feeds.js";
import { COUNTED_SOURCES, POLICY, urlRefusal } from "./hosted_settings_rules.js";

// D1's prepare/bind/all/first/run/batch over a Durable Object's storage, which is what buffer.js
// and feeds.js are written against. `changes` is the difference of two `total_changes()`
// readings, as TenantDb.query reports it; a batch runs in one transaction, as D1 runs one.
export function d1Handle(storage) {
  const sql = storage.sql;
  const total = () => sql.exec("SELECT total_changes() AS n").one().n;
  const runNow = (query, params) => {
    const before = total();
    sql.exec(query, ...params).toArray();
    return { meta: { changes: total() - before } };
  };
  const statement = (query, params = []) => ({
    bind: (...values) => statement(query, values),
    runNow: () => runNow(query, params),
    all: async () => ({ results: sql.exec(query, ...params).toArray() }),
    first: async () => sql.exec(query, ...params).toArray()[0] ?? null,
    run: async () => runNow(query, params),
  });
  return {
    prepare: (query) => statement(query),
    batch: async (statements) => storage.transactionSync(() => statements.map((s) => s.runNow())),
  };
}

// grade A: matches the 30-day operator backup retention, so a tenant's archived text is not kept
// live past the oldest copy the operator could restore it from. Counted from `first_seen_at`.
export const CONTENT_KEPT_DAYS = 30;

// grade A: a bound on the rows one poll rewrites, so the first pass over a tenant's years of archive
// holds its object for a few hundred small updates, not all of them at once. At one poll an hour
// this clears 12,000 rows a day, far more than a tenant's feeds add, so a backlog drains in days.
export const CONTENT_CLEAR_BATCH = 500;

// The archive's content, emptied for a row nobody acted on: `stored_articles.content` of a row whose
// `triaged_at` is NULL (no human decision, so nothing a person chose is altered) and whose
// `first_seen_at`, the time its run stored it (schema.sql), is over CONTENT_KEPT_DAYS ago. Every
// other column stays, the title and url a vote's similarity reads among them. `content` is NOT NULL,
// so it becomes ''. Rows already empty are left out of the match, so a batch is spent only on rows
// that change; the oldest go first. Answers how many rows it emptied.
export function clearArchivedContent(storage, { now = Date.now() } = {}) {
  const cutoff = new Date(now - CONTENT_KEPT_DAYS * 86400_000).toISOString();
  const sql = storage.sql;
  const before = sql.exec("SELECT total_changes() AS n").one().n;
  sql
    .exec(
      `UPDATE stored_articles SET content = '' WHERE url IN (
         SELECT url FROM stored_articles
         WHERE triaged_at IS NULL AND first_seen_at < ? AND content != ''
         ORDER BY first_seen_at LIMIT ?)`,
      cutoff,
      CONTENT_CLEAR_BATCH,
    )
    .toArray();
  return sql.exec("SELECT total_changes() AS n").one().n - before;
}

// What a tenant's feed is held to at every poll, as at its save (ADR-0040): a tenant names its
// feeds, so each hop of each is checked before it is asked, redirects included, and no body is
// read past feed_check.py's cap. `ownHosts` are the hosted Worker's own names.
export const heldPoll = (ownHosts = []) => ({
  maxRedirects: POLICY.poll.max_redirects,
  maxBytes: POLICY.poll.max_feed_bytes,
  refuse: (url) => urlRefusal(url, ownHosts)?.reason ?? null,
});

// One poll of the tenant's buffer, and what it did. The sources are read first, so a tenant that
// was never seeded fails here and gets no table; then the hosted schema is applied, which gives a
// tenant seeded before the buffer existed its `articles` table. Past the policy's source cap, the
// feeds after the first `max_sources` by name are skipped and named in the log: the cap is held
// at the save, and a row the container wrote past it buys no more fetches. `fetches` is the feed
// requests this poll made, one per feed polled: the subrequests the object's invocation spends
// (a redirect followed is one more, which this does not count). `sources` is how many sources the
// tenant reads from, newsletters included and stopped ones not: none is a tenant waiting for
// onboarding, which the tick starts no run for.
export async function pollTenantBuffer(storage, { ownHosts = [] } = {}) {
  const db = d1Handle(storage);
  const listed = await loadFeeds({ DB: db });
  const sources = storage.sql.exec(COUNTED_SOURCES).one().n;
  const feeds = listed.slice(0, POLICY.max_sources);
  const skipped = listed.slice(POLICY.max_sources).map((feed) => feed.name);
  if (skipped.length) console.warn("rss poll skipped feeds past the source cap", { cap: POLICY.max_sources, skipped });
  storage.sql.exec(HOSTED_SCHEMA_SQL);
  const polled = await pollFeeds(db, feeds, { held: heldPoll(ownHosts) });
  const contentCleared = clearArchivedContent(storage);
  return { ...polled, fetches: feeds.length, skipped: skipped.length, sources, contentCleared };
}
