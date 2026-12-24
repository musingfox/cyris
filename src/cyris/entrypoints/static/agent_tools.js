// The AI tools a hosted reader connects to Cyris (ADR-0076, ADR-0084), and how each one's way to
// connect is drawn: the wizard's import dialog (onboarding_agent.js) and the settings page's AI
// tools category (settings.js) both draw from here, so the two say the same thing.
import { t } from "./i18n.js";

// The AI tools offered: what each one's button says, what the other screens call it, and how it connects.
// A "command" tool is connected by one line and disconnected by `removal`, which `removalHelp`
// introduces: `line(endpoint, token)`, or the one the server answers with the token when it has none;
// a "message" tool has no line, and is sent a message that asks it to connect itself, and offers
// `url(origin)` first for a tool that signs in by itself; an "oauth" tool takes no token: it signs in
// to Cyris itself (ADR-0084), so the page shows its `steps` in order. Its one link is
// either `page(url)`, which opens the tool's own add dialog with `url(origin)` filled in, so it
// copies nothing and the URL is
// offered after the steps for a dialog that did not fill it; or `link`, the tool's own site, which
// copies the URL as it opens and is left out by a tool with no site to open, the step at `urlStep`
// being where the reader pastes the URL. A tool added by a line in a terminal has neither: its
// `typed(url)` is that line, holding no token, which takes the URL's place and its Copy, the
// primary, in the step at `urlStep` that runs it. The import's ask screen opens `chat(message)`, a
// new chat with the message filled in, or else that site's home (`chatSite`), so a tool with none
// of them has no link there either.
export const TOOLS = [
  {
    label: t("onboarding.agent_tool_claude_web"),
    name: t("onboarding.agent_tool_claude"),
    connects: "oauth",
    // https://claude.com/docs/connectors/custom/add-unlisted (read 2026-12-11): the link opens the add
    // dialog with the name and URL filled in, and Claude reads the server's sign-in and marks it Detected.
    url: (origin) => `${origin}/mcp`,
    page: (url) => `https://claude.ai/customize/connectors?${new URLSearchParams(
      {modal: "add-custom-connector", connectorName: "Cyris", connectorUrl: url})}`,
    // A new chat with the message in its box, not sent: observed on claude.ai, documented only for
    // the desktop app's claude:// scheme (https://support.claude.com/en/articles/14729294, read
    // 2026-12-19). The message is copied as well, for a box that comes up empty.
    chat: (message) => `https://claude.ai/new?q=${encodeURIComponent(message)}`,
    steps: [
      t("onboarding.agent_tool_claude_continue"),
      t("onboarding.agent_tool_claude_connect"),
      t("onboarding.agent_tool_claude_allow"),
    ],
  },
  {
    label: t("onboarding.agent_tool_claude_code"),
    name: t("onboarding.agent_tool_claude_code"),
    connects: "command",
    // The name and the scope of the server's own line (`connectCommand` in hosted_mcp.js), which names no scope.
    removal: "claude mcp remove cyris",
    removalHelp: t("onboarding.agent_removal"),
  },
  {
    label: t("onboarding.agent_tool_chatgpt"),
    name: t("onboarding.agent_tool_chatgpt"),
    connects: "oauth",
    // https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt
    // No link opens its dialog: none is documented.
    url: (origin) => `${origin}/mcp`,
    link: "https://chatgpt.com/",
    steps: [
      t("onboarding.agent_tool_chatgpt_add"),
      t("onboarding.agent_tool_chatgpt_url"),
      t("onboarding.agent_tool_chatgpt_auth"),
      t("onboarding.agent_tool_chatgpt_allow"),
      t("onboarding.agent_tool_chatgpt_use"),
    ],
    urlStep: 1,
  },
  {
    label: t("onboarding.agent_tool_codex"),
    name: t("onboarding.agent_tool_codex"),
    connects: "oauth",
    // https://developers.openai.com/codex/mcp; run 2026-12-24 with Codex 0.180.0: the line finds the
    // server's OAuth, prints the sign-in URL and waits for its answer.
    url: (origin) => `${origin}/mcp`,
    typed: (url) => `codex mcp add cyris --url ${url}`,
    steps: [
      t("onboarding.agent_tool_codex_run"),
      t("onboarding.agent_tool_codex_allow"),
    ],
    urlStep: 0,
  },
  {
    label: t("onboarding.agent_tool_gemini_web"),
    name: t("onboarding.agent_tool_gemini"),
    connects: "oauth",
    // https://support.google.com/gemini/answer/17209137
    url: (origin) => `${origin}/mcp`,
    link: "https://gemini.google.com/",
    steps: [
      t("onboarding.agent_tool_gemini_web_add"),
      t("onboarding.agent_tool_gemini_web_url"),
      t("onboarding.agent_tool_gemini_web_allow"),
    ],
    urlStep: 1,
  },
  {
    label: t("onboarding.agent_tool_gemini_cli"),
    name: t("onboarding.agent_tool_gemini_cli"),
    connects: "command",
    // https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md
    // The scope is stated: its default is the project, and a server there is gone from every other folder.
    line: (endpoint, token) =>
      `gemini mcp add --transport http --scope user --header "Authorization: Bearer ${token}" cyris ${endpoint}`,
    removal: "gemini mcp remove cyris --scope user",
    removalHelp: t("onboarding.agent_removal_user"),
  },
  {
    label: t("onboarding.agent_tool_antigravity"),
    name: t("onboarding.agent_tool_antigravity"),
    connects: "oauth",
    // https://antigravity.google/docs/mcp/?tab=cli (read 2026-12-24), and run that day with
    // Antigravity CLI 1.6.3: the line only adds the server, which has no sign-in command; it signs in
    // from the server's row under /mcp in agy, then marked [Authed]. The rest of that sign-in is
    // agy's own and is not spelled out in the steps.
    url: (origin) => `${origin}/mcp`,
    typed: (url) => `agy mcp add cyris ${url}`,
    steps: [
      t("onboarding.agent_tool_antigravity_run"),
      t("onboarding.agent_tool_antigravity_open"),
      t("onboarding.agent_tool_antigravity_allow"),
    ],
    urlStep: 0,
  },
  {
    label: t("onboarding.agent_tool_grok_web"),
    name: t("onboarding.agent_tool_grok"),
    connects: "oauth",
    // https://docs.grok.com/grok/connectors
    url: (origin) => `${origin}/mcp`,
    link: "https://grok.com/connectors",
    steps: [
      t("onboarding.agent_tool_grok_web_add"),
      t("onboarding.agent_tool_grok_web_url"),
      t("onboarding.agent_tool_grok_web_allow"),
    ],
    urlStep: 1,
  },
  {
    label: t("onboarding.agent_tool_grok_bot"),
    name: t("onboarding.agent_tool_grok_bot"),
    connects: "oauth",
    // https://docs.grok.com/grok-bot/computer-and-apps
    // Its connector is added in its desktop app, so it has no site to open.
    url: (origin) => `${origin}/mcp`,
    steps: [
      t("onboarding.agent_tool_grok_bot_add"),
      t("onboarding.agent_tool_grok_bot_url"),
      t("onboarding.agent_tool_grok_bot_allow"),
    ],
    urlStep: 1,
  },
  {
    label: t("onboarding.agent_tool_grok_build"),
    name: t("onboarding.agent_tool_grok_build"),
    connects: "oauth",
    // https://docs.grok.com/build/cli/reference; run 2026-12-24 with Grok Build 1.0.116: add writes
    // the server alone, over any older cyris with its header, and login prints the sign-in URL and
    // waits for its answer.
    url: (origin) => `${origin}/mcp`,
    typed: (url) => `grok mcp add cyris ${url} && grok mcp login cyris`,
    steps: [
      t("onboarding.agent_tool_grok_build_run"),
      t("onboarding.agent_tool_grok_build_allow"),
    ],
    urlStep: 0,
  },
  {
    label: t("onboarding.agent_tool_other"),
    name: t("onboarding.agent_tool_other_name"),
    connects: "message",
    url: (origin) => `${origin}/mcp`,
  },
];

