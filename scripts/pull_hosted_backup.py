"""Pull the newest day's hosted backups from R2 to this machine, and rotate the local copies.

    CLOUDFLARE_ACCOUNT_ID=<trial account id> uv run python scripts/pull_hosted_backup.py [DEST]

The second copy of the hosted backups (ADR-0066, docs/hosted-tenants.md §11.5), run once a day by
a LaunchAgent on a Mac or a systemd timer on Linux. DEST defaults to ~/cyris-hosted-backup and holds
one folder per UTC date, each the `<tenant>.jsonl.gz` and `_registry.jsonl.gz` exports the Worker
wrote that day to the backup bucket, which CYRIS_HOSTED_BACKUP_BUCKET names and must be set to, as
CLOUDFLARE_ACCOUNT_ID must (wrangler.hosted.toml holds only a placeholder for it, ADR-0087). The
registry's export is written last (hosted_backup.js `backupAll`), so a day whose `_registry` is in
R2 is a backup that reached its end, and its `tenants` table names every export of that day: each
tenant but a deleted one.

The newest day is today's UTC date, or yesterday's while today's backup has not reached its end.
Each export of it is downloaded into DEST/.incoming, read whole by backup_to_sqlite.py's reader
(gzip, every line, the end line's counts), and only when every one has read does the folder take
the day's name. A day already held is not downloaded again, so a second run in a day changes
nothing.

Then it keeps the sets of the newest `local_daily_copies` dates, and the newest set of each of the
`local_weekly_copies` newest ISO weeks among the older ones, and deletes the rest. It never keeps a
set on or after the `backup_days`th day after its date, the day R2's lifecycle rule expires those
exports (scripts/r2_backup_lifecycle.sh), so a deleted reader's data leaves this machine no later
than it leaves R2. All three numbers are workers/app/src/hosted_legal.json's. That age cap is the
first thing every run does, before it reads CLOUDFLARE_ACCOUNT_ID or the copy counts, takes the
lock or makes DEST, so a run that then fails still enforces it. It needs only `backup_days`, and
when the file or that key cannot be read it uses AGE_CAP_FALLBACK_DAYS instead of deleting
nothing. Every other set is deleted only after the newest day's set is held.

The privacy policy says these copies are encrypted at rest by the disk's encryption and deleted by
`backup_days`, so DEST must be on the volume of the home folder, and the volume must be encrypted.
On a Mac that is FileVault on (`fdesetup status`), with DEST left out of Time Machine (`tmutil
addexclusion`). On Linux the block device under DEST must be on dm-crypt (`findmnt`, `lsblk -s`),
and no snapper config in /etc/snapper/configs may snapshot the mount that holds DEST, since its
snapshots would keep a deleted set past `backup_days`. On any other platform, or otherwise, the
script refuses. It reads R2 with the operator's own wrangler login, never through the Worker.

Prints one line, `<UTC time> <what it did>`, and exits 0 on success. A failure prints one line,
`<UTC time> FAILED: <why>`, on stderr and exits 1, with nothing of the newest day kept and no set
deleted but by the age cap. Exit 2 is a usage error. Each file is flushed to disk before it takes
its name, and DEST's folder before the day's folder does, so a power cut leaves no truncated file
that a later run would count as held.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zlib
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGAL = ROOT / "workers/app/src/hosted_legal.json"
WRANGLER_CONFIG = ROOT / "wrangler.hosted.toml"
DEFAULT_DEST = Path.home() / "cyris-hosted-backup"
# The backup bucket's name, the deployment's own: wrangler.hosted.toml holds only a placeholder.
BUCKET_ENV = "CYRIS_HOSTED_BACKUP_BUCKET"
# hosted_backup.js REGISTRY_EXPORT and EXPORT_EXTENSION, and tenant_status.js DELETED: the test
# holds each equal to the Worker's.
REGISTRY_EXPORT = "_registry"
EXPORT_EXTENSION = "jsonl.gz"
DELETED = "deleted"
# What `wrangler r2 object get` prints when R2 answers 404 (wrangler 4.151.3, cli.js `objectGet`).
ABSENT = "The specified key does not exist."
# grade A: a download is one export of at most 32 MiB (sqlite_dump.js MAX_DUMP_BYTES); ten minutes
# leaves a slow connection room and still ends a hung one before the next day's run.
FETCH_TIMEOUT_SECONDS = 600
# grade A: the age cap's `backup_days` when hosted_legal.json cannot give one. 30 is the number the
# file holds and R2's lifecycle rule uses (scripts/r2_backup_lifecycle.sh), and the privacy policy's
# deadline; deleting nothing would break that promise, and refusing to run would too.
AGE_CAP_FALLBACK_DAYS = 30
STAGING = ".incoming"
LOCK = ".lock"
SET_NAME = re.compile(r"\d{4}-\d{2}-\d{2}")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# findmnt prints a btrfs subvolume mount's source as `/dev/mapper/root[/@home]`.
SUBVOL_SUFFIX = re.compile(r"\[[^\]]*\]$")
SNAPPER_CONFIGS = Path("/etc/snapper/configs")
SNAPPER_SUBVOLUME = re.compile(r"SUBVOLUME\s*=\s*[\"']?(?P<path>[^\"']+?)[\"']?")

_spec = importlib.util.spec_from_file_location(
    "backup_to_sqlite", Path(__file__).resolve().parent / "backup_to_sqlite.py"
)
backup_to_sqlite = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup_to_sqlite)

# Downloads R2 object `key` of the bucket to `path`: True when it did, False when R2 has no such
# object. Raises PullError on anything else.
Fetch = Callable[[str, Path], bool]


class PullError(Exception):
    """A failure, said in the one line the operator reads."""


def _count(legal: object, key: str) -> int:
    value = legal.get(key) if isinstance(legal, dict) else None
    if type(value) is not int or value < 1:
        raise PullError(f"{key} in {LEGAL.name} is not a positive whole number: {value!r}")
    return value


def retention(legal: dict) -> tuple[int, int, int]:
    """`local_daily_copies`, `local_weekly_copies` and `backup_days` from hosted_legal.json."""
    daily, weekly, days = (
        _count(legal, key) for key in ("local_daily_copies", "local_weekly_copies", "backup_days")
    )
    return daily, weekly, days


def age_limit(legal_file: Path) -> int:
    """`backup_days` alone, or AGE_CAP_FALLBACK_DAYS when `legal_file` or that key will not do.

    The age cap must not wait on any other number, or on the file reading at all.
    """
    try:
        return _count(json.loads(legal_file.read_text("utf-8")), "backup_days")
    except (OSError, ValueError, PullError):
        return AGE_CAP_FALLBACK_DAYS


def kept(dates: Iterable[date], today: date, daily: int, weekly: int, days: int) -> set[date]:
    """Which of the local sets, by date, the rotation keeps on UTC date `today`.

    The newest `daily` dates under `days` days old, then the newest date of each of the newest
    `weekly` ISO weeks among the older ones. A set `days` or more days old is never kept: R2
    expires that day's exports on that day too.
    """
    fresh = sorted((d for d in dates if (today - d).days < days), reverse=True)
    keep = set(fresh[:daily])
    weeks: set[tuple[int, int]] = set()
    for d in fresh[daily:]:
        week = d.isocalendar()[:2]
        if week not in weeks and len(weeks) < weekly:
            weeks.add(week)
            keep.add(d)
    return keep


def held(dest: Path) -> dict[date, Path]:
    """Every day's set in `dest`: a folder named by its UTC date, made only once complete."""
    sets = {}
    for path in dest.iterdir():
        if path.is_dir() and SET_NAME.fullmatch(path.name):
            try:
                sets[date.fromisoformat(path.name)] = path
            except ValueError:
                continue
    return sets


