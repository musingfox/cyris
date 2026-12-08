import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, it, expect } from "vitest";

// The layers script of the digest page, as the template holds it: the one <script> of
// _layers_script.html.j2, which has no template syntax in it, run over a page made by hand. Only
// what the reading report takes from it is held here: the 'cyris:layer' events it sends, with what
// each layer is told reached and finished. The layout is a model: each layer has a height, the
// layer shown is laid out under the masthead (the first) or at the top (any other), and a scroll
// position is clamped to the document as a browser clamps it. Where a browser puts things is
// scripts/digest_probe.py's, which needs a Chromium.
const TEMPLATE = readFileSync(
  new URL("../../../src/cyris/adapters/output/templates/_layers_script.html.j2", import.meta.url),
  "utf8",
);
const SCRIPT = /<script>([\s\S]*)<\/script>/.exec(TEMPLATE)[1];

const WINDOW = 800;
const HEAD = 200; // the masthead and Tracking, above the first layer
const FOOT = 50; // the footer, below the last layer
const BAR = 40; // the site bar's bottom edge

class El {
  constructor(tag, classes = []) {
    this.tag = tag;
    this.classes = new Set(classes);
    this.children = [];
    this.parent = null;
    this.hidden = false;
    this.dataset = {};
    this.attrs = {};
    this.listeners = {};
    this.textContent = "";
    this.style = { setProperty() {} };
    this.classList = {
      add: (...names) => names.forEach((name) => this.classes.add(name)),
      remove: (...names) => names.forEach((name) => this.classes.delete(name)),
      toggle: (name, on) => (on ? this.classes.add(name) : this.classes.delete(name)),
      contains: (name) => this.classes.has(name),
    };
    this.rect = () => ({ top: 0, bottom: 0 });
  }

  get firstChild() {
    return this.children[0];
  }

  append(...nodes) {
    for (const node of nodes) {
      node.parent = this;
      this.children.push(node);
    }
  }

  descendants() {
    return this.children.flatMap((child) => [child, ...child.descendants()]);
  }

  matches(selector) {
    return selector.split(",").some((part) => {
      const [, tag, classes = ""] = /^\s*([a-z0-9]*)((?:\.[\w-]+)*)(?:\[open\])?\s*$/.exec(part);
      return (!tag || tag === this.tag) && classes.split(".").filter(Boolean).every((name) => this.classes.has(name));
    });
  }

  querySelectorAll(selector) {
    if (selector === "main > .section") {
      return this.descendants().filter((node) => node.matches("main")).flatMap((node) => node.children.filter((child) => child.matches(".section")));
    }
    return this.descendants().filter((node) => node.matches(selector));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  contains(node) {
    return node === this || this.descendants().includes(node);
  }

  compareDocumentPosition(other) {
    const all = [...this.root().descendants()];
    return all.indexOf(other) > all.indexOf(this) ? 4 : 2;
  }

  root() {
    return this.parent ? this.parent.root() : this;
  }

  addEventListener(type, handler) {
    (this.listeners[type] ??= []).push(handler);
  }

  fire(type, event = {}) {
    (this.listeners[type] ?? []).forEach((handler) => handler({ type, ...event }));
  }

  getBoundingClientRect() {
    return this.rect();
  }

  setAttribute(name, value) {
    this.attrs[name] = value;
  }

  focus() {}

  set innerHTML(html) {
    // The script's own `make`: a template holding one element of nested tags, read for its tags and classes.
    const stack = [];
    let first = null;
    for (const [, close, tag, attrs] of html.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>/g)) {
      if (close) {
        stack.pop();
        continue;
      }
      const node = new El(tag, (/class="([^"]*)"/.exec(attrs)?.[1] ?? "").split(" ").filter(Boolean));
      node.hidden = / hidden/.test(attrs);
      if (stack.length) stack.at(-1).append(node);
      else first = node;
      if (!/\/>$/.test(attrs)) stack.push(node);
    }
    this.content = { firstElementChild: first };
  }
}

