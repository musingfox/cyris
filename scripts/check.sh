#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
bun install --frozen-lockfile
(cd workers/rss && bun install --frozen-lockfile)
# The hosted Worker's email() handler parses with postal-mime, the newsletter Worker's dependency.
(cd workers/newsletter && bun install --frozen-lockfile)
uv run ruff check src/ tests/ scripts/
uv run ruff format --check src/ tests/ scripts/
uv run pytest
# Advisory only: names a docs/architecture.md section whose covered paths changed while it did not.
# It prints and never fails, and `|| true` keeps even a crash from changing this script's status.
uv run python scripts/docs_path_reminder.py || true
