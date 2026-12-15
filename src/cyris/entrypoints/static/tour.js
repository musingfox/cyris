// The tour over the demo pages (UI spec §6 tour, §4 coach, tour pointer, simulated window and
// next-issue explainer; ADR-0093). The build adds it to the demo issue and the demo settings page
// alone (src/cyris/entrypoints/tour_pages.py); no template names it, so no page a run wrote or the
// reader's own settings page carries it. The step is in the address,
// `?step=<id>&from=<where>`, so a reload resumes and nothing is stored, and a step on the other
// page is reached by going there. Leaving, Esc, or the end card's primary goes back where the tour
// was opened: the waiting page, marked `?from=tour` so that it offers the first issue once it is
// made rather than opening it (ADR-0096), or the reader's settings page, at the category that
// replayed it (BACK). A chapter replayed from settings stops at its chapter's end. The tour itself
// reads nothing of the reader's: it never asks for the first issue.
//
// Chapter 1 teaches the issue with the issue itself: its layers, moved through by scrolling past
// their edges, a Topics card opened, and a vote, whose effect on the next issue the explainer
// replays. Chapter 2 teaches forwarding newsletters on the demo settings page's Inbox, with Gmail's
// side in a simulated window in the coach, then the source a new sender's first mail makes, decided
// on the issue (ADR-0050). Chapter 3 shows the reader's own AI tool using Cyris, all of it in a
// simulated window in the coach: a tool picked, its connecting pressed through, then three
// questions whose answers light the items they cite, ending in a proposal of sources. Nothing in
// it connects or adds anything, and it sends no request: `Yes, add them` lives in this script's
// memory for the page's life.
// The end card goes back where the tour was opened, or to the real AI tools settings.
import { t } from "./i18n.js";
import { BEND, DOT_R, GAP, REACH, endBox, glowBox, overlaps, pathOf, route } from "./tour_route.js";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const root = document.documentElement;
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
// The spec's one breakpoint (§2): below it the coach is a sheet across the window's foot.
const phone = matchMedia("(max-width: 720px)");

// The two demo pages (workers/app/src/hosted_tour.js), and the one this is, as the build's data names
// it; and the settings category chapter 2 runs in, by the page's own hash route.
const PAGES = { digest: "/tour", settings: "/tour/settings" };
const INBOX = "inbox";
// Where the tour goes back to, by the `from` it was opened with; the waiting page when it names none.
// The settings page's replay entries (settings.html.j2) open it: `settings`, the whole tour, goes
// back to the page's top; `settings-inbox` and `settings-ai-tools`, one chapter each, to the category
// that replayed it.
const BACK = {
  wait: "/onboarding?from=tour#first-issue",
  settings: "/settings",
  "settings-inbox": "/settings#inbox",
  "settings-ai-tools": "/settings#ai-tools",
};
const DEFAULT_FROM = "wait";
// The `from` values that are the reader's settings page, whose reader may have issues already.
const SETTINGS_FROMS = ["settings", "settings-inbox", "settings-ai-tools"];
// Where the end card's `Connect my AI tool` goes: the reader's own settings, its AI tools category
// (settings.html.j2's `data-tab="ai-tools"`), where a tool really connects.
const AI_TOOLS = "/settings#ai-tools";
// How long a demo link's line stays. Nothing waits on it.
// grade A: long enough to read one short sentence; the toast is a courtesy.
const TOAST_MS = 2600;
// The tour's motion (spec §2, its exception; owner, 2026-12-13): one curve, the topic dialog's, and
// three lengths; a new glow's one breath takes BREATH_MS, the scroll cue's one nudge CUE_MS, and the
// explainer holds the issue without a vote for BEAT_MS before it replays the next one.
const EASE = "cubic-bezier(.2, .8, .2, 1)";
const QUICK_MS = 200;
const MOVE_MS = 450;
const GLIDE_MS = 650;
const BREATH_MS = 2400;
const CUE_MS = 1400;
const BEAT_MS = 900;
// How long the simulated window takes to type one character of what it fills in.
// grade A: quick enough that the address is in within a second, slow enough to be seen typed.
const TYPE_MS = 28;
// How far clear of the site bar, the dock and the sheet a step keeps its target: the page's --s-4.
const CLEAR = 16;
// The keys that scroll a page, as a browser takes them: by pixels, by a share of the window, or to
// an end; and what in the coach takes a key as its own.
// grade A: an arrow's step and a page's share as Chromium scrolls them, so the page moves as it would.
const SCROLL_KEYS = { ArrowDown: 40, ArrowUp: -40, PageDown: 0.875, PageUp: -0.875, " ": 0.875, "Shift+Space": -0.875, End: Infinity, Home: -Infinity };
const CONTROLS = "a, button, input, select, textarea, summary, [role=link], [contenteditable]";

// Chapter 1's steps that count toward its `N / M`, in order, and the two Topics cards it names: the
// one it asks to open and the one it asks to vote on.
const CH1 = ["stories", "topics", "glance", "open", "vote"];
const OPENED = "#topic-1";
const VOTED = "#topic-3";
// Chapter 2's: the address, Gmail, and the new source. Gmail's states in the simulated window, in
// order, each in the address as `&gmail=`; and what the chapter points at on each page: the
// Inbox's guide steps, the waiting mail's confirmation link, the new source's mark and its dialog.
const CH2 = ["nl-address", "nl-gmail", "nl-source"];
const GMAIL = ["forward", "verify", "filter", "forward-it"];
const GUIDE = (n) => `.tab[data-tab="inbox"] ol.account-list > li:nth-child(${n})`;
const CONFIRM = "#inbox-mail [data-confirm] a";
const MARK = 'main [data-layer="stories"] .source-mark';
const DECISION = (way) => `#source-dialog [data-decision="${way}"]`;
// Chapter 3's: the tool, connecting it, and asking it. The five tools it offers (D16 of the tour's
// plan: the families of static/agent_tools.js, Claude first), each with the screens its connecting
// goes through and the words its own screens use, quoted as the settings page's AI tools steps
// quote them (`onboarding.agent_tool_*`); which of the three named steps each screen is; and the
// questions, asked in this order, one at a time. Who may use a tool is the tool's rule, not
// Cyris's, so nothing here says it.
const CH3 = ["ai-tool", "ai-connect", "ai-chat"];
const LONG = ["form", "detected", "connector", "consent", "linked"];
const SHORT = ["form", "consent", "linked"];
const TOOLS = {
  claude: {
    name: () => t("onboarding.agent_tool_claude"),
    screens: LONG,
    // Cyris's link opens Claude's add dialog with the name and URL in it (static/agent_tools.js
    // `page`); every other tool takes the URL pasted.
    filled: true,
    add: () => t("tour.claude_continue"),
    steps: () => [
      t("tour.ch3_steps_two", { first: t("tour.claude_continue"), next: t("tour.claude_add") }),
      t("tour.ch3_steps_two", { first: t("tour.claude_connect"), next: t("oauth.allow") }),
    ],
  },
  chatgpt: { name: () => t("onboarding.agent_tool_chatgpt"), screens: SHORT, first: () => t("tour.chatgpt_add"), auth: () => t("tour.chatgpt_oauth") },
  gemini: { name: () => t("onboarding.agent_tool_gemini"), screens: SHORT, first: () => t("tour.gemini_add") },
  grok: { name: () => t("onboarding.agent_tool_grok"), screens: SHORT, first: () => t("tour.grok_add") },
  other: { name: () => t("onboarding.agent_tool_other"), called: () => t("onboarding.agent_tool_other_name"), screens: SHORT, first: () => t("tour.ch3_form_title") },
};
const STEP_OF = { form: 0, detected: 0, connector: 1, consent: 1, linked: 2 };
const ASKS = ["digest", "history", "sources"];
const QUESTION = {
  digest: () => t("tour.ch3_ask_digest"),
  history: () => t("tour.ch3_ask_history"),
  sources: () => t("tour.ch3_ask_sources"),
};
// The MCP tool each answer is made with (hosted_mcp.js, hosted_mcp_search.js, hosted_mcp_sources.js),
// and the one `Yes, add them` would call. Nothing calls them: the tour sends no request.
const CALLS = { digest: "get_digest", history: "search_articles", sources: "list_sources" };
const ADD_CALL = "add_sources";
// The path a tool connects to, on the page's own origin (hosted_mcp.js; static/agent_tools.js `url`).
const MCP_PATH = "/mcp";
const TOPIC_TITLE = (n) => `#topic-${n + 1} .topic-open`;
// What the build put in the page: which page it is, and on the issue the invented next issue the
// explainer replays, on the settings page the demo address and the new sender.
const DATA = JSON.parse(document.getElementById("tour-data")?.textContent || "{}");
// The reader's own newsletter address, which the Worker puts in the demo settings page when they
// have one (ADR-0100), shown in place of the demo's; with none, the demo's.
const OWN_ADDRESS = JSON.parse(document.getElementById("tour-address")?.textContent || "null");
const ADDRESS = OWN_ADDRESS ?? DATA.inbox_address ?? "";
const PAGE = Object.hasOwn(PAGES, DATA.page) ? DATA.page : "digest";

const el = (tag, props = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...kids.flat().filter((kid) => kid != null && kid !== false));
  return node;
};
const svg = (tag, attrs = {}) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};
// A button that moves the tour on carries `data-forward`: a card that only informs has one, a step
// that asks for something on the page none.
const button = (text, kind, onclick, hook, forward = false) =>
  el("button", { type: "button", class: `btn ${kind}`, onclick, "data-tour": hook, "data-forward": forward }, text);
// A wheel or a touch on the tour's own surfaces scrolls them: the layers script listens on the
// window and would take it for a pull at the layer's edge.
const ownGestures = (node) => {
  for (const type of ["wheel", "touchstart", "touchmove"]) node.addEventListener(type, (e) => e.stopPropagation(), { passive: true });
};

