import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import { SignJWT, exportJWK, generateKeyPair } from "jose";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import worker from "../src/hosted.js";
import { MAX_PAGE_VIEWS_PER_DAY, PAGE_CHANNEL, READ_PATH, SITE_POLICY, VIEW_META, VOTES_META, VOTE_TOKEN_META, votePolicy } from "../src/hosted_pages.js";
import { MAX_CLICKS, MAX_VISIBLE_MS, handleRead } from "../src/hosted_read.js";
import { seedTenant } from "../src/hosted_seed.js";
import { SESSION_COOKIE, SESSION_TTL_MS, VOTE_TOKEN_TTL_MS } from "../src/hosted_session.js";
import { MAX_BODY_BYTES, handleVote } from "../src/hosted_vote.js";
import { MAX_QUEUED_VOTES } from "../src/tenant_votes.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The schedule the seed writes a tenant the registry has none for: one hour, in UTC.
const SEEDED_SCHEDULE = { times: ["08:00"], timeZone: "UTC" };

// The hosted Worker's entry itself, over the real registry and tenant databases, as
// hosted_login.test.js builds it; only the Email Service binding, the Access certs and workerd's
// HTMLRewriter are stand-ins.
// The hosted Worker's reader host, and its operator host, which serves only the operator's routes.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
// Where a request for `path` goes: an operator's /hosted/ route to the operator host, any other to
// the reader host.
const originOf = (path) => `https://${path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN}`;
const HTML = "text/html; charset=utf-8";
const AT = new Date("2026-11-21T06:00:00Z");
const ALPHA_URL = "https://alpha.example/story";
const BRAVO_URL = "https://bravo.example/story";
const PROMOTE = "https://cyris-promote.example.workers.dev";

// The page's own inline script is a stand-in; the vote button's real one is the template's.
const page = (tenant) => `<!doctype html><html><head><title>${tenant}</title></head><body>${tenant}</body></html>`;

let bound;
let privateKey;
let fetched;
let ctx;

async function seedWithArticle(tenant, articleUrl) {
  const db = bound.TENANT_DB.getByName(tenant);
  await seedTenant({
    db,
    tenant,
    schemaSql: SCHEMA_SQL,
    hostedSchemaSql: HOSTED_SCHEMA_SQL,
    startingValues: STARTING_VALUES,
    seed: SEED,
    catalog: FEED_CATALOG,
    schedule: SEEDED_SCHEDULE,
  });
  await db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, ?, ?, ?, ?)", [
    "2026-11-21",
    "morning",
    "{}",
    1,
    "2026-11-21T05:05:00+00:00",
  ]);
  await db.query(
    "INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?)",
    ["/2026-11-21-morning.html", page(tenant), HTML, "2026-11-21T05:05:00+00:00"],
  );
  await db.query(
    "INSERT INTO stored_articles (url, title, content, published_at, source_name, source_lane, first_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
    [articleUrl, "A story", "text", "2026-11-21T01:00:00+00:00", "Source", "read", "2026-11-21T02:00:00+00:00"],
  );
}

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  const keys = await generateKeyPair("RS256");
  privateKey = keys.privateKey;
  const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  fetched = [];
  vi.stubGlobal("fetch", async (input) => {
    fetched.push(String(input?.url ?? input));
    return Response.json({ keys: [jwk] });
  });
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: "AUD-VOTE",
    CYRIS_HOSTED_OPERATORS: OPERATOR,
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    // The shared promote Worker, configured as on any deployment: a hosted vote never reaches it.
    CYRIS_PROMOTE_WORKER_URL: PROMOTE,
    CYRIS_PROMOTE_VOTE_TOKEN: "promote-bearer",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };

  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) await registry.register(tenant);
  await seedWithArticle("alpha", ALPHA_URL);
  await seedWithArticle("bravo", BRAVO_URL);
  await registry.invite("alpha", "ana@example.com");
  await registry.invite("bravo", "bea@example.com");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

// The service token the operator signs in with: its Client ID, which Access signs in as `common_name`.
const OPERATOR = "operator-token.access";

const accessJwt = () =>
  new SignJWT({ common_name: OPERATOR })
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
    .setAudience("AUD-VOTE")
    .setIssuedAt()
    .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
    .sign(privateKey);

async function call(path, { method = "GET", session, operator = false, headers = {}, body, raw } = {}) {
  const sent = new Headers(headers);
  if (operator) sent.set("Cf-Access-Jwt-Assertion", await accessJwt());
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  let payload = raw;
  if (body !== undefined) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  const response = await worker.fetch(new Request(`${originOf(path)}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

async function signIn(email) {
  await call("/login", { method: "POST", headers: { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" }, raw: new URLSearchParams({ email }).toString() });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)?.[1];
  const confirmed = await call("/login/confirm", {
    method: "POST",
    headers: { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" },
    raw: new URLSearchParams({ token }).toString(),
  });
  return new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
}

// What a page's vote button reads: the token in the <meta> of the page the session was served,
// its tenant's latest issue at the reader site's root.
async function voteTokenOf(session) {
  const served = await call("/", { session });
  const text = await served.text();
  return { served, token: new RegExp(`<meta name="${VOTE_TOKEN_META}" content="([^"]+)">`).exec(text)?.[1] };
}

// The page's own request: sandboxed, so its Origin is the literal "null", and the token rides in a header.
const castVote = (token, body, { headers = {}, path = "/api/vote", session } = {}) =>
  call(path, {
    method: "POST",
    session,
    headers: { Origin: "null", "Sec-Fetch-Site": "cross-site", ...(token ? { "X-Cyris-Vote": token } : {}), ...headers },
    body,
  });

const queued = async (tenant) => (await bound.TENANT_DB.getByName(tenant).query("SELECT url, vote, ts FROM hosted_votes ORDER BY id", [])).rows;

