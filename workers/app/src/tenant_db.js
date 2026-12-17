// A hosted tenant's tables: one SQLite Durable Object per tenant, and the gateway its run
// container reaches it through. Why a Durable Object and not D1:
// docs/decisions/0028-one-sqlite-durable-object-per-hosted-tenant.md.
//
// The container sends each query to http://db.cyris/t/<tenant>/query. Its Durable Object
// (hosted_container.js) intercepts that host before the container starts and hands it to
// TenantDbGateway with `props.tenant` set to its own name, so a gateway answers one tenant
// and refuses every other request with 403; the container holds no token and no binding.

import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";
import FIELDS from "../../../src/cyris/settings_fields.json";
import { dumpObject, restoreObject } from "./sqlite_dump.js";
import { NEWEST_SAVED_FIRST, PUBLISHED_ISSUES, oldIssuePages } from "./hosted_pages.js";
import { SETTING_ADD, SETTING_UPSERT, SOURCE_UPSERT, stamp } from "./hosted_seed.js";
import { COUNTED_FEEDS, COUNTED_NEWSLETTERS, POLICY, SCHEDULE_KEY, TIMEZONE_KEY, WRITABLE, addressKey, distinctName } from "./hosted_settings_rules.js";
import { pollForRun } from "./onboarding_poll.js";
import { pollTenantBuffer } from "./tenant_buffer.js";
import { storeNewsletter } from "./tenant_inbound.js";
import { recordMcpReading, recordRead, takeReadings } from "./tenant_reads.js";
import { searchIssues } from "./tenant_search.js";
import { queueVote } from "./tenant_votes.js";
import { NEWSLETTER, SOURCE_DECISIONS, reviewsOf } from "./source_review.js";
import { MIGRATIONS, migrateTenant } from "./tenant_migrations.js";
import { ACTIVE } from "./tenant_status.js";

// The host the container queries; `GATEWAY_ORIGIN` in src/cyris/adapters/store/tenant_gateway.py
// names the same one, and tests/test_hosted_config.py holds the two together.
// grade A: a name the hosted Worker intercepts, so no deployment could name another and still be
// answered (ADR-0028).
export const DB_HOST = "db.cyris";

// A tenant id: one path segment, and the name of the tenant's Durable Objects. `config.TENANT_ID`
// in the container holds the same pattern.
export const TENANT = /^[a-z0-9-]{1,40}$/;

// Only an object's first get() honours a location hint, and the operator's seed may be that
// first get(), from anywhere: so every get() names the one region the hosted container runs in
// (`[containers.constraints] regions` in wrangler.hosted.toml), where the probe measured
// 42 ms a read and 66 ms a write.
// https://developers.cloudflare.com/durable-objects/reference/data-location/#provide-a-location-hint
// grade A: a run makes about 123 queries, measured fast with the container and the objects in one
// region (ADR-0028).
export const LOCATION_HINT = "wnam";

export const tenantDb = (env, tenant) => env.TENANT_DB.getByName(tenant, { locationHint: LOCATION_HINT });

// The registry's name in its namespace. There is one registry, so the name is fixed; it is
// outside TENANT, so no tenant id can ever name it.
// grade A: there is one registry per deployment, so its name is fixed, and outside TENANT
// (ADR-0030).
export const REGISTRY_NAME = "cyris:registry";

// The registry, from any Worker-side code that holds the binding. Created with the tenant
// objects' hint: only an object's first get() honours one, and that may be the operator's.
export const tenantRegistry = (env) => env.REGISTRY.getByName(REGISTRY_NAME, { locationHint: LOCATION_HINT });

// The object's own tables start with "_" (`_cf_KV`, `_cf_METADATA`) and SQLite's with
// "sqlite_"; neither is the tenant's, so no count of the tenant's tables includes them.
export const isTenantTable = (name) => !name.startsWith("_") && !name.startsWith("sqlite_");

// One query on a tenant's database, for the Worker's own reads (schedule.js): its rows, or
// null when it cannot answer, with a warning naming `what` and the tenant.
export const tenantRows = (env, tenant) => async (sql, params, what) => {
  try {
    return (await tenantDb(env, tenant).query(sql, params)).rows;
  } catch (error) {
    console.warn(`${what} read failed for tenant ${tenant}:`, String(error?.message ?? error));
    return null;
  }
};

// `name` as an SQL identifier: in double quotes, each double quote in it doubled.
export const quotedName = (name) => `"${String(name).replaceAll('"', '""')}"`;

