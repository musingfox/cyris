import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, it, expect, vi } from "vitest";

// The reading script of an issue page, as the template holds it: the one <script> of
// _reading_script.html.j2, which has no template syntax in it, run against a page's globals made
// by hand. A browser decides none of this; what is held here is what the script does with the
// events and the <meta> tags it is given.
const TEMPLATE = readFileSync(
  new URL("../../../src/cyris/adapters/output/templates/_reading_script.html.j2", import.meta.url),
  "utf8",
);
const SCRIPT = /<script>([\s\S]*)<\/script>/.exec(TEMPLATE)[1];

// A page of `metas`, a name to content map, at the clock `now`, visible unless `state` says not.
function page({ metas = {}, state = "visible", beacon } = {}) {
  const clock = { now: 0 };
  const handlers = { document: {}, window: {} };
  const sent = [];
  const doc = {
    visibilityState: state,
    querySelector: (selector) => {
      const name = /name="([^"]+)"/.exec(selector)?.[1];
      return name in metas ? { content: metas[name] } : null;
    },
    addEventListener: (type, handler) => (handlers.document[type] = [...(handlers.document[type] ?? []), handler]),
  };
  const win = { addEventListener: (type, handler) => (handlers.window[type] = [...(handlers.window[type] ?? []), handler]) };
  const navigator = { sendBeacon: beacon ?? ((url, body) => (sent.push({ url, body }), true)) };
  const location = { host: "app.example.test" };
  runInNewContext(SCRIPT, { document: doc, window: win, navigator, location, performance: { now: () => clock.now }, JSON, Math, Set, RegExp });
  const fire = (target, type, event = { type }) => (handlers[target][type] ?? []).forEach((handler) => handler(event));
  return {
    sent,
    handlers,
    advance: (ms) => (clock.now += ms),
    hide: () => ((doc.visibilityState = "hidden"), fire("document", "visibilitychange")),
    show: () => ((doc.visibilityState = "visible"), fire("document", "visibilitychange")),
    pagehide: () => fire("window", "pagehide"),
    // An input of the reader's: any of the events the script takes for one.
    input: (type = "scroll") => fire("window", type),
    // A click or a middle click on `href`, an <a> inside the issue's <main> unless `outside` says it is not.
    link: (href, { type = "click", button = 0, outside = false } = {}) => {
      const url = new URL(href);
      const anchor = { href: url.href, protocol: url.protocol, host: url.host };
      const target = { closest: (selector) => (selector === "main a[href]" && !outside ? anchor : null) };
      fire("document", type, { type, button, target });
    },
    // What the layers script tells: `cyris:layer` on the document.
    layer: (detail) => fire("document", "cyris:layer", { type: "cyris:layer", detail }),
    report: () => {
      doc.visibilityState = "hidden";
      fire("document", "visibilitychange");
      return JSON.parse(sent.at(-1).body);
    },
  };
}

const WITH_VIEW = { "cyris-view": "view-1", "cyris-vote-token": "token-1" };

