import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import { gunzipSync } from "node:zlib";
import { generateKeyPair, exportJWK, SignJWT } from "jose";
import worker from "../src/hosted.js";
import { LOCATION_HINT, TENANT } from "../src/tenant_db.js";
import RESERVED_IDS from "../src/hosted_reserved_ids.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import {
  SESSION_TTL_MS,
  SIGN_IN_ADDRESS_CAP,
  SIGN_IN_DAY_MS,
  SIGN_IN_GAP_MS,
  SIGN_IN_HOUR_MS,
  SIGN_IN_TENANT_DAILY_CAP,
  INVITE_TTL_MS,
  SIGN_IN_TTL_MS,
} from "../src/hosted_session.js";
import { REGISTRY_NAME, REGISTRY_SCHEMA, TENANT_ID_LENGTH, TenantRegistry, newTenantId, refuseTenantId, tenantRegistry } from "../src/tenant_registry.js";
import { TENANT_STATUSES } from "../src/tenant_status.js";
import { DEFAULT_DAILY_RUN_CAP, DEFAULT_MAX_DIGEST_TIMES } from "../src/run_queue.js";
import { SCHEMA_SQL, alarmStorage, drainAlarms, namespace, registryNamespace, registryObject, sqlStorage } from "./sql_storage.js";
import { HOSTS, originFor } from "./hosts.js";

const AT = new Date("2026-11-18T06:00:00Z");
const STAMP = "2026-11-18T06:00:00+00:00";
const later = (ms) => new Date(AT.getTime() + ms);

// The registry's sign-in rows, as the operator's invite and a reader's sign-in leave them.
describe("the registry's sign-in", () => {
  // alpha and bravo are registered; ana is on alpha's list, bea on bravo's.
  function signInRegistry() {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.register("bravo", { now: AT });
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.invite("bravo", "bea@example.com", { now: AT });
    return registry;
  }
  const rows = (registry, table) => registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();

  it("puts an address on one tenant's list only, as the operator names it, trimmed and lower-cased", () => {
    const registry = signInRegistry();

    expect(registry.invite("alpha", "  Ana@Example.COM ", { now: later(1000) })).toEqual({
      member: { email: "ana@example.com", tenant_id: "alpha", created_at: STAMP },
    });
    expect(registry.invite("bravo", "ana@example.com")).toEqual({
      refused: "ana@example.com is already invited to alpha",
      status: 409,
    });
    expect(registry.invite("charlie", "cy@example.com")).toMatchObject({ status: 404 });
    expect(registry.invite("alpha", "not an address")).toMatchObject({ status: 400 });
    expect(registry.members("alpha", { now: AT })).toEqual([{ email: "ana@example.com", created_at: STAMP, sessions: 0 }]);
  });

  it("holds one address on a tenant's list: another is refused until the operator revokes the first", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT });

    expect(registry.invite("alpha", "Al@Example.com", { now: later(1000) })).toEqual({
      refused: "alpha already has a reader, ana@example.com; revoke it first",
      status: 409,
    });
    expect(registry.members("alpha", { now: AT }).map((member) => member.email)).toEqual(["ana@example.com"]);
    expect(registry.issueSignIn("al@example.com", "h-al", { now: later(1000) })).toEqual({ refused: "not invited" });
    expect(registry.session("s-ana", { now: later(1000) })).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });

    registry.revoke("alpha", "ana@example.com");
    expect(registry.invite("alpha", "al@example.com", { now: later(2000) }).member).toMatchObject({ email: "al@example.com", tenant_id: "alpha" });
    expect(registry.members("alpha", { now: AT }).map((member) => member.email)).toEqual(["al@example.com"]);
    expect(registry.session("s-ana", { now: later(2000) })).toBeNull();
    expect(registry.invite("alpha", "ana@example.com")).toMatchObject({ status: 409 });
  });

  it("issues a link only to an address on a registered tenant's list, for that tenant, keyed by its hash", () => {
    const registry = signInRegistry();

    expect(registry.issueSignIn("stranger@example.com", "h-stranger", { now: AT })).toEqual({ refused: "not invited" });
    expect(registry.issueSignIn("ANA@example.com", "h-ana", { now: AT })).toEqual({
      tenant: "alpha",
      expires_at: "2026-11-18T06:15:00+00:00",
    });
    expect(rows(registry, "invites")).toEqual([
      {
        code: "h-ana",
        email: "ana@example.com",
        tenant_id: "alpha",
        created_at: STAMP,
        expires_at: "2026-11-18T06:15:00+00:00",
        used_at: null,
        self_sign_up: 0,
      },
    ]);
  });

  it("mails an address at most one link a minute", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-1", { now: AT });

    expect(registry.issueSignIn("ana@example.com", "h-2", { now: later(SIGN_IN_GAP_MS - 1000) }).refused).toMatch(/less than a minute/);
    expect(registry.issueSignIn("ana@example.com", "h-3", { now: later(SIGN_IN_GAP_MS + 1000) }).tenant).toBe("alpha");
    expect(rows(registry, "invites").map((row) => row.code)).toEqual(["h-1", "h-3"]);
  });

  // A reader's ask at /login, and the operator's invitation, as the two callers make them.
  const ask = (registry, email, code, ms = 0) => registry.issueSignIn(email, code, { now: later(ms) });
  const invitation = (registry, email, code, ms = 0) => registry.issueSignIn(email, code, { now: later(ms), invitation: true });
  const step = SIGN_IN_GAP_MS + 1000;

  it("lets one address ask for at most SIGN_IN_ADDRESS_CAP links in any hour, and again within the hour", () => {
    const registry = signInRegistry();
    for (let i = 0; i < SIGN_IN_ADDRESS_CAP; i++) expect(ask(registry, "ana@example.com", `h-${i}`, i * step).tenant).toBe("alpha");

    const past = ask(registry, "ana@example.com", "h-past", SIGN_IN_ADDRESS_CAP * step);
    expect(past).toMatchObject({ capped: "address" });
    expect(past.tenant).toBeUndefined();
    expect(rows(registry, "invites").map((row) => row.code)).not.toContain("h-past");
    // Another address is not held by ana's cap, and an hour after her first ask she gets a link again.
    expect(ask(registry, "bea@example.com", "h-bea", SIGN_IN_ADDRESS_CAP * step).tenant).toBe("bravo");
    expect(ask(registry, "ana@example.com", "h-next", SIGN_IN_HOUR_MS + 1000).tenant).toBe("alpha");
  });

  it("lets one tenant's reader ask for at most SIGN_IN_TENANT_DAILY_CAP links in any day, holding no other tenant", () => {
    const registry = signInRegistry();
    // ana asks as often as the address's cap lets her, an hour's worth at a time.
    const asks = [];
    for (let ms = 0; asks.length < SIGN_IN_TENANT_DAILY_CAP; ms += SIGN_IN_HOUR_MS / SIGN_IN_ADDRESS_CAP + 1000) asks.push(ms);
    for (const ms of asks) expect(ask(registry, "ana@example.com", `h-${ms}`, ms).tenant).toBe("alpha");
    const last = asks.at(-1);

    expect(ask(registry, "ana@example.com", "h-held", last + SIGN_IN_HOUR_MS)).toMatchObject({ capped: "tenant" });
    expect(ask(registry, "bea@example.com", "h-bea", last + SIGN_IN_HOUR_MS).tenant).toBe("bravo");
    // A day after her first ask, one more is let through.
    expect(ask(registry, "ana@example.com", "h-next", SIGN_IN_DAY_MS + 1000).tenant).toBe("alpha");
  });

  it("holds no tenant's reader for a flood of any number of other tenants, sharing no budget between them", () => {
    const registry = signInRegistry();
    // Twenty tenants, each reader asked for as fast as a link can be issued, the address cap's pace,
    // a whole day long: under the shared daily ceiling this replaced, three were enough to hold every
    // tenant. Asking at the gap's pace instead adds only refused asks, and made the test exceed
    // vitest's 5 s timeout on a CI runner.
    const flooded = Array.from({ length: 20 }, (_, i) => [`flood${i}`, `reader${i}@example.com`]);
    for (const [tenant, email] of flooded) {
      registry.register(tenant, { now: AT });
      registry.invite(tenant, email, { now: AT });
    }
    let issued = 0;
    for (let ms = 0; ms < SIGN_IN_DAY_MS; ms += SIGN_IN_HOUR_MS / SIGN_IN_ADDRESS_CAP + 1000) {
      for (const [, email] of flooded) if (ask(registry, email, `h-${email}-${ms}`, ms).tenant) issued++;
    }
    expect(issued).toBe(flooded.length * SIGN_IN_TENANT_DAILY_CAP);

    // bravo's reader, and alpha's, are still each mailed a link, at the flood's height.
    expect(ask(registry, "bea@example.com", "h-bea", SIGN_IN_DAY_MS - 1000).tenant).toBe("bravo");
    expect(ask(registry, "ana@example.com", "h-ana", SIGN_IN_DAY_MS - 1000).tenant).toBe("alpha");
  });

  it("issues the operator's invitation whatever the gap and the caps, counting it against none", () => {
    const registry = signInRegistry();
    for (let i = 0; i <= SIGN_IN_ADDRESS_CAP; i++) ask(registry, "ana@example.com", `h-${i}`, i * step);
    expect(ask(registry, "ana@example.com", "h-held", SIGN_IN_ADDRESS_CAP * step + 1000)).toMatchObject({ capped: "address" });

    // Held by its cap and inside the gap, ana is still invited again at once.
    expect(invitation(registry, "ana@example.com", "h-invite", SIGN_IN_ADDRESS_CAP * step + 2000).tenant).toBe("alpha");
    // Invitations however many take nothing from the tenant's day.
    for (let i = 0; i < SIGN_IN_TENANT_DAILY_CAP * 3; i++) expect(invitation(registry, "bea@example.com", `h-bea-${i}`).tenant).toBe("bravo");
    expect(rows(registry, "sign_in_asks").filter((row) => row.tenant_id === "bravo")).toEqual([]);
    expect(ask(registry, "bea@example.com", "h-bea", step).tenant).toBe("bravo");
    // An invitation still goes only to an address on the list.
    expect(invitation(registry, "stranger@example.com", "h-x")).toEqual({ refused: "not invited" });
  });

  it("writes nothing for an address off the list, however often it asks, and counts none against the caps", () => {
    const registry = signInRegistry();
    const tables = ["members", "invites", "sessions", "tenants", "sign_in_asks"];
    const before = JSON.stringify(tables.map((table) => rows(registry, table)));

    for (let i = 0; i < SIGN_IN_TENANT_DAILY_CAP * 30; i++) {
      expect(ask(registry, `stranger${i}@example.com`, `h-${i}`)).toEqual({ refused: "not invited" });
    }

    expect(JSON.stringify(tables.map((table) => rows(registry, table)))).toBe(before);
    expect(ask(registry, "ana@example.com", "h-ana").tenant).toBe("alpha");
  });

  it("deletes a link's row once it expires, and an ask's a day after it, and revokes both with the address", () => {
    const registry = signInRegistry();
    ask(registry, "ana@example.com", "h-ana");
    ask(registry, "bea@example.com", "h-bea");

    ask(registry, "stranger@example.com", "h-x", SIGN_IN_TTL_MS + 1000);
    expect(rows(registry, "invites")).toEqual([]);
    expect(rows(registry, "sign_in_asks").map((row) => row.email)).toEqual(["ana@example.com", "bea@example.com"]);
    registry.revoke("bravo", "bea@example.com");
    expect(rows(registry, "sign_in_asks").map((row) => row.email)).toEqual(["ana@example.com"]);
    ask(registry, "stranger@example.com", "h-x", SIGN_IN_DAY_MS);
    expect(rows(registry, "sign_in_asks")).toEqual([]);
  });

  it("opens a session for the link's own address and tenant, once", () => {
    const registry = signInRegistry();
    registry.issueSignIn("bea@example.com", "h-bea", { now: AT });

    expect(registry.redeemSignIn("h-bea", "s-1", { now: later(60_000) })).toEqual({
      tenant: "bravo",
      expires_at: new Date(AT.getTime() + 60_000 + SESSION_TTL_MS).toISOString().slice(0, 19) + "+00:00",
    });
    expect(registry.session("s-1", { now: later(120_000) })).toMatchObject({ tenant_id: "bravo", email: "bea@example.com" });
    // The same link again opens nothing, and leaves the first session as it was.
    expect(registry.redeemSignIn("h-bea", "s-2", { now: later(120_000) })).toBeNull();
    expect(registry.session("s-2", { now: later(120_000) })).toBeNull();
    expect(rows(registry, "sessions").map((row) => row.token_hash)).toEqual(["s-1"]);
  });

  it("opens no session for a link past its time, or one it never issued", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });

    expect(registry.redeemSignIn("h-ana", "s-late", { now: later(SIGN_IN_TTL_MS + 1000) })).toBeNull();
    expect(registry.redeemSignIn("h-never", "s-never", { now: AT })).toBeNull();
    expect(rows(registry, "sessions")).toEqual([]);
  });

  it("keeps the operator's invitation link for three days and a reader's own ask for fifteen minutes", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-invited", { now: AT, invitation: true });
    registry.issueSignIn("bea@example.com", "h-asked", { now: AT });

    expect(INVITE_TTL_MS).toBe(3 * 24 * 60 * 60 * 1000);
    expect(registry.redeemSignIn("h-asked", "s-asked", { now: later(SIGN_IN_TTL_MS + 1000) })).toBeNull();
    expect(registry.redeemSignIn("h-invited", "s-late", { now: later(INVITE_TTL_MS + 1000) })).toBeNull();
    expect(registry.redeemSignIn("h-invited", "s-in", { now: later(INVITE_TTL_MS - 1000) })).toMatchObject({ tenant: expect.any(String) });
  });

  it("refuses a session past its time", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT });

    expect(registry.session("s-ana", { now: later(SESSION_TTL_MS - 1000) })).not.toBeNull();
    expect(registry.session("s-ana", { now: later(SESSION_TTL_MS + 1000) })).toBeNull();
  });

  it("ends a session at once when it signs out, or when its address is taken off the list", () => {
    const registry = signInRegistry();
    for (const [email, code, session] of [
      ["ana@example.com", "h-ana", "s-ana"],
      ["bea@example.com", "h-bea", "s-bea"],
    ]) {
      registry.issueSignIn(email, code, { now: AT });
      registry.redeemSignIn(code, session, { now: AT });
    }
    registry.issueSignIn("ana@example.com", "h-ana-2", { now: later(SIGN_IN_GAP_MS + 1000) });

    registry.endSession("s-bea");
    expect(registry.session("s-bea", { now: AT })).toBeNull();

    expect(registry.revoke("bravo", "ana@example.com")).toMatchObject({ status: 404 });
    expect(registry.revoke("alpha", "ana@example.com")).toEqual({
      revoked: { email: "ana@example.com", tenant_id: "alpha", sessions: 1, mcp_tokens: 0 },
    });
    expect(registry.session("s-ana", { now: AT })).toBeNull();
    // Its unspent link went with it, and it is no longer on any list.
    expect(registry.redeemSignIn("h-ana-2", "s-ana-2", { now: later(SIGN_IN_GAP_MS + 2000) })).toBeNull();
    expect(registry.issueSignIn("ana@example.com", "h-ana-3", { now: later(SIGN_IN_TTL_MS) })).toEqual({ refused: "not invited" });
    expect(rows(registry, "members").map((row) => row.email)).toEqual(["bea@example.com"]);
  });

  it("opens no session for a link whose address left the list after it was mailed", () => {
    const registry = signInRegistry();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.ctx.storage.sql.exec("DELETE FROM members WHERE email = ?", "ana@example.com");

    expect(registry.redeemSignIn("h-ana", "s-ana", { now: AT })).toBeNull();
    expect(rows(registry, "sessions")).toEqual([]);
  });
});

