// The source tools of the MCP endpoint, which a token that manages sources may call
// (hosted_mcp.js, ADR-0076): list_sources, a tenant's sources and the onboarding catalog,
// add_sources, RSS feeds added all or none by the settings page's own rules
// (hosted_settings_rules.js `rssSource`, `urlRefusal`, `max_sources`), and remove_sources, which
// removes RSS sources and stops newsletters as the settings page does, in two calls: the first
// changes nothing and answers a code made from the named sources as they stand, and only a second
// call with that code removes them. The code holds no secret: it is a hash of those sources' rows,
// so a change to any of them, or another set of names, makes a different one. A feed add_sources
// adds that is neither the catalog's nor one the tenant holds is fetched once first, as the settings
// page fetches one (hosted_feed_check.js, ADR-0113). No workerd-only imports: vitest runs this under Node.

import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import { feedRefusals } from "./hosted_feed_check.js";
import { tokenHash } from "./hosted_session.js";
import { refusalText } from "./hosted_settings.js";
import { POLICY, addressKey, catalogFeed, rssSource, urlRefusal, withCatalog } from "./hosted_settings_rules.js";
import { NEWSLETTER } from "./source_review.js";

export const LIST_TOOL = "list_sources";
export const ADD_TOOL = "add_sources";
export const REMOVE_TOOL = "remove_sources";
export const SOURCE_TOOLS = [LIST_TOOL, ADD_TOOL, REMOVE_TOOL];
// The tools that write, whose errors can carry an address or a name.
export const WRITE_TOOLS = [ADD_TOOL, REMOVE_TOOL];

// How many characters of a confirmation code the first call answers: 48 bits of the hash.
// grade A: the code is no secret, only a stamp that a change to the sources makes stale; long enough
// that a made-up one is never right by luck (ADR-0076).
const CODE_LENGTH = 12;

// The most characters of a bad argument's name an error repeats back.
// grade A: far over any key the tools take, far under the body cap (ADR-0076).
const MAX_ECHO = 64;

// The most characters of a feed's poll error the list shows: it can quote the address a site
// redirected to, which that site wrote and could make as long as it likes.
// grade A: over any error the poll makes of an ordinary address, far under a page of text.
const MAX_POLL_ERROR = 300;

const reply = (text, isError = false) => ({ content: [{ type: "text", text }], isError });

// A field an outsider wrote, one line: control characters, and the separators that break a line
// (U+0085, U+2028, U+2029), each become a space, so a name cannot start a line of its own.
export const flat = (value) => String(value ?? "").replace(/[\x00-\x1f\x7f-\x9f\u2028\u2029]/g, " ");

// What `say` words, or `value` itself, flattened, when the catalog has no such key: a stored row can
// hold a type or a lane this build does not know, and one row must not fail a list.
function labelled(say, value) {
  try {
    return say();
  } catch {
    return flat(value);
  }
}

// The tools, worded in `t`'s language.
export function sourceTools(t) {
  return [
    {
      name: LIST_TOOL,
      title: t("mcp.list_sources_title"),
      description: t("mcp.list_sources_description"),
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    },
    {
      name: ADD_TOOL,
      title: t("mcp.add_sources_title"),
      description: t("mcp.add_sources_description", { max: String(POLICY.max_sources) }),
      inputSchema: {
        type: "object",
        properties: {
          feeds: {
            type: "array",
            description: t("mcp.param_feeds"),
            minItems: 1,
            maxItems: POLICY.max_sources,
            items: {
              type: "object",
              properties: {
                url: { type: "string", description: t("mcp.param_feed_url") },
                name: { type: "string", description: t("mcp.param_feed_name") },
              },
              required: ["url"],
              additionalProperties: false,
            },
          },
        },
        required: ["feeds"],
        additionalProperties: false,
      },
      annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    },
    {
      name: REMOVE_TOOL,
      title: t("mcp.remove_sources_title"),
      description: t("mcp.remove_sources_description", { max: String(POLICY.max_sources) }),
      inputSchema: {
        type: "object",
        properties: {
          names: {
            type: "array",
            description: t("mcp.param_remove_names"),
            minItems: 1,
            maxItems: POLICY.max_sources,
            items: { type: "string" },
          },
          code: { type: "string", description: t("mcp.param_remove_code") },
        },
        required: ["names"],
        additionalProperties: false,
      },
      annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false },
    },
  ];
}

