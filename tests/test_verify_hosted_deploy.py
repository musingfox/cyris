"""`scripts/verify-hosted-deploy.sh`: the release's look at the hosted Worker after a deploy.

ADR-0119.

Run against a local server standing in for the two hosts, with `sleep` stubbed so the asks follow
one another at once. The server answers what each test sets: what the operator host's
GET /hosted/build says, behind a stand-in for Access that redirects a request without the service
token, and the status of the reader host's sign-in page.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verify-hosted-deploy.sh"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
CLIENT_ID = "release-check.access"
CLIENT_SECRET = "check-SECRET-value"
# grade A in the script: how many times it asks before the job turns red.
ATTEMPTS = 6


class Production:
    """What the stand-in answers, and how many times each door was asked."""

    def __init__(self) -> None:
        self.build: object = {"git_sha": SHA, "registry_reached": True, "tenants": 2}
        self.build_status = 200
        self.build_delay = 0.0
        self.sign_in_status = 200
        self.asked = {"build": 0, "sign_in": 0}


@pytest.fixture
def production() -> Iterator[tuple[Production, str]]:
    state = Production()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/hosted/build":
                state.asked["build"] += 1
                time.sleep(state.build_delay)
                admitted = (
                    self.headers.get("CF-Access-Client-Id") == CLIENT_ID
                    and self.headers.get("CF-Access-Client-Secret") == CLIENT_SECRET
                )
                if not admitted:
                    self.send_response(302)
                    self.send_header("Location", "https://team.example/cdn-cgi/access/login")
                    self.end_headers()
                    return
                body = (
                    state.build if isinstance(state.build, str) else json.dumps(state.build)
                ).encode()
                self.send_response(state.build_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/login":
                state.asked["sign_in"] += 1
                self.send_response(state.sign_in_status)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _verify(
    tmp_path: Path, origin: str, *, request_seconds: str | None = None, **env: str
) -> tuple[subprocess.CompletedProcess, str]:
    """The script as the hosted job runs it, `sleep` a no-op; with `request_seconds`, curl's
    limit on one request is that instead of the script's own, so a timeout costs a second."""
    if shutil.which("jq") is None:
        pytest.skip("jq is not on PATH")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    if request_seconds is not None:
        curl = shutil.which("curl")
        (bin_dir / "curl").write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "args = sys.argv[1:]\n"
            f"args[args.index('-m') + 1] = {request_seconds!r}\n"
            f"os.execv({curl!r}, [{curl!r}, *args])\n"
        )
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    summary = tmp_path / "summary"
    summary.touch()
    done = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_SHA": SHA,
            "GITHUB_STEP_SUMMARY": str(summary),
            "HOSTED_OPERATOR_URL": origin,
            "HOSTED_READER_URL": origin,
            "CYRIS_HOSTED_ACCESS_CLIENT_ID": CLIENT_ID,
            "CYRIS_HOSTED_ACCESS_CLIENT_SECRET": CLIENT_SECRET,
            **env,
        },
    )
    return done, summary.read_text()


def _leaks(done: subprocess.CompletedProcess, summary: str, origin: str) -> list[str]:
    """What of a host or a credential reached the log: none may, the repository being public."""
    printed = done.stdout + done.stderr + summary
    return [s for s in ("127.0.0.1", origin, CLIENT_ID, CLIENT_SECRET) if s in printed]


def test_a_deploy_production_answers_as_passes_on_the_first_ask(
    tmp_path: Path, production: tuple[Production, str]
) -> None:
    state, origin = production

    done, summary = _verify(tmp_path, origin)

    assert done.returncode == 0, done.stderr
    assert state.asked == {"build": 1, "sign_in": 1}
    assert f"reports {SHA}, the deployed commit" in summary
    assert "holds 2 tenants" in summary
    assert _leaks(done, summary, origin) == []


@pytest.mark.parametrize(
    ("build", "said"),
    [
        (
            {"git_sha": OTHER, "registry_reached": True, "tenants": 2},
            f"reports commit {OTHER}, not the deployed {SHA}",
        ),
        (
            {"git_sha": None, "registry_reached": True, "tenants": 2},
            f"reports commit nothing, not the deployed {SHA}",
        ),
        (
            {"git_sha": SHA, "registry_reached": True, "tenants": 0},
            "the registry holds 0 tenants, not at least 1",
        ),
        (
            {"git_sha": SHA, "registry_reached": False, "tenants": None},
            "the registry was not reached",
        ),
        ("<html>not the Worker</html>", "reports commit nothing"),
    ],
    ids=["another-commit", "no-commit", "no-tenant", "registry-unreached", "not-json"],
)
def test_an_answer_short_of_the_deployed_commit_and_a_tenant_fails_after_every_ask(
    tmp_path: Path, production: tuple[Production, str], build: object, said: str
) -> None:
    state, origin = production
    state.build = build

    done, summary = _verify(tmp_path, origin)

    assert done.returncode == 1
    assert said in done.stderr
    assert state.asked["build"] == ATTEMPTS
    assert summary == ""
    assert _leaks(done, summary, origin) == []