// An outside account a reader signs in with, bound to an address by a mailed link (ADR-0103).
describe("the registry's outside accounts", () => {
  const GOOGLE = { provider: "google", subject: "sub-ana" };
  const rows = (registry, table) => registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
  const unspent = (registry, code) => registry.ctx.storage.sql.exec("SELECT used_at FROM invites WHERE code = ?", code).one().used_at === null;

  // alpha with ana on its list, bravo with bea, and cy invited with no tenant.
  function accounts() {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.register("bravo", { now: AT });
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.invite("bravo", "bea@example.com", { now: AT });
    registry.inviteAddress("cy@example.com", { now: AT });
    return registry;
  }

  it("binds the account to the link's address as the link opens a session, and signs it in from then on", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });

    expect(registry.redeemSignIn("h-ana", "s-1", { now: AT, identity: GOOGLE })).toMatchObject({ tenant: "alpha" });
    expect(rows(registry, "identities")).toEqual([{ provider: "google", subject: "sub-ana", email: "ana@example.com", created_at: STAMP }]);

    const opened = registry.identitySignIn(GOOGLE, "s-2", { now: later(1000) });
    expect(opened).toEqual({ tenant: "alpha", expires_at: new Date(AT.getTime() + 1000 + SESSION_TTL_MS).toISOString().slice(0, 19) + "+00:00" });
    expect(registry.session("s-2", { now: later(1000) })).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
  });

  it("makes the tenant of an address invited with no tenant, and binds the account to it", () => {
    const registry = accounts();
    registry.issueSignIn("cy@example.com", "h-cy", { now: AT, invitation: true });
    const cy = { provider: "google", subject: "sub-cy" };

    expect(registry.redeemSignIn("h-cy", "s-cy", { now: AT, newId: () => "k7q2mxw4ab3c", identity: cy })).toMatchObject({ tenant: "k7q2mxw4ab3c", created: true });
    expect(registry.identitySignIn(cy, "s-cy-2", { now: AT })).toMatchObject({ tenant: "k7q2mxw4ab3c" });
    expect(registry.identitySignIn(cy, "s-cy-3", { now: AT })).not.toHaveProperty("created");
  });

  it("binds the same account to the same address again as a no-op, and says only the first one linked", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-1", { now: AT });
    expect(registry.redeemSignIn("h-1", "s-1", { now: AT, identity: GOOGLE })).toMatchObject({ tenant: "alpha", linked: true, email: "ana@example.com" });
    registry.issueSignIn("ana@example.com", "h-2", { now: later(SIGN_IN_GAP_MS + 1000) });

    const again = registry.redeemSignIn("h-2", "s-2", { now: later(SIGN_IN_GAP_MS + 2000), identity: GOOGLE });
    expect(again).toMatchObject({ tenant: "alpha" });
    expect(again).not.toHaveProperty("linked");
    expect(again).not.toHaveProperty("email");
    expect(rows(registry, "identities")).toEqual([{ provider: "google", subject: "sub-ana", email: "ana@example.com", created_at: STAMP }]);
  });

  it("refuses an account bound to another address, and leaves the link unspent for a plain sign-in", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT, identity: GOOGLE });
    registry.issueSignIn("bea@example.com", "h-bea", { now: AT });

    expect(registry.redeemSignIn("h-bea", "s-bea", { now: AT, identity: GOOGLE })).toBeNull();
    expect(unspent(registry, "h-bea")).toBe(true);
    expect(registry.session("s-bea", { now: AT })).toBeNull();
    expect(registry.redeemSignIn("h-bea", "s-bea", { now: AT })).toMatchObject({ tenant: "bravo" });
    expect(rows(registry, "identities").map((row) => row.email)).toEqual(["ana@example.com"]);
  });

  it("names a live link's address, and whose an account is, spending and binding nothing", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT, identity: GOOGLE });
    registry.issueSignIn("bea@example.com", "h-bea", { now: AT });
    registry.issueSignIn("ana@example.com", "h-ana-2", { now: later(SIGN_IN_GAP_MS + 1000) });

    expect(registry.signInLink("h-bea", { now: AT })).toEqual({ email: "bea@example.com" });
    expect(registry.signInLink("h-bea", { now: AT, identity: GOOGLE })).toEqual({ email: "bea@example.com", identity: "other" });
    expect(registry.signInLink("h-ana-2", { now: later(SIGN_IN_GAP_MS + 1000), identity: GOOGLE })).toEqual({ email: "ana@example.com", identity: "same" });
    expect(registry.signInLink("h-bea", { now: AT, identity: { provider: "google", subject: "sub-new" } })).toEqual({ email: "bea@example.com", identity: "none" });
    expect(unspent(registry, "h-bea")).toBe(true);
    expect(rows(registry, "identities")).toHaveLength(1);
    // A spent, expired or unknown link names nothing.
    expect(registry.signInLink("h-ana", { now: AT })).toBeNull();
    expect(registry.signInLink("h-bea", { now: later(SIGN_IN_TTL_MS + 1000) })).toBeNull();
    expect(registry.signInLink("h-never", { now: AT })).toBeNull();
  });

  it("opens nothing and makes no tenant for an account no link bound", () => {
    const registry = accounts();

    expect(registry.identitySignIn({ provider: "google", subject: "sub-stranger" }, "s-x", { now: AT })).toBeNull();
    expect(registry.identitySignIn({ provider: "other", subject: "sub-ana" }, "s-x", { now: AT })).toBeNull();
    expect(rows(registry, "sessions")).toEqual([]);
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha", "bravo"]);
  });

  it("binds nothing for a link that opens no session", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });

    expect(registry.redeemSignIn("h-ana", "s-late", { now: later(SIGN_IN_TTL_MS + 1000), identity: GOOGLE })).toBeNull();
    expect(registry.redeemSignIn("h-never", "s-never", { now: AT, identity: GOOGLE })).toBeNull();
    expect(rows(registry, "identities")).toEqual([]);
  });

  it("deletes the account with the member: a revoke, and a tenant's deletion", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT, identity: GOOGLE });
    registry.issueSignIn("bea@example.com", "h-bea", { now: AT });
    registry.redeemSignIn("h-bea", "s-bea", { now: AT, identity: { provider: "google", subject: "sub-bea" } });

    registry.revoke("alpha", "ana@example.com");
    expect(rows(registry, "identities").map((row) => row.email)).toEqual(["bea@example.com"]);
    // Invited again, the address is signed in by no account its earlier reader bound.
    registry.invite("alpha", "ana@example.com", { now: AT });
    expect(registry.identitySignIn(GOOGLE, "s-again", { now: AT })).toBeNull();

    expect(registry.deletion("bravo").rows).toMatchObject({ identities: 1 });
    expect(registry.deleteTenant("bravo", { now: AT }).deleted).toMatchObject({ identities: 1 });
    expect(rows(registry, "identities")).toEqual([]);
    expect(registry.identitySignIn({ provider: "google", subject: "sub-bea" }, "s-bea-2", { now: AT })).toBeNull();
  });

  it("opens no session for an account whose address left the list", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT, identity: GOOGLE });
    registry.ctx.storage.sql.exec("DELETE FROM members WHERE email = ?", "ana@example.com");

    expect(registry.identitySignIn(GOOGLE, "s-2", { now: AT })).toBeNull();
    expect(registry.session("s-2", { now: AT })).toBeNull();
  });

  // The settings page's row (ADR-0103): the live session is the proof of the address.
  it("links an account to a live session's address, says whether one is linked, and unlinks every one", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT });
    registry.issueSignIn("bea@example.com", "h-bea", { now: AT });
    registry.redeemSignIn("h-bea", "s-bea", { now: AT });

    expect(registry.identityLinked("s-ana", "google", { now: AT })).toEqual({ linked: false });
    const added = { linked: true, email: "ana@example.com", tenant: "alpha" };
    expect(registry.linkIdentity("s-ana", GOOGLE, { now: AT })).toEqual(added);
    expect(registry.linkIdentity("s-ana", GOOGLE, { now: AT })).toEqual({ linked: false });
    expect(registry.linkIdentity("s-ana", { provider: "google", subject: "sub-ana-2" }, { now: AT })).toEqual(added);
    expect(registry.linkIdentity("s-bea", GOOGLE, { now: AT })).toEqual({ refused: "bound_elsewhere" });
    expect(registry.linkIdentity("s-bea", { provider: "google", subject: "sub-bea" }, { now: AT })).toEqual({ linked: true, email: "bea@example.com", tenant: "bravo" });
    expect(registry.identityLinked("s-ana", "google", { now: AT })).toEqual({ linked: true });
    expect(registry.identitySignIn(GOOGLE, "s-ana-2", { now: AT })).toMatchObject({ tenant: "alpha" });

    expect(registry.unlinkIdentities("s-ana", "google", { now: AT })).toEqual({ unlinked: 2 });
    expect(rows(registry, "identities").map((row) => row.subject)).toEqual(["sub-bea"]);
    expect(registry.identityLinked("s-ana", "google", { now: AT })).toEqual({ linked: false });
    expect(registry.identitySignIn(GOOGLE, "s-ana-3", { now: AT })).toBeNull();
    // Unlinking ends no session.
    expect(registry.session("s-ana", { now: AT })).toMatchObject({ email: "ana@example.com" });
  });

  it("links, reads and unlinks nothing for a session that is not live", () => {
    const registry = accounts();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT });
    registry.redeemSignIn("h-ana", "s-ana", { now: AT });
    registry.linkIdentity("s-ana", GOOGLE, { now: AT });
    const past = later(SESSION_TTL_MS + 1000);

    for (const session of ["s-none", "s-ana"]) {
      const now = session === "s-ana" ? past : AT;
      expect(registry.identityLinked(session, "google", { now }), session).toBeNull();
      expect(registry.linkIdentity(session, { provider: "google", subject: "sub-other" }, { now }), session).toBeNull();
      expect(registry.unlinkIdentities(session, "google", { now }), session).toBeNull();
    }
    expect(rows(registry, "identities").map((row) => row.subject)).toEqual(["sub-ana"]);
  });
});

// The registry's schema as main (62eefb3d) created it, before the hosted beta's cards: a deployed
// registry may hold exactly these tables and rows when the combined Worker first starts it.
// The operator's invitation of an address that has no tenant yet, and the first sign-in that makes
// one (ADR-0064).
describe("an address invited with no tenant", () => {
  const rows = (registry, table) => registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
  // Ids handed out in turn, in place of random ones.
  const ids = (...list) => () => list.shift();

  function invited(email = "ana@example.com") {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.invite("alpha", "al@example.com", { now: AT });
    expect(registry.inviteAddress(email, { now: AT })).toEqual({ member: { email: normalized(email), tenant_id: null, created_at: STAMP } });
    return registry;
  }
  const normalized = (email) => email.trim().toLowerCase();

  it("puts the address on the list with no tenant, and registers none", () => {
    const registry = invited("  Ana@Example.COM ");

    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha"]);
    expect(registry.pendingInvites()).toEqual([{ email: "ana@example.com", created_at: STAMP }]);
    expect(registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true })).toEqual({
      tenant: null,
      expires_at: "2026-11-21T06:00:00+00:00",
    });
    expect(rows(registry, "invites").find((row) => row.code === "h-ana")).toMatchObject({ email: "ana@example.com", tenant_id: null });
    expect(registry.inviteAddress("not an address")).toMatchObject({ status: 400 });
  });

  it("registers one active tenant at the first sign-in, binds the address to it and opens its session", () => {
    const registry = invited();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    const opened = registry.redeemSignIn("h-ana", "s-ana", { now: later(1000), newId: ids("k7q2mxw4ab3c") });

    expect(opened).toEqual({ tenant: "k7q2mxw4ab3c", expires_at: "2026-12-02T06:00:01+00:00", created: true });
    expect(registry.tenant("k7q2mxw4ab3c")).toMatchObject({ status: "active", digest_times: null, timezone: null });
    expect(registry.members("k7q2mxw4ab3c", { now: later(1000) })).toEqual([{ email: "ana@example.com", created_at: "2026-11-18T06:00:01+00:00", sessions: 1 }]);
    expect(registry.session("s-ana", { now: later(1000) })).toMatchObject({ tenant_id: "k7q2mxw4ab3c", email: "ana@example.com" });
    expect(registry.pendingInvites()).toEqual([]);
    expect(rows(registry, "invites").map((row) => row.tenant_id)).toEqual(["k7q2mxw4ab3c"]);
  });

  it("opens the tenant the first link made from every later link of the address, and makes no other", () => {
    const registry = invited();
    registry.issueSignIn("ana@example.com", "h-1", { now: AT, invitation: true });
    registry.issueSignIn("ana@example.com", "h-2", { now: AT, invitation: true });

    const first = registry.redeemSignIn("h-1", "s-1", { now: later(1000), newId: ids("k7q2mxw4ab3c") });
    const second = registry.redeemSignIn("h-2", "s-2", { now: later(2000), newId: ids("zzzzzzzzzzzz") });
    registry.issueSignIn("ana@example.com", "h-3", { now: later(SIGN_IN_GAP_MS + 3000) });
    const third = registry.redeemSignIn("h-3", "s-3", { now: later(SIGN_IN_GAP_MS + 4000), newId: ids("yyyyyyyyyyyy") });

    expect([first.tenant, second.tenant, third.tenant]).toEqual(["k7q2mxw4ab3c", "k7q2mxw4ab3c", "k7q2mxw4ab3c"]);
    expect([first.created, second.created, third.created]).toEqual([true, undefined, undefined]);
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha", "k7q2mxw4ab3c"]);
  });

  it("takes no id a tenant ever held, a deleted one's included, and none that is reserved", () => {
    const registry = invited();
    registry.register("aaaaaaaaaaaa", { now: AT });
    registry.register("bbbbbbbbbbbb", { now: AT });
    registry.deleteTenant("bbbbbbbbbbbb", { now: AT });
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    const opened = registry.redeemSignIn("h-ana", "s-ana", { now: AT, newId: ids("aaaaaaaaaaaa", "bbbbbbbbbbbb", "settings", "cccccccccccc") });

    expect(opened.tenant).toBe("cccccccccccc");
  });

  it("mints an id from random bytes alone, the same for any address, never the reader's name or address", () => {
    const bytes = Uint8Array.from({ length: TENANT_ID_LENGTH }, (_, i) => i * 37);
    const fixed = (into) => into.set(bytes.subarray(0, into.length)) ?? into;
    const expected = newTenantId(fixed);

    for (const email of ["ana.lopez@example.com", "bea@cyris.example"]) {
      const registry = invited(email);
      registry.issueSignIn(email, `h-${email}`, { now: AT, invitation: true });
      vi.spyOn(crypto, "getRandomValues").mockImplementation(fixed);
      const { tenant } = registry.redeemSignIn(`h-${email}`, `s-${email}`, { now: AT });
      vi.restoreAllMocks();
      expect(tenant).toBe(expected);
      for (const part of email.split(/[@.]/)) expect(tenant).not.toContain(part);
    }
  });

  it("mints 12 lowercase base32 characters, an id a tenant may take, different each time", () => {
    const minted = Array.from({ length: 500 }, () => newTenantId());

    expect(TENANT_ID_LENGTH).toBe(12);
    for (const id of minted) {
      expect(id).toMatch(/^[a-z2-7]{12}$/);
      expect(id).toMatch(TENANT);
      expect(refuseTenantId(id)).toBeNull();
    }
    expect(new Set(minted).size).toBe(minted.length);
  });

  it("answers an address that already reads a tenant as that tenant's member, and keeps an invited one's row", () => {
    const registry = invited();

    expect(registry.inviteAddress("al@example.com", { now: later(1000) })).toEqual({
      member: { email: "al@example.com", tenant_id: "alpha", created_at: STAMP },
    });
    expect(registry.inviteAddress("ana@example.com", { now: later(1000) })).toEqual({
      member: { email: "ana@example.com", tenant_id: null, created_at: STAMP },
    });
    expect(registry.invite("alpha", "ana@example.com")).toMatchObject({ status: 409 });
  });

  it("lets a reader the operator invited ask for a link at /login, under the gap and the caps on its own address", () => {
    const registry = invited();

    expect(registry.issueSignIn("ana@example.com", "h-1", { now: AT })).toMatchObject({ tenant: null });
    expect(registry.issueSignIn("ana@example.com", "h-2", { now: later(1000) }).refused).toMatch(/less than a minute/);
    for (let i = 1; i < SIGN_IN_ADDRESS_CAP; i++) {
      expect(registry.issueSignIn("ana@example.com", `h-a${i}`, { now: later(i * (SIGN_IN_GAP_MS + 1000)) }).tenant).toBeNull();
    }
    expect(registry.issueSignIn("ana@example.com", "h-over", { now: later(SIGN_IN_ADDRESS_CAP * (SIGN_IN_GAP_MS + 1000)) })).toMatchObject({ capped: "address" });
    // Another invited address is held by none of ana's asks.
    registry.inviteAddress("cy@example.com", { now: AT });
    expect(registry.issueSignIn("cy@example.com", "h-cy", { now: later(1000) })).toMatchObject({ tenant: null });
  });

  it("leaves no address invited alone once the operator invites it to a tenant, and its links open that tenant", () => {
    const registry = invited();
    registry.register("charlie", { now: AT });
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    expect(registry.invite("charlie", "ana@example.com", { now: later(1000) }).member).toMatchObject({ tenant_id: "charlie" });

    expect(registry.pendingInvites()).toEqual([]);
    expect(rows(registry, "pending_members")).toEqual([]);
    expect(registry.revokeInvite("ana@example.com")).toMatchObject({ status: 409 });
    expect(registry.redeemSignIn("h-ana", "s-ana", { now: later(2000), newId: ids("zzzzzzzzzzzz") })).toMatchObject({ tenant: "charlie" });
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha", "charlie"]);
  });

  it("clears an invited address's row once a link finds it already reads a tenant", () => {
    const registry = invited();
    registry.register("charlie", { now: AT });
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });
    // A member row the address gained some other way, its row of an address invited alone left behind.
    registry.ctx.storage.sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES ('ana@example.com', 'charlie', ?)", STAMP);

    expect(registry.redeemSignIn("h-ana", "s-ana", { now: later(1000), newId: ids("zzzzzzzzzzzz") })).toMatchObject({ tenant: "charlie" });

    expect(registry.pendingInvites()).toEqual([]);
    expect(rows(registry, "invites").map((row) => row.tenant_id)).toEqual(["charlie"]);
  });

  it("takes an invited address off the list with its links, so none of them opens anything", () => {
    const registry = invited();
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    expect(registry.revokeInvite("ana@example.com")).toEqual({ revoked: { email: "ana@example.com", links: 1 } });
    expect(registry.redeemSignIn("h-ana", "s-ana", { now: AT })).toBeNull();
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha"]);
    expect(registry.issueSignIn("ana@example.com", "h-again", { now: AT })).toEqual({ refused: "not invited" });
    expect(registry.revokeInvite("ana@example.com")).toMatchObject({ status: 404 });
    expect(registry.revokeInvite("al@example.com")).toEqual({ refused: "al@example.com reads alpha; revoke it from that tenant", status: 409 });
  });
});

