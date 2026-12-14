// @vitest-environment jsdom
// The tour's chapter 1 walked in jsdom over the demo page the build drew (ADR-0093; UI spec §6 tour,
// §4 coach, tour pointer and next-issue explainer). The page is the one tour.build.json serves, its
// own inline scripts run in it, and the tour is src/cyris/entrypoints/static/tour.js, so a template
// change that moves a selector the tour names fails here, in CI, not only in the reviewer's
// Chromium probe (scripts/tour_probe.py). jsdom lays nothing out: a stand-in layout below gives every
// drawn element a box, the coach its own, so the pointer has something to light.
import { beforeAll, describe, expect, it, vi } from "vitest";
import TOUR from "../src/tour.build.json" with { type: "json" };
import SHARED from "../src/shared_settings.build.json" with { type: "json" };

const STATIC = "../../../src/cyris/entrypoints/static/";
const PAGE = TOUR.pages.en;
const FILES = { ...SHARED.files, ...TOUR.files };
const CATALOG = JSON.parse(FILES["/static/i18n/en.json"].body);
const word = (key) => CATALOG[key].text;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

// What jsdom lacks and the page and the tour call: a modal dialog, whose close is heard a task later
// as a browser's is; media queries, the reader asking for less motion and a wide window; and the
// window's scrolling, which jsdom does not do.
HTMLDialogElement.prototype.showModal = function showModal() {
  this.setAttribute("open", "");
};
HTMLDialogElement.prototype.close = function close() {
  if (!this.hasAttribute("open")) return;
  this.removeAttribute("open");
  setTimeout(() => this.dispatchEvent(new Event("close")), 0);
};
window.matchMedia = (query) => ({
  matches: query.includes("prefers-reduced-motion: reduce"),
  media: query,
  addEventListener() {},
  removeEventListener() {},
});
window.scrollBy = () => {};
window.scrollTo = () => {};

// The stand-in layout: an element is drawn unless it or an ancestor is hidden, shut in a closed
// dialog or set not to display. The site bar is the window's top, the dock its foot, the coach a
// card bottom right; anything else drawn is one box in the page between them.
const BOXES = {
  coach: { left: 1000, top: 400, right: 1400, bottom: 700 },
  bar: { left: 0, top: 0, right: 1000, bottom: 60 },
  dock: { left: 0, top: 708, right: 1000, bottom: 768 },
  page: { left: 100, top: 200, right: 300, bottom: 240 },
};
const drawn = (node) =>
  node.isConnected
  && !node.closest("[hidden]")
  && !node.closest('[style*="display: none"]')
  && !(node.closest("dialog") && !node.closest("dialog[open]"));
const boxOf = (node) => {
  const b = node.closest(".tour-coach") ? BOXES.coach
    : node.closest(".site-bar") ? BOXES.bar
    : node.closest(".layer-dock") ? BOXES.dock
    : BOXES.page;
  return new DOMRect(b.left, b.top, b.right - b.left, b.bottom - b.top);
};
Element.prototype.getClientRects = function getClientRects() {
  return drawn(this) ? [boxOf(this)] : [];
};
Element.prototype.getBoundingClientRect = function getBoundingClientRect() {
  return drawn(this) ? boxOf(this) : new DOMRect(0, 0, 0, 0);
};

// Every request the page makes that its stand-in passes on, and every one the stand-in answers.
const passedOn = [];
const answered = [];
// The browser's own store, before the stand-in gives the page one that lives as long as the page.
const storage = window.localStorage;

