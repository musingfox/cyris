# cyris-promote — the digest's vote queue

The 👍/👎 buttons under each digest item write here, and `cyris` drains the
queue after each of its runs (`adapters/promotions.py`): on Cloudflare that is at the digest
hours and their catch-ups only. A vote is what marks an
article's state as a *human* decision rather than the pipeline's own, which is
also what seeds vote similarity — so this is the one Worker whose writes change
what future digests select.

```
reader clicks 👍 in a published digest
  → cyris-app POST /api/vote (attaches the vote bearer server-side)
       → this Worker: KV promote:<sha256(url)>:<ts>-<random> = {url, vote, digest_date, ts}
  → cyris promote-sync → GET /promotions (sync bearer) → accept/reject in the store
       → POST /ack clears the keys it consumed
```

Every vote is its own key, `promote:<sha256(url)>:<ts>-<random>`, so a reader changing their mind
queues a second entry rather than overwriting the first: a vote cast after a sync listed the queue
is a key that sync's ack does not name, and survives it. `GET /promotions` returns each entry with
its `key`, in the order KV lists them; when a URL has several, the sync applies the last. The
earlier format, `promote:<sha256(url)>` with one key per URL that a re-vote overwrote, may still
sit in the queue after a deploy and is read the same way. `deep` is the vote an older published digest sends when it names
none; those pages only ever meant "I read this properly".

## Endpoints

| Method | Path | Bearer | Purpose |
|--------|------|--------|---------|
| POST | `/promote` | `PROMOTE_VOTE_TOKEN` | Body `{url, vote, digest_date}` — `vote` is `up`, `down` or `deep` (absent means `deep`) |
| GET  | `/promotions` | `PROMOTE_SYNC_TOKEN` | Everything queued (`cyris promote-sync` pulls this) |
| POST | `/ack` | `PROMOTE_SYNC_TOKEN` | Body `{"urls":[...],"keys":[...]}` — with `keys`, drop only those entries (a key not starting `promote:` is ignored); without (an older client), drop the legacy key and every key under each url's prefix |

`url` must be a string that parses as an `http`, `https` or `newsletter:` URL (a newsletter article
with no web link posts the synthetic `newsletter:<id>` one), and `digest_date` absent, null or a
string; neither may hold an unpaired surrogate. Anything else is `400` (`missing url`, `bad url`,
`bad vote`, `bad digest_date`) and queues nothing, because `cyris promote-sync` reads the queue as a
list of promotions and an entry it cannot read is skipped and acknowledged, never applied. The
local server answers the same words (`workers/app/test/vote_cases.json`).

A bearer opens its own routes only, and a route answers 401 to the other. No answer carries a
CORS header: the app Worker and the run call this Worker from servers, never from a page.

## Deploy and rollback

The Worker and the client (in the app's container image) ship separately, and the race is fixed
only once both are live: an older client sends `urls` only, and the Worker then deletes every
entry under each url, a vote cast during its sync included. A newer client against an older Worker
gets no `key` and sends `urls` only.

To roll the Worker back, empty the queue first (or delete the `promote:<sha>:<ts>-<random>` keys):
the older Worker lists the new-format keys but its ack cannot delete them, so each sync would apply
those votes again.


Part of the Cloudflare install; the whole order is in
[docs/install-cloudflare.md](../../docs/install-cloudflare.md#optional-workers). It
works on the Free plan, but votes reach it only through the app Worker, which needs
Workers Paid.

```bash
cd workers/promote
bunx wrangler kv namespace create PROMOTIONS   # → replace the id in wrangler.toml;
                                               #   the committed one is another account's
bunx wrangler deploy
bunx wrangler secret put PROMOTE_VOTE_TOKEN      # openssl rand -hex 32
bunx wrangler secret put PROMOTE_SYNC_TOKEN      # openssl rand -hex 32, another value
```

Then, from the repo root, point the app at it:

```bash
bunx wrangler secret put CYRIS_PROMOTE_WORKER_URL --env-file /dev/null   # https://cyris-promote.<subdomain>.workers.dev
bunx wrangler secret put CYRIS_PROMOTE_VOTE_TOKEN --env-file /dev/null   # same value as PROMOTE_VOTE_TOKEN
bunx wrangler secret put CYRIS_PROMOTE_SYNC_TOKEN --env-file /dev/null   # same value as PROMOTE_SYNC_TOKEN
```

Keep the three values distinct from each other and from `CYRIS_WORKER_TOKEN`, which the rss
and newsletter Workers share. The vote bearer stays server-side: votes go through the app's
same-origin `/api/vote`, which attaches it. To rotate them, run
`scripts/rotate_promote_token.sh` from the repo root
([ADR-0072](../../docs/decisions/0072-a-published-promote-token-is-rotated.md)).

The vote buttons appear for any reader logged in on the app's hostname, whether or
not this Worker is wired. Without `CYRIS_PROMOTE_WORKER_URL` a click is refused with
503, and with the URL but no `CYRIS_PROMOTE_VOTE_TOKEN` the promote Worker answers 401.
Readers following Discord links reach the app's hostname when a custom domain is
attached to `cyris-app`, which each run looks up, or when `CYRIS_PROMOTE_CUSTOM_DOMAIN`
names a hostname, which a domainless deploy needs for its `workers.dev` one; on
`pages.dev` there are no buttons.

The Deploy to Cloudflare button provisions its own KV namespace; set `PROMOTE_VOTE_TOKEN`
and `PROMOTE_SYNC_TOKEN` and the three app secrets afterwards as above.

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/musingfox/cyris/tree/main/workers/promote)
