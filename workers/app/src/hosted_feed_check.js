// The one fetch a hosted feed gets when a reader adds it or changes its address, before it is saved
// (ADR-0113): the settings page's POST /api/sources, the MCP tool add_sources and the wizard's feed
// check all ask this. It fetches as the hourly poll does (workers/rss/src/buffer.js, held by
// tenant_buffer.js `heldPoll`: every hop held to `urlRefusal`, redirects followed by hand, the body
// read only to its cap) and parses as the poll does, so a feed with no entry passes and a web page
// does not. No workerd-only imports: vitest runs this under Node.

import FEED_WORDS from "../../../src/cyris/adapters/fetch/feed_check.json";
import { fetchHeld, textWithin } from "../../rss/src/buffer.js";
import { parseFeed } from "../../rss/src/parse.js";
import { addressKey, urlRefusal } from "./hosted_settings_rules.js";
import { heldPoll } from "./tenant_buffer.js";

// grade A: the reader waits on the save, so the whole check, redirects and body included, ends
// before the 20 s the poll gives one fetch (buffer.js); long enough for a slow site's first answer.
export const CHECK_DEADLINE_MS = 15000;
// grade A: workerd's limit of six simultaneous open connections an invocation, so the feeds of one
// add_sources call are checked six at a time and none waits for a connection on its own deadline.
export const CHECK_CONCURRENCY = 6;

const typesOf = (key) => new Set(FEED_WORDS[key].map((type) => type.toLowerCase()));
const FEED_LINK_TYPES = typesOf("feed_link_types");
const HTML_TYPES = typesOf("html_types");
const mediaType = (value) => String(value ?? "").split(";", 1)[0].trim().toLowerCase();

const LINK_TAG = /<link\b[^>]*>/gi;
const ATTRIBUTE = /([^\s"'=<>/]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/g;

// The first RSS or Atom feed `page` links with `<link rel="alternate">`, made absolute against
// `base`, as feed_check.py's `feed_link` finds it; only an address a feed may have, else null.
export function feedLink(page, base, ownHosts = []) {
  for (const [tag] of page.matchAll(LINK_TAG)) {
    const found = {};
    for (const [, name, ...values] of tag.matchAll(ATTRIBUTE)) found[name.toLowerCase()] ??= values.find((value) => value !== undefined);
    const rel = String(found.rel ?? "").toLowerCase().split(/\s+/);
    const href = String(found.href ?? "").trim().replaceAll("&amp;", "&");
    if (!rel.includes("alternate") || !FEED_LINK_TYPES.has(mediaType(found.type)) || !href) continue;
    let url;
    try {
      url = new URL(href, base).href;
    } catch {
      continue;
    }
    if (urlRefusal(url, ownHosts) === null) return url;
  }
  return null;
}

const TIMED_OUT = Symbol("timed out");
const MIB = 1024 * 1024;

async function read(url, held, ownHosts) {
  const response = await fetchHeld(url, held);
  if (!response.ok) {
    await response.body?.cancel();
    return { reason: response.status === 403 ? "url_forbidden" : "url_http_status", status: String(response.status) };
  }
  let text;
  try {
    text = await textWithin(response, held.maxBytes);
  } catch (error) {
    if (held.signal.aborted) throw error;
    return { reason: "url_too_large", max: String(held.maxBytes / MIB) };
  }
  try {
    parseFeed(text, "", url);
    return null;
  } catch {
    const page = HTML_TYPES.has(mediaType(response.headers.get("Content-Type")));
    const feed = page ? feedLink(text, response.url || url, ownHosts) : null;
    return feed ? { reason: "url_not_feed_found", feed } : { reason: "url_not_feed" };
  }
}

// Why `url` is refused as a new feed, as a refusal of hosted_settings.js's reasons, or null when it
// answered an RSS or Atom feed: an HTTP status not 2xx (403 told apart), a body that is no feed
// (with the feed an HTML page links, when it links one), a body past the poll's cap, no answer in
// time, or none at all.
// `ownHosts` are this Worker's names, which no hop may name.
export async function feedRefusal(url, ownHosts = []) {
  const stop = new AbortController();
  const held = { ...heldPoll(ownHosts), signal: stop.signal };
  let timer;
  // The race answers at the deadline whatever the fetch does; the abort ends the fetch itself.
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      stop.abort();
      reject(TIMED_OUT);
    }, CHECK_DEADLINE_MS);
  });
  try {
    return await Promise.race([read(url, held, ownHosts), deadline]);
  } catch (error) {
    if (error === TIMED_OUT || error?.name === "TimeoutError" || stop.signal.aborted) return { reason: "url_timeout", seconds: String(CHECK_DEADLINE_MS / 1000) };
    return { reason: "url_unreachable" };
  } finally {
    clearTimeout(timer);
  }
}

// `feedRefusal` of each of `urls`, in their order: an address two of them spell alike is fetched
// once, and at most CHECK_CONCURRENCY are fetched at a time.
export async function feedRefusals(urls, ownHosts = []) {
  const keys = urls.map((url) => addressKey(url));
  const unique = new Map();
  urls.forEach((url, index) => unique.has(keys[index]) || unique.set(keys[index], url));
  const found = new Map();
  const pending = [...unique];
  for (let i = 0; i < pending.length; i += CHECK_CONCURRENCY) {
    const batch = pending.slice(i, i + CHECK_CONCURRENCY);
    const refusals = await Promise.all(batch.map(([, url]) => feedRefusal(url, ownHosts)));
    batch.forEach(([key], index) => found.set(key, refusals[index]));
  }
  return keys.map((key) => found.get(key));
}
