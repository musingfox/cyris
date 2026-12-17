---
status: proposed
date: 2026-12-17
decision-makers: owner
supersedes-in-part: ADR-0102
---

# Changing a language does not change an issue that is already made

## Context and Problem Statement

ADR-0102 gives the interface its own language. Its unset rule says the interface uses `digest.output_language`. The code does not do that for an issue's own pages: with the interface unset, the digest and raw pages of an issue use the language stored with that issue (`src/cyris/adapters/output/html_digest.py:106-108`, `:413-415`, `:665`). The owner's view is simpler than the ADR's split: readers rarely want a different language, and a digest should not change because a setting changed.

## Decision

1. Changing `digest.output_language` or `interface.language` does not change an issue that is already made. Published pages and mail already sent stay as they are. Only new issues use the new language.
2. An issue's mail and its Discord message always use the language the issue was made in. The interface language does not change them.
3. The interface language applies to the pages rendered from now on: settings, deployment pages, and the buttons and notices of an issue's pages when it is set. When it is unset, an issue's pages use the language stored with that issue.
4. The only path that renders existing issues again is the CLI command `cyris regenerate` (`src/cyris/entrypoints/cli.py:625-716`). No page offers it.

## Consequences

- No code change is needed: the behaviour above is what the code does today, and `tests/test_issue_wording.py` and `tests/test_ui_language.py` already pin the unset case.
- Only ADR-0102's unset sentence for an issue's pages is superseded. Its mail and Discord rule (the issue's language) stays as it is, so this ADR records that rule rather than changing it.
- Published pages are not re-rendered by a save (ADR-0004, `src/cyris/adapters/output/publish.py:207-237`).
