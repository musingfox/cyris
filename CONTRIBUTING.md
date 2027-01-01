# Contributing to cyris

This guide is for people who want to change cyris. Coding agents read
[AGENTS.md](AGENTS.md) instead.

## Outside contributions

The repository does not take code from outside contributors for now. The maintainer's hosted
service may later need to run the code under other terms, and a contribution under the AGPL
alone would not allow that (ADR-0087). Bug reports and ideas are welcome as issues; report a
vulnerability as [SECURITY.md](SECURITY.md) says. When the repository starts taking code, this
section will name the agreement a contributor signs.

## Setup

You need:

- Python 3.12 or newer and [uv](https://github.com/astral-sh/uv).
- [just](https://github.com/casey/just), which runs the recipes below.
- [bun](https://bun.sh), which installs the JavaScript packages in every directory that
  `deps()` in `scripts/check.sh` lists.
- Node.js 24, the version CI runs, on `PATH`, which runs the Worker test suites; they use
  `node:sqlite`.
- `uvx` on `PATH`. The end-to-end suite starts mitmproxy through it, and the first run
  downloads mitmproxy, so that run needs network access.
- Docker with a running engine. The hosted edition's reader journeys build the repo's image
  and run its container on it.
- Chromium or Google Chrome, on `PATH`, in `/Applications`, or named by `CYRIS_CHROMIUM`. One
  reader journey presses the hosted wizard in it.

Install the dependencies and enable the git hooks:

```sh
just setup
```

To run cyris on your machine, follow
[docs/install-local.md](docs/install-local.md).

## The gate

```sh
just check
```

It runs `scripts/check.sh`, which is also what CI and the release, the hosted deploy's one path, run.
No git hook runs it, so run it yourself before you push. The script lists its steps. Pytest also drives both Worker JavaScript
suites and the end-to-end suite, which runs cyris whole against fakes behind a local
mitmproxy: `cyris run`, a local install, and the reader journeys on the local and hosted
editions.

Outside CI, a test whose tool is missing skips instead of failing: a Worker suite
without its `bun install`, or an entrypoint test without `dash`. A local green run
without them has not run those tests; the gate's summary names each skip. The end-to-end
suite fails without `uvx` or Docker; it does not skip.

The gate runs pytest in parallel; `just test` runs it in one process.

One gate runs per checkout. It takes the lock `.gate.lock` (git-ignored) at the repo root and, when
another gate holds it, exits non-zero at once, naming the holder's pid; it never waits. A holder
that was killed leaves a lock whose pid no longer runs, and the next gate takes it over. Only the
full gate locks; `deps`, `build`, `lint` and `fix` do not. Known limits: a child of a killed gate
(pytest, vitest, node) can outlive it and still write `coverage/` while the next gate runs, and
`just test` does not go through the gate, so it can write `coverage/` beside a running gate.

Git does not hold the hosted Worker's three `workers/app/src/*.build.json` modules
([ADR-0115](docs/decisions/0115-the-hosted-workers-build-modules-are-built-not-committed.md)).
The gate and `just test` build them first. Before you run pytest or vitest any other way, or
a probe under `scripts/`, run `scripts/check.sh build`, and again after you change a template, a
file under `static/` or a catalog.

While you work, run a subset:

```sh
# Lint and format checks, then fix what ruff can fix
just lint
just fix

# One level: unit, integration or e2e
just test -m unit

# Unit tests, leaving out the guard files
just test -m "unit and not guard"

# One file, or one test
just test tests/test_config.py
just test tests/test_config.py::TestLoadConfig::test_load_example_configs -v
```

## The hosted Worker on your machine

For a test reader to sign in as, without a deployment or a mailbox:

```sh
uv run python scripts/hosted_local.py serve --ready /tmp/hosted-local.json
```

It needs `uvx`, `node`, the installed dependencies and `scripts/check.sh build`, and no Docker.
It runs the Worker against the end-to-end fakes, prints one JSON object, which `--ready` also
writes, and stays up until Ctrl-C or SIGTERM. Nothing it does reaches the deployed service or
sends mail.

A browser reaches it through `proxy`, ignoring certificate errors or trusting `ca`; open
`link` there and press Sign in. In Playwright that is `launch(proxy={"server": proxy})` and a
context with `ignore_https_errors=True`. The proxy forwards `origin` alone, so nothing else a
page asks for loads. `feed` is an invented feed to add by address in the wizard.

Another reader on the same instance, and the script's own end-to-end check:

```sh
uv run python scripts/hosted_local.py account --ready /tmp/hosted-local.json
uv run python scripts/hosted_local.py check
```

The first issue cannot be started on this instance: a run needs the run container and the
`run-no-internet` flag, which the pytest reader journeys set up and this does not.

## Tests

Every `tests/test_*.py` file carries one level, `unit`, `integration` or `e2e`, and any
number of tags. [tests/CLAUDE.md](tests/CLAUDE.md) holds the rules for choosing them and
the conventions for writing a test, so read it before you add a test file.
`tests/test_level_markers.py` rejects a file whose marks break those rules.

## Commits

Commit subjects follow [Conventional Commits](https://www.conventionalcommits.org/):
`<type>(<scope>): <description>`. The scope is optional, and a `!` before the colon marks
a breaking change. The allowed types are `feat`, `fix`, `docs`, `style`, `refactor`,
`perf`, `test`, `build`, `ci`, `chore` and `revert`. A subject is at most 72 characters.

`just setup` enables the hooks in `.githooks/`:

- `commit-msg` rejects a subject that breaks the rules above. It lets merge, revert,
  `fixup!` and `squash!` subjects through.
- `pre-commit` blocks secrets, oversized and malformed files, then runs
  `scripts/check.sh lint`; `.githooks/pre-commit` lists each check and which only warn.
## Pull requests and CI

`.github/workflows/ci.yml` runs `scripts/check.sh` on every pull request and on every
push to `main`. Neither deploys anything. In CI a test whose tool is missing fails instead of skipping.

## Before you change code

- Read [docs/architecture.md](docs/architecture.md) before any non-trivial change, and
  update it in the same change that makes it stale.
- A change to a reader-facing page, such as the digest templates or `/settings`, follows
  [docs/design/ui-language.md](docs/design/ui-language.md).
- The coding conventions are in the [Conventions](CLAUDE.md#conventions) section of
  `CLAUDE.md`.