describe("a tenant page's vote token", () => {
  it("is in the page a session is served, which may post its votes to the vote route and nowhere else", async () => {
    const session = await signIn("ana@example.com");

    const { served, token } = await voteTokenOf(session);

    expect(token).toBeTruthy();
    expect(served.headers.get("Content-Security-Policy")).toBe(votePolicy(ORIGIN));
    // The two routes a page sends to, the reading report's beside the vote's, and no third.
    expect(votePolicy(ORIGIN)).toContain(`connect-src ${ORIGIN}/api/vote ${ORIGIN}/api/read;`);
    expect(READ_PATH).toBe("/api/read");
    expect(votePolicy(ORIGIN)).toContain(`font-src ${ORIGIN}/static/fonts/;`);
    expect(votePolicy(ORIGIN)).not.toContain("allow-same-origin");
    // Every other answer of the site keeps connect-src 'none', and the cookie is not in the page.
    expect((await call("/20200101-1", { session })).headers.get("Content-Security-Policy")).toBe(SITE_POLICY);
    expect(await (await call("/", { session })).text()).not.toContain(session);
  });

  it("is never in the operator's copy of a page, which may post no vote at all", async () => {
    const served = await call("/hosted/tenants/alpha/page", { operator: true });

    expect(served.status).toBe(200);
    expect(await served.text()).not.toContain(VOTE_TOKEN_META);
    expect(served.headers.get("Content-Security-Policy")).toBe(SITE_POLICY);
    expect(SITE_POLICY).toContain("connect-src 'none'");
    // A page with no session is sent to sign in, with no page and no token.
    const unsigned = await call("/");
    expect(unsigned.status).toBe(302);
    expect(await unsigned.text()).not.toContain(VOTE_TOKEN_META);
  });

  it("opens no page: the token in a cookie is no session, and the session's cookie is no vote", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    expect((await call("/", { session: token })).status).toBe(302);
    expect((await castVote(null, { url: ALPHA_URL, vote: "up" }, { session })).status).toBe(401);
    expect(await queued("alpha")).toEqual([]);
  });
});

describe("the votes a page is served with", () => {
  // A URL with a query, whose & the template's `tojson` writes as a JSON escape (\x5c is a backslash).
  const QUERY_URL = "https://alpha.example/story?a=1&b=2";
  const group = (...urls) => `<span class="vote-group" data-urls='${JSON.stringify(urls).replaceAll("&", "\x5cu0026")}'></span>`;
  const shown = async (session) => {
    const text = await (await call("/", { session })).text();
    const meta = new RegExp(`<meta name="${VOTES_META}" content="([^"]*)">`).exec(text);
    return meta && JSON.parse(meta[1].replaceAll("&quot;", '"').replaceAll("&lt;", "<").replaceAll("&amp;", "&"));
  };

  beforeEach(async () => {
    for (const tenant of ["alpha", "bravo"]) {
      const db = bound.TENANT_DB.getByName(tenant);
      await db.query("UPDATE hosted_pages SET body = ?", [page(tenant).replace("</body>", `${group(ALPHA_URL, QUERY_URL)}${group(BRAVO_URL)}</body>`)]);
    }
    await bound.TENANT_DB.getByName("alpha").query(
      "INSERT INTO stored_articles (url, title, content, published_at, source_name, source_lane, first_seen_at) VALUES (?, 'B', 'text', '2026-11-21', 'Source', 'read', '2026-11-21')",
      [QUERY_URL],
    );
  });

  it("are the reader's own, the latest on each story, before a run applies them and after", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    const { token } = await voteTokenOf(ana);
    expect(await shown(ana)).toBeNull();

    await castVote(token, { url: ALPHA_URL, vote: "up" });
    await castVote(token, { url: ALPHA_URL, vote: "down" });
    await castVote(token, { url: QUERY_URL, vote: "up" });

    expect(await shown(ana)).toEqual({ [ALPHA_URL]: "down", [QUERY_URL]: "up" });
    expect(await shown(bea)).toBeNull();

    // What the run does (hosted_votes.py): the verdict and its stamp, and the queue emptied.
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query("UPDATE stored_articles SET triaged_at = '2026-11-21', state = CASE url WHEN ? THEN 'rejected' ELSE 'accepted' END", [ALPHA_URL]);
    await db.query("DELETE FROM hosted_votes", []);
    expect(await shown(ana)).toEqual({ [ALPHA_URL]: "down", [QUERY_URL]: "up" });

    await castVote(token, { url: ALPHA_URL, vote: "up" });
    expect(await shown(ana)).toEqual({ [ALPHA_URL]: "up", [QUERY_URL]: "up" });
  });

  it("are not a run's own verdicts, nor in the operator's copy", async () => {
    const ana = await signIn("ana@example.com");
    await bound.TENANT_DB.getByName("alpha").query("UPDATE stored_articles SET state = 'rejected'", []);
    expect(await shown(ana)).toBeNull();

    const { token } = await voteTokenOf(ana);
    await castVote(token, { url: ALPHA_URL, vote: "up" });
    expect(await (await call("/hosted/tenants/alpha/page", { operator: true })).text()).not.toContain(VOTES_META);
  });
});

