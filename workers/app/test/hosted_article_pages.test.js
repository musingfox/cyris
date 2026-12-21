import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import { ArticlePageGateway, MAX_PAGE_BYTES, PAGE_DEADLINE_MS, PAGE_USER_AGENT, PAGES_HOST } from "../src/hosted_article_pages.js";

// The gateway a hosted tenant's run reads its teasers' pages through once its container has no
// internet of its own (ADR-0118): every hop held to a feed address's rules, the body capped and
// handed back undecoded, the whole read bounded, for its own tenant alone. Every upstream answer
// is a fake: no test reaches a site.

const ENV = { CYRIS_STORE_HOSTED_READER_HOST: "app.cyris.example", CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example" };

const gateway = (props = { tenant: "alpha" }) => new ArticlePageGateway({ props }, ENV);

// A page asked for as the run's article reader asks: GET, the page's address in `url`.
const ask = (url, { tenant = "alpha", method = "GET", headers = {} } = {}) =>
  new Request(`http://${PAGES_HOST}/t/${tenant}/page?url=${encodeURIComponent(url)}`, { method, headers });

const PAGE = "https://blog.example/post";
const HTML = "<html><body><article><p>A whole article.</p></article></body></html>";
// "中文" in Big5: bytes a UTF-8 decode would turn into replacement characters.
const BIG5 = new Uint8Array([0xa4, 0xa4, 0xa4, 0xe5]);

// Every request the gateway sent upstream, and what each address answers: a function of the request.
let upstream;
let answers;
beforeEach(() => {
  upstream = [];
  answers = new Map();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url, init) => {
      upstream.push({ url: String(url), init });
      const answer = answers.get(String(url));
      if (!answer) throw new TypeError(`fetch failed: ${url}`);
      return answer(init);
    }),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const html = (body = HTML, headers = { "Content-Type": "text/html; charset=utf-8" }) => () => new Response(body, { headers });
const redirect = (location, status = 302) => () => new Response(null, { status, headers: { Location: location } });

describe("the article page gateway", () => {
  it("hands back the page's own bytes, its type as sent and the address it ended at", async () => {
    answers.set(PAGE, html(BIG5, { "Content-Type": "text/html; charset=big5" }));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=big5");
    expect(response.headers.get("Content-Location")).toBe(PAGE);
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(BIG5);
  });

  it("asks as cyris's article reader, uncompressed, follows no redirect itself and passes on nothing the container sent", async () => {
    answers.set(PAGE, html());

    await gateway().fetch(ask(PAGE, { headers: { Authorization: "Bearer stolen", Cookie: "session=1", "X-Forwarded-Host": "evil.example" } }));

    expect(upstream).toHaveLength(1);
    const [{ init }] = upstream;
    expect(init.redirect).toBe("manual");
    const sent = new Headers(init.headers);
    expect(sent.get("User-Agent")).toBe(PAGE_USER_AGENT);
    expect(sent.get("Accept-Encoding")).toBe("identity");
    for (const name of ["Authorization", "Cookie", "X-Forwarded-Host"]) expect(sent.has(name)).toBe(false);
  });

  it("answers a page with no type with none, for the run to refuse", async () => {
    answers.set(PAGE, () => new Response(new TextEncoder().encode(HTML)));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBeNull();
  });

  it.each([
    ["http://127.0.0.1/admin", "url_host"],
    ["http://10.0.0.1/", "url_host"],
    ["http://169.254.169.254/latest/meta-data/", "url_host"],
    ["http://[::1]/", "url_host"],
    ["http://[fd00::1]/", "url_host"],
    ["http://0x7f.1/", "url_host"],
    ["http://2130706433/", "url_host"],
    ["http://017700000001/", "url_host"],
    ["http://localhost/", "url_local"],
    ["http://LOCALHOST./", "url_local"],
    ["http://admin.localhost/", "url_local"],
    ["http://printer.local/", "url_local"],
    ["http://db.internal/", "url_local"],
    ["http://intranet/", "url_host"],
    ["http://app.cyris.example/", "url_service"],
    ["http://ops.cyris.example/hosted/tenants", "url_service"],
    ["https://someone.workers.dev/", "url_service"],
    ["http://blog.example:8080/", "url_port"],
    ["http://user:pass@blog.example/", "url_userinfo"],
    ["file:///etc/passwd", "url_scheme"],
    ["ftp://blog.example/", "url_scheme"],
    ["not a url", "url_invalid"],
    ["", "url_invalid"],
  ])("refuses %s unasked, as a feed address is refused (%s)", async (url, reason) => {
    const response = await gateway().fetch(ask(url));

    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ refused: reason });
    expect(upstream).toEqual([]);
  });

  it("refuses a request that names no page", async () => {
    const response = await gateway().fetch(new Request(`http://${PAGES_HOST}/t/alpha/page`));

    expect(response.status).toBe(422);
    expect(upstream).toEqual([]);
  });

  it("judges every hop of a redirect again, and asks nothing past one it refuses", async () => {
    answers.set(PAGE, redirect("https://cdn.example/post"));
    answers.set("https://cdn.example/post", redirect("http://127.0.0.1/admin", 301));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ refused: "url_host" });
    expect(upstream.map(({ url }) => url)).toEqual([PAGE, "https://cdn.example/post"]);
  });

  it.each(["http://localhost:8766/", "http://app.cyris.example/settings", "http://[::ffff:127.0.0.1]/"])(
    "refuses a redirect to %s",
    async (location) => {
      answers.set(PAGE, redirect(location));

      const response = await gateway().fetch(ask(PAGE));

      expect(response.status).toBe(422);
      expect(upstream).toHaveLength(1);
    },
  );

  it("follows a relative redirect to its page and names where it ended", async () => {
    answers.set(PAGE, redirect("/posts/1", 308));
    answers.set("https://blog.example/posts/1", html());

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Location")).toBe("https://blog.example/posts/1");
    expect(await response.text()).toBe(HTML);
  });

  it("follows the poll's redirect cap and no hop past it", async () => {
    const hops = POLICY.poll.max_redirects;
    for (let n = 0; n <= hops; n++) answers.set(`https://blog.example/${n}`, redirect(`https://blog.example/${n + 1}`));
    answers.set(`https://blog.example/${hops}`, html());

    expect((await gateway().fetch(ask("https://blog.example/0"))).status).toBe(200);

    answers.set(`https://blog.example/${hops}`, redirect(`https://blog.example/${hops + 1}`));
    answers.set(`https://blog.example/${hops + 1}`, html());
    upstream = [];
    const past = await gateway().fetch(ask("https://blog.example/0"));

    expect(past.status).toBe(502);
    expect((await past.json()).failed).toMatch(/redirects/);
    expect(upstream).toHaveLength(hops + 1);
  });

  it("reads a page of exactly the cap", async () => {
    answers.set(PAGE, html(new Uint8Array(MAX_PAGE_BYTES)));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(200);
    expect((await response.arrayBuffer()).byteLength).toBe(MAX_PAGE_BYTES);
  });

  it("refuses a page that says it is larger than the cap, unread", async () => {
    const cancel = vi.fn();
    const body = new ReadableStream({ pull() {}, cancel });
    answers.set(PAGE, () => new Response(body, { headers: { "Content-Type": "text/html", "Content-Length": String(MAX_PAGE_BYTES + 1) } }));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(502);
    expect((await response.json()).failed).toMatch(/larger than/);
    expect(cancel).toHaveBeenCalled();
  });

  it("cuts a page off once it passes the cap as it arrives, whatever length it gave, and stops reading it", async () => {
    const chunk = new Uint8Array(1024 * 1024);
    let sent = 0;
    const cancel = vi.fn();
    const body = new ReadableStream({
      pull(controller) {
        sent += chunk.byteLength;
        controller.enqueue(chunk);
      },
      cancel,
    });
    answers.set(PAGE, () => new Response(body, { headers: { "Content-Type": "text/html" } }));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(200);
    await expect(response.arrayBuffer()).rejects.toThrow(/larger than/);
    expect(cancel).toHaveBeenCalled();
    expect(sent).toBeLessThanOrEqual(MAX_PAGE_BYTES + 2 * chunk.byteLength);
  });

  it("passes a page on as it arrives, holding none of it whole", async () => {
    let pulls = 0;
    const body = new ReadableStream({
      pull(controller) {
        pulls += 1;
        controller.enqueue(new TextEncoder().encode(HTML));
        if (pulls === 3) controller.close();
      },
    });
    answers.set(PAGE, () => new Response(body, { headers: { "Content-Type": "text/html" } }));

    const response = await gateway().fetch(ask(PAGE));
    const reader = response.body.getReader();
    const first = await reader.read();

    expect(new TextDecoder().decode(first.value)).toBe(HTML);
    expect(pulls).toBeLessThan(3);
    await reader.cancel();
  });

  it.each([404, 500, 304])("answers a page that answered %i as not read", async (status) => {
    answers.set(PAGE, () => new Response(status === 304 ? null : "no", { status }));

    const response = await gateway().fetch(ask(PAGE));

    expect(response.status).toBe(502);
    expect(await response.json()).toEqual({ failed: `HTTP ${status}` });
  });

  it("answers a site that cannot be reached as not read", async () => {
    const response = await gateway().fetch(ask("https://gone.example/"));

    expect(response.status).toBe(502);
    expect((await response.json()).failed).toMatch(/fetch failed/);
  });

  it("gives up on a page at its deadline, before the run gives up on it", async () => {
    vi.useFakeTimers();
    let aborted = false;
    answers.set(PAGE, (init) => new Promise((_, reject) => init.signal.addEventListener("abort", () => {
      aborted = true;
      reject(init.signal.reason);
    })));

    const pending = gateway().fetch(ask(PAGE));
    await vi.advanceTimersByTimeAsync(PAGE_DEADLINE_MS);
    const response = await pending;

    expect(response.status).toBe(502);
    expect((await response.json()).failed).toMatch(/no page within/);
    expect(aborted).toBe(true);
  });

  it("cuts a page off whose body stalls past the deadline, and aborts its fetch", async () => {
    vi.useFakeTimers();
    let aborted = false;
    answers.set(PAGE, (init) => {
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode("<html><body>"));
          init.signal.addEventListener("abort", () => {
            aborted = true;
            controller.error(init.signal.reason);
          });
        },
      });
      return new Response(body, { headers: { "Content-Type": "text/html" } });
    });

    const response = await gateway().fetch(ask(PAGE));
    expect(response.status).toBe(200);
    const read = response.arrayBuffer();
    const settled = expect(read).rejects.toBeDefined();
    await vi.advanceTimersByTimeAsync(PAGE_DEADLINE_MS);
    await settled;

    expect(aborted).toBe(true);
  });

  it("fetches and names an address in the form the rules judged it, a path or a host in any script included", async () => {
    const raw = "  https://例え.jp/文章/一 ";
    const parsed = new URL(raw.trim()).href;
    const moved = new URL("/記事?id=1", parsed).href;
    answers.set(parsed, redirect(new URL(moved).pathname + "?id=1"));
    answers.set(moved, html());

    const response = await gateway().fetch(ask(raw));

    expect(response.status).toBe(200);
    expect(upstream.map(({ url }) => url)).toEqual([parsed, moved]);
    expect(response.headers.get("Content-Location")).toBe(moved);
    expect(parsed).toMatch(/^https:\/\/xn--/);
  });

  it.each([
    [{ tenant: "alpha" }, "bravo"],
    [{}, "alpha"],
    [undefined, "alpha"],
  ])("answers no other tenant's run (props %j, asked for %s), and asks nothing", async (props, tenant) => {
    answers.set(PAGE, html());

    const response = await new ArticlePageGateway({ props }, ENV).fetch(ask(PAGE, { tenant }));

    expect(response.status).toBe(403);
    expect(upstream).toEqual([]);
  });

  it.each([
    ["POST", `http://${PAGES_HOST}/t/alpha/page?url=${encodeURIComponent(PAGE)}`],
    ["GET", `http://${PAGES_HOST}/t/alpha/query?url=${encodeURIComponent(PAGE)}`],
    ["GET", `http://${PAGES_HOST}/t/alpha/page/more?url=${encodeURIComponent(PAGE)}`],
    ["GET", `http://${PAGES_HOST}/?url=${encodeURIComponent(PAGE)}`],
  ])("answers only GET /t/<tenant>/page (%s %s)", async (method, url) => {
    answers.set(PAGE, html());

    const response = await gateway().fetch(new Request(url, { method, body: method === "POST" ? "x" : undefined }));

    expect(response.status).toBe(403);
    expect(upstream).toEqual([]);
  });
});