// A digest page of `layers`, each `{key, title, height}`, in order; `hasTracking` puts a Tracking
// section above the first. `land` is `{id, at}`: the page is opened with that item's hash, the item at
// `at` in the layout. `events` are the 'cyris:layer' details the script sent, in order.
function page({ layers, hasTracking = true, innerHeight = WINDOW, land = null } = {}) {
  const root = new El("html");
  const body = new El("body");
  const main = new El("main");
  const siteBar = new El("div", ["site-bar"]);
  const masthead = new El("header", ["masthead"]);
  const footer = new El("footer", ["footer"]);
  root.append(body);
  body.append(siteBar, new El("div", ["container"]));
  const container = body.children[1];
  container.append(masthead, main, footer);
  siteBar.rect = () => ({ top: 0, bottom: BAR });
  const sections = [];
  if (hasTracking) {
    const tracking = new El("section", ["section"]);
    const heading = new El("h2", ["section-tag"]);
    heading.textContent = "Tracking";
    tracking.append(heading);
    main.append(tracking);
  }
  for (const { key, title, grid, item } of layers) {
    const section = new El("section", ["section"]);
    section.dataset.layer = key;
    section.dataset.layerWords = JSON.stringify({ count: "n", back: "b", skip: "s", skip_label: "sl", press_down: "d", press_up: "u", keep_scrolling: "k" });
    const heading = new El("h2", ["section-tag"]);
    heading.textContent = title;
    const group = new El("div", [grid]);
    const element = new El("article", [item]);
    element.id = `${key}-1`;
    group.append(element);
    section.append(heading, group);
    main.append(section);
    sections.push(section);
  }

  const shown = () => sections.findIndex((section) => !section.hidden);
  const height = (i) => layers[i].height;
  const scrollHeight = () => {
    const k = Math.max(0, shown());
    if (!layers.length) return HEAD + FOOT;
    return (k === 0 ? HEAD : 0) + height(k) + (k === layers.length - 1 ? FOOT : 0);
  };
  const top = (i) => (i === 0 ? HEAD : 0);
  sections.forEach((section, i) => {
    section.rect = () => {
      if (shown() !== i) return { top: 0, bottom: 0 };
      return { top: top(i) - win.scrollY, bottom: top(i) + height(i) - win.scrollY };
    };
  });
  masthead.rect = () => ({ top: -win.scrollY, bottom: HEAD - win.scrollY });
  Object.defineProperty(root, "scrollHeight", { get: scrollHeight });

  const events = [];
  const frames = [];
  const observers = [];
  const document = {
    body,
    documentElement: root,
    activeElement: null,
    createElement: (tag) => new El(tag),
    querySelector: (selector) => root.querySelector(selector),
    querySelectorAll: (selector) => root.querySelectorAll(selector),
    getElementById: (id) => root.descendants().find((node) => node.id === id) ?? null,
    dispatchEvent: (event) => events.push(event.detail),
  };
  let y = 0;
  const win = {
    get scrollY() {
      return Math.min(y, Math.max(0, scrollHeight() - innerHeight));
    },
    innerHeight,
    location: { hash: "" },
    listeners: {},
    addEventListener(type, handler) {
      (this.listeners[type] ??= []).push(handler);
    },
  };
  const context = {
    document,
    Node: { DOCUMENT_POSITION_FOLLOWING: 4, DOCUMENT_POSITION_PRECEDING: 2 },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type;
        this.detail = init.detail;
      }
    },
    // The observer calls its callback when the test says the page has grown, until it is disconnected.
    ResizeObserver: class {
      constructor(callback) {
        this.callback = callback;
        this.live = true;
        observers.push(this);
      }
      observe() {}
      disconnect() {
        this.live = false;
      }
    },
    performance: { now: () => 0 },
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout: () => 0,
    clearTimeout: () => {},
    scrollTo: ({ top: to }) => {
      y = to === undefined ? y : Math.min(to, Math.max(0, scrollHeight() - innerHeight));
    },
    addEventListener: (type, handler) => win.addEventListener(type, handler),
    location: win.location,
    innerHeight,
    JSON,
    Math,
  };
  Object.defineProperty(context, "scrollY", { get: () => win.scrollY });
  if (land) {
    win.location.hash = `#${land.id}`;
    document.getElementById(land.id).rect = () => ({ top: land.at - win.scrollY, bottom: land.at + 50 - win.scrollY });
  }
  // The page's own `$`, `skip` and `back` are the script's: the buttons are found in the dock it appends.
  runInNewContext(SCRIPT, context);
  const fire = (type, event = {}) => (win.listeners[type] ?? []).forEach((handler) => handler({ type, ...event }));
  const dock = () => body.children.find((child) => child.classes.has("layer-dock"));
  const button = (name) => dock().descendants().find((node) => node.classes.has(name));
  return {
    events,
    sections,
    // The frame the script asks for on load, which measures the page once it has settled.
    paint: () => frames.splice(0).forEach((callback) => callback()),
    scrollTo: (to) => {
      y = to;
      fire("scroll");
    },
    scrollY: () => win.scrollY,
    skip: () => button("layer-skip").fire("click"),
    back: () => button("layer-back").fire("click"),
    n: () => fire("keydown", { key: "n", repeat: false, target: { closest: () => null }, preventDefault() {} }),
    jump: (id, at) => {
      win.location.hash = `#${id}`;
      document.getElementById(id).rect = () => ({ top: at - win.scrollY, bottom: at + 50 - win.scrollY });
      fire("hashchange");
    },
    shown,
    // The page grows: each observer still watching is called, as a ResizeObserver calls it.
    grow: () => observers.filter((observer) => observer.live).forEach((observer) => observer.callback()),
    watching: () => observers.filter((observer) => observer.live).length,
    // The width of each segment of the reading progress bar.
    bar: () => body.children.find((child) => child.classes.has("read-progress")).children.map((segment) => segment.firstChild.style.width),
  };
}