const MAIN_REGISTRY_SCHEMA = `
CREATE TABLE IF NOT EXISTS tenants (id TEXT PRIMARY KEY, status TEXT NOT NULL, digest_times TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invites (code TEXT PRIMARY KEY, email TEXT NOT NULL, tenant_id TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, email TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sessions_tenant ON sessions(tenant_id);
CREATE TABLE IF NOT EXISTS inbound_addresses (address TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_inbound_addresses_tenant ON inbound_addresses(tenant_id);
CREATE TABLE IF NOT EXISTS spend_rollup (tenant_id TEXT NOT NULL, month TEXT NOT NULL, cost_usd REAL NOT NULL DEFAULT 0, runs INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, PRIMARY KEY (tenant_id, month));
`;

// Sign-up up to the operator's cap (ADR-0111).
describe("the registry's sign-up", () => {
  const rows = (registry, table) => registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
  const ids = (...list) => () => list.shift();

  function registryWith(...tenants) {
    const registry = registryObject();
    for (const tenant of tenants) registry.register(tenant, { now: AT });
    return registry;
  }

  it("is closed with no cap set, and counts every tenant that is not deleted, however it was made", () => {
    const registry = registryWith("alpha", "bravo", "charlie");
    registry.register("bravo", { status: "paused", now: AT });

    expect(registry.signUp()).toEqual({ cap: 0, tenants: 3, open: false, full: false });
    registry.deleteTenant("charlie", { now: AT });
    expect(registry.signUp()).toEqual({ cap: 0, tenants: 2, open: false, full: false });
    expect(registry.setSignUpCap("2", { now: AT })).toEqual({ cap: 2, tenants: 2, open: true, full: true });
    expect(registry.setSignUpCap(3, { now: AT })).toEqual({ cap: 3, tenants: 2, open: true, full: false });
    expect(rows(registry, "sign_up")).toEqual([{ id: 1, cap: 3, updated_at: STAMP }]);
    expect(registry.setSignUpCap("0", { now: later(1000) })).toEqual({ cap: 0, tenants: 2, open: false, full: false });
    expect(rows(registry, "sign_up")).toEqual([{ id: 1, cap: 0, updated_at: "2026-11-18T06:00:01+00:00" }]);
  });

  it("refuses a cap that is not a whole number, writing nothing", () => {
    const registry = registryWith("alpha");
    for (const raw of [undefined, null, "", "-1", "1.5", "abc", "1e3", " ", "1234567890"]) {
      expect(registry.setSignUpCap(raw).refused, String(raw)).toMatch(/whole number/);
    }
    expect(rows(registry, "sign_up")).toEqual([]);
  });

  it("issues an address on no list no link while sign-up is closed or full, and a self sign-up's link below the cap", () => {
    const registry = registryWith("alpha");

    expect(registry.issueSignIn("new@example.com", "h-closed", { now: AT })).toEqual({ refused: "not invited" });
    registry.setSignUpCap(1);
    expect(registry.issueSignIn("new@example.com", "h-full", { now: AT })).toEqual({ refused: "not invited" });
    expect(rows(registry, "invites")).toEqual([]);
    expect(rows(registry, "sign_in_asks")).toEqual([]);

    registry.setSignUpCap(2);
    expect(registry.issueSignIn("New@Example.com", "h-new", { now: AT })).toEqual({
      tenant: null,
      expires_at: "2026-11-18T06:15:00+00:00",
      self_sign_up: true,
    });
    expect(rows(registry, "invites")).toMatchObject([{ code: "h-new", email: "new@example.com", tenant_id: null, self_sign_up: 1 }]);
    expect(rows(registry, "pending_members")).toEqual([]);
    expect(registry.pendingInvites()).toEqual([]);
    expect(registry.issueSignIn("not an address", "h-bad", { now: later(SIGN_IN_GAP_MS + 1000) })).toEqual({ refused: "not invited" });
  });

  it("makes the tenant at a self sign-up's first sign-in, and opens that one tenant from every link of the address after", () => {
    const registry = registryWith("alpha");
    registry.setSignUpCap(3);
    registry.issueSignIn("new@example.com", "h-1", { now: AT });
    registry.issueSignIn("new@example.com", "h-2", { now: later(SIGN_IN_GAP_MS + 1000) });

    expect(registry.redeemSignIn("h-1", "s-1", { now: later(SIGN_IN_GAP_MS + 2000), newId: ids("newtenant234") })).toMatchObject({
      tenant: "newtenant234",
      created: true,
    });
    expect(registry.redeemSignIn("h-2", "s-2", { now: later(SIGN_IN_GAP_MS + 3000), newId: ids("othertenant2") })).toEqual({
      tenant: "newtenant234",
      expires_at: expect.any(String),
    });
    expect(registry.members("newtenant234", { now: AT }).map((row) => row.email)).toEqual(["new@example.com"]);
    expect(registry.inboundAddress("newtenant234")).not.toBeNull();
    expect(registry.signUp()).toMatchObject({ tenants: 2, full: false });
  });

  it("spends a self sign-up's link and makes nothing when sign-up filled or closed before it was opened", () => {
    const registry = registryWith("alpha");
    registry.setSignUpCap(2);
    registry.issueSignIn("new@example.com", "h-new", { now: AT });
    registry.register("bravo", { now: AT });

    expect(registry.redeemSignIn("h-new", "s-new", { now: later(1000), newId: ids("newtenant234") })).toEqual({ full: true });
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha", "bravo"]);
    expect(rows(registry, "members")).toEqual([]);
    expect(rows(registry, "sessions")).toEqual([]);
    expect(rows(registry, "invites")[0].used_at).not.toBeNull();
    registry.setSignUpCap(10);
    expect(registry.redeemSignIn("h-new", "s-new", { now: later(2000), newId: ids("newtenant234") })).toBeNull();

    registry.issueSignIn("late@example.com", "h-late", { now: later(3000) });
    registry.setSignUpCap(0);
    expect(registry.redeemSignIn("h-late", "s-late", { now: later(4000), newId: ids("latetenant23") })).toEqual({ full: true });
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha", "bravo"]);
  });

  it("lets the operator's invitation of a self sign-up's address since make its tenant at its first sign-in, whatever the cap", () => {
    const registry = registryWith("alpha");
    registry.setSignUpCap(2);
    registry.issueSignIn("new@example.com", "h-new", { now: AT });
    registry.setSignUpCap(0);
    registry.inviteAddress("new@example.com", { now: AT });

    expect(registry.redeemSignIn("h-new", "s-new", { now: later(1000), newId: ids("newtenant234") })).toMatchObject({ tenant: "newtenant234", created: true });
    expect(registry.pendingInvites()).toEqual([]);
  });

  it("denies a self sign-up to an address the operator revoked from a tenant or whose invitation it withdrew", () => {
    const registry = registryWith("alpha");
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.inviteAddress("dee@example.com", { now: AT });
    registry.revoke("alpha", "Ana@Example.com", { now: later(1000) });
    registry.revokeInvite("dee@example.com", { now: later(2000) });
    registry.setSignUpCap(10);

    for (const email of ["ana@example.com", "dee@example.com"]) {
      expect(registry.issueSignIn(email, `h-${email}`, { now: later(3000) }), email).toEqual({ refused: "not invited" });
    }
    expect(rows(registry, "invites")).toEqual([]);
    expect(rows(registry, "sign_in_asks")).toEqual([]);
    expect(registry.deniedSignUps()).toEqual([
      { email: "ana@example.com", created_at: "2026-11-18T06:00:01+00:00" },
      { email: "dee@example.com", created_at: "2026-11-18T06:00:02+00:00" },
    ]);
    // A revoke that takes nothing off denies nothing.
    expect(registry.revoke("alpha", "nobody@example.com").status).toBe(404);
    expect(registry.revokeInvite("nobody@example.com").status).toBe(404);
    expect(registry.deniedSignUps()).toHaveLength(2);
  });

  it("lifts a denial when the operator invites the address again, by either invite, or removes it", () => {
    const registry = registryWith("alpha", "bravo");
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.revoke("alpha", "ana@example.com", { now: AT });
    registry.inviteAddress("dee@example.com", { now: AT });
    registry.revokeInvite("dee@example.com", { now: AT });
    registry.inviteAddress("cy@example.com", { now: AT });
    registry.revokeInvite("cy@example.com", { now: AT });
    registry.setSignUpCap(10);

    expect(registry.invite("bravo", "ana@example.com", { now: later(1000) }).member).toMatchObject({ tenant_id: "bravo" });
    expect(registry.inviteAddress("dee@example.com", { now: later(1000) }).member).toMatchObject({ tenant_id: null });
    expect(registry.deniedSignUps().map((row) => row.email)).toEqual(["cy@example.com"]);
    expect(registry.allowSignUp("not an address")).toMatchObject({ status: 400 });
    expect(registry.allowSignUp("nobody@example.com")).toMatchObject({ status: 404 });
    expect(registry.allowSignUp(" CY@example.com ")).toEqual({ allowed: "cy@example.com" });
    expect(registry.deniedSignUps()).toEqual([]);
    expect(registry.issueSignIn("cy@example.com", "h-cy", { now: later(2000) })).toMatchObject({ tenant: null, self_sign_up: true });
  });

  it("makes no tenant from a denied address's self sign-up link, should one be left", () => {
    const registry = registryWith("alpha");
    registry.setSignUpCap(10);
    registry.issueSignIn("new@example.com", "h-new", { now: AT });
    // A denial written beside a link the revoke would have deleted: the link opens nothing.
    registry.ctx.storage.sql.exec("INSERT INTO sign_up_denied (email, created_at) VALUES (?, ?)", "new@example.com", STAMP);

    expect(registry.redeemSignIn("h-new", "s-new", { now: later(1000), newId: ids("newtenant234") })).toBeNull();
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha"]);
  });

  it("denies nothing when a reader deletes their own account, or the operator deletes a tenant", () => {
    const registry = registryWith("alpha", "bravo");
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.invite("bravo", "bea@example.com", { now: AT });
    registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-delete", { now: AT });
    const started = registry.redeemAccountLink("h-delete", "delete", { now: AT });
    const access = { identity: "system:hourly-tick", tenant: "alpha", method: "TICK", path: "/hosted/tenants/alpha/delete" };
    const due = new Date(Date.parse(started.row.deletion_due_at));

    expect(registry.deleteDueTenant("alpha", access, { now: due }).tenant).toMatchObject({ status: "deleted" });
    expect(registry.deleteTenant("bravo", { now: due }).tenant).toMatchObject({ status: "deleted" });
    expect(registry.deniedSignUps()).toEqual([]);
    registry.setSignUpCap(10);
    expect(registry.issueSignIn("ana@example.com", "h-ana", { now: later(1000) })).toMatchObject({ self_sign_up: true });
  });

  it("holds none of the operator's invitations to the cap", () => {
    const registry = registryWith("alpha");
    registry.setSignUpCap(1);
    registry.inviteAddress("dee@example.com", { now: AT });

    expect(registry.issueSignIn("dee@example.com", "h-dee", { now: AT, invitation: true })).toMatchObject({ tenant: null });
    expect(rows(registry, "invites")[0].self_sign_up).toBe(0);
    expect(registry.redeemSignIn("h-dee", "s-dee", { now: later(1000), newId: ids("deetenant234") })).toMatchObject({ created: true });
    expect(registry.signUp()).toEqual({ cap: 1, tenants: 2, open: true, full: true });
  });
});

