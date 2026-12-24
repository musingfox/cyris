---
status: accepted
date: 2026-12-24
decision-makers: "the owner"
---

# An issue's articles are judged an hour before it, and its run asks only about the rest

## Context and Problem Statement

A run judges its articles in batches of 20, one batch after another, because each batch is offered
the topics the batches before it opened
([ADR-0023](0023-votes-go-on-topics-and-the-digest-has-three-layers.md)). Over five production
runs in December 2026 a run took 186 seconds on average, and this filter took 113 of them. Most of
an issue has arrived well before its hour: about 93% of a measured week's articles were in the RSS
buffer an hour ahead.

How can a run spend less time in the filter without a worse issue or a later one?

## Decision Drivers

* The issue's hour never slips. Whatever is done early must be something the run can do without.
* Topics must not split more than they do now.
* A second container must not become a second publisher.

## Considered Options

* Judge what has arrived an hour early, and let the run stand on those verdicts
* Send the filter's batches in parallel
* Send them through the provider's batch API
* Judge what has arrived every hour

## Decision Outcome

Chosen option: "judge what has arrived an hour early, and let the run stand on those verdicts",
because it moves the filter's work out of the run and leaves the run able to do all of it.

* **The run takes the early verdicts as the batch before its first.** It places those articles in
  their topics, offers those topics to its own batches, and asks only about the rest. Votes, holds,
  scoring, summaries and the consolidation stay in the run. With no early pass, one it cannot read,
  or one taken under another model, prompt, setting or build, it judges the whole issue as before.
* **The pass has a container instance of its own**, `prefilter`, and `max_instances` goes from 2 to
  3. A start on a running container does nothing, so on the `run` instance a pass still going at the
  digest hour would cost the issue its start. The pass stops itself after 12 minutes.
* **The verdicts are one row in `early_verdicts`**, in the deployment's database, and the issue's
  run deletes it. The pass stores no article: saving one early would move the time it was first
  seen, and the newsletter queue's deduplication would have to know of it. It writes no state,
  score, topic or run record.

The tick starts the pass for the self-hosted Cloudflare edition. A digest hour and a catch-up come
first, and the tick that starts either starts no pass. A local install can run `cyris prefilter`
by hand. A hosted tenant has none: its runs wait in a queue with a fixed number of slots and a
monthly allowance, which is a decision of its own.

### Consequences

* Good, because in an offline replay of a 146-article issue the run's model stages took 10.5
  seconds instead of 111.6, with 136 articles judged early.
* Good, because grouping was no worse in that replay: over three issues, three times each, pairwise
  precision was 0.827, as in a whole run, and recall 0.750 against 0.628.
* Bad, because the replay left 4 to 10 articles for the run, and a real hour may leave more. What
  production gains is not measured yet.
* Bad, because each issue wakes one more container, for at most 12 minutes.
* Bad, because a pass whose issue never runs has spent its tokens for nothing.
* Neutral: a change to the schedule within the hour before an issue leaves it without a pass, and
  its run judges everything.

### Confirmation

`tests/test_prefilter.py` holds what a run does with and without a usable pass, and that the pass
writes nothing else. `workers/app/test/schedule.test.js` and `workers/app/test/index.test.js` hold
when the pass starts and on which instance; `tests/test_entrypoint.py` holds that its role neither
runs an issue nor syncs votes.

## Pros and Cons of the Options

### Send the filter's batches in parallel

* Good, because it needs no second container and no stored verdicts.
* Bad, because batches no longer see each other's topics: pairwise precision fell from 0.827 to
  0.763 in the same replay.

### Send them through the provider's batch API

* Good, because tokens cost less.
* Bad, because it promises no finishing time, so an issue could be late.

### Judge what has arrived every hour

* Good, because less is left for the run.
* Bad, because it wakes a container ten or more extra times an issue to save about one batch.