def wrangler_fetch(key: str, path: Path) -> bool:
    """`Fetch` through `wrangler r2 object get`, with the operator's login and no .env.

    Wrangler reads no .env (--env-file /dev/null): production's token must not act on the trial
    account, as in scripts/r2_backup_lifecycle.sh.
    """
    cmd = [
        "bun", "x", "wrangler", "r2", "object", "get", f"{os.environ[BUCKET_ENV]}/{key}",
        "--file", str(path), "--remote",
        "--config", str(WRANGLER_CONFIG), "--env-file", "/dev/null",
    ]  # fmt: skip
    try:
        done = subprocess.run(
            cmd, cwd=ROOT, capture_output=True, text=True, timeout=FETCH_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PullError(f"{key}: wrangler did not run: {error}") from error
    said = ANSI.sub("", done.stdout + done.stderr)
    if done.returncode == 0:
        return True
    if ABSENT in said:
        return False
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    raise PullError(f"{key}: wrangler exited {done.returncode}: {(lines or [''])[-1][:300]}")


def _said(cmd: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        return -1, str(error)
    return done.returncode, (done.stdout + done.stderr).strip()


def _at_rest_macos(dest: Path) -> str | None:
    code, said = _said(["fdesetup", "status"])
    if "FileVault is On." not in said:
        return f"FileVault is not on: fdesetup status said {said[:200]!r}"
    code, said = _said(["tmutil", "addexclusion", str(dest)])
    if code != 0:
        return f"tmutil addexclusion {dest} failed, so Time Machine would copy it: {said[:200]}"
    return None


def _mount_of(path: Path | str) -> tuple[str | None, str]:
    """`findmnt -no TARGET --target path`: the mount point holding it, or None and why not."""
    code, said = _said(["findmnt", "-no", "TARGET", "--target", str(path)])
    if code != 0 or not said:
        return None, said[:200]
    return said.splitlines()[0].strip(), ""


def _snapper_subvolumes(configs: Path) -> list[tuple[str, str]]:
    """Every `SUBVOLUME=` of the snapper config files in `configs`, as (file name, subvolume)."""
    found = []
    for config in sorted(configs.iterdir()):
        if not config.is_file():
            continue
        for line in config.read_text("utf-8", errors="replace").splitlines():
            match = SNAPPER_SUBVOLUME.fullmatch(line.strip())
            if match:
                found.append((config.name, match["path"]))
    return found


def _at_rest_linux(dest: Path) -> str | None:
    code, said = _said(["findmnt", "-no", "SOURCE", "--target", str(dest)])
    source = SUBVOL_SUFFIX.sub("", said.splitlines()[0].strip()) if code == 0 and said else ""
    if not source:
        return f"findmnt could not name the device under {dest}: {said[:200]!r}"
    code, said = _said(["lsblk", "-s", "-no", "TYPE", source])
    if code != 0 or "crypt" not in said.split():
        return f"{source} under {dest} is not on dm-crypt (LUKS): lsblk -s said {said[:200]!r}"
    try:
        subvolumes = _snapper_subvolumes(SNAPPER_CONFIGS) if SNAPPER_CONFIGS.is_dir() else []
    except OSError as error:
        return f"{SNAPPER_CONFIGS} does not read, so snapper may snapshot {dest}: {error}"
    if not subvolumes:
        return None
    mount, why = _mount_of(dest)
    if mount is None:
        return f"findmnt could not name the mount of {dest}: {why!r}"
    for name, subvolume in subvolumes:
        snapped, why = _mount_of(subvolume)
        if snapped is None:
            return f"findmnt could not name the mount of {subvolume} (snapper {name}): {why!r}"
        if snapped == mount:
            return (
                f"snapper config {name} snapshots {subvolume}, the mount that holds {dest}, "
                "so its snapshots would keep a deleted set past backup_days"
            )
    return None


def at_rest(dest: Path) -> str | None:
    """Why `dest` would not hold the copies as the privacy policy says, or None when it does.

    It must be on the home folder's volume, and that volume must be encrypted, which the policy
    says. On a Mac that is FileVault on, with DEST left out of Time Machine, whose disk would keep
    its own history of every set past `backup_days`; the exclusion is tmutil's sticky one, set
    again on every run, which changes nothing once set. On Linux the block device under DEST must
    sit on dm-crypt, and no snapper config may snapshot the mount that holds DEST, whose snapshots
    would keep a deleted set as Time Machine would. Any other platform is refused.
    """
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return f"{sys.platform} is not a platform whose disk encryption this script can check"
    if dest.stat().st_dev != Path.home().stat().st_dev:
        encrypts = "FileVault encrypts" if sys.platform == "darwin" else "dm-crypt encrypts"
        return f"{dest} is not on the home folder's volume, which {encrypts}"
    if sys.platform == "darwin":
        return _at_rest_macos(dest)
    return _at_rest_linux(dest)


def _read(path: Path, key: str) -> sqlite3.Connection:
    try:
        return backup_to_sqlite.read(path)
    except (
        OSError,
        EOFError,
        ValueError,
        sqlite3.Error,
        zlib.error,  # a gzip stream with a flipped byte inside
        KeyError,  # well-formed JSON of the wrong shape
        TypeError,
        AttributeError,
    ) as error:
        raise PullError(f"{key} is not a complete dump: {error}") from error


def _flush(path: Path) -> None:
    """`path`'s bytes, or a folder's entries, on disk: a rename after this cannot outrun them."""
    fd = os.open(path, os.O_RDONLY)
    try:
        # macOS's fsync stops at the drive's cache; F_FULLFSYNC asks the drive to write through.
        # Linux has no F_FULLFSYNC (its fsync already flushes the drive's cache), so fsync there.
        full = getattr(fcntl, "F_FULLFSYNC", None)
        try:
            if full is None:
                raise AttributeError("fcntl has no F_FULLFSYNC")
            fcntl.fcntl(fd, full)
        except (AttributeError, OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


def _download(fetch: Fetch, staging: Path, key: str) -> Path | None:
    """`key` into `staging`, read whole, under its own name; None when R2 has no such object."""
    name = key.rsplit("/", 1)[1]
    part = staging / f"{name}.part"
    if not fetch(key, part):
        part.unlink(missing_ok=True)
        return None
    _read(part, key).close()
    _flush(part)
    path = staging / name
    os.replace(part, path)
    return path


def pull_day(dest: Path, day: date, fetch: Fetch) -> int | None:
    """Every export of `day` into dest/<day>, each read whole first: how many, or None when R2
    holds no registry export of that day, so its backup has not reached its end."""
    staging = dest / STAGING
    staging.mkdir(mode=0o700)
    try:
        registry = _download(fetch, staging, f"{day}/{REGISTRY_EXPORT}.{EXPORT_EXTENSION}")
        if registry is None:
            return None
        db = _read(registry, registry.name)
        try:
            tenants = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM tenants WHERE status != ? ORDER BY id", (DELETED,)
                )
            ]
        except sqlite3.Error as error:
            raise PullError(f"{day}/{registry.name} has no tenants table: {error}") from error
        finally:
            db.close()
        for tenant in tenants:
            key = f"{day}/{tenant}.{EXPORT_EXTENSION}"
            if _download(fetch, staging, key) is None:
                raise PullError(f"{key} is not in R2, though {day}'s registry lists {tenant}")
        _flush(staging)  # the renames of every export above
        os.replace(staging, dest / day.isoformat())
        _flush(dest)
        return len(tenants) + 1
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _delete(sets: dict[date, Path], drop: Iterable[date]) -> list[date]:
    gone = sorted(drop)
    for d in gone:
        # A run that holds the lock may have deleted it first.
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(sets.pop(d))
    return gone


def age_cap(dest: Path, now: datetime, days: int) -> list[date]:
    """Delete every set in `dest` dated `days` or more days before `now`'s UTC date; those dates.

    Takes no lock and makes nothing: with no `dest` there is nothing to delete, and a set this old
    is one no other run keeps or writes.
    """
    if not dest.is_dir():
        return []
    sets = held(dest)
    today = now.astimezone(UTC).date()
    return _delete(sets, [d for d in sets if (today - d).days >= days])


def pull(
    dest: Path,
    now: datetime,
    fetch: Fetch,
    legal: dict,
    unsafe: Callable[[Path], str | None] = at_rest,
) -> str:
    """One day's pull and rotation into `dest`, at `now`: the line saying what it did."""
    daily, weekly, days = retention(legal)
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest.chmod(0o700)
    # Appending creates the lock once and never writes it, so a second run leaves it as it was.
    with open(dest / LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise PullError(f"another pull holds {dest / LOCK}") from error
        shutil.rmtree(dest / STAGING, ignore_errors=True)
        today = now.astimezone(UTC).date()
        sets = held(dest)
        # main() did this before anything could fail; a caller that is not main() gets it here.
        gone = _delete(sets, [d for d in sets if (today - d).days >= days])
        aged = f"; deleted {', '.join(map(str, gone))} by age" if gone else ""
        refused = unsafe(dest)
        if refused:
            raise PullError(
                f"{refused}; the privacy policy says these copies are encrypted at rest{aged}"
            )

        did = None
        for day in (today, today - timedelta(days=1)):
            if day in sets:
                did = f"{day} already held"
                break
            count = pull_day(dest, day, fetch)
            if count is not None:
                sets[day] = dest / day.isoformat()
                did = f"{day} pulled, {count} exports"
                break
        if did is None:
            raise PullError(
                f"neither {today} nor {today - timedelta(days=1)} has a {REGISTRY_EXPORT} export "
                f"in R2, so no backup of either reached its end{aged}"
            )

        keep = kept(sets, today, daily, weekly, days)
        gone += _delete(sets, [d for d in sets if d not in keep])
    span = f"{min(sets)} to {max(sets)}" if sets else "none"
    deleted = f"; deleted {', '.join(map(str, sorted(gone)))}" if gone else ""
    return f"{did}; holding {len(sets)} sets, {span}{deleted}"


def main(argv: list[str]) -> int:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    dest = Path(argv[0]).expanduser() if argv else DEFAULT_DEST
    now = datetime.now(UTC)
    aged = ""
    try:
        # First, before any check that can fail: the policy's deadline holds whatever else does.
        gone = age_cap(dest, now, age_limit(LEGAL))
        if gone:
            aged = f"; deleted {', '.join(map(str, gone))} by age"
        if not os.environ.get("CLOUDFLARE_ACCOUNT_ID"):
            raise PullError("set CLOUDFLARE_ACCOUNT_ID to the trial account id")
        if not os.environ.get(BUCKET_ENV):
            raise PullError(f"set {BUCKET_ENV} to the backup bucket's name")
        try:
            legal = json.loads(LEGAL.read_text("utf-8"))
        except (OSError, ValueError) as error:
            raise PullError(f"{LEGAL} does not read: {error}") from error
        line = pull(dest, now, wrangler_fetch, legal, at_rest)
    except (PullError, OSError) as error:
        message = str(error)
        if aged and "by age" not in message:
            message += aged
        print(f"{stamp} FAILED: {message}", file=sys.stderr)
        return 1
    print(f"{stamp} {line}{aged}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
