// The one settings page every edition serves, on the hosted Worker (ADR-0043): the page
// TriageServer renders from settings.html.j2, built per catalog with its /static/ files by
// scripts/build_shared_settings.py, and the JSON settings.js reads in TriageServer's shape,
// answered over the session's tenant's object with the keys the hosted policy locks. No container
// starts for any of it (ADR-0040). No workerd-only imports: vitest runs this under Node.
//
// It is the tenant's one settings page (the edition-parity plan's M3), the one its digest pages
// link as Settings: it saves the keys the policy lets a tenant write, the schedule's hours and
// zone, which go to the registry, and the tenant's RSS sources; the policy's `shared_page` locks
// every other key for the operator, and Tracking answers read-only and empty.
//
//   GET  /settings                   the page, in the catalog the tenant's interface language reaches
//   GET  /static/<file>              the page's scripts, its style and its browser messages
//   GET  /api/settings               values, fields, what is missing, `locked` and `limits`
//   POST /api/settings/values        {values: {key: value}}: an open key is saved, a locked one refused
//   POST /api/settings/vote-similarity  {enabled, provider, model, max_seeds}: the switch and the
//                                    seeds saved, the embedder as it is held (the page's one form for the four)
//   POST /api/settings/schedule      {times: [...]}: the hours, through the registry
//   GET  /api/sources                the tenant's sources, RSS and newsletter, each with its feed's health
//   POST /api/sources                {name, url, lane}: one RSS source added or rewritten, or with no url its lane alone; a feed of the
//                                    onboarding catalog may also carry the catalog's tags and language
//   DELETE /api/sources/<name>       an RSS source removed, a newsletter source stopped: its row kept,
//                                    declined, so its sender makes none; a name that is none is refused 404
//   POST /api/sources/<name>/review  {decision: "keep"|"stop"|"restore"}: a newsletter source kept,
//                                    stopped or restored, from any state (ADR-0050)
//   GET  /api/topics                 STUB: read-only and empty
//   POST /api/account/link           {purpose: "delete"|"export"}: a link mailed to the session's
//                                    address (hosted_account.js, ADR-0061)
//   POST /api/account/sign-out       every session of the tenant ended, this one with it,
//                                    and every AI tool's connection and MCP token (ADR-0088)
//   GET  /api/account/google         whether a Google account signs the session's address in, and
//   POST /api/account/google/link    the way to Google to link one, and
//   POST /api/account/google/unlink  its unlinking, only while the Worker has its Google client
//                                    (hosted_account.js, ADR-0103); and the same three under
//                                    /api/account/claude for Claude (ADR-0105)
//   GET|POST|DELETE /api/account/mcp the tenant's MCP token: whether it holds one, a new one shown
//                                    once, its revocation (hosted_mcp_tokens.js, ADR-0067)
//   GET  /api/inbox                  the tenant's newsletter address and the mail waiting at it
//                                    (hosted_inbox.js, ADR-0062)
//
// The router has checked the session (hosted_router.js). The tenant is the session's: no path,
// body or header names one (ADR-0029). Every write also carries the form token the page was served
// with, which is bound to that session (hosted_session.js `formToken`, ADR-0060). While the
// tenant's deletion is pending, every path here is refused: its reader sees only the page that
// cancels it (ADR-0061).

import FIELDS from "../../../src/cyris/settings_fields.json";
import PROVIDER_DEFAULTS from "../../../src/cyris/provider_defaults.json";
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json";
import BUILT from "./shared_settings.build.json";
import FONTS from "./shared_fonts.build.json";
import TOUR from "./tour.build.json";
import {
  DISCONNECT_API,
  CLAUDE_API,
  CLAUDE_APIS,
  CLAUDE_LINK_API,
  CLAUDE_UNLINK_API,
  GOOGLE_API,
  GOOGLE_APIS,
  GOOGLE_LINK_API,
  GOOGLE_UNLINK_API,
  LINK_API,
  SIGN_OUT_API,
  askAccountLink,
  disconnectTools,
  claudeState,
  googleState,
  linkClaude,
  linkGoogle,
  signOutAll,
  unlinkClaude,
  unlinkGoogle,
} from "./hosted_account.js";
import { healthJson } from "./hosted_feed_health.js";
import { INBOX_API, inboxAnswer } from "./hosted_inbox.js";
import { MCP_TOKEN_API, handleMcpTokens } from "./hosted_mcp_tokens.js";
import { VOTE_TOKEN_META } from "./hosted_pages.js";
import { LANES } from "./hosted_seed.js";
import { CATALOGS, STATUS, bodyOf, refusalText, translator } from "./hosted_settings.js";
import { feedRefusal } from "./hosted_feed_check.js";
import { POLICY, SCHEDULE_KEY, TIMEZONE_KEY, addressKey, catalogFeed, checkSettings, interfaceCatalogTag, rssSource, withCatalog } from "./hosted_settings_rules.js";
import { FORM_TOKEN_HEADER, FORM_TOKEN_META, sameOrigin, sameText } from "./hosted_session.js";
import { NEWSLETTER, SOURCE_DECISIONS, isDecision } from "./source_review.js";
import { DEFAULT_MAX_DIGEST_TIMES, checkSchedule, registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, digestHours } from "./schedule.js";

