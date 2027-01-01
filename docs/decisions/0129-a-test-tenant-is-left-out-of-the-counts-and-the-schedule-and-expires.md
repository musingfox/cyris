---
status: accepted
date: 2027-01-01
decision-makers: "the owner"
---

# A test tenant is left out of the counts and the schedule, and expires after 24 hours

## Context and Problem Statement

[ADR-0128](0128-the-operator-is-handed-a-test-readers-sign-in-link.md) gave the operator a test
reader, marked in the registry's `test_accounts`, and left its tenant an ordinary one: it took a
place under the sign-up cap, stood in the dashboard's figures, cost a poll and a run every day, and
stayed until someone deleted it by hand. In the first real use no route said which tenant a test
address had made, so the operator had to read real tenants' member lists to find the one to delete.
What does a test tenant count for, and how does it go away?

## Decision Drivers

* Testing must not use up the places readers sign up for, or move the figures the operator reads.
* A test must cost nothing once it is over, with no step to remember.
* A test still needs to run a digest.
* The operator finds a test tenant without reading a reader's data.
* No existing table changes.

## Considered Options

* Leave the marked tenants out, and have the hourly tick delete them after 24 hours
* Keep them ordinary and delete them by hand, with a route that lists them
* Keep running their schedule and leave them out of the figures alone

## Decision Outcome

Chosen option: "Leave the marked tenants out, and have the hourly tick delete them after 24 hours"
(the owner's decision of 2027-01-01). A test tenant is the `tenant_id` of a `test_accounts` row and
a test address its `email`. That table alone decides, never the address's domain.

* It takes no place under the sign-up cap. `GET /hosted/build` still counts it, since that number
  says only that the registry answers with its tenants.
* The dashboard's figures, and the totals its page sums, hold no test tenant or address, deleted
  ones included. Its tables of tenants still list them, marked, so they can be seen.
* The tick neither polls it nor queues a scheduled or catch-up run, and the daily check expects no
  issue of it. Skipping only the figures would still spend a model call and a container on an issue
  nobody reads, and a missed one would alert. A test starts its own run, from the onboarding's first
  issue or the operator's `run` route, which is queued as any other.
* No issue mail is sent or claimed for it, and the first-issue page promises none: its address takes
  no mail.
* Past 24 hours after the account was made, the tick deletes its tenant as a reader's due deletion
  is done, the access recorded in the audit log first
  ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)), and an
  address that never signed in loses its invitation, links and mark. A tenant with a run starting or
  running waits for a later tick. A day is far past any test's run and short enough that test
  tenants do not pile up. The mark of a deleted tenant stays, as ADR-0128 says.
* `GET /hosted/test-accounts` lists them, and `scripts/hosted.sh check` skips them.

Left in on purpose: the AI spend report, which is the account of what was spent, test runs included;
the daily backup and the reading copy, which take every tenant; and the audit log.

This supersedes in part ADR-0128's consequence that a test tenant is for now an ordinary one, and
[ADR-0111](0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md)'s count of
every tenant that is not deleted, whoever made it, against the cap.

### Consequences

* Good, because a test leaves nothing behind that anyone has to remove.
* Good, because no table gains a column.
* Bad, because a test tenant cannot exercise the schedule or the issue mail on a deployment.
* Bad, because anything kept longer than a day for a test is lost.

### Confirmation

The Worker's tests hold the cap, the figures and totals, the tick, the daily check, the issue mail,
the first-issue page, the expiry and the list.

## Pros and Cons of the Options

### Delete them by hand, with a route that lists them

* Good, because the tick gains no deletion.
* Bad, because every test leaves a tenant that is polled and run each day until someone remembers it.

### Run their schedule and leave them out of the figures alone

* Good, because a scheduled issue could be tested on a deployment.
* Bad, because every test tenant then costs a daily run, and a failed one alerts the operator.
