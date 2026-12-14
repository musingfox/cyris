// The tour over the demo pages (UI spec §6 tour, §4 coach, tour pointer, simulated window and
// next-issue explainer; ADR-0093). The build adds it to the demo issue and the demo settings page
// alone (src/cyris/entrypoints/tour_pages.py); no template names it, so no page a run wrote or the
// reader's own settings page carries it. The step is in the address,
// `?step=<id>&from=wait|settings`, so a reload resumes and nothing is stored, and a step on the other
// page is reached by going there. Leaving, or the end card's one button, goes back where the tour
// was opened: the waiting page, marked `?from=tour` so that it offers the first issue once it is
// made rather than opening it (ADR-0096), or the settings page. The tour itself reads nothing of the
// reader's: it never asks for the first issue.
//
// Chapter 1 teaches the issue with the issue itself: its layers, moved through by scrolling past
// their edges, a Topics card opened, and a vote, whose effect on the next issue the explainer
// replays. Chapter 2 teaches forwarding newsletters on the demo settings page's Inbox, with Gmail's
// side in a simulated window in the coach, then the source a new sender's first mail makes, decided
// on the issue (ADR-0050). SKELETON: chapter 3 and the end are stand-in cards (the `tour.*_stub_*`
// keys), each replaced by a later milestone of the tour's plan.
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
const BACK = {
  wait: "/onboarding?from=tour#first-issue",
  settings: "/settings",
};
const DEFAULT_FROM = "wait";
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
// What the build put in the page: which page it is, and on the issue the invented next issue the
// explainer replays, on the settings page the demo address and the new sender.
const DATA = JSON.parse(document.getElementById("tour-data")?.textContent || "{}");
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
  const measure = () => root.style.setProperty("--tour-coach-h", `${coach.offsetHeight}px`);
  let progressShown = 0;
  let note = null;

  function show({ label, count = null, progress = null, title, body, task, action, frame = null }) {
    const fresh = !coach.isConnected;
    const heading = el("h2", { class: "tour-title", tabindex: "-1", id: "tour-title" }, title);
    const bar = el("i");
    note = el("p", { class: "small tour-note", role: "status", "data-tour": "note", hidden: true });
    const parts = [
      heading,
      body && el("p", { class: "small tour-text" }, body),
      task && el("p", { class: "small tour-task", "data-tour": "task" }, task),
      frame,
    ].filter(Boolean);
    coach.replaceChildren(
      el("div", { class: "tour-head" },
        el("span", { class: "label" }, label),
        count && el("span", { class: "label tour-count", "data-tour": "count" }, count),
        button(t("tour.leave"), "secondary sm", leave, "leave")),
      el("div", { class: "tour-progress", "aria-hidden": "true", hidden: progress === null }, bar),
      el("div", { class: "tour-body" }, ...parts, note),
      // A card that only informs has one button, which says where it goes; a step that asks the
      // reader to do something on the page has none: doing it moves on.
      el("div", { class: "tour-actions" }, action && button(action.text, "primary", action.go, action.hook, true)));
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
    else parts.forEach((part) => appear(part, 6));
    measure();
    heading.focus({ preventScroll: true });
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

  // ---- The pointer (spec §4 tour pointer) --------------------------------------------------------
  // A soft glow on exactly each element a step names, in that element's own shape, and one line from
  // the coach's edge into a glow. Placed every frame, so it follows scroll, resize and a layer
  // switch; it takes no pointer events and hides while a dialog or the explainer is open.
  const glows = {
    explained: el("div", { class: "tour-glow tour-glow-explained", "data-tour": "glow-explained" }),
    controls: [],
  };
  // Drawn along its length from the coach: the path is one unit long, so a dash of one, offset from
  // one to none, draws it out whatever its route.
  const line = svg("path", { class: "tour-line", "data-tour": "line", pathLength: "1", "stroke-dasharray": "1" });
  const dot = svg("circle", { class: "tour-line-end", "data-tour": "line-end", r: DOT_R });
  const lineSvg = svg("svg", { class: "tour-line-svg", focusable: "false" });
  lineSvg.append(line, dot);
  const pointer = el("div", { class: "tour-pointer", "aria-hidden": "true", "data-tour": "pointer" }, glows.explained, lineSvg);
  // The control glows, one per control the step names, each on its own control.
  const controlGlow = (i) => {
    if (!glows.controls[i]) {
      glows.controls[i] = el("div", { class: "tour-glow tour-glow-control", "data-tour": "glow-control" });
      pointer.insertBefore(glows.controls[i], lineSvg);
    }
    return glows.controls[i];
  };
  controlGlow(0);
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
  // its line, so two glows side by side (↑ and its ↓) never overlap into one round their group.
  function apart(node, others) {
    if (!node) return GAP;
    const r = node.getBoundingClientRect();
    let gap = GAP;
    for (const other of others) {
      if (!other || other === node) continue;
      const o = other.getBoundingClientRect();
      if (o.top >= r.bottom || r.top >= o.bottom) continue;
      const space = Math.max(o.left - r.right, r.left - o.right);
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
    const explained = lit(aim?.explained);
    controls.forEach((node, i) => place(controlGlow(i), node, apart(node, controls)));
    glows.controls.slice(controls.length).forEach((glow) => place(glow, null));
    // One element that is both takes the control's glow alone.
    place(glows.explained, controls.includes(explained) ? null : explained);
    // The line goes into the first control lit on the page, the one the task names first, or else
    // into what the step explains: a control in the coach is lit where it is, with no line to it.
    drawLine(modal ? null : controls.find((node) => node && !coach.contains(node)) ?? explained, aim?.via);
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
        typed(address, DATA.inbox_address ?? "", () => {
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
      body.append(field(DATA.inbox_address ?? ""), press(t("tour.gmail_forward_it"), () => go("nl-back")));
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

  // ---- The steps ---------------------------------------------------------------------------------
  // Each step: what it shows, what it points at (`point`: the selectors of what it explains and of
  // the controls that move it on, either left out, and `via`, the side the line comes in by), the scroll cue it shows, what it keeps in view,
  // the layer it asks the reader to stay on (`away`), and when it is done.
  let voteNote = "";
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
      point: { explained: `${OPENED} .topic-open` },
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
      point: { control: `${OPENED} .topic-open` },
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
    // Chapter 2 on the demo settings page's Inbox: its address and Copy, the page's own.
    "nl-address": {
      page: "settings",
      enter: () => {
        openInbox();
        show(chapter2("nl-address", { title: t("tour.ch2_address_title"), body: t("tour.ch2_address_body"), task: t("tour.press", { button: wordOf("#inbox-copy") }) }));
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
        return [$(explained), pressed?.closest("[data-confirm-block]"), pressed].filter((node) => node && !coach.contains(node));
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
          action: { text: t("tour.ch2_done_next"), go: () => go("tools"), hook: "next" },
        });
      },
    },
    tools: {
      enter: () => show({
        label: t("tour.ch3_label"),
        title: t("tour.ch3_stub_title"),
        body: t("tour.stub_body"),
        action: { text: t("tour.ch3_stub_next"), go: () => go("end"), hook: "next" },
      }),
    },
    end: {
      enter: () => show({
        label: t("tour.badge"),
        title: t("tour.end_title"),
        body: t("tour.end_body"),
        action: { text: from === "settings" ? t("tour.end_back_settings") : t("tour.end_back"), go: leave, hook: "back" },
      }),
    },
  };

  // The note under the task line: the page has left the layer or the category the step needs, or a
  // vote went to another card.
  function refresh() {
    if (!note?.isConnected) return;
    const text = STEPS[step]?.drift?.() || voteNote;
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
    voteNote = "";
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
      voteNote = t("tour.ch1_vote_other", { topic: headingOf(VOTED) });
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
