# CLAUDE.md

Guidance for coding agents working in this repository. `AGENTS.md` is a symlink to this
file, so a tool that looks for either name reads the same document.

## Project Overview

Cyris is an AI-powered information digest agent. It fetches articles from RSS feeds and newsletters, processes them through an LLM (Anthropic, Gemini, OpenAI, Cloudflare Workers AI or Cloudflare AI Gateway, or none for plain excerpts) with lane-based filtering/summarization, and publishes an HTML digest. One codebase serves three editions:

- **Cloudflare** (`wrangler.toml`): the Worker `cyris-app` (`workers/app/src/index.js`) in front of a Cloudflare Container, state in D1, the digest on Cloudflare Pages. A fork deploys its own.
- **Local**: `uv` or `docker compose` on one SQLite file, the digest served by `cyris triage-ui`.
- **Hosted** (`wrangler.hosted.toml`): the multi-tenant Worker `cyris-hosted` (`workers/app/src/hosted.js`), each tenant in its own SQLite Durable Object. What it is: `docs/architecture.md` §6, *Hosted mode is a separate Worker*; how it is run: `docs/hosted-tenants.md`.

## Commands

Setup, the gate and test subsets are in `CONTRIBUTING.md`. Run `scripts/check.sh` before you
push: `main` takes a commit only once CI's `lint-test` passed it. Merging to
`main` deploys nothing. The app Worker deploys through a workflow that a person dispatches
(`gh workflow run "Release container image" --ref main`, ADR 0094), after the release's own
`scripts/check.sh` passes. The same workflow is the one path that deploys the hosted Worker (`-f hosted=true`, ADR-0119):
each deploying job reads the ref's head again once approved, and the hosted job then asks
production for the commit it runs. `scripts/hosted.sh deploy` only names the workflow. The
`rss`, `promote` and `newsletter` Workers and the website (`website/`, `bun run deploy:website`)
deploy outside any workflow, with no gate. A merged change is not live until someone deploys it.

### Cloudflare CLI

- `dev`, `deploy` and `containers push` stay on Wrangler: the Deploy to Cloudflare button reads
  only a Wrangler configuration file, so `wrangler.toml` remains the project config. Never run
  `cf dev`, `cf build` or `cf deploy` here; without a `cloudflare.config.ts` they write a new
  config that ignores `wrangler.toml` and rewrite the `deploy` script in `package.json`.
- Use `cf` to read deployed state and account resources (deployments, logs, D1, Access, AI
  Gateway). Run it from a directory without a `.env`, such as `workers/`: in the root, `cf`
  takes `CLOUDFLARE_API_TOKEN` from `.env` ahead of any login, and that is production's
  narrow-scoped deploy token.

## Architecture

Read `docs/architecture.md` for direction before a non-trivial change. It is a cache of the code: where the two disagree, the code wins and the doc is fixed in the same change.

- **§1 Layers** — `entrypoints → service_layer → domain`, with `adapters` implementing the
  service layer's Protocols and `bootstrap.build_deps()` the only place they meet.
- **§2 Wiring** — which boundaries have a Protocol (cheap to swap) and which are direct injections. Every store reaches its tables through one seam, `D1Queryable`: D1, a local install's SQLite file, or a hosted tenant's Durable Object.
- **§3 How a digest is made** — the two ingestion paths and why they have different shapes (RSS is an idempotent buffer, email is a pull/ack queue). Read this before touching a Worker or a `FetchSource`.
- **§4 Data residency** — every persistent datum and where it lives. Do not introduce a new place for state without recording it where state is declared: a table in `schema.sql`/`hosted_schema.sql` and `migrations.py`, anything else in §4's short list. §4 points to them.
- **§5 Configuration: four grades** — A baked / B deployment identity / C secrets / D runtime-mutable. Every new setting is graded in code and lives in that grade's home, which §5's *Where each grade is listed* names; grade A is a `grade A: <reason>` comment beside the constant. `cyris.toml` is not a default home.
- **`docs/decisions/`** — why each hard-to-reverse decision was made (MADR ADRs). Read the ADR before reversing a decision; architecture.md describes the system, not why.

Two more doc rules:

- A `docs/architecture.md` section names the paths it covers in a `covers:` comment. When a diff touches those paths, `scripts/check.sh` prints a reminder; update the section if its direction changed. The reminder never fails the gate.
- **A decision whose reason needs recording gets an ADR** in `docs/decisions/`, in the MADR
  format `docs/decisions/0000-use-madr.md` sets out.

### Where IO goes

When adding or swapping IO, work in `adapters/` and `bootstrap.build_deps()` — never touch
`service_layer/` or `domain/` (architecture.md, "Where the core never changes"), except to call an optional `Deps` callable from
`run_digest` whose IO lives in `adapters/` and whose None changes nothing. Only a genuine IO boundary gets a Protocol in
`ports.py`; a single-implementation component is injected directly. Vote similarity: read the module docstring of `domain/similarity.py` and ADR-0017 before changing a threshold.

## Testing

Every `tests/test_*.py` file carries one level and any number of tags. The rules for choosing them,
and the conventions for writing a test, are in `tests/CLAUDE.md`, which loads when you open a file
under `tests/`; `tests/test_level_markers.py` rejects a file whose marks break them.

## Conventions

- **No hardcoded values.** A word the code matches, a label a human reads, a name of a
  language or a place — all of it is data (`adapters/fetch/keywords.json`,
  `service_layer/languages.json` are the pattern), reachable without a code edit. What
  legitimately stays in code is *structure* (a regex's shape, an algorithm's steps) and
  the tuned constants graded A, with a stated reason, beside the constant (`grade A: <reason>`). If
  something is a proof of concept, say so in the identifier or the comment above it —
  an unlabelled placeholder becomes load-bearing by default
- **UI changes follow `docs/design/ui-language.md`.** UI direction is in it; tokens and palette live in `_tokens.css.j2` and the palette JSON, and the spec points to them. Where a component still differs from the spec, restyle it to the spec when you touch it, never copy the old style
- **Reader-facing strings come from the UI catalogs.** Every string a reader sees on a page, a
  mail, Discord or a run alert is a key in `src/cyris/locales/en.json` (`area.element`, a
  MessageFormat 2 message), drawn with `t()`. A non-English catalog holds `{text, source}` with
  `source` equal to the current English, and `tests/test_catalog_coverage.py` holds both. A value
  the code stores or compares stays its English identifier and is shown through a key family
  (ADR 0027). The CLI and Pydantic's validation messages stay English
- A non-null `triaged_at` is what marks an article's state as a *human* decision (a digest or
  raw-page vote, `cyris articles accept|reject`) rather than the pipeline's own verdict.
  `update_states` leaves stamped rows alone and only stamped rows seed vote similarity, so
  nothing but a human action may stamp it
- Newsletter canonical links: see the module docstring of `adapters/fetch/newsletter.py` and `tests/test_newsletter.py`. A returned URL should not repeat across issues. The tests' samples are invented, never a real issue: no third-party newsletter text, recipient address or token enters this repo
- Link-health counters on `DigestContent` measure two different things: `synthetic_url_count` counts every article fetched this run whose URL is the synthetic `newsletter:` fallback (extractor health); `dead_link_count` counts only items that reached the digest with no clickable link (what a reader hits). Each has its own test, but nothing asserts they disagree on one run — so don't "fix" them into agreement