def test_a_sign_in_page_that_is_not_200_fails(
    tmp_path: Path, production: tuple[Production, str]
) -> None:
    state, origin = production
    state.sign_in_status = 503

    done, summary = _verify(tmp_path, origin)

    assert done.returncode == 1
    assert "the reader host's sign-in page answers HTTP 503, not 200" in done.stderr
    assert state.asked["sign_in"] == ATTEMPTS
    assert _leaks(done, summary, origin) == []


def test_a_host_that_never_answers_fails_on_curls_timeout(
    tmp_path: Path, production: tuple[Production, str]
) -> None:
    state, origin = production
    state.build_delay = 3

    done, summary = _verify(tmp_path, origin, request_seconds="1")

    assert done.returncode == 1
    # 28 is curl's "operation timed out".
    assert "no HTTP answer, curl exit code 28" in done.stdout
    assert _leaks(done, summary, origin) == []


def test_a_commit_that_turns_right_within_the_asks_passes(
    tmp_path: Path, production: tuple[Production, str]
) -> None:
    """The registry's object restarts on the new code: the first asks may not reach it."""
    state, origin = production
    state.build = {"git_sha": SHA, "registry_reached": False, "tenants": None}

    def recover() -> None:
        while state.asked["build"] < 2:
            time.sleep(0.01)
        state.build = {"git_sha": SHA, "registry_reached": True, "tenants": 1}

    threading.Thread(target=recover, daemon=True).start()
    done, _ = _verify(tmp_path, origin)

    assert done.returncode == 0, done.stdout + done.stderr
    assert 2 <= state.asked["build"] < ATTEMPTS


def test_a_service_token_access_refuses_is_named_as_such(
    tmp_path: Path, production: tuple[Production, str]
) -> None:
    state, origin = production

    done, summary = _verify(tmp_path, origin, CYRIS_HOSTED_ACCESS_CLIENT_SECRET="wrong-SECRET")

    assert done.returncode == 1
    assert "HTTP 302, Cloudflare Access redirected to its login page" in done.stdout
    assert "wrong-SECRET" not in done.stdout + done.stderr + summary


@pytest.mark.parametrize(
    "name",
    [
        "GITHUB_SHA",
        "HOSTED_OPERATOR_URL",
        "HOSTED_READER_URL",
        "CYRIS_HOSTED_ACCESS_CLIENT_ID",
        "CYRIS_HOSTED_ACCESS_CLIENT_SECRET",
    ],
)
def test_a_value_missing_is_named_before_anything_is_asked(
    tmp_path: Path, production: tuple[Production, str], name: str
) -> None:
    state, origin = production

    done, _ = _verify(tmp_path, origin, **{name: ""})

    assert done.returncode == 1
    assert f"{name} is unset" in done.stderr
    assert state.asked == {"build": 0, "sign_in": 0}


def test_the_service_token_reaches_curl_on_stdin_and_curl_prints_no_headers_or_host() -> None:
    """A header argument shows in the process list; -v echoes the headers, -L follows a
    redirect to another host with them attached, and -S's error text names the host."""
    text = SCRIPT.read_text(encoding="utf-8")
    lines = re.sub(r"\\\n\s*", " ", text).splitlines()
    joined = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    on_argv = [
        line
        for line in joined.splitlines()
        if re.search(r"\$\{?CYRIS_HOSTED_ACCESS_CLIENT_SECRET\b", line)
        and not re.search(r"\bprintf\b.*\|\s*curl\b.*--config -", line)
    ]

    assert on_argv == []
    curls = [line for line in joined.splitlines() if re.search(r"\bcurl\s+-", line)]
    assert len(curls) == 2
    for line in curls:
        assert re.search(r"\bcurl -s\s", line), line
        assert not re.search(r"\s-[a-zA-Z]*[vLS]\b|--verbose|--location|--show-error", line), line
