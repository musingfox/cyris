import { afterEach, describe, expect, it, vi } from "vitest";
import { FLAG_TIMEOUT_MS, RUN_NO_INTERNET_FLAG, flagOn } from "../src/hosted_flags.js";

// The one function that touches Flagship's binding (ADR-0109), over a fake `env.FLAGS` with the
// method Cloudflare documents: getBooleanValue(key, defaultValue, context). It answers a boolean, false
// whenever it cannot say true, and never fails the request that asked.

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const binding = (answer) => ({ getBooleanValue: vi.fn(async () => answer) });

describe("flagOn", () => {
  it("asks the binding for the key, with false as the default and the context it was given", async () => {
    const FLAGS = binding(true);

    expect(await flagOn({ FLAGS }, RUN_NO_INTERNET_FLAG, { tenantId: "alpha" })).toBe(true);

    expect(RUN_NO_INTERNET_FLAG).toBe("run-no-internet");
    expect(FLAGS.getBooleanValue).toHaveBeenCalledExactlyOnceWith("run-no-internet", false, { tenantId: "alpha" });
  });

  it("answers false for a flag the binding answers false for, or with its default", async () => {
    expect(await flagOn({ FLAGS: binding(false) }, "run-no-internet", { tenantId: "alpha" })).toBe(false);
  });

  it("answers false with no binding, whatever else the env holds", async () => {
    for (const env of [{}, { FLAGS: undefined }, { FLAGS: null }, { FLAGS: {} }, { FLAGS: "on" }, undefined]) {
      expect(await flagOn(env, "run-no-internet", { tenantId: "alpha" }), String(env)).toBe(false);
    }
  });

  it("answers false when the evaluation throws or rejects, and logs the error's name alone, never a context value or its message", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const context = { tenantId: "tenant-secret-id" };
    const throwing = { getBooleanValue: () => { throw new RangeError("tenant-secret-id broke it"); } };
    const rejecting = { getBooleanValue: () => Promise.reject(new TypeError("tenant-secret-id broke it")) };

    expect(await flagOn({ FLAGS: throwing }, "run-no-internet", context)).toBe(false);
    expect(await flagOn({ FLAGS: rejecting }, "run-no-internet", context)).toBe(false);

    expect(errors).toHaveBeenCalledTimes(2);
    const logged = JSON.stringify(errors.mock.calls);
    expect(logged).toContain("RangeError");
    expect(logged).toContain("TypeError");
    expect(logged).not.toMatch(/tenant-secret-id|broke it/);
  });

  it("survives a thrown value that is no Error", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const FLAGS = { getBooleanValue: () => Promise.reject(undefined) };

    expect(await flagOn({ FLAGS }, "run-no-internet", {})).toBe(false);
  });

  it("takes only the boolean true for on: a string, a number or an object is off", async () => {
    for (const answer of ["true", 1, {}, [], null, undefined]) {
      expect(await flagOn({ FLAGS: binding(answer) }, "run-no-internet", {}), String(answer)).toBe(false);
    }
  });

  it("sends an empty context when none is given", async () => {
    const FLAGS = binding(true);

    await flagOn({ FLAGS }, "run-no-internet");

    expect(FLAGS.getBooleanValue).toHaveBeenCalledWith("run-no-internet", false, {});
  });

  describe("with a limit", () => {
    it("is about half a second", () => {
      expect(FLAG_TIMEOUT_MS).toBe(500);
    });

    it("answers false at the limit for an evaluation that never settles, logging the key and no context value", async () => {
      vi.useFakeTimers();
      const errors = vi.spyOn(console, "error").mockImplementation(() => {});
      const FLAGS = { getBooleanValue: () => new Promise(() => {}) };
      let answer;
      const asked = flagOn({ FLAGS }, "run-no-internet", { tenantId: "tenant-secret-id" }).then((value) => (answer = value));

      await vi.advanceTimersByTimeAsync(FLAG_TIMEOUT_MS - 1);
      expect(answer).toBeUndefined();
      await vi.advanceTimersByTimeAsync(1);
      await asked;

      expect(answer).toBe(false);
      expect(errors).toHaveBeenCalledTimes(1);
      expect(JSON.stringify(errors.mock.calls)).not.toContain("tenant-secret-id");
      expect(vi.getTimerCount()).toBe(0);
    });

    it("leaves no timer behind after an answer, a throw or a rejection", async () => {
      vi.useFakeTimers();
      vi.spyOn(console, "error").mockImplementation(() => {});
      const bindings = [binding(true), { getBooleanValue: () => { throw new Error("x"); } }, { getBooleanValue: () => Promise.reject(new Error("x")) }];

      for (const FLAGS of bindings) await flagOn({ FLAGS }, "run-no-internet", {});

      expect(vi.getTimerCount()).toBe(0);
    });

    it("answers true for a slow answer inside the limit", async () => {
      vi.useFakeTimers();
      const FLAGS = { getBooleanValue: () => new Promise((resolve) => setTimeout(resolve, FLAG_TIMEOUT_MS - 1, true)) };
      const asked = flagOn({ FLAGS }, "run-no-internet", {});

      await vi.advanceTimersByTimeAsync(FLAG_TIMEOUT_MS);

      expect(await asked).toBe(true);
    });

    it("leaves a rejection that comes after the limit handled, and the answer false", async () => {
      vi.useFakeTimers();
      vi.spyOn(console, "error").mockImplementation(() => {});
      const unhandled = vi.fn();
      process.on("unhandledRejection", unhandled);
      try {
        const FLAGS = { getBooleanValue: () => new Promise((_, reject) => setTimeout(reject, FLAG_TIMEOUT_MS + 100, new Error("late"))) };
        const asked = flagOn({ FLAGS }, "run-no-internet", {});

        await vi.advanceTimersByTimeAsync(FLAG_TIMEOUT_MS);
        expect(await asked).toBe(false);
        await vi.advanceTimersByTimeAsync(200);
        // setImmediate is faked too: the event loop turns on real timers for Node to report it.
        vi.useRealTimers();
        await new Promise((resolve) => setImmediate(resolve));

        expect(unhandled).not.toHaveBeenCalled();
      } finally {
        process.off("unhandledRejection", unhandled);
      }
    });

    it("ignores a late answer of true: the page was already drawn without the button", async () => {
      vi.useFakeTimers();
      vi.spyOn(console, "error").mockImplementation(() => {});
      const FLAGS = { getBooleanValue: () => new Promise((resolve) => setTimeout(resolve, FLAG_TIMEOUT_MS + 100, true)) };
      const asked = flagOn({ FLAGS }, "run-no-internet", {});

      await vi.advanceTimersByTimeAsync(FLAG_TIMEOUT_MS + 200);

      expect(await asked).toBe(false);
    });
  });
});
