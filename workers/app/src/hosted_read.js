// A hosted reader's reading report: POST /api/read, which an issue page beacons as it is hidden or
// closed. The hosted Worker wrote the row of that reading as it served the page (hosted_pages.js
// `recordOpen`) and put the row's id in the page's <meta name="cyris-view">; the report raises the
// row's counters. A page that holds no <meta> sends nothing (_reading_script.html.j2).
// No workerd-only imports: vitest runs this under Node.
//
// The credential is the page's vote token, as for a vote (hosted_vote.js, ADR-0039), but in the
// body: `navigator.sendBeacon` sets no header, and a body of any type but a plain string would make
// the browser preflight the request, which a beacon does not wait for, so the report would be lost
// without a trace. So the body is a JSON string sent as text/plain, `{token, view, visible_ms,
// clicks, layers}`, and this route, like the vote route, reads no cookie: a form or a fetch from
// another site, which a browser sends with the reader's cookie, reports nothing. The tenant is the
// live session the token names, never a field of the body, and the view is looked up in that
// tenant's own table, so a view id of another tenant names no row.

import { READ_PATH, PRIVATE_HEADERS } from "./hosted_pages.js";
import { crossSite } from "./hosted_session.js";
import { MAX_BODY_BYTES, TOKEN_EXPIRED, SESSION_ENDED, DELETION_PENDING, boundedText } from "./hosted_vote.js";
import { PENDING_DELETION } from "./tenant_status.js";
import { LAYER_FLAGS } from "./tenant_reads.js";

// The longest a view's visible time may be: the page's token lives 12 hours (VOTE_TOKEN_TTL_MS,
// hosted_session.js), and a report is sent as the page is hidden or closed, so a reading past a day
// is a page left open, not one read. A larger value is kept as this, not refused: the report is
// still a reading.
// grade A: a visible time past a day is a tab left open, and the page's token lives 12 hours.
export const MAX_VISIBLE_MS = 24 * 60 * 60 * 1000;

// The most clicks a view may report. An issue holds well under a hundred links and vote buttons, so
// a count past ten times that is a script's, not a reader's; a larger value is kept as this.
// grade A: ten times the links and buttons an issue page holds, a bound on a script's count.
export const MAX_CLICKS = 1000;

// The longest id a view may name: a row's id is 32 hex characters (`newViewId`, hosted_pages.js),
// and a longer string names no row.
// grade A: twice a row's id, a bound on what a report may make the table look up.
const MAX_VIEW_LENGTH = 64;

// The layers a report may name, the `data-layer` keys of the digest's sections
// (digest.html.j2) and not the titles a page shows, which are translated. A report naming another key
// is refused whole: the row's `layers` holds these keys and booleans, and nothing else a page sends.
export const LAYER_KEYS = ["stories", "topics", "glance"];

// Any origin may send the report: the page is `Origin: null`, and nothing here is ambient. The
// token in the body is the credential, and a report that holds none gets a 401.
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "POST",
  "Access-Control-Allow-Headers": "Content-Type",
  "Access-Control-Max-Age": "600",
};

const answer = (body, status = 200) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: {
      ...(body === null ? {} : { "Content-Type": "application/json" }),
      "Cache-Control": "no-store",
      ...PRIVATE_HEADERS,
      ...CORS,
    },
  });

// A non-negative whole number, the shape `visible_ms` and `clicks` take.
const isCount = (value) => Number.isSafeInteger(value) && value >= 0;

// A plain JSON object, the shape `layers` takes: not null, not an array.
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

// The `layers` of a report as `{key: {reached, finished}}` with both flags booleans, or null for a
// report that names a key outside LAYER_KEYS, a flag outside LAYER_FLAGS or a value that is not a
// boolean. A flag a layer's entry leaves out is false.
function readLayers(layers) {
  if (!isObject(layers)) return null;
  const read = {};
  for (const [key, flags] of Object.entries(layers)) {
    if (!LAYER_KEYS.includes(key) || !isObject(flags)) return null;
    read[key] = {};
    for (const flag of LAYER_FLAGS) {
      if (flag in flags && typeof flags[flag] !== "boolean") return null;
      read[key][flag] = flags[flag] === true;
    }
    if (Object.keys(flags).some((flag) => !LAYER_FLAGS.includes(flag))) return null;
  }
  return read;
}

// `deps`: `voteSession(token)`, the registry's live session `{tenant_id, status, ...}` or null,
// `voteTokenExpired(token)`, whether a token `voteSession` refused is a past-its-lifetime one of a
// live session, and `recordRead(tenant, {view, visible_ms, clicks, layers})`, which answers that
// tenant's object's `{recorded}` or `{refused, status}`. `layers` is `{key: {reached, finished}}`
// for the keys of LAYER_KEYS, each flag a boolean; the row keeps the union of what it was sent.
export async function handleRead(request, deps) {
  if (request.method === "OPTIONS") return answer(null, 204);
  if (request.method !== "POST") return answer({ error: "a reading report takes POST" }, 405);
  // A browser at another site sends its own Origin. The sandboxed page's is the literal "null",
  // which `crossSite` also reads as another site and which is the one cross-site caller that is
  // wanted, as for a vote.
  if (crossSite(request) && request.headers.get("Origin") !== "null") {
    return answer({ error: "a report is sent from the reader's own page" }, 403);
  }

  let text;
  try {
    text = await boundedText(request, MAX_BODY_BYTES);
  } catch {
    return answer({ error: "the body could not be read" }, 400);
  }
  if (text === null) return answer({ error: "the body is too large" }, 413);
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return answer({ error: "the body is not JSON" }, 400);
  }
  const { token, view, visible_ms, clicks, layers: reported } = isObject(body) ? body : {};
  const layers = readLayers(reported);
  if (
    typeof token !== "string" ||
    !token ||
    typeof view !== "string" ||
    !view ||
    view.length > MAX_VIEW_LENGTH ||
    !isCount(visible_ms) ||
    !isCount(clicks) ||
    !layers
  ) {
    return answer(
      { error: "the body must be {token, view, visible_ms, clicks, layers}, layers keyed stories, topics, glance, each with boolean reached and finished" },
      400,
    );
  }

  const session = await deps.voteSession(token);
  if (!session) {
    return (await deps.voteTokenExpired(token))
      ? answer({ error: "reload the page to report", code: TOKEN_EXPIRED }, 401)
      : answer({ error: "sign in again to report", code: SESSION_ENDED }, 401);
  }
  if (session.status === PENDING_DELETION) {
    return answer({ error: "the account is set to be deleted; reload the page to cancel it", code: DELETION_PENDING }, 409);
  }
  const recorded = await deps.recordRead(session.tenant_id, {
    view,
    visible_ms: Math.min(visible_ms, MAX_VISIBLE_MS),
    clicks: Math.min(clicks, MAX_CLICKS),
    layers,
  });
  return recorded.refused ? answer({ error: recorded.refused }, recorded.status) : answer(null, 204);
}
