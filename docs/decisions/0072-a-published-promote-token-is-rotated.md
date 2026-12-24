---
status: accepted
date: 2026-12-07
decision-makers: ""
---

# The promote tokens are secrets, a published one is rotated, and each route has its own

## Context and Problem Statement

[ADR-0008](0008-worker-bearers-split-by-whether-they-were-published.md) kept `CYRIS_PROMOTE_TOKEN` at
its old value. Every page published before 2026-09-01 carried it in its vote buttons, so ADR-0008
called it "not a secret", and judged that rotating it would only break those buttons. It counted
as good that "a leak of the public `promote` value reaches nothing that can delete or read".

A security review on 2026-12-06 found that this does not hold. The promote Worker checks one bearer
before all three of its routes (`workers/promote/src/index.js`): `POST /promote` queues a vote,
`GET /promotions` reads the queue, and `POST /ack` deletes from it. `cyris promote-sync` applies
every queued vote with a `triaged_at` stamp (`apply_promotions` in
`src/cyris/adapters/promotions.py`). That stamp marks a human decision: `update_states` leaves a
stamped row alone, and only stamped rows seed vote similarity. Whoever copies the value from an old
page can therefore forge votes that train the next digests. They can also read the reader's votes,
or delete them before the run pulls them.

No page has carried a credential since 2026-09-01. Votes go through the app Worker's
`POST /api/vote`, which attaches the token server-side. A new value would stay out of every page.

## Decision Drivers

* The training signal comes only from human actions. A credential that can write it must not be
  readable by anyone who opens an old page.
* A credential should open only the routes its holder calls. The app Worker needs one route, the
  run needs two others, and no browser needs any.
* Rotation has to stay possible without printing a secret or passing one in argv.
* The promote Worker is optional on a Cloudflare deployment, and it deploys outside every
  workflow, so the fix may not add a deploy order or make it required.

## Considered Options

* Keep the published value (ADR-0008)
* Rotate the value
* Rotate the values, split the bearer by route, and send no CORS header
* Rotate the value, and give the promote Worker no public entry

## Decision Outcome

Chosen option: "Rotate the values, split the bearer by route, and send no CORS header", because
rotation closes the published value, the split leaves a leaked value able to do one thing only, and
neither adds a binding or a deploy order. The rule changes from ADR-0008's "a published value is
not a secret, so keep it" to **a value that has been published is rotated, whatever it breaks**.

The promote Worker takes two bearers, each checked by the routes it names
(`workers/promote/src/index.js`):

| Bearer on the promote Worker | On `cyris-app` | Opens | Held by |
|---|---|---|---|
| `PROMOTE_VOTE_TOKEN` | `CYRIS_PROMOTE_VOTE_TOKEN` | `POST /promote` | the app Worker, which attaches it to a signed-in reader's vote |
| `PROMOTE_SYNC_TOKEN` | `CYRIS_PROMOTE_SYNC_TOKEN` | `GET /promotions`, `POST /ack` | the run's container, for `cyris promote-sync` |

