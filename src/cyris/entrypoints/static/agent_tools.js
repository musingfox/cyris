// The AI tools a hosted reader connects to Cyris (ADR-0076, ADR-0084), and how each one's way to
// connect is drawn: the wizard's import dialog (onboarding_agent.js) and the settings page's AI
// tools category (settings.js) both draw from here, so the two say the same thing.
import { t } from "./i18n.js";

// The AI tools offered: what each one's button says, what the other screens call it, and how it connects.
// A "page" tool has a page of its own, at `page(endpoint)`, where the token is pasted, and `place`
// is where it lists what is connected, `next` and `add` its dialog's buttons and `form` that dialog's
// fields and what goes in each, null for the key; a "command" tool is connected by one line and
// disconnected by `removal`, which `removalHelp` introduces: `line(endpoint, token)`, or the one the
// server answers with the token when it has none; a "message" tool has no line, and is sent a
// message that asks it to connect itself, and offers `url(origin)` first for a tool that signs in by
// itself; an "oauth" tool takes no token and no line: it signs in to
// Cyris itself (ADR-0084), so the page shows `who` may use it, its `steps` in order, the one at
// `urlStep` being where the reader pastes `url(origin)`, and `link`, the tool's own site, which a tool
// with no site to open leaves out.
export const TOOLS = [
  {
    label: t("onboarding.agent_tool_claude_web"),
    name: t("onboarding.agent_tool_claude"),
    connects: "page",
    place: t("onboarding.agent_tool_claude_place"),
    // https://claude.com/docs/connectors/custom/add-unlisted
    next: t("onboarding.agent_tool_claude_next"),
    add: t("onboarding.agent_tool_claude_add"),
    form: [
      [t("onboarding.agent_tool_claude_sign_in"), t("onboarding.agent_tool_claude_key")],
      [t("onboarding.agent_tool_claude_key"), null],
      [t("onboarding.agent_tool_claude_send"), t("onboarding.agent_tool_claude_bearer")],
    ],
    page: (endpoint) => `https://claude.ai/customize/connectors?${new URLSearchParams(
      {modal: "add-custom-connector", connectorName: "Cyris", connectorUrl: endpoint})}`,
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
    who: t("onboarding.agent_tool_chatgpt_who"),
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
    label: t("onboarding.agent_tool_gemini_web"),
    name: t("onboarding.agent_tool_gemini"),
    connects: "oauth",
    // https://support.google.com/gemini/answer/17209137
    who: t("onboarding.agent_tool_gemini_web_who"),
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
    label: t("onboarding.agent_tool_grok_web"),
    name: t("onboarding.agent_tool_grok"),
    connects: "oauth",
    // https://docs.grok.com/grok/connectors
    who: t("onboarding.agent_tool_grok_web_who"),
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
    who: t("onboarding.agent_tool_grok_bot_who"),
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
    connects: "command",
    // https://docs.grok.com/build/cli/reference
    line: (endpoint, token) =>
      `grok mcp add --transport http cyris ${endpoint} --header "Authorization: Bearer ${token}"`,
    removal: "grok mcp remove cyris",
    removalHelp: t("onboarding.agent_removal_user"),
  },
  {
    label: t("onboarding.agent_tool_other"),
    name: t("onboarding.agent_tool_other_name"),
    connects: "message",
    url: (origin) => `${origin}/mcp`,
  },
];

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

function formRow([label, value]) {
  const row = document.createElement("div");
  row.className = value ? "" : "key";
  const [term, entry] = ["dt", "dd"].map((tag) => document.createElement(tag));
  term.textContent = label;
  entry.textContent = value ?? t("onboarding.agent_key_paste");
  row.append(term, entry);
  return row;
}

// The drawing of one tool's way to connect, over the parts `part(name)` finds and the
// `[data-connects]` parts inside `root`. The returned `draw(tool, made)` fills them for `tool`;
// `made` is the key this page made, if any: its `endpoint`, its `key`, the line the server
// answered with it (`served`, Claude Code's) and whether it `replaced` one.
export function toolWay(root, part) {
  let stepsOf = null;

  function drawSignIn(tool) {
    part("who").textContent = tool.who;
    part("url").textContent = tool.url(location.origin);
    const site = part("site");
    site.hidden = !tool.link;
    if (tool.link) {
      site.textContent = t("onboarding.agent_oauth_open", {tool: tool.name});
      site.href = tool.link;
    }
    // Redrawn by every answer, and a rebuilt Copy would lose the focus it holds.
    if (stepsOf === tool) return;
    stepsOf = tool;
    const steps = tool.steps.map((words) => {
      const step = document.createElement("li");
      step.textContent = words;
      return step;
    });
    steps[tool.urlStep].append(part("url-box"));
    part("oauth-steps").replaceChildren(...steps);
  }

  return function draw(tool, {endpoint = null, key = "", served = "", replaced = false} = {}) {
    const signsIn = tool.connects === "oauth";
    part("intro").hidden = !(endpoint || signsIn || tool.connects === "message");
    part("intro").textContent = signsIn ? t("onboarding.agent_oauth_intro", {tool: tool.name})
      : tool.connects === "message" ? t("onboarding.agent_other_intro")
      : t("onboarding.agent_key_intro", {tool: tool.name});
    root.querySelectorAll("[data-connects]").forEach((each) => { each.hidden = each.dataset.connects !== tool.connects; });
    part("again").textContent = t("onboarding.agent_again", {tool: tool.name, place: tool.place ?? ""});
    part("again").hidden = part("remove-first").hidden = !replaced;
    part("connector-url").textContent = tool.connects === "message" ? tool.url(location.origin) : "";
    part("removal").textContent = tool.removal ?? "";
    part("removal-help").textContent = tool.removalHelp ?? "";
    part("command").textContent = endpoint && tool.connects === "command" ? tool.line?.(endpoint, key) ?? served : "";
    part("setup").textContent = endpoint && tool.connects === "message" ? t("mcp_token.setup_message", {endpoint, token: key}) : "";
    part("open").textContent = t("onboarding.agent_open", {tool: tool.name});
    part("continue").textContent = t("onboarding.agent_continue", {tool: tool.name, button: tool.next ?? ""});
    part("fill").textContent = t("onboarding.agent_fill", {button: tool.add ?? ""});
    part("form").replaceChildren(...(tool.form ?? []).map(formRow));
    part("run").textContent = t("onboarding.agent_run", {tool: tool.name});
    if (endpoint && tool.page) part("open").href = tool.page(endpoint);
    if (signsIn) drawSignIn(tool);
  };
}
