// The demo pages' stand-in for the routes their own code calls (ADR-0093). A classic script, first
// in the page's head, so it is in place before the page's inline scripts run: the capability probe
// asks GET /api/vote as the page is parsed, which a module, run only after parsing, would miss.
// The page holds no vote token and no form token, and its policy lets it fetch only /static/i18n/,
// so a request this does not answer is refused by the browser; this answers each in the page:
// a signed-in hosted reader's /api/vote, so the vote buttons, the source marks and the site bar's
// links show, and a vote or a source decision taken and kept nowhere; on the demo settings page,
// each route it reads from the answers the build made (`answers` in the page's data), its Inbox
// from the reader's own address the Worker put in (ADR-0100), or the demo's when they have none,
// and the Gmail mail the Worker read (ADR-0098), which arrives when the tour says Gmail sent it
// (`tour:mail-arrives`), and every write refused with the sentence that a demo saves nothing. The
// page's /static/ files go to the server as they would. Its Copy writes the reader's own address to
// the clipboard and nothing else, so a reader with none gets nothing written; the stores the page's
// scripts keep things in live as long as the page, so the demo writes nothing else to the browser.
(() => {
  const pageStore = () => {
    const kept = new Map();
    return {
      get length() { return kept.size; },
      key: (n) => [...kept.keys()][n] ?? null,
      getItem: (key) => (kept.has(String(key)) ? kept.get(String(key)) : null),
      setItem: (key, value) => { kept.set(String(key), String(value)); },
      removeItem: (key) => { kept.delete(String(key)); },
      clear: () => kept.clear(),
    };
  };
  Object.defineProperty(window, "localStorage", { value: pageStore(), configurable: true });
  Object.defineProperty(window, "sessionStorage", { value: pageStore(), configurable: true });
  // The page's data, read when a route is asked, after the page has parsed it.
  const island = (id) => JSON.parse(document.getElementById(id)?.textContent || "null");
  const own = () => island("tour-address");
  const clipboard = navigator.clipboard;
  const writeText = async (text) => {
    if (own() && text === own()) await clipboard.writeText(text);
  };
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  let arrived = false;
  document.addEventListener("tour:mail-arrives", () => { arrived = true; });
  const inbox = () => {
    const mail = island("tour-mail");
    return { address: own() ?? island("tour-data")?.inbox_address ?? null, messages: arrived && mail ? [mail] : [] };
  };

  const realFetch = window.fetch.bind(window);
  const VOTE = "/api/vote";
  const INBOX = "/api/inbox";
  // The hosted Worker's answer to a page's probe (hosted_vote.js): votes open, Settings and Sign out show.
  const SIGNED_IN = { authorized: true, settings_link: true };
  // A settings route's refusal of a write it does not take: the status the page shows in words.
  const REFUSED = 409;
  const answer = (body, status = 200) =>
    Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  window.fetch = (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : String(input), location.href);
    const method = String(init.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
    const home = url.origin === location.origin;
    if (home && url.pathname.startsWith("/static/")) return realFetch(input, init);
    if (home && url.pathname === VOTE) return answer(method === "GET" ? SIGNED_IN : { ok: true });
    if (method !== "GET") return answer({ ok: false, error: island("tour-data")?.refusal ?? "" }, REFUSED);
    if (home && url.pathname === INBOX) return answer(inbox());
    const read = home && island("tour-data")?.answers?.[url.pathname];
    return read ? answer(read) : answer({ error: "not found" }, 404);
  };
})();
