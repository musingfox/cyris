// The hosted settings page's Inbox card (src/cyris/entrypoints/static/inbox.js): every value a mail
// carries is set as text, and a link only as an http(s) href, so nothing of the mail runs in the
// page (ADR-0062). The page's `#mail-tpl` is stood in for by a small element tree with the same
// `data-` slots, which tests/test_build_shared_settings.py holds the real template to.
import { describe, it, expect } from "vitest";
import { mailCard, webLink } from "../../../src/cyris/entrypoints/static/inbox.js";

// Just enough of the DOM for the card: an element tree whose markup can never be set.
class Element {
  constructor(tag, attributes = {}, children = []) {
    this.tagName = tag.toUpperCase();
    this.attributes = { ...attributes };
    this.children = children;
    this.text = "";
    this.hidden = "hidden" in attributes;
  }
  get textContent() {
    return this.text + this.children.map((child) => child.textContent).join("");
  }
  set textContent(value) {
    this.children = [];
    this.text = String(value);
  }
  set innerHTML(_value) {
    throw new Error("the card set markup");
  }
  insertAdjacentHTML() {
    throw new Error("the card set markup");
  }
  append(...nodes) {
    for (const node of nodes) {
      if (typeof node === "string") {
        const text = new Element("#text");
        text.text = node;
        this.children.push(text);
      } else this.children.push(node);
    }
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null;
  }
  hasAttribute(name) {
    return Object.hasOwn(this.attributes, name);
  }
  // `[data-x]` alone, depth first.
  querySelector(selector) {
    const name = /^\[([a-z-]+)\]$/.exec(selector)[1];
    for (const child of this.children) {
      if (child.hasAttribute(name)) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  querySelectorAll(selector) {
    const tag = selector.toUpperCase();
    return this.children.flatMap((child) => [...(child.tagName === tag ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  cloneNode() {
    const copy = new Element(this.tagName, this.attributes, this.children.map((child) => child.cloneNode()));
    copy.text = this.text;
    copy.hidden = this.hidden;
    return copy;
  }
}

const doc = { createElement: (tag) => new Element(tag) };
const el = (tag, attributes, ...children) => new Element(tag, attributes, children);
const template = {
  content: {
    firstElementChild: el(
      "div",
      { class: "panel" },
      el("span", { "data-subject": "" }),
      el("p", { "data-from": "" }),
      el("p", { "data-notice-attachment": "", hidden: "" }),
      el("p", { "data-notice-sender": "", hidden: "" }),
      el("div", { "data-confirm-block": "", hidden: "" }, el("p", { "data-confirm": "" })),
      el("div", { "data-codes-block": "", hidden: "" }, el("ul", { "data-codes": "" })),
      el("div", { "data-links-block": "", hidden: "" }, el("ul", { "data-links": "" })),
      el("p", { "data-text": "" }),
      el("p", { "data-cut": "", hidden: "" }),
    ),
  },
};
const words = { from: (sender, when) => `${sender} · ${when}`, noSubject: "(no subject)", lang: "en" };

const mail = (fields) => ({
  sender: "letter@news.example",
  subject: "Confirm",
  received_at: "2026-12-02T06:00:00.000Z",
  text: "",
  cut: false,
  links: [],
  codes: [],
  notice: null,
  ...fields,
});

describe("a mail's card on the Inbox", () => {
  it("sets the subject, the sender and the text as text, whatever markup they hold", () => {
    const hostile = '<img src=x onerror="alert(1)">';
    const card = mailCard(doc, template, mail({ subject: hostile, sender: `${hostile}@x.example`, text: `<script>alert(2)</script>\nline two` }), words);

    expect(card.querySelector("[data-subject]").textContent).toBe(hostile);
    expect(card.querySelector("[data-from]").textContent).toMatch(/^<img src=x onerror="alert\(1\)">@x\.example · /);
    expect(card.querySelector("[data-text]").textContent).toBe("<script>alert(2)</script>\nline two");
    expect(card.querySelector("[data-cut]").hidden).toBe(true);
    expect(card.querySelector("[data-links-block]").hidden).toBe(true);
    expect(card.querySelector("[data-codes-block]").hidden).toBe(true);
    expect(card.querySelector("[data-confirm-block]").hidden).toBe(true);
  });

  it("puts the confirmation link first when the mail has no code, and leaves it in the list too", () => {
    const confirm = { url: "https://mail.example/mail/vf-AbC123-xyz", text: "" };
    const other = { url: "https://news.example/help", text: "Help" };
    const card = mailCard(doc, template, mail({ links: [other, confirm], confirm }), words);
    const first = card.querySelector("[data-confirm]").querySelectorAll("a");

    expect(card.querySelector("[data-confirm-block]").hidden).toBe(false);
    expect(first.map((a) => a.getAttribute("href"))).toEqual([confirm.url]);
    expect(first[0].getAttribute("rel")).toBe("noopener noreferrer");
    expect(card.querySelector("[data-links]").querySelectorAll("a")).toHaveLength(2);
  });

  it("leaves the confirmation block shut when the mail holds a code, or the link is no http(s) URL", () => {
    const confirm = { url: "https://mail.example/mail/vf-1", text: "" };
    const withCode = mailCard(doc, template, mail({ links: [confirm], confirm, codes: ["123456"] }), words);
    const unsafe = mailCard(doc, template, mail({ confirm: { url: "javascript:alert(1)", text: "Confirm" } }), words);

    expect(withCode.querySelector("[data-confirm-block]").hidden).toBe(true);
    expect(unsafe.querySelector("[data-confirm-block]").hidden).toBe(true);
    expect(unsafe.querySelector("[data-confirm]").querySelectorAll("a")).toEqual([]);
  });

  it("links only an http(s) URL, opened apart from the page and sending it no referrer", () => {
    const card = mailCard(
      doc,
      template,
      mail({
        links: [
          { url: "https://news.example/confirm?t=1", text: "Confirm subscription" },
          { url: "javascript:alert(1)", text: "Evil" },
          { url: "http://news.example/raw", text: "" },
        ],
      }),
      words,
    );
    const anchors = card.querySelector("[data-links]").querySelectorAll("a");

    expect(card.querySelector("[data-links-block]").hidden).toBe(false);
    expect(anchors.map((a) => [a.getAttribute("href"), a.textContent])).toEqual([
      ["https://news.example/confirm?t=1", "Confirm subscription"],
      ["http://news.example/raw", "http://news.example/raw"],
    ]);
    for (const anchor of anchors) {
      expect(anchor.getAttribute("rel")).toBe("noopener noreferrer");
      expect(anchor.getAttribute("referrerpolicy")).toBe("no-referrer");
      expect(anchor.getAttribute("target")).toBe("_blank");
    }
    // A link's text says where it goes too, so a mail cannot dress one up as another.
    expect(card.querySelector("[data-links]").textContent).toContain("news.example");
  });

  it("shows each code, a missing subject in the page's words, and says when the text was cut", () => {
    const card = mailCard(doc, template, mail({ subject: "", codes: ["123456789"], cut: true, text: "x" }), words);

    expect(card.querySelector("[data-subject]").textContent).toBe("(no subject)");
    expect(card.querySelector("[data-codes-block]").hidden).toBe(false);
    expect(card.querySelector("[data-codes]").textContent).toBe("123456789");
    expect(card.querySelector("[data-cut]").hidden).toBe(false);
  });

  it("shows the one notice the Worker chose, and none when it chose none", () => {
    const shown = (notice) => {
      const card = mailCard(doc, template, mail({ notice }), words);
      return ["attachment", "sender"].filter((name) => !card.querySelector(`[data-notice-${name}]`).hidden);
    };

    expect(shown("attachment")).toEqual(["attachment"]);
    expect(shown("sender")).toEqual(["sender"]);
    expect(shown(null)).toEqual([]);
    expect(shown(undefined)).toEqual([]);
  });

  it("takes only http and https as a web link", () => {
    expect(webLink("https://a.example/x")).toBe("https://a.example/x");
    expect(webLink("HTTP://A.example")).toBe("http://a.example/");
    for (const url of ["javascript:alert(1)", "data:text/html,x", "mailto:a@b.example", "/relative", "", "vbscript:x"]) {
      expect(webLink(url), url).toBeNull();
    }
  });
});
