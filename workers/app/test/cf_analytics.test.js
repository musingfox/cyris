import { afterEach, describe, expect, it, vi } from "vitest";
import { ANALYTICS_TIMEOUT_MS, workerTraffic } from "../src/cf_analytics.js";

const NOW = new Date("2026-12-10T09:30:00Z");
const TOKEN = "cf-analytics-SECRET";
const ACCOUNT = "acct-1";
const SCRIPT = "cyris-hosted";

// What the GraphQL API answers for the four aliases of the one query, wall time in microseconds.
const ANSWER = {
  data: {
    viewer: {
      accounts: [
        {
          traffic: [
            { dimensions: { date: "2026-12-09" }, sum: { requests: 1000, errors: 3 }, quantiles: { wallTimeP50: 12000, wallTimeP95: 80500, wallTimeP99: 250000 } },
            { dimensions: { date: "2026-12-10" }, sum: { requests: 40, errors: 0 }, quantiles: { wallTimeP50: 9000, wallTimeP95: 30000, wallTimeP99: 31000 } },
          ],
          errors5xx: [{ dimensions: { date: "2026-12-09" }, sum: { requests: 7 } }],
          cron: [
            { dimensions: { status: "success" }, sum: { requests: 23 } },
            { dimensions: { status: "exceededCpu" }, sum: { requests: 2 } },
          ],
          window: [{ sum: { requests: 1040 }, quantiles: { wallTimeP50: 11500, wallTimeP95: 79000, wallTimeP99: 250500 } }],
        },
      ],
    },
  },
  errors: null,
};

// A fetch that answers with `body` as `status`, and the requests it was asked.
function stub(body, status = 200) {
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url, init, body: init?.body ? JSON.parse(init.body) : null });
    return new Response(typeof body === "string" ? body : JSON.stringify(body), { status });
  };
  return { fetch, calls };
}
const read = (fetch, extra = {}) => workerTraffic({ accountId: ACCOUNT, token: TOKEN, scriptName: SCRIPT, now: NOW, fetch, ...extra });

afterEach(() => vi.useRealTimers());

