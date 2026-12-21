---
status: accepted
date: 2026-12-13
decision-makers: owner
---

# One release workflow picks what a commit reaches

> Superseded in part by [ADR-0119](0119-the-hosted-worker-deploys-only-from-the-release-workflow.md) (2026-12-21): `scripts/hosted.sh deploy` is gone, each deploying job reads the head again after approval, and the hosted deploy asks production what it runs.
>
> Superseded in part by [ADR-0120](0120-a-release-publishes-no-public-image.md) (2026-12-21): `publish` creates the tag and the GitHub Release and pushes no image to `ghcr.io`.

## Context and Problem Statement

After [ADR-0094](0094-a-release-is-dispatched-by-hand.md) a person dispatches the release, but it
reaches only the self-hosted cloud Worker. The hosted Worker deploys from the owner's machine, and
a local install builds its own image from source. The owner asked on 2026-12-13 for one place to
choose what to ship, after Bitwarden's way: merging only tests, and a person releases.

## Considered Options

* One dispatched workflow with a choice per target (chosen)
* One workflow each for publishing and deploying, as Bitwarden has
* The hosted Worker stays on `scripts/hosted.sh deploy` alone

## Decision Outcome

Chosen option: "one dispatched workflow with a choice per target", because one maintainer should
not start two runs to ship one commit.

`release-image.yml` checks the commit and records its Cloudflare image on every run, then:

* `deploy` (default on) deploys `cyris-app`.
* `hosted` (default off) deploys `cyris-hosted`.
* `publish` (default off) pushes `ghcr.io/<repository>:<version>` and `:latest` for amd64 and
  arm64, and creates the GitHub Release `v<version>`. The version is the one in `pyproject.toml`,
  and a released version is never written again. The image is built from the checked commit,
  not copied from a tested release branch as Bitwarden's is: cyris keeps no `rc` branch.

Both deploys run in the `production` environment, which only `main` may use and which waits for
the owner's approval. The image push uses the `release` environment, `main` only. `main` refuses
deletion and force pushes, and takes a commit only once `lint-test` passed it.

This reverses "no workflow deploys the hosted Worker". `scripts/hosted.sh deploy` stays.

### Consequences

* Good, because every release of the three targets comes from a checked commit on `main`.
* Bad, because a token that can deploy the hosted Worker now lives in a public repository's
  secrets, on the same Cloudflare account as production.
* Bad, because the approval stops an accident, not a program holding the owner's GitHub login,
  which can approve.
* Neutral, because which permissions the hosted token needs is unverified until a hosted deploy
  from the workflow succeeds.

### Confirmation

`tests/test_release_image.py` pins the inputs and each job's condition.
`tests/test_hosted_config.py` pins that only the approved job deploys the hosted Worker.