// The page's path at the reader site's root, which the run links as Settings: `SETTINGS_PAGE` in
// src/cyris/adapters/output/hosted_pages.py; tests/test_hosted_config.py holds them.
export const SHARED_PAGE = "/settings";
const SETTINGS_API = "/api/settings";
const VALUES_API = "/api/settings/values";
const SCHEDULE_API = "/api/settings/schedule";
const VOTE_API = "/api/settings/vote-similarity";
const SOURCES_API = "/api/sources";
const SOURCE_PREFIX = `${SOURCES_API}/`;
// STUB: the read the page makes of the tab this milestone leaves empty, answered as a deployment
// with no writable table answers it.
const EMPTY_READS = {
  "/api/topics": { writable: false, topics: [], embedding_model: "" },
};
const STATIC = "/static/";
// The keys the page's catalog follows: the interface language, else the output language (ADR-0102).
const LANGUAGE_KEYS = ["interface.language", "digest.output_language"];
const ARTICLE_CAP = "digest.max_articles_per_digest";

// `/api/sources/<name>`: the source's name, percent-encoded as one path segment.
const isSourcePath = (path) => path.startsWith(SOURCE_PREFIX) && path.length > SOURCE_PREFIX.length && !path.includes("/", SOURCE_PREFIX.length);
const REVIEW_SUFFIX = "/review";
// `/api/sources/<name>/review`: the same one segment, then the review.
const isReviewPath = (path) => path.endsWith(REVIEW_SUFFIX) && isSourcePath(path.slice(0, -REVIEW_SUFFIX.length));

// The page's JSON and files this module answers, to a live session of any tenant, for its own.
export const isSharedPath = (path) =>
  path === SETTINGS_API ||
  path === VALUES_API ||
  path === SCHEDULE_API ||
  path === VOTE_API ||
  path === SOURCES_API ||
  isSourcePath(path) ||
  isReviewPath(path) ||
  Object.hasOwn(EMPTY_READS, path) ||
  path === LINK_API ||
  path === SIGN_OUT_API ||
  path === DISCONNECT_API ||
  GOOGLE_APIS.has(path) ||
  CLAUDE_APIS.has(path) ||
  path === INBOX_API ||
  path === MCP_TOKEN_API ||
  path.startsWith(STATIC);

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });

// TriageServer's refusal shape (`_refused`): the reason, and the field the page marks.
const refused = (error, field, status = 400) => json({ ok: false, error, ...(field ? { field } : {}) }, status);
// A refusal of hosted_settings_rules.js's reason, worded from the catalog, for the field it names.
const refusedFor = (t, refusal, field = refusal.key ?? null) => refused(refusalText(t, refusal), field, STATUS[refusal.reason] ?? 400);

// The keys a tenant writes somewhere: the policy's, and the schedule, which goes to the registry.
const TENANT_WRITES = new Set([...POLICY.writable_settings, SCHEDULE_KEY, TIMEZONE_KEY]);

// Each grade-D key the shared page locks for every tenant, with its reason (ADR-0043): every key
// no tenant writes is the operator's.
export function tenantLocks() {
  const reason = POLICY.shared_page.operator_reason;
  return Object.fromEntries(Object.keys(FIELDS).filter((key) => !TENANT_WRITES.has(key)).map((key) => [key, { reason }]));
}

// The first locked key whose value `sent` changes from `current`, or null. A route that saves
// several keys at once refuses only a change to a locked one, as TriageServer's
// `_refuse_locked_changes` does: sent as it is held, a locked key is no change.
function changedLock(locks, sent, current) {
  return Object.keys(sent).find((key) => Object.hasOwn(locks, key) && JSON.stringify(sent[key]) !== JSON.stringify(current[key] ?? null)) ?? null;
}

const lockRefusal = (t, locks, key) =>
  refused(t("settings_api.locked", { label: t(`settings_field.${key}`), reason: t(`lock_reason.${locks[key].reason}`) }), key);

// What the tenant may set, as `GET /api/settings` names it: as few digest times a day as a hosted
// schedule holds, and as many as the registry's most, which the operator sets; the policy's
// article cap and its `max_values`, each key's most; and the UTC hours the operator's backup keeps clear, which the onboarding page
// leaves out when it suggests a publish hour.
const limitsOf = (row, backupHours) => ({
  digest_times_min: Math.min(...HOSTED_TIMES),
  digest_times_max: row?.max_digest_times ?? DEFAULT_MAX_DIGEST_TIMES,
  max_articles_per_digest_max: POLICY.max_articles_per_digest,
  max_values: POLICY.max_values,
  backup_hours_utc: backupHours,
});

// A provider's entry in TriageServer's shape: its key is ready only when every variable its run
// reads it from (BUILT.key_env, TriageServer's `key_env`) is among those the operator set on the
// Worker, whose model gateway adds them to the run's calls (hosted_model.js `heldSecrets`).
// A provider the build names no variables for is never ready.
function providerEntry(name, defaultModel, variables = [], secrets) {
  const configured = variables.length > 0 && variables.every((variable) => secrets.has(variable));
  return { name, env_var: variables[0] ?? "", default_model: defaultModel, configured };
}