// Where the reader opens `tool` to ask it `message`: a new chat holding it, or the home of the site
// its connect link opens, where a new conversation starts, or null for a tool with no site to open.
export function chatSite(tool, message) {
  if (tool.chat) return tool.chat(message);
  const link = tool.page ? tool.page(tool.url(location.origin)) : tool.link;
  return link ? `${new URL(link).origin}/` : null;
}

// Whether a write of the key surely changed nothing: the server refused it in words, or the request
// never left as the session's (`expired`, or a page's own refusal). Any other failure may hide an
// answer lost on the way back, after the server made or revoked a key.
export const refusedOutright = (err, expired) => err === expired || Boolean(err.refusal) || err.data?.ok === false;

// One button per tool, in TOOLS' order, each telling `choose(tool, button)` it was pressed.
export function toolButtons(choose) {
  return TOOLS.map((each) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn secondary";
    button.textContent = each.label;
    button.addEventListener("click", () => choose(each, button));
    return button;
  });
}

// The drawing of one tool's way to connect, over the parts `part(name)` finds and the
// `[data-connects]` parts inside `root`. The returned `draw(tool, made)` fills them for `tool`;
// `made` is the key this page made, if any: its `endpoint`, its `key`, the line the server
// answered with it (`served`, Claude Code's) and whether it `replaced` one.
export function toolWay(root, part) {
  let stepsOf = null;

  function drawSignIn(tool) {
    const url = tool.url(location.origin);
    part("url").textContent = tool.typed ? tool.typed(url) : url;
    const site = part("site"), link = tool.page ? tool.page(url) : tool.link;
    site.hidden = !link;
    if (link) {
      site.textContent = tool.page ? t("onboarding.agent_open_prefilled", {tool: tool.name})
        : t("onboarding.agent_oauth_open", {tool: tool.name});
      site.href = link;
    }
    // Under the steps of a dialog that should have been filled in, the URL is a small fallback.
    part("url-copy").textContent = tool.page ? t("onboarding.agent_copy_url") : t("mcp_token.copy");
    part("url-copy").classList.toggle("sm", Boolean(tool.page));
    // A line is the one thing such a tool's reader copies.
    part("url-copy").classList.toggle("primary", Boolean(tool.typed));
    part("url-copy").classList.toggle("secondary", !tool.typed);
    // Redrawn by every answer, and a rebuilt Copy would lose the focus it holds.
    if (stepsOf === tool) return;
    stepsOf = tool;
    const steps = tool.steps.map((words) => {
      const step = document.createElement("li");
      step.textContent = words;
      return step;
    });
    if (tool.page) part("oauth-steps").after(part("url-box"));
    else steps[tool.urlStep].append(part("url-box"));
    part("oauth-steps").replaceChildren(...steps);
  }

  return function draw(tool, {endpoint = null, key = "", served = "", replaced = false} = {}) {
    const signsIn = tool.connects === "oauth";
    part("intro").hidden = !(endpoint || signsIn || tool.connects === "message");
    part("intro").textContent = signsIn ? t("onboarding.agent_oauth_intro", {tool: tool.name})
      : tool.connects === "message" ? t("onboarding.agent_other_intro")
      : t("onboarding.agent_key_intro", {tool: tool.name});
    root.querySelectorAll("[data-connects]").forEach((each) => { each.hidden = each.dataset.connects !== tool.connects; });
    part("remove-first").hidden = !replaced;
    part("connector-url").textContent = tool.connects === "message" ? tool.url(location.origin) : "";
    part("removal").textContent = tool.removal ?? "";
    part("removal-help").textContent = tool.removalHelp ?? "";
    part("command").textContent = endpoint && tool.connects === "command" ? tool.line?.(endpoint, key) ?? served : "";
    part("setup").textContent = endpoint && tool.connects === "message" ? t("mcp_token.setup_message", {endpoint, token: key}) : "";
    part("run").textContent = t("onboarding.agent_run", {tool: tool.name});
    if (signsIn) drawSignIn(tool);
  };
}
