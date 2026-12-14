"""`scripts/pull_hosted_backup.py` keeps the hosted backups' second copy on the operator's machine.

ADR-0066 decided it: each day's exports pulled from R2, 7 daily and 4 weekly sets kept, and the
counts in `hosted_legal.json`. R2 is a dict here, behind the script's `Fetch`; `wrangler` is a
stubbed `subprocess.run`. Nothing reaches the network.
"""

import fcntl
import gzip
import importlib.util
import json
import re
import subprocess
import zlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "workers/app/test/sqlite_dump_golden.jsonl"
LEGAL = json.loads((ROOT / "workers/app/src/hosted_legal.json").read_text("utf-8"))

_spec = importlib.util.spec_from_file_location(
    "pull_hosted_backup", ROOT / "scripts/pull_hosted_backup.py"
)
pull_hosted_backup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pull_hosted_backup)

# A bucket name of the tests' own: the deployment's real one is a secret of its operator (ADR-0087).
BUCKET = "trial-backup-bucket"


@pytest.fixture(autouse=True)
def _bucket(monkeypatch) -> None:
    monkeypatch.setenv("CYRIS_HOSTED_BACKUP_BUCKET", BUCKET)


NOW = datetime(2026, 12, 5, 7, 0, tzinfo=UTC)
TODAY = NOW.date()


def _registry(tenants: dict[str, str]) -> bytes:
    lines = [
        {"format": "cyris-sqlite-dump", "version": 1},
        {
            "table": "tenants",
            "sql": "CREATE TABLE tenants (id TEXT PRIMARY KEY, status TEXT NOT NULL)",
            "columns": ["id", "status"],
        },
        *([tenant, status] for tenant, status in tenants.items()),
        {"end": {"tables": 1, "rows": len(tenants)}},
    ]
    return gzip.compress("".join(json.dumps(line) + "\n" for line in lines).encode("utf-8"))


TENANT_DUMP = gzip.compress(GOLDEN.read_bytes())


def _corrupt(data: bytes) -> bytes:
    """`data` with one byte flipped inside its deflate stream, so zlib rejects it: not cut short."""
    for at in range(20, len(data) - 8):
        flipped = data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1 :]
        try:
            gzip.decompress(flipped)
        except zlib.error:
            return flipped
        except Exception:  # noqa: S112 - the flip broke the gzip another way; try the next byte
            continue
    raise AssertionError("no single flipped byte makes zlib fail")


CORRUPT_DUMP = _corrupt(TENANT_DUMP)
TENANTS = {"alpha": "active", "bravo": "paused", "gone": "deleted"}


def _r2(day: date, tenants: dict[str, str] = TENANTS) -> dict[str, bytes]:
    """A day's backup as the Worker writes it: every tenant but a deleted one, then the registry."""
    objects = {f"{day}/{t}.jsonl.gz": TENANT_DUMP for t, s in tenants.items() if s != "deleted"}
    objects[f"{day}/_registry.jsonl.gz"] = _registry(tenants)
    return objects


class FakeR2:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.asked: list[str] = []

    def __call__(self, key: str, path: Path) -> bool:
        self.asked.append(key)
        if key not in self.objects:
            path.write_bytes(b"")  # wrangler opens the file before R2 answers 404
            return False
        path.write_bytes(self.objects[key])
        return True


def _seed(dest: Path, days: list[date]) -> None:
    for day in days:
        (dest / day.isoformat()).mkdir(parents=True)
        (dest / day.isoformat() / "_registry.jsonl.gz").write_bytes(_registry({}))


def _sets(dest: Path) -> list[date]:
    return sorted(date.fromisoformat(p.name) for p in dest.iterdir() if p.name[0].isdigit())


def _tree(dest: Path, lock: bool = True) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(dest)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(dest.rglob("*"))
        if p.is_file() and (lock or p.name != ".lock")
    }


def _pull(dest: Path, r2: FakeR2, legal: dict = LEGAL, now: datetime = NOW) -> str:
    return pull_hosted_backup.pull(dest, now, r2, legal, unsafe=lambda _: None)


