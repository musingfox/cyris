---
status: accepted
date: 2026-12-07
decision-makers: "the owner"
---

# A hosted tenant's seed count and three snippet lengths have an upper bound

## Context and Problem Statement

[ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md) (its 2026-11-26
update) lets a tenant write `vote_similarity.max_seeds` and the three snippet lengths,
`digest.scoring_snippet_length`, `digest.summarize_snippet_length` and
`digest.filter_snippet_length`, each held to a whole number of 1 or more and no more. The reason
given was that the tenant's monthly AI allowance
([ADR-0038](0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md)) bounds what a long
snippet costs.

The allowance does not bound one run. It is read as a run starts, and the spend is added by the
container when the run ends. So ADR-0038's "at most one run's overshoot, about 0.02 USD" holds
only while a run is the size it is today. A tenant that sets one of these keys to a very large
number makes one run cost far past its allowance, and the operator pays the difference. The
2026-12-06 security review found it (sec-hosted H1). The size of that run was not measured.

## Decision Drivers

* A run's size must be bounded by something other than the allowance, which cannot stop a run
  once it has started.
* A tenant who sets a longer snippet or more seeds than the defaults for a good reason must not
  notice the bound.
* The bound is data a person reads and changes in one place, not a constant in two languages.

## Considered Options

* An upper bound on each of the four keys, in the policy file
* Meter each model call and stop a run that passes its allowance (the model gateway counts spend
  as it happens)
* Take the four keys away from the tenant

## Decision Outcome

Chosen: "an upper bound on each of the four keys, in the policy file". The owner decided it on
2026-12-07. Metering each call is a larger change to the model gateway and is its own card.
Taking the keys away undoes a feature the tenant has had since ADR-0040's update.

The caps are `max_values` in `workers/app/src/hosted_settings_policy.json`, keyed by settings key.
A save above a cap is refused with the catalog message `hosted_settings.refused_whole_number`,
"a whole number from 1 to the cap". The container's own rule (`validate_setting`) is unchanged,
so an operator or a self-hosted install is not capped.

| Key | Default | Cap | Why |
| --- | --- | --- | --- |
| `digest.scoring_snippet_length` | 1000 | 4000 | Four times the default: scoring input per article is the snippet, and the article count is already capped at 400. |
| `digest.summarize_snippet_length` | 1000 | 4000 | As above. |
| `digest.filter_snippet_length` | 500 | 2000 | As above, four times. |
| `vote_similarity.max_seeds` | 200 | 1000 | Five times the default: each seed is one embedding, up to two lists a run. A tenant cannot seed more than it has voted on. |

A cap is a deployment constant, grade A in [architecture.md §5](../architecture.md): the file's
`_comment` carries the reason, and no `cyris.toml` default is added.

### Consequences

* Good, because one run's size for these keys is at most four to five times the default's, so
  ADR-0038's overshoot premise holds again to within that factor.
* Good, because the refusal is the catalog message the other whole-number keys use; the one
  message that only named a lower bound, `hosted_settings.refused_whole_number_min`, no longer
  has a caller and is removed.
* Bad, because a row a tenant saved above a cap before this change is still in its database, and
  the run still reads it. Only the article cap is clamped there (`adapters/hosted.py`). Clamping
  these four the same way is a separate card.
* Bad, because the numbers are chosen from the defaults, not from a measured run. They are the
  owner's to change in the policy file.
