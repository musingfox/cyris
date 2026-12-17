---
status: proposed
date: 2026-12-17
decision-makers: owner
supersedes-in-part: ADR-0102
---

# Changing a language leaves an issue already made in its language

## Context and Problem Statement

ADR-0102 gives the interface its own language. Its unset rule says the interface uses `digest.output_language`. For an issue's own pages the code does something else: with the interface unset, the digest and raw pages use the language stored with that issue (`src/cyris/adapters/output/html_digest.py:106-108`, `:413-415`, `:665`). The owner wants a simpler rule: readers rarely want another language, and a digest should not change because a setting changed.

## Decision

1. Changing `digest.output_language` does not change the content of an issue already made. Published pages and mail already sent stay as they are. Only new issues use the new language.
2. An issue stored with no output language takes the current `digest.output_language`. This is the existing fallback in `issue_language` (`html_digest.py:106-108`), kept as it is.
3. An issue's mail and its Discord message use the language the issue was made in, under the same fallback as rule 2. The interface language does not change them.
4. The interface language applies to pages rendered from now on. When `interface.language` is set, an existing issue's buttons and headings show it at their next render. Its content does not change. When it is unset, an issue's pages use the language stored with that issue.
5. Four paths render an existing issue again, and each uses the current interface language but leaves the content as it is:
   - `cyris regenerate --mode rerender` (`src/cyris/entrypoints/cli.py:625-716`);
   - `_republish_missing` on a normal run, for stored issues the site does not list (`src/cyris/service_layer/run_digest.py:250`);
   - the catch-up that renders a saved issue (`run_digest.py:676`).
   No page offers any of them.
6. `cyris regenerate --mode rerun` runs the language model again over the issue's recorded inputs with the current `digest.output_language` (`run_digest.py:1155`). It is the only path that changes an issue's content language. It is CLI-only, and the owner runs it deliberately.

## Consequences

- No code change is needed: this is what the code does today. `tests/test_issue_wording.py` and `tests/test_ui_language.py` pin the unset and stored-language cases.
- Only ADR-0102's unset sentence for an issue's pages is superseded. Its mail and Discord rule (the issue's language) stays, and this ADR records it.
- A save does not re-render a published page (ADR-0004, `src/cyris/adapters/output/publish.py:207-237`).
