"""The docs path reminder: a changed covered path with its section untouched prints one line."""

import importlib
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = str(Path(__file__).parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
reminder = importlib.import_module("docs_path_reminder")

DOC = """\
# Title

Overview, no coverage.

## 1. Store
<!-- covers: src/store/**, src/db.py -->

Store prose.

### 1.1 Schema
<!-- covers: src/store/schema.sql -->

Schema prose.

## 2. Workers
<!-- covers: workers/*/index.js -->

```
## 2.5 not a heading
<!-- covers: nowhere -->
```

Worker prose.

## 3. Direction

Overview again, no coverage.
"""


def sections():
    return reminder.parse_sections(DOC)


def run(changed, touched=()):
    return reminder.reminders(sections(), changed, set(touched))


class TestParse:
    def test_only_headings_with_a_covers_line_are_sections(self):
        assert [s.title for s in sections()] == ["1. Store", "1.1 Schema", "2. Workers"]

    def test_a_section_runs_to_the_next_heading_of_any_level(self):
        store, schema, workers = sections()
        assert (store.start, store.end) == (5, 9)
        assert (schema.start, schema.end) == (10, 14)
        assert (workers.start, workers.end) == (15, 24)

    def test_patterns_split_on_commas(self):
        assert sections()[0].patterns == ("src/store/**", "src/db.py")

    def test_a_fenced_heading_is_not_a_heading(self):
        assert "2.5 not a heading" not in [s.title for s in sections()]


class TestReminders:
    def test_a_covered_file_with_its_section_untouched_names_the_section(self):
        out = run(["src/store/schema.sql"])
        assert len(out) == 2
        assert '"1. Store"' in out[0]
        assert "src/store/schema.sql" in out[0]
        assert '"1.1 Schema"' in out[1]

    def test_touching_the_section_silences_it(self):
        out = run(["src/db.py"], touched={7})
        assert out == []

    def test_touching_one_section_leaves_the_others_reminding(self):
        out = run(["src/store/schema.sql"], touched={12})
        assert len(out) == 1
        assert '"1. Store"' in out[0]

    def test_an_uncovered_file_prints_nothing(self):
        assert run(["README.md", "src/other/x.py"]) == []

    def test_no_changed_files_prints_nothing(self):
        assert run([]) == []

    def test_star_stays_inside_one_path_segment(self):
        assert len(run(["workers/rss/index.js"])) == 1
        assert run(["workers/rss/src/index.js"]) == []

    def test_double_star_crosses_segments(self):
        assert len(run(["src/store/deep/er/file.py"])) == 1

    def test_a_pattern_without_a_wildcard_is_an_exact_path(self):
        assert run(["src/db.pyc", "xsrc/db.py"]) == []

    def test_a_long_file_list_is_cut_short(self):
        out = run([f"src/store/f{i}.py" for i in range(5)])
        assert "and 2 more" in out[0]
        assert "f3.py" not in out[0]


class TestChangedLines:
    def test_an_added_range_is_every_line_in_it(self):
        diff = "@@ -3,0 +4,3 @@\n+a\n+b\n+c\n"
        assert reminder.changed_lines(diff) == {4, 5, 6}

    def test_a_count_left_out_means_one_line(self):
        assert reminder.changed_lines("@@ -8 +8 @@\n-a\n+b\n") == {8}

    def test_a_pure_deletion_marks_both_neighbours(self):
        assert reminder.changed_lines("@@ -5,2 +4,0 @@\n-a\n-b\n") == {4, 5}

    def test_a_diff_with_no_hunks_is_empty(self):
        assert reminder.changed_lines("") == set()


class TestMain:
    @pytest.fixture(autouse=True)
    def doc_text(self, monkeypatch):
        """main() reads the doc through Path.read_text; hand it DOC, never the real file."""
        monkeypatch.setattr(
            reminder.Path, "read_text", lambda self, encoding=None: DOC, raising=True
        )

    def test_a_failure_to_diff_prints_a_note_and_still_exits_zero(self, monkeypatch, capsys):
        def broken(root, *args):
            raise RuntimeError("no git here")

        monkeypatch.setattr(reminder, "_git", broken)
        assert reminder.main() == 0
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "no git here" in captured.err

    def fake_git(self, monkeypatch, tracked="", untracked=""):
        answers = {
            "merge-base": "abc\n",
            "diff --no-color --name-only": tracked,
            "ls-files": untracked,
            "diff --no-color -U0": "",
        }

        def fake_git(root, *args):
            for key, value in answers.items():
                if " ".join(args).startswith(key):
                    return value
            raise AssertionError(args)

        monkeypatch.setattr(reminder, "_git", fake_git)

    def test_a_reminder_does_not_change_the_exit_code(self, monkeypatch, capsys):
        self.fake_git(monkeypatch, tracked="src/store/x.py\n")
        assert reminder.main() == 0
        assert '"1. Store"' in capsys.readouterr().out

    def test_an_untracked_covered_file_triggers_a_reminder(self, monkeypatch, capsys):
        self.fake_git(monkeypatch, untracked="src/store/new.py\n")
        assert reminder.main() == 0
        out = capsys.readouterr().out
        assert '"1. Store"' in out
        assert "src/store/new.py" in out