describe("a vote", () => {
  it("is queued in the session's tenant with the Worker's own clock, and is answered to the sandboxed page", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    const answer = await castVote(token, { url: ALPHA_URL, vote: "down", digest_date: "2026-11-21", ts: "1999-01-01T00:00:00Z" });

    expect(answer.status).toBe(200);
    expect(await answer.json()).toEqual({ ok: true });
    // The page is Origin "null": it can read the answer only because the route names it.
    expect(answer.headers.get("Access-Control-Allow-Origin")).toBe("*");
    expect(answer.headers.get("Cache-Control")).toBe("no-store");
    expect(await queued("alpha")).toEqual([{ url: ALPHA_URL, vote: "down", ts: AT.toISOString() }]);
    expect(await queued("bravo")).toEqual([]);
  });

  it("shows the whole page to a live session's page only: the probe asks with the token", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    const probe = (headers) => call("/api/vote", { headers: { Origin: "null", "Sec-Fetch-Site": "cross-site", ...headers } });

    const open = await probe({ "X-Cyris-Vote": token });
    expect(open.status).toBe(200);
    // No `settings: false`: the gated controls open too, the Interest link among them (ADR-0048).
    // A seeded tenant's sources hold no review yet.
    expect(await open.json()).toEqual({ authorized: true, settings_link: true, reviews: {} });
    expect(open.headers.get("Access-Control-Allow-Origin")).toBe("*");
    // The cookie alone, a made-up token and another site each learn nothing.
    expect((await call("/api/vote", { session, headers: { Origin: "null" } })).status).toBe(401);
    expect((await probe({ "X-Cyris-Vote": `${token}x` })).status).toBe(401);
    expect((await probe({ "X-Cyris-Vote": token, Origin: "https://evil.example" })).status).toBe(403);
    expect(await queued("alpha")).toEqual([]);
  });

  it("is a preflight the page's own header can pass", async () => {
    const preflight = await call("/api/vote", { method: "OPTIONS", headers: { Origin: "null", "Access-Control-Request-Method": "POST" } });

    expect(preflight.status).toBe(204);
    expect(preflight.headers.get("Access-Control-Allow-Headers")).toContain("X-Cyris-Vote");
    expect(preflight.headers.get("Access-Control-Allow-Methods")).toBe("GET, POST");
  });

  it("never reaches the shared promote Worker", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    fetched.length = 0;

    await castVote(token, { url: ALPHA_URL, vote: "up" });

    expect(fetched.filter((url) => url.startsWith(PROMOTE))).toEqual([]);
    expect(fetched).toEqual([]);
  });

  it("is not taken for an article the tenant has not stored", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    for (const url of ["https://alpha.example/other", "https://alpha.example/story ", "javascript:alert(1)"]) {
      expect((await castVote(token, { url, vote: "up" })).status, url).toBe(404);
    }
    expect(await queued("alpha")).toEqual([]);
  });

  it("takes only up and down, a URL and a small JSON body", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    expect((await castVote(token, { url: ALPHA_URL, vote: "deep" })).status).toBe(400);
    expect((await castVote(token, { url: ALPHA_URL })).status).toBe(400);
    expect((await castVote(token, { url: 5, vote: "up" })).status).toBe(400);
    expect((await castVote(token, null)).status).toBe(400);
    expect((await call("/api/vote", { method: "POST", headers: { Origin: "null", "X-Cyris-Vote": token }, raw: "{not json" })).status).toBe(400);
    expect((await castVote(token, { url: ALPHA_URL, vote: "up", pad: "x".repeat(5000) })).status).toBe(413);
    expect((await call("/api/vote", { method: "PUT", headers: { "X-Cyris-Vote": token } })).status).toBe(405);
    expect(await queued("alpha")).toEqual([]);
  });

  it("reads an oversized body only as far as its bound, before any token is checked", async () => {
    // A body of 8 MiB in 1 KiB chunks, counting what the route pulls from it.
    const CHUNK = 1024;
    const sent = { bytes: 0 };
    const endless = () =>
      new ReadableStream({
        pull(controller) {
          if (sent.bytes >= 8 << 20) return controller.close();
          sent.bytes += CHUNK;
          controller.enqueue(new Uint8Array(CHUNK).fill(0x78));
        },
      });
    const deps = {
      voteSession: vi.fn(async () => null),
      recordVote: vi.fn(),
    };
    const request = (headers) =>
      new Request(`${ORIGIN}/api/vote`, { method: "POST", headers: { "X-Cyris-Vote": "x", ...headers }, body: endless(), duplex: "half" });

    // Declaring no length, the body is read until it passes the bound, then left.
    const unsized = await handleVote(request({}), deps);
    expect(unsized.status).toBe(413);
    expect(sent.bytes).toBeLessThanOrEqual(MAX_BODY_BYTES + 2 * CHUNK);

    // Declaring a length past the bound, it is refused unread.
    sent.bytes = 0;
    const declared = await handleVote(request({ "Content-Length": String(8 << 20) }), deps);
    expect(declared.status).toBe(413);
    expect(sent.bytes).toBeLessThanOrEqual(CHUNK);
    expect(deps.voteSession).not.toHaveBeenCalled();
    expect(deps.recordVote).not.toHaveBeenCalled();
  });

  it("is refused once a tenant's queue is full, until its run drains it", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    const db = bound.TENANT_DB.getByName("alpha");
    for (let i = 0; i < MAX_QUEUED_VOTES; i++) {
      await db.query("INSERT INTO hosted_votes (url, vote, ts) VALUES (?, 'up', ?)", [ALPHA_URL, AT.toISOString()]);
    }

    expect((await castVote(token, { url: ALPHA_URL, vote: "up" })).status).toBe(429);
    await db.query("DELETE FROM hosted_votes", []);
    expect((await castVote(token, { url: ALPHA_URL, vote: "up" })).status).toBe(200);
  });
});

