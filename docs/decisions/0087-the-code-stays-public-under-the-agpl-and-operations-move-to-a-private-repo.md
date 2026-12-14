---
status: accepted
date: 2026-12-14
decision-makers: owner
---

# The code stays public under the AGPL, and the owner's operations move to a private repo

## Context and Problem Statement

On 2026-12-11 the owner decided that anyone may self-host Cyris and that the hosted edition is
paid. A split of the repository was meant to serve two aims:

1. what the hosted edition is made of does not leak;
2. the owner's operations leave the product repo.

The repository is public under AGPL-3.0-or-later (`LICENSE`, `README.md` "License") and holds
three kinds of content: the core; the hosted Worker (`wrangler.hosted.toml` sets `main =
"workers/app/src/hosted.js"`) and the Python adapters its runs load; and the operation of the
owner's own deployment, such as resource ids and tenant ids in `wrangler.hosted.toml`, the trial
scripts, the runbook sections of `docs/hosted-tenants.md` and the cost figures in
`docs/hosting-and-cost.md`.

Discussing it on 2026-12-11 and 2026-12-14, the owner settled four points:

* **The business sells convenience.** A reader pays a little so as not to run Cyris
  themselves, even though they could. What is sold is the running service, not the code.
* **Self-hosting has its own cost.** The Cloudflare edition needs the Workers Paid plan, "a
  minimum charge of $5 USD per month for an account"
  (https://developers.cloudflare.com/workers/platform/pricing/); a local install needs no plan
  (`README.md`, "Needs") but a machine to run it on schedule; every edition pays for its own LLM
  use, unless it runs without a model, and for its own upkeep. The hosted edition spreads one
  plan's fee over all its tenants, which a self-hoster cannot do.
* **A license does not stop a rewrite we could act on.** Copyright does not cover "any idea,
  procedure, process, system, method of operation" (17 U.S.C. §102(b)), so a version that takes
  only the method is outside it. A version that an AI model writes from the code may still copy
  its text, but we know no reliable way to detect that, and could not pursue it at this scale.
* **What is published stays published.** Every version so far, the hosted code included, is
  out under the AGPL and in any clone or fork made of it. So is the hosted design, in its ADRs
  and `docs/architecture.md`.

No one but the owner holds copyright in the code written for Cyris: the commit authors on
`main` are the owner and the automated cf-orchestrator, and no outside pull request has been
merged. One is open, #136. Vendored files keep their own terms.

## Decision Drivers

* Keep out of public view what can still be kept out: operating values, who the readers are,
  and business material. Code and design are not among them.
* Move the owner's operations out at the lowest cost that keeps the values above private.
* No refactor, second repository of code, or second image build is paid for before a paid
  feature needs one.
* The owner keeps the right to license the code under other terms later.

## Considered Options

* **Status quo**: one public AGPL repo.
* **A**: the code stays public under the AGPL, and the owner's operations move to a private
  repo.
* **A + B**: A, and the hosted code moves to a directory of the public repo under a
  source-available license, as Bitwarden's `/bitwarden_license` is.
* **A + C**: A, and the hosted code moves to a private repo that the hosted build pulls in.
* **Private repo, public image**: the repository goes private, and self-hosters get only a
  published image.

## Decision Outcome

Chosen option: **A**, because it keeps the owner's values and business material private for the
cost of moving files, and every other option pays a lasting cost to hide or fence off code that
is already public and that a rewrite would get around anyway. Nothing is proprietary under A:
splitting off a paid part is left to the triggers below.

### What stays public

* All code, the hosted Worker's included, under AGPL-3.0-or-later.
* The release workflows and the scripts any operator of an edition would need, such as
  `scripts/hosted.sh`. The test is: would another operator of the hosted edition need it?
* Product design: ADRs, `docs/architecture.md`, `website/`, and how the hosted edition behaves,
  such as what its Worker refuses.
* Values that are public by nature: the product's domain, the hosts a reader visits, the
  addresses a reader writes to or receives mail from, and the names the repository's own
  configuration gives its Workers and containers.
* Values the owner rules public because they open nothing alone: the AI Gateway's id, which
  equals the hosted Worker's name and is useless without the account id and the gateway's
  token, and the rate-limit namespace ids, which are arbitrary integers.

### What may not be public from now on

These go to the private ops repo, and never into the public repo, its issues, its pull requests,
its Actions logs, its releases or its tags:

* identifiers of the owner's resources: account, zone and resource ids, bucket and namespace
  names, and the operator's own hosts;
* who the readers and tenants are, their tenant ids, anything a reader sent, and the operators'
  sign-in identities;
* runbooks for the owner's own deployment: its tenants, its trial accounts, its backups and its
  incidents, with the scripts only that deployment uses;
* business material: pricing before it is announced, cost and revenue figures, and business
  plans and evaluations;
* security findings until they are fixed.

### The owner's deploys stay in the public release workflow

ADR-0095's release workflow keeps deploying the owner's Cloudflare and hosted editions from the
public repo. Every owner value it reads becomes a secret of the `production` or `release`
environment, never a repository or environment variable. GitHub "automatically redacts" secrets
from workflow logs ([Secrets](https://docs.github.com/en/actions/reference/security/secrets)), but
only by exact match, and "automatic redaction is not guaranteed"
([Secure use](https://docs.github.com/en/actions/reference/security/secure-use)). wrangler prints
a config var of 40 characters or more cut to its first 37, which an exact match misses, so the
deploy passes the owner's vars with `--var`, which wrangler prints as "(hidden)".

Today `CLOUDFLARE_ACCOUNT_ID` and `CYRIS_DEPLOYMENT_URL` are repository variables
(`docs/operations.md`, the fork's table), so the 2026-12-13 run's log shows the account id, and
its hosted job's binding table shows the values `wrangler.hosted.toml` holds. Both become
secrets, and the table for forks changes with them. The logs of past runs that show an owner
value are deleted once the switch is done; unlike the history, no sha depends on them.

`wrangler.hosted.toml` keeps its bindings and code settings in public, with placeholders where
the owner's values were: the operator host, the pilot tenant and both buckets. The release
workflow and `scripts/hosted.sh` render it from the environment before they deploy, as the
release already renders a derived file for `cyris-app`, and `scripts/hosted.sh` takes the
operator host from the same environment. `docs/architecture.md` §5 follows that change.

Tuned limits, such as abuse thresholds and AI budgets, stay in code with their reasons (grade A,
`docs/architecture.md` §5): under a convenience business a limit's value is not what is sold.

The ops repo then holds the owner's values, runbooks and business material, but runs no deploy.
The deploys move there when either comes:

* keeping the values as environment secrets becomes hard to manage;
* an edition is deployed to another cloud provider to cut cost.

That move reverses ADR-0095's deploys for the owner, so a new ADR records it.

### Contributions

The repository takes an outside contribution only with a contributor agreement that grants the
owner the right to license it under other terms; a DCO sign-off does not grant that. Without one,
a contribution stays the contributor's under the AGPL: the owner's hosted service could not move
it to B or C without the contributor's consent or its removal, and once it runs modified there,
AGPL §13 obliges the owner to offer the source of the version actually running. Pull requests
from Dependabot and the owner's own automation are not outside contributions. #136 waits for the
agreement, which `CONTRIBUTING.md` will state when it is written.

### The public history is not rebuilt

The values in the history open nothing alone: the operator's routes sit behind Access, and ids
are not credentials (`workers/rss/wrangler.toml`, where a real D1 id is the Deploy button's
default). The clones of a public repository cannot be counted, so a rebuild hides nothing for
sure. And it would break every sha that ADRs, image tags, releases and build records cite, along
with the pull requests and releases themselves. From A on, new values stay out.

### When to decide again

A new ADR revisits the license when one of these comes:

* a paid feature that a self-hoster would unlock, which needs code outside the AGPL: B, with a
  commercial license in its own directory as Bitwarden's is. It is decided before the feature's
  first public commit, since whatever is pushed is AGPL for good;
* a feature whose code must not be seen at all: C, for that feature;
* a third party sells a hosted Cyris and takes readers from it.

Trademark terms are a follow-up: under A the name is the one fence left, and a name is protected
by its mark, not by the code's license (the AGPL lets a licensor decline trademark rights,
§7(e)).

### Consequences

* Good, because the owner's values and business material stop entering the public repo and its
  run logs.
* Good, because nothing in the code changes: no extension point, no move, no second image, no
  second deploy path.
* Good, because self-hosters keep every edition, the Cloudflare one and its Deploy button
  included.
* Bad, because the owner's deploys, approvals and deployment history stay visible in the public
  repo, without their values.
* Bad, because anyone may run the hosted code as a competing service. Only a modified version
  owes its readers its source (AGPL §13).
* Bad, because a self-hoster may enable any hosted feature for free.
* Bad, because outside contributors must sign an agreement first.
* Neutral, because a later move to B or C still works as long as the owner holds all the
  copyright. It needs the refactor B lists below.

### Confirmation

* The public gate holds `wrangler.hosted.toml` to placeholders for the owner's values, as
  `assert_fork_neutral` in `tests/test_worker_route_table.py` holds `wrangler.toml`. It runs on
  every pull request.
* The ops repo keeps one file of the owner's values and an allowlist of the public ones. A
  scheduled job searches the public `main`, the newest release run's log, the release notes and
  the tag messages for the rest, and alerts.
* These stay as they are and are standing exceptions to the search: the history, accepted ADRs,
  `CHANGELOG.md`, and the Deploy button's default D1 id in `workers/rss/wrangler.toml`.
* No repository or environment variable holds an owner value.
* `CONTRIBUTING.md` states the agreement, and no outside pull request is merged without it.

## Pros and Cons of the Options

### Status quo

* Good, because it costs nothing.
* Bad, because operating values, runbooks and cost figures keep entering the public repo and
  its run logs.

### A

* Good, because it costs a move of files, a template for `wrangler.hosted.toml` and a switch of
  variables to secrets.
* Good, because it keeps the owner's values private.
* Bad, because new hosted code is under the AGPL like the old.

### A + B

The license of the directory would be one of these. Each was read at its source on 2026-12-11.

* Elastic License 2.0 (https://www.elastic.co/licensing/elastic-license): anyone may use and
  change the code, but "may not provide the software to third parties as a hosted or managed
  service". It never becomes open source.
* PolyForm Strict 1.0.0 (`PolyForm-Strict-1.0.0.md` in
  github.com/polyformproject/polyform-licenses): use for a noncommercial purpose only, "other
  than distributing the software or making changes". A company has no right to use the
  directory in its business.
* Bitwarden License, Version 1 of 4 September 2020 (`LICENSE_BITWARDEN.txt` in
  github.com/bitwarden/server): use only "for the sole purposes of internal development and
  internal testing", in a non-production environment, and it ends on the licensor's notice
  (§3.1).
* Functional Source License 1.1 (https://fsl.software/FSL-1.1-ALv2.template.md): any use but a
  "Competing Use", and each version becomes Apache 2.0 or MIT after two years.
* Business Source License 1.1 (https://mariadb.com/bsl11/): production use only as an
  Additional Use Grant the licensor writes allows, and open source after four years at most.

For B:

* Good, because new hosted code could not be run as a competing service without a breach.
* Bad, because the core must stop importing hosted code first. Today it imports it in
  `src/cyris/bootstrap.py`, `src/cyris/entrypoints/cli.py`, `src/cyris/entrypoints/tour_pages.py`
  and the newsletter source.
* Bad, because a license does not stop a rewrite, which is the risk the owner cares about.

### A + C

* Good, because new hosted code is not public.
* Bad, because it needs B's refactor, and then two repositories kept in version lock over the
  schema, the migrations and the shared JSON contracts, an image built in two stages, and a
  credential for CI to read the private repo.

### Private repo, public image

* Good, because nothing new is public, at no cost in code.
* Bad, because the Cloudflare edition cannot be self-hosted: the Deploy to Cloudflare button
  needs a public repository ("Repositories must be public",
  https://developers.cloudflare.com/workers/platform/deploy-buttons/), and its Workers are
  source code in any case.
* Bad, because the image holds the Python source (`Dockerfile` copies `src`), so it hides
  little.

## More Information

A is carried out in its own milestones:

* the owner's values become environment secrets, the table for forks in `docs/operations.md`
  follows, and the logs of past runs that show them are deleted;
* `wrangler.hosted.toml` becomes a template rendered at deploy, with the gate test above, and
  `docs/architecture.md` §5 follows;
* the owner's runbooks, cost figures and trial scripts move to the ops repo, and what is already
  in the public tree is swept: `docs/hosting-and-cost.md`, the media bucket in
  `docs/trial-deployment.md` and the operator host in `workers/app/test/hosted_waitlist.test.js`;
* the ops repo's search and allowlist are set up;
* the contributor agreement is written, `CONTRIBUTING.md` states it, and #136 gets its answer;
* a private way to report a vulnerability is opened, since the repository has no `SECURITY.md`
  and GitHub's private vulnerability reporting is off.