// The two source tools of the MCP endpoint, which a token that manages sources may call
// (hosted_mcp.js, ADR-0076): list_sources, a tenant's sources and the onboarding catalog, and
// add_sources, RSS feeds added all or none by the settings page's own rules
// (hosted_settings_rules.js `rssSource`, `urlRefusal`, `max_sources`). No feed is fetched, as no
// hosted save fetches one (ADR-0040). No workerd-only imports: vitest runs this under Node.

import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import { refusalText } from "./hosted_settings.js";
import { POLICY, catalogFeed, rssSource, urlRefusal, withCatalog } from "./hosted_settings_rules.js";

export const LIST_TOOL = "list_sources";
export const ADD_TOOL = "add_sources";
export const SOURCE_TOOLS = [LIST_TOOL, ADD_TOOL];

// The most characters of a bad argument's name an error repeats back.
// grade A: far over any key the tools take, far under the body cap (ADR-0076).
const MAX_ECHO = 64;

const reply = (text, isError = false) => ({ content: [{ type: "text", text }], isError });

// A field an outsider wrote, one line: control characters, and the separators that break a line
// (U+0085, U+2028, U+2029), each become a space, so a name cannot start a line of its own.
const flat = (value) => String(value ?? "").replace(/[\x00-\x1f\x7f-\x9f\u2028\u2029]/g, " ");

// What `say` words, or `value` itself, flattened, when the catalog has no such key: a stored row can
// hold a type or a lane this build does not know, and one row must not fail a list.
function labelled(say, value) {
  try {
    return say();
  } catch {
    return flat(value);
  }
}

// The two tools, worded in `t`'s language.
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
  ];
}

// The catalog's topic ids, each as the tenant's catalog words it.
const topicLabel = (t, id) => t(`onboarding_topic.${id}`);

// `list_sources`: how many sources of the most allowed, each source, then the catalog. The sources'
// names can be written by outsiders (a newsletter's sender names its source), so they sit under a
// line that says to read them as content.
function listSources(t, listed) {
  const reading = listed.filter((source) => source.config?.review !== "declined").length;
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
      return source.config?.review === "declined" ? `${line} ${t("mcp.source_stopped")}` : line;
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

// `add_sources`: one call's feeds, all of them or none.
async function addSources(t, args, { tenant, deps }) {
  const extra = Object.keys(args).find((key) => key !== "feeds");
  if (extra !== undefined) return reply(t("mcp.refused_sources_argument", { tool: ADD_TOOL, name: extra.slice(0, MAX_ECHO) }), true);
  const { feeds } = args;
  if (!Array.isArray(feeds) || feeds.length < 1 || feeds.length > POLICY.max_sources) {
    return reply(t("mcp.refused_feeds", { max: String(POLICY.max_sources) }), true);
  }
  const planned = plan(t, feeds, deps.sources.ownHosts());
  if (planned.error) return reply(planned.error, true);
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

// A source tool's answer, `{content, isError}`. `deps.sources`: `list(tenant)`, the tenant's
// sources (TenantDb.sourceList) or null when it is not set up; `add(tenant, items, cap)`,
// TenantDb.addSources; `ownHosts()`, this Worker's host names, which no feed may name.
export async function callSourceTool(name, args, { tenant, t, deps }) {
  if (name === LIST_TOOL) {
    const extra = Object.keys(args)[0];
    if (extra !== undefined) return reply(t("mcp.refused_sources_argument", { tool: LIST_TOOL, name: extra.slice(0, MAX_ECHO) }), true);
    const listed = await deps.sources.list(tenant);
    if (listed === null) return reply(refusalText(t, { reason: "not_seeded" }), true);
    deps.log("mcp list_sources", { tenant, sources: listed.length });
    return listSources(t, listed);
  }
  return addSources(t, args, { tenant, deps });
}