// The embedder every tenant's vote similarity runs on, the operator's, and the vote order every
// tenant runs, never Clef (ADR-0049).
const EMBEDDER = { "vote_similarity.provider": POLICY.embedding_provider, "vote_similarity.model": POLICY.embedding_model };
const VOTE_ORDER = { "digest.preference_source": POLICY.preference_source };

// The keys read from the tenant's own rows: every grade-D key but what the run pins and the
// schedule, which is the registry's.
const PINNED = new Set(["llm_provider.provider", "llm_provider.model", ...Object.keys(EMBEDDER), ...Object.keys(VOTE_ORDER), ...POLICY.blank_settings]);
const STORED_KEYS = Object.keys(FIELDS).filter((key) => !PINNED.has(key) && key !== SCHEDULE_KEY && key !== TIMEZONE_KEY);

// The keys a run clamps to a cap, each with its cap: the article cap and the policy's `max_values`.
const CAPS = { [ARTICLE_CAP]: POLICY.max_articles_per_digest, ...POLICY.max_values };

// What a hosted run takes for each grade-D key: the tenant's rows with what it does not decide put
// back, as `pin_tenant_settings` (src/cyris/adapters/hosted.py) puts it back as a run's settings
// load (the policy's provider, model, embedder and vote order, blank notify targets, the article cap and
// each of the policy's `max_values` at most its cap), and the schedule the registry holds, which the tick reads (ADR-0032). Null for a key
// with no row.
export function hostedValues(stored, schedule) {
  const values = Object.fromEntries(Object.keys(FIELDS).map((key) => [key, stored?.[key] ?? null]));
  values["llm_provider.provider"] = POLICY.provider;
  values["llm_provider.model"] = POLICY.model;
  Object.assign(values, EMBEDDER, VOTE_ORDER);
  for (const key of POLICY.blank_settings) values[key] = "";
  for (const [key, most] of Object.entries(CAPS)) {
    if (Number.isInteger(values[key]) && values[key] > most) values[key] = most;
  }
  values[SCHEDULE_KEY] = schedule?.times ?? null;
  values[TIMEZONE_KEY] = schedule?.timeZone ?? null;
  return values;
}

// `GET /api/settings` in TriageServer's shape (`_handle_get_settings`). A hosted run's keys are
// the operator's, held by the Worker alone (hosted_model.js `MODEL_SECRETS`), so the page names
// only the provider and embedder the run uses, ready when the operator set their keys; every
// choice of them is locked.
// Clef is offered by no tenant.
function settingsAnswer(t, stored, row, secrets, locks, backupHours, signedInAs) {
  const values = hostedValues(stored, registrySchedule(row));
  const absent = Object.keys(FIELDS).filter((key) => values[key] === null);
  const embedder = values["vote_similarity.provider"];
  return {
    values,
    fields: Object.fromEntries(Object.entries(FIELDS).map(([key, field]) => [key, { ...field, label: t(`settings_field.${key}`) }])),
    missing: absent.sort(),
    sent_as_shown: BUILT.sent_as_shown,
    starting: Object.fromEntries(Object.entries(STARTING_VALUES).filter(([key]) => absent.includes(key))),
    providers: [providerEntry(POLICY.provider, PROVIDER_DEFAULTS.llm_models[POLICY.provider], BUILT.key_env.providers[POLICY.provider], secrets)],
    embedding_providers: Object.hasOwn(PROVIDER_DEFAULTS.embedding, embedder ?? "")
      ? [providerEntry(embedder, PROVIDER_DEFAULTS.embedding[embedder].model, BUILT.key_env.embedding_providers[embedder], secrets)]
      : [],
    clef_ready: false,
    // The hosted onboarding has no notify step, so there is no recipient to offer.
    reader_email: null,
    // The address the session signed in with, which the page's Account block names; TriageServer
    // answers null.
    signed_in_as: signedInAs,
    languages: BUILT.languages,
    writable: stored !== null,
    locked: locks,
    limits: limitsOf(row, backupHours),
  };
}

// Names in `t`'s words for a list, as TriageServer's `_list`: "A, B, C".
const listOf = (t, [head, ...rest]) => rest.reduce((joined, item) => t("settings.list_more", { head: joined, item }), head);

// When the saved keys take effect, as TriageServer's `_values_note`: a live key reaches the pages,
// the rest the next run.
function valuesNote(t, keys) {
  const live = keys.filter((key) => FIELDS[key].live).map((key) => t(`settings_field.${key}`));
  if (!live.length) return t("settings_api.effective_next_run");
  if (live.length === keys.length) return t("settings_api.pages_within_a_minute");
  return t("settings_api.some_within_a_minute", { labels: listOf(t, live) });
}

