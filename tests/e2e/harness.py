"""Run cyris against the fakes in `tests/e2e/fakes.py`, and read what they received.

Each cyris process is a subprocess whose environment is built from nothing: the
venv's `cyris` on PATH, HOME and TMPDIR inside the run's directory, the proxy, and
`SSL_CERT_FILE` naming the proxy's own CA alone. Its `cyris.toml` and `.env`
sit together in that directory with fake credentials, because cyris reads the
`.env` beside its config (docs/spec/e2e-egress-fails-closed.md). `run_deployment`
runs one `cyris run` on a Cloudflare deployment; `triage_ui` starts a local
install's server, which the test then drives the way the reader's browser does;
`worker_edition` runs a Worker edition from its Wrangler config, its fetches through the
same proxy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fakes import TEST_SETTINGS, SqliteD1, insert_stored

from cyris.adapters.store.d1 import SCHEMA_PATH
from cyris.adapters.store.settings import D1Settings
from cyris.adapters.store.source_store import D1SourceStore
from cyris.domain.models import SourceConfig, StoredArticle

MITMPROXY = "mitmproxy==12.2.3"
# Its dependencies, each pinned: uvx resolves them fresh on a cold cache otherwise, so a
# new release of any one could change the proxy under the suite. Regenerate with
#   echo mitmproxy==12.2.3 | uv pip compile - --universal --python-version 3.12 \
#     --no-header --no-annotate -o tests/e2e/mitmproxy-constraints.txt
MITMPROXY_CONSTRAINTS = Path(__file__).with_name("mitmproxy-constraints.txt")
FAKES = Path(__file__).with_name("fakes.py")
# The first `uvx` run installs mitmproxy; a warm cache starts it in about a second.
PROXY_START_SECONDS = 180
RUN_SECONDS = 180
UI_START_SECONDS = 60

ACCOUNT_ID = "e2e-account"
DATABASE_ID = "e2e-database"
CF_TOKEN = "e2e-cf-token"
GEMINI_KEY = "e2e-gemini-key"
AIG_TOKEN = "e2e-aig-token"
WORKERS_AI_TOKEN = "e2e-workers-ai-token"
WORKER_TOKEN = "e2e-worker-token"
PROMOTE_SYNC_TOKEN = "e2e-promote-sync-token"
PAGES_PROJECT = "cyris-e2e"
PAGES_UPLOAD_JWT = "e2e-upload-jwt"
APP_WORKER = "cyris-e2e-app"
GIT_SHA = "e2e-build-sha"
# The Cloudflare Access team a Worker edition checks its operator's sign-in against, the
# application's audience, and the one operator it signs in (the fake's token).
ACCESS_TEAM = "team.e2e.test"
ACCESS_AUD = "e2e-access-aud"
OPERATOR = "operator@e2e.test"
HOSTS = {
    "pages_host": f"{PAGES_PROJECT}.pages.dev",
    "rss_host": "rss.e2e.test",
    "newsletter_host": "newsletter.e2e.test",
    "promote_host": "promote.e2e.test",
    "access_host": ACCESS_TEAM,
}
WORKER_DOMAINS = ["digest.e2e.test"]
DISCORD_WEBHOOK = "https://discord.com/api/webhooks/e2e-hook/e2e-hook-token"
_CF_AUTH = ("authorization", f"Bearer {CF_TOKEN}")
_JWT_AUTH = ("authorization", f"Bearer {PAGES_UPLOAD_JWT}")
_WORKER_AUTH = ("authorization", f"Bearer {WORKER_TOKEN}")
_PROMOTE_AUTH = ("authorization", f"Bearer {PROMOTE_SYNC_TOKEN}")
# The one credential header each route's service requires, and its value. Discord's
# credential is the webhook path and the deployed site is public, so neither has one.
CREDENTIALS = {
    "d1_query": _CF_AUTH,
    "pages_deployments_list": _CF_AUTH,
    "pages_upload_token": _CF_AUTH,
    "pages_check_missing": _JWT_AUTH,
    "pages_upload": _JWT_AUTH,
    "pages_upsert_hashes": _JWT_AUTH,
    "pages_deployment_create": _CF_AUTH,
    "pages_deployment_get": _CF_AUTH,
    "pages_project_create": _CF_AUTH,
    "workers_domains": _CF_AUTH,
    "email_send": _CF_AUTH,
    "gemini_generate": ("x-goog-api-key", GEMINI_KEY),
    "gemini_embed": ("x-goog-api-key", GEMINI_KEY),
    "aig_messages": ("cf-aig-authorization", f"Bearer {AIG_TOKEN}"),
    "workers_ai_embed": ("authorization", f"Bearer {WORKERS_AI_TOKEN}"),
    "rss_articles": _WORKER_AUTH,
    "newsletter_list": _WORKER_AUTH,
    "newsletter_ack": _WORKER_AUTH,
    "promote_list": _PROMOTE_AUTH,
    "promote_ack": _PROMOTE_AUTH,
}


@dataclass
class Scenario:
    settings: dict[str, Any]
    sources: list[SourceConfig]
    rss_rows: list[dict]
    newsletters: list[Path]
    llm: dict[str, Any]
    promotions: list[dict] = field(default_factory=list)
    drop: list[str] = field(default_factory=list)
    # How many reads of a new Pages deployment answer "active" before "success".
    pages_pending_reads: int = 0
    # Rows an earlier run left in the store, written as they are.
    stored: list[StoredArticle] = field(default_factory=list)
    # Publishers' own feeds, polled directly: feed URL -> its items, each a title, url,
    # content and ISO `published_at`. An item's URL is an article page as well.
    feeds: dict[str, list[dict]] = field(default_factory=dict)
    # Publishers' web pages that are not feeds: page URL -> its HTML.
    web_pages: dict[str, str] = field(default_factory=dict)
    # How long the operator's Access token the fakes write is good for.
    access_token_seconds: int = 3600


@dataclass
class Run:
    dir: Path
    returncode: int
    stdout: str
    stderr: str
    records: list[dict]
    routes: list[str]
    started_at: datetime
    finished_at: datetime
    # The tables cyris only reads, as the seed left them before the run.
    seeded: dict[str, list[dict]]
    scenario: Scenario

    @property
    def d1_path(self) -> Path:
        return self.dir / "d1.sqlite"

    def rows(self, sql: str, params: tuple = ()) -> list[dict]:
        """Read the fake D1 after the run, on a connection of its own."""
        return _rows(self.d1_path, sql, params)

    def diagnostics(self) -> str:
        """What a failed assertion should print: cyris's stderr and the proxy's log."""
        proxy_log = (self.dir / "proxy.log").read_text(encoding="utf-8", errors="replace")
        return (
            f"\n--- cyris exit {self.returncode}, stderr (tail) ---\n{self.stderr[-6000:]}"
            f"\n--- proxy log (tail) ---\n{proxy_log[-3000:]}"
        )


def _rows(path: Path, sql: str, params: tuple = ()) -> list[dict]:
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


READ_ONLY_TABLES = ("settings", "sources")


class _FileD1(SqliteD1):
    """SqliteD1's query semantics over the file the fake D1 serves."""

    def __init__(self, path: Path) -> None:
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()


