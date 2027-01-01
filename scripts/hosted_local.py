#!/usr/bin/env python3
"""The hosted Worker, `cyris-hosted`, on this machine, with a test reader and a door for a browser.

`serve` starts the fakes of tests/e2e, the Worker from wrangler.hosted.toml under wrangler's test
harness (Flagship on, no run container) and the door (tests/e2e/door.py), makes a test reader,
prints how to reach it, and stays up. `account` makes another reader on that instance. `check`
runs `serve` and drives it through the door. It needs what the end-to-end suite needs, Docker
aside: uvx, node and the built modules (`scripts/check.sh build`). Never collected by pytest.
"""

import argparse
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parent.parent
_TESTS = str(ROOT / "tests")
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

from e2e import door, editions, harness  # noqa: E402

# grade A: outlasts a working day, so `account` is not refused on an instance left up since morning.
ACCESS_TOKEN_SECONDS = 24 * 3600
# The invented feed the fakes serve, for the wizard's "add a feed by address".
FEED_URL = "https://feeds.e2e.test/rss"
ARTICLE_AGES_H = (1, 2, 3)
# The door's files, under the run directory: a second mitmdump beside the fakes'.
DOOR_DIR = "door"
CONNECTIONS = "connections.jsonl"
# grade A: the three starts' own limits together (harness.py).
START_SECONDS = 2 * harness.PROXY_START_SECONDS + harness.WORKER_START_SECONDS
# grade A: past the 15 and 10 seconds harness.py gives the Worker and each proxy to stop.
STOP_SECONDS = 60
# grade A: how long a stopped process may take to leave the process table.
EXIT_SECONDS = 5
LOG_TAIL_CHARS = 3000


def sample_feed(now: datetime) -> editions.Feed:
    return editions.Feed(
        name="e2e feed",
        url=FEED_URL,
        items=tuple(
            {
                "title": f"Sample article {hours}h",
                "url": f"https://news.e2e.test/posts/sample-{hours}",
                "content": f"An invented article from {hours} hours ago.",
                "published_at": (now - timedelta(hours=hours)).isoformat(),
            }
            for hours in ARTICLE_AGES_H
        ),
    )


def new_reader(front: str, run_dir: Path) -> dict:
    """A test reader, made as the operator makes one (ADR-0128): `{email, link, expires_at}`."""
    token = (run_dir / "access.jwt").read_text(encoding="utf-8")
    with harness.local_client() as client:
        answer = client.post(
            f"{front}/hosted/test-account",
            headers={"Host": editions.OPERATOR_HOST, "Cf-Access-Jwt-Assertion": token},
        )
    if answer.status_code != 200:
        raise RuntimeError(f"no test reader was made: {answer.status_code} {answer.text}")
    return answer.json()


def ready_object(*, proxy: str, reader: dict, feed: str, run_dir: Path, ca: Path) -> dict:
    return {
        "proxy": proxy,
        "origin": editions.READER_ORIGIN,
        "email": reader["email"],
        "link": reader["link"],
        "expires_at": reader["expires_at"],
        "feed": feed,
        "run_dir": str(run_dir),
        "ca": str(ca),
    }


@contextmanager
def run_directory(named: Path | None) -> Iterator[Path]:
    """The caller's directory, which is kept, or a temporary one, which is not."""
    if named is None:
        with tempfile.TemporaryDirectory(prefix="cyris-hosted-local-") as temp:
            yield Path(temp).resolve()
        return
    run_dir = named.resolve()
    # The harness reads an old run's `proxy.ready` and `worker.ready` as readiness.
    if run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir())):
        raise SystemExit(f"--run-dir {run_dir} exists and is not an empty directory")
    run_dir.mkdir(parents=True, exist_ok=True)
    yield run_dir


@contextmanager
def browser_door(door_dir: Path, front: str) -> Iterator[tuple[str, Path]]:
    """The door in front of the Worker at `front`; yields (proxy URL, CA file)."""
    door_dir.mkdir()
    address = urlsplit(front)
    script = door_dir / "script.json"
    script.write_text(
        json.dumps(
            {
                "ready": str(door_dir / "proxy.ready"),
                "reader_host": editions.READER_HOST,
                "front": [address.hostname, address.port],
                "connections": str(door_dir / CONNECTIONS),
            }
        ),
        encoding="utf-8",
    )
    with harness._proxy(door_dir, script, addon=Path(door.__file__)) as proxy:
        yield proxy