// The demo page at `address`, its scripts run in the order it has them, and the tour started.
async function open(address) {
  const page = new DOMParser().parseFromString(PAGE.html, "text/html");
  document.documentElement.replaceChildren(document.adoptNode(page.head), document.adoptNode(page.body));
  history.replaceState(null, "", address);
  passedOn.length = 0;
  answered.length = 0;
  window.fetch = async (input) => {
    const path = new URL(String(input), location.href).pathname;
    passedOn.push(path);
    if (!FILES[path]) return new Response("", { status: 404 });
    return new Response(FILES[path].body, { status: 200, headers: { "Content-Type": FILES[path].type } });
  };
  for (const script of $$("script")) {
    if (script.type === "module" || script.type === "application/json") continue;
    const src = script.getAttribute("src");
    window.eval(src ? FILES[src].body : script.textContent);
    if (src === "/static/tour_stub.js") {
      // What reaches the stand-in, recorded as it is asked.
      const stub = window.fetch;
      window.fetch = (input, init = {}) => {
        answered.push({ path: new URL(String(input), location.href).pathname, method: init.method ?? "GET", body: init.body });
        return stub(input, init);
      };
    }
  }
  vi.resetModules();
  const { startTour } = await import(`${STATIC}tour.js`);
  startTour();
  await sleep(50);
}

const coach = () => $('[data-tour="coach"]');
const title = () => $(".tour-title", coach())?.textContent;
const step = () => new URLSearchParams(location.search).get("step");
const shown = () => $("main > .section[data-layer]:not([hidden])")?.dataset.layer;
const lit = (glow) => (glow && glow.style.display !== "none" ? glow.tourTarget : null);
const explainedGlow = () => lit($('[data-tour="glow-explained"]'));
const controlGlows = () => $$('[data-tour="glow-control"]').map(lit).filter(Boolean);
const lineTarget = () => ($(".tour-line-svg").style.display !== "none" ? $(".tour-line-svg").tourTarget : null);
const forward = () => $$('[data-tour="coach"] [data-forward], [data-tour="next-issue"] [data-forward]');
const coachButtons = () => $$("button", coach()).map((b) => b.dataset.tour);
const wheel = async (deltaY) => {
  window.dispatchEvent(new WheelEvent("wheel", { deltaY, bubbles: true, cancelable: true }));
  await sleep(200);
};
const press = async (node) => {
  node.click();
  await sleep(50);
};
const key = async (name, target) => {
  target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));
  await sleep(50);
};
// A step that asks for something on the page offers no way on but doing it: no forward button,
// and no button in the coach but `Leave tour`.
const expectActionStep = () => {
  expect(forward()).toHaveLength(0);
  expect(coachButtons()).toEqual(["leave"]);
};
const order = (way) => $$(`[data-case="${way}"] .tour-row`).map((row) => Number(row.dataset.was));

