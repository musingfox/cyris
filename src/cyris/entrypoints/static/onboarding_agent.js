// The hosted wizard's import of sources from the reader's own AI tool (ADR-0076), in one dialog:
// choose the tool, connect it with an MCP token, send it a message, and confirm what it added. The hash
// names the dialog (#sources/agent, #first-issue/agent), so a reload reopens it over the step it
// was opened from. Only the hosted page has the dialog; on any other this module does nothing.
import { t } from "./i18n.js";
import { saveLanes, sourceRow } from "./onboarding_lanes.js";

const $ = (id) => document.getElementById(id);

// grade A: the wizard's other wait, for a run, reads as often.
const POLL_MS = 5000;
// grade A: two polls' worth; a read that hangs must not stop the ones after it.
const READ_TIMEOUT_MS = 10000;
// grade A: the destructive confirm's time (ui-language.md §4).
const ARMED_MS = 3000;
// The names of the sources held when the import began, kept for this tab so a reload still tells
// what the tool added from them.
const BASELINE_KEY = "cyris-onboarding-agent-baseline";
const VIEWS = ["choose", "connect", "ask", "confirm"];
// The AI tools the dialog offers: what each one's button says, what the other screens call it, and how it connects.
// A "page" tool has a page of its own, at `page(endpoint)`, where the token is pasted, and `place`
// is where it lists what is connected, `next` and `add` its dialog's buttons and `form` that dialog's
// fields and what goes in each, null for the key; a "command" tool is connected by one line and
// disconnected by `removal`, which `removalHelp` introduces: `line(endpoint, token)`, or the one the
// server answers with the token when it has none; a "message" tool has no line, and is sent a
// message that asks it to connect itself, and offers `url(origin)` first for a tool that signs in by
// itself; an "oauth" tool takes no token and no line: it signs in to
// Cyris itself (ADR-0084), so the dialog shows `who` may use it, its `steps` in order, the one at
// `urlStep` being where the reader pastes `url(origin)`, and `link`, the tool's own site, which a tool
// with no site to open leaves out.
const TOOLS = [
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

const hashEntry = () => /^#(sources|first-issue)(?:\/later)?\/agent$/.exec(location.hash)?.[1] ?? null;

// The hosted Worker sends a read with no session to the sign-in page: followed, it would be read
// as an answer.
export async function read(url, expired) {
  const res = await fetch(url, {redirect: "manual", signal: AbortSignal.timeout(READ_TIMEOUT_MS)});
  if (res.type === "opaqueredirect" || res.status === 401) throw expired;
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || t("onboarding.answered", {status: String(res.status)}));
  return data;
}

export const readSources = async (expired) => (await read("/api/sources", expired)).sources;

function storedBaseline() {
  const visit = performance.getEntriesByType("navigation")[0]?.type;
  try {
    // A visit from another page starts anew: the reader may have added sources by hand there.
    if (visit !== "reload" && !hashEntry()) sessionStorage.removeItem(BASELINE_KEY);
    const names = JSON.parse(sessionStorage.getItem(BASELINE_KEY));
    return Array.isArray(names) ? new Set(names) : null;
  } catch {
    return null;
  }
}

