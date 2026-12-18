"""`scripts/hosted.sh`, the runbook's driver, run in a copy of the repo against stub commands.

The human pastes its commands and types every value it needs, so this holds what those
commands promise: nothing reaches Cloudflare until the account is confirmed by name, the hosted
config and never `.env` is what wrangler deploys, and every secret reaches wrangler or curl on
stdin, never in argv.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = "0123456789abcdef0123456789abcdef"
# The operator host .env.hosted names, where every operator route is called, and the buckets the
# deploy renders into wrangler.hosted.toml: values of the tests' own, never the deployment's
# (ADR-0087).
OPERATOR_HOST = "ops.cyris.example"
URL = f"https://{OPERATOR_HOST}"
DEPLOY_STATE = (
    f"CYRIS_STORE_HOSTED_OPERATOR_HOST={OPERATOR_HOST}\n"
    "CYRIS_HOSTED_BACKUP_BUCKET=trial-backup-bucket\n"
    "CYRIS_HOSTED_READING_BUCKET=trial-reading-bucket\n"
)
# The workers.dev URL an earlier deploy kept in .env.hosted, which no call goes to any more.
STALE_URL = "https://cyris-hosted.trial.workers.dev"
# The commit the checkout is at, and origin/main too unless a test says otherwise.
SHA = "0123456789abcdef0123456789abcdef01234567"
# The operator's Discord webhook: its URL is its credential.
OPERATOR_HOOK = "https://discord.com/api/webhooks/1/operator-SECRET"
SECRETS_TYPED = [
    ACCOUNT,
    "yes",
    "team.cloudflareaccess.com",
    "AUD-1",
    "client-id.access,owner@example.com",
    "sk-ant-SECRET",
    "cf-embed-SECRET",
    OPERATOR_HOOK,
    "cyris@mail.example",
    "cf-aig-SECRET",
    "cf-analytics-SECRET",
    "google-client.apps.googleusercontent.example",
    "google-SECRET",
    "clid_01ABcDeFgHiJkLmNoPqRsTuV",
    "claude-SECRET",
    "0x4AAAAAAA-login-sitekey",
    "turnstile-login-SECRET",
]

# Records its argv, stdin and where it ran, one JSON line per call, and answers as wrangler would.
# A deploy also records the files of the directory it builds from, .git aside, and the sha256 of
# the config it was given.
BUN = """#!/usr/bin/env python3
import hashlib, json, os, sys
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
call = {"cmd": "bun", "args": args, "stdin": stdin, "cwd": os.getcwd()}
call["env"] = {k: v for k, v in os.environ.items() if k.startswith("CLOUDFLARE")}
if args[2:3] == ["deploy"]:
    call["files"] = []
    for d, dirs, fs in os.walk("."):
        dirs[:] = [x for x in dirs if x != ".git"]
        call["files"] += [os.path.relpath(os.path.join(d, f)) for f in fs if f != ".git"]
    with open(args[args.index("--config") + 1], "rb") as config:
        call["config_sha256"] = hashlib.sha256(config.read()).hexdigest()
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps(call) + "\\n")
if args[2:4] == ["secret", "list"]:
    # The names the Worker has set, as wrangler lists them; LIST_FAILS is a wrangler that cannot.
    if os.environ.get("LIST_FAILS"):
        sys.stderr.write("not logged in\\n")
        sys.exit(1)
    names = json.loads(os.environ.get("SET_SECRETS", "[]"))
    print(json.dumps([{"name": n, "type": "secret_text"} for n in names]))
elif args[2:4] == ["whoami", "--json"]:
    print(json.dumps({"accounts": [{"id": "ACCOUNT", "name": "Trial account"}]}))
elif args[2:3] == ["deploy"]:
    print("Deployed cyris-hosted triggers\\n  URL")
""".replace("ACCOUNT", ACCOUNT).replace("URL", STALE_URL)

# The gate's stand-ins log to gate.jsonl, not CALLS, so the tests of wrangler's calls never see
# them. `status` shows no tracked change; GIT_UNTRACKED is the untracked paths the repo's
# .gitignore does not cover; GIT_ORIGIN the sha of the fetched origin/main, which HEAD is too;
# GIT_FETCH_FAILS makes the fetch fail.
# `worktree add` copies the three files the deploy runs from this checkout, as a checkout of the
# commit would hold them. `deploy_seen` says whether wrangler had deployed when the stub ran, which
# is how the tests check the order.
GIT = """#!/usr/bin/env python3
import json, os, shutil, sys
args = sys.argv[1:]
cwd = os.getcwd()
deployed = os.path.exists(os.environ["CALLS"]) and any(
    json.loads(l)["args"][2:3] == ["deploy"] for l in open(os.environ["CALLS"])
)
with open(os.environ["GATE"], "a") as log:
    log.write(json.dumps({"cmd": "git", "args": args, "cwd": cwd, "deploy_seen": deployed}) + "\\n")
if args[:2] == ["worktree", "add"]:
    tree = args[-2]
    for rel in ("scripts/check.sh", "scripts/render-hosted-config.sh", "wrangler.hosted.toml"):
        os.makedirs(os.path.dirname(os.path.join(tree, rel)), exist_ok=True)
        shutil.copy2(os.path.join(cwd, rel), os.path.join(tree, rel))
elif args[:2] == ["worktree", "remove"]:
    shutil.rmtree(args[-1])
elif args == ["worktree", "prune"]:
    pass
elif args[:1] == ["status"]:
    pass
elif args[:1] == ["ls-files"]:
    sys.stdout.write(os.environ.get("GIT_UNTRACKED", ""))
elif args[:1] == ["fetch"]:
    if os.environ.get("GIT_FETCH_FAILS"):
        sys.stderr.write("fatal: unable to access origin\\n")
        sys.exit(128)
elif args == ["rev-parse", "HEAD"]:
    print(os.environ.get("GIT_ORIGIN", SHA))
elif args == ["rev-parse", "FETCH_HEAD"]:
    print(os.environ.get("GIT_ORIGIN", SHA))
else:
    sys.exit(2)
""".replace("SHA", repr(SHA))

# Stands in for scripts/check.sh, which the repo fixture writes where the script looks for it: the
# real one installs dependencies and runs the suite. It records where it ran and the files there.
# CHECK_FAILS is its exit status; CHECK_DIRTIES names a file it writes there, as a check that
# writes a file would (a tracked one, or one left behind); CHECK_COMMITS moves HEAD.
CHECK = """#!/usr/bin/env python3
import json, os, subprocess, sys
deployed = os.path.exists(os.environ["CALLS"]) and any(
    json.loads(l)["args"][2:3] == ["deploy"] for l in open(os.environ["CALLS"])
)
files = []
for d, dirs, fs in os.walk("."):
    dirs[:] = [x for x in dirs if x != ".git"]
    files += [os.path.relpath(os.path.join(d, f)) for f in fs if f != ".git"]
with open(os.environ["GATE"], "a") as log:
    log.write(json.dumps({"cmd": "check", "args": sys.argv[1:], "cwd": os.getcwd(),
                          "files": files, "deploy_seen": deployed}) + "\\n")
print("check: running the suite")
if os.environ.get("CHECK_DIRTIES"):
    with open(os.environ["CHECK_DIRTIES"], "a") as dropped:
        dropped.write("left by the check\\n")
if os.environ.get("CHECK_COMMITS"):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "chore: moved by the check"],
        check=True,
    )
sys.exit(int(os.environ.get("CHECK_FAILS", "0")))
"""

# Records where it ran and what it was given, and answers as `cf` would from the JSON the test
# puts in CF_ORG (the Zero Trust organization), CF_APPS (the Access applications) and CF_TOKENS
# (the service tokens); CF_FAILS makes every call fail with that message.
CF = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps({
        "cmd": "cf", "args": args, "stdin": "", "cwd": os.getcwd(),
        "dotenv_here": os.path.exists(".env"),
        "token_set": "CLOUDFLARE_API_TOKEN" in os.environ,
        "account": os.environ.get("CLOUDFLARE_ACCOUNT_ID"),
    }) + "\\n")
if os.environ.get("CF_FAILS"):
    sys.stderr.write(os.environ["CF_FAILS"] + "\\n")
    sys.exit(1)
answers = {
    "organization": "CF_ORG",
    "applications": "CF_APPS",
    "service-tokens": "CF_TOKENS",
}
for word, var in answers.items():
    if word in args:
        if var not in os.environ:
            sys.stderr.write("no such thing in this account\\n")
            sys.exit(1)
        print(os.environ[var])
        sys.exit(0)
sys.exit(2)
"""

