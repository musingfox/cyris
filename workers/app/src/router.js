// Request routing and the Cloudflare Access gate. No workerd-only imports: vitest
// runs this under Node. index.js is the thin shim that injects the Container and
// the Access keys.
//
// A request is signed in only with a Cf-Access-Jwt-Assertion header that jose verifies
// against the team's keys, issuer and audience. A protected path refused by the gate
// answers 403 JSON, whatever the method or Accept header.
//
// CYRIS_PRIVATE_ARCHIVE=true puts the archive behind the same gate. Anything else
// leaves the archive public.

import { jwtVerify } from "jose";
import { crossSite } from "./cross_site.js";
import { answerDecision, isDecisionBody } from "./source_review.js";
import { typeScaleStyle } from "./type_scale.js";

// The reader's email, from the verified Access JWT, set on every request the container gets and
// dropped from any copy the client sent (READER_EMAIL_HEADER in triage_server.py reads it).
// grade A: the wire name both sides must agree on; a rename is a code change in both.
export const READER_EMAIL_HEADER = "X-Cyris-Reader-Email";
// A header value takes visible ASCII only; an address beyond it is not offered.
const HEADER_SAFE_EMAIL = /^[\x21-\x7e]+@[\x21-\x7e]+$/;

const INTEREST_PATHS = ["/interest", "/interest.html", "/interest/"];

// The interest map is drawn by the container from the reader's own votes, so it
// is signed-in only on every deployment, flag or not. Matched on the decoded
// path, so an encoded spelling cannot reach the archive proxy instead; a path
// that does not decode is held back the same way. Only /interest is a page:
// the container answers the other spellings 404. The map is off for now
// (INTEREST_MAP_ENABLED in src/cyris/adapters/output/html_digest.py), so the
// container answers /interest 404 too; the gate stays for when it is back on.
const interestPage = (path) => {
  let decoded;
  try {
    decoded = decodeURIComponent(path).toLowerCase();
  } catch {
    return true;
  }
  return INTEREST_PATHS.includes(decoded);
};

export const PROTECTED = (path) =>
  path === "/settings" ||
  path === "/onboarding" ||
  path === "/labels" ||
  path === "/login" ||
  path === "/run" ||
  interestPage(path) ||
  path.startsWith("/api/") ||
  path.startsWith("/static/");

// grade B: Worker-only, the hosted Worker's (hosted.js); the domain readers' newsletter addresses
// are on, which wrangler.hosted.toml's [vars] set beside the two hosts and a reader's inbox writes
// the address with: `readcyris.com` (the owner, 2026-11-23; ADR-0062).
export const HOSTED_INBOUND_DOMAIN = "CYRIS_HOSTED_INBOUND_DOMAIN";

// grade B: Worker-only, the hosted Worker's (hosted.js); the host of the landing page whose
// waitlist form /login points a newcomer to while sign-up is full, which wrangler.hosted.toml's
// [vars] set beside the two hosts: `readcyris.com`. Unset, the notice names no link (ADR-0111).
export const HOSTED_LANDING_HOST = "CYRIS_HOSTED_LANDING_HOST";

// grade B: Worker-only, the hosted Worker's (hosted_model.js); the id of the operator's AI Gateway,
// which every tenant's Messages calls then go through. Unset, they go to Anthropic (ADR-0078).
export const HOSTED_AI_GATEWAY_ID = "CYRIS_HOSTED_AI_GATEWAY_ID";

// grade B: Worker-only, the hosted Worker's (hosted_issue_mail.js); a stand-in while the issue mail
// is tried on one tenant: the only tenant whose readers are mailed its issues, and unset, no
// tenant's are. It goes when every tenant's readers are (ADR-0081).
export const HOSTED_ISSUE_MAIL_PILOT_TENANT = "CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT";

// grade B: Worker-only, the hosted Worker's (hosted_issue_mail.js); the issue mail's sender, the one
// address its ISSUE_MAIL binding allows, and the name it shows: the operator's identity, not the
// sign-in mail's (ADR-0081).
export const HOSTED_ISSUE_MAIL_FROM = "CYRIS_HOSTED_ISSUE_MAIL_FROM";
export const HOSTED_ISSUE_MAIL_FROM_NAME = "CYRIS_HOSTED_ISSUE_MAIL_FROM_NAME";

