// What a hosted tenant may write of its own settings and sources, value by value, as the policy
// file says (hosted_settings_policy.json): the rules the settings routes hold a save to
// (hosted_shared_settings.js) and the poll holds each feed URL to at every hop (tenant_buffer.js).
// docs/decisions/0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md.
// No workerd-only imports: vitest runs this under Node.
//
// A value is held to the rule `validate_setting` holds it to in the container (src/cyris/config.py),
// taken as JSON types only: a number for a number, a boolean for on and off.
// test/hosted_settings_cases.json is run by this suite and by tests/test_hosted_settings_policy.py.

import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import FIELDS from "../../../src/cyris/settings_fields.json";
import POLICY from "./hosted_settings_policy.json";
import { LANES, SCHEDULE_KEY, TIMEZONE_KEY } from "./hosted_seed.js";
import { HOSTED_TIMES, digestHours } from "./schedule.js";
import { THEMES } from "./theme.js";

// The sources a tenant reads from: every row but a stopped one (ADR-0050).
export const COUNTED_SOURCES =
  "SELECT count(*) AS n FROM sources WHERE coalesce(json_extract(config, '$.review'), '') != 'declined'";
// Each cap counts its own kind (ADR-0090): `max_sources` the feeds, `max_newsletter_sources` the newsletters.
export const COUNTED_FEEDS = `${COUNTED_SOURCES} AND type = 'rss'`;
export const COUNTED_NEWSLETTERS = `${COUNTED_SOURCES} AND type = 'newsletter'`;

export { POLICY, SCHEDULE_KEY, TIMEZONE_KEY };

// A refusal: the catalog key's tail (`hosted_settings.refused_<reason>`) and what it names.
const refuse = (reason, values = {}) => ({ refused: { reason, ...values } });

const whole = (min, max) => (value) =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= min && value <= max
    ? null
    : { reason: "whole_number", min: String(min), max: String(max) };
// `Field(ge=1)` with no upper bound in config.py, so the policy's `max_values` is the bound: the
// monthly allowance (ADR-0038) is checked as a run starts and spent as it ends, so a key that sets
// what one run spends is capped here (ADR-0069).
const capped = (key) => whole(1, POLICY.max_values[key]);
const onOff = (value) => (typeof value === "boolean" ? null : { reason: "on_off" });
const text = (value) => (typeof value === "string" ? null : { reason: "text" });
// `_not_blank` in config.py: a string with something besides whitespace.
const nonBlank = (value) => text(value) ?? (value.trim() ? null : { reason: "blank" });
// `DigestConfig.type_scale`'s steps, which type_scale.js serves.
const TYPE_SCALES = [0.875, 1, 1.125];
const typeScale = (value) => (TYPE_SCALES.includes(value) ? null : { reason: "type_scale" });
// `InterfaceConfig.language` in config.py: "" is not set, and the interface follows the output language
// (ADR-0102); otherwise a BCP 47 tag, as `Intl.Locale` reads one. A tag no catalog matches is
// still saved: its pages are worded in English, as the container words them.
const interfaceLanguage = (value) => {
  if (typeof value !== "string") return { reason: "text" };
  if (value === "") return null;
  try {
    new Intl.Locale(value);
    return null;
  } catch {
    return { reason: "language_tag" };
  }
};
// `_address_list` in config.py: addresses split on commas and spaces, each one name@host.domain.
const ADDRESS_SEPARATOR = /[\s,]+/;
const ONE_ADDRESS = /^[^@\s,]+@[^@\s,]+\.[^@\s,]+$/;
const addressList = (value) =>
  text(value) ?? (value.split(ADDRESS_SEPARATOR).every((part) => !part || ONE_ADDRESS.test(part)) ? null : { reason: "addresses" });

// Every key of `writable_settings`, with its rule: the bounds config.py sets on the field, and
// for the article cap the policy's, which is tighter than the field's. A Map, so a key a request
// names is only ever one of these and never an object's own, as `__proto__` or `constructor`.
const RULES = new Map([
  ["digest.output_language", nonBlank],
  ["digest.style_prompt", text],
  ["digest.type_scale", typeScale],
  ["interface.language", interfaceLanguage],
  // `InterfaceConfig.theme` in config.py: "system" or a palette's name (ADR-0114).
  ["interface.theme", (value) => (THEMES.includes(value) ? null : { reason: "theme" })],
  ["digest.max_articles_per_digest", whole(1, POLICY.max_articles_per_digest)],
  ["general.digest_window_hours", whole(1, 168)],
  ["digest.rank_by_preference", onOff],
  ["digest.summarize_follow", onOff],
  ["routing.score_threshold", whole(0, 100)],
  ["digest.vote_half_life_days", whole(1, 365)],
  ["digest.topic_lifetime_days", whole(1, 365)],
  ["vote_similarity.max_seeds", capped("vote_similarity.max_seeds")],
  ["digest.scoring_snippet_length", capped("digest.scoring_snippet_length")],
  ["digest.summarize_snippet_length", capped("digest.summarize_snippet_length")],
  ["digest.filter_snippet_length", capped("digest.filter_snippet_length")],
  ["vote_similarity.enabled", onOff],
  ["notify.own_addresses", addressList],
]);
export const WRITABLE = Object.freeze([...RULES.keys()]);

