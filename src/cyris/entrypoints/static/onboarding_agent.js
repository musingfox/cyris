// The hosted wizard's import of sources from the reader's own AI tool (ADR-0076), in one dialog:
// choose the tool, connect it with an MCP token, send it a message, and confirm what it added. The hash
// names the dialog (#sources/agent, #first-issue/agent), so a reload reopens it over the step it
// was opened from. Only the hosted page has the dialog; on any other this module does nothing.
// Once the reader has reached the message from the sources step, the import is pending until it is
// confirmed or cancelled: closed, the dialog leaves a line on the sources step's ways that reopens
// it at the message, and that screen keeps watching the sources, opening the confirm list when
// sources it has not shown arrive. Closed on that list, the line says they wait to be confirmed.
import { t } from "./i18n.js";
import { TOOLS, chatSite, refusedOutright, toolButtons, toolWay } from "./agent_tools.js";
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
// The import pending beside it: the place in TOOLS of the tool the reader was sent to ask, and the
// names of its sources the confirm list has shown. It lives and goes with the baseline, without
// which the tool's sources could not be told.
const PENDING_KEY = "cyris-onboarding-agent-pending";
const VIEWS = ["choose", "connect", "ask", "confirm"];
const hashEntry = () => /^#(sources|first-issue)(?:\/later)?\/agent$/.exec(location.hash)?.[1] ?? null;
// The sources step's choice of ways, where a pending import is shown and watched: no source is
// added by hand there, so none is taken for the tool's.
const onWays = () => location.hash === "#sources";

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
    if (visit !== "reload" && !hashEntry()) {
      sessionStorage.removeItem(BASELINE_KEY);
      sessionStorage.removeItem(PENDING_KEY);
    }
    const names = JSON.parse(sessionStorage.getItem(BASELINE_KEY));
    return Array.isArray(names) ? new Set(names) : null;
  } catch {
    return null;
  }
}