// `post(url, body, method)` is the wizard's write and `expired` the error it throws for a lapsed
// session; `held()` is the names the page last knew the table to hold, or null; `onSources(listed)` is told each list read, and `onShut({entry, opener, confirmed})`
// that the dialog closed.
export function agentImport({post, expired, held, onSources, onShut}) {
  const dialog = $("o-agent");
  if (!dialog) return null;
  const views = new Map(VIEWS.map((name) => [name, dialog.querySelector(`[data-view="${name}"]`)]));
  const list = $("o-agent-list");
  const unread = t("onboarding.agent_sources_unread");
  let entry = null;
  let opener = null;
  let view = VIEWS[0];
  // Counts openings and closings: an answer to a request of an earlier one is dropped, so no token
  // reaches the page after the dialog closed.
  let opened = 0;
  // Counts what makes a list read already out stale; `reading` is the count of the one out.
  let listAge = 0;
  let reading = null;
  let saving = false;
  let timer = null;
  let tool = null;
  let stepsOf = null;
  // What the server last said of the reader's token, null for none, or undefined while unread; and
  // the endpoint of the one this dialog made, once it has.
  let token;
  let endpoint = null;
  // The read of it that is out, and the opening whose token is being made.
  let tokenRead = null;
  let issuing = null;
  // Whether a token was asked for and never reached the page: it may be held, yet no tool has it.
  let lost = false;
  // The line the server answered, which is Claude Code's: a tool with a `line` builds its own.
  let served = "";
  const signsIn = () => tool?.connects === "oauth";
  // A "message" tool may sign in by URL, so like an "oauth" one it goes on in every key state.
  const mayGoOn = () => signsIn() || tool?.connects === "message";
  const connected = () => Boolean(endpoint || token?.manages_sources || mayGoOn());
  let baseline = storedBaseline();
  // The imported sources' rows by name, and the names that have already opened the confirm view.
  const rows = new Map();
  const seen = new Set();
  const armed = new Map();

  function keepBaseline(names) {
    baseline = names;
    try {
      if (names) sessionStorage.setItem(BASELINE_KEY, JSON.stringify([...names]));
      else sessionStorage.removeItem(BASELINE_KEY);
    } catch {}
  }

  function say(kind, text) {
    const el = $("o-agent-result");
    el.className = kind === "err" ? "notice err" : "notice";
    el.toggleAttribute("aria-busy", false);
    if (kind === "busy") el.setAttribute("aria-busy", "true");
    el.textContent = text;
    el.hidden = !text;
  }
  const hush = () => say("ok", "");

  function disarm(button) {
    const was = armed.get(button);
    if (!was) return;
    clearTimeout(was.timer);
    armed.delete(button);
    button.classList.remove("armed");
    button.textContent = was.words;
    was.reverted?.();
  }

  // The destructive confirm: true on the press that acts.
  function confirmed(button, words, reverted) {
    if (armed.has(button)) {
      disarm(button);
      return true;
    }
    armed.set(button, {words: button.textContent, reverted, timer: setTimeout(() => disarm(button), ARMED_MS)});
    button.classList.add("armed");
    button.textContent = words;
    return false;
  }

  // With no list to tell an import from, a tool's sources would pass for the reader's own.
  const drawNext = () => {
    $("o-agent-next").hidden = view !== "connect" || !(endpoint || mayGoOn());
    $("o-agent-next").disabled = $("o-agent-go-on").disabled = !(connected() && baseline);
  };

  function drawPrompt() {
    const which = rows.size ? "first-issue" : entry;
    dialog.querySelectorAll("[data-entry]").forEach((prompt) => { prompt.hidden = prompt.dataset.entry !== which; });
  }

  function drawCount() {
    const text = view === "confirm" ? t("onboarding.agent_imported", {count: rows.size}) : "";
    if ($("o-agent-count").textContent !== text) $("o-agent-count").textContent = text;
    $("o-agent-see").hidden = view === "confirm" || !rows.size;
    $("o-agent-see").textContent = t("onboarding.agent_see_imported", {count: rows.size});
  }

  const title = () => ({
    choose: t("onboarding.agent_title"),
    connect: t("onboarding.agent_connect", {tool: tool?.name ?? ""}),
    ask: t("onboarding.agent_ask", {tool: tool?.name ?? ""}),
    confirm: t("onboarding.agent_confirm_heading"),
  })[view];
  const focusView = () => $("o-agent-title").focus();

  function turn(name, focus = true) {
    view = name;
    for (const [each, section] of views) section.hidden = each !== name;
    $("o-agent-title").textContent = title();
    $("o-agent-back").hidden = !["connect", "ask"].includes(name);
    $("o-agent-more").hidden = $("o-agent-confirm").hidden = name !== "confirm";
    drawNext();
    drawPrompt();
    drawCount();
    hush();
    dialog.scrollTop = 0;
    if (focus) focusView();
  }

  function clearToken() {
    $("o-agent-token").textContent = "";
    $("o-agent-command").textContent = "";
    $("o-agent-setup").textContent = "";
    served = "";
    endpoint = null;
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

  function drawConnect() {
    $("o-agent-issued").hidden = !(endpoint || signsIn());
    $("o-agent-ask").hidden = Boolean(endpoint) || signsIn();
    const [goOn, again] = [$("o-agent-go-on"), $("o-agent-replace")];
    $("o-agent-held").hidden = !token;
    goOn.hidden = !token?.manages_sources;
    again.hidden = !token;
    if (lost !== (again.nextElementSibling === goOn)) {
      if (lost) goOn.before(again);
      else again.before(goOn);
    }
    goOn.classList.toggle("primary", !lost);
    goOn.classList.toggle("secondary", lost);
    drawNext();
    if (!tool) return;
    $("o-agent-held").textContent = lost ? t("onboarding.agent_key_lost")
      : token && !token.manages_sources ? t("onboarding.agent_read_only") : t("onboarding.agent_held", {tool: tool.name});
    $("o-agent-intro").hidden = !(endpoint || signsIn() || tool.connects === "message");
    $("o-agent-intro").textContent = signsIn() ? t("onboarding.agent_oauth_intro", {tool: tool.name})
      : tool.connects === "message" ? t("onboarding.agent_other_intro")
      : t("onboarding.agent_key_intro", {tool: tool.name});
    dialog.querySelectorAll("[data-connects]").forEach((part) => { part.hidden = part.dataset.connects !== tool.connects; });
    $("o-agent-again").textContent = t("onboarding.agent_again", {tool: tool.name, place: tool.place ?? ""});
    $("o-agent-connector-url").textContent = tool.connects === "message" ? tool.url(location.origin) : "";
    $("o-agent-removal").textContent = tool.removal ?? "";
    $("o-agent-removal-help").textContent = tool.removalHelp ?? "";
    const key = $("o-agent-token").textContent;
    $("o-agent-command").textContent = endpoint && tool.connects === "command" ? tool.line?.(endpoint, key) ?? served : "";
    $("o-agent-setup").textContent = endpoint && tool.connects === "message" ? t("mcp_token.setup_message", {endpoint, token: key}) : "";
    $("o-agent-open").textContent = t("onboarding.agent_open", {tool: tool.name});
    $("o-agent-continue").textContent = t("onboarding.agent_continue", {tool: tool.name, button: tool.next ?? ""});
    $("o-agent-fill").textContent = t("onboarding.agent_fill", {button: tool.add ?? ""});
    $("o-agent-form").replaceChildren(...(tool.form ?? []).map(formRow));
    $("o-agent-run").textContent = t("onboarding.agent_run", {tool: tool.name});
    if (endpoint && tool.page) $("o-agent-open").href = tool.page(endpoint);
    if (signsIn()) drawSignIn();
  }

  function drawSignIn() {
    $("o-agent-who").textContent = tool.who;
    $("o-agent-url").textContent = tool.url(location.origin);
    const site = $("o-agent-site");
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
    steps[tool.urlStep].append($("o-agent-url-box"));
    $("o-agent-oauth-steps").replaceChildren(...steps);
  }

  async function loadToken() {
    const mine = opened;
    token = undefined;
    $("o-agent-retry").hidden = true;
    drawConnect();
    try {
      const answer = await read("/api/account/mcp", expired);
      if (mine !== opened) return;
      token = answer.token ?? null;
      drawConnect();
    } catch (err) {
      if (mine !== opened) return;
      $("o-agent-retry").hidden = false;
      if (view === "connect" && (err === expired || !signsIn())) say("err", err === expired ? err.message : t("onboarding.agent_key_load_failed", {error: String(err)}));
    }
  }

  // The reader's press on a tool is what makes the token, when there is none yet.
  async function connect() {
    if (signsIn()) return;
    const mine = opened;
    const chosen = tool;
    if (token === undefined) {
      say("busy", t("onboarding.agent_key_loading"));
      await tokenRead;
      // The reader may have gone back and chosen another tool while the read was out.
      if (mine !== opened || token === undefined || tool !== chosen) return;
      hush();
    }
    if (view === "connect" && token === null && !endpoint) await issue(false);
  }

  function choose(chosen) {
    tool = chosen;
    drawConnect();
    turn("connect");
    if (token === undefined && !$("o-agent-retry").hidden) tokenRead = loadToken();
    connect();
  }

  async function issue(replace) {
    const mine = opened;
    if (issuing === mine) return;
    issuing = mine;
    const before = lost;
    lost = true;
    $("o-agent-replace").disabled = true;
    say("busy", t("onboarding.agent_key_creating"));
    try {
      const made = await post("/api/account/mcp", {replace});
      if (mine !== opened) return;
      $("o-agent-token").textContent = made.token;
      served = made.command;
      $("o-agent-again").hidden = $("o-agent-remove-first").hidden = !made.replaced;
      lost = false;
      endpoint = made.endpoint;
      drawConnect();
      hush();
      if (view === "connect" && !focusElsewhere()) focusView();
    } catch (err) {
      // Refused, so none was made.
      if (err === expired || err.data?.ok === false) lost = before;
      if (mine !== opened) return;
      drawConnect();
      // Another tab may have made one since this page asked; the Worker's words say to reload.
      const taken = err.data?.reason === "mcp_held";
      const inactive = err.data?.reason === "mcp_inactive";
      if (taken) await loadToken();
      else if (!replace) {
        token = undefined;
        $("o-agent-retry").hidden = false;
      }
      if (mine === opened) say("err", taken ? t("onboarding.agent_key_taken")
        : inactive ? t("onboarding.agent_key_inactive") : err.message);
    } finally {
      if (issuing === mine) issuing = null;
      $("o-agent-replace").disabled = false;
    }
  }

  // A button disabled while it has focus loses it to the page.
  const focusElsewhere = () => ![document.body, dialog].includes(document.activeElement);

  function dropRow(name) {
    const {row, button, hadFocus} = rows.get(name);
    const focused = row.contains(document.activeElement) || (hadFocus && !focusElsewhere());
    const next = (row.nextElementSibling ?? row.previousElementSibling)?.querySelector(".danger");
    disarm(button);
    row.remove();
    rows.delete(name);
    seen.delete(name);
    if (focused) (next ?? $("o-agent-title")).focus();
  }

  function addRow(source) {
    const {name} = source;
    const made = sourceRow(source);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn danger sm";
    button.textContent = t("onboarding.agent_remove");
    button.setAttribute("aria-describedby", made.title.id);
    button.addEventListener("click", () => {
      // A path's dot segment is resolved away, so the request would name another route.
      if ([".", ".."].includes(name)) say("err", t("onboarding.agent_remove_in_settings"));
      else if (confirmed(button, t("onboarding.agent_remove_confirm"))) remove(name);
    });
    made.row.append(button);
    list.append(made.row);
    rows.set(name, {...made, button, hadFocus: false});
  }

  function drawImported(found) {
    const names = new Set(found.map((source) => source.name));
    for (const name of [...rows.keys()]) if (!names.has(name)) dropRow(name);
    for (const source of found) rows.get(source.name)?.held(source.lane);
    const fresh = found.filter((source) => !seen.has(source.name));
    for (const source of fresh) {
      addRow(source);
      seen.add(source.name);
    }
    if (fresh.length && view !== "confirm") turn("confirm");
    else if (!rows.size && view === "confirm") turn(again());
    drawCount();
  }

  // Where the reader asks again: the choice of a tool, on a page reloaded since.
  const again = () => (tool ? "ask" : "choose");

  async function remove(name) {
    const mine = opened;
    const held = rows.get(name);
    held.hadFocus = document.activeElement === held.button;
    held.button.disabled = true;
    hush();
    try {
      await post(`/api/sources/${encodeURIComponent(name)}`, null, "DELETE");
    } catch (err) {
      held.button.disabled = false;
      if (mine !== opened) return;
      if (held.hadFocus && !focusElsewhere()) held.button.focus();
      say("err", err.message);
      return;
    }
    if (mine !== opened) return;
    listAge += 1;
    if (rows.has(name)) dropRow(name);
    if (!rows.size && view === "confirm") turn(again());
    drawCount();
    poll();
  }

  // One being removed is not written back. The list stands still meanwhile: no read changes it.
  async function confirm() {
    const mine = opened;
    const button = $("o-agent-confirm");
    const kept = [...rows.values()].filter((each) => !each.button.disabled);
    const lock = (on) => [button, ...kept.map((each) => each.button)].forEach((each) => { each.disabled = on; });
    saving = true;
    listAge += 1;
    lock(true);
    say("busy", t("onboarding.saving"));
    try {
      await saveLanes(kept, {post, expired, dropped: (name) => { if (rows.has(name)) dropRow(name); }});
      if (mine === opened) shut(true);
    } catch (err) {
      if (mine === opened) say("err", err.message);
    } finally {
      saving = false;
      lock(false);
      drawCount();
    }
  }

  async function poll() {
    if (!dialog.open || document.hidden || saving || reading === listAge) return;
    const mine = listAge;
    reading = mine;
    let listed;
    try {
      listed = await readSources(expired);
    } catch (err) {
      // Any other failed read is tried again in POLL_MS.
      if (mine !== listAge) return;
      if (err === expired) say("err", err.message);
      else if (!baseline && (connected() || $("o-agent-result").hidden)) say("err", unread);
      return;
    } finally {
      if (reading === mine) reading = null;
    }
    if (mine !== listAge || !Array.isArray(listed)) return;
    if ([expired.message, unread].includes($("o-agent-result").textContent)) hush();
    if (!baseline) {
      keepBaseline(new Set(listed.map((source) => source.name)));
      drawNext();
    }
    onSources(listed);
    // The tool adds feeds alone: a newsletter's source comes of mail.
    drawImported(listed.filter((source) => source.type === "rss" && !baseline.has(source.name)));
  }

  function open() {
    opened += 1;
    listAge += 1;
    entry = hashEntry();
    opener = document.activeElement;
    for (const name of [...rows.keys()]) dropRow(name);
    const known = held();
    if (!baseline && known) keepBaseline(new Set(known));
    tool = null;
    dialog.showModal();
    turn("choose", false);
    $("o-agent-close").focus();
    tokenRead = loadToken();
    poll();
    timer = setInterval(poll, POLL_MS);
  }

  function shut(done = false) {
    if (!entry) return;
    const from = entry;
    entry = null;
    opened += 1;
    listAge += 1;
    clearInterval(timer);
    for (const button of [...armed.keys()]) disarm(button);
    clearToken();
    if (done) keepBaseline(null);
    if (dialog.open) dialog.close();
    if (hashEntry()) history.replaceState(null, "", location.hash.replace(/\/agent$/, ""));
    onShut({entry: from, opener, confirmed: done});
  }

  async function copy(id) {
    try {
      await navigator.clipboard.writeText($(id).textContent);
      say("ok", t("mcp_token.copied"));
      return true;
    } catch {
      say("err", t("mcp_token.copy_failed"));
      return false;
    }
  }

  dialog.addEventListener("close", () => { if (!dialog.open) shut(); });
  $("o-agent-close").addEventListener("click", () => shut());
  $("o-agent-back").addEventListener("click", () => turn(VIEWS[VIEWS.indexOf(view) - 1]));
  for (const id of ["o-agent-next", "o-agent-go-on"]) $(id).addEventListener("click", () => turn("ask"));
  $("o-agent-see").addEventListener("click", () => turn("confirm"));
  $("o-agent-more").addEventListener("click", () => turn(again()));
  $("o-agent-confirm").addEventListener("click", confirm);
  $("o-agent-retry").addEventListener("click", () => {
    tokenRead = loadToken();
    connect();
  });
  $("o-agent-replace").addEventListener("click", () => {
    const button = $("o-agent-replace");
    if (confirmed(button, t("onboarding.agent_reconnect_confirm"), hush)) issue(true);
    else say("err", t("onboarding.agent_reconnect_warning"));
  });
  $("o-agent-tools").replaceChildren(...TOOLS.map((each) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn secondary";
    button.textContent = each.label;
    button.addEventListener("click", () => choose(each));
    return button;
  }));
  // The link opens its page in a new tab by itself, so the copy never costs the press that opens it.
  $("o-agent-open").addEventListener("click", async () => {
    $("o-agent-trouble").open = !await copy("o-agent-token");
  });
  dialog.querySelectorAll("[data-copy]").forEach((button) =>
    button.addEventListener("click", () => copy(
      button.dataset.copy || dialog.querySelector("[data-entry]:not([hidden])").id)));
  document.addEventListener("visibilitychange", poll);
  addEventListener("focus", poll);
  // Restored whole by the browser's Back, the page missed what was added meanwhile.
  addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    if (!dialog.open) keepBaseline(null);
    location.reload();
  });

  return {
    // Opens or closes the dialog as the hash says.
    sync() {
      const {hash} = location;
      const wanted = hashEntry();
      if (dialog.open && wanted !== entry) {
        shut();
        if (wanted) history.replaceState(null, "", hash);
      }
      if (wanted && !dialog.open) open();
    },
    // A source the reader added by hand is no import.
    addedByHand(name) {
      if (baseline) keepBaseline(baseline.add(name));
    },
  };
}