// grade B: Worker-only, the hosted Worker's (hosted.js); its own script name, which the dashboard's
// traffic query (cf_analytics.js) filters Cloudflare's analytics by, and which wrangler.hosted.toml's
// `name` is the twin of (ADR-0082).
export const HOSTED_WORKER_NAME = "CYRIS_HOSTED_WORKER_NAME";

// grade B: Worker-only, the hosted Worker's (hosted_router.js); the full sha of the commit it was
// deployed from, which the release's hosted job passes with --var and reads back at GET
// /hosted/build once the deploy is done. A deploy without it, `wrangler dev` included, answers null
// there (ADR-0119).
export const HOSTED_GIT_SHA = "CYRIS_HOSTED_GIT_SHA";

// grade B: Worker-only; "true" puts the archive behind the Access sign-in, unset is a public
// archive.
const privateArchive = (env) => String(env.CYRIS_PRIVATE_ARCHIVE) === "true";

const VOTE_ONLY = (path) => path === "/api/vote";

// `cyris run --period` takes these; anything else would reach the container and fail there.
export const RUN_PERIODS = ["morning", "evening"];

// The deployment's own calendar day, YYYY-MM-DD, at `now`.
export const dayIn = (timeZone, now) =>
  new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" })
    .format(now);

export const dayBefore = (day) => {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() - 1);
  return date.toISOString().slice(0, 10);
};

// Why a manual run's named issue date is refused, as [status, error], or null
// to take it. A real YYYY-MM-DD, and today or yesterday in the deployment's time
// zone: yesterday is the onboarding's first issue before the morning hour, and
// anything older would store over an issue already published. Without a
// readable time zone the date cannot be checked, so it is refused rather than
// taken: the wizard, the one caller, can try again.
const UNCHECKED = [503, "could not read the deployment's time zone to check the date; try again"];

export async function refuseRunDate(date, deps) {
  const parsed = new Date(`${date}T00:00:00Z`);
  const real = /^\d{4}-\d{2}-\d{2}$/.test(date) && !Number.isNaN(parsed.getTime()) &&
    parsed.toISOString().slice(0, 10) === date;
  if (!real) return [400, "date must be a real YYYY-MM-DD date"];
  const timeZone = deps.runTimeZone ? await deps.runTimeZone() : null;
  if (!timeZone) return UNCHECKED;
  let today;
  try {
    today = dayIn(timeZone, deps.now ? deps.now() : new Date());
  } catch {
    return UNCHECKED;
  }
  if (date === today || date === dayBefore(today)) return null;
  return [400, `date must be today or yesterday in ${timeZone} (${dayBefore(today)} or ${today})`];
}

const ACCESS_SETTINGS = [
  // grade B: Worker-only; the team domain as a host without a scheme, which the Worker fetches its
  // signing keys from and checks each JWT's issuer against.
  "CYRIS_ACCESS_TEAM_DOMAIN",
  // grade B: Worker-only; the Application Audience tag of the self-hosted Access application that
  // guards the Worker.
  "CYRIS_ACCESS_AUD",
];
// jose's codes for a token that is malformed, forged, expired or meant for another app.
const TOKEN_FAILURES = new Set([
  "ERR_JWT_CLAIM_VALIDATION_FAILED",
  "ERR_JWT_EXPIRED",
  "ERR_JWT_INVALID",
  "ERR_JWS_INVALID",
  "ERR_JWS_SIGNATURE_VERIFICATION_FAILED",
  "ERR_JOSE_ALG_NOT_ALLOWED",
  // An `alg` in the token's own header that jose does not take, such as "none".
  "ERR_JOSE_NOT_SUPPORTED",
]);
const NOT_SIGNED_IN = "This page needs a Cloudflare Access sign-in, and this request has no valid one.";

