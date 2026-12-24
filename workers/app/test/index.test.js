import { afterEach, describe, it, expect, vi } from "vitest";
import { env } from "./cloudflare_workers_stub.js";
import worker, { CyrisContainer } from "../src/index.js";

function fakeContext(name) {
  const container = {
    running: false,
    starts: [],
    forwarded: [],
    start(options) {
      this.running = true;
      this.starts.push(options);
    },
    setInactivityTimeout: async () => {},
    monitor: () => new Promise(() => {}),
    getTcpPort: () => ({
      fetch: async (url, init) => {
        if (url !== "http://ping") container.forwarded.push({ url, init });
        return new Response("ok");
      },
    }),
  };
  return { container, id: { name }, waitUntil() {}, blockConcurrencyWhile: (run) => run() };
}

describe("the container's environment", () => {
  it("tells a ui instance it sits behind this Worker, and forwards the original URL", async () => {
    const ctx = fakeContext("ui");
    const request = new Request("https://cyris.example/settings");
    await new CyrisContainer(ctx, env).fetch(request);
    const [{ env: started }] = ctx.container.starts;
    expect(started.CYRIS_ROLE).toBe("ui");
    expect(started.CYRIS_BEHIND_APP_WORKER).toBe("true");
    expect(ctx.container.forwarded).toEqual([{ url: "http://cyris.example/settings", init: request }]);
  });

  it("does not depend on any binding, so a Preview without [vars] gets it too", async () => {
    expect(Object.keys(env)).toEqual([]);
    const ctx = fakeContext("ui");
    await new CyrisContainer(ctx, env).fetch(new Request("https://preview.example/settings"));
    expect(ctx.container.starts[0].env.CYRIS_BEHIND_APP_WORKER).toBe("true");
  });

  it("leaves it off a run instance, which serves nothing", async () => {
    const ctx = fakeContext("run");
    await new CyrisContainer(ctx, env).startRun({ CYRIS_ROLE: "run" });
    expect(ctx.container.starts[0].env.CYRIS_BEHIND_APP_WORKER).toBeUndefined();
  });
});

// The hosted cards gave Lifecycle hooks (onStop, onAbnormalStop, logFields) that only the hosted
// Worker passes. The default Worker passes none, so a stop logs the one line it logged before.
describe("the default Worker's container stop", () => {
  for (const [what, monitor, line] of [
    ["exits 0", () => Promise.resolve(), { exitCode: 0 }],
    [
      "exits non-zero",
      () => Promise.reject(Object.assign(new Error("exited"), { exitCode: 3 })),
      { exitCode: 3, reason: "Error: exited" },
    ],
  ]) {
    it(`logs only "container stopped" when its run ${what}, with no hook to call`, async () => {
      const log = vi.spyOn(console, "log").mockImplementation(() => {});
      const ctx = fakeContext("run");
      const waited = [];
      ctx.waitUntil = (promise) => waited.push(promise);
      ctx.container.monitor = monitor;
      const object = new CyrisContainer(ctx, env);
      object.lifecycle.listening = true;

      await object.startRun({ CYRIS_ROLE: "run" });
      await Promise.all(waited);

      expect(object.lifecycle).toMatchObject({ onStop: null, onAbnormalStop: null, logFields: {} });
      expect(log.mock.calls).toEqual([["container stopped", line]]);
      expect(object.lifecycle.listening).toBe(false);
      log.mockRestore();
    });
  }
});

// The hourly tick over D1 answered in memory: a schedule of 08:00 and 20:00 UTC, and no run of it.
describe("the default Worker's tick", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    for (const key of Object.keys(env)) delete env[key];
  });

  // The containers the ticks start from here on, each with the instance it was started on.
  function tickStarts() {
    const started = [];
    Object.assign(env, {
      CLOUDFLARE_ACCOUNT_ID: "account",
      CYRIS_STORE_DATABASE_ID: "database",
      CLOUDFLARE_API_TOKEN: "token",
      CYRIS: { getByName: (instance) => ({ startRun: async (envVars) => started.push({ instance, ...envVars }) }) },
    });
    const settings = [
      { key: "general.digest_schedule", value: JSON.stringify(["08:00", "20:00"]) },
      { key: "general.timezone", value: JSON.stringify("UTC") },
    ];
    vi.stubGlobal("fetch", async (_url, init) => {
      const results = JSON.parse(init.body).sql.includes("FROM settings") ? settings : [];
      return Response.json({ success: true, result: [{ results }] });
    });
    vi.spyOn(console, "log").mockImplementation(() => {});
    vi.useFakeTimers({ toFake: ["Date"] });
    return started;
  }

  it("tells a catch-up's run that it is one, and a digest hour's run nothing", async () => {
    const started = tickStarts();

    vi.setSystemTime(new Date("2026-11-18T09:00:00Z"));
    await worker.scheduled();
    vi.setSystemTime(new Date("2026-11-18T20:00:00Z"));
    await worker.scheduled();

    expect(started.map((vars) => [vars.CYRIS_RUN_PERIOD, vars.CYRIS_RUN_DATE, vars.CYRIS_RUN_CATCH_UP])).toEqual([
      ["morning", "2026-11-18", "1"],
      [undefined, undefined, undefined],
    ]);
  });

  it("starts the early pass an hour before the issue, on an instance the run does not use", async () => {
    const started = tickStarts();

    vi.setSystemTime(new Date("2026-11-18T07:00:00Z"));
    await worker.scheduled();
    vi.setSystemTime(new Date("2026-11-18T08:00:00Z"));
    await worker.scheduled();

    expect(started).toEqual([
      { instance: "prefilter", CYRIS_ROLE: "prefilter", CYRIS_RUN_PERIOD: "morning", CYRIS_RUN_DATE: "2026-11-18" },
      { instance: "run", CYRIS_ROLE: "run" },
    ]);
  });

  it("gives an early pass the run's inactivity limit, not the ui's", async () => {
    const limits = {};
    for (const name of ["run", "prefilter", "ui"]) {
      const ctx = fakeContext(name);
      ctx.container.setInactivityTimeout = async (ms) => (limits[name] = ms);
      await new CyrisContainer(ctx, env).startRun({});
    }
    expect(limits.prefilter).toBe(limits.run);
    expect(limits.prefilter).not.toBe(limits.ui);
  });
});
