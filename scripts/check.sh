#!/usr/bin/env bash
# The gate. With no argument it runs all of it, which is what CI, the release, the hosted deploy and
# `just check` run. `deps`, `build`, `lint` and `fix` run one part, for the justfile and pre-commit.
set -euo pipefail
cd "$(dirname "$0")/.."
ruff_paths=(src/ tests/ scripts/)

# One gate per checkout: two of them write coverage.xml and coverage/ together and fail for it. The
# lock is a symlink, because `ln -s` creates it and records its holder in one atomic step, with no
# flock (macOS has none). Its target is "<pid> <reason>". A holder that died without releasing
# (kill -9) leaves a pid that no longer runs, and the next gate takes the lock over. Never queues.
# The name is not rex-check.lock, which is another hook's lock. .gitignore lists it.
gate_lock="$PWD/.gate.lock"

acquire_gate_lock() {
  local target="$$ gate: scripts/check.sh writes coverage.xml and coverage/" held holder
  for _ in 1 2; do
    if ln -s "$target" "$gate_lock" 2>/dev/null; then
      trap release_gate_lock EXIT
      return 0
    fi
    held=$(readlink "$gate_lock" 2>/dev/null || true)
    holder=${held%% *}
    if [[ $holder =~ ^[0-9]+$ ]] && kill -0 "$holder" 2>/dev/null; then
      break
    fi
    rm -f "$gate_lock"
  done
  echo "another gate already runs in this checkout (pid ${holder:-unknown}: ${held#* }); lock $gate_lock" >&2
  return 1
}

release_gate_lock() {
  [[ $(readlink "$gate_lock" 2>/dev/null) == "$$ "* ]] && rm -f "$gate_lock"
  return 0
}

deps() {
  bun install --frozen-lockfile
  (cd workers/rss && bun install --frozen-lockfile)
  # The hosted Worker's email() handler parses with postal-mime, the newsletter Worker's dependency.
  (cd workers/newsletter && bun install --frozen-lockfile)
  uv sync --locked --dev
}

# The hosted Worker's settings, fonts and tour modules, which vitest, pytest and wrangler read and
# git does not hold (ADR-0115).
build() {
  uv run --locked python scripts/build_shared_settings.py
}

lint() {
  uv run --locked ruff check "${ruff_paths[@]}"
  uv run --locked ruff format --check "${ruff_paths[@]}"
}

case "${1:-gate}" in
  deps) deps ;;
  build) build ;;
  lint) lint ;;
  fix)
    uv run --locked ruff check --fix "${ruff_paths[@]}"
    uv run --locked ruff format "${ruff_paths[@]}"
    ;;
  gate)
    acquire_gate_lock || exit 1
    # CHECK_GATE_BODY replaces the steps below, for tests/test_check_gate_lock.py alone.
    if [[ -n ${CHECK_GATE_BODY:-} ]]; then
      bash -c "$CHECK_GATE_BODY"
      exit
    fi
    deps
    build
    lint
    # The one spec whose verify command the gate runs, read from the spec so the two cannot drift:
    # an adapter that builds its own transport fails here instead of going unseen (ADR-0117).
    outbound=$(sed -n 's/^verify: check://p' docs/spec/outbound-http-honours-environment.md)
    [[ -n $outbound ]]
    bash -c "$outbound"
    # Two branches that each took the next ADR number differ in file name, so git reports no
    # conflict; this names the clash against origin/main (CI fetches it) before it is merged.
    uv run --locked python scripts/adr_number_check.py
    # -rs names every skipped test: outside CI a missing tool skips, and a bare count hides which.
    # grade A: 10 workers ran no faster than 4 on a 10-core machine (93s against 91s) and peaked
    # near 7 GB against 5 GB.
    uv run --locked pytest -n auto --maxprocesses=4 --dist worksteal -rs \
      --cov --cov-report=term:skip-covered --cov-report=xml
    uv run --locked python scripts/coverage_floor.py coverage.xml
    # grade A: the owner's bar for the lines a change adds or edits, Python and the Workers alike
    # (workers/promote is counted through workers/app/test). Without origin/main it fails rather than pass on an empty
    # diff; CI fetches it.
    uv run --locked diff-cover coverage.xml coverage/cobertura-coverage.xml \
      workers/rss/coverage/cobertura-coverage.xml \
      --compare-branch=origin/main --fail-under=90
    # Advisory only: names a docs/architecture.md section whose covered paths changed while it did
    # not. It prints and never fails, and `|| true` keeps even a crash from changing the status.
    uv run --locked python scripts/docs_path_reminder.py || true
    ;;
  *)
    echo "usage: scripts/check.sh [deps|build|lint|fix]" >&2
    exit 2
    ;;
esac