# Records its argv and the config it reads on stdin, and answers each route: a report, the
# tenant's latest page, which the report names by its hash, or the JSON body it was sent back.
# NO_PAGE names a tenant whose page answers 404, and NO_ISSUE one whose report holds no issue (a
# tenant just made by an invitation; it answers no page either). /hosted/spend lists the registry's
# tenants as SPEND says, a JSON list of [id, status], alpha and bravo active unless it is set;
# every tenant but alpha and bravo has a source of its own. PAGE_AS="x=y" serves tenant x the page
# of tenant y, as a cross-tenant mix-up would. FULL_REPORT adds what the combined hosted Worker's
# report also holds: the registry's runs and the tenant's queued newsletters. LAST_EXPORT is the
# JSON a deletion answers for the tenant's last export in R2.
CURL = """#!/usr/bin/env python3
import hashlib, json, os, sys
args = sys.argv[1:]
config = sys.stdin.read()
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps({"cmd": "curl", "args": args, "stdin": config}) + "\\n")
url = args[-1]
# /hosted/spend names no tenant: it is every tenant's.
tenant = url.split("/hosted/tenants/")[1].split("/")[0] if "/hosted/tenants/" in url else ""
if tenant == os.environ.get("UNREACHABLE"):
    # What curl does when it never gets an answer: no file, 000, and exit 7.
    sys.stderr.write("curl: (7) Failed to connect to cyris-hosted\\n")
    sys.stdout.write("000")
    sys.exit(7)
def page_of(who):
    return ('<html><head><meta name="cyris-issue" content="2026-11-18-morning"></head>'
            f'<body>{who}</body></html>').encode()
page = page_of(tenant)
mixed_up, _, whose = os.environ.get("PAGE_AS", "=").partition("=")
served = page_of(whose if tenant == mixed_up else tenant)
out = args[args.index("-o") + 1]
if url.endswith("/hosted/spend"):
    listed = json.loads(os.environ.get("SPEND", '[["alpha", "active"], ["bravo", "active"]]'))
    with open(out, "w") as body:
        json.dump({"month": "2026-12", "tenants": [{"tenant": t, "status": s, "cost_usd": 0}
                                                    for t, s in listed]}, body)
    sys.stdout.write("200")
    sys.exit(0)
if "/hosted/spend" in url or "/budget?" in url:
    with open(out, "w") as body:
        body.write('{"answered": true}')
    sys.stdout.write("200")
    sys.exit(0)
if url.endswith(("/deletion", "/delete")):
    rows = {"invites": 1, "sessions": 2, "sign_in_asks": 0, "inbound_addresses": 1,
            "spend_reports": 0, "members": 2}
    tables = {"articles": 40, "sources": 3}
    if url.endswith("/deletion"):
        answer = {"tenant": {"id": tenant, "status": "active"}, "rows": rows, "tables": tables,
                  "last_export": None}
    else:
        answer = {"tenant": {"id": tenant, "status": "deleted"}, "deleted": rows, "tables": tables,
                  "last_export": json.loads(os.environ.get("LAST_EXPORT", "null"))}
    with open(out, "w") as body:
        json.dump(answer, body)
    sys.stdout.write("200")
    sys.exit(0)
if url.endswith("/mcp-token"):
    # A token the Worker made for TENANT, which only this answer carries.
    with open(out, "w") as body:
        json.dump({"tenant": tenant, "created_at": "2026-12-05T09:00:00+00:00", "replaced": 0,
                   "token": "cyris_mcp_" + "T" * 43, "endpoint": "https://app.example/mcp"}, body)
    sys.stdout.write("200")
    sys.exit(0)
answered = (
    "/invite", "/invites", "/inactive", "/revoke", "/members", "/audit", "/hosted/backup",
    "/mcp-revoke",
)
if url.endswith(answered) or "/restore?" in url or "/register" in url:
    with open(out, "w") as body:
        body.write('{"answered": true}')
    sys.stdout.write("200")
    sys.exit(0)
if url.endswith("/page"):
    if tenant in (os.environ.get("NO_PAGE"), os.environ.get("NO_ISSUE")):
        with open(out, "w") as body:
            body.write('{"error": "no issue yet"}')
        sys.stdout.write("404")
        sys.exit(0)
    with open(out, "wb") as body:
        body.write(served)
    sys.stdout.write("200")
    sys.exit(0)
if "/run?" in url:
    # A run the registry queued.
    with open(out, "w") as body:
        json.dump({"queued": {"tenant_id": tenant, "state": "queued"}}, body)
    sys.stdout.write("202")
    sys.exit(0)
sources = {"alpha": ["Hacker News"], "bravo": ["Aeon"]}.get(tenant, [f"{tenant} feed"])
report = {
    "tenant": tenant,
    "sources": sources,
    "stored_articles": [{"source_name": sources[0], "articles": 2}],
    "digest_runs": [{"id": 1, "status": "ok", "dry_run": 0}],
    "digests": [
        {"date": "2026-11-18", "period": "morning", "saved_at": "2026-11-18T08:05:00+00:00"}
    ],
    "latest_page": {"path": "/2026-11-18-morning.html", "sha256": hashlib.sha256(page).hexdigest()},
}
if tenant == os.environ.get("NO_ISSUE"):
    report.update(digest_runs=[], digests=[], latest_page=None, stored_articles=[])
if os.environ.get("FULL_REPORT"):
    report["runs"] = [{"id": 1, "tenant_id": tenant, "period": "morning", "date": "2026-11-18",
                       "origin": "tick", "state": "done", "attempts": 1, "outcome": "exit 0"}]
    report["newsletters"] = [{"id": "n1", "sender": "letter@news.example", "subject": "Issue 1",
                              "date": "2026-11-18", "received_at": "2026-11-18T07:00:00Z",
                              "held_at": None}]
with open(out, "w") as body:
    json.dump(report, body)
sys.stdout.write("200")
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """The files the script reads, in a tree of their own, with stub commands first on PATH."""
    for rel in (
        "scripts/hosted.sh",
        "scripts/hosted_check.py",
        "scripts/render-hosted-config.sh",
        "wrangler.hosted.toml",
        "workers/app/src/hosted_seed.json",
        "workers/app/src/hosted_legal.json",
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for path, body in (
        (bin_dir / "bun", BUN),
        (bin_dir / "curl", CURL),
        (bin_dir / "cf", CF),
        (bin_dir / "git", GIT),
        (tmp_path / "scripts/check.sh", CHECK),
    ):
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    (tmp_path / ".env.hosted").write_text(DEPLOY_STATE, encoding="utf-8")
    return tmp_path


def _run(
    repo: Path, args: list[str], typed: list[str], **env: str
) -> tuple[subprocess.CompletedProcess, list[dict]]:
    calls = repo / "calls.jsonl"
    done = subprocess.run(
        ["bash", str(repo / "scripts/hosted.sh"), *args],
        input="".join(f"{line}\n" for line in typed),
        capture_output=True,
        text=True,
        env={
            "PATH": f"{repo / 'bin'}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "GATE": str(repo / "gate.jsonl"),
            "TMPDIR": str(repo),
            "CLOUDFLARE_ACCOUNT_ID": "f" * 32,
            **env,
        },
        timeout=60,
    )
    lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return done, [json.loads(line) for line in lines]


def test_nothing_is_deployed_until_the_account_is_confirmed_by_name(repo: Path) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "no"])

    assert done.returncode == 1
    assert "account name: Trial account" in done.stdout
    assert [c["args"][2] for c in calls] == ["whoami"]


def test_deploy_ships_the_hosted_config_without_dotenv_and_keeps_no_url(repo: Path) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 0, done.stderr
    [deploy] = [c for c in calls if c["args"][2] == "deploy"]
    assert deploy["args"] == [
        "x",
        "wrangler",
        "deploy",
        "--tag",
        SHA[:12],
        "--message",
        f"cyris-hosted {SHA}",
        "--var",
        f"CYRIS_STORE_HOSTED_OPERATOR_HOST:{OPERATOR_HOST}",
        "--config",
        "wrangler.hosted.deploy.toml",
        "--env-file",
        "/dev/null",
    ]
    # Nothing of the deploy's output is kept.
    state = repo / ".env.hosted"
    assert state.read_text(encoding="utf-8") == DEPLOY_STATE
    assert stat.S_IMODE(state.stat().st_mode) == 0o600


def _rendered(template: str, flagship: str = "") -> bytes:
    """The template as scripts/render-hosted-config.sh fills it from DEPLOY_STATE, with the
    Flagship binding when the state names an app (ADR-0109)."""
    for placeholder, value in (
        ('pattern = "operator.example.com"', f'pattern = "{OPERATOR_HOST}"'),
        ('bucket_name = "example-hosted-backup"', 'bucket_name = "trial-backup-bucket"'),
        ('bucket_name = "example-hosted-reading"', 'bucket_name = "trial-reading-bucket"'),
        *(
            (
                ("# [[flagship]]", "[[flagship]]"),
                ('# binding = "FLAGS"', 'binding = "FLAGS"'),
                ('# app_id = "example-flagship-app-id"', f'app_id = "{flagship}"'),
            )
            if flagship
            else ()
        ),
    ):
        assert template.count(placeholder) == 1
        template = template.replace(placeholder, value)
    return template.encode("utf-8")


def test_deploy_passes_the_pilot_tenant_with_var_only_when_the_state_file_names_one(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(
        f"{DEPLOY_STATE}CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT=tenant1\n", encoding="utf-8"
    )

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 0, done.stderr
    [deploy] = [c["args"] for c in calls if c["args"][2] == "deploy"]
    assert [deploy[i + 1] for i, a in enumerate(deploy) if a == "--var"] == [
        f"CYRIS_STORE_HOSTED_OPERATOR_HOST:{OPERATOR_HOST}",
        "CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT:tenant1",
    ]
    rendered = tomllib.loads(_rendered((ROOT / "wrangler.hosted.toml").read_text("utf-8")).decode())
    assert "CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT" not in rendered["vars"]


def test_deploy_renders_the_flagship_binding_only_when_the_state_file_names_an_app(
    repo: Path,
) -> None:
    """The app id is an owner value (ADR-0087, ADR-0109): in the rendered copy when .env.hosted
    holds it, absent when it does not, and either way the deploy runs and passes it as no --var."""
    template = (ROOT / "wrangler.hosted.toml").read_text("utf-8")

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])
    assert done.returncode == 0, done.stderr
    [without] = [c for c in calls if c["args"][2] == "deploy"]
    assert without["config_sha256"] == hashlib.sha256(_rendered(template)).hexdigest()
    assert "flagship" not in tomllib.loads(_rendered(template).decode())

    (repo / ".env.hosted").write_text(
        f"{DEPLOY_STATE}CYRIS_HOSTED_FLAGSHIP_APP_ID=trial-flag-app-1\n", encoding="utf-8"
    )
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])
    assert done.returncode == 0, done.stderr
    with_app = [c for c in calls if c["args"][2] == "deploy"][-1]  # the calls log accumulates
    expected = _rendered(template, "trial-flag-app-1")
    assert with_app["config_sha256"] == hashlib.sha256(expected).hexdigest()
    assert tomllib.loads(expected.decode())["flagship"] == [
        {"binding": "FLAGS", "app_id": "trial-flag-app-1"}
    ]
    assert not any("trial-flag-app-1" in arg for arg in with_app["args"])


def _gate(repo: Path) -> list[dict]:
    log = repo / "gate.jsonl"
    return (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if log.exists()
        else []
    )


def _deployed(calls: list[dict]) -> bool:
    return any(c["args"][2] == "deploy" for c in calls)


def test_the_tree_check_lists_untracked_files_one_by_one_and_stops_at_ten(repo: Path) -> None:
    untracked = "".join(f"scratch/file{i:02d}.txt\n" for i in range(13))

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"], GIT_UNTRACKED=untracked)

    assert done.returncode == 1
    assert "not clean after scripts/check.sh (13 path(s))" in done.stderr
    assert not _deployed(calls)
    gate = _gate(repo)
    [check] = [g for g in gate if g["cmd"] == "check"]
    [status_call] = [g for g in gate if g["args"][:1] == ["status"]]
    assert "--porcelain" in status_call["args"]
    [ls_call] = [g for g in gate if g["args"][:1] == ["ls-files"]]
    assert "--others" in ls_call["args"]
    # The repo's .gitignore files and no other source of excludes: see the real-git tests.
    assert "--exclude-per-directory=.gitignore" in ls_call["args"]
    assert "--exclude-standard" not in ls_call["args"]
    # The tree looked at is the one the check ran in, not this checkout.
    assert status_call["cwd"] == ls_call["cwd"] == check["cwd"] != str(repo.resolve())
    assert "scratch/file09.txt" in done.stderr
    assert "scratch/file10.txt" not in done.stderr
    assert "and 3 more" in done.stderr


def test_deploy_refuses_when_the_fetch_fails(repo: Path) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"], GIT_FETCH_FAILS="1")

    assert done.returncode == 1
    assert "git fetch origin main failed" in done.stderr
    assert not _deployed(calls)
    # Nothing past the fetch ran: no worktree was made, no check run.
    assert [(g["cmd"], g["args"]) for g in _gate(repo)] == [("git", ["fetch", "origin", "main"])]


def test_deploy_runs_the_check_first_and_does_not_deploy_when_it_fails(repo: Path) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"], CHECK_FAILS="3")

    assert done.returncode == 1
    # Its output reaches the terminal.
    assert "check: running the suite" in done.stdout
    assert "failed" in done.stderr
    assert not _deployed(calls)
    assert [g["args"][:2] for g in _gate(repo)] == [
        ["fetch", "origin"],
        ["rev-parse", "FETCH_HEAD"],
        ["worktree", "add"],
        [],
        ["worktree", "remove"],
        ["worktree", "prune"],
    ]


def test_deploy_checks_and_deploys_in_a_worktree_of_the_fetched_commit_then_removes_it(
    repo: Path,
) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 0, done.stderr
    assert "check: running the suite" in done.stdout
    gate = _gate(repo)
    # The tree and HEAD are looked at once the check is done, before wrangler builds, and the
    # worktree goes only after it has.
    assert [(g["cmd"], g["args"][:2], g["deploy_seen"]) for g in gate] == [
        ("git", ["fetch", "origin"], False),
        ("git", ["rev-parse", "FETCH_HEAD"], False),
        ("git", ["worktree", "add"], False),
        ("check", [], False),
        ("git", ["status", "--porcelain"], False),
        ("git", ["ls-files", "--others"], False),
        ("git", ["rev-parse", "HEAD"], False),
        ("git", ["worktree", "remove"], True),
        ("git", ["worktree", "prune"], True),
    ]
    add, remove = gate[2], gate[7]
    tree = Path(add["args"][-2]).resolve()
    assert add["args"] == ["worktree", "add", "--detach", add["args"][-2], SHA]
    assert remove["args"] == ["worktree", "remove", "--force", add["args"][-2]]
    # Both are git calls on this checkout; everything between runs in the worktree.
    assert add["cwd"] == remove["cwd"] == str(repo.resolve())
    assert tree.parent == repo.resolve()  # TMPDIR
    assert {g["cwd"] for g in gate[3:7]} == {str(tree)}
    [deploy] = [c for c in calls if c["args"][2] == "deploy"]
    assert deploy["cwd"] == str(tree)
    assert not tree.exists()


def test_the_check_is_the_repos_own_and_no_environment_variable_swaps_or_skips_it(
    repo: Path,
) -> None:
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"], HOSTED_CHECK="true", CHECK_FAILS="1")

    assert done.returncode == 1
    assert "check: running the suite" in done.stdout
    assert not _deployed(calls)


def test_the_deployment_carries_the_fetched_sha_in_its_message_and_a_tag(repo: Path) -> None:
    sha = "fedcba9876543210fedcba9876543210fedcba98"

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"], GIT_ORIGIN=sha)

    assert done.returncode == 0, done.stderr
    [add] = [g["args"] for g in _gate(repo) if g["args"][:2] == ["worktree", "add"]]
    assert add[-1] == sha
    [deploy] = [c["args"] for c in calls if c["args"][2] == "deploy"]
    assert deploy[deploy.index("--message") + 1] == f"cyris-hosted {sha}"
    assert deploy[deploy.index("--tag") + 1] == sha[:12]


def test_nothing_of_the_gate_runs_before_the_account_is_confirmed(repo: Path) -> None:
    _run(repo, ["deploy"], [ACCOUNT, "no"])

    assert _gate(repo) == []


# What git reads from its own config would change what these tests prove.
GIT_ISOLATED = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **GIT_ISOLATED},
    ).stdout


def _commit_and_push(repo: Path, *paths: str) -> None:
    _git(repo, "add", *paths)
    _git(repo, "commit", "-q", "-m", "chore: change")
    _git(repo, "push", "-q", "origin", "main")


@pytest.fixture
def real_git_repo(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`repo` as a real git checkout at origin/main, so the deploy is judged by git itself.

    The stubs above replay what git prints; these tests hold what git checks out and reports for
    an ignore rule, which a stub cannot. Only the fake `git` goes: the rest of the stubs stay.
    """
    (repo / "bin/git").unlink()
    origin = tmp_path_factory.mktemp("origin")
    _git(origin, "init", "-q", "--bare", "-b", "main")
    (repo / ".gitignore").write_text(
        "/bin/\n/calls.jsonl\n/gate.jsonl\n/.env.hosted\n", encoding="utf-8"
    )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".gitignore", "scripts", "wrangler.hosted.toml", "workers")
    _git(repo, "commit", "-q", "-m", "chore: fixture")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "main")
    return repo


