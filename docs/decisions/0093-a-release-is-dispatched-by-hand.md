---
status: accepted
date: 2026-12-13
decision-makers: owner
---

# A release is dispatched by hand, and merging to main deploys nothing

## Context and Problem Statement

[ADR-0024](0024-a-push-to-main-releases-and-deploys.md) made every push to `main` release and
deploy production. Merges come several times a day, so production rolls its container just as
often, and no change can reach `main` without going live. The owner decided on 2026-12-13 to
separate the two.

## Considered Options

* A person dispatches the release (chosen)
* Release when a `v*` tag is pushed
* Release on a daily schedule

## Decision Outcome

Chosen option: "a person dispatches the release". It removes a trigger and adds no mechanism.
`.github/workflows/release-image.yml` runs only on `workflow_dispatch`. Its `deploy` input,
default true, its head guard and its called deploy job stay as ADR-0024 describes them.
`ci.yml` still runs `scripts/check.sh` on every push to `main`.

This supersedes ADR-0024's first two points: a push no longer releases or deploys.

### Consequences

* Good, because several merges can go live in one deploy, at a time a person picks.
* Good, because a digest pin now lasts until someone dispatches a release, not until the next
  merge.
* Bad, because a merged change is not live until someone runs
  `gh workflow run release-image.yml --ref main`.

### Confirmation

`tests/test_release_image.py` pins `workflow_dispatch` as the only trigger.