const hasTable = (sql, name) =>
  sql.exec("SELECT 1 AS found FROM sqlite_master WHERE type = 'table' AND name = ?", name).toArray().length > 0;

// What removes an RSS source, for deleteSource and removeSources alike.
const DELETE_SOURCE = "DELETE FROM sources WHERE name = ?";
// A poll's record is kept by a source's name, so a source given an address not polled under that
// name yet must not inherit another address's failures.
const FORGET_POLLS = "DELETE FROM feed_health WHERE name = ?";

// A stored setting or config: JSON, as the container's stores write it; the text itself if not.
const stored = (value) => {
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
};

// The schedule's copy in the tenant's own settings (hosted_seed.js `writeSchedule`), shown beside
// the writable keys; the registry's is what the tick reads.
const SCHEDULE_COPY = [SCHEDULE_KEY, TIMEZONE_KEY];

// The tenant's RSS buffer (hosted_schema.sql, tenant_buffer.js), whose rows no export carries, and
// the condition that names every row of a table (sqlite_dump.js `leaveOut`).
const BUFFER_TABLE = "articles";
const EVERY_ROW = { where: "1", params: [] };

// The key erase() leaves in the object's own key-value storage once deleteAll() has emptied it,
// which no table holds and no dump carries; and what every entry that could create a table
// answers once it is set (ADR-0059).
const ERASED = "erased";
const ERASED_REFUSAL = "this tenant was deleted";

// The key of the reader's start of their first issue in the object's own key-value storage, while
// its run is not queued yet, and how long it has to be: past it the start is over, and queues none.
const FIRST_ISSUE_START = "first_issue_start";
// grade A: 30 feeds polled four at a time at up to 20 seconds each are 160 seconds, twice when the
// start joins a poll already out; a reader is told it failed soon after that, not left waiting.
export const START_LIMIT_MS = 6 * 60_000;

export class TenantDb extends DurableObject {
  #erased = false;
  // The error of the step that failed at this object's last migration, or null while its schema is
  // this build's; `#pending` is set when one is due before the next entry, after a restore.
  #unmigrated = null;
  #pending = false;
  // The poll that is out, or null.
  #polling = null;

  // The schema is brought to this build's first, synchronously, so no event is delivered before
  // it, whatever reached the object first: a run's query, a poll, a mail, a vote or a settings read
  // (ADR-0063). An erased object holds no table, so it is not migrated. The marker is read before
  // any event is delivered too, so an object evicted after its erase still refuses the first write
  // it is sent.
  constructor(ctx, env) {
    super(ctx, env);
    this.#migrate();
    void ctx.blockConcurrencyWhile(async () => {
      if (await ctx.storage.get(ERASED)) this.#erased = true;
    });
  }

