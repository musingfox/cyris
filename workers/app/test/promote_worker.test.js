// The promote Worker's two bearers (ADR-0072): the app's vote bearer opens POST /promote only, and
// the container's sync bearer opens GET /promotions and POST /ack only. No answer is open to
// another origin, and the one bearer the Worker used to take opens nothing.
import { describe, it, expect, vi } from "vitest";
import "./timing_safe_equal_stub.js";
import promote from "../../promote/src/index.js";

const VOTE = "vote-bearer";
const SYNC = "sync-bearer";
const OLD = "the-old-single-bearer";
const URL_VOTED = "https://example.com/a";

function queue() {
  const entries = new Map();
  return {
    entries,
    async put(key, value) {
      entries.set(key, value);
    },
    async get(key) {
      return entries.get(key) ?? null;
    },
    async delete(key) {
      entries.delete(key);
    },
    async list({ prefix = "" } = {}) {
      return { keys: [...entries.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })) };
    },
  };
}

const bearer = (token) => ({ Authorization: `Bearer ${token}` });

// The three routes, each as a request carrying the given bearer.
const ROUTES = {
  vote: (token) => ({
    method: "POST",
    path: "/promote",
    headers: { ...bearer(token), "Content-Type": "application/json" },
    body: JSON.stringify({ url: URL_VOTED, vote: "up" }),
  }),
  list: (token) => ({ method: "GET", path: "/promotions", headers: bearer(token) }),
  ack: (token) => ({
    method: "POST",
    path: "/ack",
    headers: { ...bearer(token), "Content-Type": "application/json" },
    body: JSON.stringify({ urls: [URL_VOTED] }),
  }),
};

async function call(route, token, env) {
  const { method, path, headers, body } = ROUTES[route](token);
  return promote.fetch(new Request(`https://promote.example${path}`, { method, headers, body }), env);
}

function deployment(extra = {}) {
  const kv = queue();
  return { kv, env: { PROMOTE_VOTE_TOKEN: VOTE, PROMOTE_SYNC_TOKEN: SYNC, PROMOTIONS: kv, ...extra } };
}

describe("each route takes its own bearer", () => {
  it("queues a vote for the vote bearer", async () => {
    const { kv, env } = deployment();
    expect((await call("vote", VOTE, env)).status).toBe(200);
    expect(kv.entries.size).toBe(1);
  });

  it("lists and acknowledges for the sync bearer", async () => {
    const { kv, env } = deployment();
    await call("vote", VOTE, env);

    const listed = await call("list", SYNC, env);
    expect(listed.status).toBe(200);
    expect((await listed.json()).map((v) => v.url)).toEqual([URL_VOTED]);

    expect((await call("ack", SYNC, env)).status).toBe(200);
    expect(kv.entries.size).toBe(0);
  });
});

describe("a bearer opens nothing outside its own routes", () => {
  it("refuses the sync bearer on a vote, and queues nothing", async () => {
    const { kv, env } = deployment();
    expect((await call("vote", SYNC, env)).status).toBe(401);
    expect(kv.entries.size).toBe(0);
  });

  it.each(["list", "ack"])("refuses the vote bearer on %s, and reads or deletes nothing", async (route) => {
    const { kv, env } = deployment();
    await call("vote", VOTE, env);

    const refused = await call(route, VOTE, env);

    expect(refused.status).toBe(401);
    expect(await refused.text()).not.toContain(URL_VOTED);
    expect(kv.entries.size).toBe(1);
  });
});

describe("the old single bearer is accepted nowhere", () => {
  it.each(Object.keys(ROUTES))("refuses it on %s while it is still set as PROMOTE_TOKEN", async (route) => {
    const { kv, env } = deployment({ PROMOTE_TOKEN: OLD });
    expect((await call(route, OLD, env)).status).toBe(401);
    expect(kv.entries.size).toBe(0);
  });

  it.each(Object.keys(ROUTES))("refuses it on %s when only PROMOTE_TOKEN is set", async (route) => {
    const { env } = deployment({ PROMOTE_VOTE_TOKEN: undefined, PROMOTE_SYNC_TOKEN: undefined, PROMOTE_TOKEN: OLD });
    expect((await call(route, OLD, env)).status).toBe(401);
  });
});

describe("an unset secret opens nothing", () => {
  it.each([
    ["vote", "PROMOTE_VOTE_TOKEN"],
    ["list", "PROMOTE_SYNC_TOKEN"],
    ["ack", "PROMOTE_SYNC_TOKEN"],
  ])("refuses the literal 'undefined' on %s without %s", async (route, name) => {
    const { env } = deployment({ [name]: undefined });
    expect((await call(route, "undefined", env)).status).toBe(401);
  });
});

