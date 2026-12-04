"""`scripts/backup_to_sqlite.py` reads a hosted backup export outside Cloudflare.

The export is the one `workers/app/src/sqlite_dump.js` writes: `sqlite_dump.test.js` holds that
module's dump of its golden database equal to `workers/app/test/sqlite_dump_golden.jsonl`, and
this file loads the same golden dump, so the two sides read one format (ADR-0041).
"""

import gzip
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "workers/app/test/sqlite_dump_golden.jsonl"

_spec = importlib.util.spec_from_file_location(
    "backup_to_sqlite", ROOT / "scripts/backup_to_sqlite.py"
)
backup_to_sqlite = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup_to_sqlite)


def _export(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "2026-11-22" / "alpha.jsonl.gz"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(gzip.compress(text.encode("utf-8")))
    return path


def _rows(db: sqlite3.Connection, sql: str) -> list[tuple]:
    return db.execute(sql).fetchall()


def test_the_golden_export_loads_with_every_value_its_sqlite_type_and_the_schema(
    tmp_path: Path,
) -> None:
    out = tmp_path / "alpha.sqlite3"

    counts, left_out = backup_to_sqlite.load(_export(tmp_path, GOLDEN.read_text("utf-8")), out)

    assert counts == {"areas": 2, "audit": 0, 'odd "name"': 2}
    assert left_out == {}
    db = sqlite3.connect(out)
    assert _rows(db, "SELECT id, name, merged_into FROM areas ORDER BY id") == [
        (1, "Old", 2),
        (2, "New", None),
    ]
    odd = 'SELECT i, r, t, b, n, typeof(r), typeof(n) FROM "odd ""name""" ORDER BY rowid'
    assert _rows(db, odd) == [
        (1099511627776, 0.25, 'line one\nline "two" 一', b"\x00\xff\x10", 7.0, "real", "real"),
        (None, 3.0, "", b"", 42, "real", "integer"),
    ]
    assert _rows(db, "SELECT type, name FROM sqlite_master ORDER BY type, name") == [
        ("index", "idx_areas_name"),
        ("table", "areas"),
        ("table", "audit"),
        ("table", 'odd "name"'),
        ("trigger", "areas_audit"),
        ("view", "area_names"),
    ]
    # The trigger is made after the rows, so it fired on none of them.
    assert _rows(db, "SELECT count(*) FROM audit") == [(0,)]


def test_a_cut_short_export_leaves_no_file(tmp_path: Path) -> None:
    cut = "\n".join(GOLDEN.read_text("utf-8").splitlines()[:5]) + "\n"
    out = tmp_path / "cut.sqlite3"

    with pytest.raises(ValueError, match="cut short"):
        backup_to_sqlite.load(_export(tmp_path, cut), out)

    assert not out.exists()


def _golden_with(*, header: dict | None = None, end: dict | None = None) -> str:
    """The golden dump with its first (header) or last (end) line replaced."""
    lines = GOLDEN.read_text("utf-8").splitlines()
    if header is not None:
        lines[0] = json.dumps(header)
    if end is not None:
        lines[-1] = json.dumps({"end": end})
    return "\n".join(lines) + "\n"


FORMAT, VERSION = backup_to_sqlite.FORMAT, backup_to_sqlite.VERSION


@pytest.mark.parametrize(
    "header",
    # A proper prefix sorts before the name, an extension of it after.
    [
        {"format": FORMAT[:-1], "version": VERSION},
        {"format": FORMAT + "-next", "version": VERSION},
        {"version": VERSION},
    ],
    ids=["sorts-before", "sorts-after", "no-format"],
)
def test_a_header_naming_another_format_is_refused_and_leaves_no_file(
    tmp_path: Path, header: dict
) -> None:
    out = tmp_path / "other.sqlite3"

    with pytest.raises(ValueError):
        backup_to_sqlite.load(_export(tmp_path, _golden_with(header=header)), out)

    assert not out.exists()


def test_a_newer_dump_version_is_refused_and_leaves_no_file(tmp_path: Path) -> None:
    out = tmp_path / "newer.sqlite3"
    header = {"format": FORMAT, "version": VERSION + 1}

    with pytest.raises(ValueError):
        backup_to_sqlite.load(_export(tmp_path, _golden_with(header=header)), out)

    assert not out.exists()


def test_an_end_line_that_miscounts_the_rows_is_refused_and_leaves_no_file(tmp_path: Path) -> None:
    """Rows lost on the way: the end line counts more than the export carries."""
    end = json.loads(GOLDEN.read_text("utf-8").splitlines()[-1])["end"]
    out = tmp_path / "short.sqlite3"

    with pytest.raises(ValueError):
        backup_to_sqlite.load(
            _export(tmp_path, _golden_with(end={**end, "rows": end["rows"] + 1})), out
        )

    assert not out.exists()


def test_rows_the_export_left_out_are_counted_and_the_rows_it_carries_load(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """A tenant's export leaves out its older issues' pages and says how many (ADR-0066)."""
    end = json.loads(GOLDEN.read_text("utf-8").splitlines()[-1])["end"]
    export = _export(tmp_path, _golden_with(end={**end, "left_out": {"areas": 3}}))
    out = tmp_path / "windowed.sqlite3"

    code = backup_to_sqlite.main([str(export), str(out)])

    assert code == 0
    assert "       3  areas rows the export left out" in capsys.readouterr().out.splitlines()
    assert _rows(sqlite3.connect(out), "SELECT count(*) FROM areas") == [(2,)]


@pytest.mark.parametrize(
    "left_out",
    [{"pages": 3}, {"areas": -1}, {"areas": 1.5}, {"areas": True}, [3]],
    ids=["no-such-table", "negative", "fraction", "boolean", "not-a-map"],
)
def test_an_end_line_whose_left_out_is_no_count_is_refused_and_leaves_no_file(
    tmp_path: Path, left_out: object
) -> None:
    end = json.loads(GOLDEN.read_text("utf-8").splitlines()[-1])["end"]
    out = tmp_path / "odd.sqlite3"

    with pytest.raises(ValueError, match="left_out"):
        backup_to_sqlite.load(
            _export(tmp_path, _golden_with(end={**end, "left_out": left_out})), out
        )

    assert not out.exists()


def test_an_existing_file_is_never_written_over(tmp_path: Path) -> None:
    out = tmp_path / "kept.sqlite3"
    out.write_bytes(b"mine")

    with pytest.raises(FileExistsError):
        backup_to_sqlite.load(_export(tmp_path, GOLDEN.read_text("utf-8")), out)

    assert out.read_bytes() == b"mine"


def test_main_prints_each_tables_rows(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    out = tmp_path / "alpha.sqlite3"

    code = backup_to_sqlite.main([str(_export(tmp_path, GOLDEN.read_text("utf-8"))), str(out)])

    assert code == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"3 tables into {out}"
    assert backup_to_sqlite.main([]) == 2


def test_run_as_a_command_without_its_two_paths_it_exits_with_the_usage_status() -> None:
    """`python scripts/backup_to_sqlite.py` reaches main, which refuses: exit 2, words aside."""
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/backup_to_sqlite.py")],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 2, done.stderr