@pytest.fixture
def build_tmp(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The TMPDIR the deploy makes its worktree in, apart from the checkout."""
    return tmp_path_factory.mktemp("build-tmp")


def _deploy(repo: Path, build_tmp: Path, **env: str) -> tuple[subprocess.CompletedProcess, list]:
    return _run(repo, ["deploy"], [ACCOUNT, "yes"], TMPDIR=str(build_tmp), **GIT_ISOLATED, **env)


def test_a_clean_real_checkout_at_origin_main_deploys(real_git_repo: Path, build_tmp: Path) -> None:
    done, calls = _deploy(real_git_repo, build_tmp)

    assert done.returncode == 0, done.stderr
    assert _deployed(calls)


def test_nothing_of_the_operators_checkout_but_what_origin_main_holds_reaches_the_build(
    real_git_repo: Path, build_tmp: Path
) -> None:
    """A branch, a commit not pushed, a tracked edit and untracked files, one hidden only by
    .git/info/exclude: none stops the deploy, and none is where the check and wrangler run."""
    repo = real_git_repo
    origin_sha = _git(repo, "rev-parse", "HEAD").strip()
    config = repo / "wrangler.hosted.toml"
    origin_config = hashlib.sha256(_rendered(config.read_text(encoding="utf-8"))).hexdigest()
    _git(repo, "switch", "-q", "-c", "notes")
    (repo / "notes-committed.txt").write_text("on a branch\n", encoding="utf-8")
    _git(repo, "add", "notes-committed.txt")
    _git(repo, "commit", "-q", "-m", "chore: notes")
    with config.open("a", encoding="utf-8") as edited:
        edited.write("# the operator's edit\n")
    (repo / ".scratch").mkdir()
    (repo / ".scratch/notes.md").write_text("personal\n", encoding="utf-8")
    (repo / "leak.py").write_text("SECRET = 1\n", encoding="utf-8")
    with (repo / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("leak.py\n")

    done, calls = _deploy(repo, build_tmp)

    assert done.returncode == 0, done.stderr
    [deploy] = [c for c in calls if c["args"][2] == "deploy"]
    [check] = [g for g in _gate(repo) if g["cmd"] == "check"]
    assert check["cwd"] == deploy["cwd"]
    assert Path(deploy["cwd"]).resolve().parent == build_tmp.resolve()
    for ran in (check, deploy):
        assert "scripts/check.sh" in ran["files"]
        for path in (".scratch/notes.md", "notes-committed.txt", "leak.py"):
            assert path not in ran["files"]
    assert deploy["config_sha256"] == origin_config
    tagged = ["--tag", origin_sha[:12], "--message", f"cyris-hosted {origin_sha}"]
    assert deploy["args"][3:7] == tagged
    # The checkout is as it was.
    assert _git(repo, "branch", "--show-current").strip() == "notes"
    assert (repo / ".scratch/notes.md").exists()


@pytest.mark.parametrize(
    "env",
    [{}, {"CHECK_FAILS": "3"}, {"CHECK_DIRTIES": "check-droppings.txt"}],
    ids=["deployed", "check-failed", "tree-dirty"],
)
def test_the_worktree_is_removed_however_the_deploy_ends(
    real_git_repo: Path, build_tmp: Path, env: dict[str, str]
) -> None:
    done, calls = _deploy(real_git_repo, build_tmp, **env)

    assert done.returncode == (0 if not env else 1), done.stderr
    [check] = [g for g in _gate(real_git_repo) if g["cmd"] == "check"]
    assert Path(check["cwd"]).resolve().parent == build_tmp.resolve()
    assert list(build_tmp.iterdir()) == []
    worktrees = _git(real_git_repo, "worktree", "list", "--porcelain")
    assert worktrees.count("worktree ") == 1
    assert not (real_git_repo / ".git/worktrees").exists() or not any(
        (real_git_repo / ".git/worktrees").iterdir()
    )


@pytest.mark.parametrize(
    "dropped",
    ["check-droppings.txt", "wrangler.hosted.toml", "excluded.txt"],
    ids=["untracked", "tracked-edit", "hidden-by-info-exclude"],
)
def test_a_check_that_changes_the_worktree_stops_the_deploy(
    real_git_repo: Path, build_tmp: Path, dropped: str
) -> None:
    """`COPY src ./src` in the Dockerfile copies a file whatever .git/info/exclude says."""
    with (real_git_repo / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("excluded.txt\n")

    done, calls = _deploy(real_git_repo, build_tmp, CHECK_DIRTIES=dropped)

    assert done.returncode == 1
    assert "not clean after scripts/check.sh" in done.stderr
    assert dropped in done.stderr
    assert not _deployed(calls)
    # What the check changed was the worktree's; this checkout is as it was.
    assert _git(real_git_repo, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_file_the_repos_own_gitignore_covers_does_not_stop_the_deploy(
    real_git_repo: Path, build_tmp: Path
) -> None:
    (real_git_repo / "build").mkdir()
    (real_git_repo / "build/.gitignore").write_text("*.o\n", encoding="utf-8")
    _commit_and_push(real_git_repo, "build/.gitignore")

    done, calls = _deploy(real_git_repo, build_tmp, CHECK_DIRTIES="build/main.o")

    assert done.returncode == 0, done.stderr
    assert _deployed(calls)


def test_a_check_that_moves_head_stops_the_deploy(real_git_repo: Path, build_tmp: Path) -> None:
    done, calls = _deploy(real_git_repo, build_tmp, CHECK_COMMITS="1")

    assert done.returncode == 1
    assert "HEAD moved" in done.stderr
    assert not _deployed(calls)


@pytest.mark.parametrize(
    ("args", "typed", "whoami"),
    [
        (["deploy"], [ACCOUNT, "yes"], True),
        (["deploy"], [ACCOUNT, "no"], True),
        (
            ["secrets"],
            [
                ACCOUNT,
                "yes",
                "team.cloudflareaccess.com",
                "AUD-1",
                "client-id.access",
                "sk-ant-SECRET",
                "cf-embed-SECRET",
                OPERATOR_HOOK,
                "cyris@mail.example",
            ],
            True,
        ),
        (["containers"], [ACCOUNT], False),
        (["tail"], [ACCOUNT], False),
        (["delete"], [ACCOUNT, "yes"], True),
    ],
)
def test_every_wrangler_call_reads_the_hosted_config_and_never_dotenv(
    repo: Path, args: list[str], typed: list[str], whoami: bool
) -> None:
    """The confirmation's whoami too: a token from `.env` would make it check another credential.

    A checkout's root `.env` holds production's CLOUDFLARE_API_TOKEN; wrangler reads it unless
    told `--env-file /dev/null`, so a whoami without it would name the account that token sees
    while deploy acted as the logged-in user.
    """
    (repo / ".env").write_text("CLOUDFLARE_API_TOKEN=production-token\n", encoding="utf-8")
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    _, calls = _run(repo, args, typed)

    wrangler = [c["args"] for c in calls if c["cmd"] == "bun"]
    assert wrangler
    assert any(a[2] == "whoami" for a in wrangler) is whoami
    for argv in wrangler:
        assert argv[:2] == ["x", "wrangler"], argv
        # A deploy reads the copy rendered from the hosted config (ADR-0087).
        config = "wrangler.hosted.deploy.toml" if argv[2] == "deploy" else "wrangler.hosted.toml"
        assert argv[-4:] == ["--config", config, "--env-file", "/dev/null"], argv


def test_the_account_typed_is_the_one_wrangler_acts_on_whatever_the_environment_held(
    repo: Path,
) -> None:
    done, _ = _run(repo, ["deploy"], ["not-an-id"])

    assert done.returncode == 1
    assert "ACCOUNT_ID must be 32 hex characters" in done.stderr


def test_each_secret_reaches_wrangler_on_stdin_and_never_in_argv(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["secrets"], SECRETS_TYPED)

    assert done.returncode == 0, done.stderr
    puts = [c for c in calls if c["args"][2:4] == ["secret", "put"]]
    assert [(c["args"][4], c["stdin"]) for c in puts] == [
        ("CYRIS_ACCESS_TEAM_DOMAIN", "team.cloudflareaccess.com"),
        ("CYRIS_ACCESS_AUD", "AUD-1"),
        # Who the operator routes admit of whoever Access signs in (ADR-0037).
        ("CYRIS_HOSTED_OPERATORS", "client-id.access,owner@example.com"),
        ("ANTHROPIC_API_KEY", "sk-ant-SECRET"),
        # The tenants' vote similarity embeds on the operator's Workers AI (ADR-0049), with the
        # account id the operator confirmed.
        ("CLOUDFLARE_EMBEDDING_API_TOKEN", "cf-embed-SECRET"),
        ("CLOUDFLARE_ACCOUNT_ID", ACCOUNT),
        # Where every tenant's failed run is reported (ADR-0035).
        ("CYRIS_HOSTED_OPERATOR_WEBHOOK", OPERATOR_HOOK),
        # The sign-in mail's sender (ADR-0033).
        ("CYRIS_HOSTED_MAIL_FROM", "cyris@mail.example"),
        # What the Worker calls the operator's AI Gateway with (ADR-0078).
        ("CLOUDFLARE_AIG_TOKEN", "cf-aig-SECRET"),
        # What the operator dashboard reads the Worker's traffic with (ADR-0082).
        ("CLOUDFLARE_ANALYTICS_TOKEN", "cf-analytics-SECRET"),
        # A reader's Continue with Google (ADR-0103).
        ("CYRIS_HOSTED_GOOGLE_CLIENT_ID", "google-client.apps.googleusercontent.example"),
        ("CYRIS_HOSTED_GOOGLE_CLIENT_SECRET", "google-SECRET"),
        # A reader's Continue with Claude (ADR-0105).
        ("CYRIS_HOSTED_CLAUDE_CLIENT_ID", "clid_01ABcDeFgHiJkLmNoPqRsTuV"),
        ("CYRIS_HOSTED_CLAUDE_CLIENT_SECRET", "claude-SECRET"),
        # The email sign-in form's Turnstile check, on only with both.
        ("CYRIS_LOGIN_TURNSTILE_SITEKEY", "0x4AAAAAAA-login-sitekey"),
        ("CYRIS_LOGIN_TURNSTILE_SECRET", "turnstile-login-SECRET"),
    ]
    assert all(
        c["args"][5:] == ["--config", "wrangler.hosted.toml", "--env-file", "/dev/null"]
        for c in puts
    )
    typed_secrets = (
        "cf-aig-SECRET",
        "cf-analytics-SECRET",
        "google-SECRET",
        "claude-SECRET",
        "turnstile-login-SECRET",
    )
    for secret in ("sk-ant-SECRET", "cf-embed-SECRET", OPERATOR_HOOK, *typed_secrets):
        assert not any(secret in " ".join(c["args"]) for c in calls)
        assert secret not in done.stdout + done.stderr


def test_secrets_sets_no_backup_secret(repo: Path) -> None:
    """The daily backup writes R2 through a binding (ADR-0045): it has no credential to set."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["secrets"], SECRETS_TYPED)

    assert done.returncode == 0, done.stderr
    names = [c["args"][4] for c in calls if c["args"][2:4] == ["secret", "put"]]
    assert "CYRIS_HOSTED_MAIL_FROM" in names
    assert [n for n in names if "B2" in n or "BACKUP" in n] == []


def test_secrets_puts_neither_host_which_wrangler_hosted_toml_sets(repo: Path) -> None:
    """The reader and operator hosts are the config's vars beside its routes, never a secret."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["secrets"], SECRETS_TYPED)

    assert done.returncode == 0, done.stderr
    names = [c["args"][4] for c in calls if c["args"][2:4] == ["secret", "put"]]
    assert names
    assert [n for n in names if n.endswith("_HOST") or "HOSTED_DOMAIN" in n] == []


def test_restore_loads_one_export_into_a_new_id_and_register_names_it_paused(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    token = ["client-id.access", "client-SECRET"]

    restored, restore_calls = _run(repo, ["restore", "2026-11-22", "alpha", "alpha-copy"], token)
    (repo / "calls.jsonl").unlink()
    registered, register_calls = _run(repo, ["register", "alpha-copy", "paused"], token)
    (repo / "calls.jsonl").unlink()
    backed_up, backup_calls = _run(repo, ["backup"], token)

    assert (restored.returncode, registered.returncode, backed_up.returncode) == (0, 0, 0)
    curls = [c for c in restore_calls + register_calls + backup_calls if c["cmd"] == "curl"]
    assert [(c["args"][c["args"].index("-X") + 1], c["args"][-1]) for c in curls] == [
        ("POST", f"{URL}/hosted/tenants/alpha-copy/restore?date=2026-11-22&from=alpha"),
        ("POST", f"{URL}/hosted/tenants/alpha-copy/register?status=paused"),
        ("POST", f"{URL}/hosted/backup"),
    ]
    for c in curls:
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])


@pytest.mark.parametrize(
    "args",
    [
        ["restore"],
        ["restore", "2026-11-22", "alpha"],
        ["restore", "22-11-2026", "alpha", "alpha-copy"],
        ["restore", "2026-11-22", "alpha", "Alpha Copy"],
        ["register", "alpha", "deleted"],
        ["register", "a/b"],
    ],
)
def test_restore_and_register_refuse_bad_arguments_before_asking_for_anything(
    repo: Path, args: list[str]
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, [])

    assert done.returncode == 2
    assert "usage: " in done.stderr and "deploy|secrets" not in done.stderr
    assert calls == []


def _routes(calls: list[dict]) -> list[tuple[str, str]]:
    curls = [c for c in calls if c["cmd"] == "curl"]
    return [(c["args"][c["args"].index("-X") + 1], c["args"][-1]) for c in curls]


def test_delete_tenant_prints_what_goes_and_deletes_once_the_id_is_typed_again(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    last = {"date": "2026-11-30", "key": "2026-11-30/alpha.jsonl.gz", "purge_by": "2026-12-30"}

    done, calls = _run(
        repo,
        ["delete-tenant", "alpha"],
        ["client-id.access", "client-SECRET", "alpha"],
        LAST_EXPORT=json.dumps(last),
    )

    assert done.returncode == 0, done.stderr
    assert _routes(calls) == [
        ("GET", f"{URL}/hosted/tenants/alpha/deletion"),
        ("POST", f"{URL}/hosted/tenants/alpha/delete"),
    ]
    for c in calls:
        assert c["cmd"] == "curl"
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])
    shown = done.stdout.index("Deleting alpha (now active) deletes:")
    assert done.stdout.index("is deleted. R2 was not touched.") > shown
    assert (
        "in the registry: invites 1, sessions 2, sign_in_asks 0, inbound_addresses 1, "
        "spend_reports 0, members 2" in done.stdout
    )
    assert "in its database: 2 table(s), 43 row(s)" in done.stdout
    assert (
        "Its last export, 2026-11-30/alpha.jsonl.gz, expires by the bucket lifecycle on "
        "2026-12-30; R2 typically removes it within 24 hours, by about 2026-12-31." in done.stdout
    )
    assert sorted(p.name for p in repo.glob("cyris-hosted-*")) == []


@pytest.mark.parametrize("typed", ["", "Alpha", "bravo", "alpha-copy"])
def test_delete_tenant_deletes_nothing_unless_the_same_id_is_typed(repo: Path, typed: str) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(
        repo, ["delete-tenant", "alpha"], ["client-id.access", "client-SECRET", typed]
    )

    assert done.returncode == 1
    assert "not confirmed; nothing was deleted" in done.stderr
    assert _routes(calls) == [("GET", f"{URL}/hosted/tenants/alpha/deletion")]


def test_delete_tenant_says_when_no_export_is_left_or_r2_could_not_be_read(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    typed = ["client-id.access", "client-SECRET", "alpha"]

    none, _ = _run(repo, ["delete-tenant", "alpha"], typed)
    unread, _ = _run(
        repo, ["delete-tenant", "alpha"], typed, LAST_EXPORT='{"unread": "R2 head failed: 500"}'
    )

    assert (none.returncode, unread.returncode) == (0, 0)
    assert "R2 holds no export of alpha within its lifecycle." in none.stdout
    assert "Its last export could not be dated: R2 head failed: 500" in unread.stdout


@pytest.mark.parametrize(
    "args", [["delete-tenant"], ["delete-tenant", "Alpha"], ["delete-tenant", "a/../b"]]
)
def test_delete_tenant_refuses_a_bad_id_before_asking_for_anything(
    repo: Path, args: list[str]
) -> None:
    done, calls = _run(repo, args, [])

    assert done.returncode == 2
    assert "usage: " in done.stderr and "delete-tenant TENANT" in done.stderr
    assert "deploy|secrets" not in done.stderr
    assert calls == []


def test_secrets_refuses_an_operator_webhook_that_is_not_https(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    typed = [
        ACCOUNT,
        "yes",
        "team.cloudflareaccess.com",
        "AUD-1",
        "client-id.access",
        "sk-ant-SECRET",
        "cf-embed-SECRET",
        "hook",
    ]

    done, calls = _run(repo, ["secrets"], typed)

    assert done.returncode == 1
    assert "CYRIS_HOSTED_OPERATOR_WEBHOOK must be an https:// URL" in done.stderr
    assert [c for c in calls if c["args"][2:4] == ["secret", "put"]] == []


@pytest.mark.parametrize("args", [["secrets"], ["register"], ["check"], ["spend"]])
def test_without_the_operator_host_in_the_state_file_nothing_is_asked_or_called(
    repo: Path, args: list[str]
) -> None:
    (repo / ".env.hosted").write_text(f"HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, [ACCOUNT, "yes"])

    assert done.returncode == 1
    assert (
        "no CYRIS_STORE_HOSTED_OPERATOR_HOST in .env.hosted; the operator routes are on that host"
        in done.stderr
    )
    assert calls == []


@pytest.mark.parametrize(
    "key",
    [
        "CYRIS_STORE_HOSTED_OPERATOR_HOST",
        "CYRIS_HOSTED_BACKUP_BUCKET",
        "CYRIS_HOSTED_READING_BUCKET",
    ],
)
def test_deploy_without_a_value_it_renders_refuses_before_anything_runs(
    repo: Path, key: str
) -> None:
    state = "".join(line + "\n" for line in DEPLOY_STATE.splitlines() if not line.startswith(key))
    (repo / ".env.hosted").write_text(state, encoding="utf-8")

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 1
    assert f"refusing to deploy: no {key} in .env.hosted" in done.stderr
    assert calls == []
    assert _gate(repo) == []


def test_every_operator_call_goes_to_the_state_files_operator_host_never_a_kept_url(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["register"], ["id.access", "SECRET"])

    assert done.returncode == 0, done.stderr
    urls = [c["args"][-1] for c in calls if c["cmd"] == "curl"]
    assert urls == [f"{URL}/hosted/tenants/{t}/register" for t in ("alpha", "bravo")]


def test_check_reads_every_tenant_and_its_page_with_the_token_on_stdin_and_judges_them(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["check"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert [c["args"][-1] for c in curls] == [
        f"{URL}/hosted/spend",
        f"{URL}/hosted/tenants/alpha/report",
        f"{URL}/hosted/tenants/alpha/page",
        f"{URL}/hosted/tenants/bravo/report",
        f"{URL}/hosted/tenants/bravo/page",
    ]
    # /t/ takes a tenant session, which the operator never holds: the page is read under /hosted/.
    assert "GET /hosted/tenants/alpha/page -> HTTP 200" in done.stderr
    # The page is judged, not printed.
    assert "<meta" not in done.stdout
    for c in curls:
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])
    assert "PASS alpha" in done.stdout
    assert "PASS bravo" in done.stdout


@pytest.mark.parametrize("failing", [{}, {"NO_PAGE": "bravo"}, {"UNREACHABLE": "alpha"}])
def test_check_leaves_no_report_or_page_behind_and_prints_each_pages_hash(
    repo: Path, failing: dict[str, str]
) -> None:
    """A tenant's report and page are its content: none outlives the check, pass or fail."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, _ = _run(repo, ["check"], ["client-id.access", "client-SECRET"], **failing)

    assert list(repo.glob("cyris-hosted-report.*")) == []
    assert "reports and pages deleted" in done.stderr
    for tenant in ("alpha", "bravo"):
        page = (
            '<html><head><meta name="cyris-issue" content="2026-11-18-morning"></head>'
            f"<body>{tenant}</body></html>"
        ).encode()
        fetched = tenant not in failing.values()
        assert (f"{hashlib.sha256(page).hexdigest()} {tenant}" in done.stdout) is fetched


def test_a_token_in_the_environment_is_used_on_stdin_without_asking(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(
        repo,
        ["run"],
        [],
        CYRIS_ACCESS_CLIENT_ID="client-id.access",
        CYRIS_ACCESS_CLIENT_SECRET="client-SECRET",
    )

    assert done.returncode == 0, done.stderr
    assert "CF-Access-Client-Id of a service token" not in done.stdout + done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert len(curls) == 2
    for c in curls:
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert not any("client-SECRET" in a for a in c["args"])


def test_a_run_names_a_period_the_worker_takes(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    refused, calls = _run(repo, ["run", "noon"], [])
    done, calls = _run(repo, ["run", "evening"], ["client-id.access", "client-SECRET"])

    assert refused.returncode == 2
    assert done.returncode == 0, done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        f"{URL}/hosted/tenants/alpha/run?period=evening",
        f"{URL}/hosted/tenants/bravo/run?period=evening",
    ]


def test_a_run_the_registry_queued_is_not_a_failure(repo: Path) -> None:
    """The run route answers 202: the run waits in the registry's queue (ADR-0032)."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, _ = _run(repo, ["run", "morning"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    assert "run?period=morning -> HTTP 202" in done.stderr
    assert "FAILED" not in done.stderr


def test_schedule_sets_one_tenants_schedule_encoded_with_the_token_on_stdin(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    refused, calls = _run(repo, ["schedule", "alpha", "07:00"], [])
    done, calls = _run(
        repo,
        ["schedule", "alpha", "07:00", "Etc/GMT+8", "4"],
        ["client-id.access", "client-SECRET"],
    )

    assert refused.returncode == 2
    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == (
        f"{URL}/hosted/tenants/alpha/schedule?times=07%3A00&timezone=Etc%2FGMT%2B8&daily_run_cap=4"
    )
    assert curl["args"][curl["args"].index("-X") + 1] == "POST"
    assert "CF-Access-Client-Secret: client-SECRET" in curl["stdin"]
    assert "client-SECRET" not in " ".join(curl["args"])


def test_schedule_names_two_times_only_with_the_maximum_that_allows_them(repo: Path) -> None:
    """One time a day unless the operator allows two (ADR-0042): the maximum rides beside them."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(
        repo,
        ["schedule", "alpha", "07:00,19:00", "Asia/Taipei", "6", "2"],
        ["client-id.access", "client-SECRET"],
    )

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == (
        f"{URL}/hosted/tenants/alpha/schedule"
        "?times=07%3A00%2C19%3A00&timezone=Asia%2FTaipei&daily_run_cap=6&max_digest_times=2"
    )


def test_spend_lists_every_tenants_month_and_budget_sets_one_allowance(repo: Path) -> None:
    """The operator's two AI-allowance routes (ADR-0038), signed in as every other call is."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    token = ["client-id.access", "client-SECRET"]
    # Refused first: the call log accumulates across runs in one repo.
    refused = [
        _run(repo, args, [])
        for args in (["spend", "11-2026"], ["budget", "alpha"], ["budget", "alpha", "-1"])
    ]

    listed, now = _run(repo, ["spend"], token)
    named, november = _run(repo, ["spend", "2026-11"], token)
    set_, budget = _run(repo, ["budget", "alpha", "3.5"], token)

    for done in (listed, named, set_):
        assert done.returncode == 0, done.stderr
    # The call log accumulates across runs in one repo: each run's own call is its last.
    curls = [[[c for c in calls if c["cmd"] == "curl"][-1]] for calls in (now, november, budget)]
    assert [c["args"][-1] for [c] in curls] == [
        f"{URL}/hosted/spend",
        f"{URL}/hosted/spend?month=2026-11",
        f"{URL}/hosted/tenants/alpha/budget?usd=3.5",
    ]
    assert [c["args"][c["args"].index("-X") + 1] for [c] in curls] == ["GET", "GET", "POST"]
    for [curl] in curls:
        assert "CF-Access-Client-Secret: client-SECRET" in curl["stdin"]
        assert "client-SECRET" not in " ".join(curl["args"])
    for done, sent in refused:
        assert done.returncode == 2
        assert sent == []


def test_poll_polls_each_seeded_tenant_with_the_token_on_stdin(repo: Path) -> None:
    """The tick's RSS poll on request, so the operator can see a buffer fill and measure one."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["poll"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert [c["args"][-1] for c in curls] == [
        f"{URL}/hosted/tenants/alpha/poll",
        f"{URL}/hosted/tenants/bravo/poll",
    ]
    for c in curls:
        assert c["args"][c["args"].index("-X") + 1] == "POST"
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])