// The schedule `previous` held with `change` put over it, written to the registry, or a refusal:
// the hours one or two whole ones and no more than the registry's maximum, and a zone the
// registry stores. `setSchedule` writes the registry and its copy in the tenant (hosted.js).
async function writeSchedule(t, change, { row, previous, setSchedule }) {
  const schedule = { times: change.times ?? previous?.times, timeZone: change.timeZone ?? previous?.timeZone };
  const field = change.times ? SCHEDULE_KEY : TIMEZONE_KEY;
  if (!digestHours(schedule.times, HOSTED_TIMES)) return { refused: refusedFor(t, { reason: "schedule" }, field) };
  const check = checkSchedule(schedule, row?.max_digest_times ?? DEFAULT_MAX_DIGEST_TIMES);
  if (check.tooMany) return { refused: refusedFor(t, { reason: "schedule_one" }, SCHEDULE_KEY) };
  const zone = { reason: "time_zone", zone: String(schedule.timeZone) };
  if (check.refused) return { refused: refusedFor(t, zone, TIMEZONE_KEY) };
  const answer = await setSchedule({ times: check.schedule.digestTimes, timeZone: check.schedule.timeZone });
  if (answer.refused) return { refused: refusedFor(t, zone, TIMEZONE_KEY) };
  return { schedule: check.schedule };
}

// `POST /api/settings/values` in TriageServer's shape (`_handle_post_values`): every key checked
// in its order before anything is written, the whole save or none of it. A locked key is refused
// before its own rule is asked, as TriageServer refuses one; an open key is held to the rule
// hosted_settings_rules.js holds it to, and written through TenantDb.saveSettings, which refuses
// a key the policy does not let a tenant write whoever calls it. The zone is the registry's:
// written there first, and put back if the rows are refused or fail.
async function saveValues(t, values, { db, stored, locks, registryRow, setSchedule }) {
  if (values === null || typeof values !== "object" || Array.isArray(values) || !Object.keys(values).length) {
    return refused(t("settings_api.values_empty"));
  }
  const rows = [];
  let zone;
  for (const [key, value] of Object.entries(values)) {
    const label = Object.hasOwn(FIELDS, key) ? t(`settings_field.${key}`) : null;
    if (label === null) return refused(t("settings_api.not_a_setting", { key: `'${key}'` }));
    if (Object.hasOwn(locks, key)) return lockRefusal(t, locks, key);
    if (FIELDS[key].route !== "plain") return refused(t("settings_api.own_form", { label }), key);
    if (key === TIMEZONE_KEY) {
      // A zone is a name: none, or anything else, is refused here, as `validate_setting` refuses
      // it, and never stands for the zone the registry holds.
      if (typeof value !== "string") return refusedFor(t, { reason: "time_zone", zone: String(value) }, TIMEZONE_KEY);
      zone = value;
      continue;
    }
    const checked = checkSettings({ [key]: value });
    if (checked.refused) return refusedFor(t, checked.refused);
    rows.push(...checked.rows);
  }
  let previous = null;
  const written = Object.fromEntries(rows);
  if (zone !== undefined) {
    const row = await registryRow();
    previous = registrySchedule(row);
    const wrote = await writeSchedule(t, { timeZone: zone }, { row, previous, setSchedule });
    if (wrote.refused) return wrote.refused;
    written[TIMEZONE_KEY] = wrote.schedule.timeZone;
  }
  if (rows.length) {
    let saved;
    try {
      saved = await db.saveSettings(rows);
    } catch (error) {
      if (previous) await setSchedule(previous);
      throw error;
    }
    if (saved.refused) {
      if (previous) await setSchedule(previous);
      return refused(refusalText(t, { reason: saved.refused, key: saved.key }), saved.key, saved.status);
    }
  }
  const held = { ...stored, ...written };
  return json({
    ok: true,
    values: written,
    note: valuesNote(t, Object.keys(written)),
    // The catalog the page is worded from now, as TriageServer's `ui_lang`.
    ui_lang: interfaceCatalogTag(held, Object.keys(CATALOGS)),
  });
}

// The four keys the page saves as one form on `POST /api/settings/vote-similarity`, which is the
// only route that saves any of them (`route: "vote"` in settings_fields.json).
const VOTE_KEYS = ["enabled", "provider", "model", "max_seeds"].map((field) => `vote_similarity.${field}`);
// A key with no row and a blank field are the same held value: the page sends "" for a model it
// shows empty.
const heldAs = (value) => (value === "" || value === undefined ? null : value);