const THREE = [
  { key: "stories", title: "特色", grid: "featured-grid", item: "featured-item", height: 2000 },
  { key: "topics", title: "主題", grid: "sand-grid", item: "news-cluster", height: 1500 },
  { key: "glance", title: "速覽", grid: "headlines-compact", item: "headline-item", height: 1200 },
];

const reached = (layer) => ({ layer, reached: true });
const finished = (layer) => ({ layer, finished: true });

describe("the layers script's report of the layers", () => {
  it("tells the layer shown on load as reached, by its data-layer key and not its translated title", () => {
    const p = page({ layers: THREE });
    p.paint();

    expect(p.events).toEqual([reached("stories")]);
    expect(JSON.stringify(p.events)).not.toMatch(/特色|主題|速覽|Tracking/);
  });

  it("tells a layer finished only when the window's bottom reaches the layer's own bottom", () => {
    const p = page({ layers: THREE });
    p.paint();
    // The layer's bottom is HEAD + 2000, the window's is scrollY + 800: reached from scrollY 1400.
    p.scrollTo(1300);
    expect(p.events).toEqual([reached("stories")]);
    p.scrollTo(1399);
    expect(p.events).toEqual([reached("stories"), finished("stories")]);
    // Scrolling on, or back, tells it no more than once.
    p.scrollTo(1400);
    p.scrollTo(0);
    p.scrollTo(1400);
    expect(p.events).toEqual([reached("stories"), finished("stories")]);
  });

  it("does not take the layers before the current one as finished, as the progress bar draws them full", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.skip();
    p.paint();

    // The bar draws stories full once topics shows; stories was never read to its end.
    expect(p.events).toEqual([reached("stories"), reached("topics")]);
    p.n();
    expect(p.events).toEqual([reached("stories"), reached("topics"), reached("glance")]);
  });

  it("does not count a layer left by Skip, by N, or by a link to a later layer, at any scroll position", () => {
    for (const leave of [(p) => p.skip(), (p) => p.n(), (p) => p.jump("topics-1", 100)]) {
      const p = page({ layers: THREE });
      p.paint();
      p.scrollTo(1000);
      leave(p);
      p.paint();
      p.scrollTo(300);

      expect(p.events.filter((event) => event.finished && event.layer === "stories")).toEqual([]);
      expect(p.events[1]).toEqual(reached("topics"));
    }
  });

  it("does not take the previous layer's scroll position for a bottom reached in the next", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.scrollTo(1400);
    expect(p.events).toEqual([reached("stories"), finished("stories")]);

    // Topics is 1500 tall: at the old position, clamped to its own end, the window's bottom is past it.
    p.skip();
    p.paint();

    expect(p.shown()).toBe(1);
    expect(p.scrollY()).toBe(0);
    expect(p.events).toEqual([reached("stories"), finished("stories"), reached("topics")]);
  });

  it("does not take a link's jump from the bottom of one layer for a bottom reached in the target's", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.scrollTo(1400);

    p.jump("glance-1", 100);
    p.paint();

    expect(p.shown()).toBe(2);
    expect(p.events).toEqual([reached("stories"), finished("stories"), reached("glance")]);
    // Read to the end of it from there, it is finished.
    p.scrollTo(1000);
    expect(p.events.at(-1)).toEqual(finished("glance"));
  });

  it("tells a layer shorter than the window finished once the window has settled on it", () => {
    const p = page({ layers: [{ ...THREE[0], height: 300 }, ...THREE.slice(1)] });
    expect(p.events).toEqual([reached("stories")]);

    p.paint();

    expect(p.events).toEqual([reached("stories"), finished("stories")]);
  });

  it("does not tell the layer a Back lands at the end of as finished, though the window's bottom is then at its bottom", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.skip();
    p.paint();
    p.back();
    p.paint();

    expect(p.shown()).toBe(0);
    expect(p.scrollY()).toBe(1400);
    expect(p.events).toEqual([reached("stories"), reached("topics")]);
    // The showing that began at the bottom stays unread, whatever the reader does in it.
    p.scrollTo(0);
    p.scrollTo(1400);
    expect(p.events).toEqual([reached("stories"), reached("topics")]);
  });

  it("does not tell a layer finished when Back lands on it after the page's own Skip, with no scroll between", () => {
    const p = page({ layers: THREE });
    p.skip();
    p.back();
    p.paint();

    expect(p.events.filter((event) => event.finished)).toEqual([]);
  });

  it("tells a layer finished when it is shown from above after a Back landed on it, and read to its bottom", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.skip();
    p.paint();
    p.back();
    p.paint();
    expect(p.events.filter((event) => event.finished)).toEqual([]);

    // A link to an item of the layer shows it from above, as a Skip into it would.
    p.jump("topics-1", 100);
    p.paint();
    p.scrollTo(700);
    expect(p.events.filter((event) => event.finished)).toEqual([finished("topics")]);
    p.jump("stories-1", 100);
    p.paint();
    p.scrollTo(1400);
    expect(p.events.filter((event) => event.finished)).toEqual([finished("topics"), finished("stories")]);
  });

  it("keeps a layer shown from above as finished at its bottom, and the layer Back then lands on as not", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.skip();
    p.paint();
    p.scrollTo(700);
    expect(p.events.at(-1)).toEqual(finished("topics"));

    p.back();
    p.paint();
    expect(p.events.filter((event) => event.finished)).toEqual([finished("topics")]);
  });

  it("keeps the progress bar and the scroll position of a Back as they were", () => {
    const p = page({ layers: THREE });
    p.paint();
    p.skip();
    p.paint();
    p.back();
    p.paint();

    expect(p.scrollY()).toBe(1400);
    expect(p.bar()).toEqual(["100%", "0%", "0%"]);
  });

  it("brings a link's item under the bars again when the page grows after a load on its hash, and draws the layer's progress", () => {
    const layers = THREE.map((layer) => ({ ...layer }));
    const p = page({ layers, land: { id: "glance-1", at: 900 } });
    p.paint();

    // Glance is 1200 tall plus the footer: the window can scroll to 450 only, short of the item's 860.
    expect(p.shown()).toBe(2);
    expect(p.scrollY()).toBe(450);
    expect(p.watching()).toBe(1);

    layers[2].height = 2000;
    expect(() => p.grow()).not.toThrow();

    expect(p.scrollY()).toBe(860);
    // The callback's own settle ran render(): the bar is drawn at the window's new bottom.
    expect(p.bar()[2]).toBe(`${((860 + WINDOW) / 2000) * 100}%`);
  });

  it("stops bringing the item under the bars once the reader has moved the page", () => {
    const layers = THREE.map((layer) => ({ ...layer }));
    const p = page({ layers, land: { id: "glance-1", at: 900 } });
    p.paint();

    p.scrollTo(300);
    layers[2].height = 2000;
    p.grow();

    expect(p.scrollY()).toBe(300);
    expect(p.watching()).toBe(0);
  });

  it("tells nothing for Tracking, which is no layer, and nothing for a page with no layered section", () => {
    const without = page({ layers: [] });
    without.paint();
    without.scrollTo(100);
    expect(without.events).toEqual([]);

    const tracked = page({ layers: THREE });
    tracked.paint();
    expect(tracked.events).toEqual([reached("stories")]);
  });

  it("keeps a page of one layer to that layer's own key", () => {
    const p = page({ layers: [THREE[1]], hasTracking: false });
    p.paint();
    p.scrollTo(950);

    expect(p.events).toEqual([reached("topics"), finished("topics")]);
  });
});