@contextmanager
def instance(run_dir: Path) -> Iterator[dict]:
    """The fakes, the hosted Worker and the door, with one test reader; yields the ready object."""
    feed = sample_feed(datetime.now(UTC))
    scenario = harness.Scenario(
        settings={},
        sources=[],
        rss_rows=[],
        newsletters=[],
        llm=editions._model_answers([feed]),
        feeds={feed.url: list(feed.items)},
        access_token_seconds=ACCESS_TOKEN_SECONDS,
    )
    with (
        harness.fakes(run_dir, scenario) as (proxy_url, ca_file),
        harness.worker_edition(
            run_dir,
            editions.HOSTED_CONFIG,
            editions.HOSTED_SECRETS,
            proxy_url,
            ca_file,
            flagship=True,
        ) as doors,
        browser_door(run_dir / DOOR_DIR, doors["url"]) as (proxy, ca),
    ):
        reader = new_reader(doors["url"], run_dir)
        yield ready_object(proxy=proxy, reader=reader, feed=feed.url, run_dir=run_dir, ca=ca)


def serve(named: Path | None, ready_file: Path | None) -> int:
    try:
        with run_directory(named) as run_dir, instance(run_dir) as ready:
            try:
                if ready_file is not None:
                    # Renamed into place, so a waiting caller never reads it half written.
                    part = ready_file.with_name(ready_file.name + ".part")
                    part.write_text(json.dumps(ready), encoding="utf-8")
                    part.replace(ready_file)
                print(json.dumps(ready), flush=True)
                while True:
                    signal.pause()
            finally:
                # Left behind, it would read as ready to whoever waits for the next run's.
                if ready_file is not None:
                    ready_file.unlink(missing_ok=True)
    except KeyboardInterrupt:
        return 0


def account(ready_file: Path) -> int:
    try:
        run_dir = Path(json.loads(ready_file.read_text(encoding="utf-8"))["run_dir"])
        front = json.loads((run_dir / "worker.ready").read_text(encoding="utf-8"))["url"]
        reader = new_reader(front, run_dir)
    except (OSError, ValueError, KeyError, TypeError, httpx.TransportError) as e:
        raise SystemExit(
            f"no hosted instance is running for {ready_file}: {type(e).__name__}: {e}"
        ) from None
    except RuntimeError as e:
        raise SystemExit(str(e)) from None
    print(json.dumps({key: reader[key] for key in ("email", "link", "expires_at")}))
    return 0


def _processes() -> list[tuple[int, int, int, str]]:
    """Every process as (pid, parent, group, state). No arguments: they may hold a secret."""
    table = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,pgid=,stat="], capture_output=True, text=True, check=True
    ).stdout
    rows = [line.split() for line in table.splitlines()]
    return [(int(pid), int(parent), int(group), state) for pid, parent, group, state in rows]


def _descendants(root: int) -> dict[int, int]:
    """`root` and every process under it, as pid -> group."""
    rows = _processes()
    found = {pid: group for pid, _, group, _ in rows if pid == root}
    parents = [root]
    while parents:
        parent = parents.pop()
        for pid, ppid, group, _ in rows:
            if ppid == parent and pid not in found:
                found[pid] = group
                parents.append(pid)
    return found


def _stop(proc: subprocess.Popen) -> list[int]:
    """Stop `serve` with SIGTERM, and answer the pids of it and under it that outlived it,
    killing them."""
    ours = _descendants(proc.pid)
    groups = set(ours.values()) | {proc.pid}
    proc.terminate()
    with suppress(subprocess.TimeoutExpired):
        proc.wait(STOP_SECONDS)
    deadline = time.monotonic() + EXIT_SECONDS
    while True:
        left = [
            pid
            for pid, _, group, state in _processes()
            if (pid in ours or group in groups) and not state.startswith("Z")
        ]
        if not left or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    for pid in left:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    proc.wait()
    return left


def _listening(url: str) -> bool:
    address = urlsplit(url)
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((address.hostname, address.port)) == 0


