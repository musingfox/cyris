"""No tier vocabulary is left in the code outside the files that migrate the rename."""

import fnmatch
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.guard]

REPO = Path(__file__).resolve().parent.parent

# The old concept: a Tier (also inside an identifier such as SummarizeTier), the source_tier
# column, or a tier: key. Lowercase prose ("free tier", "storage tier") is another meaning of
# the word and is not matched.
_OLD_VOCABULARY = re.compile(r"Tier|\bsource_tier\b|\btier:")
_LEGACY_MARKER = "# legacy-tier"

# Code files that keep the old words, each with the reason it may. Python files can also keep
# a single line with the _LEGACY_MARKER comment. Markdown is not scanned at all.
_ALLOWED: tuple[tuple[str, str], ...] = (
    ("src/cyris/adapters/store/migrations.json", "the migration that renames tier to lane"),
    ("tests/legacy_schema.py", "the schema before the rename, frozen for migration tests"),
    ("tests/test_legacy_tier.py", "tests the legacy spellings still load"),
    ("tests/test_schema_migrations.py", "migration tests seed the old column and keys"),
    (
        "workers/app/test/tenant_migrations.test.js",
        "a hosted tenant's migration tests seed the old column and keys",
    ),
    (
        "workers/app/test/hosted_tick_alerts.test.js",
        "seeds the pre-rename column so one migration step fails",
    ),
    (
        "workers/app/src/shared_fonts.build.json",
        "base64 of the font files; no word is written there",
    ),
    ("tests/test_no_tier_vocabulary.py", "this guard; its patterns are the words it looks for"),
)


def _offenders(root: Path, relpaths: list[str]) -> list[str]:
    found: list[str] = []
    for rel in relpaths:
        if rel.endswith(".md") or any(fnmatch.fnmatchcase(rel, glob) for glob, _ in _ALLOWED):
            continue
        raw = (root / rel).read_bytes()
        if b"\0" in raw:
            continue
        lines = raw.decode("utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines, start=1):
            if not _OLD_VOCABULARY.search(line):
                continue
            if rel.endswith(".py") and _LEGACY_MARKER in line:
                continue
            found.append(f"{rel}:{number}")
    return found


def _tracked_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    return [rel for rel in listed.split("\0") if rel]


def test_the_repo_has_no_tier_vocabulary_outside_history() -> None:
    assert _offenders(REPO, _tracked_files()) == []


def test_a_source_tier_outside_the_allowlist_is_flagged(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "note.py").write_text("ok\nthe source_tier column\n")
    assert _offenders(tmp_path, ["src/note.py"]) == ["src/note.py:2"]


def test_markdown_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "note.md").write_text("the source_tier column\n")
    assert _offenders(tmp_path, ["note.md"]) == []


def test_unrelated_tier_prose_is_not_flagged() -> None:
    unrelated = [
        "src/cyris/adapters/embedding.py",
        "src/cyris/adapters/output/pages_deploy.py",
    ]
    assert "storage tier" in (REPO / unrelated[0]).read_text()
    assert _offenders(REPO, unrelated) == []