describe("one tenant's session and another tenant's votes", () => {
  it("cannot cast a vote for bravo, whatever the request names", async () => {
    const ana = await signIn("ana@example.com");
    const { token } = await voteTokenOf(ana);
    const named = {
      path: "/api/vote?tenant=bravo",
      headers: { Referer: `${ORIGIN}/t/bravo/`, "X-Cyris-Tenant": "bravo", Cookie: "tenant=bravo" },
    };

    // Bravo's article is not alpha's: refused, and neither queue holds it.
    expect((await castVote(token, { url: BRAVO_URL, vote: "up", tenant: "bravo", tenant_id: "bravo" }, named)).status).toBe(404);
    expect(await queued("bravo")).toEqual([]);
    expect(await queued("alpha")).toEqual([]);

    // Alpha's own article, with every way of naming bravo: it is alpha's vote.
    const own = await castVote(token, { url: ALPHA_URL, vote: "up", tenant: "bravo", tenant_id: "bravo" }, named);
    expect(own.status).toBe(200);
    expect(await queued("alpha")).toHaveLength(1);
    expect(await queued("bravo")).toEqual([]);
  });

  it("gives each reader's page a token of its own tenant: bea's votes land in bravo", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    const { token: anaToken } = await voteTokenOf(ana);
    const { token: beaToken } = await voteTokenOf(bea);
    expect(anaToken).not.toBe(beaToken);

    expect((await castVote(beaToken, { url: BRAVO_URL, vote: "down" })).status).toBe(200);
    expect((await castVote(beaToken, { url: ALPHA_URL, vote: "down" })).status).toBe(404);

    expect(await queued("bravo")).toHaveLength(1);
    expect(await queued("alpha")).toEqual([]);
    // And a session is served its own tenant's page alone, so can never read the other's token.
    const beasPage = await (await call("/", { session: bea })).text();
    expect(beasPage).toContain("<title>bravo</title>");
    expect(beasPage).not.toContain(anaToken);
  });

  it("refuses a token whose session hash is another's, however the rest is made up", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    const { token: anaToken } = await voteTokenOf(ana);
    const { token: beaToken } = await voteTokenOf(bea);
    const [anaHash, anaIssued, anaMac] = anaToken.split(".");
    const [beaHash, beaIssued, beaMac] = beaToken.split(".");

    for (const forged of [
      `${beaHash}.${anaIssued}.${anaMac}`,
      `${beaHash}.${beaIssued}.${anaMac}`,
      `${anaHash}.${anaIssued}.`,
      `${anaHash}.${anaMac}`,
      anaHash,
      `${anaHash}.${anaIssued}.${anaMac}.x`,
      `${anaHash}.x.${anaMac}`,
      `${beaHash}.${beaIssued}.${"0".repeat(64)}`,
      "..",
      ".",
      "",
    ]) {
      expect((await castVote(forged, { url: BRAVO_URL, vote: "up" })).status, forged).toBe(401);
    }
    expect(beaMac).not.toBe(anaMac);
    expect(await queued("bravo")).toEqual([]);
  });
});

describe("a vote and forged requests", () => {
  it("is not cast by a cross-site form or fetch carrying the reader's cookie", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    const vote = { url: ALPHA_URL, vote: "up" };

    // The cookie alone, as a form on another site sends it: no token, so no vote.
    expect((await call("/api/vote", { method: "POST", session, headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site", "Content-Type": "text/plain" }, raw: JSON.stringify(vote) })).status).toBe(403);
    expect((await call("/api/vote", { method: "POST", session, raw: JSON.stringify(vote) })).status).toBe(401);
    // Even a page that learned the token, from a browser that names its site.
    expect((await castVote(token, vote, { headers: { Origin: "https://evil.example" }, session })).status).toBe(403);
    // A browser that sends no Origin but says the request is cross-site.
    const noOrigin = await call("/api/vote", { method: "POST", headers: { "Sec-Fetch-Site": "cross-site", "X-Cyris-Vote": token }, body: vote });
    expect(noOrigin.status).toBe(403);
    expect(await queued("alpha")).toEqual([]);
  });

  it("is taken from the Worker's own origin, and from a client that names no origin", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    const sameOrigin = await call("/api/vote", { method: "POST", headers: { Origin: ORIGIN, "Sec-Fetch-Site": "same-origin", "X-Cyris-Vote": token }, body: { url: ALPHA_URL, vote: "up" } });
    const curl = await call("/api/vote", { method: "POST", headers: { "X-Cyris-Vote": token }, body: { url: ALPHA_URL, vote: "down" } });

    expect([sameOrigin.status, curl.status]).toEqual([200, 200]);
  });

  it("ends with the session: sign-out, revoke and expiry each end the token at the next vote", async () => {
    const registry = tenantRegistry(env);
    const out = await signIn("ana@example.com");
    const revoked = await signIn("ana@example.com");
    const { token: outToken } = await voteTokenOf(out);
    const { token: revokedToken } = await voteTokenOf(revoked);
    expect((await castVote(outToken, { url: ALPHA_URL, vote: "up" })).status).toBe(200);

    await call("/logout", { method: "POST", session: out, headers: { Origin: ORIGIN } });
    const afterLogout = await castVote(outToken, { url: ALPHA_URL, vote: "up" });
    expect(afterLogout.status).toBe(401);
    expect(await afterLogout.json()).toEqual({ error: "sign in again to vote", code: "vote_session_ended" });
    // The other session of the same reader is a session of its own.
    expect((await castVote(revokedToken, { url: ALPHA_URL, vote: "up" })).status).toBe(200);

    await registry.revoke("alpha", "ana@example.com");
    expect((await castVote(revokedToken, { url: ALPHA_URL, vote: "up" })).status).toBe(401);

    vi.setSystemTime(new Date(AT.getTime() + SESSION_TTL_MS + 1000));
    expect((await castVote(revokedToken, { url: ALPHA_URL, vote: "up" })).status).toBe(401);
    expect(await queued("alpha")).toHaveLength(2);
  });
});

describe("a vote token's own lifetime", () => {
  it("ends hours after the page view that made it, while the session lives on", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    const vote = { url: ALPHA_URL, vote: "up" };

    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS - 1000));
    expect((await castVote(token, vote)).status).toBe(200);

    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS));
    // The session lives on, so the answer says the page is stale, not that the reader is out.
    const stale = await castVote(token, vote);
    expect(stale.status).toBe(401);
    expect(await stale.json()).toEqual({ error: "reload the page to vote", code: "vote_token_expired" });
    const probe = await call("/api/vote", { headers: { Origin: "null", "X-Cyris-Vote": token } });
    expect(probe.status).toBe(401);
    // Far under the session's own fourteen days.
    expect(VOTE_TOKEN_TTL_MS).toBeLessThanOrEqual(SESSION_TTL_MS / 28);

    // The session is still live: the next page view, a reload, carries a fresh token that votes.
    const { token: fresh } = await voteTokenOf(session);
    expect(fresh).not.toBe(token);
    expect((await castVote(fresh, vote)).status).toBe(200);
    expect(await queued("alpha")).toHaveLength(2);
  });

  it("is called ended, not expired, once its session has ended too", async () => {
    const out = await signIn("ana@example.com");
    const gone = await signIn("ana@example.com");
    const { token: outToken } = await voteTokenOf(out, "alpha");
    const { token: goneToken } = await voteTokenOf(gone, "alpha");
    const vote = { url: ALPHA_URL, vote: "up" };
    await call("/logout", { method: "POST", session: out, headers: { Origin: ORIGIN } });
    await tenantRegistry(env).revoke("alpha", "ana@example.com");

    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS + 1000));
    for (const token of [outToken, goneToken, "not.a.token"]) {
      const refused = await castVote(token, vote);
      expect(refused.status).toBe(401);
      expect((await refused.json()).code).toBe("vote_session_ended");
    }
    expect(await queued("alpha")).toEqual([]);
  });

  it("is called expired for a source decision and for the probe, as for a vote", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session, "alpha");
    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS));

    const decision = await castVote(token, { source: "Alpha Weekly", decision: "approve" });
    expect(decision.status).toBe(401);
    expect((await decision.json()).code).toBe("vote_token_expired");
    const probe = await call("/api/vote", { headers: { Origin: "null", "X-Cyris-Vote": token } });
    expect((await probe.json()).code).toBe("vote_token_expired");
  });

  it("cannot be lengthened by rewriting the time it names", async () => {
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);
    const [hash, issued, mac] = token.split(".");
    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS + 60_000));

    const later = String(Number(issued) + VOTE_TOKEN_TTL_MS / 1000);
    const forged = await castVote(`${hash}.${later}.${mac}`, { url: ALPHA_URL, vote: "up" });
    expect(forged.status).toBe(401);
    // A token whose MAC does not hold names nothing, so it is never "expired".
    expect((await forged.json()).code).toBe("vote_session_ended");
    // Nor made in advance: a token dated after now is refused even with its own MAC.
    const registry = tenantRegistry(env);
    const ahead = await registry.voteToken(hash, { now: new Date(Date.now() + 60_000) });
    expect(await registry.voteSession(ahead)).toBeNull();
    expect(await queued("alpha")).toEqual([]);
  });
});