// A key the operator alone sets: any other settings key, and what lives outside `settings`.
const operatorKey = (key) => Object.hasOwn(FIELDS, key) || key.startsWith("notify.") || POLICY.operator_keys.includes(key);

// `body`, a save's JSON, as `{rows, schedule}`: the settings rows to write, as [key, value], and
// the schedule's parts it names, or null for none. Or `{refused}` for the first key it refuses,
// nothing written: the whole save passes or none of it does.
export function checkSettings(body) {
  if (body === null || typeof body !== "object" || Array.isArray(body)) return refuse("body");
  const entries = Object.entries(body);
  if (entries.length === 0) return refuse("empty");
  const rows = [];
  let schedule = null;
  for (const [key, value] of entries) {
    if (key === SCHEDULE_KEY || key === TIMEZONE_KEY) {
      schedule = { ...schedule, [key === SCHEDULE_KEY ? "times" : "timeZone"]: value };
      continue;
    }
    const rule = RULES.get(key);
    if (!rule) return refuse(operatorKey(key) ? "operator_key" : "unknown_key", { key });
    const wrong = rule(value);
    if (wrong) return { refused: { ...wrong, key } };
    rows.push([key, value]);
  }
  if (schedule?.times !== undefined && !digestHours(schedule.times, HOSTED_TIMES)) return refuse("schedule");
  return { rows, schedule };
}

// The catalog of `catalogs` that `language` reaches, the one of the same language and script as
// `i18n.match` matches a tag in the container, or null when none does or `language` is no tag.
function matchedCatalog(language, catalogs) {
  let wanted;
  try {
    wanted = new Intl.Locale(String(language)).maximize();
  } catch {
    return null;
  }
  // WHY: CLDR's language matching treats yue (Cantonese) as zh, as i18n.match does; the script still has to agree.
  // Known limit: nan, hak, wuu and lzh (-Hant) are matched to zh by the container but not here.
  const wantedLanguage = wanted.language === "yue" ? "zh" : wanted.language;
  for (const tag of catalogs) {
    const offered = new Intl.Locale(tag).maximize();
    if (offered.language === wantedLanguage && offered.script === wanted.script) return tag;
  }
  return null;
}

// The UI catalog a tenant's `digest.output_language` is worded from: the catalog of the same
// language and script, else English, as `i18n.resolve` matches a tag in the container.
export const catalogTag = (language, catalogs) => matchedCatalog(language, catalogs) ?? "en";

// The UI catalog a tenant's interface is worded from: its `interface.language`, and while that is
// empty or has no row, its `digest.output_language`, as the container's `_ui_language` picks it
// (ADR-0102). `stored` is the tenant's settings, `{key: value}`, or null for a tenant with none: a
// tenant seeded with no output language either is worded in English.
export const interfaceCatalogTag = (stored, catalogs) =>
  catalogTag(stored?.["interface.language"] || stored?.["digest.output_language"], catalogs);

// The first catalog an `Accept-Language` header's tags reach, by `q`, as `i18n.accept_language`
// does in the container (RFC 9110 section 12.5.4, ADR-0027): highest `q` first, equal weights in
// the order sent, `*` and `q=0` no request for any one language; English when none does.
export function acceptedCatalogTag(header, catalogs) {
  const weighted = [];
  for (const part of String(header ?? "").split(",")) {
    const [tag, ...params] = part.trim().split(";");
    const q = params.map((param) => param.trim().split("=")).find(([name]) => name.trim().toLowerCase() === "q");
    const weight = q === undefined ? 1 : Number(q[1]);
    const valid = Number.isFinite(weight) && weight >= 0 && weight <= 1;
    if (tag.trim() && tag.trim() !== "*" && valid && weight > 0) weighted.push({ weight, tag: tag.trim() });
  }
  // Array.prototype.sort is stable, so equal weights stay in the order sent.
  for (const { tag } of weighted.sort((a, b) => b.weight - a.weight)) {
    const found = matchedCatalog(tag, catalogs);
    if (found !== null) return found;
  }
  return "en";
}

const IPV4 = /^\d+\.\d+\.\d+\.\d+$/;
const endsWithAny = (host, suffixes) => suffixes.some((suffix) => host.endsWith(suffix));

