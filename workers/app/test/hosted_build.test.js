import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import { createLocalJWKSet, exportJWK, generateKeyPair, SignJWT } from "jose";
import worker from "../src/hosted.js";
import { handleHostedRequest } from "../src/hosted_router.js";
import { HOSTED_GIT_SHA } from "../src/router.js";
import { REGISTRY_NAME } from "../src/tenant_registry.js";
import { namespace, registryNamespace } from "./sql_storage.js";
import { HOSTS, OPERATOR as OPS, READER as APP } from "./hosts.js";

// GET /hosted/build, what the release's check asks the hosted Worker after a deploy (ADR-0119): the
// commit it was deployed from, whether its registry answers, and how many tenants the registry
// holds, and nothing else of any tenant.

const SHA = "0123456789abcdef0123456789abcdef01234567";
const TEAM = "team.example";
const AUD = "AUD-BUILD";
// The service token the release's check signs in with: its Client ID, which Access signs in as `common_name`.
const CHECK = "release-check.access";
const { privateKey, publicKey } = await generateKeyPair("RS256");
const JWK = { ...(await exportJWK(publicKey)), kid: "k1", alg: "RS256", use: "sig" };
const ACCESS_KEYS = { keySet: createLocalJWKSet({ keys: [JWK] }), issuer: `https://${TEAM}` };
const ENV = { CYRIS_ACCESS_TEAM_DOMAIN: TEAM, CYRIS_ACCESS_AUD: AUD, CYRIS_HOSTED_OPERATORS: CHECK, ...HOSTS };

const accessJwt = (claims = { common_name: CHECK }) =>
  new SignJWT(claims)
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(`https://${TEAM}`)
    .setAudience(AUD)
    .setIssuedAt()
    .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
    .sign(privateKey);

async function ask({ method = "GET", host = OPS, signedIn = true, claims } = {}) {
  const headers = signedIn ? { "Cf-Access-Jwt-Assertion": await accessJwt(claims) } : {};
  return new Request(`https://${host}/hosted/build`, { method, headers });
}

// Deps that answer the registry's tenant count, or throw as a registry that cannot be reached
// does, and log every call made through them.
function buildDeps({ tenants = 2, unreachable = false } = {}) {
  const calls = [];
  const deps = new Proxy(
    {
      accessKeys: ACCESS_KEYS,
      tenantCount: async () => {
        calls.push("tenantCount");
        if (unreachable) throw new Error("Durable Object reset because its code was updated.");
        return tenants;
      },
    },
    {
      get: (target, name) =>
        name in target
          ? target[name]
          : async () => {
              calls.push(name);
              return null;
            },
    },
  );
  return { deps, calls };
}

describe("GET /hosted/build", () => {
  afterEach(() => vi.restoreAllMocks());

  it("answers the deployed commit, that the registry answered, and its tenant count, and nothing more", async () => {
    const { deps, calls } = buildDeps({ tenants: 3 });

    const response = await handleHostedRequest(await ask(), { ...ENV, [HOSTED_GIT_SHA]: SHA }, deps);

    expect(response.status).toBe(200);
    expect(await response.json()).toStrictEqual({ git_sha: SHA, registry_reached: true, tenants: 3 });
    // A count read from the registry, and no access the audit log records: no tenant's data is read.
    expect(calls).toEqual(["tenantCount"]);
  });

  it("answers null for the commit of a deploy that passed none, such as wrangler dev", async () => {
    const { deps } = buildDeps({ tenants: 0 });

    const response = await handleHostedRequest(await ask(), ENV, deps);

    expect(response.status).toBe(200);
    expect(await response.json()).toStrictEqual({ git_sha: null, registry_reached: true, tenants: 0 });
  });

  it("says the registry was not reached, with no count, rather than failing", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const { deps } = buildDeps({ unreachable: true });

    const response = await handleHostedRequest(await ask(), { ...ENV, [HOSTED_GIT_SHA]: SHA }, deps);

    expect(response.status).toBe(200);
    expect(await response.json()).toStrictEqual({ git_sha: SHA, registry_reached: false, tenants: null });
  });

  it("is refused without the Access sign-in, to an identity the operators list does not name, and on the reader host", async () => {
    for (const [request, status] of [
      [await ask({ signedIn: false }), 403],
      [await ask({ claims: { common_name: "someone-else.access" } }), 403],
      [await ask({ claims: { email: "reader@example.com" } }), 403],
      [await ask({ host: APP }), 404],
    ]) {
      const { deps, calls } = buildDeps();
      const response = await handleHostedRequest(request, { ...ENV, [HOSTED_GIT_SHA]: SHA }, deps);
      expect(response.status).toBe(status);
      const body = await response.text();
      expect(body).not.toContain(SHA);
      expect(calls).toEqual([]);
    }
  });

  it("takes GET alone", async () => {
    const { deps, calls } = buildDeps();

    const response = await handleHostedRequest(await ask({ method: "POST" }), ENV, deps);

    expect(response.status).toBe(405);
    expect(calls).toEqual([]);
  });
});

describe("the hosted Worker's GET /hosted/build", () => {
  let bound;

  beforeEach(() => {
    vi.stubGlobal("fetch", async () => Response.json({ keys: [JWK] }));
    bound = { TENANT_DB: namespace(), TENANT_RUN: { getByName: () => ({}) } };
    bound.REGISTRY = registryNamespace(bound);
    Object.assign(env, bound, ENV, { CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.${TEAM}`, [HOSTED_GIT_SHA]: SHA });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    for (const key of Object.keys(env)) delete env[key];
  });

  const signIn = () =>
    new SignJWT({ common_name: CHECK })
      .setProtectedHeader({ alg: "RS256", kid: "k1" })
      .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
      .setAudience(AUD)
      .setIssuedAt()
      .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
      .sign(privateKey);

  it("counts the registry's tenants that are not deleted, and names none of them", async () => {
    const registry = bound.REGISTRY.getByName(REGISTRY_NAME);
    registry.register("alpha");
    registry.register("bravo", { status: "paused" });
    registry.register("charlie");
    await registry.deleteTenant("charlie");

    const response = await worker.fetch(
      new Request(`https://${OPS}/hosted/build`, { headers: { "Cf-Access-Jwt-Assertion": await signIn() } }),
      env,
    );

    expect(response.status).toBe(200);
    const body = await response.text();
    expect(JSON.parse(body)).toStrictEqual({ git_sha: SHA, registry_reached: true, tenants: 2 });
    for (const tenant of ["alpha", "bravo", "charlie"]) expect(body).not.toContain(tenant);
  });
});