describe("the reading script", () => {
  it("does nothing on a page with no cyris-view meta: no listener, no request", () => {
    for (const metas of [{}, { "cyris-vote-token": "token-1" }]) {
      const p = page({ metas });
      expect(p.handlers).toEqual({ document: {}, window: {} });
      p.advance(5000);
      p.hide();
      p.pagehide();
      expect(p.sent).toEqual([]);
    }
  });

  it("sends nothing from a page that holds a view but no vote token", () => {
    const p = page({ metas: { "cyris-view": "view-1" } });

    p.hide();
    p.pagehide();

    expect(p.sent).toEqual([]);
  });

  it("listens for both visibilitychange and pagehide, since Firefox closes a tab with the first alone", () => {
    const p = page({ metas: WITH_VIEW });

    expect(Object.keys(p.handlers.document)).toContain("visibilitychange");
    expect(Object.keys(p.handlers.window)).toContain("pagehide");
  });

  it("takes a scroll, a key, a pointer, a touch and a wheel for the reader's input, and nothing else", () => {
    const p = page({ metas: WITH_VIEW });

    expect(Object.keys(p.handlers.window).sort()).toEqual(
      ["keydown", "pagehide", "pointerdown", "pointermove", "scroll", "touchmove", "touchstart", "wheel"].sort(),
    );
    expect(Object.keys(p.handlers.document).sort()).toEqual(["auxclick", "click", "cyris:layer", "visibilitychange"]);
  });

  it("sends the report as a JSON.stringify string, never a Blob, which would be preflighted and lost", () => {
    const p = page({ metas: WITH_VIEW });
    p.advance(7000);

    p.hide();

    expect(p.sent).toHaveLength(1);
    const [{ url, body }] = p.sent;
    expect(url).toBe("/api/read");
    expect(typeof body).toBe("string");
    expect(JSON.parse(body)).toEqual({ token: "token-1", view: "view-1", visible_ms: 7000, clicks: 0, layers: {} });
  });

  it("reports on visibilitychange alone, as Firefox closing a tab fires it, and on pagehide alone", () => {
    const hidden = page({ metas: WITH_VIEW });
    hidden.advance(1500);
    hidden.hide();
    const left = page({ metas: WITH_VIEW });
    left.advance(2500);
    left.pagehide();

    expect(JSON.parse(hidden.sent[0].body).visible_ms).toBe(1500);
    expect(JSON.parse(left.sent[0].body).visible_ms).toBe(2500);
  });

  it("counts only the time the page was visible, across hidden and visible again", () => {
    const p = page({ metas: WITH_VIEW });
    p.advance(5000);
    p.hide();
    p.advance(600000);
    p.show();
    // Coming back is no input: the reader scrolls, and the count runs from there.
    p.input("scroll");
    p.advance(3000);
    p.hide();
    p.pagehide();

    expect(p.sent.map((s) => JSON.parse(s.body).visible_ms)).toEqual([5000, 8000, 8000]);
  });

  it("counts from the first paint of a page opened hidden, in a background tab, only once it is shown", () => {
    const p = page({ metas: WITH_VIEW, state: "hidden" });
    p.advance(90000);
    p.show();
    p.advance(2000);
    p.hide();

    expect(JSON.parse(p.sent[0].body).visible_ms).toBe(2000);
  });

  describe("the reader's idle time", () => {
    const MINUTE = 60 * 1000;

    it("stops at the fifth minute with no input, keeping those five, and leaves out the rest", () => {
      const p = page({ metas: WITH_VIEW });
      p.advance(2 * MINUTE);
      p.input("scroll");
      p.advance(30 * MINUTE);

      expect(p.report().visible_ms).toBe(7 * MINUTE);
    });

    it("counts a quiet stretch of just under five minutes whole, and one of exactly five too", () => {
      const under = page({ metas: WITH_VIEW });
      under.advance(5 * MINUTE - 1);
      const exact = page({ metas: WITH_VIEW });
      exact.advance(5 * MINUTE);

      expect(under.report().visible_ms).toBe(5 * MINUTE - 1);
      expect(exact.report().visible_ms).toBe(5 * MINUTE);
    });

    it("starts again at the next input, and counts the time after it", () => {
      const p = page({ metas: WITH_VIEW });
      p.advance(20 * MINUTE);
      p.input("keydown");
      p.advance(3 * MINUTE);

      expect(p.report().visible_ms).toBe(5 * MINUTE + 3 * MINUTE);
    });

    it("is kept alive by an input every few minutes, and an input is each of the five kinds", () => {
      const p = page({ metas: WITH_VIEW });
      for (const type of ["scroll", "keydown", "pointerdown", "pointermove", "touchstart", "touchmove", "wheel"]) {
        p.advance(4 * MINUTE);
        p.input(type);
      }

      expect(p.report().visible_ms).toBe(28 * MINUTE);
    });

    it("does not count a quiet stretch more than once across several idle spells", () => {
      const p = page({ metas: WITH_VIEW });
      p.advance(10 * MINUTE);
      p.input("scroll");
      p.advance(10 * MINUTE);
      p.input("scroll");
      p.advance(1 * MINUTE);

      expect(p.report().visible_ms).toBe(5 * MINUTE + 5 * MINUTE + 1 * MINUTE);
    });

    it("counts nothing while the page is hidden, and the quiet time runs on through it", () => {
      const p = page({ metas: WITH_VIEW });
      p.advance(MINUTE);
      p.hide();
      p.advance(30 * MINUTE);
      p.show();
      // No input since the first minute: the quiet stretch ended long ago, so the page counts none until one.
      p.advance(3 * MINUTE);
      expect(JSON.parse(p.sent.at(-1).body).visible_ms).toBe(MINUTE);
      p.input("scroll");
      p.advance(2 * MINUTE);
      p.hide();

      expect(JSON.parse(p.sent.at(-1).body).visible_ms).toBe(3 * MINUTE);
    });

    it("reports the same time sent twice by the two events that end a page", () => {
      const p = page({ metas: WITH_VIEW });
      p.advance(10 * MINUTE);
      p.hide();
      p.pagehide();

      expect(p.sent.map((s) => JSON.parse(s.body).visible_ms)).toEqual([5 * MINUTE, 5 * MINUTE]);
    });
  });

  describe("the clicks", () => {
    it("counts each distinct external link once, for a click and for a middle click, whatever the count of presses", () => {
      const p = page({ metas: WITH_VIEW });
      p.link("https://news.example/a");
      p.link("https://news.example/a");
      p.link("https://news.example/a", { type: "auxclick", button: 1 });
      p.link("https://news.example/b", { type: "auxclick", button: 1 });
      p.link("https://other.example/a#frag");

      expect(p.report().clicks).toBe(3);
    });

    it("does not count a right click, the page's own site, a link outside main, or a mailto", () => {
      const p = page({ metas: WITH_VIEW });
      p.link("https://news.example/a", { type: "auxclick", button: 2 });
      p.link("https://app.example.test/issues");
      p.link("https://news.example/a", { outside: true });
      p.link("mailto:someone@example.com");

      expect(p.report().clicks).toBe(0);
    });

    it("keeps no address in the report: only a count leaves the page", () => {
      const p = page({ metas: WITH_VIEW });
      p.link("https://news.example/secret-path?token=abc");
      p.link("https://news.example/secret-path?token=abc", { type: "auxclick", button: 1 });
      p.hide();

      expect(p.sent).toHaveLength(1);
      expect(p.sent[0].body).not.toMatch(/news\.example|secret-path|abc/);
      expect(JSON.parse(p.sent[0].body).clicks).toBe(1);
    });
  });

  describe("the layers", () => {
    it("reports what the layers script told, by its data-layer key, as booleans", () => {
      const p = page({ metas: WITH_VIEW });
      p.layer({ layer: "stories", reached: true });
      p.layer({ layer: "topics", reached: true });
      p.layer({ layer: "stories", finished: true });

      expect(p.report().layers).toEqual({
        stories: { reached: true, finished: true },
        topics: { reached: true, finished: false },
      });
    });

    it("reports {} before any layer is told, and never takes back a flag it holds", () => {
      const p = page({ metas: WITH_VIEW });
      expect(JSON.parse(JSON.stringify(p.report().layers))).toEqual({});

      p.layer({ layer: "glance", finished: true });
      p.layer({ layer: "glance", reached: false, finished: false });

      expect(p.report().layers).toEqual({ glance: { reached: true, finished: true } });
    });
  });

  it("does not throw when the browser refuses the beacon", () => {
    const p = page({
      metas: WITH_VIEW,
      beacon: vi.fn(() => {
        throw new Error("blocked");
      }),
    });

    expect(() => p.hide()).not.toThrow();
  });
});
