"""Fail when two ADRs of different names carry one number.

Parallel branches each take the next ADR number, and because the file names differ git sees no
conflict: after the merge `docs/decisions/` holds two files with one number. This compares the
working tree's ADRs with the base ref's (`--base`, default `origin/main`):

- A clash is one number that the branch added and the base added after the merge-base of the two,
  under different file names. A number already at the merge-base is not new on either side, so a
  rename that keeps its number (35d15e53 renamed 0008) passes from whichever side it comes.
- The working tree (committed, staged, unstaged and untracked) holding one number on two files also
  fails.

Each failure names the files and the next free number: the largest number on either side plus one.
Gaps are not filled. A base ref that does not exist exits 2 with a message of its own, never a pass
and never a clash. Exit 0 means no clash, 1 a clash or a duplicate, 2 a check that could not run.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

DECISIONS = "docs/decisions"
DEFAULT_BASE = "origin/main"

_ADR = re.compile(r"^(\d{4})-.+\.md$")


class CheckError(Exception):
    pass


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        raise CheckError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def _by_number(names) -> dict[str, set[str]]:
    numbers: dict[str, set[str]] = {}
    for name in names:
        match = _ADR.match(name)
        if match:
            numbers.setdefault(match.group(1), set()).add(name)
    return numbers


def _at_ref(repo: Path, ref: str) -> dict[str, set[str]]:
    listing = _git(repo, "ls-tree", "--name-only", f"{ref}:{DECISIONS}")
    return _by_number(listing.splitlines())


def _worktree(repo: Path) -> dict[str, set[str]]:
    directory = repo / DECISIONS
    return _by_number(p.name for p in directory.iterdir()) if directory.is_dir() else {}


def check(repo: Path, base: str) -> list[str]:
    """The problems found, empty when the numbers are sound."""
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        raise CheckError(f"base ref {base!r} not found: fetch it or pass --base")
    merge_base = _git(repo, "merge-base", base, "HEAD").strip()

    tree = _worktree(repo)
    base_adrs = _at_ref(repo, base)
    old = _at_ref(repo, merge_base)
    next_number = f"{max(map(int, [*tree, *base_adrs]), default=0) + 1:04d}"

    problems = []
    for number in sorted(tree):
        if len(tree[number]) > 1:
            files = ", ".join(sorted(tree[number]))
            problems.append(f"{number} is used twice in the working tree: {files}")
    for number in sorted(set(tree) - set(old)):
        if number not in base_adrs or number in old:
            continue
        mine, theirs = tree[number], base_adrs[number]
        if mine == theirs:
            continue
        problems.append(
            f"{number} was added on this branch ({', '.join(sorted(mine))}) and on {base} "
            f"({', '.join(sorted(theirs))})"
        )
    if problems:
        problems.append(f"next free number: {next_number}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=DEFAULT_BASE, help="ref to compare with")
    parser.add_argument(
        "--repo", type=Path, default=Path(__file__).resolve().parent.parent, help="repo root"
    )
    args = parser.parse_args(argv)
    try:
        problems = check(args.repo, args.base)
    except CheckError as error:
        print(f"adr_number_check: {error}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"adr_number_check: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