describe("the registry's vote token", () => {
  it("is made for a live session only, and a new registry key ends every token", async () => {
    const registry = tenantRegistry(env);
    const session = await signIn("ana@example.com");
    const { token } = await voteTokenOf(session);

    expect(await registry.voteToken("0".repeat(64))).toBeNull();
    expect((await registry.voteSession(token)).tenant_id).toBe("alpha");

    const sql = bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql;
    sql.exec("UPDATE vote_key SET key = 'rotated'");
    expect(await registry.voteSession(token)).toBeNull();
  });
});

// The reading record: the row a signed-in reader's GET of an issue page writes, and the report the
// page beacons back. The page's own script is the template's (tests/test_html_digest.py); here the
// request it sends is made by hand, as a sandboxed page's beacon is: text/plain, Origin "null", the
// token in the body.
const viewsOf = async (tenant) =>
  (await bound.TENANT_DB.getByName(tenant).query("SELECT * FROM reading_views ORDER BY opened_at, id", [])).rows;

const viewOf = (html) => new RegExp(`<meta name="${VIEW_META}" content="([^"]+)">`).exec(html)?.[1];

// A page view: the page served to `session`, with the token and the view id it carries.
async function openPage(session, path = "/") {
  const served = await call(path, { session });
  const text = await served.text();
  return { served, text, token: new RegExp(`<meta name="${VOTE_TOKEN_META}" content="([^"]+)">`).exec(text)?.[1], view: viewOf(text) };
}

// What `navigator.sendBeacon('/api/read', JSON.stringify(...))` sends.
const beacon = (report, { headers = {}, raw } = {}) =>
  call(READ_PATH, {
    method: "POST",
    headers: { Origin: "null", "Sec-Fetch-Site": "cross-site", "Content-Type": "text/plain;charset=UTF-8", ...headers },
    raw: raw ?? JSON.stringify(report),
  });

const REPORT = { visible_ms: 42000, clicks: 0, layers: {} };