def _ago(*days: int) -> list[date]:
    return [TODAY - timedelta(days=n) for n in days]


# --- rotation --------------------------------------------------------------------------------


def test_rotation_keeps_seven_days_and_the_newest_set_of_each_of_four_weeks_before_them() -> None:
    every_day = _ago(*range(40))

    keep = pull_hosted_backup.kept(every_day, TODAY, daily=7, weekly=4, days=30)

    # 2026-12-05 is a Saturday. After the seven days come four ISO weeks: the rest of the week of
    # 2026-11-23, then each earlier week's Sunday.
    assert sorted(keep) == [
        date(2026, 11, 8),
        date(2026, 11, 15),
        date(2026, 11, 22),
        date(2026, 11, 28),
        *(date(2026, 11, 29) + timedelta(days=n) for n in range(7)),
    ]


def test_rotation_keeps_one_set_of_each_week_the_newest_one_it_holds() -> None:
    # Only the Monday and Wednesday of the week of 2026-11-16, and the Tuesday of the week before.
    held = [TODAY, date(2026, 11, 18), date(2026, 11, 16), date(2026, 11, 10)]

    keep = pull_hosted_backup.kept(held, TODAY, daily=1, weekly=2, days=30)

    assert keep == {TODAY, date(2026, 11, 18), date(2026, 11, 10)}


def test_rotation_never_keeps_a_set_backup_days_old_even_to_fill_its_counts() -> None:
    held = _ago(0, 3, 29, 30, 31, 45)

    keep = pull_hosted_backup.kept(held, TODAY, daily=7, weekly=4, days=30)

    assert keep == set(_ago(0, 3, 29))


def test_rotation_with_every_day_held_reaches_back_28_days_under_a_30_day_cap() -> None:
    """So with the file's numbers the age cap removes a weekly set only after a missed day."""
    for offset in range(7):
        today = TODAY + timedelta(days=offset)
        held = [today - timedelta(days=n) for n in range(40)]
        keep = pull_hosted_backup.kept(held, today, daily=7, weekly=4, days=30)
        assert len(keep) == 11
        assert max((today - d).days for d in keep) <= 28


# --- a day's pull ----------------------------------------------------------------------------