describe("workerTraffic", () => {
  it("asks for the Worker's last 30 UTC days with the token as a bearer, and keeps the token out of the body", async () => {
    const { fetch, calls } = stub(ANSWER);

    await read(fetch);

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe("https://api.cloudflare.com/client/v4/graphql");
    expect(calls[0].init.method).toBe("POST");
    expect(calls[0].init.headers.authorization).toBe(`Bearer ${TOKEN}`);
    expect(calls[0].body.variables).toMatchObject({ a: ACCOUNT, s: SCRIPT, from: "2026-11-11T00:00:00Z" });
    expect(JSON.stringify(calls[0].body)).not.toContain(TOKEN);
  });

  it("answers the 30 days ending with now's UTC day, oldest first, with wall time in milliseconds and the days with no traffic zero-filled", async () => {
    const { fetch } = stub(ANSWER);

    const { daily } = await read(fetch);

    expect(daily).toHaveLength(30);
    expect(daily[0]).toEqual({ date: "2026-11-11", requests: 0, errors_5xx: 0, exceptions: 0, p50_ms: null, p95_ms: null, p99_ms: null });
    expect(daily[28]).toEqual({ date: "2026-12-09", requests: 1000, errors_5xx: 7, exceptions: 3, p50_ms: 12, p95_ms: 80.5, p99_ms: 250 });
    expect(daily[29]).toEqual({ date: "2026-12-10", requests: 40, errors_5xx: 0, exceptions: 0, p50_ms: 9, p95_ms: 30, p99_ms: 31 });
  });

  it("answers the window's own wall-time quantiles in milliseconds, from the query with no dimensions", async () => {
    const { fetch, calls } = stub(ANSWER);

    const { window } = await read(fetch);

    expect(window).toEqual({ requests: 1040, p50_ms: 11.5, p95_ms: 79, p99_ms: 250.5 });
    expect(calls[0].body.query).toMatch(/window: workersInvocationsAdaptive\(limit: 1, filter: \{[^}]*\}\) \{\s*sum \{ requests \}/);
  });

  it("has no window quantiles, and no requests, when the window has no row", async () => {
    const { fetch } = stub({ data: { viewer: { accounts: [{ ...ANSWER.data.viewer.accounts[0], window: [] }] } } });

    expect((await read(fetch)).window).toEqual({ requests: 0, p50_ms: null, p95_ms: null, p99_ms: null });
  });

  it("takes the 5xx count of a day from the second list, merged by date, and zero for a day it does not name", async () => {
    const { fetch } = stub({
      data: { viewer: { accounts: [{ ...ANSWER.data.viewer.accounts[0], errors5xx: [] }] } },
    });

    const { daily } = await read(fetch);

    expect(daily.map((day) => day.errors_5xx)).toEqual(Array(30).fill(0));
  });

  it("counts the cron runs and those whose status is not success", async () => {
    const { fetch } = stub(ANSWER);

    expect((await read(fetch)).cron).toEqual({ runs: 25, failed: 2 });
  });

  it("answers an empty window, not an error, when Cloudflare has no rows at all", async () => {
    const { fetch } = stub({ data: { viewer: { accounts: [{ traffic: [], errors5xx: [], cron: [], window: [] }] } } });

    const answer = await read(fetch);

    expect(answer.daily.every((day) => day.requests === 0 && day.p95_ms === null)).toBe(true);
    expect(answer.cron).toEqual({ runs: 0, failed: 0 });
  });

  it.each([
    ["no token", { token: "" }, "CLOUDFLARE_ANALYTICS_TOKEN"],
    ["no account id", { accountId: undefined }, "account"],
    ["no script name", { scriptName: undefined }, "script"],
  ])("is unavailable with %s, and asks nothing", async (_, input, word) => {
    const { fetch, calls } = stub(ANSWER);

    const answer = await read(fetch, input);

    expect(Object.keys(answer)).toEqual(["unavailable"]);
    expect(answer.unavailable).toContain(word);
    expect(calls).toEqual([]);
  });

  it("is unavailable on a 403, with the words of its body and without the token", async () => {
    const { fetch } = stub({ success: false, errors: [{ code: 10000, message: `Authentication error for ${TOKEN}` }] }, 403);

    const { unavailable } = await read(fetch);

    expect(unavailable).toContain("403");
    expect(unavailable).toContain("Authentication error");
    expect(unavailable).not.toContain(TOKEN);
  });

  it("reads the body of a refusal that is not JSON before it decides, and keeps the reason short", async () => {
    const { fetch } = stub("x".repeat(5000), 502);

    const { unavailable } = await read(fetch);

    expect(unavailable).toContain("502");
    expect(unavailable.length).toBeLessThan(300);
  });

  it("is unavailable when the answer carries GraphQL errors, though its status is 200", async () => {
    const { fetch } = stub({ data: null, errors: [{ message: "unknown field wallTimeP50" }] });

    expect((await read(fetch)).unavailable).toContain("unknown field wallTimeP50");
  });

  it.each([
    ["not JSON", "<html>"],
    ["no data", {}],
    ["no account", { data: { viewer: { accounts: [] } } }],
    ["a row with no date", { data: { viewer: { accounts: [{ ...ANSWER.data.viewer.accounts[0], traffic: [{ sum: {} }] }] } } }],
  ])("is unavailable on a malformed body: %s", async (_, body) => {
    const { fetch } = stub(body);

    const answer = await read(fetch);

    expect(Object.keys(answer)).toEqual(["unavailable"]);
  });

  const account = () => structuredClone(ANSWER.data.viewer.accounts[0]);
  const answering = (change) => {
    const changed = account();
    change(changed);
    return { data: { viewer: { accounts: [changed] } } };
  };

  it.each(["traffic", "errors5xx", "cron", "window"])("is unavailable, not an empty window, when the answer lacks the %s list it asked for", async (alias) => {
    const { fetch } = stub(answering((changed) => delete changed[alias]));

    const answer = await read(fetch);

    expect(Object.keys(answer)).toEqual(["unavailable"]);
    expect(answer.unavailable).toContain(alias);
  });

  it.each([
    ["a request count that is text", (a) => (a.traffic[0].sum.requests = "abc")],
    ["a negative request count", (a) => (a.traffic[0].sum.requests = -1)],
    ["an exception count that is not a number", (a) => (a.traffic[0].sum.errors = null)],
    ["a quantile that is text", (a) => (a.traffic[0].quantiles.wallTimeP95 = "slow")],
    ["a negative quantile", (a) => (a.traffic[0].quantiles.wallTimeP50 = -5)],
    ["a 5xx count that is text", (a) => (a.errors5xx[0].sum.requests = "7")],
    ["a cron count that is negative", (a) => (a.cron[0].sum.requests = -2)],
    ["a window count that is text", (a) => (a.window[0].sum.requests = "1040")],
    ["a window quantile that is not finite", (a) => (a.window[0].quantiles.wallTimeP99 = Infinity)],
    ["a window quantile that is missing", (a) => delete a.window[0].quantiles.wallTimeP99],
  ])("is unavailable on %s", async (_, change) => {
    const { fetch } = stub(answering(change));

    expect(Object.keys(await read(fetch))).toEqual(["unavailable"]);
  });

  it("is unavailable when fetch throws", async () => {
    const answer = await read(async () => {
      throw new Error("connection reset");
    });

    expect(answer.unavailable).toContain("connection reset");
  });

  it("gives up on an answer that never comes, after the time it is allowed", async () => {
    vi.useFakeTimers();
    const pending = read(() => new Promise(() => {}));

    await vi.advanceTimersByTimeAsync(ANALYTICS_TIMEOUT_MS);

    expect((await pending).unavailable).toContain(String(ANALYTICS_TIMEOUT_MS));
  });
});