describe("the registry's schema on a registry an earlier version created", () => {
  // The object's own `_cf_*` tables and SQLite's are not the registry's.
  const tables = (sql) =>
    sql
      .exec("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
      .toArray()
      .map((row) => row.name)
      .filter((name) => !name.startsWith("_cf_") && !name.startsWith("sqlite_"));
  const columns = (sql, table) => sql.exec(`PRAGMA table_info(${table})`).toArray().map((row) => row.name);
  const indexes = (sql) => sql.exec("SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL ORDER BY name").toArray().map((row) => row.name);

  it("gains every card's tables and columns, keeps its rows, and adds nothing on a second start", () => {
    const sql = sqlStorage();
    sql.exec(MAIN_REGISTRY_SCHEMA);
    sql.exec("INSERT INTO tenants VALUES ('alpha', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO tenants VALUES ('bravo', 'paused', NULL, ?, ?)", STAMP, STAMP);

    const registry = new TenantRegistry({ storage: alarmStorage(sql) }, {});
    const made = { tables: tables(sql), tenants: columns(sql, "tenants"), indexes: indexes(sql) };

    const created = [...REGISTRY_SCHEMA.matchAll(/CREATE TABLE IF NOT EXISTS (\w+)/g)].map((m) => m[1]).sort();
    expect(made.tables).toEqual(created);
    expect(made.tenants).toEqual([
      "id",
      "status",
      "digest_times",
      "created_at",
      "updated_at",
      "timezone",
      "daily_run_cap",
      "max_digest_times",
      "monthly_ai_budget_usd",
      "deletion_requested_at",
      "deletion_due_at",
      "status_before_deletion",
      "deletion_reminded_at",
      "erased_at",
    ]);
    expect(registry.tenants().map(({ id, status, daily_run_cap, max_digest_times }) => [id, status, daily_run_cap, max_digest_times])).toEqual([
      ["alpha", "active", DEFAULT_DAILY_RUN_CAP, DEFAULT_MAX_DIGEST_TIMES],
      ["bravo", "paused", DEFAULT_DAILY_RUN_CAP, DEFAULT_MAX_DIGEST_TIMES],
    ]);

    // Each card's writes work on it: the schedule, an invite and its link, a newsletter address.
    expect(registry.setSchedule("alpha", { times: ["07:00", "19:00"], timeZone: "Asia/Taipei", maxDigestTimes: 2 }).refused).toBeUndefined();
    expect(registry.invite("alpha", "ana@example.com", { now: AT }).member).toMatchObject({ tenant_id: "alpha" });
    expect(registry.issueSignIn("ana@example.com", "h-ana", { now: AT })).toMatchObject({ tenant: "alpha" });
    expect(registry.rotateInboundAddress("alpha", { now: AT, address: "a".repeat(26) })).toMatchObject({ revoked: 0 });
    const held = () => ["tenants", "members", "invites", "sign_in_asks", "inbound_addresses"].map(
      (table) => sql.exec(`SELECT count(*) AS n FROM ${table}`).one().n,
    );
    const before = held();

    expect(() => new TenantRegistry({ storage: alarmStorage(sql) }, {})).not.toThrow();
    expect({ tables: tables(sql), tenants: columns(sql, "tenants"), indexes: indexes(sql) }).toEqual(made);
    expect(held()).toEqual(before);
    expect(new TenantRegistry({ storage: alarmStorage(sql) }, {}).tenant("alpha")).toMatchObject({
      digest_times: '["07:00","19:00"]',
      timezone: "Asia/Taipei",
    });
  });
});

describe("the operator's registry", () => {
  it("creates its own tables, none of them a tenant's", () => {
    const created = [...REGISTRY_SCHEMA.matchAll(/CREATE TABLE IF NOT EXISTS (\w+)/g)].map((m) => m[1]);
    const tenants = [...SCHEMA_SQL.matchAll(/CREATE TABLE IF NOT EXISTS (\w+)/g)].map((m) => m[1]);

    expect(created.sort()).toEqual(["account_links", "audit_log", "connection_stamps", "identities", "inbound_addresses", "invites", "issue_mails", "mcp_tokens", "members", "pending_members", "runs", "sessions", "sign_in_asks", "sign_up", "sign_up_denied", "spend_reports", "spend_rollup", "tenants", "test_accounts", "vote_key", "waitlist", "waitlist_attempts"]);
    expect(created.filter((name) => tenants.includes(name))).toEqual([]);
  });

  it("holds no tenant until one is registered", () => {
    const registry = registryObject();

    expect(registry.tenants()).toEqual([]);
    expect(registry.tenant("alpha")).toBeNull();
  });

  it("registers a tenant as active unless told otherwise, and answers its row", () => {
    const registry = registryObject();

    expect(registry.register("alpha", { now: AT })).toEqual({
      tenant: {
        id: "alpha",
        status: "active",
        digest_times: null,
        timezone: null,
        daily_run_cap: DEFAULT_DAILY_RUN_CAP,
        max_digest_times: DEFAULT_MAX_DIGEST_TIMES,
        // Unset: the default is DEFAULT_MONTHLY_AI_BUDGET_USD's alone (ai_budget.js).
        monthly_ai_budget_usd: null,
        // No deletion of the reader's own is pending (ADR-0061).
        deletion_requested_at: null,
        deletion_due_at: null,
        status_before_deletion: null,
        deletion_reminded_at: null,
        // Not deleted, so never erased.
        erased_at: null,
        created_at: STAMP,
        updated_at: STAMP,
      },
    });
    expect(registry.register("bravo", { status: "paused", now: AT }).tenant.status).toBe("paused");
    expect(registry.tenants().map((row) => [row.id, row.status])).toEqual([
      ["alpha", "active"],
      ["bravo", "paused"],
    ]);
    expect(registry.tenants({ status: "active" }).map((row) => row.id)).toEqual(["alpha"]);
  });

  it("sets the status of a tenant registered again, and keeps when it was first registered", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });

    const later = new Date("2026-11-19T06:00:00Z");
    const { tenant } = registry.register("alpha", { status: "paused", now: later });

    expect(tenant).toMatchObject({ status: "paused", created_at: STAMP, updated_at: "2026-11-19T06:00:00+00:00" });
    expect(registry.tenants()).toHaveLength(1);
  });

  it("keeps a paused tenant paused when it is registered again with no status named", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.register("alpha", { status: "paused", now: AT });

    const later = new Date("2026-11-19T06:00:00Z");
    const { tenant } = registry.register("alpha", { now: later });

    expect(tenant).toMatchObject({ status: "paused", created_at: STAMP, updated_at: STAMP });
    expect(registry.register("alpha", { status: "active", now: later }).tenant).toMatchObject({
      status: "active",
      updated_at: "2026-11-19T06:00:00+00:00",
    });
  });

  it("refuses an id outside the tenant pattern, or a status it does not know, and writes nothing", () => {
    const registry = registryObject();

    for (const id of ["Alpha", "../bravo", "", "a".repeat(41), REGISTRY_NAME, 7]) {
      expect(registry.register(id).refused).toMatch(/a tenant id matches/);
    }
    expect(registry.register("alpha", { status: "gone" }).refused).toBe(
      `a tenant's status is one of ${TENANT_STATUSES.join(", ")}, not gone`,
    );
    expect(registry.tenants()).toEqual([]);
  });

  it("refuses a reserved id, and one that starts or ends with a hyphen, so no later path or host label is taken", () => {
    const registry = registryObject();

    for (const id of RESERVED_IDS.reserved) expect(registry.register(id).refused).toBe(`${id} is reserved, so no tenant can take it`);
    for (const id of ["-", "-alpha", "alpha-"]) expect(registry.register(id).refused).toMatch(/starts and ends with a letter or a digit/);
    expect(registry.register("alpha-2").tenant.id).toBe("alpha-2");
    expect(registry.tenants().map((row) => row.id)).toEqual(["alpha-2"]);
  });

  it("is one object under a fixed name no tenant id can take, hinted where the tenants are", () => {
    const REGISTRY = registryNamespace();

    tenantRegistry({ REGISTRY });
    tenantRegistry({ REGISTRY });

    expect(TENANT.test(REGISTRY_NAME)).toBe(false);
    expect(REGISTRY.gets).toEqual([
      { name: REGISTRY_NAME, options: { locationHint: LOCATION_HINT } },
      { name: REGISTRY_NAME, options: { locationHint: LOCATION_HINT } },
    ]);
    expect(REGISTRY.objects.size).toBe(1);
  });
});

// A tenant is given its newsletter address in the turn that inserts its row (ADR-0101).
describe("the registry's newsletter address at a tenant's creation", () => {
  const held = (registry, id) => registry.ctx.storage.sql.exec("SELECT address FROM inbound_addresses WHERE tenant_id = ?", id).toArray();

  it("gives a tenant the operator registers exactly one address, whatever status it is registered with", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.register("bravo", { status: "paused", now: AT });

    for (const id of ["alpha", "bravo"]) {
      expect(held(registry, id), id).toHaveLength(1);
      expect(registry.inboundAddress(id)).toEqual({ address: held(registry, id)[0].address, created_at: STAMP });
      expect(registry.inboundTenant(held(registry, id)[0].address)).toBe(id);
    }
    expect(registry.inboundAddress("alpha").address).toMatch(/^[a-z2-7]{26}$/);
    expect(registry.inboundAddress("alpha").address).not.toBe(registry.inboundAddress("bravo").address);
  });

  it("gives a tenant made at a reader's first sign-in exactly one address, committed with its row", () => {
    const registry = registryObject();
    registry.inviteAddress("ana@example.com", { now: AT });
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    const opened = registry.redeemSignIn("h-ana", "s-ana", { now: AT, newId: () => "k7q2mxw4ab3c" });

    expect(opened).toMatchObject({ tenant: "k7q2mxw4ab3c", created: true });
    expect(held(registry, "k7q2mxw4ab3c")).toHaveLength(1);
    expect(registry.inboundAddress("k7q2mxw4ab3c")).toMatchObject({ created_at: STAMP });

    // A later link opens the same tenant and makes no second address.
    registry.issueSignIn("ana@example.com", "h-again", { now: later(SIGN_IN_GAP_MS) });
    registry.redeemSignIn("h-again", "s-again", { now: later(SIGN_IN_GAP_MS), newId: () => "zzzzzzzzzzzz" });
    expect(registry.ctx.storage.sql.exec("SELECT count(*) AS n FROM inbound_addresses").one().n).toBe(1);
  });

  it("gives a tenant no address when no tenant is made: a first sign-in that is refused leaves none", () => {
    const registry = registryObject();

    expect(registry.redeemSignIn("never-issued", "s-none", { now: AT, newId: () => "k7q2mxw4ab3c" })).toBeNull();
    expect(registry.ctx.storage.sql.exec("SELECT count(*) AS n FROM inbound_addresses").one().n).toBe(0);
  });

  it("keeps an address a tenant being created already holds, and rotates nothing", () => {
    const registry = registryObject();
    registry.ctx.storage.sql.exec("INSERT INTO inbound_addresses (address, tenant_id, created_at) VALUES ('already-held', 'alpha', ?)", STAMP);

    registry.register("alpha", { now: AT });

    expect(held(registry, "alpha")).toEqual([{ address: "already-held" }]);
  });

  it("issues nothing when a registered tenant is registered again, so a revoked address stays revoked", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    expect(registry.revokeInboundAddress("alpha")).toEqual({ revoked: 1 });

    for (const status of [undefined, "paused", "active"]) {
      registry.register("alpha", { status, now: later(1000) });
      expect(registry.inboundAddress("alpha"), String(status)).toBeNull();
    }
    expect(registry.ctx.storage.sql.exec("SELECT count(*) AS n FROM inbound_addresses").one().n).toBe(0);
  });

  it("keeps the address of a tenant registered again, whatever status it is given", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    const first = registry.inboundAddress("alpha");

    registry.register("alpha", { now: later(1000) });
    registry.register("alpha", { status: "paused", now: later(2000) });

    expect(registry.inboundAddress("alpha")).toEqual(first);
  });

  it("refuses a deleted tenant's id and gives it no address, however it is registered again", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.deleteTenant("alpha", { now: AT });
    expect(registry.inboundAddress("alpha")).toBeNull();

    for (const status of [undefined, "active", "paused"]) {
      expect(registry.register("alpha", { status, now: later(1000) }).refused, String(status)).toMatch(/was deleted/);
    }
    expect(registry.inboundAddress("alpha")).toBeNull();
    expect(registry.rotateInboundAddress("alpha")).toEqual({ refused: "alpha was deleted" });
  });

  it("still rotates: the address it held is revoked and a new one issued, and a revocation issues none", () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    const first = registry.inboundAddress("alpha").address;

    const rotated = registry.rotateInboundAddress("alpha", { now: later(1000), address: "b".repeat(26) });

    expect(rotated).toEqual({ address: "b".repeat(26), created_at: "2026-11-18T06:00:01+00:00", revoked: 1 });
    expect(held(registry, "alpha")).toEqual([{ address: "b".repeat(26) }]);
    expect(registry.inboundTenant(first)).toBeNull();
    expect(registry.revokeInboundAddress("alpha")).toEqual({ revoked: 1 });
    expect(registry.inboundAddress("alpha")).toBeNull();
    // A rotation after a revocation issues one again, revoking none.
    expect(registry.rotateInboundAddress("alpha", { now: later(2000) })).toMatchObject({ revoked: 0 });
    expect(held(registry, "alpha")).toHaveLength(1);
  });
});