def settings(**overrides: Any) -> dict[str, Any]:
    """Every grade-D setting, from TEST_SETTINGS with `overrides` by `table.field`."""
    unknown = sorted(set(overrides) - set(TEST_SETTINGS))
    assert not unknown, f"not a grade-D key: {unknown}"
    return {**TEST_SETTINGS, **overrides}


def _seed_d1(path: Path, scenario: Scenario) -> None:
    """The schema cyris itself sends on boot, then the settings and sources it will read.

    Closed before the proxy opens the same file, so nothing is left uncommitted.
    """
    d1 = _FileD1(path)
    try:
        d1.query(SCHEMA_PATH.read_text(encoding="utf-8"))
        D1Settings(d1).set(scenario.settings)
        D1SourceStore(d1).replace_all({s.name: s for s in scenario.sources})
        insert_stored(d1, scenario.stored)
    finally:
        d1.close()


def _write_deployment(run_dir: Path) -> Path:
    """cyris.toml and its .env, with fake credentials only. Returns the config path."""
    config = run_dir / "cyris.toml"
    config.write_text(
        f"""
[store]
backend = "d1"
database_id = "{DATABASE_ID}"

[html_output]
enabled = true
output_dir = "html"

[promote]
publish_enabled = true
pages_project = "{PAGES_PROJECT}"
worker_url = "https://{HOSTS["promote_host"]}"

[newsletter]
worker_url = "https://{HOSTS["newsletter_host"]}"

[rss]
worker_url = "https://{HOSTS["rss_host"]}"
""",
        encoding="utf-8",
    )
    (run_dir / ".env").write_text(
        f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT_ID}\n"
        f"CLOUDFLARE_API_TOKEN={CF_TOKEN}\n"
        f"GEMINI_API_KEY={GEMINI_KEY}\n"
        f"CYRIS_WORKER_TOKEN={WORKER_TOKEN}\n"
        f"CYRIS_PROMOTE_SYNC_TOKEN={PROMOTE_SYNC_TOKEN}\n"
        # From wrangler.toml's [vars] in production; here the .env carries it.
        f"CYRIS_APP_WORKER_NAME={APP_WORKER}\n",
        encoding="utf-8",
    )
    return config


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def _proxy(run_dir: Path, script: Path, *, connection_strategy: str = "lazy", addon: Path = FAKES):
    """mitmdump with `addon` loaded, isolated through uvx; yields (proxy URL, CA file)."""
    uvx = shutil.which("uvx")
    assert uvx, "the end-to-end suite runs mitmproxy through uvx, which is not on PATH"
    port = _free_port()
    confdir = run_dir / "mitmproxy"
    ready = Path(json.loads(script.read_text())["ready"])
    with (run_dir / "proxy.log").open("w") as log:
        proc = subprocess.Popen(
            [
                uvx, "--from", MITMPROXY, "--constraints", str(MITMPROXY_CONSTRAINTS), "mitmdump",
                "-s", str(addon),
                "--listen-host", "127.0.0.1",
                "--listen-port", str(port),
                "--set", f"confdir={confdir}",
                # Lazy: never open an upstream connection before the addon has answered.
                "--set", f"connection_strategy={connection_strategy}",
                "--set", f"e2e_script={script}",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            # Its own group, so stopping it also stops what uvx execs into.
            start_new_session=True,
        )  # fmt: skip
        try:
            deadline = time.monotonic() + PROXY_START_SECONDS
            while not ready.exists():
                assert proc.poll() is None, (run_dir / "proxy.log").read_text()
                assert time.monotonic() < deadline, "mitmdump did not start in time"
                time.sleep(0.1)
            yield f"http://127.0.0.1:{port}", confdir / "mitmproxy-ca-cert.pem"
        finally:
            # A group already gone, as when mitmdump died at startup, raises here and
            # would replace the assertion carrying its log.
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def _write_script(run_dir: Path, scenario: Scenario) -> Path:
    """The file the fakes read: where to record, what to serve, what to drop."""
    script = run_dir / "script.json"
    script.write_text(
        json.dumps(
            {
                "record": str(run_dir / "requests.jsonl"),
                "routes_out": str(run_dir / "routes.json"),
                "ready": str(run_dir / "proxy.ready"),
                "d1_sqlite": str(run_dir / "d1.sqlite"),
                # Where the RSS rows' articles live, which a run asks for a teaser's page.
                "hosts": HOSTS
                | {
                    "article_hosts": sorted(
                        {urlsplit(r["url"]).hostname for r in scenario.rss_rows}
                        | {
                            urlsplit(item["url"]).hostname
                            for items in scenario.feeds.values()
                            for item in items
                        }
                    ),
                    "feed_hosts": sorted({urlsplit(url).hostname for url in scenario.feeds}),
                    "web_page_hosts": sorted(
                        {urlsplit(url).hostname for url in scenario.web_pages}
                    ),
                },
                "feeds": scenario.feeds,
                "web_pages": scenario.web_pages,
                "pages_project": PAGES_PROJECT,
                "pages_upload_jwt": PAGES_UPLOAD_JWT,
                "worker_domains": WORKER_DOMAINS,
                "rss_rows": scenario.rss_rows,
                "newsletters": [str(p) for p in scenario.newsletters],
                "promotions": scenario.promotions,
                "llm": scenario.llm,
                "drop": scenario.drop,
                "credentials": CREDENTIALS,
                "discord_path": DISCORD_WEBHOOK.removeprefix("https://discord.com"),
                "pages_pending_reads": scenario.pages_pending_reads,
                "access": {
                    "aud": ACCESS_AUD,
                    "email": OPERATOR,
                    "token_out": str(run_dir / "access.jwt"),
                    "seconds": scenario.access_token_seconds,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "requests.jsonl").touch()
    return script


@contextmanager
def fakes(run_dir: Path, scenario: Scenario, *, connection_strategy: str = "lazy"):
    """The fakes serving `scenario` behind a running proxy; yields (proxy URL, CA file)."""
    with _proxy(
        run_dir, _write_script(run_dir, scenario), connection_strategy=connection_strategy
    ) as proxy:
        yield proxy


def read_records(run_dir: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in (run_dir / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    ]


VENV_BIN = Path(sys.executable).parent


def cyris_env(run_dir: Path, proxy_url: str, ca_file: Path) -> dict[str, str]:
    """A cyris process's whole environment: the venv, the run's own HOME and TMPDIR, the proxy."""
    home = run_dir / "home"
    tmp = run_dir / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    return {
        "PATH": os.pathsep.join([str(VENV_BIN), "/usr/bin", "/bin"]),
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "HTTPS_PROXY": proxy_url,
        "HTTP_PROXY": proxy_url,
        "SSL_CERT_FILE": str(ca_file),
        "CYRIS_GIT_SHA": GIT_SHA,
        # The container runs in UTC; without it the run takes the host's local zone.
        "TZ": "UTC",
        # Set by coverage's subprocess patch when the suite is measured; a child without
        # them is not measured.
        **{
            k: os.environ[k]
            for k in ("COVERAGE_PROCESS_CONFIG", "COVERAGE_CORE")
            if k in os.environ
        },
    }


def run_deployment(run_dir: Path, scenario: Scenario, *, period: str = "morning") -> Run:
    """Seed the fake D1, start the fakes, run `cyris run` once, and collect the record."""
    _seed_d1(run_dir / "d1.sqlite", scenario)
    seeded = {t: _rows(run_dir / "d1.sqlite", f"SELECT * FROM {t}") for t in READ_ONLY_TABLES}
    config = _write_deployment(run_dir)

    started_at = datetime.now(UTC)
    with fakes(run_dir, scenario) as (proxy_url, ca_file):
        env = cyris_env(run_dir, proxy_url, ca_file)
        result = subprocess.run(
            [
                str(VENV_BIN / "cyris"), "run",
                "--period", period,
                "--config", str(config),
                "--sources", str(run_dir / "sources.yaml"),
            ],
            cwd=run_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=RUN_SECONDS,
        )  # fmt: skip

    records = read_records(run_dir)
    return Run(
        dir=run_dir,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        records=records,
        routes=json.loads((run_dir / "routes.json").read_text(encoding="utf-8")),
        started_at=started_at,
        seeded=seeded,
        scenario=scenario,
        finished_at=datetime.now(UTC),
    )


# What a new local install's cyris.toml is (ADR-0025): the shipped example, copied unchanged.
# Every runtime setting and source is saved through the server, as the reader's browser
# saves them.
LOCAL_INSTALL_EXAMPLE = Path(__file__).resolve().parents[2] / "cyris.toml.example"
# `[store] sqlite_path`'s default, relative to the directory of that cyris.toml.
LOCAL_SQLITE_PATH = Path("state/cyris.sqlite3")


def local_tick(run_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    """Start what docker/crontab runs each hour, its lines as they stand but for the install's
    own directory, which is /app in the image. Its output is `tick.log`."""
    jobs = [
        line.split(maxsplit=5)[5]
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    with (run_dir / "tick.log").open("a") as log:
        return subprocess.Popen(
            ["sh", "-c", "; ".join(jobs).replace("/app/", f"{run_dir}/")],
            cwd=run_dir,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def write_local_install(run_dir: Path) -> Path:
    """A local install's cyris.toml and .env, with fake credentials only. Returns the config."""
    config = run_dir / "cyris.toml"
    shutil.copyfile(LOCAL_INSTALL_EXAMPLE, config)
    # The embedder's key: the wizard turns vote similarity on, which embeds.
    (run_dir / ".env").write_text(f"GEMINI_API_KEY={GEMINI_KEY}\n", encoding="utf-8")
    return config


def local_client() -> httpx.Client:
    """A client for the local server itself: never through the proxy the cyris processes use."""
    return httpx.Client(trust_env=False, timeout=30)


@contextmanager
def triage_ui(run_dir: Path, env: dict[str, str]):
    """`cyris triage-ui` on the local install in `run_dir`; yields its base URL.

    Its output, and that of every `cyris run` it starts, is `triage-ui.log`.
    """
    port = _free_port()
    log_path = run_dir / "triage-ui.log"
    url = f"http://127.0.0.1:{port}"
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [
                # A test crossing the hour must not add a tick's requests to its count.
                str(VENV_BIN / "cyris"), "triage-ui", "--no-schedule",
                "--port", str(port),
                "--config", str(run_dir / "cyris.toml"),
                "--sources", str(run_dir / "sources.yaml"),
            ],
            cwd=run_dir,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
        try:
            deadline = time.monotonic() + UI_START_SECONDS
            with local_client() as client:
                while True:
                    assert proc.poll() is None, log_path.read_text(encoding="utf-8")
                    assert time.monotonic() < deadline, "cyris triage-ui did not start in time"
                    try:
                        client.get(f"{url}/api/build")
                        break
                    except httpx.TransportError:
                        time.sleep(0.2)
            yield url
        finally:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


REPO = Path(__file__).resolve().parents[2]
CRONTAB = REPO / "docker/crontab"
WORKER_EDITION = Path(__file__).with_name("worker_edition.mjs")
# A cold start bundles the Worker and starts workerd; a warm one takes about a second.
WORKER_START_SECONDS = 60
# With its containers, the start builds the image first: a few seconds from a warm cache, minutes
# from a cold one.
CONTAINER_START_SECONDS = 900
# The two paths a Wrangler config names relative to itself, as the repo's configs spell them.
_CONFIG_PATHS = re.compile(r'^(main|image) = "([^"]+)"$', re.MULTILINE)


# The Flagship binding wrangler.hosted.toml carries as three comment lines, which the deploy makes
# the binding when the operator names an app (scripts/render-hosted-config.sh).
_FLAGSHIP_COMMENTS = '# [[flagship]]\n# binding = "FLAGS"\n# app_id = "example-flagship-app-id"\n'
# The app id the local runtime's flag store is kept under: any name, since it holds only the flags
# the test sets (`worker_edition.mjs`'s `flags` door).
FLAGSHIP_APP = "e2e-flags"


def _worker_config(run_dir: Path, config: Path, *, containers: bool, flagship: bool) -> Path:
    """`config` as the edition runs it here: copied into `run_dir` with its paths made
    absolute, its containers off unless asked for, and its Flagship binding rendered as the
    deploy renders it when asked for. In `run_dir`, wrangler's own files (`.wrangler/`, the
    mail it writes) stay out of the repo, and no `.env` beside the config is loaded."""
    text = _CONFIG_PATHS.sub(
        lambda m: f'{m[1]} = "{(config.parent / m[2]).resolve()}"', config.read_text("utf-8")
    )
    if flagship:
        assert text.count(_FLAGSHIP_COMMENTS) == 1, f"{config.name} has no Flagship block to render"
        text = text.replace(
            _FLAGSHIP_COMMENTS,
            f'[[flagship]]\nbinding = "FLAGS"\napp_id = "{FLAGSHIP_APP}"\n',
        )
    if not containers:
        text += "\n[dev]\nenable_containers = false\n"
    derived = run_dir / config.name
    derived.write_text(text, encoding="utf-8")
    return derived


def _docker(run_dir: Path, home: Path) -> dict[str, str]:
    """What the Node process needs to build and run the Worker's containers: the Docker CLI and
    the engine the developer's own context names. Its config is a new one in `home`, naming only
    where the CLI's plugins are (buildx, which the build needs), so no registry login of the
    developer's comes with it. No Docker fails the test rather than skipping it."""
    docker = shutil.which("docker")
    assert docker, "the hosted first issue runs its container under Docker, which is not on PATH"
    engine = subprocess.run(
        [docker, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        capture_output=True,
        text=True,
    )
    assert engine.returncode == 0, f"no Docker context to run the container on: {engine.stderr}"
    host = engine.stdout.strip()
    server = subprocess.run(
        [docker, "--host", host, "version", "--format", "{{.Server.Version}}"],
        capture_output=True,
        text=True,
    )
    assert server.returncode == 0, f"the Docker engine at {host} is not running: {server.stderr}"
    config = home / ".docker"
    config.mkdir(parents=True, exist_ok=True)
    plugins = Path.home() / ".docker" / "cli-plugins"
    (config / "config.json").write_text(
        json.dumps({"cliPluginsExtraDirs": [str(plugins)] if plugins.is_dir() else []}),
        encoding="utf-8",
    )
    # wrangler runs the CLI with its own environment, the proxy in it, and the build would send
    # its image pulls through the proxy, which answers them as unclaimed. The image is no edge of
    # the Worker's: the CLI wrangler runs is this one, without the proxy.
    # Each call is written down, so the images it built are known to remove (`_remove_docker`).
    # Each build carries this run's own label, so its image id is this run's alone: wrangler, as
    # it stops, removes every container `ps --filter ancestor=<tag>` answers, which matches by
    # image id, and a cached build of the same Dockerfile would share its id with a parallel run.
    cli = run_dir / "docker"
    cli.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> "{run_dir / DOCKER_CALLS}"\n'
        f'[ "$1" = build ] && shift && set -- build --label "cyris-e2e-run={run_dir}" "$@"\n'
        f'exec env -u HTTPS_PROXY -u HTTP_PROXY "{docker}" "$@"\n',
        encoding="utf-8",
    )
    cli.chmod(0o755)
    return {"WRANGLER_DOCKER_BIN": str(cli), "DOCKER_HOST": host}


# What the Docker CLI wrangler ran was asked, one call a line.
DOCKER_CALLS = "docker-calls.log"


def _docker_cli(env: dict[str, str], *args: str) -> list[str]:
    """The Docker CLI's answer, a word a line, on the engine `env` names."""
    docker = [str(shutil.which("docker")), "--host", env["DOCKER_HOST"]]
    return subprocess.run([*docker, *args], capture_output=True, text=True).stdout.split()


def _built_images(run_dir: Path) -> list[str]:
    """The tags of the images wrangler built for this run."""
    calls = run_dir / DOCKER_CALLS
    built = []
    for call in calls.read_text("utf-8").splitlines() if calls.exists() else []:
        args = call.split()
        if args[:1] == ["build"] and "-t" in args:
            built.append(args[args.index("-t") + 1])
    return built


def _containers(run_dir: Path, env: dict[str, str]) -> list[str]:
    """The containers run from this run's images, and the egress sidecar of each: the local
    runtime starts one beside each container, which takes the sidecar's network, and wrangler,
    which removes the containers as it stops, leaves the sidecars running. Read while the
    containers are there.

    A container is this run's when it was created from one of this run's tags, read as written.
    Each tag is this run's alone: `createTestHarness` draws a random build id for each harness, as
    `wrangler dev` does for each session."""
    tags = set(_built_images(run_dir))
    containers = [
        cid
        for row in _docker_cli(env, "ps", "-a", "--format", "{{.ID}}={{.Image}}")
        for cid, image in [row.split("=", 1)]
        if image in tags
    ]
    modes = (
        _docker_cli(env, "inspect", "--format", "{{.HostConfig.NetworkMode}}", *containers)
        if containers
        else []
    )
    sidecars = [m.removeprefix("container:") for m in modes if m.startswith("container:")]
    return containers + sidecars


def _remove_docker(run_dir: Path, env: dict[str, str], containers: list[str]) -> list[str]:
    """What the run left on Docker once wrangler stopped: its containers and their sidecars, then
    the tags it built. Named by this run's containers and tags alone (`_containers`), so a
    parallel run's, or the developer's own `wrangler dev`'s, stay: removing a tag whose image
    another tag still names only untags it. Answers what of this run's is still there."""
    if containers:
        _docker_cli(env, "rm", "--force", *containers)
    tags = _built_images(run_dir)
    for tag in tags:
        _docker_cli(env, "rmi", tag)
    left = [c for c in containers if _docker_cli(env, "ps", "-aq", "--filter", f"id={c}")]
    return left + [tag for tag in tags if _docker_cli(env, "images", "-q", tag)]


@contextmanager
def worker_edition(
    run_dir: Path,
    config: Path,
    secrets: dict[str, str],
    proxy_url: str,
    ca_file: Path,
    *,
    containers: bool = False,
    flagship: bool = False,
):
    """`config`'s Worker under wrangler's test harness (`worker_edition.mjs`), in a Node
    process whose environment is built from nothing: every fetch the Worker and its Durable
    Objects make goes through the proxy, and nothing it holds is the developer's. With
    `containers`, its container images are built and run on the developer's Docker; with
    `flagship`, it has its Flagship binding, on a local flag store that holds no flag until the
    test sets one. Yields the harness's doors, `url`, `store`, `flags` and `tick`. Its output is
    `worker.log`."""
    node = shutil.which("node")
    assert node, "a Worker edition runs under Node, which is not on PATH"
    ready = run_dir / "worker.ready"
    spec = run_dir / "worker.json"
    derived = _worker_config(run_dir, config, containers=containers, flagship=flagship)
    spec.write_text(
        json.dumps(
            {
                "config": str(derived),
                "secrets": secrets,
                "ready": str(ready),
            }
        ),
        encoding="utf-8",
    )
    home = run_dir / "home"
    tmp = run_dir / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    docker = _docker(run_dir, home) if containers else {}
    env = {
        **docker,
        "PATH": os.pathsep.join([str(Path(node).parent), "/usr/bin", "/bin"]),
        "HOME": str(home),
        "TMPDIR": str(tmp),
        # wrangler sends Node's fetch, and with it the Worker's, through these when they are
        # set (its EnvHttpProxyAgent), and says so in the log.
        "HTTPS_PROXY": proxy_url,
        "HTTP_PROXY": proxy_url,
        # Node trusts the proxy's CA alone, as a cyris process does (cyris_env).
        "NODE_OPTIONS": "--use-openssl-ca",
        "SSL_CERT_FILE": str(ca_file),
        # wrangler's own calls home, which are no edge of the Worker's.
        "WRANGLER_SEND_METRICS": "false",
        "CLOUDFLARE_CF_FETCH_ENABLED": "false",
    }
    log_path = run_dir / "worker.log"
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [node, str(WORKER_EDITION), str(spec)],
            cwd=run_dir,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            # Its own group, so a stop the harness's close does not finish also takes workerd.
            start_new_session=True,
        )
        raised: BaseException | None = None
        try:
            deadline = time.monotonic() + (
                CONTAINER_START_SECONDS if containers else WORKER_START_SECONDS
            )
            while not ready.exists():
                assert proc.poll() is None, log_path.read_text(encoding="utf-8")
                assert time.monotonic() < deadline, "the Worker edition did not start in time"
                time.sleep(0.1)
            yield json.loads(ready.read_text(encoding="utf-8"))
        except BaseException as e:
            raised = e
            raise
        finally:
            ours = _containers(run_dir, docker) if docker else []
            # The harness closes on SIGTERM, which stops workerd with it.
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            left = _remove_docker(run_dir, docker, ours) if docker else []
            # What was left fails the test, but never in place of the failure already raised.
            if left and raised is not None:
                raised.add_note(f"the run also left these on Docker: {left}")
            elif left:
                raise AssertionError(f"the run left these on Docker: {left}")