describe("a bearer is compared in constant time", () => {
  it.each(Object.keys(ROUTES))("compares equal-length digests on %s, whatever length was sent", async (route) => {
    const compare = vi.spyOn(crypto.subtle, "timingSafeEqual");

    expect((await call(route, "x", deployment().env)).status).toBe(401);

    expect(compare.mock.calls.map(([a, b]) => [a.byteLength, b.byteLength])).toEqual([[32, 32]]);
    compare.mockRestore();
  });
});

describe("no answer is open to another origin", () => {
  it.each([
    ["an accepted vote", () => call("vote", VOTE, deployment().env)],
    ["a refused vote", () => call("vote", "wrong", deployment().env)],
    ["a list", () => call("list", SYNC, deployment().env)],
    ["an unknown route", () => promote.fetch(new Request("https://promote.example/nope", { headers: bearer(VOTE) }), deployment().env)],
    [
      "a preflight",
      () =>
        promote.fetch(
          new Request("https://promote.example/promote", {
            method: "OPTIONS",
            headers: { Origin: "https://elsewhere.example", "Access-Control-Request-Method": "POST" },
          }),
          deployment().env,
        ),
    ],
  ])("sends no Access-Control header on %s", async (_name, answer) => {
    const headers = [...(await answer()).headers.keys()];
    expect(headers.filter((h) => h.startsWith("access-control-"))).toEqual([]);
  });
});

// What a vote may carry into the queue. The run's sync skips and acknowledges an entry it cannot
// read, so the vote behind it would be lost: it is refused here instead. The local server refuses
// the same bodies with the same words (workers/app/test/vote_cases.json).
describe("a vote that the sync could not read is refused, and queues nothing", () => {
  const vote = (body, env) =>
    promote.fetch(
      new Request("https://promote.example/promote", {
        method: "POST",
        headers: { ...bearer(VOTE), "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      env,
    );

  it.each([
    ["a number", 3],
    ["a boolean", true],
    ["a list", ["https://example.com/a"]],
    ["an object", { href: "https://example.com/a" }],
  ])("refuses a url that is %s", async (_name, url) => {
    const { kv, env } = deployment();
    const resp = await vote({ url, vote: "up" }, env);
    expect(resp.status).toBe(400);
    expect(await resp.json()).toEqual({ error: "bad url" });
    expect(kv.entries.size).toBe(0);
  });

  it.each([
    ["no scheme", "example.com/a"],
    ["a scheme the digest never links", "ftp://example.com/a"],
    ["a script", "javascript:alert(1)"],
    ["no host", "https://"],
    ["an unpaired high surrogate", "https://example.com/\ud800"],
    ["an unpaired low surrogate", "https://example.com/\udc00x"],
  ])("refuses a url with %s", async (_name, url) => {
    const { kv, env } = deployment();
    const resp = await vote({ url, vote: "up" }, env);
    expect(resp.status).toBe(400);
    expect(await resp.json()).toEqual({ error: "bad url" });
    expect(kv.entries.size).toBe(0);
  });

  it.each([
    ["a number", 20260101],
    ["a list", ["2026-11-24"]],
    ["an unpaired surrogate", "2026-\ud800"],
  ])("refuses a digest_date that is %s", async (_name, digest_date) => {
    const { kv, env } = deployment();
    const resp = await vote({ url: URL_VOTED, vote: "up", digest_date }, env);
    expect(resp.status).toBe(400);
    expect(await resp.json()).toEqual({ error: "bad digest_date" });
    expect(kv.entries.size).toBe(0);
  });

  it.each([
    ["an up vote", { vote: "up" }, "up"],
    ["a down vote", { vote: "down" }, "down"],
    ["a vote-less body, which older pages send", {}, "deep"],
    ["a null digest_date", { vote: "up", digest_date: null }, "up"],
    ["a string digest_date", { vote: "up", digest_date: "2026-11-24" }, "up"],
  ])("queues %s", async (_name, rest, queued) => {
    const { kv, env } = deployment();
    const resp = await vote({ url: URL_VOTED, ...rest }, env);
    expect(resp.status).toBe(200);
    expect([...kv.entries.values()].map((v) => JSON.parse(v).vote)).toEqual([queued]);
  });

  it("still queues the synthetic url a newsletter article without a web link posts", async () => {
    const { kv, env } = deployment();
    const resp = await vote({ url: "newsletter:abc123", vote: "up" }, env);
    expect(resp.status).toBe(200);
    expect([...kv.entries.values()].map((v) => JSON.parse(v).url)).toEqual(["newsletter:abc123"]);
  });
});