// A reader's own account links and deletion (ADR-0061): a link is bound to its purpose, its
// tenant and its address, and a confirmed deletion holds the tenant pending until a cancel gives
// back the status it had.
describe("the registry's account links and pending deletions", () => {
  function accountRegistry() {
    const registry = registryObject();
    for (const [tenant, email] of [
      ["alpha", "ana@example.com"],
      ["bravo", "bea@example.com"],
    ]) {
      registry.register(tenant, { now: AT });
      registry.invite(tenant, email, { now: AT });
      registry.issueSignIn(email, `code-${tenant}`, { now: AT });
      registry.redeemSignIn(`code-${tenant}`, `session-${tenant}`, { now: AT });
    }
    registry.rotateInboundAddress("alpha", { now: AT, address: "alpha-address" });
    return registry;
  }

  it("issues a link only to a tenant's own member, for one purpose, with the sign-in's gap and daily cap", () => {
    const registry = accountRegistry();

    expect(registry.issueAccountLink("alpha", "bea@example.com", "delete", "h-x", { now: AT })).toMatchObject({ code: "member" });
    expect(registry.issueAccountLink("alpha", "ana@example.com", "sign-in", "h-x", { now: AT })).toMatchObject({ code: "purpose" });
    expect(registry.issueAccountLink("alpha", "Ana@Example.com", "delete", "h-1", { now: AT })).toEqual({
      tenant: "alpha",
      email: "ana@example.com",
      expires_at: later(SIGN_IN_TTL_MS).toISOString().replace(".000Z", "+00:00"),
    });
    expect(registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-2", { now: later(SIGN_IN_GAP_MS - 1000) })).toMatchObject({ code: "gap" });
    expect(registry.issueAccountLink("alpha", "ana@example.com", "export", "h-3", { now: later(1000) }).tenant).toBe("alpha");
    for (let i = 3; i <= SIGN_IN_TENANT_DAILY_CAP; i++) {
      expect(registry.issueAccountLink("alpha", "ana@example.com", "export", `h-${i + 1}`, { now: later(i * SIGN_IN_GAP_MS) }).tenant, String(i)).toBe("alpha");
    }
    expect(registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-cap", { now: later(SIGN_IN_HOUR_MS) })).toMatchObject({ code: "cap" });
    expect(registry.issueAccountLink("bravo", "bea@example.com", "delete", "h-bravo", { now: later(SIGN_IN_HOUR_MS) }).tenant).toBe("bravo");
    expect(registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-day", { now: later(SIGN_IN_DAY_MS + 1000) }).tenant).toBe("alpha");
  });

  it("spends a link once, for its own purpose and tenant, and starts that tenant's grace period", () => {
    const registry = accountRegistry();
    registry.register("alpha", { status: "paused", now: AT });
    registry.issueAccountLink("alpha", "ana@example.com", "export", "h-export", { now: AT });
    registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-delete", { now: AT });

    expect(registry.redeemAccountLink("h-export", "delete", { now: AT })).toBeNull();
    expect(registry.redeemAccountLink("h-export", "export", { now: AT })).toEqual({ tenant: "alpha", email: "ana@example.com" });
    expect(registry.redeemAccountLink("h-export", "export", { now: AT })).toBeNull();
    const started = registry.redeemAccountLink("h-delete", "delete", { now: later(60_000) });

    expect(started.row).toMatchObject({
      id: "alpha",
      status: "pending_deletion",
      status_before_deletion: "paused",
      deletion_requested_at: "2026-11-18T06:01:00+00:00",
      deletion_due_at: later(60_000 + LEGAL.deletion_grace_days * 24 * 60 * 60 * 1000).toISOString().replace(".000Z", "+00:00"),
    });
    expect(registry.tenant("bravo").status).toBe("active");
    expect(registry.redeemAccountLink("h-delete", "delete", { now: later(60_000) })).toBeNull();
  });

  it("holds a pending tenant out of every mail, link and status change but its reader's cancel", () => {
    const registry = accountRegistry();
    registry.issueAccountLink("alpha", "ana@example.com", "export", "h-export", { now: AT });
    registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-delete", { now: AT });
    registry.redeemAccountLink("h-delete", "delete", { now: AT });

    expect(registry.session("session-alpha", { now: AT })).toMatchObject({ tenant_id: "alpha", status: "pending_deletion" });
    expect(registry.inboundTenant("alpha-address")).toBeNull();
    expect(registry.inboundAddress("alpha")).toMatchObject({ address: "alpha-address" });
    expect(registry.issueAccountLink("alpha", "ana@example.com", "export", "h-again", { now: later(SIGN_IN_GAP_MS) })).toMatchObject({ code: "pending" });
    expect(registry.redeemAccountLink("h-export", "export", { now: AT })).toEqual({ refused: "pending" });
    for (const status of ["active", "paused"]) expect(registry.register("alpha", { status }).refused, status).toMatch(/only their cancel ends it/);
    expect(registry.register("alpha").tenant.status).toBe("pending_deletion");
    expect(registry.tenants({ status: "active" }).map((row) => row.id)).toEqual(["bravo"]);

    expect(registry.cancelDeletion("bravo")).toEqual({ refused: "bravo's deletion is not pending" });
    expect(registry.cancelDeletion("alpha", { now: later(1000) }).tenant).toMatchObject({
      status: "active",
      status_before_deletion: null,
      deletion_requested_at: null,
      deletion_due_at: null,
      deletion_reminded_at: null,
    });
    expect(registry.inboundTenant("alpha-address")).toBe("alpha");
    expect(registry.redeemAccountLink("h-export", "export", { now: later(1000) })).toEqual({ tenant: "alpha", email: "ana@example.com" });
  });

  it("deletes a pending tenant at the tick's word only while it is still pending and due, recording it first", () => {
    const registry = accountRegistry();
    const access = (tenant) => ({ identity: "system:hourly-tick", tenant, method: "TICK", path: `/hosted/tenants/${tenant}/delete` });
    registry.issueAccountLink("alpha", "ana@example.com", "delete", "h-delete", { now: AT });
    registry.redeemAccountLink("h-delete", "delete", { now: AT });
    const due = later(LEGAL.deletion_grace_days * 24 * 60 * 60 * 1000);

    expect(registry.deleteDueTenant("bravo", access("bravo"), { now: due })).toEqual({ refused: "bravo's deletion is not pending" });
    expect(registry.deleteDueTenant("alpha", access("alpha"), { now: new Date(due.getTime() - 1000) }).refused).toMatch(/^alpha's deletion is due /);
    expect(registry.deleteDueTenant("alpha", { ...access("alpha"), identity: "" }, { now: due })).toEqual({
      refused: "the audit log did not record the deletion: an access names its identity",
    });
    expect(registry.tenant("alpha").status).toBe("pending_deletion");
    expect(registry.audit("alpha").accesses).toEqual([]);

    expect(registry.deleteDueTenant("alpha", access("alpha"), { now: due }).tenant).toMatchObject({ status: "deleted", erased_at: null });
    expect(registry.audit("alpha").accesses.map(({ identity, path }) => [identity, path])).toEqual([["system:hourly-tick", "/hosted/tenants/alpha/delete"]]);
    expect(registry.deleteDueTenant("alpha", access("alpha"), { now: due })).toEqual({ refused: "alpha's deletion is not pending" });
    expect(registry.tenantErased("bravo", { now: due }).tenant.erased_at).toBeNull();
    expect(registry.tenantErased("alpha", { now: due }).tenant.erased_at).toBe(due.toISOString().replace(".000Z", "+00:00"));
  });

  it("signs one tenant out everywhere at once, and no other tenant, and leaves its AI tools connected", () => {
    const registry = accountRegistry();
    const stamps = Object.fromEntries(["alpha", "bravo"].map((tenant) => [tenant, registry.connectionStamp(`session-${tenant}`, { now: AT }).stamp]));
    // The same one for every grant until it is deleted.
    expect(registry.connectionStamp("session-alpha", { now: AT })).toEqual({ tenant: "alpha", stamp: stamps.alpha });
    expect(registry.connectionStamp("nobody's", { now: AT })).toBeNull();
    for (const tenant of ["alpha", "bravo"]) registry.issueMcpToken(tenant, (tenant === "alpha" ? "a" : "b").repeat(64), { now: AT });
    registry.issueSignIn("ana@example.com", "code-again", { now: later(SIGN_IN_GAP_MS) });
    registry.redeemSignIn("code-again", "session-again", { now: later(SIGN_IN_GAP_MS) });

    expect(registry.signOutEverywhere("alpha")).toEqual({ ended: 2 });
    expect(registry.connectionStatus("alpha", stamps.alpha)).toBe("active");
    expect(registry.mcpTenant("a".repeat(64))).toMatchObject({ tenant: "alpha" });
    expect(registry.connectionStamp("session-alpha", { now: AT })).toBeNull();
    expect(registry.connectionStatus("bravo", stamps.alpha)).toBeNull();
    expect(registry.connectionStatus("bravo", stamps.bravo)).toBe("active");
    expect(registry.mcpTenant("b".repeat(64))).toMatchObject({ tenant: "bravo" });
    expect(registry.session("session-alpha", { now: AT })).toBeNull();
    expect(registry.session("session-again", { now: AT })).toBeNull();
    expect(registry.session("session-bravo", { now: AT })).toMatchObject({ tenant_id: "bravo", status: "active" });
  });

  it("disconnects one tenant's AI tools at once, its connections and MCP token, and leaves its sessions and every other tenant", () => {
    const registry = accountRegistry();
    const stamps = Object.fromEntries(["alpha", "bravo"].map((tenant) => [tenant, registry.connectionStamp(`session-${tenant}`, { now: AT }).stamp]));
    for (const tenant of ["alpha", "bravo"]) registry.issueMcpToken(tenant, (tenant === "alpha" ? "a" : "b").repeat(64), { now: AT });

    expect(registry.disconnectTools("alpha")).toEqual({ connections: 1, mcp_tokens: 1 });
    expect(registry.connectionStatus("alpha", stamps.alpha)).toBeNull();
    expect(registry.mcpTenant("a".repeat(64))).toBeNull();
    expect(registry.session("session-alpha", { now: AT })).toMatchObject({ tenant_id: "alpha", status: "active" });
    expect(registry.connectionStatus("bravo", stamps.bravo)).toBe("active");
    expect(registry.mcpTenant("b".repeat(64))).toMatchObject({ tenant: "bravo" });
    // The next Allow makes a new stamp, which the old grant does not carry.
    const next = registry.connectionStamp("session-alpha", { now: AT }).stamp;
    expect(next).not.toBe(stamps.alpha);
    expect(registry.connectionStatus("alpha", next)).toBe("active");
    expect(registry.disconnectTools("alpha")).toEqual({ connections: 1, mcp_tokens: 0 });
    expect(registry.disconnectTools("alpha")).toEqual({ connections: 0, mcp_tokens: 0 });
  });
});

// The operator's deletion of one tenant (ADR-0059): what goes from the registry, what stays, and
// that the tenant stays deleted.
describe("the registry's deletion of a tenant", () => {
  const TENANT_RUN = { getByName: () => ({ startRun: async () => ({ started: true }) }) };
  const ISSUE = { period: "morning", date: "2026-11-18", origin: "operator" };
  const GONE = ["invites", "sessions", "sign_in_asks", "account_links", "inbound_addresses", "spend_reports", "mcp_tokens", "connection_stamps", "members"];
  const KEPT = ["runs", "issue_mails", "spend_rollup", "audit_log"];
  const rowsOf = (registry, table, tenant) =>
    registry.ctx.storage.sql.exec(`SELECT * FROM ${table} WHERE tenant_id = ?`, tenant).toArray();
  const counts = (registry, tables, tenant) => Object.fromEntries(tables.map((table) => [table, rowsOf(registry, table, tenant).length]));

  // alpha and bravo, each with a member who asked for a link and signed in, then for an export
  // link, an address, an MCP token, a connection stamp, a run that ended, a month's spend and an audit record.
  async function populated() {
    const registry = registryObject({ TENANT_RUN });
    for (const [tenant, email] of [
      ["alpha", "ana@example.com"],
      ["bravo", "bea@example.com"],
    ]) {
      registry.register(tenant, { now: AT });
      registry.invite(tenant, email, { now: AT });
      registry.issueSignIn(email, `code-${tenant}`, { now: AT });
      registry.redeemSignIn(`code-${tenant}`, `session-${tenant}`, { now: AT });
      registry.connectionStamp(`session-${tenant}`, { now: AT });
      registry.issueAccountLink(tenant, email, "export", `link-${tenant}`, { now: AT });
      registry.rotateInboundAddress(tenant, { now: AT, address: `${tenant}-address` });
      registry.issueMcpToken(tenant, tenant[0].repeat(64).replace(/[^a-f]/g, "c"), { now: AT });
      registry.addSpend(tenant, { report_id: "0123456789abcdef0123456789abcdef", llm_usd: 0.25 }, { now: AT });
      registry.recordAccess({ identity: "operator", tenant, method: "GET", path: `/hosted/tenants/${tenant}/report` }, { now: AT });
      registry.claimIssueMail(tenant, ISSUE, { now: AT });
      await registry.queueRun(tenant, ISSUE, { now: AT });
      await drainAlarms(registry);
      const [run] = registry.runs(tenant);
      await registry.runEnded(tenant, { exitCode: 0, run: { id: run.id, attempt: run.attempts } });
    }
    return registry;
  }

  it("deletes the tenant's sign-in, address and spend report rows, keeps its row, runs, spend and audit records, and leaves another tenant whole", async () => {
    const registry = await populated();
    const bravo = counts(registry, [...GONE, ...KEPT], "bravo");
    const one = { ...Object.fromEntries(GONE.map((table) => [table, 1])), identities: 0 };

    expect(registry.deletion("alpha")).toEqual({ tenant: registry.tenant("alpha"), rows: one });
    const answer = registry.deleteTenant("alpha", { now: later(60_000) });

    expect(answer).toEqual({ tenant: registry.tenant("alpha"), deleted: one });
    expect(answer.tenant).toMatchObject({ id: "alpha", status: "deleted", created_at: STAMP, updated_at: "2026-11-18T06:01:00+00:00" });
    expect(counts(registry, GONE, "alpha")).toEqual(Object.fromEntries(GONE.map((table) => [table, 0])));
    expect(counts(registry, KEPT, "alpha")).toEqual({ runs: 1, issue_mails: 1, spend_rollup: 1, audit_log: 1 });
    // What is kept names the tenant by its id and holds no reader's address.
    for (const table of ["tenants", ...KEPT]) {
      expect(JSON.stringify(registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray()), table).not.toContain("ana@");
    }
    expect(counts(registry, [...GONE, ...KEPT], "bravo")).toEqual(bravo);
  });

  it("keeps a test reader's test_accounts row, its address included, when its tenant is deleted", () => {
    const registry = registryObject();
    const { email } = registry.issueTestSignIn("code-test", { now: AT });
    const { tenant } = registry.redeemSignIn("code-test", "session-test", { now: AT });

    registry.deleteTenant(tenant, { now: later(60_000) });

    expect(registry.ctx.storage.sql.exec("SELECT * FROM test_accounts").toArray()).toEqual([{ email, tenant_id: tenant, created_at: STAMP }]);
    expect(registry.session("session-test", { now: AT })).toBeNull();
    expect(registry.members(tenant)).toEqual([]);
  });

  it("lets no reader of a deleted tenant in again, and takes no member or address for it", async () => {
    const registry = await populated();

    registry.deleteTenant("alpha", { now: AT });

    expect(registry.session("session-alpha", { now: AT })).toBeNull();
    expect(registry.session("session-bravo", { now: AT })).toMatchObject({ tenant_id: "bravo" });
    expect(registry.issueSignIn("ana@example.com", "code-again", { now: later(SIGN_IN_HOUR_MS) })).toEqual({ refused: "not invited" });
    expect(registry.invite("alpha", "ana@example.com")).toEqual({ refused: "alpha was deleted", status: 410 });
    expect(registry.rotateInboundAddress("alpha")).toEqual({ refused: "alpha was deleted" });
    expect(registry.inboundTenant("alpha-address")).toBeNull();
    expect(registry.inboundAddress("alpha")).toBeNull();
    expect(registry.inboundTenant("bravo-address")).toBe("bravo");
  });

  it("keeps a deleted tenant deleted: register neither changes its status nor takes its id again, and no run is queued", async () => {
    const registry = await populated();
    registry.deleteTenant("alpha", { now: AT });

    for (const status of [undefined, "active", "paused"]) {
      expect(registry.register("alpha", { status }).refused, status).toBe("alpha was deleted, and a deleted tenant's id is never registered again");
    }
    expect(registry.register("alpha", { status: "deleted" }).refused).toBe("a tenant's status is one of active, paused, not deleted");
    expect(registry.tenant("alpha")).toMatchObject({ status: "deleted", updated_at: STAMP });
    expect(registry.tenants({ status: "active" }).map((row) => row.id)).toEqual(["bravo"]);
    expect((await registry.queueRun("alpha", { ...ISSUE, date: "2026-11-19" })).code).toBe("inactive");
    // Deleting it again is safe, and finds nothing left to delete.
    expect(registry.deleteTenant("alpha", { now: later(1000) })).toEqual({
      tenant: registry.tenant("alpha"),
      deleted: { ...Object.fromEntries(GONE.map((table) => [table, 0])), identities: 0 },
    });
  });

  it("refuses an id it does not hold, and a tenant whose run is starting or running, deleting nothing", async () => {
    const registry = registryObject({ TENANT_RUN });
    registry.register("alpha", { now: AT });
    registry.invite("alpha", "ana@example.com", { now: AT });
    await registry.queueRun("alpha", ISSUE, { now: AT });
    await drainAlarms(registry);

    expect(registry.deleteTenant("charlie")).toEqual({ refused: "charlie is not a registered tenant", status: 404 });
    expect(registry.deletion("charlie")).toBeNull();
    expect(registry.tenant("charlie")).toBeNull();
    expect(registry.deleteTenant("alpha")).toEqual({ refused: "alpha has a run running; delete it once that run has ended", status: 409 });
    expect(registry.tenant("alpha").status).toBe("active");
    expect(registry.members("alpha")).toHaveLength(1);
  });
});

// The hosted Worker's entry itself, hosted.js, over the registry, the tenant databases and a
// TENANT_RUN that records each start instead of starting a container. The registry starts runs
// through the same TENANT_RUN.
function bindings() {
  const starts = [];
  const TENANT_RUN = {
    gets: [],
    getByName(tenant, options) {
      this.gets.push({ name: tenant, options });
      return {
        startRun: async (args) => {
          starts.push([tenant, args]);
          return { started: true, tenant };
        },
      };
    },
  };
  const bound = { TENANT_DB: namespace(), TENANT_RUN, starts };
  bound.REGISTRY = registryNamespace(bound);
  return bound;
}

// The registry object behind `env.REGISTRY`, whose alarm a test runs.
const registryOf = (bound) => bound.REGISTRY.getByName(REGISTRY_NAME);

// A tenant's database with the schema and the schedule the seed writes: 08:00 and 20:00 UTC.
function scheduled(TENANT_DB, tenant) {
  const db = TENANT_DB.getByName(tenant);
  db.query(SCHEMA_SQL);
  for (const [key, value] of [
    ["general.digest_schedule", ["08:00", "20:00"]],
    ["general.timezone", "UTC"],
  ]) {
    db.query("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [key, JSON.stringify(value), STAMP]);
  }
  // One source, as every seeded tenant has, so the tick runs it (ADR-0064); a newsletter one, so its
  // poll fetches nothing.
  db.query("INSERT INTO sources (name, url, type, config) VALUES ('Letter', NULL, 'newsletter', '{}')");
}

describe("the hosted Worker's hourly tick", () => {
  let bound;
  beforeEach(() => {
    bound = bindings();
    Object.assign(env, bound);
    vi.useFakeTimers({ toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    for (const key of Object.keys(env)) delete env[key];
  });

  it("schedules only the registry's active tenants, never a paused or deleted one, and reads no other tenant's database", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo", { status: "paused" });
    await registry.register("delta");
    await registry.register("echo");
    for (const tenant of ["alpha", "bravo", "delta", "echo"]) {
      await registry.setSchedule(tenant, { times: ["08:00", "20:00"], timeZone: "UTC", maxDigestTimes: 2 });
      // Each with its reader, as a tenant the tick runs has (ADR-0064).
      await registry.invite(tenant, `reader@${tenant}.example`);
    }
    await registry.deleteTenant("echo");
    await registry.tenantErased("echo");
    // charlie has a database with a due schedule, but the registry never heard of it; echo's
    // finished deletion left its schedule in the registry, and here its database too.
    for (const tenant of ["alpha", "bravo", "charlie", "delta", "echo"]) scheduled(bound.TENANT_DB, tenant);
    bound.TENANT_DB.gets.length = 0;
    vi.setSystemTime(new Date("2026-11-18T08:00:00Z"));
    vi.spyOn(console, "log").mockImplementation(() => {});

    await worker.scheduled();
    await drainAlarms(registryOf(bound));

    expect(bound.starts).toEqual([
      ["alpha", { period: "morning", date: "2026-11-18", run: { id: 1, attempt: 1 } }],
      ["delta", { period: "morning", date: "2026-11-18", run: { id: 2, attempt: 1 } }],
    ]);
    vi.restoreAllMocks();
    // Each is reached for its RSS poll and then its schedule; no other tenant's is reached at all.
    expect([...new Set(bound.TENANT_DB.gets.map((get) => get.name))].sort()).toEqual(["alpha", "delta"]);
  });

  it("starts nothing when the registry holds no tenant", async () => {
    scheduled(bound.TENANT_DB, "alpha");
    vi.setSystemTime(new Date("2026-11-18T08:00:00Z"));

    await worker.scheduled();

    expect(bound.starts).toEqual([]);
    expect(bound.REGISTRY.gets.map((get) => get.name)).toEqual([REGISTRY_NAME]);
  });

  it("starts a digest hour with no ok run as a catch-up, which its run is told", async () => {
    await tenantRegistry(env).register("alpha");
    await tenantRegistry(env).setSchedule("alpha", { times: ["08:00", "20:00"], timeZone: "UTC", maxDigestTimes: 2 });
    await tenantRegistry(env).invite("alpha", "reader@alpha.example");
    scheduled(bound.TENANT_DB, "alpha");
    vi.setSystemTime(new Date("2026-11-18T09:00:00Z"));
    vi.spyOn(console, "log").mockImplementation(() => {});

    await worker.scheduled();
    await drainAlarms(registryOf(bound));

    expect(bound.starts).toEqual([
      ["alpha", { period: "morning", date: "2026-11-18", run: { id: 1, attempt: 1 }, catchUp: true }],
    ]);
    vi.restoreAllMocks();
  });

  it("starts no active tenant off its digest hours", async () => {
    await tenantRegistry(env).register("alpha");
    await tenantRegistry(env).setSchedule("alpha", { times: ["08:00", "20:00"], timeZone: "UTC", maxDigestTimes: 2 });
    scheduled(bound.TENANT_DB, "alpha");
    vi.setSystemTime(new Date("2026-11-18T13:00:00Z"));

    await worker.scheduled();
    await drainAlarms(registryOf(bound));

    expect(bound.starts).toEqual([]);
  });
});

describe("the hosted Worker's operator routes, over the registry", () => {
  const TEAM = "registry-team.example";
  // The service token the operator signs in with: its Client ID, which Access signs in as `common_name`.
  const OPERATOR = "operator-token.access";
  const AUD = "AUD-REGISTRY";
  let bound;
  let privateKey;

  beforeEach(async () => {
    const keys = await generateKeyPair("RS256");
    privateKey = keys.privateKey;
    const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
    // The Access team's certs, which accessKeys fetches once per team domain.
    vi.stubGlobal("fetch", async () => Response.json({ keys: [jwk] }));
    bound = bindings();
    Object.assign(env, bound, { CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.${TEAM}`, CYRIS_ACCESS_AUD: AUD, CYRIS_HOSTED_OPERATORS: OPERATOR, ...HOSTS });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    for (const key of Object.keys(env)) delete env[key];
  });

  const signIn = () =>
    new SignJWT({ common_name: OPERATOR })
      .setProtectedHeader({ alg: "RS256", kid: "k1" })
      .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
      .setAudience(AUD)
      .setIssuedAt()
      .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
      .sign(privateKey);

  const operator = async (method, path, body) => {
    const request = new Request(`${originFor(path)}${path}`, {
      method,
      headers: { "Cf-Access-Jwt-Assertion": await signIn() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return worker.fetch(request);
  };

  it("refuse to seed, start, poll, report or query a tenant before it is registered, touching none of its objects", async () => {
    for (const [method, path] of [
      ["POST", "/hosted/tenants/alpha/seed"],
      ["POST", "/hosted/tenants/alpha/run?period=morning"],
      ["POST", "/hosted/tenants/alpha/poll"],
      ["GET", "/hosted/tenants/alpha/report"],
      ["POST", "/hosted/tenants/alpha/query"],
    ]) {
      const response = await operator(method, path);
      expect(response.status, path).toBe(404);
      expect(await response.json()).toEqual({ error: "alpha is not a registered tenant" });
    }
    expect(bound.starts).toEqual([]);
    expect(bound.TENANT_RUN.gets).toEqual([]);
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  it("register, seed, schedule and start a tenant, and start none that is paused", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const registered = await operator("POST", "/hosted/tenants/alpha/register");
    expect(registered.status).toBe(200);
    expect(await registered.json()).toMatchObject({ id: "alpha", status: "active" });

    const unscheduled = await operator("POST", "/hosted/tenants/alpha/run?period=morning");
    expect(unscheduled.status).toBe(409);
    expect((await unscheduled.json()).error).toContain("has no schedule in the registry");

    // The seed gives a tenant with no schedule its own one hour, in UTC (hosted_seed.js `spreadHour`).
    const seeded = await operator("POST", "/hosted/tenants/alpha/seed");
    expect(seeded.status).toBe(200);
    expect(await seeded.json()).toMatchObject({ tenant: "alpha", schedule: { times: ["08:00"], timeZone: "UTC" } });
    expect(await tenantRegistry(env).tenant("alpha")).toMatchObject({ digest_times: '["08:00"]', timezone: "UTC", max_digest_times: 1 });

    const schedule = await operator("POST", "/hosted/tenants/alpha/schedule?max_digest_times=2&times=07:00,19:00&timezone=asia/taipei");
    expect(schedule.status).toBe(200);
    expect(await schedule.json()).toMatchObject({
      tenant: { id: "alpha", digest_times: '["07:00","19:00"]', timezone: "Asia/Taipei" },
      settings: true,
    });
    // The tenant's own settings hold a copy, so its run dates and windows in the same zone.
    const copied = bound.TENANT_DB.getByName("alpha").query(
      "SELECT key, value FROM settings WHERE key IN ('general.digest_schedule', 'general.timezone') ORDER BY key",
    ).rows;
    expect(copied).toEqual([
      { key: "general.digest_schedule", value: '["07:00","19:00"]' },
      { key: "general.timezone", value: '"Asia/Taipei"' },
    ]);
    // Seeding again keeps the schedule the operator set, in the registry and in its copy.
    expect(await (await operator("POST", "/hosted/tenants/alpha/seed")).json()).toMatchObject({
      schedule: { times: ["07:00", "19:00"], timeZone: "Asia/Taipei" },
    });
    expect(await tenantRegistry(env).tenant("alpha")).toMatchObject({ digest_times: '["07:00","19:00"]', timezone: "Asia/Taipei" });

    const ran = await operator("POST", "/hosted/tenants/alpha/run?period=morning");
    expect(ran.status).toBe(202);
    expect((await ran.json()).queued).toMatchObject({ tenant_id: "alpha", period: "morning", state: "queued" });
    await drainAlarms(registryOf(bound));
    // Named in the tenant's zone when it was queued: 2026-11-18 there at any hour of the test's.
    const [[tenant, { period, date }]] = bound.starts;
    expect([tenant, period]).toEqual(["alpha", "morning"]);
    expect(date).toMatch(/^\d{4}-\d{2}-\d{2}$/);

    const report = await (await operator("GET", "/hosted/tenants/alpha/report")).json();
    expect(report.runs.map((run) => [run.period, run.state, run.origin])).toEqual([["morning", "running", "operator"]]);

    expect((await operator("POST", "/hosted/tenants/alpha/register?status=paused")).status).toBe(200);
    expect((await operator("POST", "/hosted/tenants/alpha/run?period=evening")).status).toBe(409);
    expect(bound.starts).toHaveLength(1);
    vi.restoreAllMocks();
  });

  it("refuse a schedule the registry does not take, and write nothing", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");

    for (const query of [
      "?timezone=UTC",
      // Two times for a tenant allowed one, three for any, and a maximum past two.
      "?times=08:00,20:00&timezone=UTC",
      "?max_digest_times=2&times=08:00,12:00,20:00&timezone=UTC",
      "?max_digest_times=3&times=08:00&timezone=UTC",
      "?max_digest_times=0&times=08:00&timezone=UTC",
      "?times=08:30&timezone=UTC",
      "?times=08:30,20:00&timezone=UTC",
      "?times=08:00,20:00",
      "?max_digest_times=2&times=08:00,20:00&timezone=Mars/Olympus",
      // An offset the runtime takes and the container's zoneinfo does not.
      "?max_digest_times=2&times=08:00,20:00&timezone=%2B08:00",
      "?max_digest_times=2&times=08:00,20:00&timezone=-05:00",
      "?max_digest_times=2&times=08:00,20:00&timezone=UTC&daily_run_cap=0",
      "?max_digest_times=2&times=08:00,20:00&timezone=UTC&daily_run_cap=2.5",
    ]) {
      const response = await operator("POST", `/hosted/tenants/alpha/schedule${query}`);
      expect(response.status, query).toBe(400);
    }
    expect(await tenantRegistry(env).tenant("alpha")).toMatchObject({ digest_times: null, timezone: null });
    expect((await operator("POST", "/hosted/tenants/charlie/schedule?max_digest_times=2&times=08:00,20:00&timezone=UTC")).status).toBe(404);
  });

  it("poll an active tenant's feeds into its buffer on request, and refuse a paused one", async () => {
    const certs = globalThis.fetch;
    const feeds = [];
    // The seed's feeds answer one entry each; the Access certs are fetched as before.
    vi.stubGlobal("fetch", async (url, init) => {
      if (String(url).includes(TEAM)) return certs(url, init);
      feeds.push(String(url));
      const item = `<item><title>t</title><link>${url}/one</link><pubDate>${new Date().toUTCString()}</pubDate></item>`;
      return new Response(`<?xml version="1.0"?><rss version="2.0"><channel>${item}</channel></rss>`);
    });
    vi.spyOn(console, "log").mockImplementation(() => {});
    await operator("POST", "/hosted/tenants/alpha/register");
    await operator("POST", "/hosted/tenants/alpha/seed");

    const polled = await operator("POST", "/hosted/tenants/alpha/poll");

    expect(polled.status).toBe(200);
    const body = await polled.json();
    expect(body).toMatchObject({ tenant: "alpha", feeds: feeds.length, fetches: feeds.length, written: feeds.length });
    expect(feeds.length).toBeGreaterThan(0);
    const buffered = bound.TENANT_DB.getByName("alpha").query("SELECT count(*) AS n FROM articles").rows[0].n;
    expect(buffered).toBe(feeds.length);
    expect(bound.starts).toEqual([]);

    await operator("POST", "/hosted/tenants/alpha/register?status=paused");
    const paused = await operator("POST", "/hosted/tenants/alpha/poll");
    expect(paused.status).toBe(409);
    expect(feeds).toHaveLength(body.feeds);
    vi.restoreAllMocks();
  });

  it("answer 502 with the reason when a tenant's poll fails", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    await operator("POST", "/hosted/tenants/alpha/register");

    // Registered but never seeded: it has no sources table to read.
    const polled = await operator("POST", "/hosted/tenants/alpha/poll");

    expect(polled.status).toBe(502);
    expect((await polled.json()).error).toContain("could not read sources");
    vi.restoreAllMocks();
  });

  it("leave a paused tenant paused on a bare register, and resume it only when told", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect((await operator("POST", "/hosted/tenants/alpha/register?status=paused")).status).toBe(200);
    await operator("POST", "/hosted/tenants/alpha/schedule?max_digest_times=2&times=08:00,20:00&timezone=UTC");

    const again = await operator("POST", "/hosted/tenants/alpha/register");

    expect(again.status).toBe(200);
    expect((await again.json()).status).toBe("paused");
    expect((await operator("POST", "/hosted/tenants/alpha/run?period=morning")).status).toBe(409);
    expect((await operator("POST", "/hosted/tenants/alpha/register?status=active")).status).toBe(200);
    expect((await operator("POST", "/hosted/tenants/alpha/run?period=morning")).status).toBe(202);
    await drainAlarms(registryOf(bound));
    expect(bound.starts.map(([tenant, { period }]) => [tenant, period])).toEqual([["alpha", "morning"]]);
    vi.restoreAllMocks();
  });

  it("query read and write one registered tenant's own database, and no other tenant's", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");
    await operator("POST", "/hosted/tenants/bravo/register");
    await operator("POST", "/hosted/tenants/alpha/seed");
    await operator("POST", "/hosted/tenants/bravo/seed");
    const sql = "UPDATE settings SET value = ? WHERE key = ?";

    const written = await operator("POST", "/hosted/tenants/alpha/query", { sql, params: ['"Asia/Taipei"', "general.timezone"] });
    const read = await operator("POST", "/hosted/tenants/alpha/query", {
      sql: "SELECT value FROM settings WHERE key = ?",
      params: ["general.timezone"],
    });

    expect(written.status).toBe(200);
    expect(await written.json()).toEqual({ rows: [], changes: 1 });
    expect(await read.json()).toEqual({ rows: [{ value: '"Asia/Taipei"' }], changes: 0 });
    const bravo = bound.TENANT_DB.getByName("bravo").query("SELECT value FROM settings WHERE key = ?", ["general.timezone"]);
    expect(bravo.rows).toEqual([{ value: '"UTC"' }]);
    expect(bound.starts).toEqual([]);
  });

  it("query a paused tenant too, since only its runs stop", async () => {
    await operator("POST", "/hosted/tenants/alpha/register?status=paused");

    const response = await operator("POST", "/hosted/tenants/alpha/query", { sql: "SELECT 1 AS one" });

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ rows: [{ one: 1 }], changes: 0 });
  });

  it("answer a refused query in D1's error shape, which the operator's client reads", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");

    const missing = await operator("POST", "/hosted/tenants/alpha/query", { sql: "SELECT * FROM nowhere" });
    const shapeless = await operator("POST", "/hosted/tenants/alpha/query", { sql: 7 });
    const wrongMethod = await operator("GET", "/hosted/tenants/alpha/query");

    expect(missing.status).toBe(400);
    expect((await missing.json()).errors[0].message).toContain("no such table: nowhere");
    expect(shapeless.status).toBe(400);
    expect(await shapeless.json()).toEqual({ errors: [{ message: "the body must be {sql, params}" }] });
    expect(wrongMethod.status).toBe(405);
  });

  it("refuse a query without the operator's Access sign-in before any object is reached", async () => {
    await tenantRegistry(env).register("alpha");
    bound.REGISTRY.gets.length = 0;
    const body = JSON.stringify({ sql: "SELECT * FROM settings" });
    const url = `${originFor("/hosted/")}/hosted/tenants/alpha/query`;
    const forged = await new SignJWT({ common_name: OPERATOR })
      .setProtectedHeader({ alg: "RS256", kid: "k1" })
      .setIssuer("https://someone-else.cloudflareaccess.com")
      .setAudience(AUD)
      .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
      .sign(privateKey);

    for (const headers of [{}, { "Cf-Access-Jwt-Assertion": "not-a-jwt" }, { "Cf-Access-Jwt-Assertion": forged }]) {
      const response = await worker.fetch(new Request(url, { method: "POST", headers, body }));
      expect(response.status).toBe(403);
      expect((await response.json()).error).toBe("forbidden");
    }
    // A Worker with no Access settings fails closed, whatever the request carries.
    delete env.CYRIS_ACCESS_AUD;
    const unset = await worker.fetch(new Request(url, { method: "POST", headers: { "Cf-Access-Jwt-Assertion": await signIn() }, body }));
    expect(unset.status).toBe(403);
    expect(bound.REGISTRY.gets).toEqual([]);
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  // alpha registered, seeded, with an address and a member signed in; bravo the same, untouched.
  async function deletable() {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const registry = registryOf(bound);
    for (const [tenant, email] of [
      ["alpha", "ana@example.com"],
      ["bravo", "bea@example.com"],
    ]) {
      await operator("POST", `/hosted/tenants/${tenant}/register`);
      await operator("POST", `/hosted/tenants/${tenant}/seed`);
      await operator("POST", `/hosted/tenants/${tenant}/rotate-address`);
      registry.invite(tenant, email);
      registry.issueSignIn(email, `code-${tenant}`, { invitation: true });
      registry.redeemSignIn(`code-${tenant}`, `session-${tenant}`);
    }
    return registry;
  }
  const signInRows = (registry, tenant) =>
    ["members", "invites", "sessions", "sign_in_asks", "inbound_addresses"].map(
      (table) => registry.ctx.storage.sql.exec(`SELECT count(*) AS n FROM ${table} WHERE tenant_id = ?`, tenant).one().n,
    );

  it("show what deleting a tenant removes, then delete it: its object holds no table and the registry keeps only its row, runs, spend and audit records", async () => {
    const registry = await deletable();
    const alpha = bound.TENANT_DB.getByName("alpha");
    const tables = alpha.tables();
    const bravoTables = bound.TENANT_DB.getByName("bravo").tables();

    const shown = await operator("GET", "/hosted/tenants/alpha/deletion");
    expect(shown.status).toBe(200);
    expect(await shown.json()).toEqual({
      tenant: expect.objectContaining({ id: "alpha", status: "active" }),
      rows: { invites: 1, sessions: 1, sign_in_asks: 0, account_links: 0, inbound_addresses: 1, spend_reports: 0, mcp_tokens: 0, connection_stamps: 0, identities: 0, members: 1 },
      tables,
      last_export: { unread: "the Worker has no BACKUP binding" },
    });
    expect(alpha.tables()).toEqual(tables);

    const deleted = await operator("POST", "/hosted/tenants/alpha/delete");

    expect(deleted.status).toBe(200);
    const answer = await deleted.json();
    expect(answer).toMatchObject({ tenant: { id: "alpha", status: "deleted" }, deleted: { members: 1, sessions: 1 }, tables });
    expect(Object.keys(tables).length).toBeGreaterThan(0);
    expect(alpha.tables()).toEqual({});
    expect(signInRows(registry, "alpha")).toEqual([0, 0, 0, 0, 0]);
    expect(registry.tenant("alpha")).toMatchObject({ status: "deleted" });
    expect(registry.audit("alpha").accesses.map((access) => access.path)).toContain("/hosted/tenants/alpha/delete");
    expect(bound.TENANT_DB.getByName("bravo").tables()).toEqual(bravoTables);
    expect(signInRows(registry, "bravo")).toEqual([1, 1, 1, 0, 1]);
    expect(registry.session("session-bravo")).toMatchObject({ tenant_id: "bravo" });
    vi.restoreAllMocks();
  });

  it("refuse every other route for a deleted tenant, keep it deleted, and delete it again safely", async () => {
    const registry = await deletable();
    await operator("POST", "/hosted/tenants/alpha/delete");
    bound.TENANT_DB.gets.length = 0;

    for (const [method, path] of [
      ["POST", "/hosted/tenants/alpha/seed"],
      ["POST", "/hosted/tenants/alpha/run?period=morning"],
      ["POST", "/hosted/tenants/alpha/poll"],
      ["GET", "/hosted/tenants/alpha/report"],
      ["POST", "/hosted/tenants/alpha/query"],
      ["POST", "/hosted/tenants/alpha/schedule?times=08:00&timezone=UTC"],
      ["POST", "/hosted/tenants/alpha/budget?usd=1"],
      ["GET", "/hosted/tenants/alpha/address"],
      ["POST", "/hosted/tenants/alpha/rotate-address"],
      ["POST", "/hosted/tenants/alpha/newsletter-source?name=N&from=n%40news.example"],
      ["GET", "/hosted/tenants/alpha/page"],
      ["POST", "/hosted/tenants/alpha/invite"],
      ["GET", "/hosted/tenants/alpha/members"],
    ]) {
      const response = await operator(method, path, path.endsWith("/invite") ? { email: "ana@example.com" } : undefined);
      expect(response.status, path).toBe(410);
      expect(await response.json()).toEqual({ error: "alpha was deleted" });
    }
    expect(bound.TENANT_DB.gets).toEqual([]);
    for (const query of ["", "?status=active", "?status=paused"]) {
      expect((await operator("POST", `/hosted/tenants/alpha/register${query}`)).status, query).toBe(400);
    }
    expect(registry.tenant("alpha").status).toBe("deleted");
    expect(bound.starts).toEqual([]);

    const again = await operator("POST", "/hosted/tenants/alpha/delete");
    expect(again.status).toBe(200);
    expect(await again.json()).toMatchObject({ tenant: { status: "deleted" }, deleted: { members: 0, sessions: 0 }, tables: {} });
    expect((await operator("GET", "/hosted/tenants/alpha/deletion")).status).toBe(200);
    for (const [method, action] of [
      ["GET", "deletion"],
      ["POST", "delete"],
    ]) {
      const unregistered = await operator(method, `/hosted/tenants/charlie/${action}`);
      expect(unregistered.status, action).toBe(404);
      expect(await unregistered.json()).toEqual({ error: "charlie is not a registered tenant" });
    }
    expect(bound.TENANT_DB.objects.has("charlie")).toBe(false);
    vi.restoreAllMocks();
  });

  it("refuse to delete a tenant while its run is held, deleting nothing", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    await operator("POST", "/hosted/tenants/alpha/register");
    await operator("POST", "/hosted/tenants/alpha/seed");
    await operator("POST", "/hosted/tenants/alpha/run?period=morning");
    await drainAlarms(registryOf(bound));
    const tables = bound.TENANT_DB.getByName("alpha").tables();

    const refused = await operator("POST", "/hosted/tenants/alpha/delete");

    expect(refused.status).toBe(409);
    expect((await refused.json()).error).toBe("alpha has a run running; delete it once that run has ended");
    expect(bound.TENANT_DB.getByName("alpha").tables()).toEqual(tables);
    expect(await tenantRegistry(env).tenant("alpha")).toMatchObject({ status: "active" });
    vi.restoreAllMocks();
  });

  it("refuse to register an id or a status the registry does not take", async () => {
    const id = await operator("POST", "/hosted/tenants/Alpha/register");
    const status = await operator("POST", "/hosted/tenants/alpha/register?status=gone");

    expect([id.status, status.status]).toEqual([400, 400]);
    expect(await tenantRegistry(env).tenants()).toEqual([]);
  });
});

// The privacy policy's retention: a waitlist entry is deleted once its address is invited or signs up.
describe("the waitlist entry of an invited address", () => {
  const waiting = (registry) => registry.waitlistEntries().entries.map((row) => row.email);
  function withWaitlist() {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    for (const email of ["ana@example.com", "bea@example.com", "cy@example.com"]) registry.joinWaitlist({ email }, { now: AT });
    return registry;
  }

  it("is deleted by invite, and a different address's entry stays", () => {
    const registry = withWaitlist();

    registry.invite("alpha", " Ana@Example.COM ", { now: AT });

    expect(waiting(registry)).toEqual(["bea@example.com", "cy@example.com"]);
  });

  it("is deleted by inviteAddress, and inviting an address that is not on it is no error", () => {
    const registry = withWaitlist();

    expect(registry.inviteAddress("bea@example.com", { now: AT })).toMatchObject({ member: { tenant_id: null } });
    expect(registry.inviteAddress("nobody@example.com", { now: AT })).toMatchObject({ member: { tenant_id: null } });

    expect(waiting(registry)).toEqual(["ana@example.com", "cy@example.com"]);
  });

  it("is deleted at the first sign-in, even if a row is still there", () => {
    const registry = withWaitlist();
    registry.inviteAddress("ana@example.com", { now: AT });
    // A row that got in some other way, as an older registry's would be.
    registry.ctx.storage.sql.exec("INSERT INTO waitlist (email, note, language, created_at, updated_at) VALUES (?, '', 'en', ?, ?)", "ana@example.com", STAMP, STAMP);
    registry.issueSignIn("ana@example.com", "h-ana", { now: AT, invitation: true });

    expect(waiting(registry)).toContain("ana@example.com");
    expect(registry.redeemSignIn("h-ana", "s-ana", { now: AT })).toMatchObject({ created: true });

    expect(waiting(registry)).toEqual(["bea@example.com", "cy@example.com"]);
  });

  it("is deleted at the sign-in of a reader invited to a tenant, who joined the list after the invite", () => {
    const registry = withWaitlist();
    registry.invite("alpha", "dee@example.com", { now: AT });
    registry.joinWaitlist({ email: "dee@example.com" }, { now: AT });
    registry.joinWaitlist({ email: "dee@example.com" }, { now: AT });
    registry.issueSignIn("dee@example.com", "h-dee", { now: AT });

    expect(registry.redeemSignIn("h-dee", "s-dee", { now: AT })).toMatchObject({ tenant: "alpha" });

    expect(waiting(registry)).toEqual(["ana@example.com", "bea@example.com", "cy@example.com"]);
  });

  it("stores no entry for an address already invited or a member, and answers as a repeat would", () => {
    const registry = withWaitlist();
    registry.invite("alpha", "dee@example.com", { now: AT });
    registry.inviteAddress("eve@example.com", { now: AT });

    for (const email of ["dee@example.com", " Eve@Example.com "]) {
      expect(registry.joinWaitlist({ email }, { now: AT })).toEqual({ created: false });
    }

    expect(waiting(registry)).toEqual(["ana@example.com", "bea@example.com", "cy@example.com"]);
  });

  it("is removed once when the registry starts, for an address already in members or pending_members", () => {
    const registry = withWaitlist();
    const sql = registry.ctx.storage.sql;
    sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", "ana@example.com", "alpha", STAMP);
    sql.exec("INSERT INTO pending_members (email, created_at) VALUES (?, ?)", "bea@example.com", STAMP);

    const restarted = new TenantRegistry(registry.ctx, {});

    expect(waiting(restarted)).toEqual(["cy@example.com"]);
    expect(new TenantRegistry(registry.ctx, {}).waitlistEntries().entries).toHaveLength(1);
  });
});

// How long the Claude binding is kept (ADR-0105, the owner's decision of 2026-12-17): unlike Google's,
// it goes at once when a reader confirms a deletion, is not bound while one is pending, and is left
// out of the registry's backup export.
describe("the registry's Claude identity rows", () => {
  const GOOGLE = { provider: "google", subject: "sub-ana" };
  const CLAUDE = { provider: "claude", subject: "claude-sub-ana" };
  const rows = (registry, table) => registry.ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
  const providers = (registry) => rows(registry, "identities").map((row) => `${row.provider}:${row.email}`).sort();

  // alpha with ana, and bravo with bea, each signed in with both providers bound.
  function bound() {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.register("bravo", { now: AT });
    registry.invite("alpha", "ana@example.com", { now: AT });
    registry.invite("bravo", "bea@example.com", { now: AT });
    for (const [email, subject] of [["ana@example.com", "ana"], ["bea@example.com", "bea"]]) {
      registry.issueSignIn(email, `h-${subject}`, { now: AT });
      registry.redeemSignIn(`h-${subject}`, `s-${subject}`, { now: AT });
      registry.linkIdentity(`s-${subject}`, { provider: "google", subject: `sub-${subject}` }, { now: AT });
      registry.linkIdentity(`s-${subject}`, { provider: "claude", subject: `claude-sub-${subject}` }, { now: AT });
    }
    return registry;
  }

  // The reader of `email` confirms the deletion of their tenant, as the mailed delete link does.
  function confirmDeletion(registry, tenant, email, now = AT) {
    registry.issueAccountLink(tenant, email, "delete", `del-${tenant}`, { now });
    return registry.redeemAccountLink(`del-${tenant}`, "delete", { now });
  }

  it("holds a Claude row beside a Google row of the same address, and unlinks each provider alone", () => {
    const registry = bound();

    expect(providers(registry)).toEqual(["claude:ana@example.com", "claude:bea@example.com", "google:ana@example.com", "google:bea@example.com"]);
    expect(registry.identityLinked("s-ana", "claude", { now: AT })).toEqual({ linked: true });
    expect(registry.unlinkIdentities("s-ana", "claude", { now: AT })).toEqual({ unlinked: 1 });
    expect(providers(registry)).toEqual(["claude:bea@example.com", "google:ana@example.com", "google:bea@example.com"]);
    expect(registry.identitySignIn(GOOGLE, "s-g", { now: AT })).toMatchObject({ tenant: "alpha" });
    expect(registry.identitySignIn(CLAUDE, "s-c", { now: AT })).toBeNull();
  });

  it("deletes its tenant's Claude rows at once when the reader confirms a deletion, and no other row", () => {
    const registry = bound();

    const answer = confirmDeletion(registry, "alpha", "ana@example.com");

    expect(answer).toMatchObject({ tenant: "alpha", email: "ana@example.com", row: { status: "pending_deletion" } });
    // At once: no waiting for the grace period, which has not begun to run.
    expect(providers(registry)).toEqual(["claude:bea@example.com", "google:ana@example.com", "google:bea@example.com"]);
    expect(registry.identitySignIn(CLAUDE, "s-c", { now: AT })).toBeNull();
    expect(registry.identitySignIn(GOOGLE, "s-g", { now: AT })).toMatchObject({ tenant: "alpha" });
  });

  it("deletes nothing at an export's confirmation, nor at a link that is refused or unknown", () => {
    const registry = bound();
    registry.issueAccountLink("alpha", "ana@example.com", "export", "h-export", { now: AT });

    expect(registry.redeemAccountLink("h-export", "export", { now: AT })).toMatchObject({ tenant: "alpha" });
    expect(registry.redeemAccountLink("h-nothing", "delete", { now: AT })).toBeNull();
    expect(providers(registry)).toHaveLength(4);
  });

  it("does not bring a deleted row back when the deletion is cancelled", () => {
    const registry = bound();
    confirmDeletion(registry, "alpha", "ana@example.com");

    expect(registry.cancelDeletion("alpha", { now: later(1000) })).toMatchObject({ tenant: { status: "active" } });

    expect(providers(registry)).toEqual(["claude:bea@example.com", "google:ana@example.com", "google:bea@example.com"]);
    expect(registry.identityLinked("s-ana", "claude", { now: later(1000) })).toEqual({ linked: false });
  });

  it("refuses to bind Claude while the tenant's deletion is pending, from a link or from a session, and spends nothing", () => {
    const registry = bound();
    confirmDeletion(registry, "alpha", "ana@example.com");
    registry.issueSignIn("ana@example.com", "h-again", { now: later(SIGN_IN_GAP_MS + 1000) });

    expect(registry.signInLink("h-again", { identity: CLAUDE, now: later(SIGN_IN_GAP_MS + 2000) })).toEqual({ email: "ana@example.com", identity: "waits" });
    expect(registry.redeemSignIn("h-again", "s-new", { now: later(SIGN_IN_GAP_MS + 2000), identity: CLAUDE })).toBeNull();
    expect(rows(registry, "invites").find((row) => row.code === "h-again").used_at).toBeNull();
    expect(registry.linkIdentity("s-ana", CLAUDE, { now: later(SIGN_IN_GAP_MS + 2000) })).toEqual({ refused: "deletion_pending" });
    expect(providers(registry)).not.toContain("claude:ana@example.com");
    // Google's binding is what it was, and a plain sign-in by the same link still opens the session.
    expect(registry.signInLink("h-again", { identity: GOOGLE, now: later(SIGN_IN_GAP_MS + 2000) })).toEqual({ email: "ana@example.com", identity: "same" });
    expect(registry.redeemSignIn("h-again", "s-new", { now: later(SIGN_IN_GAP_MS + 2000) })).toMatchObject({ tenant: "alpha" });
  });

  it("binds Claude again once the deletion is cancelled", () => {
    const registry = bound();
    confirmDeletion(registry, "alpha", "ana@example.com");
    registry.cancelDeletion("alpha", { now: later(1000) });

    expect(registry.linkIdentity("s-ana", CLAUDE, { now: later(2000) })).toEqual({ linked: true, email: "ana@example.com", tenant: "alpha" });
  });

  it("still binds Claude to an address invited with no tenant, which has no deletion to wait on", () => {
    const registry = bound();
    registry.inviteAddress("cy@example.com", { now: AT });
    registry.issueSignIn("cy@example.com", "h-cy", { now: AT, invitation: true });

    expect(registry.signInLink("h-cy", { identity: { provider: "claude", subject: "claude-sub-cy" }, now: AT })).toEqual({ email: "cy@example.com", identity: "none" });
  });

  it("removes Claude rows at unlink, a revoke and the tenant's deletion as it removes Google's", () => {
    const registry = bound();

    registry.revoke("alpha", "ana@example.com");
    expect(providers(registry)).toEqual(["claude:bea@example.com", "google:bea@example.com"]);
    expect(registry.deleteTenant("bravo", { now: AT }).deleted).toMatchObject({ identities: 2 });
    expect(rows(registry, "identities")).toEqual([]);
  });

  describe("in the daily export of the registry", () => {
    const lines = async (registry) => gunzipSync(await registry.exportDump()).toString("utf8").trim().split("\n").map((line) => JSON.parse(line));

    it("leaves every Claude row out and carries every Google row, counting what it left out", async () => {
      const registry = bound();

      const dump = await lines(registry);
      const carried = dump.filter((line) => Array.isArray(line) && ["google", "claude"].includes(line[0]));

      expect(carried.map((row) => `${row[0]}:${row[1]}`).sort()).toEqual(["google:sub-ana", "google:sub-bea"]);
      expect(JSON.stringify(dump)).not.toContain("claude-sub");
      expect(dump.at(-1).end.left_out.identities).toBe(2);
    });

    it("leaves every waitlist rate-limit row out and counts them, so the one-day promise holds in a backup", async () => {
      const registry = bound();
      const sql = registry.ctx.storage.sql;
      sql.exec("INSERT INTO waitlist_attempts (ip_hash, at) VALUES (?, ?)", "hash-one-aaaa", "2026-12-20T10:00:00+00:00");
      sql.exec("INSERT INTO waitlist_attempts (ip_hash, at) VALUES (?, ?)", "hash-two-bbbb", "2026-12-20T11:00:00+00:00");

      const dump = await lines(registry);

      expect(JSON.stringify(dump)).not.toContain("hash-");
      expect(dump.at(-1).end.left_out.waitlist_attempts).toBe(2);
    });

    it("carries the identities table itself, so a restore has it, empty of Claude", async () => {
      const dump = await lines(bound());

      expect(dump.find((line) => line.table === "identities")).toMatchObject({ columns: ["provider", "subject", "email", "created_at"] });
    });
  });
});

describe("the registry's last sign-in date", () => {
  const sqlOf = (registry) => registry.ctx.storage.sql;
  const dates = (registry) =>
    Object.fromEntries(sqlOf(registry).exec("SELECT email, last_sign_in_on FROM members ORDER BY email").toArray().map((row) => [row.email, row.last_sign_in_on]));
  const registered = () => {
    const registry = registryObject();
    registry.register("alpha", { now: AT });
    registry.invite("alpha", "ana@example.com", { now: AT });
    return registry;
  };

  afterEach(() => vi.useRealTimers());

  it("stamps the members a registry already has with the day the column is added, once, and no later invite", () => {
    const sql = sqlStorage();
    sql.exec(MAIN_REGISTRY_SCHEMA);
    sql.exec("CREATE TABLE members (email TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, created_at TEXT NOT NULL)");
    sql.exec("INSERT INTO tenants VALUES ('alpha', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO members VALUES ('ana@example.com', 'alpha', '2026-03-01T06:00:00+00:00')");
    sql.exec("INSERT INTO tenants VALUES ('bravo', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO tenants VALUES ('charlie', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO members VALUES ('bea@example.com', 'bravo', '2026-05-01T06:00:00+00:00')");
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-18T09:30:00Z"));

    const registry = new TenantRegistry({ storage: alarmStorage(sql) }, {});

    expect(sql.exec("PRAGMA table_info(members)").toArray().map((row) => row.name)).toEqual(["email", "tenant_id", "created_at", "last_sign_in_on", "issue_mail_off_at"]);
    expect(dates(registry)).toEqual({ "ana@example.com": "2026-12-18", "bea@example.com": "2026-12-18" });

    // A later start, on another day, changes nothing, and an invite made since has no date.
    vi.setSystemTime(new Date("2026-12-20T09:30:00Z"));
    expect(registry.invite("charlie", "cy@example.com", { now: new Date() }).member).toMatchObject({ email: "cy@example.com" });
    const restarted = new TenantRegistry({ storage: alarmStorage(sql) }, {});
    expect(dates(restarted)).toEqual({ "ana@example.com": "2026-12-18", "bea@example.com": "2026-12-18", "cy@example.com": null });
  });

  it("adds the column again with its fill on the next start when the fill failed on the first", () => {
    const sql = sqlStorage();
    sql.exec(MAIN_REGISTRY_SCHEMA);
    sql.exec("CREATE TABLE members (email TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, created_at TEXT NOT NULL)");
    sql.exec("INSERT INTO tenants VALUES ('alpha', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO members VALUES ('ana@example.com', 'alpha', '2026-03-01T06:00:00+00:00')");
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-18T09:30:00Z"));
    const failing = {
      ...sql,
      exec: (query, ...params) => {
        if (query.startsWith("UPDATE members SET last_sign_in_on")) throw new Error("evicted");
        return sql.exec(query, ...params);
      },
    };

    expect(() => new TenantRegistry({ storage: alarmStorage(failing) }, {})).toThrow("evicted");
    expect(sql.exec("PRAGMA table_info(members)").toArray().map((row) => row.name)).toEqual(["email", "tenant_id", "created_at"]);

    const restarted = new TenantRegistry({ storage: alarmStorage(sql) }, {});
    expect(dates(restarted)).toEqual({ "ana@example.com": "2026-12-18" });
  });

  it("gains the issue mail's off column on a registry made before it, with every member's mail on", async () => {
    const sql = sqlStorage();
    sql.exec(MAIN_REGISTRY_SCHEMA);
    sql.exec("CREATE TABLE members (email TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, created_at TEXT NOT NULL, last_sign_in_on TEXT)");
    sql.exec("INSERT INTO tenants VALUES ('alpha', 'active', NULL, ?, ?)", STAMP, STAMP);
    sql.exec("INSERT INTO members VALUES ('ana@example.com', 'alpha', '2026-03-01T06:00:00+00:00', '2026-12-01')");
    sql.exec("INSERT INTO members VALUES ('bea@example.com', 'alpha', '2026-03-02T06:00:00+00:00', NULL)");

    const registry = new TenantRegistry({ storage: alarmStorage(sql) }, {});

    expect(sql.exec("PRAGMA table_info(members)").toArray().find((row) => row.name === "issue_mail_off_at")).toMatchObject({ type: "TEXT", notnull: 0, dflt_value: null });
    expect(sql.exec("SELECT email, issue_mail_off_at FROM members ORDER BY email").toArray().map((row) => ({ ...row }))).toEqual([
      { email: "ana@example.com", issue_mail_off_at: null },
      { email: "bea@example.com", issue_mail_off_at: null },
    ]);
    const { on, off } = await registry.issueMailReaders("alpha");
    expect(on.map(({ email }) => email)).toEqual(["ana@example.com", "bea@example.com"]);
    expect(off).toBe(0);
    // A start again adds nothing and turns nothing off.
    new TenantRegistry({ storage: alarmStorage(sql) }, {});
    expect(sql.exec("SELECT count(*) AS n FROM members WHERE issue_mail_off_at IS NOT NULL").one().n).toBe(0);
  });

  it("starts a registry made new with no date and no stamp on a later invite", () => {
    const registry = registered();

    expect(dates(registry)).toEqual({ "ana@example.com": null });
  });

  it("is set by a mailed link, in UTC", () => {
    const registry = registered();
    const late = new Date("2026-11-20T23:59:59Z");
    registry.issueSignIn("ana@example.com", "h-1", { now: late });

    registry.redeemSignIn("h-1", "s-1", { now: late });

    expect(dates(registry)).toEqual({ "ana@example.com": "2026-11-20" });
    registry.issueSignIn("ana@example.com", "h-2", { now: new Date("2026-11-21T00:00:00Z"), invitation: true });
    registry.redeemSignIn("h-2", "s-2", { now: new Date("2026-11-21T00:00:01Z") });
    expect(dates(registry)).toEqual({ "ana@example.com": "2026-11-21" });
  });

  it("is set by an invitation's first sign-in, which makes the tenant, and by no other address's", () => {
    const registry = registryObject();
    registry.inviteAddress("dee@example.com", { now: AT });
    registry.inviteAddress("eve@example.com", { now: AT });
    registry.issueSignIn("dee@example.com", "h-dee", { now: AT, invitation: true });

    const made = registry.redeemSignIn("h-dee", "s-dee", { now: later(86_400_000), newId: () => "abcdefghijkl" });

    expect(made).toMatchObject({ tenant: "abcdefghijkl", created: true });
    expect(dates(registry)).toEqual({ "dee@example.com": "2026-11-19" });
  });

  it("is set by an outside account's sign-in, Google's or Claude's alike", () => {
    const registry = registered();
    registry.issueSignIn("ana@example.com", "h-1", { now: AT });
    registry.redeemSignIn("h-1", "s-1", { now: AT, identity: { provider: "google", subject: "g-ana" } });
    sqlOf(registry).exec("UPDATE members SET last_sign_in_on = '2026-01-01'");

    expect(registry.identitySignIn({ provider: "google", subject: "g-ana" }, "s-g", { now: later(86_400_000) })).toMatchObject({ tenant: "alpha" });

    expect(dates(registry)).toEqual({ "ana@example.com": "2026-11-19" });
    sqlOf(registry).exec("UPDATE members SET last_sign_in_on = '2026-01-01'");
    registry.issueSignIn("ana@example.com", "h-2", { now: later(2 * 86_400_000) });
    registry.redeemSignIn("h-2", "s-2", { now: later(2 * 86_400_000), identity: { provider: "claude", subject: "c-ana" } });
    expect(dates(registry)).toEqual({ "ana@example.com": "2026-11-20" });
    sqlOf(registry).exec("UPDATE members SET last_sign_in_on = '2026-01-01'");
    registry.identitySignIn({ provider: "claude", subject: "c-ana" }, "s-c", { now: later(3 * 86_400_000) });
    expect(dates(registry)).toEqual({ "ana@example.com": "2026-11-21" });
  });

  it("is set by no sign-in that opens nothing, and by nothing that is not a sign-in", async () => {
    const registry = registered();
    registry.issueSignIn("ana@example.com", "h-1", { now: AT });
    registry.redeemSignIn("h-1", "s-1", { now: AT });
    const stamp = () => dates(registry);
    sqlOf(registry).exec("UPDATE members SET last_sign_in_on = '2026-01-01'");
    const day = later(5 * 86_400_000);

    // A link asked for and not followed, a link spent twice, an account nobody bound.
    registry.issueSignIn("ana@example.com", "h-2", { now: day });
    expect(registry.redeemSignIn("h-unknown", "s-x", { now: day })).toBeNull();
    expect(registry.identitySignIn({ provider: "google", subject: "nobody" }, "s-y", { now: day })).toBeNull();
    // A session in use, a page's vote token, the MCP endpoint's token and an OAuth connection.
    expect(registry.session("s-1", { now: day })).toMatchObject({ email: "ana@example.com" });
    await registry.voteToken("s-1", { now: day });
    const mcp = "a".repeat(64);
    expect(registry.issueMcpToken("alpha", mcp, { now: day }).refused).toBeUndefined();
    expect(registry.mcpTenant(mcp)).toMatchObject({ tenant: "alpha" });
    registry.connectionStamp("s-1", { now: day });
    // An account link, binding an outside account from a session, and signing out.
    registry.issueAccountLink("alpha", "ana@example.com", "export", "h-a", { now: day });
    registry.redeemAccountLink("h-a", "export", { now: day });
    registry.linkIdentity("s-1", { provider: "google", subject: "g-ana" }, { now: day });
    registry.endSession("s-1");

    expect(stamp()).toEqual({ "ana@example.com": "2026-01-01" });
  });

  describe("the listing of the inactive", () => {
    const TODAY = new Date("2026-12-18T09:00:00Z");
    const list = (registry) => registry.inactiveMembers({ now: TODAY }).map(({ email, stage }) => [email, stage]);
    // Members whose last sign-in is the given date, each its own tenant's.
    function readers(entries) {
      const registry = registryObject();
      entries.forEach(([email, signedIn, created = "2025-01-05T06:00:00+00:00"], i) => {
        registry.register(`t${i}`, { now: AT });
        sqlOf(registry).exec("INSERT INTO members (email, tenant_id, created_at, last_sign_in_on) VALUES (?, ?, ?, ?)", email, `t${i}`, created, signedIn);
      });
      return registry;
    }

    it("reads both numbers from hosted_legal.json", () => {
      expect([LEGAL.inactive_months, LEGAL.inactive_reminder_days]).toEqual([12, 30]);
    });

    it("lists a reader more than inactive_months out, and one within the reminder's days of it, each with tenant and date", () => {
      const registry = readers([
        ["over@example.com", "2025-12-17"],
        ["due@example.com", "2025-12-18"],
        ["soon@example.com", "2026-01-17"],
        ["edge@example.com", "2026-01-18"],
        ["fresh@example.com", "2026-06-01"],
        ["today@example.com", "2026-12-18"],
      ]);

      expect(list(registry)).toEqual([
        ["over@example.com", "overdue"],
        ["due@example.com", "reminder"],
        ["soon@example.com", "reminder"],
      ]);
      expect(registry.inactiveMembers({ now: TODAY })[0]).toEqual({
        email: "over@example.com",
        tenant_id: "t0",
        last_sign_in_on: "2025-12-17",
        counted_from: "2025-12-17",
        due_on: "2026-12-17",
        stage: "overdue",
      });
    });

    it("moves a reader from none to reminder to overdue as the days pass, to the day", () => {
      const registry = readers([["ana@example.com", "2025-12-18"]]);
      const at = (iso) => registry.inactiveMembers({ now: new Date(`${iso}T00:00:00Z`) }).map((row) => row.stage);

      expect([at("2026-11-17"), at("2026-11-18"), at("2026-12-18"), at("2026-12-19")]).toEqual([[], ["reminder"], ["reminder"], ["overdue"]]);
    });

    it("counts a member with no sign-in from its created_at", () => {
      const registry = readers([
        ["never@example.com", null, "2025-12-01T06:00:00+00:00"],
        ["newer@example.com", null, "2026-11-01T06:00:00+00:00"],
        ["nearly@example.com", null, "2025-12-25T06:00:00+00:00"],
      ]);

      expect(registry.inactiveMembers({ now: TODAY }).map(({ email, stage, last_sign_in_on, counted_from }) => [email, stage, last_sign_in_on, counted_from])).toEqual([
        ["never@example.com", "overdue", null, "2025-12-01"],
        ["nearly@example.com", "reminder", null, "2025-12-25"],
      ]);
    });

    it("clamps a month the date's day does not fit and lists the oldest first", () => {
      const registry = readers([
        ["leap@example.com", "2024-02-29"],
        ["old@example.com", "2025-02-01"],
        ["end@example.com", "2025-12-31"],
      ]);

      expect(registry.inactiveMembers({ now: new Date("2026-03-01T00:00:00Z") }).map((row) => [row.email, row.due_on, row.stage])).toEqual([
        ["leap@example.com", "2025-02-28", "overdue"],
        ["old@example.com", "2026-02-01", "overdue"],
      ]);
      expect(registry.inactiveMembers({ now: new Date("2026-12-31T00:00:00Z") }).map((row) => [row.email, row.stage])).toEqual([
        ["leap@example.com", "overdue"],
        ["old@example.com", "overdue"],
        ["end@example.com", "reminder"],
      ]);
    });

    it("changes nothing in the registry", () => {
      const registry = readers([["over@example.com", "2025-01-01"]]);
      const held = () => JSON.stringify(["members", "sessions", "tenants", "invites"].map((table) => sqlOf(registry).exec(`SELECT * FROM ${table}`).toArray()));
      const before = held();

      registry.inactiveMembers({ now: TODAY });

      expect(held()).toBe(before);
    });
  });
});