@pytest.mark.parametrize(
    ("args", "method", "route"),
    [
        (["address"], "GET", "address"),
        (["address", "rotate"], "POST", "rotate-address"),
        (["address", "revoke"], "POST", "revoke-address"),
    ],
)
def test_address_reads_rotates_or_revokes_each_tenants_newsletter_address(
    repo: Path, args: list[str], method: str, route: str
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert [c["args"][-1] for c in curls] == [
        f"{URL}/hosted/tenants/alpha/{route}",
        f"{URL}/hosted/tenants/bravo/{route}",
    ]
    for c in curls:
        assert c["args"][c["args"].index("-X") + 1] == method
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])


def test_address_refuses_a_verb_it_does_not_know_before_asking_for_anything(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["address", "delete"], [])

    assert done.returncode == 2
    assert [c for c in calls if c["cmd"] == "curl"] == []


def test_newsletter_source_adds_one_tenants_source_with_its_query_encoded(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(
        repo,
        [
            "newsletter-source",
            "bravo",
            "The Letter & Co",
            "letter@news.example",
            "https://news.example",
        ],
        ["client-id.access", "client-SECRET"],
    )

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == (
        f"{URL}/hosted/tenants/bravo/newsletter-source?name=The+Letter+%26+Co"
        "&from=letter%40news.example&homepage=https%3A%2F%2Fnews.example"
    )
    assert curl["args"][curl["args"].index("-X") + 1] == "POST"
    assert "client-SECRET" not in " ".join(curl["args"])


def test_newsletter_source_needs_a_tenant_a_name_and_a_sender_before_asking(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["newsletter-source", "alpha", "The Letter"], [])

    assert done.returncode == 2
    assert [c for c in calls if c["cmd"] == "curl"] == []


def test_register_registers_each_seeded_tenant_with_the_token_on_stdin(repo: Path) -> None:
    """The seed route seeds only a registered tenant, so the runbook registers both first."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["register"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert [c["args"][-1] for c in curls] == [
        f"{URL}/hosted/tenants/alpha/register",
        f"{URL}/hosted/tenants/bravo/register",
    ]
    for c in curls:
        assert c["args"][c["args"].index("-X") + 1] == "POST"
        assert "CF-Access-Client-Secret: client-SECRET" in c["stdin"]
        assert "client-SECRET" not in " ".join(c["args"])


@pytest.mark.parametrize(
    ("args", "route"),
    [
        (["register"], "register"),
        (["seed"], "seed"),
        (["run", "morning"], "run?period=morning"),
        (["poll"], "poll"),
        (["check"], "report"),
    ],
)
def test_a_tenant_that_never_answers_fails_alone_and_the_next_is_still_asked(
    repo: Path, args: list[str], route: str
) -> None:
    """A curl that gets no answer writes no file: the loop must not end on it, nor pass."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, ["client-id.access", "client-SECRET"], UNREACHABLE="alpha")

    assert done.returncode == 1
    # check also fetches the page of each tenant whose report came back.
    listing = [f"{URL}/hosted/spend"] if args == ["check"] else []
    page = [f"{URL}/hosted/tenants/bravo/page"] if args == ["check"] else []
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        *listing,
        f"{URL}/hosted/tenants/alpha/{route}",
        f"{URL}/hosted/tenants/bravo/{route}",
        *page,
    ]
    assert "-> HTTP 000" in done.stderr
    assert "FAILED alpha:" in done.stderr
    assert "failed for: alpha" in done.stderr
    assert "FAILED bravo" not in done.stderr


