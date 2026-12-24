"""Drive the Workers' JS suites when the toolchain is installed.

There are two of them and they run on different runners: `workers/app/` and
`workers/newsletter/` under vitest from the repo root (its config lives beside
`wrangler.toml`, which is also at the root because the image is built from the
whole repo), and `workers/rss/` under `node --test` from its own package.
The promote Worker has no runner of its own: `workers/app/test/promote_worker.test.js` covers it
under vitest.

Neither ran in CI until 2026-09-05, and the failure was silent both times: a
suite that skips reports the same green as a suite that passes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.js]

ROOT = Path(__file__).resolve().parents[1]
VITEST = ROOT / "node_modules/.bin/vitest"
RSS_WORKER = ROOT / "workers/rss"


def _skip_unless_ci(reason: str) -> None:
    """Skipping is right on a machine without the toolchain, and wrong in CI."""
    assert not os.environ.get("CI"), f"CI must provide the JS toolchain: {reason}"
    pytest.skip(reason)


def test_app_worker_vitest_suite():
    if not VITEST.exists():
        _skip_unless_ci("bun install at the repo root (vitest binary missing)")
    result = subprocess.run(
        [str(VITEST), "run", "--coverage"], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


def _run_rss_suites(names: list[str], under: tuple[str, ...] = ()) -> None:
    # The package script passes a glob for the shell to expand; naming the files
    # keeps that out of `subprocess`, and an empty list would run zero tests and
    # report success.
    assert names, "no test files under workers/rss/test/"
    result = subprocess.run(
        [*under, "node", "--test", *(f"test/{name}" for name in names)],
        cwd=RSS_WORKER,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


# Imports nothing outside node, so it needs no install: the guard that the
# Worker polls only the D1 table must not skip on a fresh checkout.
FEEDS_SUITE = "feeds.test.js"


def test_rss_worker_feed_list_suite():
    if shutil.which("node") is None:
        _skip_unless_ci("node is not on PATH")
    assert (RSS_WORKER / "test" / FEEDS_SUITE).exists()
    _run_rss_suites([FEEDS_SUITE])


def test_rss_worker_node_suite():
    """`workers/rss/` is outside the vitest include, so it needs its own run.

    Its feed parser is what fills the buffer every hour; breaking it used to
    leave CI green.
    """
    if shutil.which("node") is None:
        _skip_unless_ci("node is not on PATH")
    if not (RSS_WORKER / "node_modules").exists():
        # Its own package, its own install: `src/parse.js` imports
        # `fast-xml-parser`, which the root install does not provide.
        _skip_unless_ci("bun install in workers/rss (node_modules missing)")

    # c8 and not node's own coverage: each test file is a process, and node merges what they cover
    # in directory order, so the same run reports different branch totals. `--all` also counts a
    # source file no test imports, which would otherwise be in no report and pass both gates.
    # grade A: about 1.5 points under what origin/main measured on 2026-12-11 (lines 97.44,
    # branches 87.5), so ordinary drift passes and a large loss does not.
    _run_rss_suites(
        sorted(p.name for p in (RSS_WORKER / "test").glob("*.test.js")),
        under=(
            "node_modules/.bin/c8", "--all", "--include=src/**", "--reporter=cobertura",
            "--reporter=text-summary", "--check-coverage", "--lines=96", "--branches=86",
        ),
    )  # fmt: skip