describe("chapter 1, ↑ on the named card", () => {
  beforeAll(async () => {
    await open("/tour?from=wait");
  });

  it("opens on its welcome, one button on", () => {
    expect(title()).toBe(word("tour.welcome_title"));
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.start")]);
  });

  it("shows the scroll cue once the window reaches the layer's end, not before", async () => {
    // A page taller than the window, read from its top: the end is not reached.
    Object.defineProperty(document.documentElement, "scrollHeight", { value: 5000, configurable: true });
    await press($('[data-tour="start"]'));
    const cue = $('[data-tour="scroll-cue"]');
    expect([cue.dataset.dir, cue.hidden]).toEqual(["down", true]);
    const scrollY = Object.getOwnPropertyDescriptor(window, "scrollY");
    Object.defineProperty(window, "scrollY", { value: 5000 - innerHeight, configurable: true });
    window.dispatchEvent(new Event("scroll"));
    await sleep(20);
    expect(cue.hidden).toBe(false);
    delete document.documentElement.scrollHeight;
    Object.defineProperty(window, "scrollY", scrollY);
  });

  it("keeps a wheel or a touch on the coach to the coach: the layer stays", async () => {
    const body = $(".tour-body", coach());
    body.dispatchEvent(new WheelEvent("wheel", { deltaY: 240, bubbles: true, cancelable: true }));
    await sleep(200);
    const touch = (type, clientY) =>
      body.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), { touches: [{ clientY }] }));
    touch("touchstart", 600);
    for (const y of [560, 520, 480, 440, 400]) touch("touchmove", y);
    await sleep(50);
    expect([step(), shown()]).toEqual(["stories", "stories"]);
  });

  it("walks Features, Topics and Briefs by scrolling past each edge, a cue shown at it", async () => {
    const steps = [];
    const look = (cue) => {
      expectActionStep();
      expect($('[data-tour="count"]', coach()).textContent).toBe(`${steps.length + 1} / 5`);
      expect($('[data-tour="scroll-cue"]')?.dataset.dir).toBe(cue);
      expect($('[data-tour="scroll-cue"]').hidden).toBe(false);
      steps.push([step(), shown(), title(), explainedGlow()]);
    };
    look("down");
    await wheel(240);
    look("down");
    await wheel(240);
    look("up");
    await wheel(-240);
    expect(steps).toEqual([
      ["stories", "stories", word("layer.stories"), $("#story-1 .item-title a")],
      ["topics", "topics", word("layer.topics"), $("#topic-1 .topic-open")],
      ["glance", "glance", word("layer.glance"), $("#headline-1 .text a")],
    ]);
    expect([step(), shown()]).toEqual(["open", "topics"]);
    expect($('[data-tour="scroll-cue"]')).toBeNull();
  });

  it("asks to open the named Topics card, its title the one control lit", () => {
    expectActionStep();
    const control = $("#topic-1 .topic-open");
    expect($('[data-tour="task"]').textContent).toContain(control.textContent.trim());
    expect(controlGlows()).toEqual([control]);
    expect(explainedGlow()).toBeNull();
    expect(lineTarget()).toBe(control);
  });

  it("puts a bar with Demo, one line and Back in the dialog, where Esc closes the dialog alone", async () => {
    await press($("#topic-1 .topic-open"));
    const dialog = $("#topic-1-dialog");
    expect(dialog.hasAttribute("open")).toBe(true);
    expect(step()).toBe("dialog");
    const bar = $('[data-tour="dialog-bar"]', dialog);
    expect($(".pill", bar).textContent).toBe(word("tour.badge"));
    expect($('[data-tour="dialog-back"]', bar).textContent).toBe(word("tour.back"));
    expect($$("button", bar)).toHaveLength(1);
    expect(controlGlows()).toEqual([]);
    expect(lineTarget()).toBeNull();
    // Esc reaches the page as a keydown and then the dialog as its cancel.
    await key("Escape", $(".topic-dialog-close", dialog));
    expect(step()).toBe("dialog");
    expect(coach().isConnected).toBe(true);
    dialog.dispatchEvent(new Event("cancel", { cancelable: true }));
    await sleep(50);
    expect(dialog.hasAttribute("open")).toBe(false);
    expect(step()).toBe("vote");
    expect(document.activeElement).toBe($(".tour-title", coach()));
  });

  it("asks for a vote on the named card, ↑ and ↓ each lit on itself, the line to ↑", () => {
    expectActionStep();
    const up = $('#topic-3 [data-vote="up"]');
    const down = $('#topic-3 [data-vote="down"]');
    expect(controlGlows()).toEqual([up, down]);
    expect(controlGlows()).not.toContain($("#topic-3 .vote-group"));
    expect(explainedGlow()).toBe($("#topic-3 .topic-open"));
    expect(lineTarget()).toBe(up);
  });

  it("names the card when another card's vote is pressed, and stays", async () => {
    await press($('#topic-2 [data-vote="up"]'));
    expect(step()).toBe("vote");
    expect($('[data-tour="note"]').hidden).toBe(false);
    expect($('[data-tour="note"]').textContent).toContain($("#topic-3 .topic-open").textContent.trim());
  });

  it("opens the explainer on ↑, the vote sent to the stand-in alone", async () => {
    const before = $$("main .news-cluster, main .headline-item").map((n) => n.id + n.textContent).join("|");
    await press($('#topic-3 [data-vote="up"]'));
    const urls = JSON.parse($("#topic-3 .vote-group").dataset.urls);
    const votes = answered.filter((r) => r.path === "/api/vote" && r.method === "POST").map((r) => JSON.parse(r.body));
    expect(votes.filter((v) => v.vote === "up").map((v) => v.url)).toEqual(expect.arrayContaining(urls));
    expect(passedOn.filter((path) => !path.startsWith("/static/"))).toEqual([]);
    expect(window.localStorage).not.toBe(storage);
    expect(window.localStorage.length).toBe(1);
    expect(storage.length).toBe(0);
    const next = $('[data-tour="next-issue"]');
    expect(step()).toBe("next");
    expect(next.dataset.dir).toBe("up");
    expect(next.getAttribute("role")).toBe("dialog");
    expect(next.getAttribute("aria-modal")).toBe("true");
    expect([...document.body.children].filter((n) => !n.contains(next)).every((n) => n.hasAttribute("inert"))).toBe(true);
    expect([controlGlows(), explainedGlow(), lineTarget()]).toEqual([[], null, null]);
    expect($$("main .news-cluster, main .headline-item").map((n) => n.id + n.textContent).join("|")).toBe(before);
  });

  it("shows ↑ and ↓, each labelled, ↑ marked as pressed, ↓ with the vote similarity case", () => {
    const up = $('[data-case="up"]');
    const down = $('[data-case="down"]');
    expect(up.textContent).toContain(word("tour.next_up_label"));
    expect(up.textContent).toContain(word("tour.next_up_text"));
    expect(down.textContent).toContain(word("tour.next_down_label"));
    expect(down.textContent).toContain(word("tour.next_down_text"));
    expect($('[data-tour="yours"]', up)).not.toBeNull();
    expect($('[data-tour="yours"]', down)).toBeNull();
    expect($('[data-tour="next-similar"]', up)).toBeNull();
    expect($('[data-tour="similar-label"]', down).textContent).toBe(word("tour.next_similar_label"));
    expect($('[data-tour="similar-text"]', down).textContent).toContain("7 days");
  });

  it("replays the next issue: the related row first under ↑, last under ↓, and a Topics card a Brief", () => {
    const related = (way) => $(`[data-case="${way}"] .tour-row.related`);
    expect(order("up")[0]).toBe(Number(related("up").dataset.was));
    expect(order("down").at(-1)).toBe(Number(related("down").dataset.was));
    expect($(".tour-was", related("up")).classList.contains("on")).toBe(true);
    expect($('[data-tour="similar-card"]').classList.contains("thinned")).toBe(true);
    expect($('[data-tour="similar-layer"]').textContent).toBe(word("layer.glance"));
  });

  it("has one way on, at its foot, outside what scrolls", async () => {
    const next = $('[data-tour="next-issue"]');
    expect(forward().map((b) => b.dataset.tour)).toEqual(["next-back"]);
    const foot = $('[data-tour="next-actions"]', next);
    expect(foot.parentElement).toBe(next);
    expect($$("button", foot).map((b) => b.dataset.tour)).toEqual(["next-back", "replay"]);
    await press($('[data-tour="replay"]'));
    expect(order("up")[0]).toBe(3);
  });

  it("ends the chapter on Back to this issue, one button, to chapter 2", async () => {
    await press($('[data-tour="next-back"]'));
    expect($('[data-tour="next-issue"]')).toBeNull();
    expect($$("[inert]")).toEqual([]);
    expect(step()).toBe("done");
    expect(title()).toBe(word("tour.ch1_done_title"));
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch1_done_next")]);
    await press(forward()[0]);
    expect(title()).toBe(word("tour.ch2_stub_title"));
  });
});

describe("chapter 1, ↓ on the named card", () => {
  beforeAll(async () => {
    await open("/tour?step=vote&from=wait");
  });

  it("opens the explainer on ↓, marked as pressed, and Esc closes it alone", async () => {
    await press($('#topic-3 [data-vote="down"]'));
    const next = $('[data-tour="next-issue"]');
    expect(next.dataset.dir).toBe("down");
    expect($('[data-case="down"] [data-tour="yours"]')).not.toBeNull();
    expect($('[data-case="up"] [data-tour="yours"]')).toBeNull();
    expect(answered.some((r) => r.method === "POST" && JSON.parse(r.body).vote === "down")).toBe(true);
    await key("Escape", $(".tour-title", next));
    expect($('[data-tour="next-issue"]')).toBeNull();
    expect(step()).toBe("done");
    expect(location.pathname).toBe("/tour");
  });
});