def test_a_tenant_with_an_issue_whose_page_answers_404_fails_the_check(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, _ = _run(repo, ["check"], ["client-id.access", "client-SECRET"], NO_PAGE="bravo")

    assert done.returncode == 1
    assert "PASS alpha" in done.stdout
    assert "FAIL bravo: its latest page did not answer 200" in done.stdout
    assert "GET /hosted/tenants/bravo/page -> HTTP 404" in done.stderr


def test_check_still_judges_the_reports_that_came_back(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, _ = _run(repo, ["check"], ["client-id.access", "client-SECRET"], UNREACHABLE="bravo")

    assert done.returncode == 1
    assert "PASS alpha" in done.stdout
    assert "failed for: bravo" in done.stderr


def _check(repo: Path, **env: str) -> tuple[subprocess.CompletedProcess, list[dict]]:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    return _run(repo, ["check"], ["client-id.access", "client-SECRET"], **env)


def test_check_lists_the_tenants_from_the_registry_not_the_seed(repo: Path) -> None:
    """A tenant made by an invitation has a random id (ADR-0064); only the registry knows it."""
    listed = '[["alpha", "active"], ["bravo", "active"], ["k3x9q7", "active"]]'

    done, calls = _check(repo, SPEND=listed)

    assert done.returncode == 0, done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        f"{URL}/hosted/spend",
        *(
            f"{URL}/hosted/tenants/{t}/{route}"
            for t in ("alpha", "bravo", "k3x9q7")
            for route in ("report", "page")
        ),
    ]
    assert "PASS k3x9q7" in done.stdout


def test_check_lists_only_the_registrys_tenants_so_a_seed_tenant_it_lacks_is_not_asked(
    repo: Path,
) -> None:
    done, calls = _check(repo, SPEND='[["k3x9q7", "active"]]')

    assert done.returncode == 0, done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        f"{URL}/hosted/spend",
        f"{URL}/hosted/tenants/k3x9q7/report",
        f"{URL}/hosted/tenants/k3x9q7/page",
    ]


@pytest.mark.parametrize("status", ["paused", "pending_deletion", "deleted"])
def test_check_skips_a_tenant_that_is_not_active_and_does_not_fail_for_it(
    repo: Path, status: str
) -> None:
    """A restore drill's paused copy holds its source's rows and page: judging it would fail."""
    listed = f'[["alpha", "active"], ["alpha-restored", "{status}"], ["bravo", "active"]]'

    done, calls = _check(repo, SPEND=listed)

    assert done.returncode == 0, done.stderr
    assert f"SKIP alpha-restored: {status}" in done.stdout
    assert "alpha-restored" not in " ".join(c["args"][-1] for c in calls if c["cmd"] == "curl")
    assert "PASS alpha" in done.stdout and "PASS bravo" in done.stdout


def test_a_new_tenant_with_no_issue_is_not_yet_checkable_and_does_not_fail(repo: Path) -> None:
    listed = '[["alpha", "active"], ["bravo", "active"], ["k3x9q7", "active"]]'

    done, _ = _check(repo, SPEND=listed, NO_ISSUE="k3x9q7")

    assert done.returncode == 0, done.stderr
    assert "NOT YET CHECKABLE k3x9q7: it has no issue yet" in done.stdout
    assert "PASS alpha" in done.stdout and "PASS bravo" in done.stdout
    assert "failed for" not in done.stderr


def test_a_page_that_matches_another_tenants_still_fails_the_check(repo: Path) -> None:
    listed = '[["alpha", "active"], ["bravo", "active"], ["k3x9q7", "active"]]'

    done, _ = _check(repo, SPEND=listed, PAGE_AS="k3x9q7=alpha")

    assert done.returncode == 1
    assert (
        "FAIL k3x9q7: its latest page is not the one its own database holds; "
        "its latest page is alpha's"
    ) in done.stdout
    assert "PASS alpha" in done.stdout


def test_check_with_tenants_but_none_active_says_so_and_passes(repo: Path) -> None:
    done, calls = _check(repo, SPEND='[["alpha-restored", "paused"]]')

    assert done.returncode == 0, done.stderr
    assert "no active tenant to check" in done.stdout
    assert "SKIP alpha-restored: paused" in done.stdout
    assert "FAILED" not in done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [f"{URL}/hosted/spend"]


def test_check_against_a_registry_that_lists_no_tenant_fails(repo: Path) -> None:
    """A wiped registry, or a wrong HOSTED_URL, must not pass the post-deploy smoke check."""
    done, calls = _check(repo, SPEND="[]")

    assert done.returncode == 1
    assert "FAILED spend: the registry lists no tenant" in done.stderr
    assert "no active tenant to check" not in done.stdout
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [f"{URL}/hosted/spend"]


def test_check_whose_only_active_tenant_never_answers_fails_without_saying_none_is_active(
    repo: Path,
) -> None:
    done, _ = _check(repo, SPEND='[["alpha", "active"]]', UNREACHABLE="alpha")

    assert done.returncode == 1
    assert "failed for: alpha" in done.stderr
    assert "no active tenant to check" not in done.stdout


def test_a_failed_listing_or_report_fails_the_check_rather_than_passing_nothing(
    repo: Path,
) -> None:
    # The fake takes the tenant from the URL, and /hosted/spend names none: "" is that one.
    done, calls = _check(repo, UNREACHABLE="")

    assert done.returncode == 1
    assert "FAILED spend" in done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [f"{URL}/hosted/spend"]


@pytest.mark.parametrize("action", ["invite", "revoke"])
def test_invite_and_revoke_send_the_address_in_a_json_body_on_stdin(
    repo: Path, action: str
) -> None:
    """The address goes in the body, so it is in no URL the Worker's logs keep, and no argv."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(
        repo, [action, "alpha", 'ana"q@example.com'], ["client-id.access", "client-SECRET"]
    )

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}/hosted/tenants/alpha/{action}"
    assert curl["args"][curl["args"].index("-X") + 1] == "POST"
    assert 'header = "Content-Type: application/json"' in curl["stdin"]
    # curl's config unescapes this back to {"email": "ana\"q@example.com"}.
    assert 'data = "{\\"email\\": \\"ana\\\\\\"q@example.com\\"}"' in curl["stdin"]
    assert "ana" not in " ".join(curl["args"])
    assert "CF-Access-Client-Secret: client-SECRET" in curl["stdin"]


@pytest.mark.parametrize(
    ("args", "method", "route"),
    [
        (["invite", 'dee"q@example.com'], "POST", "/hosted/invite"),
        (["revoke-invite", 'dee"q@example.com'], "POST", "/hosted/invite/revoke"),
    ],
)
def test_an_invite_with_no_tenant_sends_the_address_in_a_json_body_on_stdin(
    repo: Path, args: list[str], method: str, route: str
) -> None:
    """A new reader is invited by address alone; their first sign-in makes their tenant
    (ADR-0064). The address goes in the body, as a tenant's invite sends it."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}{route}"
    assert curl["args"][curl["args"].index("-X") + 1] == method
    assert 'data = "{\\"email\\": \\"dee\\\\\\"q@example.com\\"}"' in curl["stdin"]
    assert "dee" not in " ".join(curl["args"])


def test_invites_lists_the_addresses_invited_with_no_tenant(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["invites"], ["client-id.access", "client-SECRET"])
    missing = [_run(repo, args, [])[0] for args in (["invite"], ["revoke-invite"])]

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}/hosted/invites"
    assert curl["args"][curl["args"].index("-X") + 1] == "GET"
    assert [m.returncode for m in missing] == [2, 2]
    assert "invite EMAIL" in missing[0].stderr and "invite TENANT EMAIL" in missing[0].stderr
    assert "revoke-invite EMAIL" in missing[1].stderr


def test_inactive_lists_the_readers_the_privacy_policys_months_reach_with_a_get(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["inactive"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}/hosted/inactive"
    assert curl["args"][curl["args"].index("-X") + 1] == "GET"


def test_members_lists_one_tenant_and_every_subcommand_names_its_arguments(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["members", "bravo"], ["client-id.access", "client-SECRET"])
    missing = [_run(repo, args, [])[0] for args in (["invite", "alpha"], ["revoke"], ["members"])]

    assert done.returncode == 0, done.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        f"{URL}/hosted/tenants/bravo/members"
    ]
    assert [m.returncode for m in missing] == [2, 2, 2]
    assert "usage: " in missing[0].stderr and "invite TENANT EMAIL" in missing[0].stderr


