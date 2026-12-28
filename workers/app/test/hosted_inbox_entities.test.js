// The named entities an HTML newsletter part is read with in the Inbox preview: the common
// punctuation ones decode, an unknown one stays as written.
import { describe, it, expect } from "vitest";
import { readHtml } from "../src/hosted_inbox.js";

const DECODED = {
  zwnj: "",
  zwj: "",
  shy: "",
  ndash: "–",
  mdash: "—",
  lsquo: "‘",
  rsquo: "’",
  ldquo: "“",
  rdquo: "”",
  hellip: "…",
  copy: "©",
  reg: "®",
  trade: "™",
  bull: "•",
  middot: "·",
  laquo: "«",
  raquo: "»",
};

describe("readHtml named entities", () => {
  for (const [name, char] of Object.entries(DECODED)) {
    it(`decodes &${name}; in text and in link text`, () => {
      const { text, anchors } = readHtml(`<p>a&${name};b</p><a href="https://x.example/">c&${name};d</a>`);
      expect(text).toContain(`a${char}b`);
      expect(text).not.toContain("&");
      expect(anchors).toEqual([{ url: "https://x.example/", text: `c${char}d` }]);
    });
  }

  it("matches names without regard to case", () => {
    expect(readHtml("<p>&MDASH;&Copy;</p>").text).toBe("—©");
  });

  it("reads a sentence the way the Python side does", () => {
    expect(readHtml("<p>you&rsquo;re in &mdash; &copy; 2026</p>").text).toBe("you’re in — © 2026");
  });

  it("leaves an unknown entity as written", () => {
    expect(readHtml("<p>a &foo; b</p>").text).toBe("a &foo; b");
  });

  it("still decodes the original six", () => {
    expect(readHtml("<p>&amp;&lt;&gt;&quot;&apos;x&nbsp;y</p>").text).toBe("&<>\"'x y");
  });
});
