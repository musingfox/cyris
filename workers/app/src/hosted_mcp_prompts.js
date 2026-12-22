// The prompts of the MCP endpoint (hosted_mcp.js): requests a reader picks in their AI tool, which the
// tool fills in and sends as the reader's own message, such as a connector's "try it" suggestions.
// They are the reader's voice, not instructions to the agent, so each is worded as a plain request
// and stands alone as one user message. whats_new and read_about read the digest, which every token
// may; find_sources is for a token that manages sources, the same token that lists the source tools
// (hosted_mcp_sources.js), so a read-only token's list, and its words, name nothing it cannot do.
// Every word is a catalog key, drawn in the tenant's language (ADR-0102). No workerd-only imports:
// vitest runs this under Node.
// https://modelcontextprotocol.io/specification/2025-11-25/server/prompts
// https://modelcontextprotocol.io/specification/2026-07-28/server/prompts

export const WHATS_NEW = "whats_new";
export const READ_ABOUT = "read_about";
export const FIND_SOURCES = "find_sources";

// The most characters of read_about's topic, the most search_articles takes of a query.
// grade A: a subject is a few words; far over any, far under the body cap (ADR-0086).
export const MAX_TOPIC = 200;

// The most characters of a bad name or argument an error repeats back.
// grade A: far over any prompt or argument name, far under the body cap.
const MAX_ECHO = 64;

// The prompts `manages` lets the token use, worded in `t`'s language.
export function promptList(t, manages) {
  const prompts = [
    { name: WHATS_NEW, title: t("mcp.prompt_whats_new_title"), description: t("mcp.prompt_whats_new_description") },
    {
      name: READ_ABOUT,
      title: t("mcp.prompt_read_about_title"),
      description: t("mcp.prompt_read_about_description"),
      arguments: [{ name: "topic", description: t("mcp.prompt_read_about_topic"), required: true }],
    },
  ];
  if (manages) prompts.push({ name: FIND_SOURCES, title: t("mcp.prompt_find_sources_title"), description: t("mcp.prompt_find_sources_description") });
  return prompts;
}

const known = (name, manages) => name === WHATS_NEW || name === READ_ABOUT || (name === FIND_SOURCES && manages);

// A prompt's request as `{result}`, the one user message the reader's tool sends, or `{error}`, the
// words of the invalid-params error: a name the token has no prompt of (a hidden one is as unknown as
// a name never made), an argument the prompt does not take, or a topic missing or not usable.
export function getPrompt(name, args, { t, manages }) {
  if (!known(name, manages)) return { error: `Unknown prompt: ${String(name).slice(0, MAX_ECHO)}` };
  if (args === null || typeof args !== "object" || Array.isArray(args)) return { error: "arguments is an object" };
  const taken = name === READ_ABOUT ? ["topic"] : [];
  const extra = Object.keys(args).find((key) => !taken.includes(key));
  if (extra !== undefined) return { error: `${name} does not take ${extra.slice(0, MAX_ECHO)}` };
  const user = (description, text) => ({ result: { description, messages: [{ role: "user", content: { type: "text", text } }] } });
  if (name === WHATS_NEW) return user(t("mcp.prompt_whats_new_description"), t("mcp.prompt_whats_new_text"));
  if (name === FIND_SOURCES) return user(t("mcp.prompt_find_sources_description"), t("mcp.prompt_find_sources_text"));
  const topic = typeof args.topic === "string" ? args.topic.trim() : "";
  if (topic === "" || topic.length > MAX_TOPIC || !topic.isWellFormed()) {
    return { error: `topic is required: the subject to look for, 1 to ${MAX_TOPIC} characters` };
  }
  return user(t("mcp.prompt_read_about_description"), t("mcp.prompt_read_about_text", { topic }));
}
