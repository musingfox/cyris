---
status: accepted
date: 2026-12-31
decision-makers: "the owner"
---

# The hosted wizard's ways screen offers an OPML import as a third way

## Context and Problem Statement

The hosted wizard's sources step opens on two ways: the reader's AI tool, then picking from
Cyris's list ([ADR-0097](0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md)).
The feeds screen, inside the second way, can import the OPML file another RSS reader exports. A
reader who comes from such a reader has to choose `Pick them myself` and pass the topics screen
before that import shows, though they have nothing to pick from a list.

## Decision Drivers

* A reader who brings their sources from another RSS reader should see that at the first choice.
* The AI tool stays the first way offered (ADR-0097).
* One import, so the ways screen and the feeds screen cannot take the same file differently.

## Considered Options

* A third way on the ways screen that imports an OPML file
* Keep the import on the feeds screen alone

## Decision Outcome

Chosen option: the first, the owner's of 2026-12-31.

* The hosted sources step has three ways, in this order: the AI tool's, picking from the list, and
  importing from another reader.
* The third way opens the file picker in the same press. A chosen file shows the feeds screen and
  runs the import that screen's own `Import OPML` button runs; that button stays.
* It is offered only where that import works, so not where the server offers no list or the list
  cannot be read.
* The self-hosted wizard, which has no ways screen, is unchanged.

This supersedes in part ADR-0097: its "two ways" alone. The AI tool first, and the rest of that
record, stand.

### Consequences

* Good, because a reader with an OPML file reaches the import from the step's first screen: one press, then the file.
* Bad, because the screen asks the reader to weigh three choices rather than two.
* Neutral, because an import left waiting for the reader's AI tool still takes that way's place,
  and the other two stay.

### Confirmation

The onboarding probe (`scripts/onboarding_probe.py`) holds the three ways, their order and equal
size (`hosted-sources-opens-on-three-equal-ways`, `agent-way-first`), the picker opened by the press
(`import-way-opens-the-picker-in-its-own-press`), the import on the feeds screen
(`import-way-imports-on-the-feeds-screen`), and where the third way is not offered
(`import-way-is-not-offered-without-a-list`, `import-way-is-not-offered-when-the-list-fails`,
`a-local-feeds-step-has-no-import-way`).

## Pros and Cons of the Options

### A third way on the ways screen

* Good, because the reader with a file does not pass screens that are no use to them.
* Bad, because the list must have loaded before the way can be shown, so it appears a moment after
  the other two.

### Keep the import on the feeds screen alone

* Good, because the first choice stays between two ways.
* Bad, because a reader has to know the import sits under picking from the list.