describe("a reader's opening of an issue page", () => {
  it("writes one reading row, copied from the issue's digests row, and puts its id in the page", async () => {
    const session = await signIn("ana@example.com");
    // A rerun overwrites saved_at; the row keeps the one the reader saw.
    const db = bound.TENANT_DB.getByName("alpha");
    expect((await viewsOf("alpha"))).toEqual([]);

    const { view, served } = await openPage(session);

    expect(served.status).toBe(200);
    expect(view).toMatch(/^[0-9a-f]{32}$/);
    expect(await viewsOf("alpha")).toEqual([
      {
        id: view,
        channel: PAGE_CHANNEL,
        issue_date: "2026-11-21",
        issue_period: "morning",
        issue_saved_at: "2026-11-21T05:05:00+00:00",
        opened_at: AT.toISOString(),
        visible_ms: 0,
        clicks: 0,
        layers: "{}",
        updated_at: AT.toISOString(),
        copied_at: null,
      },
    ]);
    // The row's saved_at is its own copy: a rerun of the issue leaves it.
    await db.query("UPDATE digests SET saved_at = ?", ["2026-11-21T09:00:00+00:00"]);
    expect((await viewsOf("alpha"))[0].issue_saved_at).toBe("2026-11-21T05:05:00+00:00");
    expect(await viewsOf("bravo")).toEqual([]);
  });

  it("is written for the latest issue at / and for an issue by its URL, a row each time, with a fresh id", async () => {
    const session = await signIn("ana@example.com");

    const latest = await openPage(session, "/");
    const byUrl = await openPage(session, "/20261121-1");
    const again = await openPage(session, "/20261121-1");

    expect(new Set([latest.view, byUrl.view, again.view]).size).toBe(3);
    expect((await viewsOf("alpha")).map((row) => row.id).sort()).toEqual([latest.view, byUrl.view, again.view].sort());
  });

  it("is written by a signed-in GET of an issue page and by nothing else", async () => {
    const session = await signIn("ana@example.com");
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?)", [
      "/2026-11-21-morning-raw.html",
      "<html><head></head><body>raw</body></html>",
      HTML,
      "2026-11-21T05:05:00+00:00",
    ]);
    await db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?)", [
      "/index.html",
      "<html><head></head><body>archive</body></html>",
      HTML,
      "2026-11-21T05:05:00+00:00",
    ]);

    // The archive and the raw page are pages with a token and no view: nothing is written.
    for (const path of ["/issues", "/20261121-1-raw"]) {
      const opened = await openPage(session, path);
      expect([path, opened.served.status, Boolean(opened.token), opened.view]).toEqual([path, 200, true, undefined]);
    }
    // A HEAD request, the operator's copy of the page and a request with no session write none.
    expect((await call("/", { method: "HEAD", session })).status).toBe(200);
    const operatorCopy = await call("/hosted/tenants/alpha/page", { operator: true });
    expect(operatorCopy.status).toBe(200);
    expect(await operatorCopy.text()).not.toContain(VIEW_META);
    expect((await call("/")).status).toBe(302);
    // A page that does not exist, and a path no issue has, write none either.
    expect((await call("/20200101-1", { session })).status).toBe(404);
    expect(await viewsOf("alpha")).toEqual([]);
  });

  it("writes into the tenant the session names, never another's", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");

    const { view } = await openPage(bea);

    expect(await viewsOf("alpha")).toEqual([]);
    expect((await viewsOf("bravo")).map((row) => row.id)).toEqual([view]);
    expect(await viewOf(await (await call("/", { session: ana })).text())).not.toBe(view);
  });

  it("leaves the page as it was, with no view meta, when the table is not there yet", async () => {
    const session = await signIn("ana@example.com");
    await bound.TENANT_DB.getByName("alpha").query("DROP TABLE reading_views", []);
    vi.spyOn(console, "warn").mockImplementation(() => {});

    const { served, text, token, view } = await openPage(session);

    expect(served.status).toBe(200);
    expect(text).toContain("alpha");
    expect(token).toBeTruthy();
    expect(view).toBeUndefined();
    expect(served.headers.get("Content-Security-Policy")).toBe(votePolicy(ORIGIN));
  });
});

describe("the day's cap on a tenant's page readings", () => {
  // Rows written straight into alpha's table, each opened at `at` on `channel`.
  async function fill(count, { at = AT.toISOString(), channel = PAGE_CHANNEL } = {}) {
    const db = bound.TENANT_DB.getByName("alpha");
    for (let i = 0; i < count; i += 1) {
      await db.query(
        "INSERT INTO reading_views (id, channel, issue_date, issue_period, issue_saved_at, opened_at, updated_at) VALUES (?, ?, '2026-11-21', 'morning', ?, ?, ?)",
        [`${channel}-${at}-${i}`, channel, at, at, at],
      );
    }
  }

  it("serves the page as ever, and writes no row and no cyris-view meta, once the day holds 50", async () => {
    const session = await signIn("ana@example.com");
    await fill(MAX_PAGE_VIEWS_PER_DAY - 1);

    const last = await openPage(session);
    const over = await openPage(session);

    expect(MAX_PAGE_VIEWS_PER_DAY).toBe(50);
    expect(last.view).toMatch(/^[0-9a-f]{32}$/);
    expect(over.served.status).toBe(200);
    expect(over.text).toContain("alpha");
    expect(over.token).toBeTruthy();
    expect(over.view).toBeUndefined();
    expect(over.text).not.toContain(VIEW_META);
    expect(await viewsOf("alpha")).toHaveLength(MAX_PAGE_VIEWS_PER_DAY);
  });

  it("is counted apart from the MCP channel: a day full of agent reads leaves the page open", async () => {
    const session = await signIn("ana@example.com");
    await fill(MAX_PAGE_VIEWS_PER_DAY, { channel: "mcp" });

    expect((await openPage(session)).view).toMatch(/^[0-9a-f]{32}$/);
  });

  it("is counted per tenant: one tenant's full day leaves another's open", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    await fill(MAX_PAGE_VIEWS_PER_DAY);

    expect((await openPage(ana)).view).toBeUndefined();
    expect((await openPage(bea)).view).toMatch(/^[0-9a-f]{32}$/);
  });

  it("counts the UTC day only: yesterday's rows, and other channels' rows, are not today's", async () => {
    const session = await signIn("ana@example.com");
    await fill(MAX_PAGE_VIEWS_PER_DAY, { at: "2026-11-20T23:59:59.999Z" });
    await fill(MAX_PAGE_VIEWS_PER_DAY, { channel: "mail" });
    expect((await openPage(session)).view).toBeTruthy();

    // Today's rows fill the day; the next UTC day starts again at midnight.
    await fill(MAX_PAGE_VIEWS_PER_DAY - 1);
    expect((await openPage(session)).view).toBeUndefined();
    vi.setSystemTime(new Date("2026-11-22T00:00:00Z"));
    expect((await openPage(session)).view).toBeTruthy();
    // The last instant of a day is that day's, not the next's.
    vi.setSystemTime(new Date("2026-11-21T23:59:59.999Z"));
    expect((await openPage(session)).view).toBeUndefined();
  });

  it("holds under concurrent openings: a day with one place left takes one of ten at once", async () => {
    const session = await signIn("ana@example.com");
    await fill(MAX_PAGE_VIEWS_PER_DAY - 1);

    const opened = await Promise.all(Array.from({ length: 10 }, () => openPage(session)));

    expect(opened.filter((page) => page.view)).toHaveLength(1);
    expect(opened.every((page) => page.served.status === 200)).toBe(true);
    expect(await viewsOf("alpha")).toHaveLength(MAX_PAGE_VIEWS_PER_DAY);
  });

  it("judges the cap in the statement that writes the row, never in one before it", async () => {
    const TENANT_DB = namespace();
    const statements = [];
    const alpha = TENANT_DB.getByName("alpha");
    await seedTenant({ db: alpha, tenant: "alpha", schemaSql: SCHEMA_SQL, hostedSchemaSql: HOSTED_SCHEMA_SQL, startingValues: STARTING_VALUES, seed: SEED, catalog: FEED_CATALOG, schedule: SEEDED_SCHEDULE });
    await alpha.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES ('2026-11-21', 'morning', '{}', 1, '2026-11-21T05:05:00+00:00')", []);
    await alpha.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES ('/2026-11-21-morning.html', ?, ?, '2026-11-21T05:05:00+00:00')", [page("alpha"), HTML]);
    const db = {
      query: (sql, params) => {
        if (/reading_views/.test(sql)) statements.push(sql);
        return alpha.query(sql, params);
      },
    };

    const { serveTenantPage } = await import("../src/hosted_pages.js");
    await serveTenantPage(new Request(`${ORIGIN}/`), {
      tenant: "alpha",
      rest: "/",
      db,
      deps: { typeScale: { current: async () => 1 }, theme: { current: async () => "system" }, injectStyle: (response) => response, markTheme: (response) => response },
      voteToken: async () => "token-1",
    });

    expect(statements).toHaveLength(1);
    expect(statements[0]).toMatch(/^INSERT INTO reading_views[\s\S]*count\(\*\) FROM reading_views[\s\S]*< \?$/);
  });
});

