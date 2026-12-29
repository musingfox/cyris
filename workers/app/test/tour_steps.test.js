// @vitest-environment jsdom
// The tour's chapters 1, 2 and 3 and its end walked in jsdom over the demo pages the build drew (ADR-0093; UI spec
// §6 tour, §4 coach, tour pointer, simulated window and next-issue explainer). Each page is the one
// the Worker serves (hosted_tour.js `handleTour`, the demo settings page with the Gmail mail its
// mailView read and, when the reader has one, their own address), its own scripts run in it, and the tour is src/cyris/entrypoints/static/tour.js, so
// a template change that moves a selector the tour names fails here, in CI, not only in the
// reviewer's Chromium probe (scripts/tour_probe.py). jsdom lays nothing out: a stand-in layout below
// gives every drawn element a box, the coach its own, so the pointer has something to light. jsdom
// follows no link to another page: a step on the other demo page is opened at its address.
import { beforeAll, describe, expect, it, vi } from "vitest";
import TOUR from "../src/tour.build.json" with { type: "json" };
import SHARED from "../src/shared_settings.build.json" with { type: "json" };
import { TOUR_PAGE, TOUR_SETTINGS_PAGE, handleTour } from "../src/hosted_tour.js";
import { mailView } from "../src/hosted_inbox.js";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };

const STATIC = "../../../src/cyris/entrypoints/static/";
const FILES = { ...SHARED.files, ...TOUR.files };
// The page each demo path is, as the Worker serves it to a tenant whose output language is English,
// with no newsletter address yet unless `inbox` gives one (ADR-0100).
const ENGLISH = { settings: async () => ({ "digest.output_language": "en" }) };
const NO_ADDRESS = { address: async () => null, domain: "in.cyris.example" };
const OWN = "k".repeat(26) + "@in.cyris.example";
const OWN_ADDRESS = { address: async () => ({ address: "k".repeat(26) }), domain: "in.cyris.example" };
const served = async (path, inbox) => (await handleTour(new Request(`https://app.cyris.example${path}`), { db: ENGLISH, inbox })).text();
const MAIL = mailView(TOUR.gmail_mail);
const CATALOG = JSON.parse(FILES["/static/i18n/en.json"].body);
const word = (key) => CATALOG[key].text;
// Sleeps, then waits two animation frames, so a frame the loaded machine ran late has still updated the glow.
const sleep = async (ms) => {
  await new Promise((resolve) => setTimeout(resolve, ms));
  for (let i = 0; i < 2; i += 1) await new Promise((resolve) => window.requestAnimationFrame(resolve));
};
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
// Test only: TOUR_FRAME_MS delays every animation frame by that many milliseconds, to reproduce a loaded
// machine whose frames come late. Unset, the frames are jsdom's own.
const FRAME_MS = Number(process.env.TOUR_FRAME_MS);
if (FRAME_MS > 0) {
  const frame = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (callback) => frame((time) => { setTimeout(() => callback(time + FRAME_MS), FRAME_MS); });
}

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