A route answers 401 to the other route's bearer and to the old single `PROMOTE_TOKEN`, which no
route reads any more. Each bearer is compared in constant time: the Worker hashes the header it got
and the one it expects, and passes the two digests to `crypto.subtle.timingSafeEqual`, which needs
equal lengths
([Cloudflare: Using timingSafeEqual](https://developers.cloudflare.com/workers/examples/protect-against-timing-attacks/)).
The vote bearer is a grade-C name only the app Worker reads, so it carries a
`grade C` note beside it in `router.js` and stays out of `SECRETS`; the container is handed
only the sync bearer. A leaked vote bearer can still forge votes, but it can no longer read or
delete the queue. A leaked sync bearer can read and delete the queue, but it can no longer queue a
vote, which is the write that trains the next digests.

The Worker sends no `Access-Control-*` header and no longer answers `OPTIONS`. The star was
there for the pages published before 2026-09-01, whose buttons called the Worker from the reader's
browser with the baked-in value. No page has done so since, and with the value rotated those
buttons are refused anyway. Both callers are servers, which CORS does not apply to.

`scripts/rotate_promote_token.sh` does the rotation. It makes one new vote value and one new sync
value, and puts each as the promote Worker's secret and the app Worker's, on stdin. It prints
neither, and it reads and writes no `.env`. Its `check-old` mode asks for the old single value and
passes only when all three routes answer it 401. A 401 alone could come from any server, so it
first asks an unknown route without a token and goes on only on the promote Worker's own 404.
The owner runs it. The script sets the secrets
itself, so no workflow and no release is involved. Deleting the two stale secrets, `PROMOTE_TOKEN`
and `CYRIS_PROMOTE_TOKEN`, is a step it prints, because `wrangler secret delete` asks to confirm.

The rest of ADR-0008 stands unchanged:

* `rss` and `newsletter` share `CYRIS_WORKER_TOKEN`.
* `promote` keeps its own bearers apart from it. They can be rotated alone, and a value shared with
  it was published once with it (2026-08-30).
* `CYRIS_D1_API_TOKEN` stays deleted.
* `CLOUDFLARE_EMBEDDING_API_TOKEN` stays separate, because it is a different permission.

### Consequences

* Good, because the value printed on old pages opens nothing once a deployment has rotated.
* Good, because nobody holds the new values: the app attaches the vote bearer, and the container
  starts with the app's sync secret.
* Good, because one leaked bearer no longer reaches all three routes.
* Bad, because the vote buttons on pages published before 2026-09-01 send the old value straight
  to the promote Worker, so from the rotation on every vote cast there is refused.
* Bad, because a deployment now keeps four promote secrets in step by hand, and the rotation is a
  manual step. A deployment that published pages before 2026-09-01 and has not run the script is
  still exposed.
* Bad, because the order matters. The app deploys on a push to main and the promote Worker deploys
  by hand, so between the first deploy and the script's last put, votes or the run's pull are
  refused. Votes already queued stay in the KV and are pulled once the sync bearer matches.
* Neutral, because the promote Worker still answers on a public URL, guarded by a bearer alone.

### Confirmation

* `workers/app/test/promote_worker.test.js` holds that each route takes its own bearer and refuses
  the other's, that the old single `PROMOTE_TOKEN` opens nothing, that an unset secret takes no
  `Bearer undefined`, that a bearer is compared with `timingSafeEqual` over digests, and that no
  answer carries an `Access-Control-*` header.
* `workers/app/test/vote_contract.test.js` runs the app Worker's `/api/vote` over the real promote
  Worker with the vote bearer, and `tests/test_e2e_digest.py` runs `cyris run` through
  `promote-sync` with the sync bearer.
* `tests/test_html_digest.py::test_no_template_reaches_for_a_credential` holds that no template
  reaches for a credential, as it did for ADR-0008.
* `tests/test_rotate_promote_token.py` holds what the script promises: a fresh vote value and a
  fresh sync value reach both Workers on stdin and nowhere else, wrangler is run with
  `--env-file /dev/null`, and `check-old` passes only against a server that answers as the promote
  Worker and refuses the value on every route.
* After a rotation, `scripts/rotate_promote_token.sh check-old` with the old value prints `PASS`,
  and a vote on the latest digest is accepted.

## Pros and Cons of the Options

### Keep the published value (ADR-0008)

* Good, because the old pages' vote buttons keep working.
* Bad, because anyone can forge, read or delete the votes that mark human decisions.

### Rotate the value

* Good, because it closes the hole with a secret change and no code change.
* Bad, because one value still opens all three routes, so a second leak is as bad as the first.
* Bad, because it breaks the old pages' vote buttons.

### Rotate the values, split the bearer by route, and send no CORS header

* Good, because the app Worker and the run each hold the one bearer their calls need.
* Good, because it adds no binding, so the promote Worker stays optional and nothing deploys in a
  set order.
* Bad, because the promote Worker still answers on a public URL.

### Rotate the value, and give the promote Worker no public entry

The owner weighed it on 2026-12-07 and chose the split above instead, because two facts collide
with it:

* A service binding from `cyris-app` to `cyris-promote` makes the app's deploy fail wherever
  `cyris-promote` does not exist yet
  ([Cloudflare: Service bindings, Deployment](https://developers.cloudflare.com/workers/runtime-apis/bindings/service-bindings/)).
  The promote Worker is optional on a Cloudflare deployment: the app's Deploy to Cloudflare form
  marks `CYRIS_PROMOTE_WORKER_URL` optional. A binding would make it required, and would set a
  deploy order.
* Only `POST /promote` comes from the app Worker. `GET /promotions` and `POST /ack` come from
  `cyris promote-sync` inside the container, over the promote Worker's public URL. The container
  would have to reach the promote Worker through the app Worker instead, as a hosted tenant's run
  reaches its database (`interceptOutboundHttp` in `workers/app/src/hosted_container.js`).

A local install takes votes itself
([ADR-0044](0044-a-local-install-takes-votes.md)), and a hosted tenant's votes are queued by the
hosted Worker ([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md)).
Neither uses the promote Worker, so neither is touched by any of these options. The promote Worker
deploys outside every workflow, so any change to it is live only after the owner deploys it.

## More Information

* Supersedes [ADR-0008](0008-worker-bearers-split-by-whether-they-were-published.md).
* The review is the 2026-12-06 security review of the Cloudflare deployment, finding H1.
* The current list of grade-C variables is `SECRETS` in `workers/app/src/index.js` and
  `.env.example`, which `tests/test_deploy_inputs.py` holds in step.