@pytest.mark.parametrize(
    "args",
    [
        ["waitlist"],
        ["waitlist", "remove", "reader@example.com"],
        ["register"],
        ["schedule", "alpha", "07:00", "Asia/Taipei"],
        ["seed"],
        ["run", "evening"],
        ["poll"],
        ["address", "show"],
        ["newsletter-source", "alpha", "Letter", "letter@news.example"],
        ["invite", "alpha", "reader@example.com"],
        ["invite", "reader@example.com"],
        ["invites"],
        ["inactive"],
        ["revoke-invite", "reader@example.com"],
        ["revoke", "alpha", "reader@example.com"],
        ["members", "alpha"],
        ["audit", "alpha"],
        ["mcp-token", "alpha"],
        ["mcp-revoke", "alpha"],
        ["spend"],
        ["budget", "alpha", "3"],
        ["backup"],
        ["restore", "2026-11-18", "alpha", "alpha-restored"],
        ["delete-tenant", "alpha"],
        ["check"],
    ],
    ids=lambda args: args[0] + (f"-{args[1]}" if args[0] == "waitlist" and args[1:] else ""),
)
def test_no_subcommand_leaves_an_operator_answer_in_the_temp_directory(
    repo: Path, args: list[str]
) -> None:
    """An answer names readers' addresses (invite, members, waitlist) and tenants' content: it is
    on this machine only while the script runs, whether the route answered or not."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={URL}\n", encoding="utf-8")

    done, calls = _run(repo, args, ["client-id.access", "client-SECRET"])

    assert [c for c in calls if c["cmd"] == "curl"], done.stderr
    assert sorted(p.name for p in repo.glob("cyris-hosted-*")) == []


def test_a_failed_route_leaves_no_answer_behind_either(repo: Path) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={URL}\n", encoding="utf-8")

    done, _ = _run(
        repo, ["members", "alpha"], ["client-id.access", "client-SECRET"], UNREACHABLE="alpha"
    )

    assert done.returncode == 1
    assert sorted(p.name for p in repo.glob("cyris-hosted-*")) == []


def test_audit_lists_one_tenants_records_with_a_get_and_refuses_any_other_id(
    repo: Path,
) -> None:
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={URL}\n", encoding="utf-8")

    refused = [_run(repo, ["audit", *tenant], []) for tenant in ([], ["bravo/../alpha"], ["a?x"])]
    done, calls = _run(repo, ["audit", "bravo"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}/hosted/tenants/bravo/audit"
    assert curl["args"][curl["args"].index("-X") + 1] == "GET"
    assert '"answered": true' in done.stdout
    for missing, sent in refused:
        assert missing.returncode == 2
        assert "usage: " in missing.stderr and "audit TENANT" in missing.stderr
        assert sent == []


@pytest.mark.parametrize("action", ["mcp-token", "mcp-revoke"])
def test_mcp_token_and_revoke_post_one_tenants_route_and_refuse_any_other_id(
    repo: Path, action: str
) -> None:
    """A tenant's MCP token is made by the Worker and shown once, in the answer to mcp-token, with
    the command its reader connects Claude Code with; no copy of it stays on this machine
    (ADR-0067)."""
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={URL}\n", encoding="utf-8")

    refused = [_run(repo, [action, *tenant], []) for tenant in ([], ["bravo/../alpha"], ["a?x"])]
    done, calls = _run(repo, [action, "alpha"], ["client-id.access", "client-SECRET"])

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert curl["args"][-1] == f"{URL}/hosted/tenants/alpha/{action}"
    assert curl["args"][curl["args"].index("-X") + 1] == "POST"
    assert "CF-Access-Client-Secret: client-SECRET" in curl["stdin"]
    token = "cyris_mcp_" + "T" * 43
    if action == "mcp-token":
        assert (
            "claude mcp add --transport http cyris https://app.example/mcp "
            f'--header "Authorization: Bearer {token}"'
        ) in done.stdout
    else:
        assert token not in done.stdout
    assert sorted(p.name for p in repo.glob("cyris-hosted-*")) == []
    for missing, sent in refused:
        assert missing.returncode == 2
        assert "usage: " in missing.stderr and f"{action} TENANT" in missing.stderr
        assert sent == []


def test_every_cards_subcommand_is_in_one_script_and_check_judges_the_full_report(
    repo: Path,
) -> None:
    """The schedule, newsletter and sign-in cards' subcommands sit beside the rest, and `check`
    reads each page through the operator's page route and judges the report the combined Worker
    answers, its runs and newsletters included."""
    usage = _run(repo, ["no-such-command"], [])[0]
    # Each subcommand's own refusal of missing arguments, so none of them fell to the usage line.
    refused = {
        tuple(args): (_run(repo, args, []), says)
        for args, says in (
            (["schedule", "alpha"], "schedule TENANT HH:00[,HH:00] TIMEZONE"),
            (["newsletter-source", "alpha", "Letter"], "newsletter-source takes TENANT NAME FROM"),
            (["address", "no-such-verb"], "address takes show, rotate or revoke"),
            (["invite", "alpha"], "invite TENANT EMAIL"),
            (["revoke", "alpha"], "revoke TENANT EMAIL"),
            (["members"], "members TENANT"),
        )
    }
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")
    checked, calls = _run(repo, ["check"], ["client-id.access", "client-SECRET"], FULL_REPORT="1")

    assert usage.returncode == 2
    listed = "|" + usage.stderr.split("hosted.sh ", 1)[1].strip() + "|"
    for command in (
        "deploy",
        "secrets",
        "containers",
        "register [TENANT [STATUS]]",
        "schedule TENANT TIMES TIMEZONE [CAP [MOST]]",
        "seed",
        "run [morning|evening]",
        "poll",
        "address [show|rotate|revoke]",
        "newsletter-source TENANT NAME FROM [HOMEPAGE]",
        "check",
        "invite TENANT EMAIL",
        "invite EMAIL",
        "invites",
        "inactive",
        "revoke-invite EMAIL",
        "revoke TENANT EMAIL",
        "members TENANT",
        "audit TENANT",
        "spend [YYYY-MM]",
        "budget TENANT USD",
        "backup",
        "restore DATE TENANT NEW_TENANT",
        "delete-tenant TENANT",
        "mcp-token TENANT",
        "mcp-revoke TENANT",
        "tail",
        "delete",
    ):
        assert f"|{command}|" in listed, command
    for args, ((done, sent), says) in refused.items():
        assert done.returncode == 2, args
        assert says in done.stderr and "deploy|secrets" not in done.stderr, args
        assert sent == [], args
    assert checked.returncode == 0, checked.stderr
    assert [c["args"][-1] for c in calls if c["cmd"] == "curl"] == [
        f"{URL}/hosted/spend",
        f"{URL}/hosted/tenants/alpha/report",
        f"{URL}/hosted/tenants/alpha/page",
        f"{URL}/hosted/tenants/bravo/report",
        f"{URL}/hosted/tenants/bravo/page",
    ]
    assert "PASS alpha" in checked.stdout
    assert "PASS bravo" in checked.stdout


# What `.env` may say about the account, in the shapes a dotenv file takes.
ACCOUNT_LINES = [
    f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}",
    f'CLOUDFLARE_ACCOUNT_ID="{ACCOUNT}"',
    f"export CLOUDFLARE_ACCOUNT_ID='{ACCOUNT}'",
    f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT} # the trial account",
]


@pytest.mark.parametrize("line", ACCOUNT_LINES)
@pytest.mark.parametrize("action", ["deploy", "delete"])
def test_the_account_is_the_one_in_dotenv_and_is_still_confirmed_by_name(
    repo: Path, action: str, line: str
) -> None:
    (repo / ".env").write_text(f"CLOUDFLARE_API_TOKEN=production-token\n{line}\n", encoding="utf-8")

    done, calls = _run(repo, [action], ["yes"])

    assert done.returncode == 0, done.stderr
    assert f"account id:   {ACCOUNT}" in done.stdout
    assert "account name: Trial account" in done.stdout
    assert "ACCOUNT_ID of the trial Cloudflare account" not in done.stdout + done.stderr
    assert [c["args"][2] for c in calls] == ["whoami", action]


def test_nothing_is_done_to_the_account_dotenv_names_until_yes(repo: Path) -> None:
    (repo / ".env").write_text(f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}\n", encoding="utf-8")

    done, calls = _run(repo, ["delete"], ["no"])

    assert done.returncode == 1
    assert "not confirmed; nothing was done" in done.stderr
    assert [c["args"][2] for c in calls] == ["whoami"]


def test_secrets_takes_the_account_from_dotenv_and_still_asks_for_yes(repo: Path) -> None:
    (repo / ".env").write_text(f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}\n", encoding="utf-8")
    (repo / ".env.hosted").write_text(f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n", encoding="utf-8")

    done, calls = _run(repo, ["secrets"], SECRETS_TYPED[1:])

    assert done.returncode == 0, done.stderr
    [put] = [c for c in calls if c["args"][4:5] == ["CLOUDFLARE_ACCOUNT_ID"]]
    assert put["stdin"] == ACCOUNT


def test_no_other_key_of_dotenv_reaches_wrangler_and_the_file_is_never_sourced(
    repo: Path,
) -> None:
    """`.env` holds production's CLOUDFLARE_API_TOKEN, and a dotenv file is not always shell."""
    (repo / ".env").write_text(
        "CLOUDFLARE_API_TOKEN=production-token\n"
        "ANTHROPIC_API_KEY=production-anthropic\n"
        f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}\n"
        "touch SOURCED\n"
        "OTHER=$(touch SOURCED)\n",
        encoding="utf-8",
    )

    done, calls = _run(repo, ["deploy"], ["yes"])

    assert done.returncode == 0, done.stderr
    assert not (repo / "SOURCED").exists()
    assert calls
    for c in calls:
        # Only the account is in wrangler's environment, and it is the one the file names.
        assert c["env"] == {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT}
        assert "production" not in json.dumps(c)


def test_the_account_is_asked_for_when_dotenv_has_none(repo: Path) -> None:
    (repo / ".env").write_text("CLOUDFLARE_API_TOKEN=production-token\n", encoding="utf-8")

    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 0, done.stderr
    assert "ACCOUNT_ID of the trial Cloudflare account" not in done.stderr  # a prompt, not an error
    assert [c["args"][2] for c in calls] == ["whoami", "deploy"]
    assert all(c["env"] == {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT} for c in calls)


@pytest.mark.parametrize("bad", ["abc", "G" * 32, ACCOUNT.upper(), ""])
def test_an_account_in_dotenv_that_is_not_32_hex_stops_before_wrangler(
    repo: Path, bad: str
) -> None:
    (repo / ".env").write_text(f"CLOUDFLARE_ACCOUNT_ID={bad}\n", encoding="utf-8")

    # An empty value is no value: the account is asked for, as without the key.
    done, calls = _run(repo, ["deploy"], [ACCOUNT, "yes"] if not bad else [ACCOUNT])

    if bad:
        assert done.returncode == 1
        assert "CLOUDFLARE_ACCOUNT_ID in .env must be 32 hex characters" in done.stderr
        assert calls == []
    else:
        assert done.returncode == 0, done.stderr


def test_the_environments_account_never_picks_the_account(repo: Path) -> None:
    (repo / ".env").write_text(f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}\n", encoding="utf-8")

    done, calls = _run(repo, ["deploy"], ["yes"], CLOUDFLARE_ACCOUNT_ID="e" * 32)

    assert done.returncode == 0, done.stderr
    assert all(c["env"] == {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT} for c in calls)


STATE_TOKEN = (
    f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n"
    "CYRIS_ACCESS_CLIENT_ID=state-id.access\n"
    "CYRIS_ACCESS_CLIENT_SECRET=state-SECRET\n"
)


@pytest.mark.parametrize("args", [["check"], ["spend"], ["run", "morning"]])
def test_ask_access_commands_read_the_service_token_from_the_state_file(
    repo: Path, args: list[str]
) -> None:
    (repo / ".env.hosted").write_text(STATE_TOKEN, encoding="utf-8")

    done, calls = _run(repo, args, [])

    assert done.returncode == 0, done.stderr
    assert "CF-Access-Client-Id of a service token" not in done.stdout + done.stderr
    curls = [c for c in calls if c["cmd"] == "curl"]
    assert curls
    for c in curls:
        assert 'header = "CF-Access-Client-Id: state-id.access"' in c["stdin"]
        assert 'header = "CF-Access-Client-Secret: state-SECRET"' in c["stdin"]
        assert "state-SECRET" not in " ".join(c["args"])
    assert "state-SECRET" not in done.stdout + done.stderr


def test_a_token_in_the_environment_wins_over_the_state_files(repo: Path) -> None:
    (repo / ".env.hosted").write_text(STATE_TOKEN, encoding="utf-8")

    done, calls = _run(
        repo,
        ["spend"],
        [],
        CYRIS_ACCESS_CLIENT_ID="env-id.access",
        CYRIS_ACCESS_CLIENT_SECRET="env-SECRET",
    )

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert "CF-Access-Client-Id: env-id.access" in curl["stdin"]
    assert "state-" not in curl["stdin"]


@pytest.mark.parametrize(
    "half",
    ["CYRIS_ACCESS_CLIENT_ID=state-id.access\n", "CYRIS_ACCESS_CLIENT_SECRET=state-SECRET\n"],
)
def test_half_a_token_in_the_state_file_is_not_mixed_with_one_typed(repo: Path, half: str) -> None:
    (repo / ".env.hosted").write_text(
        f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n{half}", encoding="utf-8"
    )

    done, calls = _run(repo, ["spend"], ["typed-id.access", "typed-SECRET"])

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    assert "CF-Access-Client-Id: typed-id.access" in curl["stdin"]
    assert "CF-Access-Client-Secret: typed-SECRET" in curl["stdin"]


def test_deploy_leaves_the_state_file_as_it_was_but_for_its_mode(repo: Path) -> None:
    state = repo / ".env.hosted"
    kept = f"{DEPLOY_STATE}HOSTED_URL=https://old.example\nCYRIS_ACCESS_CLIENT_ID=state-id.access\n"
    state.write_text(kept, encoding="utf-8")
    state.chmod(0o644)

    done, _ = _run(repo, ["deploy"], [ACCOUNT, "yes"])

    assert done.returncode == 0, done.stderr
    assert state.read_text(encoding="utf-8") == kept
    assert stat.S_IMODE(state.stat().st_mode) == 0o600


# The fifteen names `secrets` asks for, in its order, and the value the tests type for each.
ASKED = [
    "CYRIS_ACCESS_TEAM_DOMAIN",
    "CYRIS_ACCESS_AUD",
    "CYRIS_HOSTED_OPERATORS",
    "ANTHROPIC_API_KEY",
    "CLOUDFLARE_EMBEDDING_API_TOKEN",
    "CYRIS_HOSTED_OPERATOR_WEBHOOK",
    "CYRIS_HOSTED_MAIL_FROM",
    "CLOUDFLARE_AIG_TOKEN",
    "CLOUDFLARE_ANALYTICS_TOKEN",
    "CYRIS_HOSTED_GOOGLE_CLIENT_ID",
    "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET",
    "CYRIS_HOSTED_CLAUDE_CLIENT_ID",
    "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET",
    "CYRIS_LOGIN_TURNSTILE_SITEKEY",
    "CYRIS_LOGIN_TURNSTILE_SECRET",
]
VALUES = dict(zip(ASKED, SECRETS_TYPED[2:], strict=True))
# Always put, never asked: the account.
NOT_ASKED = ["CLOUDFLARE_ACCOUNT_ID"]


def _secrets(
    repo: Path, typed: list[str], state: str = "", **env: str
) -> tuple[subprocess.CompletedProcess, dict[str, str], list[dict]]:
    """Run `secrets` with the account in `.env`, and what it put by name."""
    (repo / ".env").write_text(f"CLOUDFLARE_ACCOUNT_ID={ACCOUNT}\n", encoding="utf-8")
    (repo / ".env.hosted").write_text(
        f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n{state}", encoding="utf-8"
    )
    done, calls = _run(repo, ["secrets"], ["yes", *typed], **env)
    puts = {c["args"][4]: c["stdin"] for c in calls if c["args"][2:4] == ["secret", "put"]}
    return done, puts, calls


