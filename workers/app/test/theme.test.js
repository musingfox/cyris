import { afterEach, describe, it, expect, vi } from "vitest";
import PALETTES from "../../../src/cyris/adapters/output/palettes.json";
import { markTheme } from "../src/hosted_site.js";
import { THEMES, createTheme } from "../src/theme.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";

const ENV = { CLOUDFLARE_ACCOUNT_ID: "acct-1", CYRIS_STORE_DATABASE_ID: "db-1", CLOUDFLARE_API_TOKEN: "tok" };

// A D1 REST API answering every query with one settings row holding `value`, or none.
function answering(value) {
  const fetchImpl = async (url, init) => {
    fetchImpl.calls.push(JSON.parse(init.body));
    return Response.json({ success: true, result: [{ results: value === undefined ? [] : [{ value }], success: true }] });
  };
  fetchImpl.calls = [];
  return fetchImpl;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("the reader's theme, as a page reads it", () => {
  it("is System or one of the palettes", () => {
    expect(THEMES).toEqual(["system", ...Object.keys(PALETTES)]);
  });

  it.each(THEMES)("reads a stored %s", async (theme) => {
    const fetchImpl = answering(JSON.stringify(theme));

    expect(await createTheme({ env: ENV, fetchImpl }).current()).toBe(theme);
    expect(fetchImpl.calls).toEqual([{ sql: "SELECT value FROM settings WHERE key = ?", params: ["interface.theme"] }]);
  });

  it.each([
    ["no row", undefined],
    ["a name no palette has", '"blue"'],
    ["a number", "5"],
    ["markup", '"dark-1\\"><script>"'],
  ])("is System for %s", async (_, stored) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});

    expect(await createTheme({ env: ENV, fetchImpl: answering(stored) }).current()).toBe("system");
  });

  it("is read again once a save makes it forget", async () => {
    const fetchImpl = answering('"light-2"');
    const theme = createTheme({ env: ENV, fetchImpl });

    await theme.current();
    await theme.current();
    theme.forget();
    await theme.current();

    expect(fetchImpl.calls).toHaveLength(2);
  });
});

describe("a hosted page marked with the reader's theme", () => {
  it("carries it on <html>, where the head script reads it", async () => {
    vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
    const page = new Response('<!DOCTYPE html><html lang="en"><head></head><body></body></html>');

    const marked = await markTheme(page, "light-2").text();

    expect(marked).toMatch(/^<!DOCTYPE html><html(?=[^>]* lang="en")(?=[^>]* data-theme-saved="light-2")[^>]*><head><\/head><body><\/body><\/html>$/);
  });
});
