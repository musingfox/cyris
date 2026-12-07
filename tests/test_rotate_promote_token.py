"""`scripts/rotate_promote_token.sh`, run against stub commands.

The owner runs it, never a test or an agent, so this holds what it promises (ADR-0072): a new
vote value and a new sync value each reach both Workers' secrets on stdin and never in argv or on
screen, wrangler reads no `.env`, and `check-old` passes only against a server that answers as the
promote Worker and refuses the old value on every route. `check-old` runs the real curl against a
local server, so what is asserted is what the server received.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/rotate_promote_token.sh"
OLD = "0ld" * 21 + "x"

# Records its argv and stdin, one JSON line per call.
STUB = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps({"args": args, "stdin": stdin}) + "\\n")
"""

# Records its argv, then is the real curl, which reads the same stdin.
CURL = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:]}) + "\\n")
os.execv(%r, ["curl", *sys.argv[1:]])
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("bun", STUB), ("curl", CURL % shutil.which("curl"))):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    # Unreadable, so a script that read it would fail rather than pass.
    dotenv = tmp_path / ".env"
    dotenv.write_text("CYRIS_PROMOTE_TOKEN=" + OLD + "\n")
    dotenv.chmod(0)
    yield tmp_path
    dotenv.chmod(0o600)


def run(repo, answers, *args, **env):
    calls = repo / "calls.jsonl"
    done = subprocess.run(
        ["bash", str(repo / "scripts" / SCRIPT.name), *args],
        input=answers,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{repo / 'bin'}:/usr/bin:/bin",
            "HOME": str(repo),
            "CALLS": str(calls),
            **env,
        },
    )
    logged = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    return done, logged


def _put(name, config):
    return ["x", "wrangler", "secret", "put", name, "--config", config, "--env-file", "/dev/null"]


def test_each_bearer_reaches_both_workers_on_stdin_only(repo):
    done, calls = run(repo, "yes\n")

    assert done.returncode == 0, done.stderr
    promote, app = "workers/promote/wrangler.toml", "wrangler.toml"
    assert [c["args"] for c in calls] == [
        _put("PROMOTE_VOTE_TOKEN", promote),
        _put("CYRIS_PROMOTE_VOTE_TOKEN", app),
        _put("PROMOTE_SYNC_TOKEN", promote),
        _put("CYRIS_PROMOTE_SYNC_TOKEN", app),
    ]
    vote, sync = calls[0]["stdin"], calls[2]["stdin"]
    assert re.fullmatch(r"[0-9a-f]{64}", vote)
    assert re.fullmatch(r"[0-9a-f]{64}", sync)
    assert vote != sync
    assert calls[1]["stdin"] == vote
    assert calls[3]["stdin"] == sync
    for token in (vote, sync):
        assert not any(token in arg for c in calls for arg in c["args"])
        assert token not in done.stdout + done.stderr
    (repo / ".env").chmod(0o600)
    assert (repo / ".env").read_text() == "CYRIS_PROMOTE_TOKEN=" + OLD + "\n"


def test_each_rotation_makes_its_own_value(repo):
    _, first = run(repo, "yes\n")
    os.remove(repo / "calls.jsonl")
    _, second = run(repo, "yes\n")

    assert first[0]["stdin"] != second[0]["stdin"]
    assert first[2]["stdin"] != second[2]["stdin"]


def test_nothing_is_set_without_a_yes(repo):
    done, calls = run(repo, "no\n")

    assert done.returncode != 0
    assert calls == []


def test_a_failed_app_put_is_not_reported_as_rotated(repo):
    (repo / "bin" / "bun").write_text(
        STUB + "if 'CYRIS_PROMOTE_SYNC_TOKEN' in args:\n    sys.exit(1)\n"
    )

    done, _ = run(repo, "yes\n")

    assert done.returncode != 0
    assert "Rotated" not in done.stdout


ROUTES = [("GET", "/promotions"), ("POST", "/promote"), ("POST", "/ack")]
NOT_FOUND = (404, '{"error":"not found"}')
REFUSED = (401, '{"error":"unauthorized"}')


@pytest.fixture
def server():
    """A server that answers as the promote Worker until a test says otherwise."""
    seen = []
    answers = {"unknown": NOT_FOUND, "route": REFUSED}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.answer()

        def do_POST(self):
            self.answer()

        def answer(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.append((self.command, self.path, self.headers.get("Authorization")))
            known = any(self.path.endswith(path) for _, path in ROUTES)
            status, body = answers["route" if known else "unknown"]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        httpd.url = f"http://127.0.0.1:{httpd.server_port}"
        httpd.seen, httpd.answers = seen, answers
        yield httpd
        httpd.shutdown()


def check_old(repo, url, old=OLD):
    return run(repo, f"{url}\n{old}\n", "check-old")


def test_check_old_asks_every_route_and_passes_when_all_refuse(repo, server):
    done, calls = check_old(repo, server.url + "/")

    assert done.returncode == 0, done.stderr
    assert "PASS" in done.stdout
    assert server.seen == [
        ("GET", "/not-a-route", None),
        *[(method, path, f"Bearer {OLD}") for method, path in ROUTES],
    ]
    assert not any(OLD in arg for c in calls for arg in c["args"])
    assert OLD not in done.stdout + done.stderr


def test_check_old_sends_quotes_and_backslashes_as_typed(repo, server):
    # A mangled value is refused like any wrong one, so it would pass without testing OLD.
    old = r'a"b\c\"d'

    done, calls = check_old(repo, server.url + r'/pre"fix\x', old)

    assert done.returncode == 0, done.stderr
    assert [(path, auth) for _, path, auth in server.seen[1:]] == [
        (r'/pre"fix\x' + path, f"Bearer {old}") for _, path in ROUTES
    ]
    assert not any(old in arg for c in calls for arg in c["args"])


def test_check_old_sends_nothing_to_a_server_that_refuses_every_route(repo, server):
    # A mistyped URL, or the rss or newsletter Worker: each asks for a token before it routes.
    server.answers["unknown"] = REFUSED

    done, _ = check_old(repo, server.url)

    assert done.returncode != 0
    assert "PASS" not in done.stdout
    assert [auth for _, _, auth in server.seen] == [None]


@pytest.mark.parametrize("answer", [(200, "[]"), (401, "<h1>Unauthorized</h1>")])
def test_check_old_fails_unless_each_route_refuses_as_the_worker_does(repo, server, answer):
    server.answers["route"] = answer

    done, _ = check_old(repo, server.url)

    assert done.returncode != 0
    assert "PASS" not in done.stdout
    assert len(server.seen) == 1 + len(ROUTES)
