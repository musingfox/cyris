// The hosted wizard's import of sources from the reader's own AI tool (ADR-0076), in one dialog:
// connect the tool with an MCP token, send it a prompt, wait, and confirm what it added. The hash
// names the dialog (#sources/agent, #first-issue/agent), so a reload reopens it over the step it
// was opened from. Only the hosted page has the dialog; on any other this module does nothing.
import { t } from "./i18n.js";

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
const CONNECTOR_PAGE = "https://claude.ai/customize/connectors";
const VIEWS = ["connect", "prompt", "wait", "confirm"];

const hashEntry = () => /^#(sources|first-issue)\/agent$/.exec(location.hash)?.[1] ?? null;

// The hosted Worker sends a read with no session to the sign-in page: followed, it would be read
// as an answer.
async function read(url, expired) {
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
  let timer = null;
  // Whether the reader holds a token that manages sources.
  let connected = false;
  let baseline = storedBaseline();
  // The imported sources' rows by name, and the names that have already opened the confirm view.
  const rows = new Map();
  const seen = new Set();
  let rowsMade = 0;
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
  const drawNext = () => { $("o-agent-next").disabled = view === "connect" && !(connected && baseline); };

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

  const focusView = () => views.get(view).querySelector("h3").focus();

  function turn(name, focus = true) {
    view = name;
    for (const [each, section] of views) section.hidden = each !== name;
    $("o-agent-back").hidden = !["prompt", "wait"].includes(name);
    $("o-agent-next").hidden = !["connect", "prompt"].includes(name);
    $("o-agent-more").hidden = $("o-agent-confirm").hidden = name !== "confirm";
    drawNext();
    drawPrompt();
    drawCount();
    hush();
    dialog.scrollTop = 0;
    if (focus) focusView();
  }

  function pickTool(tool) {
    dialog.querySelectorAll("[data-tool]").forEach((button) =>
      button.setAttribute("aria-pressed", String(button.dataset.tool === tool)));
    dialog.querySelectorAll("[data-for]").forEach((steps) => { steps.hidden = steps.dataset.for !== tool; });
  }

  function clearToken() {
    $("o-agent-token").textContent = "";
    $("o-agent-command").textContent = "";
    $("o-agent-issued").hidden = true;
    $("o-agent-ask").hidden = false;
  }

  function madeOn(stamp, timeZone) {
    try {
      return new Intl.DateTimeFormat(document.documentElement.lang,
        {dateStyle: "medium", timeZone: timeZone || undefined}).format(new Date(stamp));
    } catch {
      return String(stamp).slice(0, 10);
    }
  }

  function drawToken(token, timeZone) {
    connected = Boolean(token?.manages_sources);
    const date = token && madeOn(token.created_at, timeZone);
    $("o-agent-state").textContent = !token ? t("mcp_token.none")
      : connected ? t("mcp_token.held", {date}) : t("mcp_token.held_read_only", {date});
    $("o-agent-held").hidden = !connected;
    $("o-agent-create").hidden = Boolean(token);
    $("o-agent-replace").hidden = !token;
    drawNext();
  }

  async function loadToken() {
    const mine = opened;
    connected = false;
    $("o-agent-state").textContent = t("mcp_token.loading");
    for (const id of ["o-agent-held", "o-agent-create", "o-agent-replace", "o-agent-retry"]) $(id).hidden = true;
    drawNext();
    try {
      const answer = await read("/api/account/mcp", expired);
      if (mine === opened) drawToken(answer.token, answer.time_zone);
    } catch (err) {
      if (mine !== opened) return;
      $("o-agent-state").textContent = "";
      $("o-agent-retry").hidden = false;
      if (view === "connect") say("err", err === expired ? err.message : t("mcp_token.load_failed", {error: String(err)}));
    }
  }

  async function issue(button, replace) {
    const mine = opened;
    button.disabled = true;
    say("busy", t("mcp_token.creating"));
    try {
      const made = await post("/api/account/mcp", {replace});
      if (mine !== opened) return;
      $("o-agent-token").textContent = made.token;
      $("o-agent-command").textContent = made.command;
      $("o-agent-open").href = `${CONNECTOR_PAGE}?${new URLSearchParams(
        {modal: "add-custom-connector", connectorName: "Cyris", connectorUrl: made.endpoint})}`;
      $("o-agent-readd").hidden = !made.replaced;
      $("o-agent-ask").hidden = true;
      $("o-agent-issued").hidden = false;
      connected = true;
      drawNext();
      if (view !== "connect") return;
      say("ok", made.note);
      $("o-agent-issued").focus();
    } catch (err) {
      if (mine !== opened) return;
      // Another tab may have made one since this page asked; the Worker's words say to reload.
      const taken = err.data?.reason === "mcp_held";
      if (taken) await loadToken();
      if (mine === opened) say("err", taken ? t("onboarding.agent_token_taken") : err.message);
    } finally {
      button.disabled = false;
    }
  }

  // A button disabled while it has focus loses it to the page.
  const focusElsewhere = () => ![document.body, dialog].includes(document.activeElement);

  function dropRow(name) {
    const {row, button, hadFocus} = rows.get(name);
    const focused = row.contains(document.activeElement) || (hadFocus && !focusElsewhere());
    const next = (row.nextElementSibling ?? row.previousElementSibling)?.querySelector("button");
    disarm(button);
    row.remove();
    rows.delete(name);
    seen.delete(name);
    if (focused) (next ?? views.get("confirm").querySelector("h3")).focus();
  }

  function addRow({name, url}) {
    const row = document.createElement("li");
    row.className = "list-row";
    const title = document.createElement("span");
    title.className = "name";
    title.id = `o-agent-source-${rowsMade += 1}`;
    title.lang = "";
    title.textContent = name;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn danger sm";
    button.textContent = t("onboarding.agent_remove");
    button.setAttribute("aria-describedby", title.id);
    button.addEventListener("click", () => {
      // A path's dot segment is resolved away, so the request would name another route.
      if ([".", ".."].includes(name)) say("err", t("onboarding.agent_remove_in_settings"));
      else if (confirmed(button, t("onboarding.agent_remove_confirm"))) remove(name);
    });
    row.append(title, button);
    if (url) title.title = url;
    list.append(row);
    rows.set(name, {row, button, hadFocus: false});
  }

  function drawImported(found) {
    const names = new Set(found.map((source) => source.name));
    for (const name of [...rows.keys()]) if (!names.has(name)) dropRow(name);
    const fresh = found.filter((source) => !seen.has(source.name));
    for (const source of fresh) {
      addRow(source);
      seen.add(source.name);
    }
    if (fresh.length && view !== "confirm") turn("confirm");
    else if (!rows.size && view === "confirm") turn("wait");
    drawCount();
  }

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
    if (!rows.size && view === "confirm") turn("wait");
    drawCount();
    poll();
  }

  async function poll() {
    if (!dialog.open || document.hidden || reading === listAge) return;
    const mine = listAge;
    reading = mine;
    let listed;
    try {
      listed = await readSources(expired);
    } catch (err) {
      // Any other failed read is tried again in POLL_MS.
      if (mine !== listAge) return;
      if (err === expired) say("err", err.message);
      else if (!baseline && (connected || $("o-agent-result").hidden)) say("err", unread);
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
    pickTool("web");
    dialog.showModal();
    turn("connect", false);
    $("o-agent-close").focus();
    loadToken();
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
    if (hashEntry()) history.replaceState(null, "", `#${from}`);
    onShut({entry: from, opener, confirmed: done});
  }

  async function copy(id) {
    try {
      await navigator.clipboard.writeText($(id).textContent);
      say("ok", t("mcp_token.copied"));
    } catch {
      say("err", t("mcp_token.copy_failed"));
    }
  }

  dialog.addEventListener("close", () => { if (!dialog.open) shut(); });
  $("o-agent-close").addEventListener("click", () => shut());
  $("o-agent-back").addEventListener("click", () => turn(VIEWS[VIEWS.indexOf(view) - 1]));
  $("o-agent-next").addEventListener("click", () => turn(VIEWS[VIEWS.indexOf(view) + 1]));
  $("o-agent-see").addEventListener("click", () => turn("confirm"));
  $("o-agent-more").addEventListener("click", () => turn("prompt"));
  $("o-agent-confirm").addEventListener("click", () => shut(true));
  $("o-agent-retry").addEventListener("click", () => { hush(); loadToken(); });
  $("o-agent-create").addEventListener("click", () => issue($("o-agent-create"), false));
  $("o-agent-replace").addEventListener("click", () => {
    const button = $("o-agent-replace");
    if (confirmed(button, t("mcp_token.confirm_replace"), hush)) issue(button, true);
    else say("err", t("mcp_token.replace_warning"));
  });
  dialog.querySelectorAll("[data-tool]").forEach((button) =>
    button.addEventListener("click", () => pickTool(button.dataset.tool)));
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