// The catalog's topic ids, each as the tenant's catalog words it.
const topicLabel = (t, id) => t(`onboarding_topic.${id}`);

// `list_sources`: how many sources of the most allowed, each source, with why its last poll failed
// when it did, then the catalog. The sources' names can be written by outsiders (a newsletter's
// sender names its source), so they sit under a line that says to read them as content.
function listSources(t, listed) {
  const reading = listed.filter((source) => source.type === "rss" && source.config?.review !== "declined").length;
  const lines = [
    t("mcp.sources_count", { count: String(reading), max: String(POLICY.max_sources) }),
    t("mcp.sources_untrusted"),
    ...listed.map((source) => {
      const lane = source.config?.lane ?? "skim";
      const where = source.type === "newsletter" ? String(source.config?.email_match ?? "").replace(/^from:/, "") : (source.url ?? "");
      const line = t("mcp.source_line", {
        name: flat(source.name),
        type: labelled(() => t(`source_type.${source.type}`), source.type),
        where: flat(where),
        lane: labelled(() => t(`lane.${lane}`), lane),
      });
      if (source.config?.review === "declined") return `${line} ${t("mcp.source_stopped")}`;
      if (!source.health?.consecutive_failures) return line;
      return `${line} ${t("mcp.source_failing", { error: flat(source.health.last_error).slice(0, MAX_POLL_ERROR) })}`;
    }),
    t("mcp.catalog_heading", { topics: FEED_CATALOG.topics.map(({ id }) => topicLabel(t, id)).join(", ") }),
    ...FEED_CATALOG.feeds.map((feed) =>
      t("mcp.catalog_feed", {
        name: feed.name,
        url: feed.url,
        language: feed.language ?? "",
        topics: (feed.topics ?? []).map((id) => topicLabel(t, id)).join(", "),
      }),
    ),
  ];
  return reply(lines.join("\n"));
}

// The rows `feeds` stand for, or `{error}`, naming the first item that fails: each item held to
// the settings page's rules, a catalog address stored as the wizard stores that pick, any other
// under its given name, else its host, which the tenant's object makes distinct.
function plan(t, feeds, ownHosts) {
  const items = [];
  for (const [index, feed] of feeds.entries()) {
    const n = String(index + 1);
    if (feed === null || typeof feed !== "object" || Array.isArray(feed) || typeof feed.url !== "string" || (feed.name !== undefined && typeof feed.name !== "string")) {
      return { error: t("mcp.refused_feed", { n }) };
    }
    const extra = Object.keys(feed).find((key) => key !== "url" && key !== "name");
    if (extra !== undefined) return { error: t("mcp.refused_feed_key", { n, name: extra.slice(0, MAX_ECHO) }) };
    if (feed.name !== undefined && !feed.name.isWellFormed()) return { error: t("mcp.refused_feed_name", { n }) };
    const refused = (refusal) => ({ error: t("mcp.refused_item", { n, url: flat(feed.url.slice(0, MAX_ECHO)), reason: refusalText(t, refusal) }) });
    const wrong = urlRefusal(feed.url, ownHosts);
    if (wrong) return refused(wrong);
    const entry = catalogFeed(feed.url);
    const host = new URL(feed.url.trim()).hostname.toLowerCase();
    const made = rssSource(entry ? { name: entry.name, url: entry.url, lane: entry.lane } : { name: feed.name?.trim() || host, url: feed.url }, ownHosts);
    if (made.refused) return refused(made.refused);
    const row = entry ? withCatalog(made.row, entry) : made.row;
    items.push({ name: row.name, url: row.url, config: row.config, distinct: !entry });
  }
  return { items };
}

