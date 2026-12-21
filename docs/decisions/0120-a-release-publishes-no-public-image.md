---
status: accepted
date: 2026-12-21
decision-makers: the owner
---

# A release publishes no public image

## Context and Problem Statement

[ADR-0095](0095-one-release-workflow-picks-what-a-commit-reaches.md) gave the release workflow a
`publish` choice: push `ghcr.io/<repository>:<version>` and `:latest` for amd64 and arm64, and
create the GitHub Release `v<version>`. No install takes that image. A local install builds its
own (`docker-compose.yml`, `build: .`) or runs from source with `uv`; the Cloudflare edition
builds from `./Dockerfile` through `wrangler deploy` or the Deploy to Cloudflare button, and
`ghcr.io` is not among the registries Cloudflare Containers pull from (Cloudflare's registry, Docker
Hub, Amazon ECR and Google Artifact Registry); the hosted Worker is the owner's. The choice ran
once, and failed because `v0.5.0` was already released.

## Considered Options

* Keep the version, the git tag and the GitHub Release; drop the image (chosen)
* Drop the version and the Release too, and identify a deployment by its commit alone
* Keep everything, and publish on a cadence

## Decision Outcome

Chosen option: keep the version, the tag and the Release, drop the image, because a self-hoster
gets a point to upgrade to and the changelog a place to land, while no one pulls the image.

* `publish` claims the tag `v<version>` from `pyproject.toml` and creates the GitHub Release.
  It builds and pushes nothing, and the job no longer holds `packages: write`.
* When the version moves, and whether the project ever ships a prebuilt image, is not decided here.

### Consequences

* Good, because a publish no longer builds two architectures under emulation for no consumer, and
  the job's token can no longer write packages.
* Bad, because a local install that wants no build step has none; it builds, as it does today.
* Neutral: deploys are untouched; they still identify an image by its commit.

### Confirmation

`tests/test_release_image.py` pins that the publish job pushes no image and holds no
`packages` permission.