// `POST /api/settings/vote-similarity` in TriageServer's shape (`_handle_post_vote`), for the two
// keys of the form a tenant writes, `vote_similarity.enabled` and `.max_seeds`. The embedder is the
// operator's (ADR-0049): sent as the run takes it, the pinned one, it is no change (`changedLock`'s
// rule, which leaves the switch and the seeds writable), changed it is refused as locked, and it is
// never stored; the answer names the four as TriageServer's does, the held ones as sent. Nothing
// calls an embedder, on or off: the run embeds on the operator's account, and TriageServer, given
// a locked embedder, checks none either.
async function saveVoteSimilarity(t, body, { db, stored, locks }) {
  const held = hostedValues(stored, null);
  const sent = Object.fromEntries(VOTE_KEYS.map((key) => [key, body?.[key.replace("vote_similarity.", "")]]));
  for (const key of VOTE_KEYS) {
    if (!Object.hasOwn(body ?? {}, key.replace("vote_similarity.", ""))) {
      return refused(t("settings_api.required", { label: t(`settings_field.${key}`) }), key);
    }
  }
  const changed = VOTE_KEYS.find((key) => Object.hasOwn(locks, key) && heldAs(sent[key]) !== heldAs(held[key]));
  if (changed) return lockRefusal(t, locks, changed);
  const rows = [];
  for (const key of VOTE_KEYS.filter((key) => POLICY.writable_settings.includes(key) && !Object.hasOwn(locks, key))) {
    const checked = checkSettings({ [key]: sent[key] });
    if (checked.refused) return refusedFor(t, checked.refused);
    rows.push(...checked.rows);
  }
  if (rows.length) {
    const saved = await db.saveSettings(rows);
    if (saved.refused) return refused(refusalText(t, { reason: saved.refused, key: saved.key }), saved.key, saved.status);
  }
  const values = Object.fromEntries(VOTE_KEYS.map((key) => [key, rows.find(([saved]) => saved === key)?.[1] ?? sent[key]]));
  return json({ ok: true, values, detail: t("settings_api.vote_operator_embedder"), note: t("settings_api.saved_next_run") });
}

// `POST /api/settings/schedule` in TriageServer's shape (`_handle_post_schedule`): `{times}`, the
// hours, written through the registry with the zone it holds kept, and answered sorted. Refused
// as a lock only when the hours change from the registry's.
async function saveSchedule(t, body, { locks, registryRow, setSchedule }) {
  const times = (Array.isArray(body?.times) ? body.times : []).map((time) => String(time).trim());
  const row = await registryRow();
  const previous = registrySchedule(row);
  const locked = changedLock(locks, { [SCHEDULE_KEY]: times }, { [SCHEDULE_KEY]: previous?.times });
  if (locked) return lockRefusal(t, locks, locked);
  const wrote = await writeSchedule(t, { times }, { row, previous, setSchedule });
  if (wrote.refused) return wrote.refused;
  return json({ ok: true, times: wrote.schedule.digestTimes, note: t("settings_api.effective_next_tick") });
}

// `GET /api/sources` in TriageServer's shape (`_handle_get_sources`): each source with its lane,
// the target it is fetched by and, for an RSS feed, its poll's health. `max_sources` is the cap a
// hosted tenant is held to (TriageServer's is null: no cap). A tenant never seeded has no table
// to write, so it answers as a deployment with none does.
function sourcesAnswer(t, listed) {
  const now = Date.now();
  return {
    writable: listed !== null,
    max_sources: POLICY.max_sources,
    sources: (listed ?? []).map(({ name, type, url, config, health }) => ({
      name,
      type,
      lane: config.lane ?? "skim",
      url,
      email_match: config.email_match ?? null,
      homepage: config.homepage ?? null,
      tags: config.tags ?? [],
      review: config.review ?? null,
      health: type === "rss" ? healthJson(t, health, now) : null,
    })),
  };
}

// The source field each refusal reason is about, for the page to mark; none for the rest.
const sourceFieldOf = (reason) => {
  if (reason === "source_name" || reason === "source_cap" || reason === "source_taken") return "name";
  if (reason === "lane") return "lane";
  return reason.startsWith("url_") ? "url" : null;
};

// A source field the page sends that holds nothing: absent, null, blank or an empty list.
const unset = (value) => value === undefined || value === null || value === "" || (Array.isArray(value) && value.length === 0);

// The first field of a source's body a hosted tenant may not set, or null. A tenant sets a name,
// a URL and a lane, and its source is an RSS feed; the page sends every field of a source, so a
// field that holds nothing, or what the source already holds (its tags and homepage, which only
// the operator sets, sent back by a rewrite), is no setting, and neither are the tags and language
// the onboarding catalog gives `listed`, its entry for the body's feed, which the wizard sends with
// a pick (ADR-0064).
function lockedSourceField(body, held, listed) {
  for (const [field, value] of Object.entries(body)) {
    // A review is the reader's decision, which only a decision changes (ADR-0050): ignored here.
    if (field === "name" || field === "url" || field === "lane" || field === "review" || unset(value)) continue;
    if (field === "type" && value === "rss") continue;
    if ((field === "tags" || field === "homepage") && JSON.stringify(value) === JSON.stringify(held?.config?.[field])) continue;
    if ((field === "tags" || field === "language") && listed && JSON.stringify(value) === JSON.stringify(listed[field])) continue;
    return field;
  }
  return null;
}

