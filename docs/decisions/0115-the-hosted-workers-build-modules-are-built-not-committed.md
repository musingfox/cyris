---
status: accepted
date: 2026-12-20
decision-makers: "the owner"
---

# The hosted Worker's build modules are built before each run, not committed

## Context and Problem Statement

`scripts/build_shared_settings.py` renders the settings page, the onboarding wizard and the tour's
demo pages per catalog into three JSON modules the hosted Worker imports:
`workers/app/src/shared_settings.build.json`, `shared_fonts.build.json` and `tour.build.json`.
[ADR-0043](0043-one-settings-page-an-edition-locks-a-key.md) made the first one committed, and
[ADR-0093](0093-the-tours-demo-issue-is-drawn-at-build-time-and-served-apart-from-the-readers-data.md)
added the tour's beside it on the same terms. Two pytest tests failed whenever a committed file
differed from what the script builds now.

ADR-0043 gave two reasons for committing:

1. A hosted deploy, vitest and pytest all import the committed file and none rebuilds it, so no run
   depends on another having built it first.
2. A deploy needs no Python.

The templates, `static/` files and catalogs are the files' one source; each build file is a
second copy of them that git holds. The question is whether either reason still holds.

## Decision Drivers

* One source of truth: a change to a template, a static file or a catalog is the whole change.
* Every run that reads a build file reads the one its own commit builds.
* A hosted deploy stays reproducible from the commit alone.

## Considered Options

* A. Keep the three files committed, held to the build by the two staleness tests.
* B. Ignore them in git, and build them before every run that reads them.
* C. Ignore them, and have vitest and pytest each build them at their own start.

## Decision Outcome

Chosen option: B, because neither of ADR-0043's reasons holds any more:

1. **Order.** The build is deterministic. Two runs at the same commit write byte-identical files,
   equal to the committed ones, and CI on Linux builds the same bytes as macOS (measured on
   2026-12-20). So a run that builds first reads exactly what a committed file would have held, and
   `scripts/check.sh` builds them once, after installing dependencies and before lint and tests.
   `just test` does the same before a pytest subset.
2. **No Python at deploy.** `scripts/hosted.sh deploy` already runs `scripts/check.sh`, Python
   included, in its temp worktree of `origin/main` before `wrangler deploy`. Its clean-tree check
   reads the repo's `.gitignore`, which now names the three files. The release workflow's `hosted`
   job gains a `setup-uv` step and runs `scripts/check.sh build` before `wrangler deploy`. The
   `cyris-app` Worker imports none of the three, so its deploy is unchanged.

* `.gitignore` names the three files, and git no longer holds them.
* `vitest.config.js` refuses to start when a file is missing and names `scripts/check.sh build`;
  a pytest run started without `just test` fails on the missing file's path.
* The staleness tests go. `tests/test_build_shared_settings.py` instead holds that the build
  writes every `*.build.json` module the Worker and its tests import, and only those. Every test of
  the files' content stays, run against a fresh build.
* What the build writes does not change. The fonts and the tour stay in files of their own, though
  the size limit that split them no longer applies.

### Consequences

* Good, because a template, static or catalog change is reviewed without hundreds of KB of
  generated diff, and two open pull requests that touch a template no longer conflict in the
  build files.
* Good, because no run can read a build that is stale against its commit when it went through
  `scripts/check.sh` or `just test`. Committing a template change without its rebuild failed
  the gate and the Stop hook again and again.
* Good, because the pre-commit hook's 614,400-byte limit no longer binds. On 2026-12-20,
  `shared_settings.build.json` was 611,423 bytes, 2,977 bytes short of that limit.
* Bad, because vitest, pytest or a probe under `scripts/` run by hand read whatever the last build
  left. `CONTRIBUTING.md` says to run `scripts/check.sh build` first.
* Bad, because the release's `hosted` job installs uv and Python, a few seconds more.

### Confirmation

`git ls-files '*.build.json'` lists nothing. `scripts/check.sh` builds the three files from a
checkout without them and passes. `tests/test_build_shared_settings.py` holds the build's outputs
to the Worker's imports.

## Pros and Cons of the Options

### A. Keep them committed

* Good, because a run needs nothing before it.
* Bad, because the files are a second copy of their sources, kept in step only by a failing test.
* Bad, because the copy reached the size a commit may hold, and it conflicts across parallel
  branches.

### B. Ignore them and build first

* Good, because the sources are the only copy.
* Bad, because a run started outside the gate must build first.

### C. Ignore them and build inside vitest and pytest

* Good, because a test run started by hand would read a fresh build.
* Bad, because the gate runs pytest across parallel workers and drives vitest from pytest, so a
  rebuild there would rewrite the files while other workers read them.
* Bad, because every run, even of one unrelated test, would pay for the build.

## More Information

This supersedes the part of ADR-0043 that commits `shared_settings.build.json` (its *The build*
paragraph and the committed-file check in its *Confirmation*), and the parts of ADR-0093 that keep
the tour's file under the size a commit may hold and count it as a third committed file. Each of
those ADRs carries a banner pointing here, and the rest of each stands.
