// The buffer's poll: fetch each feed, drop what its feed dates past the retention window,
// insert the rest once by URL, stamped with the poll's start, prune by that stamp, then record
// each feed's outcome in `feed_health`. Kept apart from index.js so the hosted Worker polls
// each tenant's own buffer by these very rules (workers/app/src/tenant_buffer.js), over a
// D1-shaped handle on the tenant's Durable Object rather than the `DB` binding. No
// workerd-only imports: `node --test` and vitest both load it.
import { parseFeed } from "./parse.js";

// grade A: the article store's dedup scan window, shared by the self-hosted and hosted polls
// (ADR-0031).
export const RETENTION_DAYS = 8; // counted from buffer entry; matches the D1ArticleStore's dedup scan window
// grade A: 20 s a feed, in one module, so a self-hosted buffer and a hosted tenant's keep one set
// of rules (ADR-0031).
const FETCH_TIMEOUT_MS = 20000;
// Substack rate-limits Cloudflare's egress; 10 at once drew HTTP 429s.
// grade A: Substack's 429 threshold, shared by the self-hosted and hosted polls.
const CONCURRENCY = 4;
// The largest row written to `articles`, in UTF-8 bytes over its text columns. A row over it is
// stored without its content, or skipped when it is still over; D1 refuses a row past 2,000,000
// bytes and with it the whole batch of 50 rows it sits in.
// grade A: half of D1's documented 2,000,000-byte row limit, leaving room for the row's other
// bytes and for D1's own overhead (hosted_inbound.js's MAX_RECORD_BYTES is the same figure).
export const MAX_ROW_BYTES = 1024 * 1024;

const request = (options = {}) => ({
  headers: { "User-Agent": "cyris-rss/1.0 (+https://github.com/musingfox/cyris)" },
  signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
  cf: { cacheTtl: 0 },
  ...options,
});

// `url`'s answer with each redirect followed by hand, up to `maxRedirects`, and every hop's URL,
// the first included, held to `refuse(url)`, which answers why it may not be asked, or null.
// The hosted save's one fetch of a new feed uses it too (workers/app/src/hosted_feed_check.js),
// whose `signal` aborts every hop, and the body with it, at the save's deadline, and so does a
// hosted run's article page (workers/app/src/hosted_article_pages.js), whose `headers` replace
// this Worker's own. A refusal's error carries the reason `refuse` gave as `refused`.
export async function fetchHeld(url, { maxRedirects, refuse, signal, headers }) {
  for (let hop = 0, at = url; ; hop++) {
    const refused = refuse(at);
    if (refused) throw Object.assign(new Error(`${hop ? "redirect to" : "URL"} ${at} refused: ${refused}`), { refused });
    const own = request(headers ? { redirect: "manual", headers } : { redirect: "manual" });
    const response = await fetch(at, signal ? { ...own, signal: AbortSignal.any([own.signal, signal]) } : own);
    const location = response.headers.get("Location");
    if (response.status < 300 || response.status > 399 || !location) return response;
    await response.body?.cancel();
    if (hop >= maxRedirects) throw new Error(`more than ${maxRedirects} redirects`);
    at = new URL(location, at).href;
  }
}

// `bytes` of a feed as text, by the first encoding it declares: a byte-order mark, the
// Content-Type's charset, the XML declaration's encoding; UTF-8 when none does, or when the
// runtime does not know the name given. A declaration of UTF-16 or UTF-32 read out of the
// declaration itself is not believed: bytes that spell `<?xml ... ?>` in ASCII are not wide.
export function decodeFeed(bytes, contentType) {
  const label = declaredEncoding(bytes, contentType);
  let decoder;
  try {
    decoder = new TextDecoder(label ?? "utf-8");
  } catch {
    decoder = new TextDecoder("utf-8");
  }
  return decoder.decode(bytes);
}

function declaredEncoding(bytes, contentType) {
  if (bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf) return "utf-8";
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return "utf-16le";
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return "utf-16be";
  const charset = /;\s*charset\s*=\s*"?([^\s;"]+)/i.exec(contentType ?? "");
  if (charset) return charset[1];
  const head = new TextDecoder("latin1").decode(bytes.subarray(0, 512));
  const declared = /^<\?xml[^>]*?\sencoding\s*=\s*["']([^"']+)["']/.exec(head);
  if (declared && /^(utf-?(16|32)|ucs-?[24])/i.test(declared[1])) return "utf-8";
  return declared ? declared[1] : null;
}

// The body as text, or an error once it passes `maxBytes`: a declared length past it is refused
// unread, and any other body is read only until it passes. The bytes are decoded once read,
// by `decodeFeed`; the limit counts bytes.
export async function textWithin(response, maxBytes) {
  // Named, so a caller tells it from a read that failed (hosted_feed_check.js).
  const tooLarge = () => Object.assign(new Error(`feed over ${maxBytes} bytes`), { tooLarge: true });
  if (Number(response.headers.get("Content-Length")) > maxBytes) {
    await response.body?.cancel();
    throw tooLarge();
  }
  if (!response.body) return "";
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > maxBytes) {
      await reader.cancel().catch(() => {});
      throw tooLarge();
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.byteLength;
  }
  return decodeFeed(bytes, response.headers.get("Content-Type"));
}

// One feed's entries. With `held` (pollFeeds' option), its redirects are followed by hand and
// held to its rules, and its body read only so far; without, the runtime follows redirects and
// reads the whole body, as this Worker always has.
async function fetchFeed(feed, held) {
  const response = held ? await fetchHeld(feed.url, held) : await fetch(feed.url, request());
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const text = held
    ? await textWithin(response, held.maxBytes)
    : decodeFeed(new Uint8Array(await response.arrayBuffer()), response.headers.get("Content-Type"));
  return parseFeed(text, feed.name, feed.url);
}