// Why the feeds of `items` that are new to the tenant and not the catalog's do not read as feeds,
// one line for each that fails (an address fetched once, a few at a time), or null when every one reads.
async function unreadFeeds(t, feeds, items, { tenant, deps, ownHosts }) {
  const listed = await deps.sources.list(tenant);
  const held = new Set((listed ?? []).map((source) => addressKey(source.url)).filter(Boolean));
  const fetched = items.filter((item) => item.distinct && !held.has(addressKey(item.url)));
  const refusals = await feedRefusals(fetched.map((item) => item.url), ownHosts);
  const checked = items.map((item) => refusals[fetched.indexOf(item)] ?? null);
  const lines = checked.flatMap((refusal, index) =>
    refusal ? [t("mcp.refused_item", { n: String(index + 1), url: flat(feeds[index].url.slice(0, MAX_ECHO)), reason: refusalText(t, refusal) })] : [],
  );
  return lines.length ? lines.join("\n") : null;
}

// `add_sources`: one call's feeds, all of them or none.
async function addSources(t, args, { tenant, deps }) {
  const extra = Object.keys(args).find((key) => key !== "feeds");
  if (extra !== undefined) return reply(t("mcp.refused_sources_argument", { tool: ADD_TOOL, name: extra.slice(0, MAX_ECHO) }), true);
  const { feeds } = args;
  if (!Array.isArray(feeds) || feeds.length < 1 || feeds.length > POLICY.max_sources) {
    return reply(t("mcp.refused_feeds", { max: String(POLICY.max_sources) }), true);
  }
  const ownHosts = deps.sources.ownHosts();
  const planned = plan(t, feeds, ownHosts);
  if (planned.error) return reply(planned.error, true);
  const unread = await unreadFeeds(t, feeds, planned.items, { tenant, deps, ownHosts });
  if (unread) return reply(unread, true);
  const saved = await deps.sources.add(tenant, planned.items, POLICY.max_sources);
  if (saved.refused === "source_taken") {
    if (!saved.holder) return reply(t("mcp.refused_name_clash"), true);
    const { name, url, type } = saved.holder;
    const where = url ? flat(url) : labelled(() => t(`source_type.${type}`), type);
    return reply(t("mcp.refused_name_taken", { n: String(saved.index + 1), name: flat(name), where }), true);
  }
  if (saved.refused === "source_cap") {
    return reply(t("mcp.refused_cap", { held: String(saved.held), asked: String(saved.asked), max: String(POLICY.max_sources) }), true);
  }
  if (saved.refused) return reply(refusalText(t, { reason: saved.refused, max: String(POLICY.max_sources) }), true);
  deps.log("mcp add_sources", { tenant, added: saved.added.length, held: saved.held.length });
  const names = (rows) => rows.map(({ name, url }) => t("mcp.source_named", { name: flat(name), url: flat(url) })).join("; ");
  const lines = [
    saved.added.length ? t("mcp.sources_added", { count: String(saved.added.length), names: names(saved.added) }) : t("mcp.sources_none_added"),
    saved.held.length ? t("mcp.sources_held", { count: String(saved.held.length), names: names(saved.held) }) : null,
    t("mcp.sources_next"),
  ];
  return reply(lines.filter(Boolean).join("\n"));
}

// The code of `rows`, the stored sources a removal names: a hash of what each holds, so it is the
// same while they are, and another once one of them changes or the names do.
const removalCode = async (rows) =>
  (await tokenHash(JSON.stringify(rows.map(({ name, type, url, config }) => [name, type, url, config])))).slice(0, CODE_LENGTH);