// null when the request carries a valid Access JWT, else the detail a 403 names.
// Errors from parsing, signature, claims or the key fetch all mean refused, and
// the token never reaches the detail or the console. The hosted Worker's operator
// routes (hosted_router.js) are gated by this same check, and pass `admit`, which is
// handed the verified token's claims and answers null or the detail a 403 names; this
// Worker passes none, so any identity its Access application lets in is signed in.
export async function accessRefusal(request, env, deps, admit = () => null) {
  const unset = ACCESS_SETTINGS.filter((name) => !env[name]);
  if (unset.length) {
    return `The Worker has no ${unset.join(" and ")} set, so no Access sign-in can be checked.`;
  }
  const token = request.headers.get("Cf-Access-Jwt-Assertion");
  if (!token || !deps.accessKeys) return NOT_SIGNED_IN;
  let payload;
  try {
    ({ payload } = await jwtVerify(token, deps.accessKeys.keySet, {
      issuer: deps.accessKeys.issuer,
      audience: env.CYRIS_ACCESS_AUD,
    }));
  } catch (err) {
    // A bad token is the request's own failure. Anything else, such as a certs fetch that failed
    // or found no matching key, is the deployment's, and refuses every reader: name it in the
    // log, by its code alone, never the token.
    if (!TOKEN_FAILURES.has(err?.code)) {
      console.error("Access JWT check failed:", err?.code ?? err?.name ?? "unknown error");
    }
    return NOT_SIGNED_IN;
  }
  return admit(payload);
}

// A path a browser would read as another host: two slashes, or a slash and a
// backslash. Checked after parsing, because the parser can produce one from a
// path that did not start with it (a dot segment followed by two slashes).
const OFF_ORIGIN = /^\/[/\\]/;

// Where a sign-in returns to: a path on this origin, or the archive. Anything
// that would leave the origin falls back, so /login is never an open redirect,
// and /login itself would send the reader round again.
export function returnPath(next, origin) {
  if (typeof next !== "string" || !next.startsWith("/")) return "/";
  let target;
  try {
    target = new URL(next, origin);
  } catch {
    return "/";
  }
  const path = target.pathname + target.search;
  if (target.origin !== origin || OFF_ORIGIN.test(path) || target.pathname === "/login") {
    return "/";
  }
  return path;
}

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

// Pages serves every project at <name>.pages.dev, so naming the project already
// names its origin. DIGEST_ORIGIN stays the override — a custom domain, or a
// project reachable at something other than its own subdomain.
const archiveOrigin = (env) =>
  // grade B: Worker-only; the Pages origin the Worker proxies, optional: unset, it is
  // <CYRIS_PROMOTE_PAGES_PROJECT>.pages.dev, so only a custom domain needs to say it twice.
  env.DIGEST_ORIGIN ||
  (env.CYRIS_PROMOTE_PAGES_PROJECT
    ? `https://${env.CYRIS_PROMOTE_PAGES_PROJECT}.pages.dev`
    : "");

const isHtml = (response) => (response.headers.get("Content-Type") || "").startsWith("text/html");

// At type size 1 a page passes untouched, validators and all. At any other
// size an HTML page carries it, and drops its validators: a browser holding
// the Pages ETag would otherwise revalidate to a 304 of the page at its old
// size. The request side drops them too, so Pages never answers 304 here.
const VALIDATORS = ["If-None-Match", "If-Modified-Since"];
// Access sends the JWT as a header and keeps it in the CF_Authorization cookie; a static archive needs no cookie.
const ACCESS_CREDENTIALS = ["Cf-Access-Jwt-Assertion", "Cookie"];

// The Pages origin may sit behind Access too, admitting only this service token (ADR-0051).
// Both or neither: half a token would only buy a redirect to the login page.
const archiveToken = (env) =>
  env.CYRIS_ARCHIVE_ACCESS_CLIENT_ID && env.CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET
    ? {
        "CF-Access-Client-Id": env.CYRIS_ARCHIVE_ACCESS_CLIENT_ID,
        "CF-Access-Client-Secret": env.CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET,
      }
    : null;