// `POST /api/sources` in TriageServer's shape (`_handle_post_source`): one RSS source added, or the
// one of that name rewritten, with what else its config held (its tags) kept. The rules are the
// hosted policy's (hosted_settings_rules.js `rssSource`, `urlRefusal`), and the cap, newsletters
// counted, is enforced in TenantDb.saveSource, in the one turn that writes the row, so two saves
// at once cannot both take the last place. A feed at an address the catalog and the tenant's sources
// lack is fetched once first and refused unless it answers a feed (hosted_feed_check.js, ADR-0113),
// so a new lane or name at an address already held fetches nothing.
async function saveSource(t, request, db, listed, ownHosts) {
  if (listed === null) return refused(refusalText(t, { reason: "not_seeded" }), null, STATUS.not_seeded);
  const read = await bodyOf(request);
  if (read.refused) return refused(refusalText(t, read.refused), null, STATUS[read.refused.reason] ?? 400);
  const body = read.body;
  if (body === null || typeof body !== "object" || Array.isArray(body)) return refused(refusalText(t, { reason: "body" }));
  if (Object.keys(body).sort().join() === "lane,name") return saveLane(t, body, db);
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const entry = catalogFeed(body.url);
  const locked = lockedSourceField(body, listed.find((source) => source.name === name), entry);
  if (locked !== null) return refused(t("settings_api.source_field_locked", { field: locked }), locked);
  const made = rssSource(body, ownHosts);
  if (made.refused) return refused(refusalText(t, made.refused), sourceFieldOf(made.refused.reason));
  // A catalog feed is saved with the catalog's tags and language under the lane the body names.
  const row = entry ? withCatalog(made.row, entry) : made.row;
  const key = addressKey(row.url);
  if (!entry && !listed.some((source) => addressKey(source.url) === key)) {
    const unread = await feedRefusal(row.url, ownHosts);
    if (unread) return refused(refusalText(t, unread), "url");
  }
  const saved = await db.saveSource(row, POLICY.max_sources);
  if (saved.refused) {
    const refusal = { reason: saved.refused, name: made.row.name, max: String(POLICY.max_sources) };
    return refused(refusalText(t, refusal), sourceFieldOf(saved.refused), saved.status);
  }
  return json({ ok: true, name: made.row.name, note: t("settings_api.effective_next_run") });
}

// The wizard's change of a lane, `{name, lane}` alone, which adds no source. A name that is no RSS
// source is told apart by its reason, so the wizard drops its row.
async function saveLane(t, { name, lane }, db) {
  if (!LANES.includes(lane)) return refused(refusalText(t, { reason: "lane" }), "lane");
  const saved = typeof name === "string" ? await db.setSourceLane(name, lane) : { refused: "source_missing" };
  if (saved.refused) {
    return json({ ok: false, reason: saved.refused, error: t("settings_api.source_missing", { name: String(name) }) }, STATUS.source_missing);
  }
  return json({ ok: true, name, note: t("settings_api.effective_next_run") });
}

// `DELETE /api/sources/<name>` in TriageServer's shape (`_handle_delete_source`), the one answer
// that differs by design from TriageServer's old one: a name that is no source is refused 404 on
// both, so a page showing a source another tab retired is told so. An RSS source goes; a
// newsletter source is stopped and keeps its row, since one with no row is made again by its
// sender's next mail (ADR-0050).
async function deleteSource(t, path, db, listed) {
  if (listed === null) return refused(refusalText(t, { reason: "not_seeded" }), null, STATUS.not_seeded);
  let name;
  try {
    name = decodeURIComponent(path.slice(SOURCE_PREFIX.length));
  } catch {
    return refused(refusalText(t, { reason: "source_name" }), "name");
  }
  if (listed.find((one) => one.name === name)?.type === NEWSLETTER) {
    const stopped = await db.setSourceReview(name, SOURCE_DECISIONS.stop);
    if (stopped.refused) return refused(refusalText(t, { reason: stopped.refused }), null, stopped.status);
    return json({ ok: true, name, review: SOURCE_DECISIONS.stop, note: t("settings_api.effective_next_run") });
  }
  const deleted = await db.deleteSource(name);
  if (deleted.refused) return refused(refusalText(t, { reason: deleted.refused }), null, deleted.status);
  if (deleted.deleted === 0) return refused(t("settings_api.source_missing", { name }), null, STATUS.source_missing);
  return json({ ok: true, name, note: t("settings_api.effective_next_run") });
}

// `POST /api/sources/<name>/review` in TriageServer's shape (`_handle_post_source_review`): a
// newsletter source kept, stopped or restored, from any state. A stop keeps the row
// (TenantDb.setSourceReview).
async function reviewSource(t, request, path, db, listed) {
  if (listed === null) return refused(refusalText(t, { reason: "not_seeded" }), null, STATUS.not_seeded);
  let name;
  try {
    name = decodeURIComponent(path.slice(SOURCE_PREFIX.length, -REVIEW_SUFFIX.length));
  } catch {
    return refused(refusalText(t, { reason: "source_name" }), "name");
  }
  const read = await bodyOf(request);
  if (read.refused) return refused(refusalText(t, read.refused), null, STATUS[read.refused.reason] ?? 400);
  const source = listed.find((one) => one.name === name);
  if (!source) return refused(t("settings_api.source_missing", { name }), null, STATUS.source_missing);
  const decision = read.body?.decision;
  if (!isDecision(decision)) return refused(t("settings_api.review_decision"), "decision");
  if (source.type !== NEWSLETTER) return refused(t("settings_api.source_not_newsletter", { name }), "decision");
  const review = SOURCE_DECISIONS[decision];
  const set = await db.setSourceReview(name, review);
  if (set.refused) return refused(refusalText(t, { reason: set.refused, max: String(POLICY.max_newsletter_sources) }), null, set.status);
  return json({ ok: true, name, review, note: t("settings_api.effective_next_run") });
}