// The demo page at `address`, its scripts run in the order it has them, and the tour started by the
// page's own entry.
async function open(address, inbox = NO_ADDRESS) {
  const path = new URL(address, "https://app.cyris.example").pathname;
  const page = new DOMParser().parseFromString(await served(path, inbox), "text/html");
  document.documentElement.replaceChildren(document.adoptNode(page.head), document.adoptNode(page.body));
  document.documentElement.lang = page.documentElement.lang;
  history.replaceState(null, "", address);
  passedOn.length = 0;
  answered.length = 0;
  window.fetch = async (input) => {
    const path = new URL(String(input), location.href).pathname;
    passedOn.push(path);
    if (!FILES[path]) return new Response("", { status: 404 });
    return new Response(FILES[path].body, { status: 200, headers: { "Content-Type": FILES[path].type } });
  };
  // The page's classic scripts share one global scope, as a browser's do (the source dialog's
  // script calls the vote script's helpers): its inline ones run as one, after the stand-in.
  const inline = [];
  for (const script of $$("script")) {
    if (script.type === "module" || script.type === "application/json") continue;
    const src = script.getAttribute("src");
    if (!src) {
      inline.push(script.textContent);
      continue;
    }
    window.eval(FILES[src].body);
    if (src === "/static/tour_stub.js") {
      // What reaches the stand-in, recorded as it is asked.
      const stub = window.fetch;
      window.fetch = (input, init = {}) => {
        answered.push({ path: new URL(String(input), location.href).pathname, method: init.method ?? "GET", body: init.body });
        return stub(input, init);
      };
    }
  }
  window.eval(inline.join("\n;\n"));
  vi.resetModules();
  await import(`${STATIC}${path === TOUR_SETTINGS_PAGE ? "tour_settings.js" : "tour_digest.js"}`);
  await sleep(100);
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
// The coach's own buttons, not a simulated window's in it.
const coachButtons = () => $$("button", coach()).filter((b) => !b.closest('[data-tour="window"]')).map((b) => b.dataset.tour);
const wheel = async (deltaY) => {
  window.dispatchEvent(new WheelEvent("wheel", { deltaY, bubbles: true, cancelable: true }));
  await sleep(200);
};
// The browser's clipboard, which jsdom lacks, put in before a page opens so its stand-in holds it:
// what the page's Copy writes to it.
const clipboardWrites = () => {
  const written = [];
  Object.defineProperty(navigator, "clipboard", { value: { writeText: async (text) => { written.push(text); } }, configurable: true });
  return written;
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

  it("ends the chapter on Back to this issue, one button, to chapter 2 on the demo settings page", async () => {
    await press($('[data-tour="next-back"]'));
    expect($('[data-tour="next-issue"]')).toBeNull();
    expect($$("[inert]")).toEqual([]);
    expect(step()).toBe("done");
    expect(title()).toBe(word("tour.ch1_done_title"));
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch1_done_next")]);
    // Chapter 2's first step is on the other page: the button goes there, which jsdom does not
    // follow, so this page's tour stops where it was (the tour probe follows it in Chromium).
    await press(forward()[0]);
    expect(location.pathname).toBe(TOUR_PAGE);
    expect(title()).toBe(word("tour.ch1_done_title"));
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

// Chapter 2 (UI spec §6 tour; the throwaway prototype's walk the owner approved): on the demo
// settings page, the Inbox's address and Copy, then Gmail's side in the simulated window while the
// page's guide is lit, the verification mail arriving in Waiting mail and its Confirmation link;
// then on the issue, the new sender's source, decided Keep or Stop in its dialog.
const guide = (n) => $(`.tab[data-tab="inbox"] ol.account-list > li:nth-child(${n})`);
const gmail = () => new URLSearchParams(location.search).get("gmail");
const windowPress = () => $('[data-tour="window-press"]', coach());
const confirmLink = () => $("#inbox-mail [data-confirm] a");
const count = () => $('[data-tour="count"]', coach())?.textContent;
const pill = () => $('[data-tour="window"] [data-tour="window-pill"]', coach());
// Every state of the simulated window carries the Demo screen pill in its own frame.
const expectWindow = (state) => {
  expect($('[data-tour="window"]', coach()).dataset.state).toBe(state);
  expect(pill().textContent).toBe(word("tour.simulated"));
  expect(pill().closest(".tour-window-bar")).not.toBeNull();
  expect($('[data-tour="window-name"]', coach()).textContent).toBe(word("tour.ch2_gmail_window"));
};

describe("chapter 2 on the demo settings page", () => {
  let written;
  beforeAll(async () => {
    written = clipboardWrites();
    await open("/tour/settings?step=nl-address&from=wait#inbox");
  });

  it("opens on the Inbox, its address the demo's for a reader with none and Copy the page's own, Copy lit and the line to it", () => {
    expect(title()).toBe(word("tour.ch2_address_title"));
    expect(count()).toBe("1 / 3");
    expect($('.tab[data-tab="inbox"]').hidden).toBe(false);
    expect($('[data-tour="badge"]').textContent).toBe(word("tour.badge"));
    expect($("#inbox-address").textContent).toBe(JSON.parse($("#tour-data").textContent).inbox_address);
    expect($("#inbox-address").textContent.endsWith(".invalid")).toBe(true);
    expect($(".tour-text", coach()).textContent).toBe(word("tour.ch2_address_body"));
    expectActionStep();
    expect($('[data-tour="task"]').textContent).toContain($("#inbox-copy").textContent.trim());
    expect(controlGlows()).toEqual([$("#inbox-copy")]);
    expect(explainedGlow()).toBe($("#inbox-address"));
    expect(lineTarget()).toBe($("#inbox-copy"));
    expect(confirmLink()).toBeNull();
  });

  it("moves on when Copy is pressed, which says it copied and writes nothing anywhere", async () => {
    await press($("#inbox-copy"));
    expect($("#inbox-copy-result").hidden).toBe(false);
    expect([step(), gmail()]).toEqual(["nl-gmail", "forward"]);
    expect(location.hash).toBe("#inbox");
    expect(passedOn.filter((path) => !path.startsWith("/static/"))).toEqual([]);
    expect(storage.length).toBe(0);
    expect(written).toEqual([]);
  });

  it("shows Gmail's first state in the simulated window, its button lit in the coach, the line to the page's guide", () => {
    expect(title()).toBe(word("tour.ch2_gmail_title"));
    expect(count()).toBe("2 / 3");
    expectActionStep();
    expectWindow("forward");
    expect($('[data-tour="window-note"]', coach()).textContent).toBe(word("tour.ch2_gmail_note"));
    expect(windowPress().textContent).toBe(word("tour.gmail_add"));
    expect(controlGlows()).toEqual([windowPress()]);
    expect(explainedGlow()).toBe(guide(2));
    expect(lineTarget()).toBe(guide(2));
  });

  it("types the address and has the verification mail arrive in Waiting mail through the page's Refresh", async () => {
    await press(windowPress());
    await sleep(100);
    expect([step(), gmail()]).toEqual(["nl-gmail", "verify"]);
    expectWindow("verify");
    expect($('[data-tour="window-note"]', coach())).toBeNull();
    const link = confirmLink();
    // mailView's link, its words kept and its address taken off: nothing can open it.
    expect(link.textContent).toBe(MAIL.confirm.url);
    expect($$("#inbox-mail a[href]")).toEqual([]);
    expect([link.getAttribute("role"), link.getAttribute("tabindex")]).toEqual(["link", "0"]);
    expect($("#inbox-mail [data-subject]").textContent).toBe(MAIL.subject);
    expect($("#inbox-mail [data-codes-block]").hidden).toBe(true);
    expect(controlGlows()).toEqual([link]);
    expect(explainedGlow()).toBe(guide(3));
    expect(lineTarget()).toBe(link);
    expect(answered.filter((r) => r.path === "/api/inbox").length).toBeGreaterThanOrEqual(2);
  });

  it("takes Enter on the confirmation link, opening nothing, and moves on; another link of the mail only says so", async () => {
    const other = $("#inbox-mail [data-links] a");
    const toOther = new MouseEvent("click", { bubbles: true, cancelable: true });
    expect(other.dispatchEvent(toOther)).toBe(false);
    expect($('[data-tour="toast"]').textContent).toBe(word("tour.inert_link"));
    expect(gmail()).toBe("verify");
    // Enter presses it, as a link's would.
    await key("Enter", confirmLink());
    await sleep(50);
    expect([step(), gmail()]).toEqual(["nl-gmail", "filter"]);
    expect(location.pathname).toBe(TOUR_SETTINGS_PAGE);
  });

  it("asks for Create filter, then Forward it, each lit in the window, the line to the guide's last step", async () => {
    expectWindow("filter");
    const sender = JSON.parse($("#tour-data").textContent).new_sender;
    expect($('[data-tour="window-field"]', coach()).textContent).toBe(`from:${sender}`);
    expect(windowPress().textContent).toBe(word("tour.gmail_create_filter"));
    expect([controlGlows(), explainedGlow(), lineTarget()]).toEqual([[windowPress()], guide(4), guide(4)]);
    await press(windowPress());
    expect(gmail()).toBe("forward-it");
    expectWindow("forward-it");
    expect(windowPress().textContent).toBe(word("tour.gmail_forward_it"));
    expect(controlGlows()).toEqual([windowPress()]);
    await press(windowPress());
    expect(step()).toBe("nl-back");
  });

  it("ends the page's part on a card with one button back to the issue, lighting nothing", () => {
    expect(title()).toBe(word("tour.ch2_back_title"));
    expect(count()).toBe("3 / 3");
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch2_back_next")]);
    expect([controlGlows(), explainedGlow(), lineTarget()]).toEqual([[], null, null]);
  });

  it("says when the page has left the Inbox, and answers every write with the sentence that a demo saves nothing", async () => {
    await open("/tour/settings?step=nl-address&from=wait#inbox");
    location.hash = "sources";
    await sleep(50);
    expect($('[data-tour="note"]').textContent).toBe(word("tour.ch2_away_inbox"));
    const refused = await window.fetch("/api/settings/values", { method: "POST", body: "{}" });
    expect(refused.status).toBe(409);
    // The sentence is the build's, from the catalog: the stand-in formats no message.
    expect(await refused.json()).toEqual({ ok: false, error: EN["tour.saves_nothing"] });
    expect(passedOn.filter((path) => !path.startsWith("/static/"))).toEqual([]);
    expect($('meta[name="cyris-form-token"], meta[name="cyris-vote-token"]')).toBeNull();
  });

  it("resumes Gmail's verification from the address, the mail in Waiting mail again", async () => {
    await open("/tour/settings?step=nl-gmail&gmail=verify&from=wait#inbox");
    await sleep(100);
    expect([step(), gmail()]).toEqual(["nl-gmail", "verify"]);
    expect(confirmLink()?.textContent).toBe(MAIL.confirm.url);
    expect(controlGlows()).toEqual([confirmLink()]);
  });
});

describe("chapter 2 for a reader with their own address", () => {
  let written;
  beforeAll(async () => {
    written = clipboardWrites();
    await open("/tour/settings?step=nl-address&from=wait#inbox", OWN_ADDRESS);
  });

  it("shows their own address in the Inbox, and says it is theirs to paste into Gmail", () => {
    expect(title()).toBe(word("tour.ch2_address_title"));
    expect($("#inbox-address").textContent).toBe(OWN);
    expect($(".tour-text", coach()).textContent).toBe(word("tour.ch2_address_body_own"));
    expect($('[data-tour="task"]').textContent).toContain($("#inbox-copy").textContent.trim());
    expect(controlGlows()).toEqual([$("#inbox-copy")]);
  });

  it("lets nothing but that exact address reach the clipboard", async () => {
    await navigator.clipboard.writeText("someone-else@in.cyris.example");
    await navigator.clipboard.writeText(`${OWN} `);
    expect(written).toEqual([]);
  });

  it("copies exactly that address when Copy is pressed, and moves on", async () => {
    await press($("#inbox-copy"));
    expect($("#inbox-copy-result").textContent).toBe(word("inbox.copied"));
    expect(written).toEqual([OWN]);
    expect([step(), gmail()]).toEqual(["nl-gmail", "forward"]);
  });

  it("types that address in the simulated Gmail, whose verification mail names it", async () => {
    await press(windowPress());
    await sleep(100);
    expect([step(), gmail()]).toEqual(["nl-gmail", "verify"]);
    expect($("#inbox-mail").textContent).toContain(OWN);
    expect($("#inbox-mail").textContent).not.toContain(TOUR.inbox_placeholder);
  });

  it("names that address in Gmail's last state, opened by its own address", async () => {
    await open("/tour/settings?step=nl-gmail&gmail=forward-it&from=wait#inbox", OWN_ADDRESS);
    expectWindow("forward-it");
    expect($('[data-tour="window-field"]', coach()).textContent).toBe(OWN);
  });
});

// The new source on the issue, walked once to each decision.
async function toSourceDialog() {
  await open("/tour?step=nl-source&from=wait");
  const mark = $(".source-mark");
  expect(title()).toBe(mark.textContent.trim());
  expect(count()).toBe("3 / 3");
  expectActionStep();
  expect(mark.localName).toBe("button");
  expect(mark.closest(".featured-item")).not.toBeNull();
  expect(controlGlows()).toEqual([mark]);
  expect(lineTarget()).toBe(mark);
  await press(mark);
  await sleep(50);
  expect(step()).toBe("nl-dialog");
  return $("#source-dialog");
}

describe("chapter 2's new source, kept", () => {
  it("lights Keep and Stop in the dialog, each on itself, under its bar with Demo and Back", async () => {
    const dialog = await toSourceDialog();
    const bar = $('[data-tour="dialog-bar"]', dialog);
    expect($(".pill", bar).textContent).toBe(word("tour.badge"));
    expect($('[data-tour="dialog-back"]', bar).textContent).toBe(word("tour.back"));
    expect(controlGlows()).toEqual([$('[data-decision="keep"]', dialog), $('[data-decision="stop"]', dialog)]);
    expect(lineTarget()).toBeNull();
    expect($('[data-tour="pointer"]').parentElement).toBe(dialog);
  });

  it("ends the chapter on Keep, the decision sent to the stand-in alone, one button to chapter 3", async () => {
    await press($('#source-dialog [data-decision="keep"]'));
    await sleep(50);
    expect($("#source-dialog").hasAttribute("open")).toBe(false);
    expect(step()).toBe("nl-done");
    expect(new URLSearchParams(location.search).get("decision")).toBe("keep");
    const sent = answered.filter((r) => r.path === "/api/vote" && r.method === "POST").map((r) => JSON.parse(r.body));
    expect(sent).toEqual([{ source: $(".source-mark").dataset.source, decision: "keep" }]);
    expect(passedOn.filter((path) => !path.startsWith("/static/"))).toEqual([]);
    expect($(".source-mark").dataset.review).toBe("kept");
    expect(title()).toBe(word("tour.ch2_done_title"));
    expect(coach().textContent).toContain(word("tour.ch2_done_kept"));
    expect(count()).toBe(word("tour.chapter_done"));
    expect(document.activeElement).toBe($(".tour-title", coach()));
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch2_done_next")]);
    expect($('[data-tour="pointer"]').parentElement).toBe(document.body);
    await press(forward()[0]);
    expect([step(), title()]).toEqual(["ai-tool", word("tour.ch3_pick_title")]);
  });
});

describe("chapter 2's new source, stopped", () => {
  it("goes back to the mark when the dialog's Back closes it, then ends the chapter on Stop", async () => {
    const dialog = await toSourceDialog();
    await press($('[data-tour="dialog-back"]', dialog));
    await sleep(50);
    expect(step()).toBe("nl-source");
    await press($(".source-mark"));
    await sleep(50);
    await press($('#source-dialog [data-decision="stop"]'));
    await sleep(50);
    expect(step()).toBe("nl-done");
    expect(new URLSearchParams(location.search).get("decision")).toBe("stop");
    const sent = answered.filter((r) => r.path === "/api/vote" && r.method === "POST").map((r) => JSON.parse(r.body));
    expect(sent.map((v) => v.decision)).toEqual(["stop"]);
    expect($(".source-mark").dataset.review).toBe("declined");
    expect(coach().textContent).toContain(word("tour.ch2_done_stopped"));
  });

  it("reopens the chapter's end from its address with the decision it names", async () => {
    await open("/tour?step=nl-done&decision=stop&from=wait");
    expect(title()).toBe(word("tour.ch2_done_title"));
    expect(coach().textContent).toContain(word("tour.ch2_done_stopped"));
  });
});

// Chapter 3 (UI spec §6 tour; the throwaway prototype's walk the owner approved): the reader's AI
// tool in a simulated window in the coach, picked from five, its connecting pressed through one
// screen at a time, then three questions asked one at a time, whose answers light the items they
// cite, ending in a proposal of sources that only the page itself remembers; then the end card.
const fill = (key, values) => Object.entries(values).reduce((text, [name, value]) => text.replaceAll(`{$${name}}`, value), word(key));
const address = (name) => new URLSearchParams(location.search).get(name);
const explainedGlows = () => $$('[data-tour="glow-explained"]').map(lit).filter(Boolean);
const foot = () => $('[data-tour="window-foot"]', coach());
const offered = () => $$("button", foot()).map((b) => b.textContent);
const tools = () => $$('[data-tour="tool"]', coach());
const TOOL_NAMES = ["claude", "chatgpt", "gemini", "grok", "other"].map((id) => [id, word(`onboarding.agent_tool_${id}`)]);
// Every state of the simulated window carries the Demo screen pill in its own frame, the bar that
// names the window.
const expectLabelled = (state, name) => {
  const frame = $('[data-tour="window"]', coach());
  expect(frame.dataset.state).toBe(state);
  const pill = $('[data-tour="window-pill"]', frame);
  expect(pill.textContent).toBe(word("tour.simulated"));
  expect(pill.parentElement).toBe($(".tour-window-bar", frame));
  expect($('[data-tour="window-name"]', frame).textContent).toBe(name);
};
// The browser's own stores and cookie as they are now, to hold a press to writing none of them.
const stores = () => [window.localStorage.length, window.sessionStorage.length, storage.length, document.cookie];

describe("chapter 3, the AI tool, connected and agreed", () => {
  beforeAll(async () => {
    await open("/tour?step=ai-tool&from=wait");
  });

  it("offers the five tools by the catalog's names, each lit on itself, and says nothing of who may use one", () => {
    expect([title(), count()]).toEqual([word("tour.ch3_pick_title"), "1 / 3"]);
    expect(coach().textContent).toContain(word("tour.ch3_pick_body"));
    expect(tools().map((b) => [b.dataset.tool, b.textContent])).toEqual(TOOL_NAMES);
    expect(controlGlows()).toEqual(tools());
    expect([explainedGlow(), lineTarget()]).toEqual([null, null]);
    expect(forward()).toHaveLength(0);
  });

  it("opens each tool's connecting on its form, in a labelled window that first says its buttons connect and add nothing", async () => {
    for (const [id, name] of TOOL_NAMES) {
      if (step() !== "ai-tool") await press($('[data-tour="change-tool"]', coach()));
      await press($(`[data-tour="tool"][data-tool="${id}"]`, coach()));
      expect([step(), address("tool"), address("screen"), count()]).toEqual(["ai-connect", id, "form", "2 / 3"]);
      expectLabelled("form", name);
      // Claude's link fills its dialog in; every other tool takes the URL pasted.
      expect(coach().textContent).toContain(word(id === "claude" ? "tour.ch3_connect_body_link" : "tour.ch3_connect_body_paste"));
      expect($('[data-tour="window-note"]', coach()).textContent).toBe(word("tour.ch3_note"));
      expect($$('[data-tour="window-field"]', coach()).map((f) => f.textContent)).toEqual(["Cyris", `${location.origin}/mcp`]);
      expect($$(".tour-steps li", coach())).toHaveLength(3);
      expect($(".tour-steps li.on", coach()).getAttribute("aria-current")).toBe("step");
      expect(controlGlows()).toEqual([windowPress()]);
    }
  });

  it("walks Claude's connecting one screen at a time, each labelled, its one button lit, Cyris's own consent in its words", async () => {
    await press($('[data-tour="change-tool"]', coach()));
    await press($('[data-tour="tool"][data-tool="claude"]', coach()));
    const claude = "Claude";
    const seen = [];
    for (const [screen, name, presses] of [
      ["form", claude, word("tour.claude_continue")],
      ["detected", claude, word("tour.claude_add")],
      ["connector", claude, word("tour.claude_connect")],
      ["consent", word("tour.ch3_cyris_window"), word("oauth.allow")],
    ]) {
      expectLabelled(screen, name);
      expect(windowPress().textContent).toBe(presses);
      expect($('[data-tour="task"]').textContent).toBe(fill("tour.press", { button: presses }));
      expect(controlGlows()).toEqual([windowPress()]);
      expect(lineTarget()).toBeNull();
      if (screen === "consent") {
        expect($('[data-tour="consent-title"]', coach()).textContent).toBe(fill("oauth.title", { client: "Claude" }));
        for (const key of ["oauth.can", "oauth.cannot"]) expect(coach().textContent).toContain(word(key));
        expect(coach().textContent).toContain(fill("oauth.account", { email: JSON.parse($("#tour-data").textContent).reader_email }));
        // Deny is Cyris's own; the demo asks for Allow and stays.
        await press($('[data-tour="window-deny"]', coach()));
        expect([address("screen"), $('[data-tour="note"]').textContent]).toEqual(["consent", fill("tour.ch3_deny_note", { allow: word("oauth.allow") })]);
      }
      seen.push(address("screen"));
      await press(windowPress());
    }
    expect(seen).toEqual(["form", "detected", "connector", "consent"]);
    expectLabelled("linked", claude);
    expect($('[data-tour="linked"]', coach()).textContent).toBe(word("tour.ch3_linked"));
    expect(windowPress()).toBeNull();
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch3_linked_next")]);
    expect([controlGlows(), explainedGlow(), lineTarget()]).toEqual([[], null, null]);
  });

  it("asks one question at a time, each answer made with its MCP tool and lighting the items it cites", async () => {
    await press(forward()[0]);
    expect([step(), address("asked"), count()]).toEqual(["ai-chat", "0", "3 / 3"]);
    expectLabelled("chat", "Claude");
    expect($('[data-tour="window-note"]', coach()).textContent).toBe(word("tour.ch3_note"));
    expect(shown()).toBe("topics");
    const asked = [];
    for (const [key, call, cited] of [
      ["digest", "get_digest", ["#topic-1", "#topic-3"]],
      ["history", "search_articles", ["#topic-2"]],
      ["sources", "list_sources", ["#topic-2"]],
    ]) {
      expect(offered()).toEqual([word(`tour.ch3_ask_${key}`)]);
      expect(controlGlows()).toEqual([$('[data-tour="ask"]', foot())]);
      await press($('[data-tour="ask"]', foot()));
      asked.push(address("asked"));
      expect($(`[data-answer="${key}"] [data-call="${call}"]`, coach())).not.toBeNull();
      expect(explainedGlows()).toEqual(cited.map((card) => $(`${card} .topic-open`)));
      expect(lineTarget()).toBe($(`${cited[0]} .topic-open`));
    }
    expect(asked).toEqual(["1", "2", "3"]);
    // Each question is the reader's own line in the chat, the second and third about the item they ask on.
    const lines = $$('[data-tour="asked"]', coach()).map((b) => b.lastChild.textContent);
    expect(lines).toEqual(["digest", "history", "sources"].map((key) => word(`tour.ch3_ask_${key}`)));
    // The proposal: two answers, each lit on itself, and nothing added before either is pressed.
    expect(offered()).toEqual([word("tour.ch3_agree"), word("tour.ch3_decline")]);
    expect(controlGlows()).toEqual($$("button", foot()));
    expect($('[data-call="add_sources"]', coach())).toBeNull();
    expect(forward()).toHaveLength(0);
  });

  it("lights a cited item alone when its citation is pressed", async () => {
    await press($('[data-cite="topic-3"]', coach()));
    expect($('[data-cite="topic-3"]', coach()).getAttribute("aria-current")).toBe("true");
    expect(explainedGlows()).toEqual([$("#topic-3 .topic-open")]);
  });

  it("keeps Yes, add them in the page alone: no request, no store, the window saying it was added in the demo only", async () => {
    passedOn.length = 0;
    answered.length = 0;
    const before = stores();
    await press($('[data-tour="agree"]', foot()));
    expect($('[data-answer="agree"] [data-call="add_sources"]', coach())).not.toBeNull();
    expect($('[data-tour="added"]', coach()).textContent).toBe(word("tour.ch3_added"));
    expect($('[data-tour="added"]', coach()).closest('[data-tour="window"]')).not.toBeNull();
    expect([passedOn, answered, stores()]).toEqual([[], [], before]);
    expect(location.search).not.toContain("agree");
    expect(foot().hidden).toBe(true);
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch3_done_next")]);
  });

  it("ends on You're ready: back to the waiting page, and Connect my AI tool to the AI tools settings", async () => {
    await press(forward()[0]);
    expect([step(), title()]).toEqual(["end", word("tour.end_title")]);
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["back", word("tour.end_back")]]);
    const connect = $('[data-tour="connect"]', coach());
    expect([connect.localName, connect.getAttribute("href"), connect.textContent]).toEqual(["a", "/settings#ai-tools", word("tour.end_connect")]);
    expect(connect.className).toBe("btn secondary");
    expect($$(".tour-actions .btn", coach())).toHaveLength(2);
    expect(coach().textContent).toContain(word("tour.end_body"));
    expect(coach().textContent).not.toContain(word("tour.end_back_settings"));
  });
});

describe("chapter 3's proposal, not now", () => {
  it("resumes the chat from its address, and Not now adds nothing, sends nothing and says so", async () => {
    await open("/tour?step=ai-chat&tool=gemini&asked=3&from=wait");
    expectLabelled("chat", "Gemini");
    expect($$("[data-answer]", coach()).map((a) => a.dataset.answer)).toEqual(["digest", "history", "sources"]);
    expect($('[data-tour="window-note"]', coach())).toBeNull();
    passedOn.length = 0;
    answered.length = 0;
    const before = stores();
    await press($('[data-tour="decline"]', foot()));
    expect($('[data-tour="declined"]', coach()).textContent).toBe(word("tour.ch3_declined"));
    expect($('[data-call="add_sources"]', coach())).toBeNull();
    expect($('[data-tour="added"]', coach())).toBeNull();
    expect([passedOn, answered, stores()]).toEqual([[], [], before]);
    expect(forward().map((b) => b.textContent)).toEqual([word("tour.ch3_done_next")]);
  });
});

describe("the end card opened from the settings page", () => {
  it("has its primary back to settings, and the same Connect my AI tool", async () => {
    await open("/tour?step=end&from=settings");
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["back", word("tour.end_back_settings")]]);
    // Opened from settings, the reader may have issues already: the card says nothing of the first.
    expect(coach().textContent).toContain(word("tour.end_body_settings"));
    expect(coach().textContent).not.toContain(word("tour.end_body"));
    expect($('[data-tour="connect"]', coach()).getAttribute("href")).toBe("/settings#ai-tools");
  });
});

