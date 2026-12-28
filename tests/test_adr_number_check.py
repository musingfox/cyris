"""The ADR number check: one number on two different files fails, a rename or a gap does not."""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).parent.parent / "scripts" / "adr_number_check.py"
DECISIONS = "docs/decisions"


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def write(repo: Path, name: str) -> None:
    path = repo / DECISIONS / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {name}\n")


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo on `main` with ADRs 0001 and 0002, and a branch `feature` from it."""
    git(tmp_path, "init", "-b", "main")
    write(tmp_path, "0001-first.md")
    write(tmp_path, "0002-second.md")
    commit(tmp_path, "base")
    git(tmp_path, "checkout", "-b", "feature")
    return tmp_path


def on_main(repo: Path, change) -> None:
    git(repo, "checkout", "main")
    change()
    commit(repo, "main change")
    git(repo, "checkout", "feature")


def run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
    )


def test_same_number_on_different_files_fails_and_names_the_next_number(repo):
    on_main(repo, lambda: write(repo, "0003-from-main.md"))
    write(repo, "0003-from-branch.md")
    commit(repo, "branch adr")
    result = run(repo, "--base", "main")
    assert result.returncode != 0
    assert "0003-from-main.md" in result.stdout + result.stderr
    assert "0003-from-branch.md" in result.stdout + result.stderr
    assert "0004" in result.stdout + result.stderr


def test_next_number_is_max_plus_one_without_filling_gaps(repo):
    on_main(repo, lambda: write(repo, "0007-from-main.md"))
    write(repo, "0007-from-branch.md")
    commit(repo, "branch adr")
    result = run(repo, "--base", "main")
    assert result.returncode != 0
    assert "0008" in result.stdout + result.stderr
    assert "0003" not in result.stdout + result.stderr


def test_an_uncommitted_adr_in_the_worktree_counts(repo):
    on_main(repo, lambda: write(repo, "0003-from-main.md"))
    write(repo, "0003-from-branch.md")
    assert run(repo, "--base", "main").returncode != 0


def test_distinct_numbers_pass(repo):
    on_main(repo, lambda: write(repo, "0003-from-main.md"))
    write(repo, "0004-from-branch.md")
    commit(repo, "branch adr")
    assert run(repo, "--base", "main").returncode == 0


def test_the_same_file_on_both_sides_passes(repo):
    on_main(repo, lambda: write(repo, "0003-shared.md"))
    git(repo, "merge", "main")
    assert run(repo, "--base", "main").returncode == 0


def test_a_rename_on_the_branch_keeps_its_number_and_passes(repo):
    on_main(repo, lambda: write(repo, "0003-from-main.md"))
    git(repo, "mv", f"{DECISIONS}/0002-second.md", f"{DECISIONS}/0002-second-renamed.md")
    commit(repo, "rename")
    assert run(repo, "--base", "main").returncode == 0


def test_a_rename_on_the_base_keeps_its_number_and_passes(repo):
    on_main(
        repo,
        lambda: git(repo, "mv", f"{DECISIONS}/0002-second.md", f"{DECISIONS}/0002-renamed.md"),
    )
    write(repo, "0003-from-branch.md")
    commit(repo, "branch adr")
    assert run(repo, "--base", "main").returncode == 0


def test_a_duplicate_number_inside_the_worktree_fails(repo):
    write(repo, "0002-twin.md")
    result = run(repo, "--base", "main")
    assert result.returncode != 0
    assert "0002-second.md" in result.stdout + result.stderr
    assert "0002-twin.md" in result.stdout + result.stderr


def test_a_missing_base_ref_says_so_instead_of_passing_or_reporting_a_clash(repo):
    result = run(repo, "--base", "origin/nowhere")
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "origin/nowhere" in output
    assert "not found" in output
    assert "next" not in output.lower()


def test_the_base_defaults_to_origin_main(repo):
    result = run(repo)
    assert result.returncode != 0
    assert "origin/main" in result.stdout + result.stderr