// One upsert per polled feed, so a feed that keeps failing outlives Workers Logs'
// 7 days. A success resets the streak but keeps the last error and its time.
export async function recordHealth(db, outcomes, now) {
  if (!outcomes.length) return;
  const ok = db.prepare(
    `INSERT INTO feed_health (name, consecutive_failures, last_ok_at) VALUES (?, 0, ?)
     ON CONFLICT(name) DO UPDATE SET consecutive_failures = 0, last_ok_at = excluded.last_ok_at`
  );
  const failed = db.prepare(
    `INSERT INTO feed_health (name, consecutive_failures, last_error, last_failed_at)
     VALUES (?, 1, ?, ?)
     ON CONFLICT(name) DO UPDATE SET
       consecutive_failures = feed_health.consecutive_failures + 1,
       last_error = excluded.last_error,
       last_failed_at = excluded.last_failed_at`
  );
  await db.batch(
    outcomes.map(({ name, error }) =>
      error === null ? ok.bind(name, now) : failed.bind(name, error, now)
    )
  );
}

const rowBytes = (r) =>
  [r.url, r.guid, r.title, r.content, r.author, r.published_at, r.source_name, r.image_url].reduce(
    (sum, v) => sum + (typeof v === "string" ? new TextEncoder().encode(v).length : 0),
    0
  );

// `[row]` as it can be stored: an oversized row loses its content, and is dropped (`[]`) if it
// is still over. The warning names the feed and the article's URL, never its text.
function fitRow(r) {
  if (rowBytes(r) <= MAX_ROW_BYTES) return [r];
  const trimmed = { ...r, content: "" };
  if (rowBytes(trimmed) <= MAX_ROW_BYTES) {
    console.warn(`entry over ${MAX_ROW_BYTES} bytes stored without content — ${r.source_name}: ${r.url}`);
    return [trimmed];
  }
  console.warn(`entry over ${MAX_ROW_BYTES} bytes skipped — ${r.source_name}: ${r.url}`);
  return [];
}

// Polls `feeds` ({name, url} each) into `db`, which answers D1's prepare/bind/run/batch, and
// says what it found. The tables are the caller's to have created. `held` is the hosted poll's
// (workers/app/src/tenant_buffer.js), whose feeds a tenant names: `{maxRedirects, maxBytes,
// refuse(url)}`. This Worker's own poll passes none, so its feeds are fetched as they were.
export async function pollFeeds(db, feeds, { held } = {}) {
  const fetchedAt = new Date().toISOString();
  const rows = [];
  const failures = [];
  const outcomes = [];

  for (let i = 0; i < feeds.length; i += CONCURRENCY) {
    const batch = feeds.slice(i, i + CONCURRENCY);
    const results = await Promise.allSettled(batch.map((feed) => fetchFeed(feed, held)));
    results.forEach((result, index) => {
      const name = batch[index].name;
      if (result.status === "fulfilled") {
        rows.push(...result.value);
        outcomes.push({ name, error: null });
      } else {
        failures.push(`${name}: ${result.reason}`);
        outcomes.push({ name, error: result.reason?.message ?? String(result.reason) });
      }
    });
  }

  // Blogs keep months of history in their feed. The read and the prune go by buffer
  // entry, so an old entry inserted now would reach the next digest as new: drop
  // whatever the feed dates past the retention window before it reaches the database.
  const cutoff = new Date(Date.now() - RETENTION_DAYS * 86400_000).toISOString();
  const fresh = rows.filter((r) => r.published_at >= cutoff).flatMap(fitRow);

  // Re-seeing an entry every hour must not overwrite or error. Only the name is taken over, and
  // only from a feed that was removed: a run leaves that feed's rows out, so an entry this feed
  // carries too, or the same feed added again under another name, would be lost.
  let written = 0;
  const insert = db.prepare(
    `INSERT INTO articles
       (url, guid, title, content, author, published_at, source_name, fetched_at, image_url)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(url) DO UPDATE SET source_name = excluded.source_name
       WHERE articles.source_name NOT IN (SELECT value FROM json_each(?))`
  );
  const kept = JSON.stringify(feeds.map(({ name }) => name));
  for (let i = 0; i < fresh.length; i += 50) {
    const batch = fresh.slice(i, i + 50).map((r) =>
      insert.bind(
        r.url,
        r.guid,
        r.title,
        r.content,
        r.author,
        r.published_at,
        r.source_name,
        fetchedAt,
        r.image_url,
        kept
      )
    );
    const results = await db.batch(batch);
    written += results.reduce((sum, r) => sum + (r.meta?.changes ?? 0), 0);
  }

  const pruned = await db.prepare(
    `DELETE FROM articles WHERE fetched_at < ?`
  )
    .bind(cutoff)
    .run();

  // After the articles, and never fatal: losing one poll's health record costs a
  // streak one count, while failing the poll would cost the articles.
  try {
    await recordHealth(db, outcomes, fetchedAt);
  } catch (error) {
    console.error(`could not record feed_health — ${error.message ?? error}`);
  }

  console.log(
    `polled ${feeds.length} feeds: ${rows.length} entries, ${fresh.length} in window, ` +
      `${written} new, ${pruned.meta?.changes ?? 0} pruned, ${failures.length} failed`
  );
  for (const failure of failures) console.warn(`feed failed — ${failure}`);

  return { feeds: feeds.length, entries: rows.length, fresh: fresh.length, written, failures };
}