describe("a chapter replayed from a settings category", () => {
  it("ends chapter 2 on its done card, whose one button goes back, in place of the next chapter", async () => {
    await open("/tour?step=nl-done&decision=keep&from=settings-inbox");
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["back", word("tour.end_back_settings")]]);
    expect(coach().textContent).not.toContain(word("tour.ch2_done_next"));
  });

  it("ends chapter 3 on the end card, its one way back to AI tools and no second link to it", async () => {
    await open("/tour?step=end&from=settings-ai-tools");
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["back", word("tour.end_back_settings")]]);
    expect(coach().textContent).toContain(word("tour.end_body_settings"));
    expect($('[data-tour="connect"]', coach())).toBeNull();
  });

  // The address is the reader's to type: a `from` that is no entry of BACK, or one every object
  // has (`__proto__`, `toString`), is the waiting page's, as no `from` is.
  it.each(["__proto__", "toString", "constructor", "nonsense", "settings-"])("takes from=%s for the waiting page's way back", async (junk) => {
    await open(`/tour?step=end&from=${junk}`);
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["back", word("tour.end_back")]]);
    expect(coach().textContent).toContain(word("tour.end_body"));
    expect(coach().textContent).not.toContain(word("tour.end_body_settings"));
    // The address the tour keeps names the waiting page's `from`, so a reload and the next step
    // carry it, and Leave tour goes where BACK has it.
    expect(new URLSearchParams(location.search).get("from")).toBe("wait");
  });

  it("keeps the whole tour's chapter 2 going on to chapter 3", async () => {
    await open("/tour?step=nl-done&decision=keep&from=settings");
    expect(forward().map((b) => [b.dataset.tour, b.textContent])).toEqual([["next", word("tour.ch2_done_next")]]);
  });
});

