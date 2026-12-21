---
status: accepted
date: 2026-12-21
decision-makers: "the owner"
---

# The hosted Worker deploys only from the release workflow, which then asks production what it runs

## Context and Problem Statement

The release workflow deploys the hosted Worker when asked
([ADR-0095](0095-one-release-workflow-picks-what-a-commit-reaches.md)), and `scripts/hosted.sh
deploy` does the same from the operator's machine. Neither looks at production afterwards: a green
deploy means only that wrangler exited zero. The app Worker's deploy does look: it fails unless
production names the commit it was given.

Three things have gone wrong or nearly so.

* A deploy from a stale checkout put the template's placeholder values live. Nothing noticed until
  a person did.
* The workflow reads "is this commit still the head of main" before the owner approves the
  deploy. Approval has waited more than an hour and a half, so the answer can be stale by the time
  it is used, and an older commit can replace a newer one.
* The script takes no part in the workflow's queue, so the two paths can cross.

## Decision Drivers

* One maintainer: every step a person must remember is a step that will be missed.
* A deploy is done when production answers as the new commit, not when the upload ended.
* A smoke test is not an end-to-end test. The end-to-end tests run every edition whole against
  fakes, before a merge. A smoke test asks the real, deployed system, after a deploy. What this
  decision adds is the least of that, a look; a run made on production after each deploy is its
  own, later decision.

## Considered Options

* A. One path, the workflow; the head read again after approval; a look at production after
* B. Keep both paths and add the checks to each
* C. Verify the commit only

## Decision Outcome

Chosen option: A.

* **One path.** `scripts/hosted.sh deploy` goes; the script names the workflow instead. This
  supersedes ADR-0095 where it kept the script "for a deploy CI cannot make".
* **The head is read after approval.** Each deploying job reads the ref's head as its first step,
  once the owner has approved, and stops with a notice when its commit is no longer the head. A
  deploy a person dispatches to `deploy.yml` directly, to pin a digest or to try a commit's own
  image again, is not held to it: that person chose the commit.
* **The Worker says what it is.** The hosted Worker answers its commit on a route of the operator
  host, as the app Worker does at `/api/build`.
* **The look at production**, after the deploy, in the same job, with no mock:
  1. the operator host names the deployed commit;
  2. the same answer says the registry was reached and holds at least one tenant, read as a count
     and nothing more, so no tenant's content or address leaves production;
  3. the reader host serves its sign-in page.
  Any of the three failing turns the job red. Nothing is rolled back by itself: the owner decides.
* **No run is started yet.** A smoke run, one small issue made on production after each deploy
  without touching a real tenant, is wanted and is a later change with its own decision.

### Consequences

* Good, because a deploy that left placeholders live, or the wrong commit, is red within minutes.
* Good, because an approval given late can no longer bring an older commit back.
* Bad, because a deploy now needs GitHub Actions: with it down there is no deploy but wrangler by
  hand, with no gate.
* Bad, because until the smoke run exists no container is started, so an image that cannot boot
  is found by the next scheduled run, not by the deploy.

### Confirmation

A dispatch with `hosted=true` prints the commit production reports and is green; with the route
answering another commit the job is red. A run approved after main has moved stops with the notice
and deploys nothing. `scripts/hosted.sh deploy` prints where to go and exits non-zero.

## Pros and Cons of the Options

### B. Keep both paths and add the checks to each

* Bad, because the checks are then written twice, and the two paths still do not share a queue.

### C. Verify the commit only

* Bad, because the commit can be right while the deploy's own values are wrong: the placeholders
  that went live were on the right commit's code.
