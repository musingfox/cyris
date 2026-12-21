// A hosted tenant's run reads its teasers' article pages here once its container has no internet of
// its own (ADR-0118). Its container asks `GET http://pages.cyris/t/<tenant>/page?url=<page>`; its own
// Durable Object intercepts that host before start() and hands it to ArticlePageGateway with
// `props.tenant` set to its name, as it does `db.cyris` and the other three. The gateway reads the
// page as the poll reads a tenant's feed (workers/rss/src/buffer.js `fetchHeld`, held by
// tenant_buffer.js `heldPoll`): every hop held to `urlRefusal` before it is asked, redirects
// followed by hand, the body read only to its cap. It hands back the page's bytes undecoded, with
// the type the site sent: whether it is a page, and its charset, are the run's to judge
// (src/cyris/adapters/fetch/article_page.py), as they are when it reads the page itself.
// No workerd-only imports but the entrypoint's base class, which vitest stubs.

import { WorkerEntrypoint } from "cloudflare:workers";
import { fetchHeld } from "../../rss/src/buffer.js";
import { ownHosts } from "./hosted_hosts.js";
import { heldPoll } from "./tenant_buffer.js";

// The host a run container asks. `PAGES_ORIGIN` in src/cyris/adapters/fetch/article_page.py names
// the same host; tests/test_hosted_config.py holds the two together.
// grade A: a name the run object intercepts, so it is not a setting (ADR-0118).
export const PAGES_HOST = "pages.cyris";

// grade A: article_page.py's MAX_PAGE_BYTES, the most one page may hold: an article page is a few
// hundred kilobytes, and a link to a large file is not an article. tests/test_hosted_config.py
// holds the two equal.
export const MAX_PAGE_BYTES = 5 * 1024 * 1024;

// grade A: one page, its redirects and its body included, ends before article_page.py's
// PAGE_TIMEOUT_SECONDS (10 s), so the Worker has stopped reading by the time the run stops waiting.
// tests/test_hosted_config.py holds it under that.
export const PAGE_DEADLINE_MS = 8_000;

// grade A: article_page.py's USER_AGENT, the honest name of the fetcher, not the RSS poll's.
// tests/test_hosted_config.py holds the two equal.
export const PAGE_USER_AGENT = "cyris (+https://github.com/musingfox/cyris)";

// Uncompressed, as the run asks, so the cap counts what arrives.
const PAGE_HEADERS = { "User-Agent": PAGE_USER_AGENT, "Accept-Encoding": "identity" };

const TIMED_OUT = Symbol("timed out");

const answer = (status, body) => Response.json(body, { status });

// The page at `url`, read under a feed address's rules: `{page: {body, type, url}}` with its body,
// its Content-Type (null for none) and the address it ended at; `{refused}` with the reason a hop's
// address was refused; or `{failed}` with why it could not be read. Never throws. The body is
// streamed, never held whole: it errors once it passes MAX_PAGE_BYTES, and at the deadline, which
// covers it as it covers the redirects, the fetch is aborted and the body errors with it.
export async function readPage(url, own = []) {
  const stop = new AbortController();
  const rules = heldPoll(own);
  // The address as the URL parser reads it, which is what the rules judge, so the first hop fetches
  // what was judged; what no parser reads is left as it came, for the rules to refuse.
  let start = url;
  try {
    start = new URL(String(url).trim()).href;
  } catch {
    // refused as url_invalid by the rules below
  }
  // fetchHeld asks `refuse` of every hop before it fetches it, so the last asked is where it ended.
  let last = start;
  const held = {
    maxRedirects: rules.maxRedirects,
    refuse: (at) => {
      last = at;
      return rules.refuse(at);
    },
    signal: stop.signal,
    headers: PAGE_HEADERS,
  };
  let timer;
  // The race answers at the deadline whatever the fetch does; the abort ends the fetch itself.
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      stop.abort();
      reject(TIMED_OUT);
    }, PAGE_DEADLINE_MS);
  });
  // Once the headers are in, the deadline goes on only as the abort; its rejection is no one's.
  deadline.catch(() => {});
  try {
    const read = await Promise.race([open(start, held), deadline]);
    if (!read.page) {
      clearTimeout(timer);
      return read;
    }
    return { page: { ...read.page, body: capped(read.page.body, () => clearTimeout(timer)), url: last } };
  } catch (error) {
    clearTimeout(timer);
    if (error?.refused) return { refused: error.refused };
    if (error === TIMED_OUT || stop.signal.aborted) return { failed: `no page within ${PAGE_DEADLINE_MS / 1000}s` };
    return { failed: String(error?.message ?? error) };
  }
}

async function open(url, held) {
  const response = await fetchHeld(url, held);
  if (!response.ok) {
    await response.body?.cancel();
    return { failed: `HTTP ${response.status}` };
  }
  // A declared length past the cap is refused unread; any other is counted as it arrives.
  if (Number(response.headers.get("Content-Length")) > MAX_PAGE_BYTES) {
    await response.body?.cancel();
    return { failed: `larger than ${MAX_PAGE_BYTES} bytes` };
  }
  return { page: { body: response.body, type: response.headers.get("Content-Type") } };
}

// `body` passed on as it arrives, erroring once it passes MAX_PAGE_BYTES, which cancels the fetch's
// own body; `done` is called once it has all arrived within the cap.
function capped(body, done) {
  if (!body) {
    done();
    return null;
  }
  let size = 0;
  return body.pipeThrough(
    new TransformStream({
      transform(chunk, controller) {
        size += chunk.byteLength;
        if (size > MAX_PAGE_BYTES) throw new Error(`larger than ${MAX_PAGE_BYTES} bytes`);
        controller.enqueue(chunk);
      },
      flush: done,
    }),
  );
}

const ROUTES_ANSWERED = "this gateway answers only GET /t/<tenant>/page?url=<page>";

// Its answers, which the run tells apart: 200 is the page, its Content-Type the site's and its
// Content-Location the address it ended at, its body cut off with an error past the cap or the
// deadline, which the run takes as a page not read; 422 `{refused}` an address the rules refuse; 502
// `{failed}` a page that could not be read. Either of the last two leaves the article its feed's
// text. 403 is a request no run of today's code makes.
export class ArticlePageGateway extends WorkerEntrypoint {
  async fetch(request) {
    const asked = new URL(request.url);
    const [, named] = asked.pathname.match(/^\/t\/([^/]+)\/page$/) ?? [];
    if (request.method !== "GET" || !named) return answer(403, { error: ROUTES_ANSWERED });
    // A gateway registered without a tenant is a wiring fault, never a gateway for every tenant.
    const tenant = this.ctx.props?.tenant;
    if (!tenant || named !== tenant) return answer(403, { error: `tenant ${named} is not this run's` });
    const read = await readPage(asked.searchParams.get("url"), ownHosts(this.env));
    if (read.refused) return answer(422, { refused: read.refused });
    if (read.failed) return answer(502, { failed: read.failed });
    const headers = new Headers({ "Content-Location": read.page.url });
    if (read.page.type) headers.set("Content-Type", read.page.type);
    return new Response(read.page.body, { status: 200, headers });
  }
}