// `remove_sources`: with no `code`, what `names` would remove and the code to confirm it; with one,
// the removal itself, all of the named sources or none. A name is matched against the stored names
// as list_sources shows them, flattened.
async function removeSources(t, args, { tenant, deps }) {
  const extra = Object.keys(args).find((key) => key !== "names" && key !== "code");
  if (extra !== undefined) return reply(t("mcp.refused_sources_argument", { tool: REMOVE_TOOL, name: extra.slice(0, MAX_ECHO) }), true);
  const { names, code } = args;
  if (!Array.isArray(names) || names.length < 1 || names.length > POLICY.max_sources || names.some((name) => typeof name !== "string")) {
    return reply(t("mcp.refused_remove_names", { max: String(POLICY.max_sources) }), true);
  }
  if (code !== undefined && typeof code !== "string") return reply(t("mcp.refused_remove_code"), true);
  const listed = await deps.sources.list(tenant);
  if (listed === null) return reply(refusalText(t, { reason: "not_seeded" }), true);
  const named = new Set();
  for (const name of names) {
    const matches = listed.filter((source) => flat(source.name) === name);
    const shown = flat(name.slice(0, MAX_ECHO));
    if (matches.length === 0) return reply(t("mcp.refused_remove_unknown", { name: shown }), true);
    if (matches.length > 1) return reply(t("mcp.refused_remove_ambiguous", { name: shown }), true);
    named.add(matches[0]);
  }
  const rows = listed.filter((source) => named.has(source)).map(({ name, type, url, config }) => ({ name, type, url, config }));
  const expected = await removalCode(rows);
  const line = ({ name, type, url, config }) =>
    t("mcp.source_named", { name: flat(name), url: flat(type === NEWSLETTER ? String(config?.email_match ?? "").replace(/^from:/, "") : (url ?? "")) });
  const group = (newsletters, say) => {
    const some = rows.filter((row) => (row.type === NEWSLETTER) === newsletters);
    return some.length ? say(some.length, some.map(line).join("; ")) : null;
  };
  if (code === undefined) {
    deps.log("mcp remove_sources asked", { tenant, named: rows.length });
    return reply(
      [
        group(false, (count, list) => t("mcp.would_remove", { count: String(count), names: list })),
        group(true, (count, list) => t("mcp.would_stop", { count: String(count), names: list })),
        t("mcp.remove_ask", { code: expected }),
      ]
        .filter(Boolean)
        .join("\n"),
    );
  }
  if (code !== expected) return reply(t("mcp.refused_remove_stale"), true);
  const done = await deps.sources.remove(tenant, rows);
  if (done.refused === "source_changed") return reply(t("mcp.refused_remove_stale"), true);
  if (done.refused) return reply(refusalText(t, { reason: done.refused }), true);
  deps.log("mcp remove_sources", { tenant, removed: rows.length });
  return reply(
    [
      group(false, (count, list) => t("mcp.removed", { count: String(count), names: list })),
      group(true, (count, list) => t("mcp.stopped", { count: String(count), names: list })),
      t("mcp.remove_next"),
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

// A source tool's answer, `{content, isError}`. `deps.sources`: `list(tenant)`, the tenant's
// sources (TenantDb.sourceList) or null when it is not set up; `add(tenant, items, cap)`,
// TenantDb.addSources; `remove(tenant, rows)`, TenantDb.removeSources; `ownHosts()`, this Worker's host names, which no feed may name.
export async function callSourceTool(name, args, { tenant, t, deps }) {
  if (name === LIST_TOOL) {
    const extra = Object.keys(args)[0];
    if (extra !== undefined) return reply(t("mcp.refused_sources_argument", { tool: LIST_TOOL, name: extra.slice(0, MAX_ECHO) }), true);
    const listed = await deps.sources.list(tenant);
    if (listed === null) return reply(refusalText(t, { reason: "not_seeded" }), true);
    deps.log("mcp list_sources", { tenant, sources: listed.length });
    return listSources(t, listed);
  }
  if (name === REMOVE_TOOL) return removeSources(t, args, { tenant, deps });
  return addSources(t, args, { tenant, deps });
}