// Every movement of the tour goes through here, the Web Animations API on the one curve; under
// reduced motion none runs, and what it would move is simply in its end state, its own CSS.
const play = (node, frames, options = {}) =>
  reduced.matches ? null : node.animate(frames, { duration: MOVE_MS, easing: EASE, fill: "backwards", ...options });
const appear = (node, rise, delay = 0) =>
  play(node, [{ opacity: 0, transform: `translateY(${rise}px)` }, { opacity: 1, transform: "none" }], { delay });

// The layer the page shows, by its section's key, and a switch made with the dock's own buttons, so
// it is the page's switch, as a reader's would be.
const ORDER = ["stories", "topics", "glance"];
const shownLayer = () => $("main > .section[data-layer]:not([hidden])")?.dataset.layer;
function goLayer(key) {
  for (let n = 0; n < ORDER.length && shownLayer() && shownLayer() !== key; n++) {
    const forward = ORDER.indexOf(key) > ORDER.indexOf(shownLayer());
    $(forward ? ".layer-skip" : ".layer-back")?.click();
  }
}
const headingOf = (card) => $(`${card} .topic-open`)?.textContent.trim() ?? "";
const sectionTag = (layer) => $(`main > [data-layer="${layer}"] .section-tag`);
// A word the page itself shows, so the step names its controls as the page does.
const wordOf = (selector) => $(selector)?.textContent.trim() ?? "";
const inboxShown = () => $(`.tab[data-tab="${INBOX}"]`)?.hidden === false;
const openInbox = () => {
  if (location.hash !== `#${INBOX}`) location.hash = INBOX;
};

