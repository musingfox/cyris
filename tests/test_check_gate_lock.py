"""`scripts/check.sh`'s gate takes one lock per checkout, so two gates never share `coverage/`.

Each test runs a copy of the script in `tmp_path`, with the gate's body swapped for a short
command through `CHECK_GATE_BODY`. The lock path comes from the script's own directory, so a copy
never meets the lock of the gate that is running this suite.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WAIT_SECONDS = 20.0
# A body that outlives its shell: it records its own pid, starts a child that keeps running, and
# waits on it, so the test can kill the shell alone and leave the child behind.
HOLDING_BODY = 'echo ready > "$READY"; sleep 60 & echo $! > "$CHILD"; wait'


@pytest.fixture
def checkout(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts" / "check.sh", scripts / "check.sh")
    return tmp_path


def _env(checkout: Path, body: str) -> dict[str, str]:
    return {
        **os.environ,
        "CHECK_GATE_BODY": body,
        "READY": str(checkout / "ready"),
        "CHILD": str(checkout / "child"),
    }


def _start(checkout: Path, body: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        ["bash", str(checkout / "scripts" / "check.sh"), *args],
        env=_env(checkout, body),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _run(checkout: Path, body: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(checkout / "scripts" / "check.sh"), *args],
        env=_env(checkout, body),
        capture_output=True,
        text=True,
        timeout=WAIT_SECONDS,
    )


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


def _reap(checkout: Path, holder: subprocess.Popen) -> None:
    child = checkout / "child"
    if child.exists():
        with contextlib.suppress(ProcessLookupError, ValueError):
            os.kill(int(child.read_text()), signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(holder.pid, signal.SIGKILL)
    holder.communicate()


@pytest.fixture
def holder(checkout):
    proc = _start(checkout, HOLDING_BODY)
    try:
        _wait_for(checkout / "ready")
        yield proc
    finally:
        _reap(checkout, proc)


def test_second_gate_fails_at_once_and_names_the_holder(checkout, holder):
    started = time.monotonic()
    second = _run(checkout, "echo second ran")

    assert second.returncode != 0
    assert time.monotonic() - started < WAIT_SECONDS / 2
    assert str(holder.pid) in second.stderr
    assert "second ran" not in second.stdout


def test_gate_runs_again_once_the_first_has_finished(checkout):
    first = _run(checkout, "echo first ran")
    second = _run(checkout, "echo second ran")

    assert first.returncode == 0
    assert second.returncode == 0
    assert "second ran" in second.stdout


def test_a_failing_gate_still_releases_the_lock(checkout):
    assert _run(checkout, "exit 3").returncode == 3
    assert _run(checkout, "echo again").returncode == 0


def test_gate_runs_after_the_holder_was_killed_with_sigkill(checkout, holder):
    child = int((checkout / "child").read_text())
    os.kill(holder.pid, signal.SIGKILL)
    holder.wait()
    # The orphan is still alive: killing the shell does not stop what it started (a known limit).
    os.kill(child, 0)

    after = _run(checkout, "echo after kill")

    assert after.returncode == 0
    assert "after kill" in after.stdout


def test_lighter_modes_take_no_lock(checkout, holder):
    # `lint` would run uv and ruff; an unknown mode reaches the usage branch without either.
    other = _run(checkout, "echo gate body", "nope")

    assert other.returncode == 2
    assert "usage" in other.stderr
    assert "gate body" not in other.stdout


def test_lock_is_not_the_rex_check_lock_and_is_git_ignored(checkout, holder):
    assert not (checkout / "rex-check.lock").exists()
    ignored = subprocess.run(["git", "check-ignore", "-q", ".gate.lock"], cwd=ROOT)
    assert ignored.returncode == 0
    assert any(p.name == ".gate.lock" for p in checkout.iterdir())
