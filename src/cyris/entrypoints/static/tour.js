// The tour over the demo pages (UI spec §6 tour, §4 coach and tour pointer; ADR-0093). The build adds
// it to the demo issue alone (src/cyris/entrypoints/tour_pages.py); no template names it, so no issue
// a run wrote carries it. The step is in the address, `?step=<id>&from=wait|settings`, so a reload
// resumes and nothing is stored. Leaving, or the end card's one button, goes back where the tour was
// opened: the waiting page, marked `?from=tour` so that it offers the first issue once it is made
// rather than opening it (ADR-0096), or the settings page.
// The tour itself reads nothing of the reader's: it never asks for the first issue.
//
// SKELETON: chapter 1 is its first step only, and chapters 2 and 3 and the end are stand-in cards
// (the `tour.*_stub_*` keys), each replaced by a later milestone of the tour's plan.
import { t } from "./i18n.js";
import { DOT_R, GAP, endBox, glowBox, overlaps, pathOf, route } from "./tour_route.js";

const $ = (selector, root = document) => root.querySelector(selector);
const root = document.documentElement;
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
// The spec's one breakpoint (§2): below it the coach is a sheet across the window's foot.
const phone = matchMedia("(max-width: 720px)");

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
// three lengths; a new glow's one breath takes BREATH_MS.
const EASE = "cubic-bezier(.2, .8, .2, 1)";
const QUICK_MS = 200;
const MOVE_MS = 450;
const GLIDE_MS = 650;
const BREATH_MS = 2400;
// How far clear of the site bar, the dock and the sheet a step keeps its target: the page's --s-4.
const CLEAR = 16;

const el = (tag, props = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...kids.filter((kid) => kid != null && kid !== false));
  return node;
};
const svg = (tag, attrs = {}) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};
const button = (text, kind, onclick, hook) =>
  el("button", { type: "button", class: `btn ${kind}`, onclick, "data-tour": hook }, text);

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