export function startTour() {
  const params = new URLSearchParams(location.search);
  const from = Object.hasOwn(BACK, params.get("from")) ? params.get("from") : DEFAULT_FROM;
  let step = null;

  const leave = () => location.assign(BACK[from]);

  // The coach (spec §4 coach): one region, its head with the chapter, the step's `N / M` and
  // `Leave tour`, the line of how far the chapter has gone, the step's title, one sentence, the task
  // line, a note when the page has drifted from the step, and the actions.
  const coach = el("section", { class: "tour-coach", role: "region", "aria-label": t("tour.region"), "data-tour": "coach" });
  ownGestures(coach);
  // Each step puts focus on its title, in the coach, where a key that scrolls would scroll only the
  // coach's body: one the body cannot take scrolls the page, as it would with focus on the page, so
  // a layer's step is walked by keys too, the layers script counting a key at the layer's edge as it
  // counts any (spec §4 coach).
  coach.addEventListener("keydown", (e) => {
    const by = SCROLL_KEYS[e.key === " " && e.shiftKey ? "Shift+Space" : e.key];
    if (by === undefined || e.ctrlKey || e.metaKey || e.altKey || e.target.closest(CONTROLS)) return;
    const body = $(".tour-body", coach);
    const down = by > 0;
    if (body && (down ? body.scrollTop + body.clientHeight < body.scrollHeight - 1 : body.scrollTop > 0)) return;
    e.preventDefault();
    const behavior = reduced.matches ? "instant" : "smooth";
    if (Math.abs(by) === Infinity) scrollTo({ top: down ? root.scrollHeight : 0, behavior });
    else scrollBy({ top: Math.abs(by) < 1 ? by * innerHeight : by, behavior });
  });
  // In chapter 3 a press anywhere in the coach cuts what is typing or answering short to its end,
  // as a press on the explainer cuts its replay short; its buttons still do their job.
  coach.addEventListener("pointerdown", () => CH3.includes(step) && finish());
  const measure = () => root.style.setProperty("--tour-coach-h", `${coach.offsetHeight}px`);
  let progressShown = 0;
  let note = null;

  // `aside`: a control beside the title (chapter 3's `Pick another`); `tall`: the coach as high as it
  // may be from the start, `true` at every width (a chat that grows in it moves nothing on the page)
  // or `"phone"` on a phone's sheet alone (a connecting screen scrolled to), tour.css.
  function show({ label, count = null, progress = null, title, aside = null, body, task, action, frame = null, tall = false }) {
    const fresh = !coach.isConnected;
    const heading = el("h2", { class: "tour-title", tabindex: "-1", id: "tour-title" }, title);
    const bar = el("i");
    note = el("p", { class: "small tour-note", role: "status", "data-tour": "note", hidden: true });
    const parts = [
      aside ? el("div", { class: "tour-title-row" }, heading, aside) : heading,
      body && el("p", { class: "small tour-text" }, body),
      el("p", { class: "small tour-task", "data-tour": "task", hidden: !task }, task),
      note,
      frame,
    ].filter(Boolean);
    coach.replaceChildren(
      el("div", { class: "tour-head" },
        el("span", { class: "label" }, label),
        count && el("span", { class: "label tour-count", "data-tour": "count" }, count),
        button(t("tour.leave"), "secondary sm", leave, "leave")),
      el("div", { class: "tour-progress", "aria-hidden": "true", hidden: progress === null }, bar),
      el("div", { class: "tour-body" }, ...parts),
      el("div", { class: "tour-actions" }));
    if (tall) coach.dataset.tall = tall === true ? "always" : tall;
    else delete coach.dataset.tall;
    actions(action);
    coach.setAttribute("aria-labelledby", "tour-title");
    if (fresh) document.body.append(coach);
    // The chapter's line fills from where it was; the card rises in once, and each new step's words
    // come in after it.
    if (progress !== null) {
      bar.style.transform = `scaleX(${progress})`;
      play(bar, [{ transform: `scaleX(${progressShown})` }, { transform: `scaleX(${progress})` }], { duration: GLIDE_MS });
      progressShown = progress;
    }
    if (fresh) appear(coach, 12);
    else parts.filter((part) => part !== note).forEach((part) => appear(part, 6));
    measure();
    heading.focus({ preventScroll: true });
  }
  // The coach's actions: a card that only informs has one button, which says where it goes, and the
  // end card a second, a link, `second`; a step that asks the reader to do something on the page
  // has none: doing it moves on.
  function actions(action, second = action?.second) {
    $(".tour-actions", coach).replaceChildren(...[
      action && button(action.text, "primary", action.go, action.hook, true),
      second && el("a", { class: "btn secondary", href: second.href, "data-tour": second.hook }, second.text),
    ].filter(Boolean));
  }
  // The task line, changed in place while a step runs (chapter 3's chat), or hidden.
  function task(text) {
    const line = $('[data-tour="task"]', coach);
    if (!line || line.textContent === (text ?? "")) return;
    line.textContent = text ?? "";
    line.hidden = !text;
    if (text) appear(line, 6);
    measure();
  }
  // A step of a chapter: its label, its place in the chapter and how far the chapter has gone.
  const counted = (label, steps) => (key, words) => ({
    label,
    count: t("tour.step_count", { n: steps.indexOf(key) + 1, m: steps.length }),
    progress: steps.indexOf(key) / steps.length,
    ...words,
  });
  const chapter1 = counted(t("tour.ch1_label"), CH1);
  const chapter2 = counted(t("tour.ch2_label"), CH2);
  const chapter3 = counted(t("tour.ch3_label"), CH3);

  // ---- The pointer (spec §4 tour pointer) --------------------------------------------------------
  // A soft glow on exactly each element a step names, in that element's own shape, and one line from
  // the coach's edge into a glow. Placed every frame, so it follows scroll, resize and a layer
  // switch; it takes no pointer events and hides while a dialog or the explainer is open.
  const glows = { explained: [], controls: [] };
  // Drawn along its length from the coach: the path is one unit long, so a dash of one, offset from
  // one to none, draws it out whatever its route.
  const line = svg("path", { class: "tour-line", "data-tour": "line", pathLength: "1", "stroke-dasharray": "1" });
  const dot = svg("circle", { class: "tour-line-end", "data-tour": "line-end", r: DOT_R });
  const lineSvg = svg("svg", { class: "tour-line-svg", focusable: "false" });
  lineSvg.append(line, dot);
  const pointer = el("div", { class: "tour-pointer", "aria-hidden": "true", "data-tour": "pointer" }, lineSvg);
  // The glows, one per element the step names, each on its own element: what it explains (an answer
  // in chapter 3 may cite two items), then each control.
  const glowAt = (kind, i) => {
    const list = glows[kind === "explained" ? "explained" : "controls"];
    if (!list[i]) {
      list[i] = el("div", { class: `tour-glow tour-glow-${kind}`, "data-tour": `glow-${kind}` });
      pointer.insertBefore(list[i], kind === "explained" ? glows.controls[0] : lineSvg);
    }
    return list[i];
  };
  glowAt("control", 0);
  glowAt("explained", 0);
  const shownAs = (node, on) => {
    const display = on ? "" : "none";
    if (node.style.display !== display) node.style.display = display;
  };

  // What the step points at, by the selectors its data names: drawn, and in the page's view, clear
  // of the site bar, the dock and the coach. A target the sheet still covers gets nothing.
  const visibleBox = () => {
    const top = $(".site-bar")?.getBoundingClientRect().bottom ?? 0;
    const dock = $(".layer-dock");
    const bottom = dock && dock.getClientRects().length ? dock.getBoundingClientRect().top : innerHeight;
    return { top, bottom };
  };
  // A control in the coach itself (a simulated window's button) is lit where the coach's body shows
  // it; one in an open dialog, where the dialog shows it.
  const inside = (r, box) => r.top >= box.top && r.bottom <= box.bottom;
  const pointable = (target) => {
    if (!target || !target.getClientRects().length) return false;
    const r = target.getBoundingClientRect();
    if (coach.contains(target)) return inside(r, $(".tour-body", coach).getBoundingClientRect());
    const dialog = target.closest("dialog[open]");
    if (dialog) return inside(r, dialog.getBoundingClientRect());
    const view = visibleBox();
    return r.top >= view.top && r.bottom <= view.bottom && !overlaps(glowBox(r), coach.getBoundingClientRect());
  };
  // One glow on `target`: its box with the gap all round, at its own corners grown by the gap, so it
  // keeps the target's shape, lit on and just round the target and fading outward (tour.css). A new
  // target eases in and breathes once.
  const radius = (value, box) => (value.endsWith("%") ? (parseFloat(value) / 100) * Math.min(box.width, box.height) : parseFloat(value) || 0);
  function place(glow, target, gap = GAP) {
    shownAs(glow, !!target);
    if (!target) {
      glow.tourTarget = null;
      return;
    }
    const r = target.getBoundingClientRect();
    const b = glowBox(r, gap);
    const style = getComputedStyle(target);
    const corners = ["borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius"]
      .map((corner) => `${radius(style[corner], r) + gap}px`).join(" ");
    const set = { width: `${b.right - b.left}px`, height: `${b.bottom - b.top}px`, transform: `translate(${b.left}px, ${b.top}px)`, borderRadius: corners };
    for (const [key, value] of Object.entries(set)) if (glow.style[key] !== value) glow.style[key] = value;
    if (glow.tourTarget !== target) {
      glow.tourTarget = target;
      play(glow, [{ opacity: 0 }, { opacity: 1, offset: 0.25 }, { opacity: 0.65, offset: 0.6 }, { opacity: 1 }], { duration: BREATH_MS });
    }
  }
  // A control's glow gap: the pointer's, or half the space to another control the step lights on
  // its line or in its column, so two glows side by side (↑ and its ↓) or one above the other (the
  // tools a reader picks from) never overlap into one round their group.
  function apart(node, others) {
    if (!node) return GAP;
    const r = node.getBoundingClientRect();
    let gap = GAP;
    for (const other of others) {
      if (!other || other === node) continue;
      const o = other.getBoundingClientRect();
      const row = o.top < r.bottom && r.top < o.bottom;
      const column = o.left < r.right && r.left < o.right;
      if (!row && !column) continue;
      const space = row ? Math.max(o.left - r.right, r.left - o.right) : Math.max(o.top - r.bottom, r.top - o.bottom);
      if (space >= 0) gap = Math.min(gap, space / 2);
    }
    return gap;
  }
  // The line from the coach into `target`'s glow, its dot in the light clear of the target's text.
  // A new target's line draws out from the coach and its dot comes as it arrives.
  function drawLine(target, via) {
    const card = coach.getBoundingClientRect();
    const corner = parseFloat(getComputedStyle(coach).borderTopLeftRadius) || 0;
    const points = target && route({ left: card.left, top: card.top, right: card.right, bottom: card.bottom, radius: corner }, endBox(target.getBoundingClientRect()), undefined, via);
    shownAs(lineSvg, !!points);
    if (!points) {
      lineSvg.tourTarget = null;
      return;
    }
    line.setAttribute("d", pathOf(points));
    const end = points[points.length - 1];
    dot.setAttribute("cx", end.x);
    dot.setAttribute("cy", end.y);
    if (lineSvg.tourTarget !== target) {
      lineSvg.tourTarget = target;
      play(line, [{ strokeDashoffset: 1 }, { strokeDashoffset: 0 }], { duration: GLIDE_MS });
      play(dot, [{ opacity: 0 }, { opacity: 1 }], { duration: QUICK_MS, delay: GLIDE_MS });
    }
  }
  // A modal over the page: a topic or source dialog, or the next-issue explainer, which is the
  // tour's own. Only what is in it is lit, the pointer drawn in it, above its backdrop, and no line
  // is drawn from the coach under that backdrop.
  let explainer = null;
  const modalOpen = () => $('dialog[open], [role="dialog"][aria-modal="true"]');
  let aim = null;
  function frame() {
    const modal = modalOpen();
    const host = modal?.localName === "dialog" ? modal : document.body;
    if (pointer.isConnected && pointer.parentNode !== host) host.append(pointer);
    const lit = (selector) => {
      const node = selector ? $(selector) : null;
      return node && (!modal || modal.contains(node)) && pointable(node) ? node : null;
    };
    const controls = [aim?.control ?? []].flat().map(lit);
    const explained = [aim?.explained ?? []].flat().map(lit);
    controls.forEach((node, i) => place(glowAt("control", i), node, apart(node, controls)));
    glows.controls.slice(controls.length).forEach((glow) => place(glow, null));
    // One element that is both takes the control's glow alone.
    explained.forEach((node, i) => place(glowAt("explained", i), controls.includes(node) ? null : node));
    glows.explained.slice(explained.length).forEach((glow) => place(glow, null));
    // The line goes into the first control lit on the page, the one the task names first, or else
    // into the first thing lit that the step explains: a control in the coach is lit where it is,
    // with no line to it.
    drawLine(modal ? null : controls.find((node) => node && !coach.contains(node)) ?? explained.find(Boolean), aim?.via);
    requestAnimationFrame(frame);
  }

  // A step puts its target in the page's view, clear of the coach (on a phone, above the sheet) and
  // with as much of what it names before it as fits (the layer's heading, the row's title), and keeps it there through the page's own layout changes
  // until the reader scrolls.
  // `late`: the step's target is not drawn yet (the Inbox's address, a waiting mail), so the page's
  // drawing it is waited for.
  let kept = null;
  let late = false;
  const keep = (nodes) => {
    kept = nodes;
    late = true;
    requestAnimationFrame(() => clear(kept));
  };
  function clear(nodes) {
    const all = nodes?.() ?? [];
    if (all.at(-1)?.getClientRects().length) late = false;
    const shown = all.filter((node) => node?.getClientRects().length);
    if (!shown?.length) return;
    const boxes = shown.map((node) => node.getBoundingClientRect());
    const target = boxes[boxes.length - 1];
    const view = visibleBox();
    // Where the coach is laid out, not where its entrance has it this frame; a target the line
    // comes into from below keeps the room its last run takes under it.
    const under = aim?.via === "below" ? REACH + 2 * BEND : 0;
    const bottom = (phone.matches ? coach.offsetTop : view.bottom) - CLEAR - under;
    const top = view.top + CLEAR;
    if (target.top >= top && target.bottom <= bottom) return;
    const fits = boxes.map((b) => b.top).filter((at) => target.bottom - at <= bottom - top);
    const from = fits.length ? Math.min(...fits) : target.top;
    scrollBy({ top: from - top, behavior: reduced.matches ? "instant" : "smooth" });
  }
  for (const type of ["wheel", "touchmove", "keydown"]) addEventListener(type, () => { kept = null; }, { capture: true, passive: true });
  addEventListener("resize", () => kept && clear(kept));

  // ---- The scroll cue ----------------------------------------------------------------------------
  // At the layer's end, or its top, once the window has reached it, a small track whose dot moves
  // the way to scroll, once, then rests beside its words, in the space the layer leaves there; on a
  // phone, where the sheet leaves no free page, it sits in the coach under the task line from the
  // start. It goes with its step.
  let cue = null;
  const atEdge = (dir) => (dir === "down" ? scrollY + innerHeight >= root.scrollHeight - 1 : scrollY <= 0);
  function scrollCue(dir) {
    const nub = el("i");
    const toward = dir === "down" ? 1 : -1;
    cue = el("div", { class: `tour-cue ${dir}`, "aria-hidden": "true", "data-tour": "scroll-cue", "data-dir": dir, hidden: true },
      el("span", { class: "tour-cue-track" }, nub),
      el("span", { class: "label" }, dir === "down" ? t("tour.scroll_down") : t("tour.scroll_up")));
    const task = phone.matches && $('[data-tour="task"]', coach);
    if (task) task.after(cue);
    else document.body.append(cue);
    cue.classList.toggle("in-coach", !!task);
    cue.tourShow = () => {
      if (!cue.hidden || (!task && !atEdge(dir))) return;
      cue.hidden = false;
      if (task) measure();
      appear(cue, 6 * toward);
      play(nub, [
        { transform: "none", opacity: 1 },
        { transform: `translateY(${8 * toward}px)`, opacity: 0, offset: 0.7 },
        { transform: "none", opacity: 1 },
      ], { duration: CUE_MS, delay: MOVE_MS });
    };
    requestAnimationFrame(() => cue?.tourShow());
  }
  addEventListener("scroll", () => cue?.tourShow(), { passive: true });

  // ---- The next-issue explainer (spec §4 next-issue explainer) ------------------------------------
  // What the vote just cast does: never to this issue, only to the next one's order within each
  // layer. ↑ and ↓ both show every time, the one pressed marked; a list of the Topics layer replays
  // the next issue, the related row rising under ↑ and sinking under ↓; and under ↓, with vote
  // similarity on, a Topics card loses a very similar article and becomes a Brief. Its buttons stay at
  // its foot while its body scrolls, so a phone reaches `Back to this issue` at once.
  const pad = (n) => String(n).padStart(2, "0");
  let beats = null;
  // Each beat `[wait, run]` after the one before; under reduced motion every beat runs at once.
  // `finish` runs the beats left at once and ends what is moving, so a press shows the end state.
  function sequence(list) {
    let i = 0;
    let timer = null;
    const run = {
      finish() {
        clearTimeout(timer);
        while (i < list.length) list[i++][1]();
        explainer?.card.getAnimations?.({ subtree: true }).forEach((animation) => animation.finish());
        if (beats === run) beats = null;
      },
    };
    const next = () => {
      if (i >= list.length) return;
      timer = setTimeout(() => {
        list[i++][1]();
        next();
      }, list[i][0]);
    };
    beats = run;
    if (reduced.matches) run.finish();
    else next();
  }
  const finish = () => beats?.finish();

  // The rows of one case's Topics list, back to this issue's order or in the next issue's, the
  // related row saying where it was; the move runs from each row's old place to its new one.
  function order(kase, moved) {
    const list = $("ol", kase);
    const rows = $$(".tour-row", list);
    const before = new Map(rows.map((row) => [row, row.getBoundingClientRect().top]));
    const sorted = [...rows].sort((a, b) => a.dataset.was - b.dataset.was);
    const related = sorted.find((row) => row.classList.contains("related"));
    const rest = sorted.filter((row) => row !== related);
    const wanted = !moved ? sorted : kase.dataset.case === "up" ? [related, ...rest] : [...rest, related];
    wanted.forEach((row, i) => {
      list.append(row);
      $(".tour-idx", row).textContent = pad(i + 1);
    });
    // Its line is there from the start, unseen, so showing it moves no row (tour.css).
    const was = $(".tour-was", related);
    const shows = Number(related.dataset.was) !== wanted.indexOf(related) + 1;
    was.classList.toggle("on", shows);
    was.setAttribute("aria-hidden", String(!shows));
    if (!moved) return;
    for (const row of wanted) {
      const dy = before.get(row) - row.getBoundingClientRect().top;
      if (dy) play(row, [{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: GLIDE_MS });
    }
    appear($(".tour-was", related), 0, GLIDE_MS);
  }
  // The ↓ case's Topics card with vote similarity on: its like article kept out, it is a Brief.
  function thin(kase, on) {
    const card = $('[data-tour="similar-card"]', kase);
    const held = $("[data-held]", card);
    const layer = $('[data-tour="similar-layer"]', card);
    card.classList.toggle("thinned", on);
    held.classList.toggle("held", on);
    layer.textContent = on ? t("layer.glance") : t("layer.topics");
    if (!on) return;
    play(held, [{ opacity: 1 }, { opacity: 0.4 }], { duration: GLIDE_MS });
    appear(layer, 6);
  }
  function replay() {
    finish();
    const { cases, state } = explainer;
    order(cases.up, false);
    order(cases.down, false);
    thin(cases.down, false);
    state.textContent = t("tour.next_before");
    sequence([
      [BEAT_MS, () => {
        state.textContent = t("tour.next_after");
        appear(state, 6);
        order(cases.up, true);
      }],
      [GLIDE_MS, () => order(cases.down, true)],
      [GLIDE_MS + QUICK_MS, () => thin(cases.down, true)],
    ]);
  }
  function caseOf(way, pressed) {
    const data = DATA.next_issue?.[way] ?? { rows: [], related: 0 };
    const similar = DATA.next_issue?.similar;
    const rows = data.rows.map((text, i) => el("li", { class: `tour-row${i === data.related ? " related" : ""}`, "data-was": i + 1 },
      el("span", { class: "tour-idx" }, pad(i + 1)),
      el("span", { class: "tour-row-text" }, text,
        i === data.related && el("span", { class: "label tour-was", "aria-hidden": "true" }, t("tour.next_was", { n: i + 1 }))),
      i === data.related && el("span", { class: "pill", "data-tour": "related" }, t("tour.next_related"))));
    return el("section", { class: `tour-case${pressed ? " yours" : ""}`, "data-case": way },
      el("div", { class: "tour-case-head" },
        el("span", { class: "label tour-case-name" }, way === "up" ? t("tour.next_up_label") : t("tour.next_down_label")),
        pressed && el("span", { class: "pill", "data-tour": "yours" }, t("tour.next_yours"))),
      el("p", { class: "small" }, way === "up" ? t("tour.next_up_text") : t("tour.next_down_text")),
      el("div", { class: "tour-list" },
        el("div", { class: "label tour-list-name" }, t("layer.topics")),
        el("ol", {}, rows)),
      way === "down" && similar && el("div", { class: "tour-similar", "data-tour": "next-similar" },
        el("p", { class: "label", "data-tour": "similar-label" }, t("tour.next_similar_label")),
        el("div", { class: "tour-similar-card", "data-tour": "similar-card" },
          el("span", { class: "pill", "data-tour": "similar-layer" }, t("layer.topics")),
          el("b", {}, similar.heading),
          el("ul", {}, similar.articles.map((text, i) => el("li", { "data-held": i === similar.held }, text)))),
        el("p", { class: "small", "data-tour": "similar-text" }, t("tour.next_similar_text"))));
  }
  // The page under the explainer takes no focus, click or screen reader.
  let inerted = [];
  function openExplainer(dir) {
    // A vote cast in the voted card's own dialog: that dialog closes first, by its own close.
    const open = $("dialog[open]");
    if (open) {
      open.addEventListener("close", () => step === "next" && openExplainer(dir), { once: true });
      $(".topic-dialog-close", open)?.click();
      return;
    }
    if (explainer) return;
    const title = el("h2", { class: "tour-title", tabindex: "-1", id: "tour-next-title" }, t("tour.next_title"));
    const state = el("span", { class: "label", "data-tour": "next-state" }, t("tour.next_before"));
    const cases = { up: caseOf("up", dir === "up"), down: caseOf("down", dir === "down") };
    const card = el("div", { class: "tour-next", role: "dialog", "aria-modal": "true", "aria-labelledby": "tour-next-title", "data-tour": "next-issue", "data-dir": dir },
      el("div", { class: "tour-next-body" },
        el("span", { class: "label" }, t("tour.next_label")),
        title,
        el("p", { class: "small tour-text" }, t("tour.next_body")),
        el("div", { class: "tour-next-state" }, state),
        el("div", { class: "tour-cases" }, cases.up, cases.down)),
      el("div", { class: "tour-next-actions", "data-tour": "next-actions" },
        button(t("tour.next_back"), "primary", closeExplainer, "next-back", true),
        button(t("tour.next_replay"), "secondary", replay, "replay")));
    const body = $(".tour-next-body", card);
    const scrim = el("div", { class: "tour-scrim", "data-tour": "next-scrim" }, card);
    ownGestures(scrim);
    // Its keys are its own: none reaches the layers script, and Esc closes it alone.
    scrim.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.key !== "Escape" || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      closeExplainer();
    });
    // A press anywhere on the card cuts the replay short; its buttons still do their job.
    card.addEventListener("pointerdown", finish);
    inerted = [...document.body.children].filter((node) => !node.hasAttribute("inert"));
    inerted.forEach((node) => node.setAttribute("inert", ""));
    explainer = { scrim, card, cases, state };
    document.body.append(scrim);
    play(scrim, [{ opacity: 0 }, { opacity: 1 }], { duration: QUICK_MS });
    appear(card, 16);
    title.focus({ preventScroll: true });
    // The replay runs where it is seen: on a phone the pressed case may be below the fold.
    intoView(body, cases[dir], () => explainer?.card === card && replay());
  }
  // `kase` scrolled into `body`'s view, as little as shows it whole (or its top, when it is taller
  // than the view), then `then`, once the scroll has settled.
  function intoView(body, kase, then) {
    const view = body.getBoundingClientRect();
    const box = kase.getBoundingClientRect();
    const below = box.bottom - (view.bottom - CLEAR);
    const dy = Math.min(below, box.top - (view.top + CLEAR));
    if (below <= 0 || dy <= 0) return then();
    body.scrollBy({ top: dy, behavior: reduced.matches ? "instant" : "smooth" });
    if (reduced.matches) return then();
    let ran = false;
    const once = () => {
      if (ran) return;
      ran = true;
      then();
    };
    body.addEventListener("scrollend", once, { once: true });
    setTimeout(once, GLIDE_MS);
  }
  function closeExplainer() {
    if (!explainer) return;
    finish();
    const { scrim, card } = explainer;
    explainer = null;
    // Gone at once for the page and a screen reader, though it fades: it takes no press, no focus
    // and is no modal while it does.
    scrim.setAttribute("inert", "");
    card.removeAttribute("aria-modal");
    inerted.forEach((node) => node.removeAttribute("inert"));
    inerted = [];
    const fade = play(scrim, [{ opacity: 1 }, { opacity: 0 }], { duration: QUICK_MS, fill: "forwards" });
    if (fade) fade.finished.then(() => scrim.remove(), () => scrim.remove());
    else scrim.remove();
    go("done");
  }

  // ---- The simulated window (spec §4 simulated window) -------------------------------------------
  // Gmail's side of forwarding, a screen the tour shows that is not Cyris's own and does nothing: its
  // bar names it and carries the `Demo screen` pill in every state; before its first press one line
  // says its buttons change nothing. Its buttons' words are Gmail's own, from the catalogs, and the
  // page's own guide beside it says the same steps. Each state waits for a press of its one button,
  // but the verification, whose press is the page's: the waiting mail's confirmation link.
  const typed = (node, text, then) =>
    sequence([...[...text].map((_, k) => [TYPE_MS, () => { node.textContent = text.slice(0, k + 1); }]), [MOVE_MS, then ?? (() => {})]]);
  function gmailWindow(state) {
    const field = (text) => el("span", { class: "tour-window-field", "data-tour": "window-field" }, text);
    const press = (text, onclick) => button(text, "primary sm", onclick, "window-press");
    const body = el("div", { class: "tour-window-body" });
    if (state === "forward") {
      const address = field("");
      address.hidden = true;
      const add = press(t("tour.gmail_add"), () => {
        if (add.getAttribute("aria-disabled")) return;
        add.setAttribute("aria-disabled", "true");
        address.hidden = false;
        appear(address, 6);
        typed(address, ADDRESS, () => {
          mailArrives();
          go("nl-gmail", { gmail: "verify" });
        });
      });
      body.append(
        el("p", { class: "small", "data-tour": "window-note" }, t("tour.ch2_gmail_note")),
        el("p", { class: "small tour-window-path" }, `${t("tour.gmail_all_settings")} › ${t("tour.gmail_forwarding")}`),
        add,
        address);
    } else if (state === "verify") {
      body.append(el("p", { class: "small", "data-tour": "window-waiting" }, t("tour.ch2_gmail_waiting")));
    } else if (state === "filter") {
      const search = field("");
      body.append(el("div", { class: "tour-window-row" }, search,
        press(t("tour.gmail_create_filter"), () => go("nl-gmail", { gmail: "forward-it" }))));
      typed(search, t("tour.gmail_search", { sender: DATA.new_sender ?? "" }));
    } else {
      body.append(field(ADDRESS), press(t("tour.gmail_forward_it"), () => go("nl-back")));
    }
    return el("div", { class: "tour-window", "data-tour": "window", "data-state": state },
      el("div", { class: "tour-window-bar" },
        el("span", { class: "label", "data-tour": "window-name" }, t("tour.ch2_gmail_window")),
        el("span", { class: "pill", "data-tour": "window-pill" }, t("tour.simulated"))),
      body);
  }
  // Gmail sends its verification mail: the stand-in holds it from now on, and the page's own Refresh
  // reads it into Waiting mail, once the page's first read is done (Refresh is off until then).
  function mailArrives() {
    document.dispatchEvent(new CustomEvent("tour:mail-arrives"));
    const refresh = $("#inbox-refresh");
    if (!refresh || $(CONFIRM)) return;
    if (!refresh.disabled) return refresh.click();
    const wait = new MutationObserver(() => {
      if (refresh.disabled) return;
      wait.disconnect();
      refresh.click();
    });
    wait.observe(refresh, { attributes: true, attributeFilter: ["disabled"] });
  }
  // What each of Gmail's states asks, and points at: the page's guide step that says it, and the
  // window's button, or for the verification the waiting mail's confirmation link.
  const GMAIL_STATES = {
    forward: { task: () => t("tour.press", { button: t("tour.gmail_add") }), point: { explained: GUIDE(2), control: '[data-tour="window-press"]' } },
    verify: { task: () => t("tour.ch2_gmail_verify_task"), point: { explained: GUIDE(3), control: CONFIRM } },
    filter: { task: () => t("tour.press", { button: t("tour.gmail_create_filter") }), point: { explained: GUIDE(4), control: '[data-tour="window-press"]' } },
    "forward-it": { task: () => t("tour.press", { button: t("tour.gmail_forward_it") }), point: { explained: GUIDE(4), control: '[data-tour="window-press"]' } },
  };

  // ---- Chapter 3: the AI tool (spec §6 tour, §4 simulated window) --------------------------------
  // The reader's own AI tool in a simulated window in the coach, the coach as high as it may be once
  // the chat starts (D2 of the tour's plan: the panel is the coach's column). Every state of the
  // window carries the `Demo screen` pill in its bar; before its first press one line says its
  // buttons connect and add nothing. Its screens are pressed through one at a time, each by its one
  // lit button, Cyris's own sign-in and consent in the words Cyris's screen uses (`oauth.*`,
  // hosted_oauth.js). The chat asks one question at a time, each answer lighting on the page the
  // items it cites; the last ends in a proposal of sources, `Yes, add them` or `Not now`, answered in the
  // window alone.
  const toolOf = (params) => (Object.hasOwn(TOOLS, params.get("tool")) ? params.get("tool") : Object.keys(TOOLS)[0]);
  // A tool as a sentence names it: `Another AI tool` is `your AI tool` there. A catalog spaces a name
  // from the words round it, as Traditional Chinese sets a Latin one (`連接 Claude`); a name that is
  // itself in Han characters takes no space beside Han (`連接你的 AI 工具`).
  const called = (tool) => (TOOLS[tool].called ?? TOOLS[tool].name)();
  const tight = (text) => text.replace(/(\p{Script=Han}) (?=\p{Script=Han})/gu, "$1");
  // Cyris as the page's own site bar draws it, its mark and its name.
  const brand = () => wordOf(".site-bar .brand-name");
  const brandMark = () => $(".site-bar .brand-mark")?.cloneNode(true);
  // What each screen asks to press, in the tool's words or Cyris's.
  const PRESS = {
    form: (tool) => (TOOLS[tool].add ?? (() => t("tour.ch3_add")))(),
    detected: () => t("tour.claude_add"),
    connector: () => t("tour.claude_connect"),
    consent: () => t("oauth.allow"),
  };
  // The window's frame: its bar names it and carries the pill; then its body; then its foot, what the
  // reader may press now, held at the coach's foot while what is above it scrolls.
  const simulated = (name, state, ...body) =>
    el("div", { class: "tour-window", "data-tour": "window", "data-state": state },
      el("div", { class: "tour-window-bar" },
        el("span", { class: "label", "data-tour": "window-name" }, name),
        el("span", { class: "pill", "data-tour": "window-pill" }, t("tour.simulated"))),
      ...body);
  const windowFoot = (...kids) => el("div", { class: "tour-window-foot", "data-tour": "window-foot" }, ...kids);
  const windowNote = () => el("p", { class: "small", "data-tour": "window-note" }, t("tour.ch3_note"));
  // Several fields typed in, one after another.
  const typeIn = (fields) =>
    sequence(fields.flatMap(([node, text]) => [...text].map((_, k) => [TYPE_MS, () => { node.textContent = text.slice(0, k + 1); }])));
  // The three named steps of connecting, the one the screen is in marked.
  function stepper(tool, screen) {
    const names = [...(TOOLS[tool].steps?.() ?? [TOOLS[tool].first(), t("oauth.allow")]), t("tour.ch3_linked")];
    const at = STEP_OF[screen];
    return el("ol", { class: "tour-steps", "aria-label": t("tour.ch3_steps") },
      names.map((name, i) => el("li", { class: i < at ? "done" : i === at ? "on" : null, "aria-current": i === at ? "step" : null },
        el("span", { class: "tour-steps-n" }, String(i + 1)),
        el("span", {}, name))));
  }
  function connectWindow(tool, screen) {
    const name = TOOLS[tool].name();
    const screens = TOOLS[tool].screens;
    const press = () => button(PRESS[screen](tool), "primary sm", () => {
      finish();
      go("ai-connect", { tool, screen: screens[screens.indexOf(screen) + 1] });
    }, "window-press");
    const url = `${location.origin}${MCP_PATH}`;
    const pair = (label) => {
      const value = el("span", { class: "tour-window-field", "data-tour": "window-field" });
      return [el("div", { class: "tour-window-pair" }, el("span", { class: "label" }, label), value), value];
    };
    const body = (...kids) => el("div", { class: "tour-window-body" }, ...kids);
    const toolWindow = name;
    if (screen === "form" || screen === "detected") {
      const [nameRow, nameValue] = pair(t("tour.ch3_name"));
      const [urlRow, urlValue] = pair(t("tour.ch3_url"));
      // Cyris's name and URL type themselves in on the form's first showing.
      if (screen === "form") typeIn([[nameValue, brand()], [urlValue, url]]);
      else [nameValue.textContent, urlValue.textContent] = [brand(), url];
      return simulated(toolWindow, screen,
        body(
          screen === "form" && windowNote(),
          el("p", { class: "label tour-window-head" }, (TOOLS[tool].first ?? (() => t("tour.ch3_form_title")))()),
          nameRow,
          urlRow,
          TOOLS[tool].auth && el("div", { class: "tour-window-row" }, el("span", { class: "label" }, t("tour.ch3_auth")), el("span", { class: "pill" }, TOOLS[tool].auth())),
          screen === "detected" && el("div", { class: "tour-window-row", "data-tour": "detected" },
            el("span", { class: "pill" }, t("tour.claude_detected")),
            el("span", { class: "small" }, t("tour.ch3_detected_field")))),
        windowFoot(press()));
    }
    if (screen === "connector") {
      return simulated(toolWindow, screen,
        body(el("div", { class: "tour-window-row tour-connector" }, brandMark(),
          el("span", { class: "tour-connector-name" }, el("b", {}, brand()), el("span", { class: "small" }, url)))),
        windowFoot(press()));
    }
    // Cyris's own screen: what the tool may do and may not, in Cyris's words, and who is signed in.
    // `Deny` is there, as it is on Cyris's screen; the demo asks for `Allow`.
    if (screen === "consent") {
      const deny = button(t("oauth.deny"), "secondary sm", () => {
        said = t("tour.ch3_deny_note", { allow: t("oauth.allow") });
        refresh();
      }, "window-deny");
      return simulated(t("tour.ch3_cyris_window"), screen,
        body(
          el("div", { class: "tour-window-brand" }, brandMark(), el("b", {}, brand())),
          el("p", { class: "tour-window-title", "data-tour": "consent-title" }, tight(t("oauth.title", { client: called(tool) }))),
          el("p", { class: "small" }, t("oauth.can")),
          el("p", { class: "small" }, t("oauth.cannot")),
          el("p", { class: "small" }, t("oauth.account", { email: DATA.reader_email ?? "" }))),
        windowFoot(press(), deny));
    }
    // The two linked: the wire fills from the tool to Cyris, and the window says it was a demo.
    const wire = el("i");
    play(wire, [{ transform: "scaleX(0)" }, { transform: "none" }], { duration: GLIDE_MS });
    return simulated(toolWindow, screen,
      body(
        el("div", { class: "tour-link", "data-tour": "link" },
          el("span", { class: "tour-node" }, name),
          el("span", { class: "tour-wire", "aria-hidden": "true" }, wire),
          el("span", { class: "tour-node" }, brandMark(), brand())),
        el("span", { class: "pill", "data-tour": "linked" }, t("tour.ch3_linked"))));
  }

  // A new screen is what its step is for: when the coach's body does not show all of it above the
  // window's foot (a phone's sheet), the body scrolls to the window, which then fills it (tour.css).
  function screenInView() {
    const body = $(".tour-body", coach);
    const frame = $('[data-tour="window"]', coach);
    const content = $(".tour-window-body", frame);
    const foot = $(".tour-window-foot", frame);
    if (!body || !content) return;
    const view = body.getBoundingClientRect();
    const end = foot?.getClientRects().length ? foot.getBoundingClientRect().top : view.bottom;
    const box = content.getBoundingClientRect();
    if (box.top >= view.top && box.bottom <= end) return;
    body.scrollTop += frame.getBoundingClientRect().top - view.top;
  }

  // The chat: its log, its foot, the questions asked, the items lit, and the proposal's answer, which
  // is kept here and nowhere else (no request, no store) for as long as the page lives.
  let chat = null;
  // The address says how many questions were asked, so a reload resumes; the answer to the proposal
  // is not in it.
  const remember = (extra) => history.replaceState(null, "", `${location.pathname}?${new URLSearchParams({ step, from, ...extra })}${location.hash}`);
  function openChat(tool, asked) {
    const log = el("div", { class: "tour-log", role: "log", "aria-live": "polite", "data-tour": "log", tabindex: "-1" });
    const foot = windowFoot();
    chat = { tool, asked: 0, log, foot, lit: [], proposed: false, decided: null, waiting: false };
    show(chapter3("ai-chat", {
      title: tight(t("tour.ch3_chat_title", { tool: called(tool) })),
      body: t("tour.ch3_chat_body"),
      task: t("tour.ch3_chat_task"),
      frame: simulated(TOOLS[tool].name(), "chat",
        el("div", { class: "tour-window-body" }, asked === 0 && windowNote(), log),
        foot),
      tall: true,
    }));
    // Reopened from its address: the questions asked so far are answered at once.
    for (const key of ASKS.slice(0, asked)) ask(key, true);
    if (!asked) offer();
  }
  // Each new line of the chat comes in at the foot of the log, which the coach's body scrolls to.
  function add(parent, node) {
    parent.append(node);
    appear(node, 8);
    const body = $(".tour-body", coach);
    body?.scrollTo?.({ top: body.scrollHeight, behavior: reduced.matches ? "instant" : "smooth" });
    return node;
  }
  // The pointer on the chat: the items lit, and what the foot offers to press. A Topics card's title
  // has the card beside it on its line, in the page's other column: the line comes in over it, from
  // above, through the cards' own top space.
  function aimChat() {
    if (step !== "ai-chat") return;
    aim = { explained: chat.lit.map(TOPIC_TITLE), control: $$("button", chat.foot).map((b) => `[data-tour="${b.dataset.tour}"]`), via: "above" };
  }
  // The items an answer cites lit on the page, in the Topics layer they are in, and kept in view.
  function light(topics) {
    if (step !== "ai-chat") return;
    chat.lit = topics;
    goLayer("topics");
    aimChat();
    keep(() => [sectionTag("topics"), ...topics.map((n) => $(TOPIC_TITLE(n)))]);
    refresh();
  }
  // What the foot offers now: the next question, or the proposal's two answers, or, once it is
  // answered, nothing, and the coach's one way on. The task line says which. Focus on what the foot
  // offered stays with the chat, never on the page's body: on what it offers next, or the card's one
  // way on; while an answer comes with nothing to press, on the chat's log, which it comes into and
  // the body keeps in view, and from which the next offer takes it back.
  function offer() {
    const { foot, log } = chat;
    const active = document.activeElement;
    const focused = !active || active === document.body || foot.contains(active) || (chat.waiting && active === log);
    const next = ASKS[chat.asked];
    const question = next && button(QUESTION[next](), "primary sm", () => ask(next), "ask");
    if (question) question.dataset.ask = next;
    const offered = question ? [question]
      : chat.proposed && !chat.decided ? [button(t("tour.ch3_agree"), "primary sm", () => decide(true), "agree"), button(t("tour.ch3_decline"), "secondary sm", () => decide(false), "decline")]
      : [];
    foot.replaceChildren(...offered);
    foot.hidden = !offered.length;
    task(next ? t("tour.ch3_chat_task") : offered.length ? t("tour.ch3_decide_task", { agree: t("tour.ch3_agree"), decline: t("tour.ch3_decline") }) : null);
    actions(chat.decided && { text: t("tour.ch3_done_next"), go: () => go("end"), hook: "next" });
    aimChat();
    chat.waiting = false;
    if (!focused) return;
    const to = offered[0] ?? $(".tour-actions .btn", coach);
    chat.waiting = !to;
    (to ?? log).focus({ preventScroll: true });
  }
  // A beat that adds `node` to `parent`.
  const sayIn = (parent) => (node) => [BEAT_MS, () => add(parent, node)];
  // The tool's call into Cyris, named by the MCP tool it uses.
  const used = (name) => el("p", { class: "tour-call", "data-call": name }, el("i", { "aria-hidden": "true" }), el("span", { class: "label" }, t("tour.ch3_used")), el("code", {}, name));
  const toolSays = () => el("div", { class: "tour-msg tour-answer" }, el("span", { class: "label" }, TOOLS[chat.tool].name()));
  // A cited item, pressed: lit on the page alone, and put in view.
  const cite = (n, why) => el("button", {
    type: "button",
    class: "tour-cite",
    "data-cite": `topic-${n + 1}`,
    onclick: (e) => {
      $$(".tour-cite", chat.log).forEach((other) => other.removeAttribute("aria-current"));
      e.currentTarget.setAttribute("aria-current", "true");
      light([n]);
    },
  }, el("b", {}, headingOf(`#topic-${n + 1}`)), el("span", { class: "small" }, why));
  function ask(key, instant = false) {
    finish();
    const words = DATA.ai_chat?.[key] ?? {};
    const about = key === "digest" ? null : DATA.ai_chat?.history?.topic ?? null;
    chat.asked = ASKS.indexOf(key) + 1;
    if (!instant) remember({ tool: chat.tool, asked: chat.asked });
    const question = QUESTION[key]();
    const typed = el("span", {});
    const bubble = el("div", { class: "tour-msg you", "data-tour": "asked" },
      about !== null && el("span", { class: "small" }, t("tour.ch3_about", { topic: headingOf(`#topic-${about + 1}`) })),
      typed);
    const answer = toolSays();
    answer.dataset.answer = key;
    const say = sayIn(answer);
    const beats = [[0, () => {
      add(chat.log, bubble);
      if (about !== null) light([about]);
    }]];
    [...question].forEach((_, k) => beats.push([TYPE_MS, () => { typed.textContent = question.slice(0, k + 1); }]));
    beats.push([BEAT_MS, () => add(chat.log, answer)], say(used(CALLS[key])), say(el("p", {}, words.lead ?? "")));
    if (key === "digest") {
      const cites = words.cites ?? [];
      beats.push(
        say(el("div", { class: "tour-cites" }, cites.map((c) => cite(c.topic, c.why)))),
        [0, () => light(cites.map((c) => c.topic))]);
    } else if (key === "history") {
      beats.push(...(words.rows ?? []).map((row) => say(el("div", { class: "tour-past" },
        el("span", { class: "label" }, row.issue), el("b", {}, row.title), el("span", { class: "small" }, row.source)))));
    } else {
      beats.push(
        ...(words.feeds ?? []).map((feed) => say(el("div", { class: "tour-past" }, el("b", {}, feed.name), el("span", { class: "small" }, feed.why)))),
        say(el("p", {}, words.ask ?? "")),
        [0, () => {
          chat.proposed = true;
          offer();
        }]);
    }
    // The next question is offered at once: pressing it ends this answer where it would end.
    offer();
    if (instant) beats.forEach(([, run]) => run());
    else sequence(beats);
  }
  // The proposal answered, in the window: `Yes, add them` adds in the demo only and says so; `Not now` adds
  // nothing and says that. Either is kept in `chat` alone; nothing is sent and nothing is stored.
  function decide(agreed) {
    if (chat.decided) return;
    finish();
    chat.decided = agreed ? "agree" : "decline";
    const reply = toolSays();
    reply.dataset.answer = chat.decided;
    const say = sayIn(reply);
    add(chat.log, el("div", { class: "tour-msg you", "data-tour": "replied" }, agreed ? t("tour.ch3_agree") : t("tour.ch3_decline")));
    offer();
    sequence([
      [BEAT_MS, () => add(chat.log, reply)],
      ...(agreed
        ? [say(used(ADD_CALL)), say(el("p", { "data-tour": "added" }, t("tour.ch3_added")))]
        : [say(el("p", { "data-tour": "declined" }, t("tour.ch3_declined")))]),
    ]);
  }

  // ---- The steps ---------------------------------------------------------------------------------
  // Each step: what it shows, what it points at (`point`: the selectors of what it explains and of
  // the controls that move it on, either left out, and `via`, the side the line comes in by), the scroll cue it shows, what it keeps in view,
  // the layer it asks the reader to stay on (`away`), and when it is done.
  // What a press on the page left to say under the task line: a vote on another card, or `Deny`.
  let said = "";
  // The decision pressed in the source dialog, which its close carries on.
  let decided = null;
  const STEPS = {
    welcome: {
      enter: () => show({
        label: t("tour.badge"),
        title: t("tour.welcome_title"),
        body: t("tour.welcome_body"),
        action: { text: t("tour.start"), go: () => go("stories"), hook: "start" },
      }),
    },
    // Each layer's step is moved on by the page's own move to the next layer: a scroll on past its
    // end, or up past its top, which the layers script counts as a pull (or its dock's buttons). Its
    // glow is on a real example; scrolling is the step's action, so it lights no control.
    stories: {
      enter: () => {
        goLayer("stories");
        show(chapter1("stories", { title: t("layer.stories"), body: t("tour.ch1_stories_body"), task: t("tour.ch1_stories_task") }));
      },
      point: { explained: "#story-1 .item-title a" },
      cue: "down",
      clear: () => [sectionTag("stories"), $("#story-1 .item-title a")],
      done: () => shownLayer() === "topics",
      then: "topics",
    },
    topics: {
      enter: () => {
        goLayer("topics");
        show(chapter1("topics", { title: t("layer.topics"), body: t("tour.ch1_topics_body"), task: t("tour.ch1_topics_task") }));
      },
      // A Topics card's title has the card beside it on its line: the line comes in over it, from
      // above, through the cards' top space, as chapter 3's does.
      point: { explained: `${OPENED} .topic-open`, via: "above" },
      cue: "down",
      clear: () => [sectionTag("topics"), $(`${OPENED} .topic-open`)],
      done: () => shownLayer() === "glance",
      then: "glance",
    },
    glance: {
      enter: () => {
        goLayer("glance");
        show(chapter1("glance", { title: t("layer.glance"), body: t("tour.ch1_glance_body"), task: t("tour.ch1_glance_task") }));
      },
      // The row's votes are on its title's line: the line comes in over them, from above.
      point: { explained: "#headline-1 .text a", via: "above" },
      cue: "up",
      clear: () => [sectionTag("glance"), $("#headline-1 .text a")],
      done: () => shownLayer() === "topics",
      then: "open",
    },
    // Moved on by opening a Topics card: its title is the control.
    open: {
      enter: () => {
        goLayer("topics");
        show(chapter1("open", { title: t("tour.ch1_open_title"), body: t("tour.ch1_open_body"), task: t("tour.ch1_open_task", { topic: headingOf(OPENED) }) }));
      },
      point: { control: `${OPENED} .topic-open`, via: "above" },
      drift: () => shownLayer() !== "topics" && t("tour.ch1_away"),
      clear: () => [sectionTag("topics"), $(`${OPENED} .topic-open`)],
      done: () => !!$(".topic-dialog[open]"),
      then: "dialog",
    },
    // The dialog is modal: the coach is under its backdrop, so the bar the tour put in the dialog
    // speaks. Its close is heard after the page's own, which gives focus back to the card; the vote
    // step then takes it. Reloaded with no dialog open, the dialog was closed: on to the vote.
    dialog: {
      // What the open step pointed at, hidden while the dialog is over it.
      point: { control: `${OPENED} .topic-open` },
      enter: () => {
        const open = $(".topic-dialog[open]");
        if (!open) return go("vote");
        open.addEventListener("close", () => step === "dialog" && go("vote"), { once: true });
      },
    },
    // Moved on by ↑ or ↓ on the named card, which opens the explainer: both are lit, each on itself,
    // and the line goes to ↑. A vote on another card is the page's own, and the note says which.
    vote: {
      enter: () => {
        goLayer("topics");
        show(chapter1("vote", { title: t("tour.ch1_vote_title"), body: t("tour.ch1_vote_body"), task: t("tour.ch1_vote_task", { topic: headingOf(VOTED) }) }));
      },
      // ↓ is beside ↑ on its line: the line comes in under it, from below.
      point: { explained: `${VOTED} .topic-open`, control: [`${VOTED} [data-vote="up"]`, `${VOTED} [data-vote="down"]`], via: "below" },
      drift: () => shownLayer() !== "topics" && t("tour.ch1_away"),
      clear: () => [$(`${VOTED} .topic-open`), $(`${VOTED} .vote-group`)],
    },
    // What the vote step pointed at, hidden while the explainer is over it.
    next: {
      point: { explained: `${VOTED} .topic-open`, control: [`${VOTED} [data-vote="up"]`, `${VOTED} [data-vote="down"]`], via: "below" },
      address: (params) => ({ vote: params.get("vote") === "down" ? "down" : "up" }),
      enter: ({ vote }) => openExplainer(vote),
    },
    done: {
      enter: () => {
        goLayer("topics");
        show({
          label: t("tour.ch1_label"),
          count: t("tour.chapter_done"),
          progress: 1,
          title: t("tour.ch1_done_title"),
          body: t("tour.ch1_done_body"),
          action: { text: t("tour.ch1_done_next"), go: () => go("nl-address"), hook: "next" },
        });
      },
    },
    // Chapter 2 on the demo settings page's Inbox: its address and Copy, the page's own; the
    // address the reader's own when they have one, which Copy gives them (ADR-0100).
    "nl-address": {
      page: "settings",
      enter: () => {
        openInbox();
        const body = OWN_ADDRESS ? t("tour.ch2_address_body_own") : t("tour.ch2_address_body");
        show(chapter2("nl-address", { title: t("tour.ch2_address_title"), body, task: t("tour.press", { button: wordOf("#inbox-copy") }) }));
      },
      point: { explained: "#inbox-address", control: "#inbox-copy" },
      drift: () => !inboxShown() && t("tour.ch2_away_inbox"),
      clear: () => [$("#inbox-address-line")],
    },
    // Gmail's side, one state at a time in the simulated window, while the page's guide is lit.
    "nl-gmail": {
      page: "settings",
      address: (params) => ({ gmail: GMAIL.includes(params.get("gmail")) ? params.get("gmail") : GMAIL[0] }),
      point: ({ gmail }) => GMAIL_STATES[gmail].point,
      enter: ({ gmail }) => {
        openInbox();
        // Reopened past Gmail's send, the mail is in Waiting mail again.
        if (GMAIL.indexOf(gmail) > 0) mailArrives();
        show(chapter2("nl-gmail", { title: t("tour.ch2_gmail_title"), body: t("tour.ch2_gmail_body"), task: GMAIL_STATES[gmail].task(), frame: gmailWindow(gmail) }));
      },
      drift: () => !inboxShown() && t("tour.ch2_away_inbox"),
      clear: () => {
        const { explained, control } = STEPS["nl-gmail"].point({ gmail: new URLSearchParams(location.search).get("gmail") });
        const pressed = $(control);
        const page = [$(explained), pressed?.closest("[data-confirm-block]")].filter((node) => node && !coach.contains(node));
        // The verification's link is the page's, drawn late once the mail is read: kept last even
        // before it is there, so the step waits for it and then puts it in view.
        return pressed && coach.contains(pressed) ? page : [...page, pressed];
      },
    },
    // The decision is the issue's (ADR-0050): the card says so and goes there.
    "nl-back": {
      page: "settings",
      enter: () => show({
        label: t("tour.ch2_label"),
        count: t("tour.step_count", { n: CH2.length, m: CH2.length }),
        progress: (CH2.length - 1) / CH2.length,
        title: t("tour.ch2_back_title"),
        body: t("tour.ch2_back_body"),
        action: { text: t("tour.ch2_back_next"), go: () => go("nl-source"), hook: "next" },
      }),
    },
    // The source the new sender's first mail made: a Features row, its mark the control.
    "nl-source": {
      enter: () => {
        goLayer("stories");
        const words = { mark: wordOf(MARK), keep: wordOf(DECISION("keep")), stop: wordOf(DECISION("stop")) };
        show(chapter2("nl-source", { title: words.mark, body: t("tour.ch2_source_body"), task: t("tour.ch2_source_task", words) }));
      },
      // The mark's ↗ and votes are beside it on its line: the line comes in under them, from below.
      point: { control: MARK, via: "below" },
      drift: () => shownLayer() !== "stories" && t("tour.ch2_away_stories"),
      clear: () => [sectionTag("stories"), $(MARK)?.closest(".featured-item")?.querySelector(".item-title"), $(MARK)],
      done: () => !!$("#source-dialog[open]"),
      then: "nl-dialog",
    },
    // The source dialog is modal: the bar the tour put in it speaks, and Keep and Stop are lit in it.
    // Its close is heard after the page's own: a decision ends the chapter, any other close goes
    // back a step. Reloaded with no dialog open: back to the mark.
    "nl-dialog": {
      point: { control: [DECISION("keep"), DECISION("stop")] },
      enter: () => {
        const open = $("#source-dialog[open]");
        if (!open) return go("nl-source");
        decided = null;
        open.addEventListener("close", () => {
          if (step === "nl-dialog") go(decided ? "nl-done" : "nl-source", decided ? { decision: decided } : {});
        }, { once: true });
      },
    },
    // The chapter's end keeps the mark in view, repainted Kept or Stopped by the page's own script.
    "nl-done": {
      address: (params) => ({ decision: params.get("decision") === "stop" ? "stop" : "keep" }),
      clear: () => [$(MARK)?.closest(".featured-item")?.querySelector(".item-title"), $(MARK)],
      enter: ({ decision }) => {
        goLayer("stories");
        show({
          label: t("tour.ch2_label"),
          count: t("tour.chapter_done"),
          progress: 1,
          title: t("tour.ch2_done_title"),
          body: decision === "stop" ? t("tour.ch2_done_stopped") : t("tour.ch2_done_kept"),
          action: from === "settings-inbox"
            ? { text: t("tour.end_back_settings"), go: leave, hook: "back" }
            : { text: t("tour.ch2_done_next"), go: () => go("ai-tool"), hook: "next" },
        });
      },
    },
    // Chapter 3 on the issue, in the coach: the tool picked from five, each lit.
    "ai-tool": {
      enter: () => show(chapter3("ai-tool", {
        title: t("tour.ch3_pick_title"),
        body: t("tour.ch3_pick_body"),
        task: t("tour.ch3_pick_task"),
        frame: el("div", { class: "tour-tools", role: "group", "aria-labelledby": "tour-title" },
          Object.keys(TOOLS).map((id) => el("button", {
            type: "button",
            class: "btn secondary",
            "data-tour": "tool",
            "data-tool": id,
            onclick: () => go("ai-connect", { tool: id, screen: TOOLS[id].screens[0] }),
          }, TOOLS[id].name()))),
      })),
      point: { control: Object.keys(TOOLS).map((id) => `[data-tour="tool"][data-tool="${id}"]`) },
    },
    // Its connecting, one screen at a time in the simulated window, each screen's one button lit; the
    // last, the two linked, says it was a demo and has one way on, to the chat.
    "ai-connect": {
      address: (params) => {
        const tool = toolOf(params);
        const screens = TOOLS[tool].screens;
        return { tool, screen: screens.includes(params.get("screen")) ? params.get("screen") : screens[0] };
      },
      point: ({ screen }) => (screen === "linked" ? null : { control: '[data-tour="window-press"]' }),
      enter: ({ tool, screen }) => {
        const linked = screen === "linked";
        show(chapter3("ai-connect", {
          title: tight(t("tour.ch3_connect_title", { tool: called(tool) })),
          aside: button(t("tour.ch3_change"), "secondary sm", () => go("ai-tool"), "change-tool"),
          body: linked ? t("tour.ch3_linked_body", { connect: t("tour.end_connect") })
            : TOOLS[tool].filled ? t("tour.ch3_connect_body_link") : t("tour.ch3_connect_body_paste"),
          task: !linked && t("tour.press", { button: PRESS[screen](tool) }),
          frame: el("div", { class: "tour-frame" }, stepper(tool, screen), connectWindow(tool, screen)),
          action: linked && { text: t("tour.ch3_linked_next"), go: () => go("ai-chat", { tool, asked: 0 }), hook: "next" },
          tall: "phone",
        }));
        screenInView();
      },
    },
    // Its chat: the page shows Topics, where the answers' items are; the pointer is the chat's own.
    "ai-chat": {
      address: (params) => ({ tool: toolOf(params), asked: Math.min(ASKS.length, Math.max(0, Number.parseInt(params.get("asked"), 10) || 0)) }),
      enter: ({ tool, asked }) => {
        goLayer("topics");
        openChat(tool, asked);
      },
      drift: () => chat?.lit.length > 0 && shownLayer() !== "topics" && t("tour.ch1_away"),
    },
    // The end: back where the tour was opened, the one primary, and the reader's own AI tools
    // settings, where a tool really connects. The tour cannot know whether the first issue is made,
    // so the waiting page is the way back, which offers it once it is (ADR-0096).
    // Replayed from the AI tools category, its way back is already there, so no second link.
    end: {
      enter: () => show({
        label: t("tour.badge"),
        title: t("tour.end_title"),
        body: SETTINGS_FROMS.includes(from) ? t("tour.end_body_settings") : t("tour.end_body"),
        action: {
          text: SETTINGS_FROMS.includes(from) ? t("tour.end_back_settings") : t("tour.end_back"),
          go: leave,
          hook: "back",
          second: from === "settings-ai-tools" ? null : { text: t("tour.end_connect"), href: AI_TOOLS, hook: "connect" },
        },
      }),
    },
  };

  // The note under the task line: the page has left the layer or the category the step needs, or a
  // vote went to another card.
  function refresh() {
    if (!note?.isConnected) return;
    const text = STEPS[step]?.drift?.() || said;
    if (note.textContent === text && note.hidden === !text) return;
    note.textContent = text;
    note.hidden = !text;
    if (text) appear(note, 6);
    measure();
  }

  // `extra`: what else the step's address holds: the vote the explainer shows, Gmail's state, the
  // source's decision. A step on the other demo page is reached by going there, at its address.
  function go(name, extra = {}) {
    const address = new URLSearchParams({ step: name, from, ...extra });
    const page = STEPS[name].page ?? "digest";
    if (page !== PAGE) {
      step = null;
      aim = null;
      location.assign(`${PAGES[page]}?${address}${page === "settings" ? `#${INBOX}` : ""}`);
      return;
    }
    step = name;
    cue?.remove();
    cue = null;
    said = "";
    history.replaceState(null, "", `${location.pathname}?${address}${location.hash}`);
    const point = STEPS[name].point;
    aim = (typeof point === "function" ? point(extra) : point) ?? null;
    kept = null;
    STEPS[name].enter(extra);
    // A step that moved straight on as it entered has nothing more to set up.
    if (step !== name) return;
    if (STEPS[name].cue) scrollCue(STEPS[name].cue);
    if (STEPS[name].clear) keep(STEPS[name].clear);
    refresh();
  }

  // The bar the tour puts inside each topic dialog, the one surface a modal leaves live (at 390px the
  // whole screen): the Demo pill, one line, and `Back`, which closes the dialog by its own close and
  // so returns to the tour. Leaving the tour is not offered there; Esc too closes only the dialog.
  const dialogBar = (dialog, line, close) =>
    el("div", { class: "tour-dialog-bar", "data-tour": "dialog-bar" },
      el("span", { class: "pill" }, t("tour.badge")),
      el("span", { class: "small" }, line),
      button(t("tour.back"), "primary sm", () => $(close, dialog).click(), "dialog-back"));
  for (const dialog of $$("dialog.topic-dialog")) {
    dialog.insertBefore(dialogBar(dialog, t("tour.ch1_dialog_line"), ".topic-dialog-close"), $(".topic-dialog-pull", dialog));
  }
  // The source dialog's bar names its two decisions, as the dialog words them.
  const sourceDialog = $("#source-dialog");
  sourceDialog?.append(dialogBar(sourceDialog, t("tour.ch2_dialog_line", { keep: wordOf(DECISION("keep")), stop: wordOf(DECISION("stop")) }), ".source-dialog-close"));
  // Keep or Stop pressed: the page's own script closes the dialog and sends the decision to the
  // stand-in; the close then ends the chapter with it.
  document.addEventListener("click", (e) => {
    const pressed = e.target.closest?.("#source-dialog [data-decision]");
    if (pressed && step === "nl-dialog") decided = pressed.dataset.decision === "stop" ? "stop" : "keep";
  }, true);
  // Copy is the page's own; once it has done its job, the chapter moves on.
  document.addEventListener("click", (e) => {
    if (step === "nl-address" && e.target.closest?.("#inbox-copy")) go("nl-gmail", { gmail: GMAIL[0] });
  });
  // A link in a waiting mail opens nothing in any way: the page draws it from mailView's output,
  // and the tour takes its address off as it is drawn, keeping its words, so no click,
  // middle-click, menu or drag has anywhere to go (ADR-0098). It stays a link to press, by pointer
  // or by Enter: the confirmation link, at the step that asks for it, moves the chapter on; any
  // other says a demo link opens nothing.
  const MAIL_LINK = "#inbox-mail a";
  const inert = () => {
    for (const link of $$(`${MAIL_LINK}[href]`)) {
      link.removeAttribute("href");
      link.setAttribute("role", "link");
      link.setAttribute("tabindex", "0");
    }
  };
  const mail = $("#inbox-mail");
  if (mail) new MutationObserver(inert).observe(mail, { childList: true, subtree: true });
  inert();
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.(MAIL_LINK);
    if (!link) return;
    e.preventDefault();
    const gmail = new URLSearchParams(location.search).get("gmail");
    if (step === "nl-gmail" && gmail === "verify" && link === $(CONFIRM)) go("nl-gmail", { gmail: "filter" });
    else toast(link);
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches?.(MAIL_LINK)) return;
    e.preventDefault();
    e.target.click();
  });

  // A vote. The page's own script, which listened first, has already sent it to the stand-in; on
  // the vote step the named card's ↑ or ↓ opens the explainer, and another card's says which to press.
  document.addEventListener("click", (e) => {
    const pressed = e.target.closest?.("[data-vote]");
    if (!pressed || step !== "vote") return;
    if (pressed.closest(".vote-group")?.dataset.urls !== $(`${VOTED} .vote-group`)?.dataset.urls) {
      said = t("tour.ch1_vote_other", { topic: headingOf(VOTED) });
      refresh();
      return;
    }
    go("next", { vote: pressed.dataset.vote });
  });

  // A demo link opens nothing, and says so: over the page, or in the open dialog it was pressed in,
  // which is the only surface a modal leaves in view.
  let toastTimer = null;
  function toast(link) {
    $(".tour-toast")?.remove();
    const line = el("p", { class: "small tour-toast", role: "status", "data-tour": "toast" }, t("tour.inert_link"));
    (link.closest("dialog[open]") ?? document.body).append(line);
    appear(line, 6);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => line.remove(), TOAST_MS);
  }
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.('a[href="#"]');
    if (!link) return;
    e.preventDefault();
    toast(link);
  }, true);

  // Esc leaves the tour, but in an open dialog it is the dialog's: it closes that alone. The
  // explainer takes its own keys; one pressed while nothing in it has focus closes it too.
  addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.ctrlKey || e.metaKey || e.altKey || $("dialog[open]")) return;
    e.preventDefault();
    if (explainer) closeExplainer();
    else leave();
  });
  // A layer shown or a dialog opened: the step the page's change completes moves on; otherwise its
  // note may change.
  new MutationObserver(() => {
    const current = STEPS[step];
    if (current?.done?.()) return go(current.then);
    refresh();
    // A target the page draws late is put in view once it is.
    if (kept && late) clear(kept);
  }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden", "open"] });
  addEventListener("resize", measure);

  root.classList.add("tour-room");
  root.dataset.tourPage = PAGE;
  document.body.append(pointer);
  const first = Object.hasOwn(STEPS, params.get("step")) ? params.get("step") : PAGE === "settings" ? "nl-address" : "welcome";
  go(first, STEPS[first].address?.(params) ?? {});
  requestAnimationFrame(frame);
  // The page's type comes in after the first layout and moves what a step put in view.
  document.fonts?.ready.then(() => kept && clear(kept));
}
