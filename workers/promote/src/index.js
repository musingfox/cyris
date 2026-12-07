const VOTES = new Set(["up", "down", "deep"]);

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const digestOf = (text) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));

async function sha256(text) {
  return [...new Uint8Array(await digestOf(text))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    const auth = request.headers.get("Authorization");
    // An unset secret would otherwise accept the literal header "Bearer undefined".
    // timingSafeEqual throws on unequal lengths, so it compares digests: neither the secret's
    // length nor how much of it matched shows in the timing.
    const refuses = async (token) =>
      !token || !crypto.subtle.timingSafeEqual(await digestOf(auth ?? ""), await digestOf(`Bearer ${token}`));

    if (request.method === "POST" && pathname === "/promote") {
      // The app Worker's vote bearer opens this route only; no browser calls it (ADR-0072).
      if (await refuses(env.PROMOTE_VOTE_TOKEN)) return json({ error: "unauthorized" }, 401);
      const body = await request.json().catch(() => null);
      if (!body?.url) return json({ error: "missing url" }, 400);
      // Older published digests send no vote; they only ever meant "deep read".
      const vote = body.vote ?? "deep";
      if (!VOTES.has(vote)) return json({ error: "bad vote" }, 400);
      // Same key per URL, so a re-vote overwrites the previous one.
      const key = `promote:${await sha256(body.url)}`;
      await env.PROMOTIONS.put(
        key,
        JSON.stringify({
          url: body.url,
          vote,
          digest_date: body.digest_date ?? null,
          ts: new Date().toISOString(),
        })
      );
      return json({ ok: true });
    }

    if (request.method === "GET" && pathname === "/promotions") {
      if (await refuses(env.PROMOTE_SYNC_TOKEN)) return json({ error: "unauthorized" }, 401);
      const list = await env.PROMOTIONS.list({ prefix: "promote:" });
      const items = await Promise.all(
        list.keys.map(async ({ name }) => JSON.parse(await env.PROMOTIONS.get(name)))
      );
      return json(items.filter(Boolean));
    }

    if (request.method === "POST" && pathname === "/ack") {
      if (await refuses(env.PROMOTE_SYNC_TOKEN)) return json({ error: "unauthorized" }, 401);
      const body = await request.json().catch(() => null);
      if (!Array.isArray(body?.urls)) return json({ error: "missing urls" }, 400);
      await Promise.all(body.urls.map(async (u) => env.PROMOTIONS.delete(`promote:${await sha256(u)}`)));
      return json({ ok: true });
    }

    return json({ error: "not found" }, 404);
  },
};