  // Both schemas and every pending step (tenant_migrations.js); a step that fails is logged and
  // kept, and the next entry tries again. `create` gives an object that holds none its schema.
  #migrate({ create = false } = {}) {
    this.#pending = false;
    try {
      migrateTenant(this.ctx.storage, MIGRATIONS, { create });
      this.#unmigrated = null;
    } catch (error) {
      this.#unmigrated = error;
      console.error("tenant schema not migrated:", String(error?.message ?? error));
    }
  }

  // Every entry that reads or writes the tenant's tables runs only on this build's schema: one due
  // is run first, and a step that still fails refuses the entry with its reason, so nothing runs on
  // a shape a step does not expect (ADR-0016). The report's table counts, the backup's export and
  // the operator's erase read no table's shape and still answer.
  #unmigratedReason() {
    if (this.#pending || this.#unmigrated) this.#migrate();
    return this.#unmigrated;
  }

  #refuseUnmigrated() {
    const reason = this.#unmigratedReason();
    if (reason) throw reason;
  }

  // Every entry that could create a table refuses once the object is erased: a mail, a vote, a
  // query (the run's gateway, the operator's routes, the seed), a poll and a restore. Every other
  // write needs a table the tenant's schema made, so it refuses as not seeded.
  #refuseErased() {
    if (this.#erased) throw new Error(ERASED_REFUSAL);
  }

  // `D1Queryable.query`'s shape: SQL and its bound values in, rows and rows changed out.
  // `changes` is the difference of two `total_changes()` readings, the rows-affected figure D1
  // reports; `rowsWritten` would count index writes too (2 for a one-row insert with a key).
  query(sql, params = []) {
    this.#refuseErased();
    this.#refuseUnmigrated();
    const storage = this.ctx.storage.sql;
    const total = () => storage.exec("SELECT total_changes() AS n").one().n;
    const before = total();
    const rows = storage.exec(sql, ...params).toArray();
    return { rows, changes: total() - before };
  }

  // One poll of the tenant's RSS feeds into its own buffer (tenant_buffer.js), which the hourly
  // tick asks for: the feed requests are this object's invocation's, not the tick's. `ownHosts`,
  // the hosted Worker's names, are hosts no feed of the tenant's may be fetched from. A call while
  // a poll is out shares it, so the first issue's start beside the tick's poll fetches no feed
  // twice.
  pollRss({ ownHosts = [] } = {}) {
    this.#refuseErased();
    this.#refuseUnmigrated();
    this.#polling ??= pollTenantBuffer(this.ctx.storage, { ownHosts }).finally(() => {
      this.#polling = null;
    });
    return this.#polling;
  }

  // The reader's start of their first issue (hosted_onboarding.js): `{tenant, period, date, origin,
  // after, ownHosts}`, `after` the tenant's newest run then, kept, and done by this object's own alarm, which the runtime runs at least once
  // whatever becomes of the request: the polls can outlast what a Worker's waitUntil is given once its
  // reader has gone. A start while one is under way is that one. The id is kept with it, since an
  // alarm is not told the object's name.
  async startFirstIssue(start, now = Date.now()) {
    this.#refuseErased();
    if ((await this.firstIssueStart(now))?.live) return;
    this.#refuseErased();
    await this.ctx.storage.put(FIRST_ISSUE_START, { ...start, at: now });
    await this.ctx.storage.setAlarm(now);
  }

  // That start, `{at, live, code}`: when it was made (ms), whether its run is still to be queued, and
  // if not why none was; null once its run is queued.
  async firstIssueStart(now = Date.now()) {
    const start = await this.ctx.storage.get(FIRST_ISSUE_START);
    if (!start) return null;
    const code = start.code ?? (now - start.at > START_LIMIT_MS ? "late" : null);
    return { at: start.at, live: !code, code };
  }

  // Polls the feeds, then queues the run, unless the tenant is no longer active, or the start ran out
  // of time or was made again meanwhile. A second run of this alarm queues none over the first's, which
  // the registry refuses as `overtaken`.
  async alarm() {
    const start = await this.ctx.storage.get(FIRST_ISSUE_START);
    if (!start || this.#erased || !(await this.firstIssueStart())?.live) return;
    const { tenant, period, date, origin, after, at } = start;
    const registry = tenantRegistry(this.env);
    if ((await registry.tenant(tenant))?.status !== ACTIVE) return this.#endStart(at, "inactive");
    if (this.#erased) return;
    await pollForRun(this, start.ownHosts);
    const held = await this.firstIssueStart();
    if (!held?.live || held.at !== at) return;
    const answer = await registry.queueRun(tenant, { period, date, origin, after });
    await this.#endStart(at, answer.refused && answer.code !== "overtaken" ? answer.code : null);
  }

  // The start made at `at` is over: its run is queued, or none is, for `code`. An erased object is
  // left with nothing.
  async #endStart(at, code) {
    const held = await this.ctx.storage.get(FIRST_ISSUE_START);
    if (this.#erased || held?.at !== at) return;
    await this.ctx.storage.put(FIRST_ISSUE_START, code ? { at, code } : null);
  }

  // One newsletter the hosted Worker's email() handler took at this tenant's address, into its own
  // queue (tenant_inbound.js); the handler found the tenant in the registry, and the address is
  // not passed here. An erased object refuses it, and the handler drops it as it drops any other.
  // A step that failed does not hold it back: a step changes the queue only by adding a column the
  // store writes once it is there (ADR-0107), and a refused mail is dropped for good, so it is
  // stored and waits for a run that can read it.
  receiveNewsletter(id, record) {
    if (this.#erased) return { refused: ERASED_REFUSAL };
    return storeNewsletter(this.ctx.storage, id, record);
  }

  // One vote the hosted Worker took from a reader whose session names this tenant, into the
  // tenant's own vote queue (tenant_votes.js); the Worker took the tenant from the session, and
  // the object checks that the article is its own, one it stored (ADR-0039). The hosted wizard has
  // no votes step, so no vote is on an article only the RSS buffer holds (ADR-0097).
  recordVote(vote) {
    if (this.#erased) return { refused: ERASED_REFUSAL, status: 410 };
    const unmigrated = this.#unmigratedReason();
    if (unmigrated) return { refused: unmigrated.message, status: 503 };
    return queueVote(this.ctx.storage, vote);
  }

  // One reading report the hosted Worker took from a page whose token names this tenant, into the
  // reading the page's own view id names (tenant_reads.js); the object checks that the view is its
  // own, and writes nothing for one it does not hold.
  recordRead(read) {
    if (this.#erased) return { refused: ERASED_REFUSAL, status: 410 };
    const unmigrated = this.#unmigratedReason();
    if (unmigrated) return { refused: unmigrated.message, status: 503 };
    return recordRead(this.ctx.storage, read);
  }

  // The reading of the issue `{date, period}` a get_digest over MCP answered, as tenant_reads.js
  // `recordMcpReading` writes it, at the Worker's clock. Throws for an erased or unmigrated tenant;
  // hosted_mcp.js swallows whatever this throws.
  recordMcpReading(issue) {
    this.#refuseErased();
    this.#refuseUnmigrated();
    return recordMcpReading(this.ctx.storage, issue);
  }

  // The readings opened a day or more ago and not copied before, for the daily copy to R2
  // (hosted_reading_export.js), as tenant_reads.js `takeReadings` answers them on `timeZone`'s
  // clock. Each is marked copied as it is read: a row comes out of here once.
  takeReadings({ timeZone = null, now = new Date() } = {}) {
    this.#refuseErased();
    this.#refuseUnmigrated();
    return takeReadings(this.ctx.storage, { timeZone, now });
  }

  // A tenant's database as its onboarding needs it, set up at its reader's sign-in (ADR-0064): both
  // schemas with every step recorded, then each of `settings`, [key, value] pairs, the tenant does
  // not hold yet, in one transaction. A setting it holds is kept and no source is written, so
  // setting a tenant up again, at any later sign-in, keeps what its reader chose, finishes a setup
  // cut short, and leaves a tenant with no source waiting for onboarding (ADR-0020). Answers
  // `{settings}`, how many it added; throws for an erased object or a step that failed.
  provision(settings, now = new Date()) {
    this.#refuseErased();
    this.#migrate({ create: true });
    if (this.#unmigrated) throw this.#unmigrated;
    const storage = this.ctx.storage;
    const total = () => storage.sql.exec("SELECT total_changes() AS n").one().n;
    const before = total();
    storage.transactionSync(() => {
      for (const [key, value] of settings) storage.sql.exec(SETTING_ADD, key, JSON.stringify(value), stamp(now));
    });
    return { settings: total() - before };
  }

  // The tenant's own settings a reader may see, as values: by default every writable key and the
  // schedule's copy; or `keys`, any grade-D key the settings page shows
  // (hosted_shared_settings.js), but never a notify target, which the run pins blank
  // whatever a row holds (ADR-0040). Null for a tenant never seeded, which has no `settings` table.
  settings(keys = [...WRITABLE, ...SCHEDULE_COPY]) {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    if (!hasTable(sql, "settings")) return null;
    const asked = keys.filter((key) => Object.hasOwn(FIELDS, key) && !POLICY.blank_settings.includes(key));
    if (!asked.length) return {};
    const rows = sql.exec(`SELECT key, value FROM settings WHERE key IN (${asked.map(() => "?").join(", ")})`, ...asked);
    return Object.fromEntries(rows.toArray().map((row) => [row.key, stored(row.value)]));
  }

  // Writes `rows`, [key, value] each, in one transaction, as the container's store writes a
  // setting (JSON). The Worker checked each value; this refuses any key the policy does not let a
  // tenant write, so no caller of the object can write the provider or a notify target through it.
  saveSettings(rows, now = new Date()) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "settings")) return { refused: "not_seeded", status: 409 };
    const denied = rows.find(([key]) => !WRITABLE.includes(key));
    if (denied) return { refused: "operator_key", key: denied[0], status: 400 };
    storage.transactionSync(() => {
      for (const [key, value] of rows) storage.sql.exec(SETTING_UPSERT, key, JSON.stringify(value), stamp(now));
    });
    return { saved: rows.map(([key]) => key) };
  }

  // The tenant's sources with what the shared page lists of each (hosted_shared_settings.js): its
  // columns, its config parsed, and for an RSS feed its poll record, which `D1FeedHealth` reads
  // by the same join (src/cyris/adapters/store/feed_health.py): the `feed_health` row the poll
  // writes (tenant_buffer.js) and the newest article it stored. A feed never polled has a record
  // of nothing. Health is an annotation: a failed read of it leaves every `health` null and the
  // list still answers. Null for a tenant never seeded.
  sourceList() {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    if (!hasTable(sql, "sources")) return null;
    const rows = sql.exec("SELECT name, url, type, config FROM sources ORDER BY name").toArray();
    let polled = new Map();
    try {
      polled = new Map(
        sql
          .exec(
            `SELECT s.name, h.consecutive_failures, h.last_error, h.last_failed_at, h.last_ok_at, a.newest_article_at
               FROM sources s
               LEFT JOIN feed_health h ON h.name = s.name
               LEFT JOIN (SELECT source_name, max(first_seen_at) AS newest_article_at
                            FROM stored_articles GROUP BY source_name) a ON a.source_name = s.name
              WHERE s.type = 'rss' AND s.url IS NOT NULL`,
          )
          .toArray()
          .map(({ name, consecutive_failures, ...rest }) => [name, { consecutive_failures: consecutive_failures ?? 0, ...rest }]),
      );
    } catch (error) {
      console.warn("feed_health read failed:", String(error?.message ?? error));
    }
    return rows.map(({ name, url, type, config }) => ({ name, url, type, config: stored(config) ?? {}, health: polled.get(name) ?? null }));
  }

  // Adds `row` ({name, url, type, config}) or rewrites the RSS source of its name, keeping what
  // else that row's config held (its tags, language). The count and the write are one
  // synchronous turn of this object, so two saves at once cannot both take the last place under
  // `cap`: a new name past it is refused, a rewrite never is. A stopped source reads nothing, so
  // it holds no place under the cap (ADR-0050). A name a newsletter source holds is refused, as the
  // operator's newsletter route refuses an RSS one's.
  saveSource(row, cap) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return { refused: "not_seeded", status: 409 };
    return storage.transactionSync(() => {
      const held = storage.sql.exec("SELECT url, type, config FROM sources WHERE name = ?", row.name).toArray()[0];
      if (held && held.type !== row.type) return { refused: "source_taken", status: 409 };
      if (!held && storage.sql.exec(COUNTED_FEEDS).one().n >= cap) {
        return { refused: "source_cap", status: 409 };
      }
      const config = { ...(held ? stored(held.config) : {}), ...row.config };
      storage.sql.exec(SOURCE_UPSERT, row.name, row.url, row.type, JSON.stringify(config));
      if (held?.url !== row.url) storage.sql.exec(FORGET_POLLS, row.name);
      return { source: { ...row, config } };
    });
  }

  // The lane of the RSS source `name`, and nothing else of its row; `{refused}` when there is none, so a
  // source removed meanwhile is not made again.
  setSourceLane(name, lane) {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    const held = hasTable(sql, "sources") && sql.exec("SELECT config FROM sources WHERE name = ? AND type = 'rss'", name).toArray()[0];
    if (!held) return { refused: "source_missing" };
    sql.exec("UPDATE sources SET config = ? WHERE name = ?", JSON.stringify({ ...stored(held.config), lane }), name);
    return {};
  }

  // Adds the RSS sources `items`, each `{name, url, config, distinct}` already held to the settings
  // page's rules, all or none: the held sources are read, the cap counted and every row written in
  // one synchronous turn, so two calls at once cannot both pass the cap or half-write. A source
  // whose address (addressKey) is held, or repeats an earlier item's, is left as it is and answered
  // `held`; a name another source holds is made distinct when `distinct`, else refused
  // (`source_taken`, with the item's `index` and the `holder`). A catalog pick, which is not
  // `distinct`, takes its name before any other item can. A row is only ever inserted: names JS
  // tells apart and SQLite does not (lone surrogates) fail the insert, which undoes the whole call
  // and is answered `source_taken` too. `{added, held}`, each `[{index, name, url}]` in the call's
  // order, or `{refused, status}`; a cap refusal carries the sources `held` and the new ones `asked`.
  addSources(items, cap) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return { refused: "not_seeded", status: 409 };
    try {
      return storage.transactionSync(() => {
        const rows = storage.sql.exec("SELECT name, url, type FROM sources").toArray();
        const holders = new Map(rows.map((row) => [row.name, { name: row.name, url: row.url, type: row.type }]));
        const byAddress = new Map(rows.filter((row) => row.url).map((row) => [addressKey(row.url), row.name]));
        const added = [];
        const held = [];
        const catalogFirst = items.map((_, index) => index).sort((a, b) => Number(items[a].distinct) - Number(items[b].distinct));
        for (const index of catalogFirst) {
          const item = items[index];
          const key = addressKey(item.url);
          if (byAddress.has(key)) {
            held.push({ index, name: byAddress.get(key), url: item.url });
            continue;
          }
          if (!item.distinct && holders.has(item.name)) return { refused: "source_taken", status: 409, index, holder: holders.get(item.name) };
          const name = item.distinct ? distinctName(item.name, [...holders.keys()]) : item.name;
          holders.set(name, { name, url: item.url, type: "rss" });
          byAddress.set(key, name);
          added.push({ index, name, url: item.url, config: item.config });
        }
        const counted = storage.sql.exec(COUNTED_FEEDS).one().n;
        if (added.length && counted + added.length > cap) return { refused: "source_cap", status: 409, held: counted, asked: added.length };
        for (const source of added) {
          storage.sql.exec("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', ?)", source.name, source.url, JSON.stringify(source.config));
          storage.sql.exec(FORGET_POLLS, source.name);
        }
        const inOrder = (list) => list.sort((a, b) => a.index - b.index).map(({ index, name, url }) => ({ index, name, url }));
        return { added: inOrder(added), held: inOrder(held) };
      });
    } catch (error) {
      if (/constraint/i.test(String(error?.message))) return { refused: "source_taken", status: 409 };
      throw error;
    }
  }

  // Sets the newsletter source `name`'s review, keeping the rest of its
  // config and its row: a stopped source stays, so its sender's next mail matches it and makes no
  // source again (ADR-0050). `{changed}` is how many rows changed, 0 or 1; an RSS source is
  // refused, as it takes no decision.
  setSourceReview(name, review) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return { refused: "not_seeded", status: 409 };
    return storage.transactionSync(() => this.#review(name, review));
  }

  // setSourceReview's effect, for a caller already inside a transaction.
  #review(name, review) {
    const sql = this.ctx.storage.sql;
    const held = sql.exec("SELECT type, config FROM sources WHERE name = ?", name).toArray()[0];
    if (!held) return { changed: 0 };
    if (held.type !== "newsletter") return { refused: "not_newsletter", status: 400 };
    const was = stored(held.config) ?? {};
    // A restore takes a place under the cap again (ADR-0050).
    if (was.review === "declined" && review !== "declined" && sql.exec(COUNTED_NEWSLETTERS).one().n >= POLICY.max_newsletter_sources) {
      return { refused: "newsletter_cap", status: 409 };
    }
    const config = { ...was, review };
    sql.exec("UPDATE sources SET config = ? WHERE name = ?", JSON.stringify(config), name);
    return { changed: 1 };
  }

  // The review each newsletter source holds, by name: what a page's probe reads to correct the
  // marks it was rendered with. An unseeded tenant holds none.
  sourceReviews() {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return {};
    const rows = storage.sql.exec("SELECT name, config FROM sources WHERE type = 'newsletter'").toArray();
    return reviewsOf(rows.map(({ name, config }) => ({ name, config: stored(config) ?? {} })));
  }

  // The newest `limit` messages of the tenant's newsletter queue, the mail no run has read yet,
  // for its reader's inbox (hosted_inbox.js), each with why a run held it and the attachments it
  // could not read, which migration steps added. A tenant whose queue has had no mail, or an erased
  // one, holds none.
  inbox(limit) {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    if (!hasTable(sql, "newsletters")) return [];
    return sql
      .exec(
        "SELECT sender, subject, text, html, received_at, held_reason, skipped_attachments FROM newsletters " +
          "ORDER BY received_at DESC, id LIMIT ?",
        limit,
      )
      .toArray();
  }

  // The issue of the tenant's digest that was newest at the instant `at`, for its MCP endpoint
  // (hosted_mcp.js, ADR-0067, ADR-0068), only ever read (the reading it leaves is `recordMcpReading`): of the issues its reader's site shows
  // (hosted_pages.js PUBLISHED_ISSUES), the most recently saved of those saved at or before `at`,
  // whole seconds since the epoch, as `{date, period, saved_at, content}`: its `DigestContent`,
  // its storage keys and `saved_at` as stored. `next` is the first issue saved after `at` and
  // `first` the first issue there is, each `{date, saved_at}`; both are null when there is none, and
  // `first` is only read when no issue matches. A tenant never seeded holds no issue.
  digestIssue({ at }) {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    if (!hasTable(sql, "digests") || !hasTable(sql, "hosted_pages")) return { issue: null, next: null, first: null };
    // `saved_at` is the ISO instant the run wrote, with its offset, which strftime reads.
    const saved = "CAST(strftime('%s', d.saved_at) AS INTEGER)";
    const oldestFirst = `ORDER BY ${saved}, d.rowid LIMIT 1`;
    const [issue] = sql
      .exec(`SELECT d.date, d.period, d.saved_at, d.content ${PUBLISHED_ISSUES} WHERE ${saved} <= ? ${NEWEST_SAVED_FIRST} LIMIT 1`, at)
      .toArray();
    const [next] = sql.exec(`SELECT d.date, d.saved_at ${PUBLISHED_ISSUES} WHERE ${saved} > ? ${oldestFirst}`, at).toArray();
    const [first] = issue ? [] : sql.exec(`SELECT d.date, d.saved_at ${PUBLISHED_ISSUES} ${oldestFirst}`).toArray();
    return { issue: issue ? { ...issue } : null, next: next ? { ...next } : null, first: first ? { ...first } : null };
  }

  // The articles of the tenant's published issues that match `query`, for the MCP endpoint's
  // search_articles (hosted_mcp_search.js, ADR-0086), as tenant_search.js `searchIssues` answers
  // them; only ever read. A tenant never seeded holds none.
  searchArticles({ query, since = null, until = null, limit }) {
    this.#refuseUnmigrated();
    const sql = this.ctx.storage.sql;
    if (!hasTable(sql, "digests") || !hasTable(sql, "hosted_pages")) return { articles: [], more: false, searched: 0, older: null, unreadable: 0 };
    return searchIssues(sql, { query, since, until, limit });
  }

  // Removes the source `name`, of either type; `{deleted}` is how many rows went, 0 or 1.
  deleteSource(name) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return { refused: "not_seeded", status: 409 };
    return { deleted: this.query(DELETE_SOURCE, [name]).changes };
  }

  // Removes the sources `snapshot`, each `{name, type, url, config}` as `sourceList` read it, as the
  // settings page removes one: an RSS source is deleted (deleteSource) and a newsletter is stopped
  // and keeps its row (setSourceReview), all or none in one synchronous turn. If any source is gone
  // or no longer reads as it did in `snapshot`, nothing is written and `{refused: "source_changed"}`
  // answers. `{removed}` is `snapshot` as it was.
  removeSources(snapshot) {
    this.#refuseUnmigrated();
    const storage = this.ctx.storage;
    if (!hasTable(storage.sql, "sources")) return { refused: "not_seeded", status: 409 };
    return storage.transactionSync(() => {
      const held = new Map(storage.sql.exec("SELECT name, url, type, config FROM sources").toArray().map((row) => [row.name, row]));
      const unchanged = ({ name, url, type, config }) => {
        const row = held.get(name);
        return row !== undefined && row.url === url && row.type === type && JSON.stringify(stored(row.config) ?? {}) === JSON.stringify(config ?? {});
      };
      if (!snapshot.every(unchanged)) return { refused: "source_changed", status: 409 };
      for (const { name, type } of snapshot) {
        if (type === NEWSLETTER) this.#review(name, SOURCE_DECISIONS.stop);
        else storage.sql.exec(DELETE_SOURCE, name);
      }
      return { removed: snapshot };
    });
  }

  // Each of the tenant's tables with its row count, in name order. A table's name cannot be bound,
  // and the tenant's container can create a table of any name, a double quote or a second
  // statement in it included; so each name is quoted as an SQL identifier, its double quotes
  // doubled, and is only ever the one name it says. Every table is counted, not only the ones
  // schema.sql makes, so the operator's report shows what else the container created.
  tables() {
    const storage = this.ctx.storage.sql;
    const names = storage
      .exec("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
      .toArray()
      .map((row) => row.name)
      .filter(isTenantTable);
    return Object.fromEntries(
      names.map((name) => [name, storage.exec(`SELECT count(*) AS n FROM ${quotedName(name)}`).one().n]),
    );
  }

  // The database as one gzip dump (sqlite_dump.js), for the daily backup (hosted_backup.js) and the
  // reader's own export (hosted_account.js): every table and row but two kinds, which the dump's
  // end line counts (ADR-0066). The pages of issues older than the `exported_issue_days` UTC days
  // ending on `now`'s date are left out (hosted_pages.js `oldIssuePages`), and so is every row of
  // the RSS buffer, `articles`: the hourly poll refills it from the tenant's feeds, and a run has
  // already stored what it took from it in `stored_articles`. The buffer's table itself is carried,
  // so a restore makes it empty. `maxBytes` lowers the size it is refused above, as a test does.
  exportDump({ maxBytes, now = new Date() } = {}) {
    const leaveOut = { hosted_pages: oldIssuePages(new Date(now)), [BUFFER_TABLE]: EVERY_ROW };
    return dumpObject(this.ctx, { maxBytes, leaveOut });
  }

  // A dump loaded into this object, which must hold no table yet: the operator's restore of an
  // export into a new tenant id (hosted_backup.js). `{restored, left_out}`, `left_out` counting
  // what the export left out by table; or `{refused}`. A dump an older build wrote is migrated
  // before the next entry reads it, as a wake would.
  restoreDump(bytes) {
    if (this.#erased) return { refused: "was deleted" };
    return restoreObject(this.ctx, bytes).then((restored) => {
      this.#pending = true;
      return restored;
    });
  }

  // Every table and row of the tenant gone, its newsletter and vote queues with them
  // (storage.deleteAll), and the ERASED marker left, so this object refuses every later write,
  // whatever had looked the tenant up before the registry held it as deleted: the operator's
  // deletion of the tenant (ADR-0059). The flag is set before the first await, so no event
  // between the two storage calls writes either. Erasing again empties nothing more and leaves
  // the marker, so a deletion cut off between the two is finished by running it again. Answers
  // `{tables}`, the tables it held.
  // https://developers.cloudflare.com/durable-objects/api/sqlite-storage-api/#deleteall
  async erase() {
    const tables = this.tables();
    this.#erased = true;
    await this.ctx.storage.deleteAll();
    await this.ctx.storage.put(ERASED, true);
    return { tables };
  }
}

// D1's error shape, so the container's client reads the reason the way it reads D1's.
const refuse = (status, message) => Response.json({ errors: [{ message }] }, { status });

// The container's only way to a database. It runs in the Workers runtime, so it holds the
// binding; `props.tenant` is set by the Durable Object that registered it, never by the container.
export class TenantDbGateway extends WorkerEntrypoint {
  async fetch(request) {
    // Every other request is refused 403 before any object is reached: another tenant's
    // query, one aimed at the operator's registry (tenant_registry.js, which this gateway never
    // names and whose name no tenant id can take), or any other path or method.
    const parts = new URL(request.url).pathname.split("/").filter(Boolean);
    if (request.method !== "POST" || parts.length !== 3 || parts[0] !== "t" || parts[2] !== "query") {
      return refuse(403, "this gateway answers only POST /t/<tenant>/query");
    }
    // A gateway registered without a tenant is a wiring fault, never a gateway to every tenant.
    const tenant = this.ctx.props?.tenant;
    if (!tenant || parts[1] !== tenant) return refuse(403, `tenant ${parts[1]} is not this run's`);
    return answerQuery(tenantDb(this.env, tenant), request);
  }
}

// One `{sql, params}` request answered from `db`, a tenant's object: `{rows, changes}`, or D1's
// error shape with `failureStatus`'s status. The run's gateway and the operator's query route
// (hosted.js) both answer through here, so the operator's client reads a tenant exactly as the
// tenant's own run does. Whose tenant `db` is, and who may ask, is the caller's to have checked.
export async function answerQuery(db, request) {
  let body;
  try {
    body = await request.json();
  } catch (error) {
    return refuse(400, `the body is not JSON: ${error}`);
  }
  const params = body?.params ?? [];
  if (typeof body?.sql !== "string" || !Array.isArray(params)) {
    return refuse(400, "the body must be {sql, params}");
  }
  try {
    return Response.json(await db.query(body.sql, params));
  } catch (error) {
    return refuse(failureStatus(error), String(error?.message ?? error));
  }
}

// The status a failed query is answered with; the container's client retries a 5xx and no 4xx.
// An overloaded object is answered 429 whatever `retryable` says: Cloudflare's guidance is not
// to retry it, since a retry adds to the load that refused it. A reset object that can be
// retried is 503. A statement SQLite refused is the request's own fault, 400: repeating it
// would only delay saying so.
// https://developers.cloudflare.com/durable-objects/best-practices/error-handling/
export function failureStatus(error) {
  if (error?.overloaded) return 429;
  return error?.retryable ? 503 : 400;
}
