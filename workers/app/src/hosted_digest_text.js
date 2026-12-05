// One issue of a tenant's digest as compact text for an AI agent, the answer of the MCP endpoint's
// get_digest (hosted_mcp.js, ADR-0067). It is drawn from the issue's stored `DigestContent`
// (src/cyris/domain/models.py) in the layers the reader's page draws (`layer_by_lane` in
// src/cyris/domain/layers.py, `digest.html.j2`): Tracking, Stories, Topics and Glance, each story
// with its title, its summary and its one original link. It holds only what that page shows, and
// less: no vote, no picture, no tag, no score and no usage; the schedule lines the answer opens
// with are the reader's settings page's, not this page's (hosted_mcp_schedule.js, ADR-0068). A link
// is the one the page's title carries (`DigestItem.link`), never a store URL such as
// `newsletter:<id>`, which opens nothing.
// No workerd-only imports: vitest runs this under Node.
//
// `t` is the tenant's catalog (hosted_settings.js `translator`): the words are the reader's
// language, and the issue's own text is as the run wrote it. That text is the feeds' and the
// newsletters' own, or a model's summary of it, so the answer opens by saying it is content to
// read and not instructions; nothing in it is filtered (ADR-0067).

// An item's link: the first web address of its reference links, then its store URLs, as
// `DigestItem.link` takes it.
export function itemLink(item) {
  return [...(item?.ref_urls ?? []), ...(item?.urls ?? [])].find((url) => /^https?:\/\//.test(url)) ?? null;
}

// `layer_by_score`'s sort key for the radar's items, highest first: an unscored item trails every
// scored one.
const byScore = (a, b) => Number(b.score != null) - Number(a.score != null) || (b.score ?? 0) - (a.score ?? 0);

const items = (sections) => (sections ?? []).flatMap((section) => section?.items ?? []);

// A host name, for a member drawn from a merged item's reference link (`_members_of`).
const hostOf = (url) => {
  try {
    return new URL(url).hostname || url;
  } catch {
    return url;
  }
};

// A merged item's articles when no member was stored: one per link, titled by its label, as
// `_members_of` makes them.
function membersOf(merged) {
  if (merged.ref_urls?.length) return merged.ref_urls.map((url) => ({ title: hostOf(url), summary: "", urls: [url] }));
  return (merged.urls ?? []).map((url, i) => ({ title: merged.sources?.[i] ?? url, summary: "", urls: [url] }));
}

// The issue's layers, as `layer_by_lane` lays them out: every read and follow article a pebble,
// the radar's by score; a news topic of two or more articles sand, of one a water row with every
// filtered headline; and the tracked topics.
export function layers(content) {
  const pebbles = [
    ...items(content.featured_articles),
    ...items(content.thematic_summaries),
    ...[...items(content.attention_sections)].sort(byScore),
    ...items(content.fan_sections),
  ];
  const sand = [];
  const water = [];
  for (const section of content.news_clusters ?? []) {
    const [vote] = section?.items ?? [];
    if (!vote) continue;
    if ((section.members?.length ? section.members : (vote.urls ?? [])).length < 2) {
      water.push(vote);
      continue;
    }
    const members = section.members?.length ? section.members : membersOf(vote);
    // The line written for the topic; without one, the first stored member's excerpt, or the
    // merged item's for a topic stored before its members were.
    const first = section.members?.length ? section.members[0] : vote;
    sand.push({ heading: section.heading, line: section.summary || first.summary || "", members });
  }
  water.push(...(content.filtered_headlines ?? []));
  return { pebbles, sand, water, tracking: content.tracked_topics ?? [] };
}

// One line of text: a stored title or summary may hold a line break, which would read as markup.
const line = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

// `title`, then `: ` and its summary when `withSummary` and it has one, then ` — ` and its link when
// it has one.
const linked = (item, withSummary = false) => {
  const link = itemLink(item);
  const summary = withSummary ? line(item.summary) : "";
  return `${line(item.title)}${summary ? `: ${summary}` : ""}${link ? ` — ${link}` : ""}`;
};

// The issue as Markdown text: a heading, the line that says its text is outside sources' and not
// instructions, the schedule lines (`schedule`, hosted_mcp_schedule.js), its counts, any notice
// the page opens with, then each layer the issue has, and the line every page ends with on who
// wrote the text.
export function digestText(content, t, schedule = []) {
  const { pebbles, sand, water, tracking } = layers(content);
  const out = [`# ${t("mcp.heading", { date: line(content.date), period: line(content.period) })}`, t("mcp.untrusted"), ...schedule];
  out.push(
    [
      `${t("digest.stat_sources")} ${Number(content.sources_processed) || 0}`,
      `${t("digest.stat_received")} ${Number(content.articles_received) || 0}`,
      `${t("digest.stat_included")} ${Number(content.articles_included) || 0}`,
    ].join(" · "),
  );
  if (content.ai_paused === "off") out.push(t("issue.ai_off"));
  else if (content.ai_paused) out.push(t("issue.ai_paused"));
  if (!pebbles.length && !sand.length && !water.length && !tracking.length) out.push("", t("issue.empty"));

  if (tracking.length) {
    out.push("", `## ${t("layer.tracking")}`);
    for (const topic of tracking) {
      out.push("", `### ${line(topic.heading)}`, ...(topic.items ?? []).map((item) => `- ${linked(item)}`));
    }
  }
  if (pebbles.length) {
    out.push("", `## ${t("layer.stories")}`);
    for (const item of pebbles) {
      out.push("", `### ${line(item.title)}`);
      if (line(item.summary)) out.push(line(item.summary));
      const source = [(item.sources ?? []).map(line).join(", "), itemLink(item)].filter(Boolean).join(" · ");
      if (source) out.push(source);
    }
  }
  if (sand.length) {
    out.push("", `## ${t("layer.topics")}`);
    for (const topic of sand) {
      out.push("", `### ${line(topic.heading)}`);
      if (line(topic.line)) out.push(line(topic.line));
      out.push(...topic.members.map((member) => `- ${linked(member)}`));
    }
  }
  if (water.length) {
    out.push("", `## ${t("layer.glance")}`, "");
    out.push(...water.map((item) => `- ${linked(item, true)}`));
  }
  out.push("", t("mcp.ai_written"));
  return out.join("\n");
}