// Every write the demo settings page's own scripts can send, read from those scripts as the page
// loads them (its entry's module closure in the build), not listed by hand: each call of the
// page's writers, `post(url, body, method)` and `writeSource(url, method, …)`, and each `fetch`
// that names a method (one that names none reads). A template's `${…}` stands for a name. The
// writers' own inner calls take their URL and method as variables; any other write whose URL or
// method is no literal would be one this cannot read, and fails here.
const scriptsOf = (entry) => {
  const seen = [];
  const queue = [entry];
  while (queue.length) {
    const path = queue.shift();
    if (seen.includes(path) || !path.endsWith(".js") || path.includes("/vendor/")) continue;
    seen.push(path);
    const dir = path.slice(0, path.lastIndexOf("/") + 1);
    for (const [, name] of FILES[path].body.matchAll(/^\s*import\b[^;]*?["']\.\/([^"']+)["']/gm)) queue.push(dir + name);
  }
  return seen;
};
// The text of the call's arguments from the "(" at `open`, split at its own commas.
const argumentsAt = (text, open) => {
  const args = [];
  let depth = 0;
  let quote = null;
  let start = open + 1;
  for (let i = open; i < text.length; i++) {
    const c = text[i];
    if (quote) {
      if (c === "\\") i++;
      else if (c === quote) quote = null;
      continue;
    }
    if (c === '"' || c === "'" || c === "`") quote = c;
    else if ("([{".includes(c)) depth++;
    else if (")]}".includes(c)) {
      depth--;
      if (depth === 0) {
        args.push(text.slice(start, i).trim());
        return args.filter(Boolean);
      }
    } else if (c === "," && depth === 1) {
      args.push(text.slice(start, i).trim());
      start = i + 1;
    }
  }
  throw new Error(`no end to the call at ${open}`);
};
const literal = (arg) => {
  const found = /^(["'`])(.*)\1$/s.exec(arg ?? "");
  return found ? found[2].replace(/\$\{[^}]*\}/g, "demo") : null;
};
function pageWrites() {
  const writes = [];
  const wrapped = [];
  for (const path of scriptsOf("/static/tour_settings.js")) {
    const text = FILES[path].body;
    for (const call of text.matchAll(/(?<![\w$.])(post|writeSource|fetch)\(/g)) {
      if (/function\s+$/.test(text.slice(Math.max(0, call.index - 9), call.index))) continue;
      const args = argumentsAt(text, call.index + call[1].length);
      const url = literal(args[0]);
      // A fetch that names no method reads; one whose method is no literal is a writer's own.
      const named = /\bmethod\b\s*(?::\s*(["'])(\w+)\1)?/.exec(args[1] ?? "");
      const method = call[1] === "post" ? (args[2] === undefined ? "POST" : literal(args[2]))
        : call[1] === "writeSource" ? literal(args[1])
        : named ? named[2] ?? null : "GET";
      if (method === "GET") continue;
      if (url === null || method === null) wrapped.push(`${path} ${call[1]}(${args[0]}`);
      else writes.push(`${method} ${url}`);
    }
  }
  return { writes: [...new Set(writes)], wrapped };
}

describe("every write the demo settings page can send", () => {
  beforeAll(async () => {
    await open("/tour/settings?step=nl-address&from=wait#inbox");
  });

  it("is read from the page's scripts, each a literal route but the writers' own inner calls", () => {
    const { writes, wrapped } = pageWrites();
    expect(wrapped).toEqual(["/static/settings.js fetch(url", "/static/settings.js post(url"]);
    // The routes this reads today include each kind of write: settings, sources, topics, account.
    expect(writes).toEqual(expect.arrayContaining(["POST /api/settings/values", "DELETE /api/sources/demo", "POST /api/sources/demo/review", "POST /api/topics", "DELETE /api/account/mcp", "POST /account/demo?lang=demo"]));
  });

  it("is answered in the page with the sentence that a demo saves nothing, and none leaves it", async () => {
    passedOn.length = 0;
    const { writes } = pageWrites();
    const answers = await Promise.all(writes.map(async (write) => {
      const [method, url] = write.split(" ");
      const response = await window.fetch(url, { method, headers: { "Content-Type": "application/json" }, body: "{}" });
      return [write, response.status, (await response.json()).error];
    }));
    expect(answers).toEqual(writes.map((write) => [write, 409, EN["tour.saves_nothing"]]));
    expect(passedOn).toEqual([]);
  });
});
