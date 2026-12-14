// The demo page's stand-in for the routes its own code calls (ADR-0093). A classic script, first in
// the page's head, so it is in place before the page's inline scripts run: the capability probe
// asks GET /api/vote as the page is parsed, which a module, run only after parsing, would miss.
// The page holds no vote token and no form token, and its policy lets it fetch only /static/i18n/,
// so a request this does not answer is refused by the browser; this answers each in the page:
// a signed-in hosted reader's /api/vote, so the vote buttons and the site bar's links show, and a
// vote taken and kept nowhere. The page's /static/ files go to the server as they would. The page's
// vote script echoes a vote from localStorage; here it gets a store that lives as long as the page,
// so the demo writes nothing to the browser.
(() => {
  const kept = new Map();
  const memory = {
    get length() { return kept.size; },
    key: (n) => [...kept.keys()][n] ?? null,
    getItem: (key) => (kept.has(String(key)) ? kept.get(String(key)) : null),
    setItem: (key, value) => { kept.set(String(key), String(value)); },
    removeItem: (key) => { kept.delete(String(key)); },
    clear: () => kept.clear(),
  };
  Object.defineProperty(window, "localStorage", { value: memory, configurable: true });
  const realFetch = window.fetch.bind(window);
  const VOTE = "/api/vote";
  // The hosted Worker's answer to a page's probe (hosted_vote.js): votes open, Settings and Sign out show.
  const SIGNED_IN = { authorized: true, settings_link: true };
  const answer = (body, status = 200) =>
    Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  window.fetch = (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : String(input), location.href);
    const method = String(init.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
    if (url.origin === location.origin && url.pathname.startsWith("/static/")) return realFetch(input, init);
    if (url.origin === location.origin && url.pathname === VOTE) return answer(method === "GET" ? SIGNED_IN : { ok: true });
    return answer({ error: "not found" }, 404);
  };
})();
