// The faked clock of feed_server.js's `pastDeadline`, which the tests of a hosted feed check move
// past its deadline: the check sets that deadline only after real async work (a hash on Node's
// thread pool, a read), which a loaded machine can stretch over many turns of the event loop.
import { afterEach, describe, it, expect, vi } from "vitest";
import { fakeTimers, pastDeadline } from "./feed_server.js";

const AT = new Date("2026-11-24T06:00:00Z");
const DEADLINE_MS = 15000;

afterEach(() => {
  vi.useRealTimers();
});

// A check that sets its deadline only after `turns` turns of the event loop, and answers, once the
// deadline passes, with the clock as it was when the deadline was set.
async function lateDeadline(turns) {
  for (let turn = 0; turn < turns; turn++) await new Promise((resolve) => setImmediate(resolve));
  const setAt = Date.now();
  await new Promise((resolve) => setTimeout(resolve, DEADLINE_MS));
  return setAt;
}

describe("pastDeadline", () => {
  it("moves the clock past a deadline set only after two thousand turns of the event loop, and not before it is set", async () => {
    fakeTimers(vi, AT);

    expect(await pastDeadline(lateDeadline(2000), vi)).toBe(AT.getTime());
  });
});