// The page's policy, its own and none of the sandboxed site's: scripts and styles from this
// Worker's /static/ and the build's hashes of the page's inline ones (its probe and its layout),
// fonts from this Worker's /static/ too, fetches to this origin, and no form, base or frame.
export function sharedPagePolicy(origin, page) {
  const hashes = (list) => list.map((hash) => `'${hash}'`).join(" ");
  return [
    "default-src 'none'",
    `script-src ${origin}${STATIC} ${hashes(page.script_hashes)}`,
    `style-src ${origin}${STATIC} ${hashes(page.style_hashes)}`,
    `font-src ${origin}${STATIC}`,
    "img-src 'self'",
    "connect-src 'self'",
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// The built page, with the session's vote token in a <meta> at the end of its <head> when there is
// one, as a page the run wrote is served (hosted_pages.js): its capability probe sends it, and the
// Worker answers a signed-in reader, so the site bar shows its Archive and Settings links. Before
// it, the session's form token, which settings.js sends with every write. No inline block
// changes, so the policy's hashes still hold.
function servePage(request, tag, token, form) {
  const page = BUILT.pages[tag] ?? BUILT.pages.en;
  const metas = [
    form && `<meta name="${FORM_TOKEN_META}" content="${form}">\n`,
    token && `<meta name="${VOTE_TOKEN_META}" content="${token}">\n`,
  ].filter(Boolean);
  const html = metas.length ? page.html.replace("</head>", `${metas.join("")}</head>`) : page.html;
  return new Response(html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": sharedPagePolicy(new URL(request.url).origin, page),
    },
  });
}

// The fonts every page draws in, to anyone: a tenant's page is sandboxed to an opaque origin
// (ADR-0033), so its browser asks for them cross-origin and with no cookie. They are public files.
export const isFontPath = (path) => Object.hasOwn(FONTS.files, path);

export function serveFont(request, path) {
  if (request.method !== "GET" && request.method !== "HEAD") return json({ error: `${path} takes GET` }, 405);
  const response = serveStatic(request, path);
  response.headers.set("Access-Control-Allow-Origin", "*");
  return response;
}

