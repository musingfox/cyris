import { afterEach, describe, expect, it, vi } from "vitest";
import { CLAUDE_LOGIN_FLAG, flagOn } from "../src/hosted_flags.js";

// The one function that touches Flagship's binding (ADR-0109), over a fake `env.FLAGS` with the
// method Cloudflare documents: getBooleanValue(key, defaultValue, context). It answers a boolean, false
// whenever it cannot say true, and never fails the request that asked.

afterEach(() => vi.restoreAllMocks());

const binding = (answer) => ({ getBooleanValue: vi.fn(async () => answer) });

describe("flagOn", () => {
  it("asks the binding for the key, with false as the default and the context it was given", async () => {
    const FLAGS = binding(true);

    expect(await flagOn({ FLAGS }, CLAUDE_LOGIN_FLAG, { preview: true, tenantId: "alpha" })).toBe(true);

    expect(CLAUDE_LOGIN_FLAG).toBe("claude-login");
    expect(FLAGS.getBooleanValue).toHaveBeenCalledExactlyOnceWith("claude-login", false, { preview: true, tenantId: "alpha" });
  });

  it("answers false for a flag the binding answers false for, or with its default", async () => {
    expect(await flagOn({ FLAGS: binding(false) }, "claude-login", { preview: false })).toBe(false);
  });

  it("answers false with no binding, whatever else the env holds", async () => {
    for (const env of [{}, { FLAGS: undefined }, { FLAGS: null }, { FLAGS: {} }, { FLAGS: "on" }, undefined]) {
      expect(await flagOn(env, "claude-login", { preview: true }), String(env)).toBe(false);
    }
  });

  it("answers false when the evaluation throws or rejects, and logs the error's name alone, never a context value or its message", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const context = { preview: true, tenantId: "tenant-secret-id" };
    const throwing = { getBooleanValue: () => { throw new RangeError("tenant-secret-id broke it"); } };
    const rejecting = { getBooleanValue: () => Promise.reject(new TypeError("tenant-secret-id broke it")) };

    expect(await flagOn({ FLAGS: throwing }, "claude-login", context)).toBe(false);
    expect(await flagOn({ FLAGS: rejecting }, "claude-login", context)).toBe(false);

    expect(errors).toHaveBeenCalledTimes(2);
    const logged = JSON.stringify(errors.mock.calls);
    expect(logged).toContain("RangeError");
    expect(logged).toContain("TypeError");
    expect(logged).not.toMatch(/tenant-secret-id|broke it/);
  });

  it("survives a thrown value that is no Error", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const FLAGS = { getBooleanValue: () => Promise.reject(undefined) };

    expect(await flagOn({ FLAGS }, "claude-login", {})).toBe(false);
  });

  it("takes only the boolean true for on: a string, a number or an object is off", async () => {
    for (const answer of ["true", 1, {}, [], null, undefined]) {
      expect(await flagOn({ FLAGS: binding(answer) }, "claude-login", {}), String(answer)).toBe(false);
    }
  });

  it("sends an empty context when none is given", async () => {
    const FLAGS = binding(true);

    await flagOn({ FLAGS }, "claude-login");

    expect(FLAGS.getBooleanValue).toHaveBeenCalledWith("claude-login", false, {});
  });
});