def check() -> int:
    began = time.monotonic()
    step = "start serve"
    with tempfile.TemporaryDirectory(prefix="cyris-hosted-local-check-") as temp:
        run_dir, ready_file, log = (
            Path(temp) / name for name in ("run", "ready.json", "serve.log")
        )
        with log.open("w") as out:
            proc = subprocess.Popen(
                [sys.executable, __file__, "serve", "--run-dir", run_dir, "--ready", ready_file],
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            deadline = time.monotonic() + START_SECONDS
            while not ready_file.exists():
                assert proc.poll() is None, f"serve exited {proc.returncode}"
                assert time.monotonic() < deadline, "serve was not ready in time"
                time.sleep(0.1)
            ready = json.loads(ready_file.read_text(encoding="utf-8"))
            doors = json.loads((run_dir / "worker.ready").read_text(encoding="utf-8"))
            connections = run_dir / DOOR_DIR / CONNECTIONS
            trusted = ssl.create_default_context(cafile=ready["ca"])
            with httpx.Client(
                base_url=ready["origin"],
                proxy=ready["proxy"],
                verify=trusted,
                trust_env=False,
                timeout=30,
            ) as browser:
                step = "open the link and sign in"
                session = editions.sign_in(browser.request, ready["link"])
                step = "follow to the wizard"
                assert 'id="o-steps"' in editions.open_onboarding(browser.request, session)
                opened = connections.read_text(encoding="utf-8")
                front = urlsplit(doors["url"])
                assert set(opened.splitlines()) == {json.dumps([front.hostname, front.port])}, (
                    f"the door connected elsewhere: {opened}"
                )
                for what, url in (
                    ("another host", "https://other.e2e.test/"),
                    ("the reader host on another port", f"{ready['origin']}:8443/"),
                ):
                    step = f"refuse {what}"
                    answer = browser.get(url)
                    assert (answer.status_code, answer.content) == (403, door.REFUSAL), answer
                    assert connections.read_text(encoding="utf-8") == opened, "a connection opened"

            step = "make a second reader with `account`"
            made = subprocess.run(
                [sys.executable, __file__, "account", "--ready", ready_file],
                capture_output=True,
                text=True,
                timeout=STOP_SECONDS,
            )
            assert made.returncode == 0, made.stderr
            second = json.loads(made.stdout)
            assert second["email"] != ready["email"], second
            assert second["link"].startswith(f"{ready['origin']}/login/confirm#"), second

            step = "stop everything"
            left = _stop(proc)
            assert proc.returncode == 0, f"serve exited {proc.returncode}"
            assert not left, f"processes outlived serve: {left}"
            up = [url for url in (ready["proxy"], *doors.values()) if _listening(url)]
            assert not up, f"still listening: {up}"
            assert not ready_file.exists(), "the ready file was left behind"
        except Exception as e:
            logs = ("worker.log", "proxy.log", f"{DOOR_DIR}/proxy.log")
            for path in (log, *(run_dir / name for name in logs)):
                if path.exists():
                    tail = path.read_text(encoding="utf-8", errors="replace")[-LOG_TAIL_CHARS:]
                    print(f"--- {path.name} (tail) ---\n{tail}", file=sys.stderr)
            raise SystemExit(f'check failed at "{step}": {type(e).__name__}: {e}') from None
        finally:
            if proc.poll() is None:
                _stop(proc)
    print(f"check passed in {time.monotonic() - began:.1f} s")
    return 0


def _stop_on_signals() -> None:
    """SIGINT, SIGTERM and SIGHUP unwind the run once: a second one must not cut the stopping
    short. SIGHUP is a closed terminal tab, which would otherwise end this process alone: the
    Worker and both proxies run in sessions of their own (harness.py) and would stay up."""
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def stop(*_: object) -> None:
        for caught in signals:
            signal.signal(caught, signal.SIG_IGN)
        raise KeyboardInterrupt

    for caught in signals:
        signal.signal(caught, stop)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    serving = commands.add_parser("serve", help="start an instance with one test reader")
    serving.add_argument("--run-dir", type=Path, help="an empty directory, kept for its logs")
    serving.add_argument("--ready", type=Path, help="a file to write what is printed, once up")
    another = commands.add_parser("account", help="make another reader on a running instance")
    another.add_argument("--ready", type=Path, required=True, help="what `serve --ready` wrote")
    commands.add_parser("check", help="start an instance, drive it through its door, stop it")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(args.run_dir, args.ready)
    if args.command == "account":
        return account(args.ready)
    return check()


if __name__ == "__main__":
    _stop_on_signals()
    sys.exit(main())