export function startTour() {
  const params = new URLSearchParams(location.search);
  const from = Object.hasOwn(BACK, params.get("from")) ? params.get("from") : DEFAULT_FROM;
  let step = null;

  const leave = () => location.assign(BACK[from]);

  // The coach (spec §4 coach): one region, its head with the chapter and `Leave tour`, the line of
  // how far the chapter has gone, the step's title, one sentence, the task line and the actions.
  const coach = el("section", { class: "tour-coach", role: "region", "aria-label": t("tour.region"), "data-tour": "coach" });
  // A wheel or a touch on the card scrolls the card: the layers script listens on the window and
  // would take it for a pull at the layer's edge.
  for (const type of ["wheel", "touchstart", "touchmove"]) coach.addEventListener(type, (e) => e.stopPropagation(), { passive: true });
  const measure = () => root.style.setProperty("--tour-coach-h", `${coach.offsetHeight}px`);
  let progressShown = 0;

  function show({ label, progress = null, title, body, task, action }) {
    const fresh = !coach.isConnected;
    const heading = el("h2", { class: "tour-title", tabindex: "-1", id: "tour-title" }, title);
    const bar = el("i");
    const parts = [
      heading,
      body && el("p", { class: "small tour-text" }, body),
      task && el("p", { class: "small tour-task", "data-tour": "task" }, task),
    ].filter(Boolean);
    coach.replaceChildren(
      el("div", { class: "tour-head" },
        el("span", { class: "label" }, label),
        button(t("tour.leave"), "secondary sm", leave, "leave")),
      el("div", { class: "tour-progress", "aria-hidden": "true", hidden: progress === null }, bar),
      el("div", { class: "tour-body" }, ...parts),
      // A card that only informs has one button, which says where it goes; a step that asks the
      // reader to do something on the page has none: doing it moves on.
      el("div", { class: "tour-actions" }, action && button(action.text, "primary", action.go, action.hook)));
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

  // ---- The pointer (spec §4 tour pointer) --------------------------------------------------------
  // A soft glow on exactly the element a step names, in that element's own shape, and one line from
  // the coach's edge into the glow. Placed every frame, so it follows scroll, resize and a layer
  // switch; it takes no pointer events and hides while a dialog is open.
  const glows = {
    explained: el("div", { class: "tour-glow tour-glow-explained", "data-tour": "glow-explained" }),
    control: el("div", { class: "tour-glow tour-glow-control", "data-tour": "glow-control" }),
  };
  // Drawn along its length from the coach: the path is one unit long, so a dash of one, offset from
  // one to none, draws it out whatever its route.
  const line = svg("path", { class: "tour-line", "data-tour": "line", pathLength: "1", "stroke-dasharray": "1" });
  const dot = svg("circle", { class: "tour-line-end", "data-tour": "line-end", r: DOT_R });
  const lineSvg = svg("svg", { class: "tour-line-svg", focusable: "false" });
  lineSvg.append(line, dot);
  const pointer = el("div", { class: "tour-pointer", "aria-hidden": "true", "data-tour": "pointer" }, glows.explained, glows.control, lineSvg);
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
  const pointable = (target) => {
    if (!target || !target.getClientRects().length || coach.contains(target)) return false;
    const r = target.getBoundingClientRect();
    const view = visibleBox();
    return r.top >= view.top && r.bottom <= view.bottom && !overlaps(glowBox(r), coach.getBoundingClientRect());
  };
  // One glow on `target`: its box with the gap all round, at its own corners grown by the gap, so it
  // keeps the target's shape, lit on and just round the target and fading outward (tour.css). A new
  // target eases in and breathes once.
  const radius = (value, box) => (value.endsWith("%") ? (parseFloat(value) / 100) * Math.min(box.width, box.height) : parseFloat(value) || 0);
  function place(glow, target) {
    shownAs(glow, !!target);
    if (!target) {
      glow.tourTarget = null;
      return;
    }
    const r = target.getBoundingClientRect();
    const b = glowBox(r);
    const style = getComputedStyle(target);
    const corners = ["borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius"]
      .map((corner) => `${radius(style[corner], r) + GAP}px`).join(" ");
    const set = { width: `${b.right - b.left}px`, height: `${b.bottom - b.top}px`, transform: `translate(${b.left}px, ${b.top}px)`, borderRadius: corners };
    for (const [key, value] of Object.entries(set)) if (glow.style[key] !== value) glow.style[key] = value;
    if (glow.tourTarget !== target) {
      glow.tourTarget = target;
      play(glow, [{ opacity: 0 }, { opacity: 1, offset: 0.25 }, { opacity: 0.65, offset: 0.6 }, { opacity: 1 }], { duration: BREATH_MS });
    }
  }
  // The line from the coach into `target`'s glow, its dot in the light clear of the target's text.
  // A new target's line draws out from the coach and its dot comes as it arrives.
  function drawLine(target) {
    const card = coach.getBoundingClientRect();
    const corner = parseFloat(getComputedStyle(coach).borderTopLeftRadius) || 0;
    const points = target && route({ left: card.left, top: card.top, right: card.right, bottom: card.bottom, radius: corner }, endBox(target.getBoundingClientRect()));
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
  let aim = null;
  function frame() {
    const open = !!$("dialog[open]");
    const resolve = (selector) => (selector && !open ? $(selector) : null);
    const control = resolve(aim?.control);
    const explained = resolve(aim?.explained);
    const lit = { control: pointable(control) ? control : null, explained: pointable(explained) ? explained : null };
    // One element that is both takes the control's glow alone.
    place(glows.control, lit.control);
    place(glows.explained, lit.explained !== lit.control ? lit.explained : null);
    drawLine(lit.explained ?? lit.control);
    requestAnimationFrame(frame);
  }

  // A step puts its target in the page's view, clear of the coach (on a phone, above the sheet) and
  // with the layer's heading when both fit, and keeps it there through the page's own layout changes
  // until the reader scrolls.
  let kept = null;
  const keep = (nodes) => {
    kept = nodes;
    requestAnimationFrame(() => clear(kept));
  };
  function clear(nodes) {
    const shown = nodes?.().filter((node) => node?.getClientRects().length);
    if (!shown?.length) return;
    const boxes = shown.map((node) => node.getBoundingClientRect());
    const target = boxes[boxes.length - 1];
    const view = visibleBox();
    // Where the coach is laid out, not where its entrance has it this frame.
    const bottom = (phone.matches ? coach.offsetTop : view.bottom) - CLEAR;
    const top = view.top + CLEAR;
    if (target.top >= top && target.bottom <= bottom) return;
    const first = Math.min(...boxes.map((b) => b.top));
    const from = target.bottom - first <= bottom - top ? first : target.top;
    scrollBy({ top: from - top, behavior: reduced.matches ? "instant" : "smooth" });
  }
  for (const type of ["wheel", "touchmove", "keydown"]) addEventListener(type, () => { kept = null; }, { capture: true, passive: true });
  addEventListener("resize", () => kept && clear(kept));

  // Each step: what it shows, what it points at (`point`: the selectors of what it explains and of
  // the control that moves it on, either left out), and when it is done.
  const STEPS = {
    welcome: {
      enter: () => show({
        label: t("tour.badge"),
        title: t("tour.welcome_title"),
        body: t("tour.welcome_body"),
        action: { text: t("tour.start"), go: () => go("stories"), hook: "start" },
      }),
    },
    // Moved on by the page's own move to Topics: a scroll on past the layer's end, which the layers
    // script counts as a pull, or its dock's Skip. Its glow is on a real example, the first
    // feature's title; scrolling is the step's action, so it lights no control.
    stories: {
      enter: () => {
        goLayer("stories");
        show({
          label: t("tour.ch1_label"),
          progress: 0,
          title: t("layer.stories"),
          body: t("tour.ch1_stories_body"),
          task: t("tour.ch1_stories_task"),
        });
      },
      point: { explained: "#story-1 .item-title a" },
      clear: () => [$('main > [data-layer="stories"] .section-tag'), $("#story-1 .item-title a")],
      done: () => shownLayer() === "topics",
      then: "newsletters",
    },
    newsletters: {
      enter: () => show({
        label: t("tour.ch2_label"),
        title: t("tour.ch2_stub_title"),
        body: t("tour.stub_body"),
        action: { text: t("tour.ch2_stub_next"), go: () => go("tools"), hook: "next" },
      }),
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

  function go(name) {
    step = name;
    const address = new URLSearchParams({ step: name, from });
    history.replaceState(null, "", `${location.pathname}?${address}${location.hash}`);
    STEPS[name].enter();
    aim = STEPS[name].point ?? null;
    kept = null;
    if (STEPS[name].clear) keep(STEPS[name].clear);
  }

  // A demo link opens nothing, and says so.
  let toastTimer = null;
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.('a[href="#"]');
    if (!link) return;
    e.preventDefault();
    $(".tour-toast")?.remove();
    const toast = el("p", { class: "small tour-toast", role: "status", "data-tour": "toast" }, t("tour.inert_link"));
    document.body.append(toast);
    appear(toast, 6);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.remove(), TOAST_MS);
  }, true);

  // Esc leaves the tour, but in an open dialog it is the dialog's: it closes that alone.
  addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.ctrlKey || e.metaKey || e.altKey || $("dialog[open]")) return;
    e.preventDefault();
    leave();
  });
  // A layer shown or a dialog opened: the step the page's change completes moves on.
  new MutationObserver(() => {
    const current = STEPS[step];
    if (current?.done?.()) go(current.then);
  }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden", "open"] });
  addEventListener("resize", measure);

  root.classList.add("tour-room");
  document.body.append(pointer);
  go(Object.hasOwn(STEPS, params.get("step")) ? params.get("step") : "welcome");
  requestAnimationFrame(frame);
  // The page's type comes in after the first layout and moves what a step put in view.
  document.fonts?.ready.then(() => kept && clear(kept));
}