// The import pending, `{tool, shown}`, or null.
function storedPending() {
  try {
    const kept = JSON.parse(sessionStorage.getItem(PENDING_KEY));
    const tool = TOOLS[kept?.tool];
    return tool ? {tool, shown: new Set(Array.isArray(kept.shown) ? kept.shown : [])} : null;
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
  const way = toolWay(dialog, (name) => $(`o-agent-${name}`));
  // What the server last said of the reader's token, null for none, or undefined while unread; and
  // the endpoint of the one this dialog made, once it has.
  let token;
  let endpoint = null;
  // The read of it that is out, and the opening whose token is being made.
  let tokenRead = null;
  let issuing = null;
  // Whether a token was asked for and never reached the page: it may be held, yet no tool has it.
  let lost = false;
  // The token this dialog made, in its memory alone; the line the server answered, which is Claude
  // Code's: a tool with a `line` builds its own; and whether the token made replaced one, which a
  // tool connected before must drop first.
  let key = "";
  let served = "";
  let replaced = false;
  const signsIn = () => tool?.connects === "oauth";
  // A "message" tool may sign in by URL, so like an "oauth" one it goes on in every key state.
  const mayGoOn = () => signsIn() || tool?.connects === "message";
  const connected = () => Boolean(endpoint || token?.manages_sources || mayGoOn());
  let baseline = storedBaseline();
  // The import pending from the sources step: its tool, and the names of its sources the confirm
  // list has shown, which the ways' watch does not open the dialog for again; or null.
  let pending = baseline ? storedPending() : null;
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
    if (!names) keepPending(null);
  }

  function keepPending(kept) {
    pending = kept;
    try {
      if (kept) {
        sessionStorage.setItem(PENDING_KEY, JSON.stringify({tool: TOOLS.indexOf(kept.tool), shown: [...kept.shown]}));
      } else sessionStorage.removeItem(PENDING_KEY);
    } catch {}
    drawPending();
  }

  // The import of `chosen` pending; what it has shown is kept while the tool stays the same.
  const askedOf = (chosen) => keepPending(pending?.tool === chosen ? pending : {tool: chosen, shown: new Set()});

  // The tool's sources the confirm list has shown and the table still holds.
  function noteShown(names) {
    const shown = new Set(names);
    if (!pending || (shown.size === pending.shown.size && [...shown].every((name) => pending.shown.has(name)))) return;
    keepPending({...pending, shown});
  }

  // On the ways, a pending import takes the AI tool's way's place: waiting for the tool, or, once its
  // sources were shown and the list was closed, waiting for the reader to confirm them.
  function drawPending() {
    const ready = Boolean(pending?.shown.size);
    $("o-pending").hidden = !pending;
    $("o-way-agent").hidden = Boolean(pending);
    $("o-pending").querySelector(".agent-dot").hidden = ready;
    $("o-pending-line").textContent = !pending ? ""
      : ready ? t("onboarding.agent_pending_ready", {tool: pending.tool.name, count: pending.shown.size})
      : t("onboarding.agent_pending", {tool: pending.tool.name});
    $("o-pending-open").textContent = ready ? t("onboarding.agent_pending_review") : t("onboarding.agent_pending_open");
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

  // Reopened on the list before its read has answered, it holds nothing yet to count or confirm.
  function drawCount() {
    const text = view === "confirm" && rows.size ? t("onboarding.agent_imported", {count: rows.size}) : "";
    $("o-agent-confirm").hidden = view !== "confirm" || !rows.size;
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
  // The message shown, to copy.
  const prompt = () => dialog.querySelector("[data-entry]:not([hidden])").id;

  // The steps of asking the chosen tool: where to open it, which takes the one primary, and what is
  // waited for.
  function drawAsk() {
    drawPrompt();
    const site = chatSite(tool, $(prompt()).textContent);
    const link = $("o-agent-ask-site");
    $("o-agent-ask-open").textContent = t("onboarding.agent_ask_open", {tool: tool.name});
    $("o-agent-ask-paste").textContent = tool.chat ? t("onboarding.agent_ask_send", {tool: tool.name})
      : t("onboarding.agent_ask_paste");
    $("o-agent-waiting").textContent = t("onboarding.agent_waiting", {tool: tool.name});
    link.hidden = !site;
    if (site) {
      link.href = site;
      link.textContent = t("onboarding.agent_ask_site", {tool: tool.name});
    }
    $("o-agent-ask-copy").classList.toggle("primary", !site);
    $("o-agent-ask-copy").classList.toggle("secondary", Boolean(site));
  }

  function turn(name, focus = true) {
    // Reaching the message from the sources step leaves the import pending; going back to the
    // choice of a tool gives it up.
    if (name === "ask" && tool) {
      drawAsk();
      if (entry === "sources") askedOf(tool);
    }
    if (name === "choose" && entry === "sources" && pending) keepPending(null);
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
    key = "";
    $("o-agent-command").textContent = "";
    $("o-agent-setup").textContent = "";
    served = "";
    replaced = false;
    endpoint = null;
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
    way(tool, {endpoint, key, served, replaced});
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
      key = made.token;
      served = made.command;
      replaced = made.replaced;
      lost = false;
      endpoint = made.endpoint;
      drawConnect();
      hush();
      if (view === "connect" && !focusElsewhere()) focusView();
    } catch (err) {
      // Refused, so none was made.
      if (refusedOutright(err, expired)) lost = before;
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
    if (entry === "sources") noteShown(rows.keys());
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
    if (entry === "sources") noteShown(rows.keys());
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
    drawImported(imports(listed));
  }

  // The tool adds feeds alone: a newsletter's source comes of mail.
  const imports = (listed) => listed.filter((source) => source.type === "rss" && !baseline.has(source.name));

  // The ways' watch over a pending import while the dialog is shut, as often as the dialog's own and
  // never behind another tab: a source of the tool's the confirm list has not shown opens the dialog,
  // whose read turns it to that list; one it has shown never does again. A failed read is tried again
  // in POLL_MS, and said by the dialog once it opens.
  async function watch() {
    if (dialog.open || !pending || !baseline || !onWays() || document.hidden || reading === listAge) return;
    const mine = listAge;
    reading = mine;
    let listed;
    try {
      listed = await readSources(expired);
    } catch {
      return;
    } finally {
      if (reading === mine) reading = null;
    }
    if (mine !== listAge || dialog.open || !Array.isArray(listed)) return;
    onSources(listed);
    if (!pending || !onWays()) return;
    const names = imports(listed).map((source) => source.name);
    if (names.some((name) => !pending.shown.has(name))) location.hash = "sources/agent";
    else noteShown(names);
  }

  function open() {
    opened += 1;
    listAge += 1;
    entry = hashEntry();
    opener = document.activeElement;
    for (const name of [...rows.keys()]) dropRow(name);
    const known = held();
    if (!baseline && known) keepBaseline(new Set(known));
    // A pending import reopens at its message, for the tool it was sent to, or at the list of its
    // sources once that list was shown and closed.
    tool = entry === "sources" ? pending?.tool ?? null : null;
    if (tool) drawConnect();
    dialog.showModal();
    turn(!tool ? "choose" : pending.shown.size ? "confirm" : "ask", false);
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
    // The way that opened it may have given its place to the import it left pending.
    const back = from === "sources" && pending && !opener?.offsetParent ? $("o-pending-open") : opener;
    onShut({entry: from, opener: back, confirmed: done});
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
  $("o-agent-back").addEventListener("click", () => {
    turn(VIEWS[VIEWS.indexOf(view) - 1]);
    // Reopened at the message, the dialog has made no key yet.
    if (view === "connect") connect();
  });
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
  $("o-agent-tools").replaceChildren(...toolButtons(choose));
  // The link opens its page in a new tab by itself, so the copy never costs the press that opens it;
  // a link that fills the URL in copies nothing.
  $("o-agent-site").addEventListener("click", () => { if (!tool?.page) copy("o-agent-url"); });
  // So too the tool's own site, which takes the message with it.
  $("o-agent-ask-site").addEventListener("click", () => copy(prompt()));
  dialog.querySelectorAll("[data-copy]").forEach((button) =>
    button.addEventListener("click", () => copy(button.dataset.copy || prompt())));
  $("o-pending-open").addEventListener("click", () => { location.hash = "sources/agent"; });
  $("o-pending-cancel").addEventListener("click", () => {
    keepPending(null);
    $("o-way-agent").focus();
  });
  drawPending();
  setInterval(watch, POLL_MS);
  for (const look of [poll, watch]) {
    document.addEventListener("visibilitychange", look);
    addEventListener("focus", look);
  }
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
      watch();
    },
    // A source the reader added by hand is no import.
    addedByHand(name) {
      if (baseline) keepBaseline(baseline.add(name));
    },
  };
}
