"""Remind, never block: a changed file whose docs section was not touched.

A heading in docs/architecture.md may carry, on the line below it, a comment naming the paths
its section describes:

    ## 2. Wiring
    <!-- covers: src/cyris/bootstrap.py, workers/rss/** -->

When the diff changes a covered path and no line of that section, the script prints one line
naming the section. It does not read the section's prose, so it cannot tell a stale paragraph
from a fresh one; it only notices that nobody looked. It always exits 0, so `scripts/check.sh`
passes or fails exactly as it would without it.

A section runs from its heading to the next heading of any level. `*` matches within one path
segment, `**` across segments, and a pattern with no wildcard is an exact path.

The diff is the working tree (staged, unstaged and untracked files) against the merge-base of
`DOCS_REMINDER_BASE` (default `origin/main`) and HEAD: everything not yet on the shared branch,
which is what a single-author workflow still owes the docs before it pushes. Without that ref it
falls back to HEAD, so only uncommitted work counts.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DOC = "docs/architecture.md"
BASE_ENV = "DOCS_REMINDER_BASE"
DEFAULT_BASE = "origin/main"
SHOWN_FILES = 3

_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_COVERS = re.compile(r"^<!--\s*covers:\s*(.*?)\s*-->\s*$")
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True)
class Section:
    title: str
    start: int  # 1-based line of the heading
    end: int  # last line of the section, inclusive
    patterns: tuple[str, ...]


def parse_sections(text: str) -> list[Section]:
    """Every heading with a covers comment on the line below it, with its line range."""
    lines = text.splitlines()
    headings: list[tuple[int, str]] = []
    in_fence = False
    for number, line in enumerate(lines, start=1):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and _HEADING.match(line):
            headings.append((number, line))
    sections = []
    for index, (number, line) in enumerate(headings):
        following = lines[number] if number < len(lines) else ""
        covers = _COVERS.match(following.strip())
        if not covers:
            continue
        patterns = tuple(p.strip() for p in covers.group(1).split(",") if p.strip())
        end = headings[index + 1][0] - 1 if index + 1 < len(headings) else len(lines)
        title = _HEADING.match(line).group(2)
        sections.append(Section(title, number, end, patterns))
    return sections


def _glob(pattern: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def covered(section: Section, changed_files: list[str]) -> list[str]:
    globs = [_glob(p) for p in section.patterns]
    return [f for f in changed_files if any(g.match(f) for g in globs)]


def changed_lines(diff: str) -> set[int]:
    """New-side line numbers a `git diff -U0` touched. A pure deletion marks both neighbours."""
    touched: set[int] = set()
    for line in diff.splitlines():
        hunk = _HUNK.match(line)
        if not hunk:
            continue
        first = int(hunk.group(1))
        count = 1 if hunk.group(2) is None else int(hunk.group(2))
        if count == 0:
            touched.update((first, first + 1))
        else:
            touched.update(range(first, first + count))
    return touched


def reminders(sections: list[Section], changed_files: list[str], touched: set[int]) -> list[str]:
    out = []
    for section in sections:
        files = covered(section, changed_files)
        if not files or any(section.start <= n <= section.end for n in touched):
            continue
        shown = ", ".join(files[:SHOWN_FILES])
        more = f" and {len(files) - SHOWN_FILES} more" if len(files) > SHOWN_FILES else ""
        out.append(f'docs reminder: {DOC} "{section.title}" covers {shown}{more}, which changed')
    return out


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    )
    return done.stdout


def _merge_base(root: Path) -> str:
    base = os.environ.get(BASE_ENV, DEFAULT_BASE)
    try:
        return _git(root, "merge-base", base, "HEAD").strip()
    except subprocess.CalledProcessError:
        return "HEAD"


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    try:
        sections = parse_sections((root / DOC).read_text(encoding="utf-8"))
        base = _merge_base(root)
        changed = _git(root, "diff", "--no-color", "--name-only", "--no-renames", base).splitlines()
        changed += _git(root, "ls-files", "--others", "--exclude-standard").splitlines()
        diff = _git(root, "diff", "--no-color", "-U0", "--no-renames", base, "--", DOC)
        for line in reminders(sections, changed, changed_lines(diff)):
            print(line)
    except Exception as error:  # a reminder must never fail the gate
        print(f"docs reminder skipped: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