def test_secrets_lists_the_workers_secret_names_first_and_says_which_are_set(repo: Path) -> None:
    done, _, calls = _secrets(repo, [""] * len(ASKED), SET_SECRETS=json.dumps(ASKED))

    assert done.returncode == 0, done.stderr
    assert [c["args"][2:4] for c in calls if c["cmd"] == "bun"][:2] == [
        ["whoami", "--json"],
        ["secret", "list"],
    ]
    for name in ASKED:
        assert f"{name}: already set on the Worker" in done.stdout


def test_enter_on_every_name_already_set_puts_only_the_one_that_is_never_asked(
    repo: Path,
) -> None:
    done, puts, calls = _secrets(repo, [""] * len(ASKED), SET_SECRETS=json.dumps(ASKED))

    assert done.returncode == 0, done.stderr
    assert list(puts) == NOT_ASKED
    assert puts["CLOUDFLARE_ACCOUNT_ID"] == ACCOUNT
    # Nothing was missing, so nothing was looked up.
    assert [c for c in calls if c["cmd"] == "cf"] == []
    assert "CYRIS_ACCESS_AUD: kept as set" in done.stdout


def test_a_name_set_on_the_worker_is_replaced_only_by_a_value_typed(repo: Path) -> None:
    typed = ["", "", "", "sk-ant-NEW", "", "", "", ""]

    done, puts, _ = _secrets(repo, typed, SET_SECRETS=json.dumps(ASKED))

    assert done.returncode == 0, done.stderr
    assert puts == {
        "ANTHROPIC_API_KEY": "sk-ant-NEW",
        "CLOUDFLARE_ACCOUNT_ID": ACCOUNT,
    }
    assert "sk-ant-NEW" not in done.stdout + done.stderr


def test_a_name_not_set_and_with_no_value_is_required(repo: Path) -> None:
    done, puts, _ = _secrets(repo, ["team.cloudflareaccess.com", "AUD-1"])

    assert done.returncode == 1
    assert "not set on the Worker yet" in done.stdout
    assert "CYRIS_HOSTED_OPERATORS is required" in done.stderr
    assert puts == {}


def _typed_without(*names: str) -> list[str]:
    """What `secrets` is typed, the answer to each of `names` left empty, as Enter leaves it."""
    typed = [*SECRETS_TYPED[2:]]
    for name in names:
        typed[ASKED.index(name)] = ""
    return typed


def test_the_anthropic_key_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A Worker that names an AI Gateway sends the gateway's stored key, not its own (ADR-0078)."""
    typed = [*SECRETS_TYPED[2:]]
    typed[ASKED.index("ANTHROPIC_API_KEY")] = ""

    done, puts, _ = _secrets(repo, typed)

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {"ANTHROPIC_API_KEY"}


def test_the_anthropic_key_is_required_when_no_gateway_token_is_given(repo: Path) -> None:
    """A Messages call is sent with the key or the gateway's token, so neither refuses every run."""
    typed = [*SECRETS_TYPED[2:]]
    typed[ASKED.index("ANTHROPIC_API_KEY")] = ""
    typed[ASKED.index("CLOUDFLARE_AIG_TOKEN")] = ""

    done, puts, _ = _secrets(repo, typed)

    assert done.returncode == 1
    assert "ANTHROPIC_API_KEY is required unless" in done.stderr
    assert puts == {}


def test_the_gateway_token_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A Worker that names no AI Gateway needs no token (ADR-0078)."""
    done, puts, _ = _secrets(repo, _typed_without("CLOUDFLARE_AIG_TOKEN"))

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {"CLOUDFLARE_AIG_TOKEN"}


def test_the_analytics_token_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A dashboard with no traffic panel needs no token (ADR-0082)."""
    done, puts, _ = _secrets(repo, _typed_without("CLOUDFLARE_ANALYTICS_TOKEN"))

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {"CLOUDFLARE_ANALYTICS_TOKEN"}


def test_the_google_client_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A Worker whose readers sign in by mail alone needs no Google client (ADR-0103)."""
    done, puts, _ = _secrets(
        repo, _typed_without("CYRIS_HOSTED_GOOGLE_CLIENT_ID", "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET")
    )

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {
        "CYRIS_HOSTED_GOOGLE_CLIENT_ID",
        "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET",
    }


def test_the_claude_client_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A Worker whose readers sign in without Claude needs no Claude client (ADR-0105)."""
    done, puts, _ = _secrets(
        repo, _typed_without("CYRIS_HOSTED_CLAUDE_CLIENT_ID", "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET")
    )

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {
        "CYRIS_HOSTED_CLAUDE_CLIENT_ID",
        "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET",
    }


def test_the_login_turnstile_is_skipped_by_enter_and_nothing_is_put_for_it(repo: Path) -> None:
    """A Worker whose sign-in form needs no bot check sets neither of its two values."""
    done, puts, _ = _secrets(
        repo, _typed_without("CYRIS_LOGIN_TURNSTILE_SITEKEY", "CYRIS_LOGIN_TURNSTILE_SECRET")
    )

    assert done.returncode == 0, done.stderr
    assert set(puts) == set(ASKED + NOT_ASKED) - {
        "CYRIS_LOGIN_TURNSTILE_SITEKEY",
        "CYRIS_LOGIN_TURNSTILE_SECRET",
    }


def test_the_state_files_values_are_the_defaults_and_enter_accepts_them(repo: Path) -> None:
    state = "".join(f"{k}={v}\n" for k, v in VALUES.items())

    done, puts, calls = _secrets(
        repo, [""] * len(ASKED), state, CLOUDFLARE_API_TOKEN="production-token"
    )

    assert done.returncode == 0, done.stderr
    for secret in ("sk-ant-SECRET", "cf-embed-SECRET", OPERATOR_HOOK):
        assert not any(secret in " ".join(c["args"]) for c in calls)
    assert puts == {
        **VALUES,
        "CLOUDFLARE_ACCOUNT_ID": ACCOUNT,
    }
    # Offered from the file, so nothing was typed and nothing asked to be saved again.
    assert "Typed this time" not in done.stdout
    assert "from .env.hosted" in done.stdout


def test_a_default_for_a_secret_is_shown_masked_and_never_whole(repo: Path) -> None:
    state = "".join(f"{k}={v}\n" for k, v in VALUES.items())

    done, _, _ = _secrets(repo, [""] * len(ASKED), state)

    out = done.stdout + done.stderr
    assert "Enter uses sk-a*** from .env.hosted" in out
    assert "Enter uses http*** from .env.hosted" in out
    # Not a secret, so shown as it is.
    assert "Enter uses cyris@mail.example from .env.hosted" in out
    for secret in ("sk-ant-SECRET", "cf-embed-SECRET", OPERATOR_HOOK):
        assert secret not in out


def test_a_short_secret_default_is_masked_whole(repo: Path) -> None:
    state = "ANTHROPIC_API_KEY=sk-a\n"

    done, _, _ = _secrets(repo, ["t", "a", "o", "", "e", "https://w", "m", "", ""], state)

    assert "Enter uses **** from .env.hosted" in done.stdout


def test_typed_values_are_kept_in_the_state_file_when_the_owner_says_so(repo: Path) -> None:
    typed = [*SECRETS_TYPED[2:], "y"]

    done, puts, _ = _secrets(repo, typed, "CYRIS_ACCESS_CLIENT_ID=state-id.access\n")

    assert done.returncode == 0, done.stderr
    assert puts["ANTHROPIC_API_KEY"] == "sk-ant-SECRET"
    state = repo / ".env.hosted"
    kept = dict(line.split("=", 1) for line in state.read_text(encoding="utf-8").splitlines())
    assert kept == {
        **dict(line.split("=", 1) for line in DEPLOY_STATE.splitlines()),
        "HOSTED_URL": STALE_URL,
        "CYRIS_ACCESS_CLIENT_ID": "state-id.access",
        **VALUES,
    }
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    # The offer names the keys, never the values.
    assert "Typed this time: CYRIS_ACCESS_TEAM_DOMAIN CYRIS_ACCESS_AUD" in done.stdout
    for secret in ("sk-ant-SECRET", "cf-embed-SECRET", OPERATOR_HOOK):
        assert secret not in done.stdout + done.stderr
    assert not list(repo.glob(".env.hosted.new"))


@pytest.mark.parametrize("answer", ["n", "", "no"])
def test_typed_values_are_not_kept_unless_the_owner_says_so(repo: Path, answer: str) -> None:
    done, _, _ = _secrets(repo, [*SECRETS_TYPED[2:], answer])

    assert done.returncode == 0, done.stderr
    assert (repo / ".env.hosted").read_text(
        encoding="utf-8"
    ) == f"{DEPLOY_STATE}HOSTED_URL={STALE_URL}\n"


def test_only_what_was_typed_is_offered_for_saving(repo: Path) -> None:
    state = f"CYRIS_ACCESS_TEAM_DOMAIN={VALUES['CYRIS_ACCESS_TEAM_DOMAIN']}\n"
    typed = ["", *SECRETS_TYPED[3:], "y"]

    done, _, _ = _secrets(repo, typed, state)

    assert "Typed this time: CYRIS_ACCESS_AUD CYRIS_HOSTED_OPERATORS" in done.stdout
    assert "Typed this time: CYRIS_ACCESS_TEAM_DOMAIN" not in done.stdout


def test_a_failed_listing_is_reported_and_every_name_is_asked_as_unset(repo: Path) -> None:
    done, puts, _ = _secrets(repo, SECRETS_TYPED[2:], LIST_FAILS="1")

    assert done.returncode == 0, done.stderr
    assert "could not list the Worker's secrets" in done.stderr
    assert "not set on the Worker yet" in done.stdout
    assert set(puts) == set(ASKED + NOT_ASKED)


def test_the_operator_webhook_from_the_state_file_must_still_be_https(repo: Path) -> None:
    state = "CYRIS_HOSTED_OPERATOR_WEBHOOK=hook\n"

    done, puts, _ = _secrets(repo, [*SECRETS_TYPED[2:7], "", "mail", ""], state)

    assert done.returncode == 1
    assert "CYRIS_HOSTED_OPERATOR_WEBHOOK must be an https:// URL" in done.stderr
    assert puts == {}


# What cf answers: the organization, the applications of the account and its service tokens.
CF_ORG = json.dumps({"auth_domain": "cf-team.cloudflareaccess.com", "name": "team"})
CF_APP = {
    "name": "cyris-hosted",
    "aud": "AUD-FROM-CF",
    # Access covers the operator host whole.
    "domain": OPERATOR_HOST,
    "policies": [
        {"decision": "bypass", "include": [{"service_token": {"token_id": "tok-bypass"}}]},
        {"decision": "non_identity", "include": [{"service_token": {"token_id": "tok-1"}}]},
    ],
}
CF_OTHER_APP = {
    "name": "cyris-other",
    "aud": "AUD-OTHER",
    "domain": "other.example.com/*",
    "policies": [{"decision": "allow", "include": [{"service_token": {"token_id": "tok-2"}}]}],
}
CF_TOKENS = [
    {"id": "tok-1", "name": "operator", "client_id": "cf-id.access"},
    {"id": "tok-2", "name": "other", "client_id": "other-id.access"},
    {"id": "tok-bypass", "name": "bypass", "client_id": "bypass-id.access"},
]


def _cf(*, org: str = CF_ORG, apps: list | None = None, tokens: list | None = None) -> dict:
    return {
        "CF_ORG": org,
        "CF_APPS": json.dumps([CF_OTHER_APP, CF_APP] if apps is None else apps),
        "CF_TOKENS": json.dumps(CF_TOKENS if tokens is None else tokens),
    }


def test_team_domain_aud_and_client_id_are_read_from_cf_and_offered_as_defaults(
    repo: Path,
) -> None:
    typed = ["", "", "", *SECRETS_TYPED[5:]]

    done, puts, calls = _secrets(repo, typed, CLOUDFLARE_API_TOKEN="production-token", **_cf())

    assert done.returncode == 0, done.stderr
    assert puts["CYRIS_ACCESS_TEAM_DOMAIN"] == "cf-team.cloudflareaccess.com"
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-FROM-CF"
    # The service token the application's allowing policy names, not the bypass one.
    assert puts["CYRIS_HOSTED_OPERATORS"] == "cf-id.access"
    assert "Enter uses cf-team.cloudflareaccess.com from cf" in done.stdout
    # cf ran where no .env is, with no token from the shell, on the account from .env.
    cf_calls = [c for c in calls if c["cmd"] == "cf"]
    assert [c["args"] for c in cf_calls] == [
        ["zero-trust", "organization", "get"],
        [
            "zero-trust",
            "access",
            "applications",
            "list",
            "--domain",
            OPERATOR_HOST,
        ],
        ["zero-trust", "access", "service-tokens", "list"],
    ]
    for c in cf_calls:
        assert Path(c["cwd"]).resolve() == (repo / "workers").resolve()
        assert (c["dotenv_here"], c["token_set"], c["account"]) == (False, False, ACCOUNT)