// One built /static/ file, kept by the browser and asked for again each time, as TriageServer
// serves /static/ (`no-cache` with an ETag); private, since only a session reaches all but the fonts.
// The tour's own files are in its build (hosted_tour.js, ADR-0093).
function serveStatic(request, path) {
  const file = [BUILT.files, FONTS.files, TOUR.files].find((files) => Object.hasOwn(files, path))?.[path];
  if (!file) return json({ error: "not found" }, 404);
  const headers = { "Content-Type": file.type, "Cache-Control": "private, no-cache", ETag: file.etag };
  const asked = (request.headers.get("If-None-Match") ?? "").split(",").map((tag) => tag.trim().replace(/^W\//, ""));
  if (asked.includes(file.etag)) return new Response(null, { status: 304, headers });
  const body = file.encoding === "base64" ? Uint8Array.from(atob(file.body), (char) => char.charCodeAt(0)) : file.body;
  return new Response(body, { status: 200, headers });
}

// `deps`: `db`, the session's tenant's object (TenantDb: settings, saveSettings, sourceList,
// saveSource, deleteSource, setSourceReview); `registryRow()`, that tenant's registry row, whose schedule the page
// shows; `setSchedule({times, timeZone})`, which writes the registry's schedule and its copy and
// answers `{refused}` or not; `secrets`, the names of the operator's keys the Worker holds, which
// its model gateway adds to a run's calls and no container is handed (hosted_model.js `heldSecrets`);
// `backupHours`, the UTC hours the operator's backup keeps clear (hosted_backup.js `backupHours`), which the
// onboarding page leaves out of a suggested publish hour; `ownHosts`, this Worker's host names, which no feed may name; `locks`, the policy's
// (`tenantLocks`) unless a test names others; `voteToken()`, the session's vote token for the
// page, or none; `formToken`, the session's form token (hosted_session.js `formToken`), which
// the page carries and every write must send back: with none, every write is refused; `account`,
// the session's account writes (hosted_account.js `askAccountLink`, `signOutAll`, `disconnectTools`); `inbox`, what
// hosted_inbox.js `inboxAnswer` takes but the tenant's mail, which is read from `db`; `mcpTokens`,
// what hosted_mcp_tokens.js `handleMcpTokens` takes for the session's tenant, or none, which
// answers its path 404; `google`, the session's Google row (hosted_account.js `googleState`,
// `linkGoogle`, `unlinkGoogle`), or none while the Worker has no Google client, which answers its
// three paths 404; `claude`, the session's Claude row, the same for the Claude client (ADR-0105);
// `signedInAs`, the session's address, which GET /api/settings names; and `pending`, whether the
// tenant's deletion is pending, which refuses every path.
export async function handleSharedSettings(
  request,
  {
    path,
    db,
    registryRow,
    setSchedule,
    secrets = new Set(),
    backupHours = [],
    ownHosts = [],
    locks = tenantLocks(),
    voteToken = null,
    formToken = null,
    account = null,
    inbox = null,
    mcpTokens = null,
    google = null,
    claude = null,
    signedInAs = null,
    pending = false,
  },
) {
  // Without the Worker's Google client the Google paths are no route at all.
  if (GOOGLE_APIS.has(path) && !google) return json({ error: "not found" }, 404);
  if (CLAUDE_APIS.has(path) && !claude) return json({ error: "not found" }, 404);
  const method = request.method === "HEAD" ? "GET" : request.method;
  const posts = [VALUES_API, SCHEDULE_API, VOTE_API, LINK_API, SIGN_OUT_API, DISCONNECT_API, GOOGLE_LINK_API, GOOGLE_UNLINK_API, CLAUDE_LINK_API, CLAUDE_UNLINK_API];
  const allowed =
    posts.includes(path) ? ["POST"]
    : path === SOURCES_API ? ["GET", "POST"]
    : path === MCP_TOKEN_API ? ["GET", "POST", "DELETE"]
    : isSourcePath(path) ? ["DELETE"]
    : isReviewPath(path) ? ["POST"]
    : ["GET"];
  if (!allowed.includes(method)) return json({ ok: false, error: `${path} takes ${allowed.join(" or ")}` }, 405);
  if (pending) {
    const t = translator(interfaceCatalogTag(await db.settings(LANGUAGE_KEYS), Object.keys(CATALOGS)));
    return json({ ok: false, error: t("account.refused_pending"), reason: "deletion_pending" }, 409);
  }
  if (path.startsWith(STATIC)) return serveStatic(request, path);
  if (Object.hasOwn(EMPTY_READS, path)) return json(EMPTY_READS[path]);
  if (path === INBOX_API) {
    if (!inbox) return json({ error: "not found" }, 404);
    return json(await inboxAnswer({ ...inbox, mail: (limit) => db.inbox(limit) }));
  }
  const stored = await db.settings(STORED_KEYS);
  const tag = interfaceCatalogTag(stored, Object.keys(CATALOGS));
  if (path === SHARED_PAGE) return servePage(request, tag, voteToken && request.method === "GET" ? await voteToken() : null, formToken);
  const t = translator(tag);
  if (path === SETTINGS_API) return json(settingsAnswer(t, stored, await registryRow(), secrets, locks, backupHours, signedInAs));
  if (path === SOURCES_API && method === "GET") return json(sourcesAnswer(t, await db.sourceList()));
  if (path === MCP_TOKEN_API && !mcpTokens) return json({ error: "not found" }, 404);
  if (path === MCP_TOKEN_API && method === "GET") return handleMcpTokens(t, request, mcpTokens);
  if (path === GOOGLE_API) return googleState(t, google);
  if (path === CLAUDE_API) return claudeState(t, claude);
  // A same-origin fetch only, as every hosted settings write (hosted_session.js `sameOrigin`); its
  // `reason` is TriageServer's for the same refusal, which the page words as its own.
  if (!sameOrigin(request)) {
    return json({ ok: false, error: refusalText(t, { reason: "cross_origin" }), reason: "cross_origin" }, STATUS.cross_origin);
  }
  // A page served to another session, such as a reader's tab left open after they signed out and
  // another reader signed in on the same browser, holds that session's token: its write is
  // refused, and nothing is saved to the tenant the cookie now names.
  if (!formToken || !sameText(request.headers.get(FORM_TOKEN_HEADER) ?? "", formToken)) {
    return json({ ok: false, error: refusalText(t, { reason: "form_token" }), reason: "form_token" }, STATUS.form_token);
  }
  if (path === LINK_API) return askAccountLink(t, request, account);
  if (path === SIGN_OUT_API) return signOutAll(account);
  if (path === DISCONNECT_API) return disconnectTools(t, account);
  if (path === GOOGLE_LINK_API) return linkGoogle(google);
  if (path === GOOGLE_UNLINK_API) return unlinkGoogle(t, google);
  if (path === CLAUDE_LINK_API) return linkClaude(claude);
  if (path === CLAUDE_UNLINK_API) return unlinkClaude(t, claude);
  if (path === MCP_TOKEN_API) return handleMcpTokens(t, request, mcpTokens);
  if (path === SOURCES_API) {
    const hosts = [...new Set([new URL(request.url).hostname, ...ownHosts].map((host) => host.toLowerCase()))];
    return saveSource(t, request, db, await db.sourceList(), hosts);
  }
  if (isSourcePath(path)) return deleteSource(t, path, db, await db.sourceList());
  if (isReviewPath(path)) return reviewSource(t, request, path, db, await db.sourceList());
  if (stored === null) return refusedFor(t, { reason: "not_seeded" }, null);
  const read = await bodyOf(request);
  if (read.refused) return refusedFor(t, read.refused, null);
  const deps = { db, stored, locks, registryRow, setSchedule };
  if (path === SCHEDULE_API) return saveSchedule(t, read.body, deps);
  if (path === VOTE_API) return saveVoteSimilarity(t, read.body, deps);
  return saveValues(t, read.body?.values, deps);
}
