// A stand-in for the web a hosted save's feed check reads (hosted_feed_check.js): each address of
// `answers` gets what its function makes, and any other an empty RSS feed, which passes. `asked` is
// every address fetched, in order, `signals` the signal each was fetched with, and `peak` the most
// fetches that were out at once.
export const EMPTY_FEED = '<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>';
export const ATOM_FEED = '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Atom</title></feed>';
// A page that is no feed, with the `<link>` tags given in its head.
export const htmlPage = (links = "") => `<!doctype html><html><head><title>A page</title>${links}</head><body>Hello</body></html>`;

export const answer = (body, { status = 200, type = "application/rss+xml", headers = {} } = {}) => () =>
  new Response(body, { status, headers: { "Content-Type": type, ...headers } });
// No answer, ever: only the check's own deadline ends the wait.
export const hang = () => new Promise(() => {});

// The clock faked with its timers, so a test can move past the check's deadline; a fake clock
// installed earlier with Date alone is replaced, since a second install keeps the first's set.
export function fakeTimers(vi, now) {
  vi.useRealTimers();
  vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
  vi.setSystemTime(now);
}

// `pending`'s outcome, with the faked clock moved on a second at a time while it waits: the check's
// deadline is set only once the request reaches it, past real async work (a hash on Node's thread
// pool, a read) that a loaded machine can stretch over any number of turns of the event loop, so the
// clock stands until a timer is set and then moves after each turn, not all at once. A deadline
// never set ends the test at its own timeout, and this wait once the real clock is back.
export async function pastDeadline(pending, vi) {
  let done = false;
  const settled = pending.finally(() => (done = true));
  for (let moved = 0; !done && moved < 1000 && vi.isFakeTimers(); ) {
    if (vi.getTimerCount() > 0) {
      await vi.advanceTimersByTimeAsync(1000);
      moved++;
    }
    await new Promise((resolve) => setImmediate(resolve));
  }
  return settled;
}

export function feedServer(answers = {}) {
  const server = { asked: [], signals: [], peak: 0 };
  let out = 0;
  server.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    server.asked.push(url);
    server.signals.push(init.signal);
    server.peak = Math.max(server.peak, ++out);
    try {
      return await (answers[url] ?? answer(EMPTY_FEED))();
    } finally {
      out--;
    }
  };
  return server;
}
