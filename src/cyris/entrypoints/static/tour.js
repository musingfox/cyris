// The tour over the demo pages (UI spec §6 tour, §4 coach; ADR-0093). The build adds it to the demo
// issue alone (src/cyris/entrypoints/tour_pages.py); no template names it, so no issue a run wrote
// carries it. The step is in the address, `?step=<id>&from=wait|settings`, so a reload resumes and
// nothing is stored. Leaving, or the end card's one button, goes back where the tour was opened:
// the waiting page, marked `?from=tour` so that it offers the first issue once it is made rather
// than opening it (ADR-0096), or the settings page.
// The tour itself reads nothing of the reader's: it never asks for the first issue.
//
// SKELETON: chapter 1 is its first step only, and chapters 2 and 3 and the end are stand-in cards
// (the `tour.*_stub_*` keys), each replaced by a later milestone of the tour's plan; the coach is
// plain, with no pointer and no motion yet.
import { t } from "./i18n.js";

const $ = (selector, root = document) => root.querySelector(selector);
const root = document.documentElement;

// Where the tour goes back to, by the `from` it was opened with; the waiting page when it names none.
const BACK = {
  wait: "/onboarding?from=tour#first-issue",
  settings: "/settings",
};
const DEFAULT_FROM = "wait";
// How long a demo link's line stays. Nothing waits on it.
// grade A: long enough to read one short sentence; the toast is a courtesy.
const TOAST_MS = 2600;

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
const button = (text, kind, onclick, hook) =>
  el("button", { type: "button", class: `btn ${kind}`, onclick, "data-tour": hook }, text);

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

  function show({ label, progress = null, title, body, task, action }) {
    const heading = el("h2", { class: "tour-title", tabindex: "-1", id: "tour-title" }, title);
    const bar = el("i");
    if (progress !== null) bar.style.width = `${progress * 100}%`;
    coach.replaceChildren(
      el("div", { class: "tour-head" },
        el("span", { class: "label" }, label),
        button(t("tour.leave"), "secondary sm", leave, "leave")),
      el("div", { class: "tour-progress", "aria-hidden": "true", hidden: progress === null }, bar),
      el("div", { class: "tour-body" },
        heading,
        body && el("p", { class: "small tour-text" }, body),
        task && el("p", { class: "small tour-task", "data-tour": "task" }, task)),
      // A card that only informs has one button, which says where it goes; a step that asks the
      // reader to do something on the page has none: doing it moves on.
      el("div", { class: "tour-actions" }, action && button(action.text, "primary", action.go, action.hook)));
    coach.setAttribute("aria-labelledby", "tour-title");
    if (!coach.isConnected) document.body.append(coach);
    measure();
    heading.focus({ preventScroll: true });
  }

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
    // script counts as a pull, or its dock's Skip.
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
  }

  // A demo link opens nothing, and says so.
  let toastTimer = null;
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.('a[href="#"]');
    if (!link) return;
    e.preventDefault();
    $(".tour-toast")?.remove();
    const line = el("p", { class: "small tour-toast", role: "status", "data-tour": "toast" }, t("tour.inert_link"));
    document.body.append(line);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => line.remove(), TOAST_MS);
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
  go(Object.hasOwn(STEPS, params.get("step")) ? params.get("step") : "welcome");
}