def test_cf_answers_in_a_result_envelope_are_read_too(repo: Path) -> None:
    env = _cf(org=json.dumps({"result": json.loads(CF_ORG)}))
    env["CF_APPS"] = json.dumps({"result": json.loads(env["CF_APPS"])})
    env["CF_TOKENS"] = json.dumps({"result": CF_TOKENS})

    done, puts, _ = _secrets(repo, ["", "", "", *SECRETS_TYPED[5:]], **env)

    assert done.returncode == 0, done.stderr
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-FROM-CF"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "cf-id.access"


def test_a_value_typed_over_a_cf_default_is_put_and_offered_for_saving(repo: Path) -> None:
    typed = ["", "", "ops-id.access,me@example.com", *SECRETS_TYPED[5:], "y"]

    done, puts, _ = _secrets(repo, typed, **_cf())

    assert done.returncode == 0, done.stderr
    assert puts["CYRIS_HOSTED_OPERATORS"] == "ops-id.access,me@example.com"
    kept = (repo / ".env.hosted").read_text(encoding="utf-8")
    assert "CYRIS_HOSTED_OPERATORS=ops-id.access,me@example.com\n" in kept
    # What cf supplied was not typed, so it is not kept.
    assert "AUD-FROM-CF" not in kept


def test_a_name_the_state_file_holds_is_not_looked_up_in_cf(repo: Path) -> None:
    state = (
        "CYRIS_ACCESS_TEAM_DOMAIN=state-team.cloudflareaccess.com\n"
        "CYRIS_ACCESS_AUD=AUD-STATE\n"
        "CYRIS_HOSTED_OPERATORS=state-id.access\n"
    )

    done, puts, calls = _secrets(repo, ["", "", "", *SECRETS_TYPED[5:]], state, **_cf())

    assert done.returncode == 0, done.stderr
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-STATE"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "state-id.access"
    assert [c for c in calls if c["cmd"] == "cf"] == []


def test_a_name_already_set_is_not_looked_up_either(repo: Path) -> None:
    done, _, calls = _secrets(
        repo,
        ["", "", "", *SECRETS_TYPED[5:]],
        SET_SECRETS=json.dumps(ASKED[:3]),
        **_cf(),
    )

    assert done.returncode == 0, done.stderr
    assert [c for c in calls if c["cmd"] == "cf"] == []


def test_when_cf_fails_the_reason_is_printed_and_the_owner_is_asked(repo: Path) -> None:
    done, puts, _ = _secrets(repo, SECRETS_TYPED[2:], CF_FAILS="Authentication error (10000)")

    assert done.returncode == 0, done.stderr
    assert "cf could not read the team domain: Authentication error (10000)" in done.stderr
    assert "cf could not read the Access applications: Authentication error (10000)" in done.stderr
    assert puts["CYRIS_ACCESS_TEAM_DOMAIN"] == "team.cloudflareaccess.com"
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-1"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "client-id.access,owner@example.com"


def test_an_unreadable_cf_answer_falls_back_to_asking_with_the_reason(repo: Path) -> None:
    done, puts, _ = _secrets(
        repo, SECRETS_TYPED[2:], CF_ORG="not json", CF_APPS="not json", CF_TOKENS="[]"
    )

    assert done.returncode == 0, done.stderr
    assert "cf: could not read the answer" in done.stderr
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-1"


def test_no_application_covering_the_hosted_path_is_reported_and_asked(repo: Path) -> None:
    done, puts, _ = _secrets(
        repo,
        ["", "AUD-1", "client-id.access", *SECRETS_TYPED[5:]],
        **_cf(apps=[CF_OTHER_APP]),
    )

    assert done.returncode == 0, done.stderr
    assert f"no Access application covers {OPERATOR_HOST}/hosted/*" in done.stderr
    assert puts["CYRIS_ACCESS_TEAM_DOMAIN"] == "cf-team.cloudflareaccess.com"
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-1"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "client-id.access"


def test_several_service_tokens_are_listed_and_the_client_id_is_asked(repo: Path) -> None:
    app = {
        **CF_APP,
        "policies": [
            {
                "decision": "non_identity",
                "include": [
                    {"service_token": {"token_id": "tok-1"}},
                    {"service_token": {"token_id": "tok-2"}},
                ],
            }
        ],
    }

    done, puts, _ = _secrets(
        repo, ["", "", "typed-id.access", *SECRETS_TYPED[5:]], **_cf(apps=[app])
    )

    assert done.returncode == 0, done.stderr
    assert (
        "allows several service tokens: operator (cf-id.access), other (other-id.access)"
        in done.stderr
    )
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-FROM-CF"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "typed-id.access"


def test_an_application_that_allows_any_service_token_lists_the_accounts_and_asks(
    repo: Path,
) -> None:
    app = {
        **CF_APP,
        "policies": [{"decision": "non_identity", "include": [{"any_valid_service_token": {}}]}],
    }

    done, puts, _ = _secrets(
        repo, ["", "", "typed-id.access", *SECRETS_TYPED[5:]], **_cf(apps=[app])
    )

    assert done.returncode == 0, done.stderr
    assert "allows any valid service token; the account has: operator (cf-id.access)" in done.stderr
    assert puts["CYRIS_HOSTED_OPERATORS"] == "typed-id.access"


def test_two_applications_covering_the_path_are_listed_and_the_aud_is_asked(repo: Path) -> None:
    twin = {
        **CF_APP,
        "name": "cyris-hosted-2",
        "aud": "AUD-TWIN",
        "domain": f"{OPERATOR_HOST}/*",
    }

    done, puts, _ = _secrets(
        repo, ["", "AUD-TYPED", "id.access", *SECRETS_TYPED[5:]], **_cf(apps=[CF_APP, twin])
    )

    assert done.returncode == 0, done.stderr
    assert f"several Access applications cover {OPERATOR_HOST}/hosted/*" in done.stderr
    assert "cyris-hosted (AUD-FROM-CF), cyris-hosted-2 (AUD-TWIN)" in done.stderr
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-TYPED"


def test_service_tokens_that_cf_cannot_list_cost_only_the_client_id(repo: Path) -> None:
    env = _cf()
    del env["CF_TOKENS"]

    done, puts, _ = _secrets(repo, ["", "", "typed-id.access", *SECRETS_TYPED[5:]], **env)

    assert done.returncode == 0, done.stderr
    assert "cf could not read the service tokens: no such thing in this account" in done.stderr
    assert puts["CYRIS_ACCESS_AUD"] == "AUD-FROM-CF"
    assert puts["CYRIS_HOSTED_OPERATORS"] == "typed-id.access"


def _spend_token(repo: Path, state: str) -> str:
    """The curl config a `spend` sent, signed in with whatever the state file said."""
    (repo / ".env.hosted").write_text(DEPLOY_STATE + state, encoding="utf-8")
    done, calls = _run(repo, ["spend"], [])
    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    return curl["stdin"]


@pytest.mark.parametrize("secret", ["abc=", "abc==", "a=b", "a=b=", "=lead"])
def test_a_value_keeps_every_equals_sign_after_the_first(repo: Path, secret: str) -> None:
    """Base64 pads with "=": a secret ending in one must come back whole, or Access refuses it."""
    sent = _spend_token(
        repo,
        f"HOSTED_URL={STALE_URL}\nCYRIS_ACCESS_CLIENT_ID=id.access\nCYRIS_ACCESS_CLIENT_SECRET={secret}\n",
    )

    assert f'header = "CF-Access-Client-Secret: {secret}"\n' in sent


def test_a_saved_value_ending_in_equals_is_put_whole_on_the_next_run(repo: Path) -> None:
    padded = "sk-ant-xyzw1="
    typed = [*SECRETS_TYPED[2:], "y"]
    typed[typed.index("sk-ant-SECRET")] = padded
    first, _, _ = _secrets(repo, typed)
    assert first.returncode == 0, first.stderr
    assert f"ANTHROPIC_API_KEY={padded}\n" in (repo / ".env.hosted").read_text(encoding="utf-8")
    (repo / "calls.jsonl").unlink()

    done, calls = _run(repo, ["secrets"], ["yes", *[""] * len(ASKED)])

    assert done.returncode == 0, done.stderr
    puts = {c["args"][4]: c["stdin"] for c in calls if c["args"][2:4] == ["secret", "put"]}
    assert puts["ANTHROPIC_API_KEY"] == padded


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("id.access\r", "id.access"),
        ("  id.access  ", "id.access"),
        ('"id.access"', "id.access"),
        ("'id.access'", "id.access"),
        ('  "id.access"  \r', "id.access"),
        ('""id.access""', '"id.access"'),
        ("\"id.access'", "\"id.access'"),
        ('"id.access', '"id.access'),
        ("id\\.acc\\ess", "id\\.acc\\ess"),
        ('"a b # c"', "a b # c"),
        ('""', ""),
    ],
)
def test_a_hand_edited_value_is_read_as_a_dotenv_file_would(
    repo: Path, written: str, read: str
) -> None:
    state = DEPLOY_STATE.replace("\n", "\r\n") + (
        f"HOSTED_URL={STALE_URL}\r\n"
        f"CYRIS_ACCESS_CLIENT_ID={written}\r\n"
        "CYRIS_ACCESS_CLIENT_SECRET=secret-value\r\n"
    )
    (repo / ".env.hosted").write_bytes(state.encode())
    token = ["typed-id.access", "typed-SECRET"] if not read else []

    done, calls = _run(repo, ["spend"], token)

    assert done.returncode == 0, done.stderr
    [curl] = [c for c in calls if c["cmd"] == "curl"]
    # A CRLF file does not leave a CR in the host either.
    assert curl["args"][-1] == f"{URL}/hosted/spend"
    assert 'header = "CF-Access-Client-Secret: secret-value"' in curl["stdin"] or not read
    if read:
        assert f'header = "CF-Access-Client-Id: {read}"\n' in curl["stdin"]
    else:
        assert 'header = "CF-Access-Client-Id: typed-id.access"' in curl["stdin"]


@pytest.mark.parametrize(
    "line", ["CYRIS_ACCESS_CLIENT_ID = id.access", "  CYRIS_ACCESS_CLIENT_ID=id.access"]
)
def test_whitespace_round_a_key_does_not_hide_it(repo: Path, line: str) -> None:
    sent = _spend_token(repo, f"HOSTED_URL={STALE_URL}\n{line}\nCYRIS_ACCESS_CLIENT_SECRET = s\n")

    assert 'header = "CF-Access-Client-Id: id.access"' in sent
    assert 'header = "CF-Access-Client-Secret: s"' in sent


def test_a_quoted_default_is_offered_without_its_quotes(repo: Path) -> None:
    state = f'ANTHROPIC_API_KEY="{VALUES["ANTHROPIC_API_KEY"]}"\r\n'

    done, puts, _ = _secrets(repo, ["t", "a", "o", "", "e", "https://w", "m"], state)

    assert done.returncode == 0, done.stderr
    assert puts["ANTHROPIC_API_KEY"] == VALUES["ANTHROPIC_API_KEY"]


# Stands in for grep: records the mode of the file its stdout was opened as (the temp file at the
# moment it is created, before anything chmods it), then runs the real one.
GREP = """#!/usr/bin/env python3
import os, stat, sys
here = os.path.dirname(os.path.abspath(__file__))
mode = os.fstat(1).st_mode
if stat.S_ISREG(mode):
    with open(os.environ["MODES"], "a") as log:
        log.write(oct(mode & 0o777) + "\\n")
real = next(
    os.path.join(d, "grep") for d in os.environ["PATH"].split(":")
    if d and os.path.abspath(d) != here and os.path.exists(os.path.join(d, "grep"))
)
os.execv(real, [real, *sys.argv[1:]])
"""


@pytest.mark.parametrize("stale", [False, True])
def test_the_temp_state_file_is_mode_600_before_a_secret_is_written_into_it(
    repo: Path, stale: bool
) -> None:
    """It holds every saved secret while it is copied: a mode set afterwards leaves a window."""
    grep = repo / "bin" / "grep"
    grep.write_text(GREP, encoding="utf-8")
    grep.chmod(grep.stat().st_mode | stat.S_IEXEC)
    state = repo / ".env.hosted"
    state.write_text(
        f"{DEPLOY_STATE}HOSTED_URL=http://old\nANTHROPIC_API_KEY=sk-ant-SECRET\n", encoding="utf-8"
    )
    if stale:
        # A temp file an earlier, killed run left, which a redirect would write into at its mode.
        (repo / ".env.hosted.new").write_text("stale\n", encoding="utf-8")
        (repo / ".env.hosted.new").chmod(0o644)
    modes = repo / "modes.txt"
    previous = os.umask(0o022)
    try:
        # What `secrets` was typed, saved when the owner says so: one rewrite per value.
        done, _ = _run(repo, ["secrets"], [*SECRETS_TYPED, "y"], MODES=str(modes))
    finally:
        os.umask(previous)

    assert done.returncode == 0, done.stderr
    assert "saved to .env.hosted" in done.stdout
    # Every grep that wrote a file for the rewrite wrote one that was already mode 600.
    assert set(modes.read_text(encoding="utf-8").split()) == {"0o600"}
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    assert "ANTHROPIC_API_KEY=sk-ant-SECRET\n" in state.read_text(encoding="utf-8")
    assert not (repo / ".env.hosted.new").exists()