describe("a reading report", () => {
  it("raises the row the page's view id names, with the Worker's own clock, and answers 204 to the sandboxed page", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);
    vi.setSystemTime(new Date(AT.getTime() + 60_000));

    const answer = await beacon({ token, view, ...REPORT });

    expect(answer.status).toBe(204);
    expect(answer.headers.get("Access-Control-Allow-Origin")).toBe("*");
    const [row] = await viewsOf("alpha");
    expect(row).toMatchObject({ id: view, visible_ms: 42000, clicks: 0, layers: "{}", opened_at: AT.toISOString() });
    expect(row.updated_at).toBe(new Date(AT.getTime() + 60_000).toISOString());
    // One row: the report updated the one the page's opening wrote.
    expect(await viewsOf("alpha")).toHaveLength(1);
  });

  it("keeps the larger of a value sent twice, and never adds them", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);

    await beacon({ token, view, visible_ms: 30000, clicks: 3, layers: {} });
    await beacon({ token, view, visible_ms: 30000, clicks: 3, layers: {} });
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 30000, clicks: 3 }]);
    // A report that arrives late, with less, lowers nothing.
    await beacon({ token, view, visible_ms: 10000, clicks: 1, layers: {} });
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 30000, clicks: 3 }]);
    await beacon({ token, view, visible_ms: 31000, clicks: 2, layers: {} });
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 31000, clicks: 3 }]);
  });

  it("takes the credential from the body's vote token alone: a cookie and a header are no credential", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);

    // The reader's cookie with no token in the body: refused as signed out. A cookie and a header
    // of the vote route beside a token that is not valid change nothing.
    const cookieOnly = await call(READ_PATH, { method: "POST", session, headers: { Origin: "null" }, raw: JSON.stringify({ view, ...REPORT }) });
    expect(cookieOnly.status).toBe(400);
    const cookieAndHeader = await beacon({ token: "made-up", view, ...REPORT }, { headers: { "X-Cyris-Vote": token, Cookie: `${SESSION_COOKIE}=${session}` } });
    expect(cookieAndHeader.status).toBe(401);
    expect(await cookieAndHeader.json()).toEqual({ error: "sign in again to report", code: "vote_session_ended" });
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 0 }]);
  });

  it("is refused from another site, and let through from the sandboxed page's own Origin null", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);
    const report = { token, view, ...REPORT };

    expect((await beacon(report, { headers: { Origin: "https://evil.example" } })).status).toBe(403);
    // No Origin, but a browser's Sec-Fetch-Site says cross-site.
    const noOrigin = await call(READ_PATH, { method: "POST", headers: { "Sec-Fetch-Site": "cross-site" }, raw: JSON.stringify(report) });
    expect(noOrigin.status).toBe(403);
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 0 }]);
    expect((await beacon(report)).status).toBe(204);
    // A client that names no origin, such as a script, is no browser's and takes the token.
    expect((await call(READ_PATH, { method: "POST", raw: JSON.stringify(report) })).status).toBe(204);
  });

  it("answers 401 to a token that is none, ended or past its lifetime, and writes nothing", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);

    const none = await beacon({ token: `${token}x`, view, ...REPORT });
    expect(none.status).toBe(401);
    expect((await none.json()).code).toBe("vote_session_ended");
    vi.setSystemTime(new Date(AT.getTime() + VOTE_TOKEN_TTL_MS));
    const stale = await beacon({ token, view, ...REPORT });
    expect(stale.status).toBe(401);
    expect((await stale.json()).code).toBe("vote_token_expired");
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 0 }]);
  });

  it("writes into the token's own tenant only: another tenant's view id names no row there", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    const { token: alphaToken, view: alphaView } = await openPage(ana);
    const { token: bravoToken, view: bravoView } = await openPage(bea);

    // Alpha's token names bravo's view id, and bravo's token alpha's: each is a 204 that writes nothing.
    expect((await beacon({ token: alphaToken, view: bravoView, ...REPORT })).status).toBe(204);
    expect((await beacon({ token: bravoToken, view: alphaView, visible_ms: 9000, clicks: 9, layers: {} })).status).toBe(204);
    expect(await viewsOf("alpha")).toMatchObject([{ id: alphaView, visible_ms: 0, clicks: 0 }]);
    expect(await viewsOf("bravo")).toMatchObject([{ id: bravoView, visible_ms: 0, clicks: 0 }]);
    // Each token reaches its own view.
    expect((await beacon({ token: alphaToken, view: alphaView, ...REPORT })).status).toBe(204);
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 42000 }]);
    expect(await viewsOf("bravo")).toMatchObject([{ visible_ms: 0 }]);
  });

  it("answers 204 and writes nothing for a view the table does not hold, or no table at all", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);

    expect((await beacon({ token, view: "0".repeat(32), ...REPORT })).status).toBe(204);
    await bound.TENANT_DB.getByName("alpha").query("DROP TABLE reading_views", []);
    expect((await beacon({ token, view, ...REPORT })).status).toBe(204);
  });

  it("takes whole non-negative numbers up to a bound, and a small JSON string of the shape", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);
    const bad = [
      { token, view, visible_ms: -1, clicks: 0, layers: {} },
      { token, view, visible_ms: 1.5, clicks: 0, layers: {} },
      { token, view, visible_ms: "5", clicks: 0, layers: {} },
      { token, view, visible_ms: 5, clicks: -1, layers: {} },
      { token, view, visible_ms: 5, clicks: null, layers: {} },
      { token, view, visible_ms: 5, clicks: 0, layers: [] },
      { token, view, visible_ms: 5, clicks: 0 },
      { token, visible_ms: 5, clicks: 0, layers: {} },
      { token, view: 5, visible_ms: 5, clicks: 0, layers: {} },
      { token, view: "x".repeat(65), visible_ms: 5, clicks: 0, layers: {} },
      { view, visible_ms: 5, clicks: 0, layers: {} },
      [token, view],
      null,
      "text",
    ];
    for (const report of bad) expect((await beacon(report)).status, JSON.stringify(report)).toBe(400);
    expect((await beacon(null, { raw: "{not json" })).status).toBe(400);
    expect((await beacon({ token, view, ...REPORT, pad: "x".repeat(MAX_BODY_BYTES) })).status).toBe(413);
    expect((await call(READ_PATH, { method: "GET", headers: { Origin: "null" } })).status).toBe(405);
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 0, clicks: 0 }]);

    // Past the bound is kept as the bound, not refused: the report is still a reading.
    expect((await beacon({ token, view, visible_ms: MAX_VISIBLE_MS * 5, clicks: MAX_CLICKS * 5, layers: {} })).status).toBe(204);
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: MAX_VISIBLE_MS, clicks: MAX_CLICKS }]);
  });

  it("keeps the union of the layers it is sent: a true flag is never taken back, and later reports add", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);
    const layersOf = async () => JSON.parse((await viewsOf("alpha"))[0].layers);
    const send = async (layers) => expect((await beacon({ token, view, visible_ms: 1, clicks: 0, layers })).status).toBe(204);

    await send({ stories: { reached: true, finished: false } });
    expect(await layersOf()).toEqual({ stories: { reached: true, finished: false } });
    // A report with false, or with nothing, for what an earlier one set true changes nothing.
    await send({ stories: { reached: false, finished: false } });
    await send({});
    expect(await layersOf()).toEqual({ stories: { reached: true, finished: false } });
    // A later report adds a flag and a layer; an earlier layer it leaves out stays.
    await send({ stories: { reached: true, finished: true }, topics: { reached: true } });
    expect(await layersOf()).toEqual({
      stories: { reached: true, finished: true },
      topics: { reached: true, finished: false },
    });
    await send({ glance: { reached: false, finished: true } });
    expect(await layersOf()).toEqual({
      stories: { reached: true, finished: true },
      topics: { reached: true, finished: false },
      glance: { reached: false, finished: true },
    });
  });

  it("takes only the keys stories, topics and glance and boolean flags, and stores nothing of a refused report", async () => {
    const session = await signIn("ana@example.com");
    const { token, view } = await openPage(session);
    const yes = { reached: true, finished: true };
    const bad = [
      { Stories: yes },
      { tracking: yes },
      { "Top Stories": yes },
      { __proto__x: yes },
      { stories: { reached: 1, finished: false } },
      { stories: { reached: "true" } },
      { stories: { finished: null } },
      { stories: { reached: true, finished: true, skipped: true } },
      { stories: true },
      { stories: [true, true] },
      { stories: null },
      { stories: yes, tracking: yes },
    ];
    for (const layers of bad) {
      const answer = await beacon({ token, view, visible_ms: 9000, clicks: 4, layers });
      expect(answer.status, JSON.stringify(layers)).toBe(400);
    }
    expect(await viewsOf("alpha")).toMatchObject([{ visible_ms: 0, clicks: 0, layers: "{}" }]);
  });

  it("is a preflight-free request: a simple POST of text/plain, and the route answers an OPTIONS all the same", async () => {
    const preflight = await call(READ_PATH, { method: "OPTIONS", headers: { Origin: "null", "Access-Control-Request-Method": "POST" } });

    expect(preflight.status).toBe(204);
    expect(preflight.headers.get("Access-Control-Allow-Origin")).toBe("*");
  });

  it("is refused 409 for a tenant whose deletion is pending, and writes nothing", async () => {
    const recordRead = vi.fn();
    const deps = {
      voteSession: async () => ({ tenant_id: "alpha", status: "pending_deletion" }),
      voteTokenExpired: async () => false,
      recordRead,
    };

    const answer = await handleRead(
      new Request(`${ORIGIN}${READ_PATH}`, { method: "POST", headers: { Origin: "null" }, body: JSON.stringify({ token: "t", view: "v", ...REPORT }) }),
      deps,
    );

    expect(answer.status).toBe(409);
    expect((await answer.json()).code).toBe("deletion_pending");
    expect(recordRead).not.toHaveBeenCalled();
  });

  it("reads an oversized body only as far as its bound, before any token is checked", async () => {
    const CHUNK = 1024;
    const sent = { bytes: 0 };
    const endless = () =>
      new ReadableStream({
        pull(controller) {
          if (sent.bytes >= 8 << 20) return controller.close();
          sent.bytes += CHUNK;
          controller.enqueue(new Uint8Array(CHUNK).fill(0x78));
        },
      });
    const deps = { voteSession: vi.fn(async () => null), recordRead: vi.fn() };

    const answer = await handleRead(new Request(`${ORIGIN}${READ_PATH}`, { method: "POST", body: endless(), duplex: "half" }), deps);

    expect(answer.status).toBe(413);
    expect(sent.bytes).toBeLessThanOrEqual(MAX_BODY_BYTES + 2 * CHUNK);
    expect(deps.voteSession).not.toHaveBeenCalled();
  });
});
