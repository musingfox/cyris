const VOTES = new Set(["up", "down", "deep"]);
// A page posts the article's own URL, and a newsletter article with no web link has only the
// synthetic `newsletter:<id>` one (src/cyris/adapters/fetch/newsletter.py), so that scheme is a
// real vote's. The Python side holds the same list (`PROMOTE_URL_SCHEMES`, adapters/promotions.py).
const URL_SCHEMES = new Set(["http:", "https:", "newsletter:"]);
// A lone surrogate cannot be encoded as UTF-8; the run's acknowledgement would not survive it.
const LONE_SURROGATE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/;

// Whether the run's sync (`pull_promotions`) could not read this body's url. An entry it cannot
// read is skipped and acknowledged, never applied, so the vote is refused here, where the page can
// say so, rather than queued to be lost. The local server answers the same words (`url_refusal`,
// src/cyris/adapters/promotions.py).
function badUrl(url) {
  if (typeof url !== "string" || LONE_SURROGATE.test(url)) return true;
  try {
    // The parser itself refuses an http(s) URL with no host.
    return !URL_SCHEMES.has(new URL(url).protocol);
  } catch {
    return true;
  }
}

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
      if (body?.url == null || body.url === "") return json({ error: "missing url" }, 400);
      if (badUrl(body.url)) return json({ error: "bad url" }, 400);
      // Older published digests send no vote; they only ever meant "deep read".
      const vote = body.vote ?? "deep";
      if (!VOTES.has(vote)) return json({ error: "bad vote" }, 400);
      const date = body.digest_date;
      if (date != null && (typeof date !== "string" || LONE_SURROGATE.test(date))) {
        return json({ error: "bad digest_date" }, 400);
      }
      // One key per vote, so a sync's ack (by key) never deletes a re-vote cast after its list.
      // The ts leads the suffix so KV lists a URL's votes oldest first; the random part keeps two
      // votes in one millisecond apart.
      const ts = new Date().toISOString();
      const salt = [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, "0")).join("");
      const key = `promote:${await sha256(body.url)}:${ts}-${salt}`;
      await env.PROMOTIONS.put(
        key,
        JSON.stringify({
          url: body.url,
          vote,
          digest_date: body.digest_date ?? null,
          ts,
        })
      );
      return json({ ok: true });
    }

    if (request.method === "GET" && pathname === "/promotions") {
      if (await refuses(env.PROMOTE_SYNC_TOKEN)) return json({ error: "unauthorized" }, 401);
      const list = await env.PROMOTIONS.list({ prefix: "promote:" });
      // Each entry carries its key, which `/ack` deletes by; KV's listing order is kept.
      const items = await Promise.all(
        list.keys.map(async ({ name }) => {
          const item = JSON.parse(await env.PROMOTIONS.get(name));
          return item && typeof item === "object" ? { ...item, key: name } : item;
        })
      );
      return json(items.filter(Boolean));
    }

    if (request.method === "POST" && pathname === "/ack") {
      if (await refuses(env.PROMOTE_SYNC_TOKEN)) return json({ error: "unauthorized" }, 401);
      const body = await request.json().catch(() => null);
      if (!Array.isArray(body?.urls)) return json({ error: "missing urls" }, 400);
      if (body.keys != null) {
        // A client that names the keys it consumed: only those go, so a vote cast after its list
        // stays. Only a queue key is deleted.
        if (!Array.isArray(body.keys)) return json({ error: "bad keys" }, 400);
        await Promise.all(
          body.keys.filter((k) => typeof k === "string" && k.startsWith("promote:")).map((k) => env.PROMOTIONS.delete(k))
        );
        return json({ ok: true });
      }
      // An older client names urls only: the legacy key and every key under the url's prefix go.
      await Promise.all(
        body.urls.map(async (u) => {
          const prefix = `promote:${await sha256(u)}`;
          await env.PROMOTIONS.delete(prefix);
          const { keys } = await env.PROMOTIONS.list({ prefix: `${prefix}:` });
          await Promise.all(keys.map(({ name }) => env.PROMOTIONS.delete(name)));
        })
      );
      return json({ ok: true });
    }

    return json({ error: "not found" }, 404);
  },
};