// Why `raw` is no URL a tenant's feed may have, as a refusal reason, or null when it may. Held to
// at the save and at each hop of a poll: http(s) on its standard port, no user name or password, a
// public domain name and not an IP address, and not this Worker's own host (`ownHosts`, in lower
// case) or any workers.dev name. The host is the URL parser's, so a numeric host in any spelling
// it reads as an address (`0x7f.1`, `2130706433`) is caught as the address. No DNS lookup: a
// public name that resolves to a private address is not caught here, and Cloudflare's egress
// refuses it at the fetch (ADR-0057).
export function urlRefusal(raw, ownHosts = []) {
  const rules = POLICY.source_url;
  if (typeof raw !== "string" || raw.trim() === "") return { reason: "url_invalid" };
  if (raw.length > rules.max_length) return { reason: "url_length", max: String(rules.max_length) };
  let url;
  try {
    url = new URL(raw.trim());
  } catch {
    return { reason: "url_invalid" };
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return { reason: "url_scheme" };
  if (url.username || url.password) return { reason: "url_userinfo" };
  if (!rules.ports.includes(url.port)) return { reason: "url_port" };
  const host = url.hostname.toLowerCase().replace(/\.$/, "");
  if (host.startsWith("[") || IPV4.test(host) || !host.includes(".")) {
    return rules.local_hosts.includes(host) ? { reason: "url_local" } : { reason: "url_host" };
  }
  if (rules.local_hosts.includes(host) || endsWithAny(host, rules.local_suffixes)) return { reason: "url_local" };
  if (ownHosts.includes(host) || rules.service_hosts.includes(host) || endsWithAny(host, rules.service_suffixes)) {
    return { reason: "url_service" };
  }
  return null;
}

// The onboarding catalog's entry whose feed `url` is, or null: a pick a reader saves from the wizard
// carries the catalog's own tags and language, which are the project's and not the reader's, as
// the operator's seed writes them (hosted_seed.js `seedSources`, ADR-0064).
export function catalogFeed(url) {
  const key = addressKey(url);
  return key === null ? null : (FEED_CATALOG.feeds.find((feed) => addressKey(feed.url) === key) ?? null);
}

// One address as a key two spellings of it share: the URL's own form, its host in lower case and
// a trailing slash dropped; null for what is not one.
export function addressKey(raw) {
  try {
    const url = new URL(String(raw).trim());
    return `${url.protocol}//${url.host.toLowerCase()}${url.pathname.replace(/\/$/, "")}${url.search}`;
  } catch {
    return null;
  }
}

// `name`, made distinct from every name in `taken`, as `unique_name` in feed_check.py makes a
// feed's: a name is a source's key, so a second source under one name would replace the first.
export function distinctName(name, taken) {
  const used = new Set(taken.map((held) => String(held).toLowerCase()));
  if (!used.has(name.toLowerCase())) return name;
  for (let n = 2; ; n++) {
    const suffix = ` ${n}`;
    // The base is cut so the whole stays a name, and never through a surrogate pair.
    let base = name.slice(0, NAME_MAX - suffix.length);
    const last = base.charCodeAt(base.length - 1);
    if (last >= 0xd800 && last <= 0xdbff) base = base.slice(0, -1);
    if (!used.has(`${base}${suffix}`.toLowerCase())) return `${base}${suffix}`;
  }
}

// As newsletterSource's (hosted_seed.js): what a source's name may be.
const NAME_MAX = 80;
const NAME = new RegExp(`^[^\\x00-\\x1f\\x7f]{1,${NAME_MAX}}$`);

// The `sources` row an RSS source a tenant adds or rewrites is, from its JSON `{name, url, lane}`:
// lane `skim` unless named, as `SourceConfig` defaults it. Its config names the lane alone, so a
// rewrite keeps the tags and the rest the row held (TenantDb.saveSource), and a new source has
// `SourceConfig`'s own none. Or `{refused}`.
export function rssSource(body, ownHosts = []) {
  if (body === null || typeof body !== "object" || Array.isArray(body)) return refuse("body");
  const name = typeof body.name === "string" ? body.name.trim() : "";
  if (!NAME.test(name)) return refuse("source_name");
  const lane = body.lane ?? "skim";
  if (!LANES.includes(lane)) return refuse("lane");
  const wrong = urlRefusal(body.url, ownHosts);
  if (wrong) return { refused: wrong };
  return { row: { name, url: new URL(body.url.trim()).href, type: "rss", config: { lane } } };
}

// `row`, an RSS source's row, with the catalog entry's tags and language under its lane, as a pick
// from the onboarding catalog is saved (the wizard's, the settings page's and the MCP tool's).
export const withCatalog = (row, entry) => ({
  ...row,
  config: { ...(entry.tags ? { tags: entry.tags } : {}), ...(entry.language ? { language: entry.language } : {}), ...row.config },
});