const SERVICE_TOKEN_PREFIX = "cf-access-client-";

// hosted_pages.js sizes a hosted tenant's pages with this too (ADR-0013 carries over).
export function sized(response, scale, deps) {
  if (scale === 1 || !isHtml(response)) return response;
  const injected = deps.injectStyle(response, typeScaleStyle(scale));
  const headers = new Headers(injected.headers);
  for (const name of ["ETag", "Last-Modified", "Content-Length"]) headers.delete(name);
  return new Response(injected.body, {
    status: injected.status,
    statusText: injected.statusText,
    headers,
  });
}

// `deps.sources` (d1_sources.js) is the deployment's sources table, or null when the Worker is
// not told where it is: the probe then lists no reviews, and a source decision is refused 503.
async function handleVote(request, env, deps) {
  if (request.method === "HEAD") return json({ authorized: true }, 200);
  if (request.method === "GET") {
    // The review each source holds, so a page corrects the marks it was rendered with, and the
    // reader's saved theme, which the page applies and keeps for the next (ADR-0114).
    const reviews = deps.sources ? await deps.sources.reviews() : null;
    return json({ authorized: true, theme: await deps.theme.current(), ...(reviews ? { reviews } : {}) }, 200);
  }
  if (request.method !== "POST") {
    return json({ error: "method not allowed" }, 405);
  }
  // A source decision is the Worker's own write: it never waits on the container or the promote
  // Worker (ADR-0050). A vote's body names no source, and is forwarded as it always was.
  const decision = await request.clone().json().catch(() => null);
  if (isDecisionBody(decision)) {
    // A page sends JSON. A cross-site form can send only a simple type, so requiring this one
    // keeps another site's form from making a decision with the reader's Access cookie.
    if (!(request.headers.get("Content-Type") ?? "").startsWith("application/json")) {
      return json({ error: "a decision is JSON" }, 415);
    }
    const [status, body] = await answerDecision(decision, deps.sources ?? null);
    return json(body, status);
  }
  const promoteUrl = env.CYRIS_PROMOTE_WORKER_URL;
  if (!promoteUrl) {
    // A page matches the code; the error is for whoever reads the response.
    return json({ error: "promote worker not configured", code: "promote_not_configured" }, 503);
  }
  try {
    const body = await request.json();
    const resp = await deps.fetchImpl(promoteUrl + "/promote", {
      method: "POST",
      headers: {
        // grade C: the vote bearer only this Worker holds; the container never forwards a vote (ADR-0072).
        Authorization: "Bearer " + env.CYRIS_PROMOTE_VOTE_TOKEN,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    });
    return new Response(resp.body, {
      status: resp.status,
      headers: { "Content-Type": "application/json" },
    });
  } catch {
    return json({ error: "promote worker failed" }, 502);
  }
}

const GEMINI_MODEL = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

async function handleGeminiProbe(url, deps) {
  const model = url.searchParams.get("model") ?? "";
  if (!GEMINI_MODEL.test(model)) {
    return json({ error: "model must contain only letters, numbers, dots, underscores, or hyphens" }, 400);
  }
  const result = await deps.probeGemini(model);
  return json(result.body, result.status);
}

export async function handleRequest(request, env, deps) {
  const url = new URL(request.url);

  // /triage was removed in M1; return 404 instead of proxying to the archive.
  if (url.pathname === "/triage" || url.pathname.startsWith("/triage/")) {
    return new Response("Not Found", { status: 404, headers: { "Content-Type": "text/plain" } });
  }

  // The gate is the only sign-in: every protected path, and every path once the archive is private.
  let readerEmail = null;
  if (PROTECTED(url.pathname) || privateArchive(env)) {
    const refusal = await accessRefusal(request, env, deps, (claims) => {
      if (typeof claims.email === "string" && HEADER_SAFE_EMAIL.test(claims.email)) readerEmail = claims.email;
      return null;
    });
    if (refusal) return json({ error: "forbidden", detail: refusal }, 403);
  }

  // The Access cookie rides on a request another site's page makes, and the container's own Origin
  // check is off behind this Worker, so every write is checked here: the same `crossSite` the
  // hosted Worker applies (ADR-0040 D5). A write is any method but GET, HEAD and OPTIONS, which
  // change nothing (the container takes DELETE and PUT on /api/sources and /api/topics). The
  // Worker's own pages send their own Origin, and curl with a service token sends none, so
  // neither is refused.
  if (!["GET", "HEAD", "OPTIONS"].includes(request.method) && PROTECTED(url.pathname) && crossSite(request)) {
    return json({ error: "a write is made from this site or with curl, not from another site" }, 403);
  }

  // The digest is a static snapshot Cloudflare already holds.
  if (!PROTECTED(url.pathname)) {
    const origin = archiveOrigin(env);
    if (!origin) {
      return new Response(
        "Neither CYRIS_PROMOTE_PAGES_PROJECT nor DIGEST_ORIGIN is set — name the " +
          "Pages project the digest deploys to, or point DIGEST_ORIGIN at its site",
        { status: 503, headers: { "Content-Type": "text/plain" } },
      );
    }
    const readsPage = request.method === "GET" || request.method === "HEAD";
    const scale = readsPage ? await deps.typeScale.current() : 1;
    // The archive origin is configurable, so it never sees the reader's Access credentials.
    const headers = new Headers(request.headers);
    for (const name of ACCESS_CREDENTIALS) headers.delete(name);
    const token = archiveToken(env);
    if (token) {
      // Headers yields lower-cased names; a reader's own token must not stand in for the Worker's.
      for (const name of [...headers.keys()]) if (name.startsWith(SERVICE_TOKEN_PREFIX)) headers.delete(name);
      for (const [name, value] of Object.entries(token)) headers.set(name, value);
    }
    if (scale !== 1) for (const name of VALIDATORS) headers.delete(name);
    const proxied = new Request(origin + url.pathname + url.search, new Request(request, { headers }));
    const upstream = await deps.fetchImpl(proxied);
    // The archive origin's Access answers the Worker's service token with a CF_Authorization cookie
    // of its own application; passed on, it would replace the reader's sign-in on this host.
    const kept = new Response(upstream.body, upstream);
    kept.headers.delete("Set-Cookie");
    return sized(kept, scale, deps);
  }

  // Access has already signed the reader in, so /login only sends them back where they came from.
  if (url.pathname === "/login") {
    const location = returnPath(url.searchParams.get("next"), url.origin);
    return new Response(null, { status: 302, headers: { Location: location } });
  }

  if (VOTE_ONLY(url.pathname)) {
    return handleVote(request, env, deps);
  }

  if (request.method === "POST" && url.pathname === "/api/diagnostics/gemini") {
    return handleGeminiProbe(url, deps);
  }

  if (request.method === "POST" && url.pathname === "/run") {
    const period = url.searchParams.get("period");
    const date = url.searchParams.get("date");
    if (period === null) {
      // `cyris run --if-due` dates its issue by the tick's own clock.
      if (date !== null) return json({ error: "date needs a period" }, 400);
      return json(await deps.startRun());
    }
    if (!RUN_PERIODS.includes(period)) {
      return json({ error: `period must be one of ${RUN_PERIODS.join(", ")}` }, 400);
    }
    if (date === null) return json(await deps.startRun(period));
    const refused = await refuseRunDate(date, deps);
    if (refused) return json({ error: refused[1] }, refused[0]);
    return json(await deps.startRun(period, date));
  }

  const toContainer = new Headers(request.headers);
  toContainer.delete(READER_EMAIL_HEADER);
  if (readerEmail) toContainer.set(READER_EMAIL_HEADER, readerEmail);
  const response = await deps.container(new Request(request, { headers: toContainer }));
  // The reader who saved a new size or theme sees it on the next page, not a minute later.
  if (request.method === "POST" && url.pathname === "/api/settings/values" && response.ok) {
    deps.typeScale.forget();
    deps.theme.forget();
  }
  if (!isHtml(response)) return response;
  return sized(response, await deps.typeScale.current(), deps);
}