def test_it_pulls_the_newest_day_whole_and_leaves_out_a_deleted_tenant(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    r2 = FakeR2(_r2(TODAY))

    line = _pull(dest, r2)

    assert line == f"{TODAY} pulled, 3 exports; holding 1 sets, {TODAY} to {TODAY}"
    assert sorted(p.name for p in (dest / TODAY.isoformat()).iterdir()) == [
        "_registry.jsonl.gz",
        "alpha.jsonl.gz",
        "bravo.jsonl.gz",
    ]
    assert (dest / TODAY.isoformat() / "alpha.jsonl.gz").read_bytes() == TENANT_DUMP
    assert r2.asked[0] == f"{TODAY}/_registry.jsonl.gz"
    assert f"{TODAY}/gone.jsonl.gz" not in r2.asked
    assert not (dest / ".incoming").exists()
    assert dest.stat().st_mode & 0o777 == 0o700


def test_a_second_run_the_same_day_changes_nothing(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    r2 = FakeR2(_r2(TODAY))
    _seed(dest, _ago(*range(1, 40)))
    _pull(dest, r2)
    before, asked = _tree(dest), len(r2.asked)

    line = _pull(dest, r2)

    assert line.startswith(f"{TODAY} already held; holding 11 sets")
    assert "deleted" not in line
    assert _tree(dest) == before
    assert len(r2.asked) == asked


def test_a_new_day_rotates_the_sets_once_it_is_held(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    _seed(dest, _ago(*range(1, 12)))

    line = _pull(dest, FakeR2(_r2(TODAY)))

    # The four days past the seven are of one ISO week, so its newest stays and the rest go.
    assert _sets(dest) == sorted(_ago(*range(8)))
    assert line.endswith("deleted " + ", ".join(map(str, sorted(_ago(8, 9, 10, 11)))))


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(
            gzip.compress(b"".join(GOLDEN.read_bytes().splitlines(True)[:-1])), id="no end"
        ),
        pytest.param(TENANT_DUMP[: len(TENANT_DUMP) // 2], id="cut gzip"),
        pytest.param(b"not a gzip", id="not gzip"),
        pytest.param(CORRUPT_DUMP, id="corrupt deflate stream"),
    ],
)
def test_an_incomplete_dump_keeps_nothing_of_its_day_and_deletes_no_set(
    tmp_path: Path, broken: bytes
) -> None:
    dest = tmp_path / "copies"
    _seed(dest, _ago(*range(1, 12)))
    before = _tree(dest)
    r2 = FakeR2({**_r2(TODAY), f"{TODAY}/bravo.jsonl.gz": broken})

    with pytest.raises(
        pull_hosted_backup.PullError, match=f"{TODAY}/bravo.jsonl.gz is not a complete dump"
    ):
        _pull(dest, r2)

    assert _tree(dest, lock=False) == before
    assert not (dest / ".incoming").exists()


def test_a_tenant_the_registry_lists_but_r2_lacks_keeps_nothing_of_its_day(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    objects = _r2(TODAY)
    del objects[f"{TODAY}/alpha.jsonl.gz"]

    with pytest.raises(pull_hosted_backup.PullError, match="alpha.jsonl.gz is not in R2"):
        _pull(dest, FakeR2(objects))

    assert _sets(dest) == []


def test_before_todays_backup_ends_it_pulls_yesterdays(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    yesterday = TODAY - timedelta(days=1)
    # Today's tenants are written but not yet the registry, which the Worker writes last.
    objects = {**_r2(yesterday), **_r2(TODAY)}
    del objects[f"{TODAY}/_registry.jsonl.gz"]

    line = _pull(dest, FakeR2(objects))

    assert line.startswith(f"{yesterday} pulled, 3 exports")
    assert _sets(dest) == [yesterday]


def test_with_neither_day_in_r2_it_fails_and_still_deletes_by_age(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    _seed(dest, _ago(*range(2, 34)))

    with pytest.raises(pull_hosted_backup.PullError, match="reached its end; deleted .* by age"):
        _pull(dest, FakeR2({}))

    # Only the age cap: the rotation by count waits for a new day's set.
    assert _sets(dest) == sorted(_ago(*range(2, 30)))


def test_it_refuses_a_destination_the_disk_does_not_encrypt_and_still_deletes_by_age(
    tmp_path: Path,
) -> None:
    r2 = FakeR2(_r2(TODAY))
    _seed(tmp_path / "copies", _ago(1, 30))

    with pytest.raises(pull_hosted_backup.PullError, match="FileVault"):
        pull_hosted_backup.pull(
            tmp_path / "copies", NOW, r2, LEGAL, unsafe=lambda _: "FileVault is not on"
        )

    assert r2.asked == []
    assert _sets(tmp_path / "copies") == _ago(1)


def test_a_corrupt_download_is_the_one_failure_line_and_exit_1(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    dest = tmp_path / "copies"
    objects = {**_r2(TODAY), f"{TODAY}/alpha.jsonl.gz": CORRUPT_DUMP}
    monkeypatch.setattr(pull_hosted_backup, "wrangler_fetch", FakeR2(objects))
    monkeypatch.setattr(pull_hosted_backup, "at_rest", lambda _: None)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")
    monkeypatch.setattr(pull_hosted_backup, "datetime", _Clock)

    assert pull_hosted_backup.main([str(dest)]) == 1

    out = capsys.readouterr()
    assert out.out == ""
    assert re.fullmatch(
        rf"\S+Z FAILED: {TODAY}/alpha.jsonl.gz is not a complete dump: [^\n]*\n", out.err
    )
    assert _sets(dest) == []
    assert not (dest / ".incoming").exists()


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


# --- a power cut leaves no truncated file that counts as held --------------------------------


def test_each_file_is_flushed_before_its_rename_and_the_folder_after_them(
    tmp_path: Path, monkeypatch
) -> None:
    events: list[tuple[str, str]] = []
    real_replace = pull_hosted_backup.os.replace
    monkeypatch.setattr(
        pull_hosted_backup, "_flush", lambda path: events.append(("flush", path.name))
    )
    monkeypatch.setattr(
        pull_hosted_backup.os,
        "replace",
        lambda src, dst: (events.append(("rename", Path(src).name)), real_replace(src, dst))[1],
    )

    _pull(tmp_path / "copies", FakeR2(_r2(TODAY)))

    for name in ("_registry.jsonl.gz", "alpha.jsonl.gz", "bravo.jsonl.gz"):
        assert events.index(("flush", f"{name}.part")) < events.index(("rename", f"{name}.part"))
    # The staging folder's entries are flushed before it takes the day's name, then DEST's.
    assert events[-3:] == [("flush", ".incoming"), ("rename", ".incoming"), ("flush", "copies")]
    assert (tmp_path / "copies" / TODAY.isoformat()).is_dir()


def test_flush_writes_a_file_and_a_folder_through(tmp_path: Path, monkeypatch) -> None:
    synced: list[str] = []
    real_fcntl, real_fsync = fcntl.fcntl, pull_hosted_backup.os.fsync
    monkeypatch.setattr(
        fcntl, "fcntl", lambda fd, op, *a: (synced.append(f"fcntl {op}"), real_fcntl(fd, op, *a))[1]
    )
    monkeypatch.setattr(
        pull_hosted_backup.os, "fsync", lambda fd: (synced.append("fsync"), real_fsync(fd))[1]
    )
    (tmp_path / "file").write_bytes(b"x")

    pull_hosted_backup._flush(tmp_path / "file")
    pull_hosted_backup._flush(tmp_path)

    assert len(synced) == 2


def test_flush_falls_back_to_fsync_where_fcntl_has_no_full_fsync(
    tmp_path: Path, monkeypatch
) -> None:
    synced: list[str] = []
    real_fsync = pull_hosted_backup.os.fsync
    monkeypatch.delattr(fcntl, "F_FULLFSYNC", raising=False)
    monkeypatch.setattr(
        fcntl, "fcntl", lambda *a: pytest.fail("fcntl.fcntl is for F_FULLFSYNC, which Linux lacks")
    )
    monkeypatch.setattr(
        pull_hosted_backup.os, "fsync", lambda fd: (synced.append("fsync"), real_fsync(fd))[1]
    )
    (tmp_path / "file").write_bytes(b"x")

    pull_hosted_backup._flush(tmp_path / "file")
    pull_hosted_backup._flush(tmp_path)

    assert synced == ["fsync", "fsync"]


# --- the counts are hosted_legal.json's ------------------------------------------------------


def test_the_rotation_keeps_the_counts_hosted_legal_json_names(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    _seed(dest, _ago(*range(1, 40)))

    _pull(dest, FakeR2(_r2(TODAY)))

    assert len(_sets(dest)) == LEGAL["local_daily_copies"] + LEGAL["local_weekly_copies"]


def test_the_rotation_follows_a_change_of_the_counts_and_of_backup_days(tmp_path: Path) -> None:
    dest = tmp_path / "copies"
    _seed(dest, _ago(*range(1, 40)))
    legal = {**LEGAL, "local_daily_copies": 3, "local_weekly_copies": 1, "backup_days": 5}

    _pull(dest, FakeR2(_r2(TODAY)), legal)

    assert _sets(dest) == sorted(_ago(0, 1, 2, 3))


def test_main_reads_its_counts_from_the_file(tmp_path: Path, monkeypatch, capsys) -> None:
    legal_file = tmp_path / "hosted_legal.json"
    legal_file.write_text(
        json.dumps({**LEGAL, "local_daily_copies": 2, "local_weekly_copies": 1}), "utf-8"
    )
    dest = tmp_path / "copies"
    today = datetime.now(UTC).date()
    _seed(dest, [today - timedelta(days=n) for n in range(1, 20)])
    monkeypatch.setattr(pull_hosted_backup, "LEGAL", legal_file)
    monkeypatch.setattr(pull_hosted_backup, "wrangler_fetch", FakeR2(_r2(today)))
    monkeypatch.setattr(pull_hosted_backup, "at_rest", lambda _: None)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")

    assert pull_hosted_backup.main([str(dest)]) == 0

    assert len(_sets(dest)) == 3
    assert re.fullmatch(
        r"\S+Z \d{4}-\d{2}-\d{2} pulled, 3 exports; holding 3 sets.*\n", capsys.readouterr().out
    )


@pytest.mark.parametrize("key", ["local_daily_copies", "local_weekly_copies", "backup_days"])
@pytest.mark.parametrize("value", [None, 0, "7", 2.5])
def test_a_count_that_is_not_a_positive_whole_number_is_refused(key: str, value: object) -> None:
    with pytest.raises(pull_hosted_backup.PullError, match=key):
        pull_hosted_backup.retention({**LEGAL, key: value})


def test_a_failure_is_one_line_and_exit_1(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)

    assert pull_hosted_backup.main([str(tmp_path / "copies")]) == 1

    out = capsys.readouterr()
    assert out.out == ""
    assert re.fullmatch(
        r"\S+Z FAILED: set CLOUDFLARE_ACCOUNT_ID to the trial account id\n", out.err
    )


# --- the age cap runs first, whatever then fails ---------------------------------------------


def _main_env(tmp_path: Path, monkeypatch, legal: object = LEGAL) -> tuple[Path, Path]:
    """`main` against a `hosted_legal.json` of `legal`, a stub R2 holding nothing, at NOW."""
    legal_file = tmp_path / "hosted_legal.json"
    legal_file.write_text(legal if isinstance(legal, str) else json.dumps(legal), "utf-8")
    dest = tmp_path / "copies"
    monkeypatch.setattr(pull_hosted_backup, "LEGAL", legal_file)
    monkeypatch.setattr(pull_hosted_backup, "wrangler_fetch", FakeR2({}))
    monkeypatch.setattr(pull_hosted_backup, "at_rest", lambda _: None)
    monkeypatch.setattr(pull_hosted_backup, "datetime", _Clock)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")
    return dest, legal_file


def _failed_after_deleting_by_age(dest: Path, capsys) -> None:
    assert pull_hosted_backup.main([str(dest)]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err.count("\n") == 1
    assert "FAILED" in out.err
    assert f"deleted {TODAY - timedelta(days=30)} by age" in out.err
    assert _sets(dest) == sorted(_ago(1, 29))


def test_a_missing_bucket_is_named_and_still_deletes_a_set_past_backup_days(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    dest, _ = _main_env(tmp_path, monkeypatch)
    monkeypatch.delenv("CYRIS_HOSTED_BACKUP_BUCKET")
    _seed(dest, _ago(1, 29, 30))

    assert pull_hosted_backup.main([str(dest)]) == 1
    err = capsys.readouterr().err
    assert "FAILED: set CYRIS_HOSTED_BACKUP_BUCKET to the backup bucket's name" in err
    assert _sets(dest) == sorted(_ago(1, 29))


def test_a_missing_account_id_still_deletes_a_set_past_backup_days(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    dest, _ = _main_env(tmp_path, monkeypatch)
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID")
    _seed(dest, _ago(1, 29, 30))

    _failed_after_deleting_by_age(dest, capsys)


@pytest.mark.parametrize("key", ["local_daily_copies", "local_weekly_copies"])
def test_counts_that_are_invalid_still_delete_a_set_past_backup_days(
    tmp_path: Path, monkeypatch, capsys, key: str
) -> None:
    dest, _ = _main_env(tmp_path, monkeypatch, {**LEGAL, key: 0})
    _seed(dest, _ago(1, 29, 30))

    _failed_after_deleting_by_age(dest, capsys)


def test_a_held_lock_still_deletes_a_set_past_backup_days(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    dest, _ = _main_env(tmp_path, monkeypatch)
    _seed(dest, _ago(1, 29, 30))
    with open(dest / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        assert pull_hosted_backup.main([str(dest)]) == 1

    err = capsys.readouterr().err
    assert "another pull holds" in err
    assert f"deleted {TODAY - timedelta(days=30)} by age" in err
    assert _sets(dest) == sorted(_ago(1, 29))


@pytest.mark.parametrize(
    "legal",
    [
        pytest.param("{not json", id="unparseable"),
        pytest.param([1, 2], id="not an object"),
        pytest.param({**LEGAL, "backup_days": None}, id="backup_days invalid"),
    ],
)
def test_without_a_backup_days_it_deletes_by_the_documented_30(
    tmp_path: Path, monkeypatch, capsys, legal: object
) -> None:
    dest, _ = _main_env(tmp_path, monkeypatch, legal)
    _seed(dest, _ago(1, 29, 30))

    _failed_after_deleting_by_age(dest, capsys)


def test_an_unreadable_legal_file_deletes_by_the_documented_30(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    dest, legal_file = _main_env(tmp_path, monkeypatch)
    legal_file.unlink()
    _seed(dest, _ago(1, 29, 30))

    _failed_after_deleting_by_age(dest, capsys)


def test_the_age_cap_uses_the_files_backup_days_and_makes_no_folder(tmp_path: Path) -> None:
    legal_file = tmp_path / "hosted_legal.json"
    legal_file.write_text(json.dumps({"backup_days": 10}), "utf-8")
    dest = tmp_path / "copies"

    assert pull_hosted_backup.age_cap(dest, NOW, pull_hosted_backup.age_limit(legal_file)) == []
    assert not dest.exists()

    _seed(dest, _ago(1, 9, 10, 11))
    gone = pull_hosted_backup.age_cap(dest, NOW, pull_hosted_backup.age_limit(legal_file))

    assert gone == sorted(_ago(10, 11))
    assert _sets(dest) == sorted(_ago(1, 9))
    assert not (dest / ".lock").exists()


# --- reaching R2 -----------------------------------------------------------------------------


def _wrangler(monkeypatch, code: int, stderr: str) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, code, "", stderr)

    monkeypatch.setattr(pull_hosted_backup.subprocess, "run", run)
    return calls


def test_wrangler_reads_the_bucket_with_no_env_file(tmp_path: Path, monkeypatch) -> None:
    calls = _wrangler(monkeypatch, 0, "")

    assert pull_hosted_backup.wrangler_fetch("2026-12-05/alpha.jsonl.gz", tmp_path / "a") is True

    cmd = calls[0]
    assert cmd[:7] == [
        "bun",
        "x",
        "wrangler",
        "r2",
        "object",
        "get",
        f"{BUCKET}/2026-12-05/alpha.jsonl.gz",
    ]
    assert "--remote" in cmd
    assert cmd[cmd.index("--env-file") + 1] == "/dev/null"
    assert cmd[cmd.index("--config") + 1].endswith("wrangler.hosted.toml")


def test_wrangler_saying_the_key_does_not_exist_is_an_absent_object(
    tmp_path: Path, monkeypatch
) -> None:
    _wrangler(
        monkeypatch, 1, "\x1b[31m✘ \x1b[41;31m[ERROR]\x1b[0m The specified key does not exist.\n"
    )

    assert (
        pull_hosted_backup.wrangler_fetch("2026-12-05/_registry.jsonl.gz", tmp_path / "r") is False
    )


def test_any_other_wrangler_failure_is_a_failure(tmp_path: Path, monkeypatch) -> None:
    _wrangler(monkeypatch, 1, "\n✘ [ERROR] Failed to fetch - 403: Forbidden;\n\n")

    with pytest.raises(pull_hosted_backup.PullError, match="wrangler exited 1: .*403: Forbidden"):
        pull_hosted_backup.wrangler_fetch("2026-12-05/alpha.jsonl.gz", tmp_path / "a")


def test_the_scripts_export_names_and_deleted_status_are_the_workers() -> None:
    backup = (ROOT / "workers/app/src/hosted_backup.js").read_text("utf-8")
    status = (ROOT / "workers/app/src/tenant_status.js").read_text("utf-8")

    assert f'REGISTRY_EXPORT = "{pull_hosted_backup.REGISTRY_EXPORT}";' in backup
    assert f'EXPORT_EXTENSION = "{pull_hosted_backup.EXPORT_EXTENSION}";' in backup
    assert f'DELETED = "{pull_hosted_backup.DELETED}";' in status


# --- encrypted at rest ----------------------------------------------------------------------


def _macos(monkeypatch, tmp_path: Path, filevault: str, tmutil: int) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "fdesetup":
            return subprocess.CompletedProcess(cmd, 0, filevault, "")
        return subprocess.CompletedProcess(cmd, tmutil, "", "" if tmutil == 0 else "denied")

    monkeypatch.setattr(pull_hosted_backup.subprocess, "run", run)
    monkeypatch.setattr(pull_hosted_backup.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(pull_hosted_backup.sys, "platform", "darwin")
    return calls


def test_a_folder_filevault_encrypts_is_left_out_of_time_machine(
    tmp_path: Path, monkeypatch
) -> None:
    calls = _macos(monkeypatch, tmp_path, "FileVault is On.\n", 0)

    assert pull_hosted_backup.at_rest(tmp_path) is None
    assert calls == [["fdesetup", "status"], ["tmutil", "addexclusion", str(tmp_path)]]


def test_filevault_off_is_refused(tmp_path: Path, monkeypatch) -> None:
    calls = _macos(monkeypatch, tmp_path, "FileVault is Off.\n", 0)

    assert "FileVault is not on" in pull_hosted_backup.at_rest(tmp_path)
    assert ["tmutil", "addexclusion", str(tmp_path)] not in calls


def test_a_folder_time_machine_would_copy_is_refused(tmp_path: Path, monkeypatch) -> None:
    _macos(monkeypatch, tmp_path, "FileVault is On.\n", 1)

    assert "Time Machine would copy it" in pull_hosted_backup.at_rest(tmp_path)


# --- on Linux: dm-crypt, and no snapper config snapshots DEST ---------------------------------

# One layout: LUKS under btrfs, /home its own subvolume @home, snapper's "root" config on / only.
CRYPT_ROOT = "/dev/mapper/root"
LSBLK_CRYPT = "btrfs\ncrypt\npart\ndisk\n"  # whatever lsblk -s -no TYPE prints, top to bottom


def _linux(
    monkeypatch,
    tmp_path: Path,
    mounts: dict[str, str] | None = None,
    source: str = f"{CRYPT_ROOT}[/@home]",
    lsblk: str = LSBLK_CRYPT,
    snapper: dict[str, str] | None = None,
) -> list[list[str]]:
    """Linux with `source` under DEST, `lsblk` for it, and `snapper`'s config files by name.

    `mounts` maps a path to the mount point findmnt gives it; DEST and every other path is on /home
    unless it says otherwise (a snapper SUBVOLUME of "/" is on "/").
    """
    calls: list[list[str]] = []
    mounts = {"/": "/"} | (mounts or {})
    configs = tmp_path / "snapper-configs"
    if snapper is not None:
        configs.mkdir()
        for name, text in snapper.items():
            (configs / name).write_text(text, "utf-8")

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "findmnt" and "SOURCE" in cmd:
            return subprocess.CompletedProcess(cmd, 0, source + "\n", "")
        if cmd[0] == "findmnt" and "TARGET" in cmd:
            return subprocess.CompletedProcess(cmd, 0, mounts.get(cmd[-1], "/home") + "\n", "")
        if cmd[0] == "lsblk":
            return subprocess.CompletedProcess(cmd, 0, lsblk, "")
        raise AssertionError(f"unexpected command {cmd}")

    monkeypatch.setattr(pull_hosted_backup.subprocess, "run", run)
    monkeypatch.setattr(pull_hosted_backup.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(pull_hosted_backup.sys, "platform", "linux")
    monkeypatch.setattr(pull_hosted_backup, "SNAPPER_CONFIGS", configs)
    return calls


ROOT_CONFIG = 'SUBVOLUME="/"\nFSTYPE="btrfs"\nALLOW_USERS=""\n'


def test_a_folder_on_luks_that_no_snapper_config_snapshots_passes(
    tmp_path: Path, monkeypatch
) -> None:
    calls = _linux(monkeypatch, tmp_path, snapper={"root": ROOT_CONFIG})

    assert pull_hosted_backup.at_rest(tmp_path) is None
    # The "[/@home]" part of findmnt's source is stripped before lsblk reads the device.
    assert ["lsblk", "-s", "-no", "TYPE", CRYPT_ROOT] in calls
    assert ["findmnt", "-no", "SOURCE", "--target", str(tmp_path)] in calls
    assert ["findmnt", "-no", "TARGET", "--target", "/"] in calls


def test_a_source_with_no_subvolume_part_is_read_as_it_is(tmp_path: Path, monkeypatch) -> None:
    calls = _linux(monkeypatch, tmp_path, source="/dev/mapper/cryptroot")

    assert pull_hosted_backup.at_rest(tmp_path) is None
    assert ["lsblk", "-s", "-no", "TYPE", "/dev/mapper/cryptroot"] in calls


def test_no_snapper_configs_directory_passes(tmp_path: Path, monkeypatch) -> None:
    _linux(monkeypatch, tmp_path, snapper=None)

    assert not pull_hosted_backup.SNAPPER_CONFIGS.exists()
    assert pull_hosted_backup.at_rest(tmp_path) is None


def test_a_folder_on_another_volume_than_home_is_refused_on_linux(
    tmp_path: Path, monkeypatch
) -> None:
    calls = _linux(monkeypatch, tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(pull_hosted_backup.Path, "home", classmethod(lambda cls: home))
    real_stat = Path.stat

    def stat(self, *a, **kw):
        result = real_stat(self, *a, **kw)
        if self == tmp_path:  # DEST, on another device than home
            return type("S", (), {"st_dev": result.st_dev + 1})()
        return result

    monkeypatch.setattr(Path, "stat", stat)

    assert "not on the home folder's volume" in pull_hosted_backup.at_rest(tmp_path)
    assert calls == []


def test_a_folder_not_on_dm_crypt_is_refused(tmp_path: Path, monkeypatch) -> None:
    calls = _linux(monkeypatch, tmp_path, lsblk="btrfs\npart\ndisk\n")

    assert "not on dm-crypt" in pull_hosted_backup.at_rest(tmp_path)
    # Nothing past the encryption check ran.
    assert not any(cmd[:3] == ["findmnt", "-no", "TARGET"] for cmd in calls)


def test_a_device_findmnt_cannot_name_is_refused(tmp_path: Path, monkeypatch) -> None:
    _linux(monkeypatch, tmp_path, source="")

    assert "could not name the device" in pull_hosted_backup.at_rest(tmp_path)


def test_a_snapper_config_on_the_mount_that_holds_dest_is_refused(
    tmp_path: Path, monkeypatch
) -> None:
    # / is the mount holding DEST here, as when @home is not its own subvolume.
    _linux(monkeypatch, tmp_path, mounts={str(tmp_path): "/"}, snapper={"root": ROOT_CONFIG})

    refused = pull_hosted_backup.at_rest(tmp_path)

    assert "snapper config root snapshots /" in refused
    assert "past backup_days" in refused


def test_one_snapper_config_among_several_that_snapshots_dest_refuses(
    tmp_path: Path, monkeypatch
) -> None:
    _linux(
        monkeypatch,
        tmp_path,
        mounts={"/data": "/data"},
        snapper={
            "root": ROOT_CONFIG,
            "data": "# the data volume\nSUBVOLUME='/data'\n",
            "home": "SUBVOLUME=/home\n",
        },
    )

    assert "snapper config home snapshots /home" in pull_hosted_backup.at_rest(tmp_path)


# --- any other platform ----------------------------------------------------------------------


def test_a_platform_that_is_neither_a_mac_nor_linux_is_refused(tmp_path: Path, monkeypatch) -> None:
    calls = _linux(monkeypatch, tmp_path)
    monkeypatch.setattr(pull_hosted_backup.sys, "platform", "win32")

    assert "win32" in pull_hosted_backup.at_rest(tmp_path)
    assert calls == []
