"""Hosted mode is its own deployment, and the default one deploys what it deployed before.

`wrangler.toml` is what a release deploys to production (ADR-0094). The hosted Worker lives in
`wrangler.hosted.toml` instead, deployed by the release's `hosted` job (ADR-0095), and the two must
share no name, class, binding, container application or migration: a hosted name in the default
file would deploy a tenant's database class to production, and a production name in the hosted file
would deploy over production's. The seed the hosted Worker writes into a tenant's database must
also be settings and sources a run can load, which only cyris can say.
"""

import json
import math
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from cyris.adapters.fetch import article_page
from cyris.adapters.fetch.newsletter_worker_source import UNMATCHED_HOLD_DAYS
from cyris.adapters.hosted import OPERATOR_ORIGIN, OPERATOR_TIMEOUT_SECONDS
from cyris.adapters.hosted_spend import (
    ANTHROPIC_ROUTE,
    GEMINI_ROUTE,
    MODEL_ORIGIN,
    SPEND_ORIGIN,
    WORKERS_AI_ROUTE,
    model_gateway,
)
from cyris.adapters.output.hosted_pages import (
    INTEREST_PAGE,
    ISSUE_NUMBERS,
    READER_SITE_LINKS,
    SETTINGS_PAGE,
)
from cyris.adapters.output.html_digest import INTEREST_MAP_ENABLED
from cyris.adapters.store.source_store import source_from_row
from cyris.adapters.store.tenant_gateway import GATEWAY_ORIGIN
from cyris.config import (
    HOSTED_B_GRADE_ENV_VARS,
    HOSTED_HOST,
    REQUIRED_KEYS,
    TENANT_ID,
    validate_setting,
)

pytestmark = [pytest.mark.unit, pytest.mark.guard]

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "workers/app/src"

# Every name hosted mode introduces, any one of which in the default file would deploy it.
HOSTED_NAMES = (
    "cyris-hosted",
    "hosted.js",
    "TenantContainer",
    "TenantDb",
    "TENANT_RUN",
    "TENANT_DB",
    "TenantRegistry",
    "REGISTRY",
)


def _toml(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def _js(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _classes(config: dict) -> set[str]:
    bound = {b["class_name"] for b in config.get("durable_objects", {}).get("bindings", [])}
    contained = {c["class_name"] for c in config.get("containers", [])}
    migrated = {c for m in config.get("migrations", []) for c in m.get("new_sqlite_classes", [])}
    return bound | contained | migrated


def _imports(module: str) -> set[str]:
    """Every local module `module` reaches through its imports, itself included."""
    seen: set[str] = set()
    todo = [module]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        found = re.findall(
            r'^\s*(?:import|export)\b[^;]*?from\s+"\./([\w.]+)"', _js(name), re.M | re.S
        )
        todo.extend(found)
    return seen


def test_the_default_file_names_nothing_hosted_and_defines_no_environment() -> None:
    """A second environment would make every production deploy warn that none was named."""
    text = (ROOT / "wrangler.toml").read_text(encoding="utf-8")
    config = tomllib.loads(text)

    assert [name for name in HOSTED_NAMES if name in text] == []
    assert "env" not in config
    assert config["name"] == "cyris-app"
    assert config["main"] == "workers/app/src/index.js"
    assert _classes(config) == {"CyrisContainer"}


def test_the_hosted_worker_is_reached_only_on_its_two_custom_domains() -> None:
    """No workers.dev and no Preview URL: each would be a public hostname outside both hosts.

    So every request the Worker routes came to the reader host or the operator host, which the
    Access application covers whole (ADR-0033).
    """
    hosted = _toml("wrangler.hosted.toml")
    reader, operator = (hosted["vars"][_host_name(c)] for c in ("READER_HOST", "OPERATOR_HOST"))

    assert hosted["workers_dev"] is False
    assert hosted["preview_urls"] is False
    assert hosted["routes"] == [
        {"pattern": reader, "custom_domain": True},
        {"pattern": operator, "custom_domain": True},
    ]


# The placeholders wrangler.hosted.toml holds where the owner's values were (ADR-0087), which
# scripts/render-hosted-config.sh replaces at deploy. The issue mail's pilot tenant has none: it is
# only ever passed with --var.
PLACEHOLDERS = {
    "operator": "operator.example.com",
    "backup": "example-hosted-backup",
    "reading": "example-hosted-reading",
}
OPERATOR_VAR = "CYRIS_STORE_HOSTED_OPERATOR_HOST"
PILOT_VAR = "CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT"
FLAGSHIP_VAR = "CYRIS_HOSTED_FLAGSHIP_APP_ID"


def assert_hosted_template(text: str) -> None:
    """The owner's four values are placeholders, as assert_fork_neutral holds wrangler.toml's."""
    config = tomllib.loads(text)
    operator_routes = [r["pattern"] for r in config["routes"][1:]]
    assert operator_routes == [PLACEHOLDERS["operator"]], f"operator route {operator_routes}"
    assert config["vars"].get(OPERATOR_VAR) == PLACEHOLDERS["operator"], OPERATOR_VAR
    assert PILOT_VAR not in config["vars"], PILOT_VAR
    # The Flagship app id is optional (ADR-0109): the tracked file carries no binding, only the
    # comment the render turns into one.
    assert "flagship" not in config, "flagship binding"
    assert 'app_id = "example-flagship-app-id"' in text
    assert not re.search(r"^app_id\s*=", text, re.M), "an owner's Flagship app id"
    buckets = {b["binding"]: b["bucket_name"] for b in config["r2_buckets"]}
    assert buckets == {"BACKUP": PLACEHOLDERS["backup"], "READING": PLACEHOLDERS["reading"]}, (
        f"buckets {buckets}"
    )


def test_the_hosted_file_holds_placeholders_for_the_owners_values() -> None:
    assert_hosted_template((ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("placeholder", "value"),
    [
        ('pattern = "operator.example.com"', 'pattern = "ops.owner.test"'),
        ('OPERATOR_HOST = "operator.example.com"', 'OPERATOR_HOST = "ops.owner.test"'),
        (f'# {PILOT_VAR} = "example-tenant"', f'{PILOT_VAR} = "tenant1"'),
        ('"example-hosted-backup"', '"owner-backup"'),
        ('"example-hosted-reading"', '"owner-reading"'),
        ('# app_id = "example-flagship-app-id"', 'app_id = "owner-flag-app"'),
    ],
)
def test_an_owners_value_in_the_hosted_file_fails_the_gate(placeholder: str, value: str) -> None:
    text = (ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8")
    assert text.count(placeholder) == 1

    with pytest.raises(AssertionError):
        assert_hosted_template(text.replace(placeholder, value))


RENDER = ROOT / "scripts/render-hosted-config.sh"
DEPLOY_VALUES = {
    OPERATOR_VAR: "ops.cyris.example",
    "CYRIS_HOSTED_BACKUP_BUCKET": "trial-backup-bucket",
    "CYRIS_HOSTED_READING_BUCKET": "trial-reading-bucket",
}


def _render(tmp_path: Path, **values: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(RENDER), str(tmp_path / "out.toml")],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **values},
    )


def test_the_render_fills_the_route_and_both_buckets_and_leaves_the_vars(tmp_path: Path) -> None:
    done = _render(tmp_path, **DEPLOY_VALUES)

    assert done.returncode == 0, done.stderr
    template = (ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8")
    rendered = tomllib.loads((tmp_path / "out.toml").read_text(encoding="utf-8"))
    expected = tomllib.loads(template)
    expected["routes"][1]["pattern"] = "ops.cyris.example"
    expected["r2_buckets"][0]["bucket_name"] = "trial-backup-bucket"
    expected["r2_buckets"][1]["bucket_name"] = "trial-reading-bucket"
    # The vars stay the template's: the deploy passes the owner's with --var.
    assert rendered == expected


def test_the_render_makes_the_flagship_binding_only_for_an_app_id_and_never_provisions_one(
    tmp_path: Path,
) -> None:
    """ADR-0109: no app id, no binding and a deploy that succeeds (every flag off); an app id, the
    binding FLAGS to that app. The tracked file is otherwise rendered the same either way."""
    plain = _render(tmp_path, **DEPLOY_VALUES)
    assert plain.returncode == 0, plain.stderr
    without = tomllib.loads((tmp_path / "out.toml").read_text(encoding="utf-8"))
    assert "flagship" not in without

    for empty in ("", None):
        values = DEPLOY_VALUES if empty is None else {**DEPLOY_VALUES, FLAGSHIP_VAR: empty}
        assert _render(tmp_path, **values).returncode == 0
        assert tomllib.loads((tmp_path / "out.toml").read_text(encoding="utf-8")) == without

    done = _render(tmp_path, **DEPLOY_VALUES, **{FLAGSHIP_VAR: "trial-flag-app-1"})
    assert done.returncode == 0, done.stderr
    with_app = tomllib.loads((tmp_path / "out.toml").read_text(encoding="utf-8"))
    assert with_app.pop("flagship") == [{"binding": "FLAGS", "app_id": "trial-flag-app-1"}]
    assert with_app == without
    # Wrangler is handed an id, never asked to make an app.
    template = (ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8")
    assert "provision" not in template.lower().replace("never provisioned", "")


@pytest.mark.parametrize(
    "bad", ['app"id', "app\nmain = 'x'", "app id", "example-flagship-app-id"], ids=repr
)
def test_the_render_refuses_a_flagship_app_id_toml_would_read_as_more_than_a_name(
    tmp_path: Path, bad: str
) -> None:
    done = _render(tmp_path, **DEPLOY_VALUES, **{FLAGSHIP_VAR: bad})

    assert done.returncode == 1
    assert FLAGSHIP_VAR in done.stderr
    assert not (tmp_path / "out.toml").exists()


@pytest.mark.parametrize("name", sorted(DEPLOY_VALUES))
@pytest.mark.parametrize("how", ["missing", "empty", "placeholder"])
def test_the_render_refuses_a_value_missing_or_left_a_placeholder(
    tmp_path: Path, name: str, how: str
) -> None:
    values = dict(DEPLOY_VALUES)
    placeholder = {
        OPERATOR_VAR: PLACEHOLDERS["operator"],
        "CYRIS_HOSTED_BACKUP_BUCKET": PLACEHOLDERS["backup"],
        "CYRIS_HOSTED_READING_BUCKET": PLACEHOLDERS["reading"],
    }[name]
    if how == "missing":
        del values[name]
    else:
        values[name] = "" if how == "empty" else placeholder

    done = _render(tmp_path, **values)

    assert done.returncode == 1
    assert name in done.stderr
    assert not (tmp_path / "out.toml").exists()


@pytest.mark.parametrize(
    "bad", ['ops".cyris.example', "ops.cyris.example\nmain = 'x'", "Ops.Cyris.Example"]
)
def test_the_render_refuses_a_value_toml_would_read_as_more_than_a_name(
    tmp_path: Path, bad: str
) -> None:
    """The value goes into the file unescaped, so only a lowercase host or bucket name passes."""
    done = _render(tmp_path, **{**DEPLOY_VALUES, OPERATOR_VAR: bad})

    assert done.returncode == 1
    assert OPERATOR_VAR in done.stderr
    assert not (tmp_path / "out.toml").exists()


def test_the_rendered_file_is_ignored_by_git() -> None:
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "wrangler.hosted.deploy.toml"], cwd=ROOT, check=False
    )
    assert ignored.returncode == 0


def test_the_default_file_keeps_its_own_hosts_and_names_neither_hosted_one() -> None:
    hosted = _toml("wrangler.hosted.toml")
    text = (ROOT / "wrangler.toml").read_text(encoding="utf-8")
    default = tomllib.loads(text)

    assert default["workers_dev"] is True
    assert "routes" not in default
    assert [h for h in (r["pattern"] for r in hosted["routes"]) if h in text] == []


def test_the_default_worker_bundles_no_hosted_module() -> None:
    reached = _imports("index.js")

    assert "container.js" in reached
    assert [m for m in reached if m.startswith(("hosted", "tenant_"))] == []


def test_the_hosted_file_shares_nothing_with_the_default_one() -> None:
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")

    assert hosted["name"] == "cyris-hosted" != default["name"]
    assert hosted["main"] == "workers/app/src/hosted.js"
    assert _classes(hosted) == {"TenantContainer", "TenantDb", "TenantRegistry"}
    assert _classes(hosted) & _classes(default) == set()
    [container] = hosted["containers"]
    assert container["name"] not in {c["name"] for c in default["containers"]}
    bindings = {b["name"] for b in hosted["durable_objects"]["bindings"]}
    assert bindings == {"TENANT_RUN", "TENANT_DB", "REGISTRY"}
    assert bindings & {b["name"] for b in default["durable_objects"]["bindings"]} == set()
    assert "CYRIS_APP_WORKER_NAME" not in hosted.get("vars", {})


def test_only_the_hosted_file_binds_the_sign_in_mail() -> None:
    """The readers' sign-in mail (ADR-0033) and issue mail (ADR-0081) are the hosted Worker's;
    production sends none."""
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")

    assert "send_email" not in default
    assert {b["name"] for b in hosted["send_email"]} == {"MAIL", "ISSUE_MAIL"}
    assert {"name": "MAIL"} in hosted["send_email"]
    assert "env.MAIL" in _js("hosted.js")


def test_only_the_hosted_file_limits_the_mcp_endpoint_by_the_binding_it_reads() -> None:
    """The MCP endpoint's cap on a tenant's calls (ADR-0067) is a binding of the hosted file, one
    name from it to the Worker, and production has no endpoint to cap."""
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")
    [name] = re.findall(r'^export const MCP_LIMIT = "(\w+)";', _js("hosted_mcp.js"), re.M)

    assert "ratelimits" not in default
    [limit] = [limit for limit in hosted["ratelimits"] if limit["name"] == name]
    assert int(limit["namespace_id"]) > 0
    assert limit["simple"]["period"] in (10, 60)
    assert "env[MCP_LIMIT]" in _js("hosted.js")


def test_only_the_hosted_file_binds_the_oauth_store_the_library_reads() -> None:
    """OAuth for the MCP endpoint (ADR-0084) keeps its grants, and the clients that register
    themselves (ADR-0085), in a KV namespace of the hosted file alone, by the one name the library
    reads, its client lookups need the flag that sends a fetch to this zone through the front door,
    registration keeps the library's own redirect rules, and its open routes have a rate limit of
    their own; production has none of them."""
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")
    [name] = re.findall(r'^export const OAUTH_KV = "(\w+)";', _js("hosted_oauth.js"), re.M)
    [limited] = re.findall(r'^export const OAUTH_LIMIT = "(\w+)";', _js("hosted_oauth.js"), re.M)
    limits = {limit["name"]: limit for limit in hosted["ratelimits"]}

    assert "kv_namespaces" not in default
    assert hosted["kv_namespaces"] == [{"binding": name}]
    assert name == "OAUTH_KV"
    assert "global_fetch_strictly_public" in hosted["compatibility_flags"]
    assert "global_fetch_strictly_public" not in default.get("compatibility_flags", [])
    assert 'export const REGISTER_PATH = "/oauth/register";' in _js("hosted_oauth.js")
    assert "clientRegistrationEndpoint: REGISTER_PATH," in _js("hosted_oauth.js")
    assert "clientRegistrationCallback" not in _js("hosted_oauth.js")
    assert "allowPrivateUseRedirectUris" not in _js("hosted_oauth.js")
    assert "clientIdMetadataDocumentFallback: false" in _js("hosted_oauth.js")
    assert limits[limited]["simple"]["period"] in (10, 60)
    namespaces = [int(limit["namespace_id"]) for limit in limits.values()]
    assert len(set(namespaces)) == len(namespaces)
    assert "env[OAUTH_LIMIT]" in _js("hosted.js")


def test_the_sign_in_sender_is_one_name_from_the_runbook_to_the_worker() -> None:
    assert "env.CYRIS_HOSTED_MAIL_FROM" in _js("hosted.js")
    assert "put_unless_kept CYRIS_HOSTED_MAIL_FROM " in (ROOT / "scripts/hosted.sh").read_text(
        encoding="utf-8"
    )


def test_the_backups_and_the_reading_copy_go_to_two_buckets_only_the_hosted_file_binds() -> None:
    """The daily backup's R2 copy (ADR-0041) and the daily copy of readings are the hosted
    Worker's; production writes none, and the two never share a bucket."""
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")
    backup, reading = _js("hosted_backup.js"), _js("hosted_reading_export.js")
    [backup_binding] = re.findall(r'^export const BACKUP_BINDING = "(\w+)";', backup, re.M)
    [reading_binding] = re.findall(r'^export const READING_BINDING = "(\w+)";', reading, re.M)

    assert "r2_buckets" not in default
    assert hosted["r2_buckets"] == [
        {"binding": backup_binding, "bucket_name": PLACEHOLDERS["backup"]},
        {"binding": reading_binding, "bucket_name": PLACEHOLDERS["reading"]},
    ]
    # One cron serves both: the copy adds none.
    assert hosted["triggers"]["crons"] == ["0 * * * *"]


def test_the_backup_runs_from_the_hourly_tick_and_never_a_second_cron() -> None:
    hosted = _toml("wrangler.hosted.toml")
    backup = _js("hosted_backup.js")
    [hour] = re.findall(r"^export const BACKUP_HOUR_UTC = (\d+);", backup, re.M)
    [check] = re.findall(r"^export const BACKUP_CHECK_HOURS = (\d+);", backup, re.M)

    assert hosted["triggers"]["crons"] == ["0 * * * *"]
    assert 0 <= int(hour) <= 23
    # The check falls on the backup's own UTC date, so it looks for that day's export.
    assert int(check) > 0 and int(hour) + int(check) <= 23
    assert "dailyBackup(env, { now: at })" in _js("hosted.js")


def test_the_backup_has_no_b2_copy_left_in_the_worker_or_the_runbook_script() -> None:
    """ADR-0045: the daily backup is R2 only, so no code, secret or alert names B2."""
    sources = {
        name: (ROOT / name).read_text(encoding="utf-8")
        for name in (
            "scripts/hosted.sh",
            "wrangler.hosted.toml",
            "workers/app/src/hosted_backup.js",
            "workers/app/src/hosted_alerts.json",
        )
    }

    for name, text in sources.items():
        assert not re.search(r"\bB2\b|backblaze|b2_", text, re.I), name
    assert not (ROOT / "workers/app/src/s3_sigv4.js").exists()


def test_the_hosted_file_runs_the_same_image_on_the_same_runtime() -> None:
    default, hosted = _toml("wrangler.toml"), _toml("wrangler.hosted.toml")
    [container] = hosted["containers"]

    assert (ROOT / container["image"]).resolve() == (
        ROOT / default["containers"][0]["image"]
    ).resolve()
    assert hosted["compatibility_date"] == default["compatibility_date"]


def test_a_pending_container_monitor_keeps_the_tenant_object_in_memory() -> None:
    # The run queue learns a run ended from monitor(); on a date before 2026-10-01 only this
    # flag stops the object being evicted while monitor() waits.
    hosted = _toml("wrangler.hosted.toml")

    assert hosted["compatibility_date"] < "2026-10-01"
    assert "durable_object_io_tasks_prevent_eviction" in hosted.get("compatibility_flags", [])
    assert "durable_object_io_tasks_do_not_prevent_eviction" not in hosted.get(
        "compatibility_flags", []
    )


def test_the_hosted_file_is_deployed_only_by_the_releases_approved_job() -> None:
    """A workflow reaches the hosted Worker only in the job the owner approves (ADR-0095)."""
    deploying = []
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            if any("wrangler.hosted" in step.get("run", "") for step in job.get("steps", [])):
                deploying.append((path.name, name, job.get("environment")))

    assert deploying == [("release-image.yml", "hosted", "production")]


def test_the_hosted_worker_exports_exactly_the_classes_it_binds() -> None:
    exported = set(re.findall(r"^export \{ ([\w, ]+) \} from", _js("hosted.js"), re.M))
    names = {name.strip() for group in exported for name in group.split(",")}

    assert names == _classes(_toml("wrangler.hosted.toml")) | {
        "TenantDbGateway",
        "OperatorAlertGateway",
        "SpendGateway",
        "ModelGateway",
        "ArticlePageGateway",
    }


def test_every_tenant_database_is_hinted_to_the_containers_only_region() -> None:
    [container] = _toml("wrangler.hosted.toml")["containers"]
    [hint] = re.findall(r'^export const LOCATION_HINT = "(\w+)";', _js("tenant_db.js"), re.M)

    assert container["constraints"]["regions"] == [hint.upper()]


def test_the_run_queue_starts_as_many_runs_at_once_as_the_container_has_instances() -> None:
    """Fewer would leave an instance idle; more would only wait for one (ADR-0032)."""
    [container] = _toml("wrangler.hosted.toml")["containers"]
    [slots] = re.findall(r"^export const RUN_SLOTS = (\d+);", _js("run_queue.js"), re.M)

    assert int(slots) == container["max_instances"]


def test_the_registry_stores_only_time_zones_the_container_reads() -> None:
    """The Worker's schedule check and the container's agree on every shared case (ADR-0032).

    `workers/app/test/run_queue.test.js` holds `checkSchedule` to the same file: a zone it stores
    is copied into the tenant's `general.timezone`, so one the container refuses would fail every
    run.
    """
    cases = json.loads((ROOT / "workers/app/test/time_zone_cases.json").read_text("utf-8"))["cases"]

    for case in cases:
        if case["stored"] is not None:
            assert validate_setting("general.timezone", case["stored"]) == case["stored"]
        elif case["zone"].lower() == case["zone"] and "/" in case["zone"]:
            # A lower-case name the container may read on a case-blind file system; the Worker
            # refuses it because a case-sensitive one would not.
            continue
        else:
            with pytest.raises(ValueError):
                validate_setting("general.timezone", case["zone"])


def test_the_gateway_host_and_the_tenant_pattern_are_one_on_both_sides() -> None:
    js = _js("tenant_db.js")
    [host] = re.findall(r'^export const DB_HOST = "([^"]+)";', js, re.M)
    [pattern] = re.findall(r"^export const TENANT = /\^(.+)\$/;", js, re.M)

    assert urlsplit(GATEWAY_ORIGIN).hostname == host
    assert pattern == TENANT_ID.pattern


def test_the_operator_alert_host_is_one_on_both_sides_and_not_the_databases() -> None:
    [host] = re.findall(r'^export const OPS_HOST = "([^"]+)";', _js("hosted_alerts.js"), re.M)

    assert urlsplit(OPERATOR_ORIGIN).hostname == host
    assert host != urlsplit(GATEWAY_ORIGIN).hostname


def test_the_model_host_is_one_on_both_sides_and_no_other_gateways() -> None:
    [host] = re.findall(r'^export const MODEL_HOST = "([^"]+)";', _js("hosted_model.js"), re.M)
    others = {urlsplit(o).hostname for o in (GATEWAY_ORIGIN, OPERATOR_ORIGIN, SPEND_ORIGIN)}

    assert urlsplit(MODEL_ORIGIN).hostname == host
    assert host not in others


def test_the_page_host_is_one_on_both_sides_and_no_other_gateways() -> None:
    js = _js("hosted_article_pages.js")
    [host] = re.findall(r'^export const PAGES_HOST = "([^"]+)";', js, re.M)
    others = {
        urlsplit(o).hostname for o in (GATEWAY_ORIGIN, OPERATOR_ORIGIN, SPEND_ORIGIN, MODEL_ORIGIN)
    }

    assert urlsplit(article_page.PAGES_ORIGIN).hostname == host
    assert host not in others
    assert urlsplit(article_page.pages_gateway("alpha")).path == "/t/alpha/page"
    assert r"^\/t\/([^/]+)\/page$" in js


def test_the_page_gateway_reads_a_page_as_the_run_would() -> None:
    """The Worker's cap and name are the run's, and its deadline ends before the run stops
    waiting on the page (ADR-0118)."""
    js = _js("hosted_article_pages.js")
    factors = _js_const(js, "MAX_PAGE_BYTES").split("*")
    deadline_ms = int(_js_const(js, "PAGE_DEADLINE_MS").replace("_", ""))

    assert math.prod(int(f) for f in factors) == article_page.MAX_PAGE_BYTES
    assert json.loads(_js_const(js, "PAGE_USER_AGENT")) == article_page.USER_AGENT
    assert deadline_ms < article_page.PAGE_TIMEOUT_SECONDS * 1000


def test_the_no_internet_variable_is_one_name_on_both_sides() -> None:
    js = _js("hosted_container.js")

    assert json.loads(_js_const(js, "NO_INTERNET_ENV")) == article_page.NO_INTERNET_ENV_VAR
    assert (
        json.loads(_js_const(_js("hosted_flags.js"), "RUN_NO_INTERNET_FLAG")) == "run-no-internet"
    )
    assert f"${{{article_page.NO_INTERNET_ENV_VAR}:-}}" in (
        ROOT / "docker/entrypoint.sh"
    ).read_text(encoding="utf-8")


def test_the_run_calls_the_model_gateway_on_the_routes_the_worker_answers() -> None:
    """The run's Anthropic base and Workers AI root, with the paths the SDK and the embedder add,
    are the two the gateway answers (hosted_model.js `ModelGateway.fetch`)."""
    js = _js("hosted_model.js")
    anthropic = urlsplit(model_gateway("alpha", ANTHROPIC_ROUTE) + "/v1/messages").path
    workers_ai = urlsplit(model_gateway("alpha", WORKERS_AI_ROUTE) + "/ai/run/@cf/baai/bge-m3").path
    [split] = re.findall(r"pathname\.match\(/(.+?)/\)", js)

    assert re.fullmatch(split.replace("\\/", "/"), anthropic).groups() == (
        "alpha",
        ANTHROPIC_ROUTE,
        "v1/messages",
    )
    assert re.fullmatch(split.replace("\\/", "/"), workers_ai).groups() == (
        "alpha",
        WORKERS_AI_ROUTE,
        "ai/run/@cf/baai/bge-m3",
    )
    assert f'provider === "{ANTHROPIC_ROUTE}" && rest === "v1/messages"' in js
    assert f'provider === "{WORKERS_AI_ROUTE}" ? /^ai\\/run\\/(.+)$/' in js


def test_a_gemini_policys_run_calls_the_route_the_worker_answers_for_it() -> None:
    """The run's Gemini base, with the path `GeminiClient` adds, is the route the gateway answers
    under a Gemini policy (hosted_model.js `ModelGateway.fetch`, ADR-0123)."""
    js = _js("hosted_model.js")
    gemini = urlsplit(
        model_gateway("alpha", GEMINI_ROUTE)
        + "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    ).path
    [split] = re.findall(r"pathname\.match\(/(.+?)/\)", js)

    assert re.fullmatch(split.replace("\\/", "/"), gemini).groups() == (
        "alpha",
        GEMINI_ROUTE,
        "v1beta/models/gemini-3.5-flash-lite:generateContent",
    )
    assert f'provider === "{GEMINI_ROUTE}"' in js


def test_the_operator_alert_gives_up_before_the_run_and_well_inside_the_lease() -> None:
    """The gateway answers a run only once its webhook post ends, and a stop report waits on the
    run object's alert, so the post's bound is under the run's own and far under the lease."""
    [alert_ms] = re.findall(
        r"^export const ALERT_TIMEOUT_MS = ([\d_]+);", _js("hosted_alerts.js"), re.M
    )
    [lease_minutes] = re.findall(
        r"^export const RUN_LEASE_MS = (\d+) \* 60_000;", _js("run_queue.js"), re.M
    )

    assert int(alert_ms) < OPERATOR_TIMEOUT_SECONDS * 1000
    assert int(alert_ms) * 100 <= int(lease_minutes) * 60_000


def _handed() -> str:
    """`hostedContainerEnv`, the one place a run container's environment is built."""
    [body] = re.findall(
        r"^export function hostedContainerEnv\(.*?^}", _js("hosted_container.js"), re.M | re.S
    )
    return body


def _assert_handed_only_its_own() -> None:
    """`hostedContainerEnv` copies nothing of the Worker's env in bulk and reads one value of it,
    the reader host, so no secret reaches a container under any name, its own or a helper's.

    A name check alone cannot see a secret spread in from a helper's result, which is how the
    environment was built before ADR-0055 (`...secrets`, from `handedSecrets(env)`).
    """
    body = _handed()
    assert "..." not in body
    assert "Object." not in body
    reads = re.findall(r"\benv\[([^\]]+)\]", body) + re.findall(r"\benv\.(\w+)", body)
    assert reads and set(reads) == {"READER_HOST"}


def test_the_operators_webhook_is_no_name_a_container_is_handed() -> None:
    [name] = re.findall(
        r'^export const OPERATOR_WEBHOOK = "([^"]+)";', _js("hosted_alerts.js"), re.M
    )

    _assert_handed_only_its_own()
    assert name not in _handed()


def test_the_waitlist_secrets_are_not_handed_to_a_container_and_are_set_by_hosted_sh() -> None:
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")

    _assert_handed_only_its_own()
    for name in ("CYRIS_WAITLIST_TURNSTILE_SECRET", "CYRIS_WAITLIST_ORIGINS"):
        assert name not in _handed()
        assert f"put_secret {name} " in hosted_sh


def test_the_full_notices_waitlist_link_is_the_landing_pages_own_form() -> None:
    """While sign-up is full, /login links the landing page's waitlist (ADR-0111).

    The host is the hosted file's var, the landing page's own canonical host, and the section the
    Worker links is the one the page gives its form; no container is handed the var.
    """
    page = (ROOT / "website/index.html").read_text(encoding="utf-8")
    login = (ROOT / "workers/app/src/hosted_login.js").read_text(encoding="utf-8")
    router = (ROOT / "workers/app/src/router.js").read_text(encoding="utf-8")
    [canonical] = re.findall(r'<link rel="canonical" href="([^"]+)">', page)
    name = json.loads(_js_const(router, "HOSTED_LANDING_HOST"))

    assert _toml("wrangler.hosted.toml")["vars"][name] == urlsplit(canonical).hostname
    assert 'id="waitlist"' in page
    assert "`https://${host}/#waitlist`" in login
    assert name not in _handed()


def _js_const(source: str, name: str) -> str:
    [value] = re.findall(rf"^export const {name} = (.+);$", source, re.M)
    return value


def test_a_reader_url_is_one_shape_on_both_sides() -> None:
    """The run links `/<YYYYMMDD>-<n>` and its raw page, and the Worker reads the stored page
    `/<date>-<period>.html` back from the same URL (ADR-0029)."""
    pages = _js("hosted_pages.js")
    route = _js_const(pages, "ISSUE_ROUTE").strip("/")
    periods = dict(re.findall(r'(\d+): "(\w+)"', _js_const(pages, "ISSUE_PERIODS")))

    assert {int(n): period for n, period in periods.items()} == {
        n: period for period, n in ISSUE_NUMBERS.items()
    }
    for period, number in ISSUE_NUMBERS.items():
        for url, raw in (
            (READER_SITE_LINKS.issue("2026-11-18", period), None),
            (READER_SITE_LINKS.raw("2026-11-18", period), "-raw"),
        ):
            match = re.fullmatch(route, url)
            assert match is not None, url
            assert match.groups() == ("2026", "11", "18", str(number), raw)


def test_the_archive_and_the_icon_are_the_paths_the_worker_serves_them_at() -> None:
    pages = _js("hosted_pages.js")

    assert json.loads(_js_const(pages, "ARCHIVE_PAGE")) == READER_SITE_LINKS.archive
    assert json.loads(_js_const(pages, "ASSET_PAGES")) == [READER_SITE_LINKS.favicon]


def test_a_tenants_settings_link_is_the_path_the_worker_serves_its_settings_page_at() -> None:
    page = json.loads(_js_const(_js("hosted_shared_settings.js"), "SHARED_PAGE"))

    assert page == SETTINGS_PAGE


def test_a_tenants_interest_link_is_the_path_the_worker_serves_its_map_at() -> None:
    """The archive links the map the run stores at `<INTEREST_PAGE>.html` (ADR-0048)."""
    page = json.loads(_js_const(_js("hosted_pages.js"), "INTEREST_PAGE"))

    assert page == INTEREST_PAGE


def test_the_interest_map_is_on_or_off_on_both_sides_at_once() -> None:
    """The run writes the map and links it, and the Worker serves it, under one decision."""
    [enabled] = re.findall(
        r"^export const INTEREST_MAP_ENABLED = (true|false);", _js("hosted_pages.js"), re.M
    )

    assert (enabled == "true") is INTEREST_MAP_ENABLED


def test_the_vote_buttons_and_the_vote_route_agree_on_path_token_and_header() -> None:
    """The page posts to the Worker's route, with the token the Worker put in its <meta>."""
    script = (ROOT / "src/cyris/adapters/output/templates/_promote_script.html.j2").read_text()
    [path] = re.findall(r'^export const VOTE_PATH = "([^"]+)";', _js("hosted_pages.js"), re.M)
    [meta] = re.findall(r'^export const VOTE_TOKEN_META = "([^"]+)";', _js("hosted_pages.js"), re.M)
    [header] = re.findall(r'^export const VOTE_HEADER = "([^"]+)";', _js("hosted_vote.js"), re.M)
    [ended] = re.findall(r'^export const SESSION_ENDED = "([^"]+)";', _js("hosted_vote.js"), re.M)
    [expired] = re.findall(r'^export const TOKEN_EXPIRED = "([^"]+)";', _js("hosted_vote.js"), re.M)

    probe = (ROOT / "src/cyris/adapters/output/templates/_probe_script.html.j2").read_text()

    assert f"fetch('{path}'" in script
    assert f"fetch('{path}'" in probe
    assert f'meta[name="{meta}"]' in probe
    assert f"'{header}'" in probe
    # The one field of the Worker's answer the probe reads beyond `authorized`: Sign out.
    assert "data.settings_link === true" in probe
    assert (
        "settings_link: true"
        in re.findall(r"^export const PROBE = (.+);", _js("hosted_vote.js"), re.M)[0]
    )
    assert f'meta[name="{meta}"]' in script
    assert f"'{header}'" in script
    assert f"body.code === '{ended}'" in script
    assert f"body.code === '{expired}'" in script
    source_review = (
        ROOT / "src/cyris/adapters/output/templates/_source_review_script.html.j2"
    ).read_text()
    assert f"body.code === '{expired}'" in source_review


def test_the_reading_script_and_the_reading_route_agree_on_path_and_metas() -> None:
    """The page beacons to the Worker's route, with the ids the Worker put in its <meta> tags."""
    script = (ROOT / "src/cyris/adapters/output/templates/_reading_script.html.j2").read_text()
    [path] = re.findall(r'^export const READ_PATH = "([^"]+)";', _js("hosted_pages.js"), re.M)
    [view] = re.findall(r'^export const VIEW_META = "([^"]+)";', _js("hosted_pages.js"), re.M)
    [token] = re.findall(
        r'^export const VOTE_TOKEN_META = "([^"]+)";', _js("hosted_pages.js"), re.M
    )

    assert f"sendBeacon('{path}'" in script
    assert f"meta('{view}')" in script
    assert f"meta('{token}')" in script
    # A Blob of application/json is preflighted, and a beacon does not wait for one.
    assert "new Blob" not in script
    assert "navigator.sendBeacon('/api/read', JSON.stringify(" in script
    assert "'visibilitychange'" in script
    assert "'pagehide'" in script


def test_the_layer_keys_are_one_set_in_the_digest_the_script_and_the_route() -> None:
    """The digest's `data-layer` keys, the Worker's LAYER_KEYS and the stored flags agree."""
    digest = (ROOT / "src/cyris/adapters/output/templates/digest.html.j2").read_text()
    layers = (ROOT / "src/cyris/adapters/output/templates/_layers_script.html.j2").read_text()
    reading = (ROOT / "src/cyris/adapters/output/templates/_reading_script.html.j2").read_text()
    [keys] = re.findall(r"^export const LAYER_KEYS = \[(.*)\];$", _js("hosted_read.js"), re.M)
    [flags] = re.findall(r"^export const LAYER_FLAGS = \[(.*)\];$", _js("tenant_reads.js"), re.M)

    template_keys = re.findall(r'<section class="section" data-layer="(\w+)"', digest)
    assert re.findall(r'"(\w+)"', keys) == template_keys == ["stories", "topics", "glance"]
    assert re.findall(r'"(\w+)"', flags) == ["reached", "finished"]
    # The two scripts speak by one event, and the report sends the flags the route takes.
    assert "new CustomEvent('cyris:layer'" in layers
    assert "addEventListener('cyris:layer'" in reading
    assert "[what]: true" in layers
    assert "const {layer, reached, finished} = e.detail;" in reading


def _host_name(const: str) -> str:
    [name] = re.findall(rf'^export const {const} = "(\w+)";', _js("hosted_hosts.js"), re.M)
    return name


@pytest.mark.parametrize(
    ("const", "key"),
    [("READER_HOST", "store.hosted_reader_host"), ("OPERATOR_HOST", "store.hosted_operator_host")],
)
def test_each_host_is_one_name_from_the_hosted_file_to_the_worker_and_cyris(
    const: str, key: str
) -> None:
    name = _host_name(const)

    assert name == HOSTED_B_GRADE_ENV_VARS[key]
    # The hosted file sets it on the Worker under that same name, and no secret does.
    assert name in _toml("wrangler.hosted.toml")["vars"]
    assert f"put_secret {name}" not in (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")


def test_the_inbound_domain_is_the_reader_hosts_apex_set_beside_the_hosts() -> None:
    """Readers' newsletter addresses are `<random>@readcyris.com`, on an apex catch-all routed to
    cyris-hosted (the owner, 2026-11-23; ADR-0062): the hosted file sets the domain the inbox writes
    them with, the Worker reads it, and no secret or run container carries it."""
    variables = _toml("wrangler.hosted.toml")["vars"]
    domain = variables["CYRIS_HOSTED_INBOUND_DOMAIN"]

    assert domain == "readcyris.com"
    assert HOSTED_HOST.fullmatch(domain)
    assert variables[_host_name("READER_HOST")].endswith(f".{domain}")
    # One name, graded B where a Worker-only name is (CLAUDE.md, architecture.md §5): router.js,
    # whose constant the hosted Worker reads it by.
    router = _js("router.js").splitlines()
    [at] = [i for i, line in enumerate(router) if '"CYRIS_HOSTED_INBOUND_DOMAIN"' in line]
    assert router[at].startswith("export const HOSTED_INBOUND_DOMAIN = ")
    assert any(line.startswith("// grade B:") for line in router[at - 4 : at])
    assert "domain: env[HOSTED_INBOUND_DOMAIN]" in _js("hosted.js")
    assert "grade B" not in _js("hosted.js")
    assert "CYRIS_HOSTED_INBOUND_DOMAIN" not in (ROOT / "scripts/hosted.sh").read_text("utf-8")
    assert "INBOUND_DOMAIN" not in _handed()


def test_the_ai_gateway_id_is_a_grade_b_var_no_secret_or_container_carries() -> None:
    """One name from the hosted file, where it may stay commented out, to the model gateway
    (ADR-0078): the operator's identifier, not a credential, and no run container is told it."""
    router = _js("router.js").splitlines()
    [at] = [i for i, line in enumerate(router) if '"CYRIS_HOSTED_AI_GATEWAY_ID"' in line]
    hosted = (ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8")

    assert router[at].startswith("export const HOSTED_AI_GATEWAY_ID = ")
    assert any(line.startswith("// grade B:") for line in router[at - 4 : at])
    assert re.search(r"^(# )?CYRIS_HOSTED_AI_GATEWAY_ID = ", hosted, re.M)
    assert "CYRIS_HOSTED_AI_GATEWAY_ID" not in (ROOT / "scripts/hosted.sh").read_text("utf-8")
    assert "AI_GATEWAY" not in _handed()


def test_the_worker_name_var_is_the_hosted_files_name_and_the_analytics_token_is_a_secret() -> None:
    """The dashboard's traffic query filters Cloudflare's analytics by the Worker's own script name
    (ADR-0082): a grade B var that must equal `name`, and a token only hosted.sh sets, which no
    run container is handed."""
    router = _js("router.js").splitlines()
    [at] = [i for i, line in enumerate(router) if '"CYRIS_HOSTED_WORKER_NAME"' in line]
    hosted = _toml("wrangler.hosted.toml")

    assert router[at].startswith("export const HOSTED_WORKER_NAME = ")
    assert any(line.startswith("// grade B:") for line in router[at - 5 : at])
    assert hosted["vars"]["CYRIS_HOSTED_WORKER_NAME"] == hosted["name"]
    assert "cyris-hosted" not in _js("cf_analytics.js")
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")
    assert "put_secret CLOUDFLARE_ANALYTICS_TOKEN " in hosted_sh
    assert "CYRIS_HOSTED_WORKER_NAME" not in hosted_sh
    assert "ANALYTICS" not in _handed()
    assert "WORKER_NAME" not in _handed()


def test_the_google_client_is_the_hosted_workers_own_secret() -> None:
    """The Google sign-in's client (ADR-0103) is set on the hosted Worker by hosted.sh alone: it is
    in no self-hosted list, deploy form or env template, and no run container is handed it."""
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")
    listed = _js_const(_js("hosted_login.js"), "GOOGLE_SECRETS")
    names = re.findall(r'"(CYRIS_HOSTED_GOOGLE_\w+)"', listed)

    assert names == ["CYRIS_HOSTED_GOOGLE_CLIENT_ID", "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET"]
    for name in names:
        assert f"put_secret {name} " in hosted_sh
        assert name not in _js("index.js")
        assert name not in (ROOT / ".env.example").read_text(encoding="utf-8")
        assert name not in (ROOT / "package.json").read_text(encoding="utf-8")
    assert "GOOGLE" not in _handed()


def test_the_claude_client_is_the_hosted_workers_own_secret() -> None:
    """The Claude sign-in's client (ADR-0105) is set on the hosted Worker by hosted.sh alone, as the
    Google one is: in no self-hosted list, deploy form or env template, and no run container is
    handed it."""
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")
    listed = _js_const(_js("hosted_login.js"), "CLAUDE_SECRETS")
    names = re.findall(r'"(CYRIS_HOSTED_CLAUDE_\w+)"', listed)

    assert names == ["CYRIS_HOSTED_CLAUDE_CLIENT_ID", "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET"]
    for name in names:
        assert f"put_secret {name} " in hosted_sh
        assert name in re.search(r"STATE_KEYS=\((.*?)\n\)", hosted_sh, re.S)[1]
        assert name not in _js("index.js")
        assert name not in (ROOT / ".env.example").read_text(encoding="utf-8")
        assert name not in (ROOT / "package.json").read_text(encoding="utf-8")
    assert "CLAUDE" not in _handed()


def test_the_login_turnstile_settings_are_the_hosted_workers_own() -> None:
    """The email sign-in form's bot check is set on the hosted Worker by hosted.sh alone, as the
    Google client is: in no self-hosted list, deploy form or env template, and no run container is
    handed it."""
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")
    listed = _js_const(_js("hosted_login.js"), "LOGIN_TURNSTILE_SECRETS")
    names = re.findall(r'"(CYRIS_LOGIN_TURNSTILE_\w+)"', listed)

    assert names == ["CYRIS_LOGIN_TURNSTILE_SITEKEY", "CYRIS_LOGIN_TURNSTILE_SECRET"]
    for name in names:
        assert f"put_secret {name} " in hosted_sh
        assert name in re.search(r"STATE_KEYS=\((.*?)\n\)", hosted_sh, re.S)[1]
        assert name not in _js("index.js")
        assert name not in (ROOT / ".env.example").read_text(encoding="utf-8")
        assert name not in (ROOT / "package.json").read_text(encoding="utf-8")
    assert "TURNSTILE" not in _handed()


def test_the_claude_public_var_and_the_claude_flag_are_both_gone() -> None:
    """ADR-0109 retired `CYRIS_HOSTED_CLAUDE_PUBLIC` (ADR-0105) for the flag `claude-login`, and
    the flag is deleted once on for everyone: no constant, template line or script names the var,
    and no Worker module reads the flag."""
    for rel in (
        "workers/app/src/router.js",
        "workers/app/src/hosted_login.js",
        "wrangler.hosted.toml",
        "scripts/hosted.sh",
        "scripts/render-hosted-config.sh",
        ".github/workflows/release-image.yml",
    ):
        assert "CLAUDE_PUBLIC" not in (ROOT / rel).read_text(encoding="utf-8"), rel
    for path in sorted((ROOT / "workers/app/src").glob("*.js")):
        text = path.read_text(encoding="utf-8")
        assert "claude-login" not in text and "CLAUDE_LOGIN_FLAG" not in text, path.name


def test_the_flagship_binding_is_read_by_one_module_and_its_app_id_is_an_owner_value() -> None:
    """ADR-0109: `env.FLAGS` is touched in hosted_flags.js alone; the app id is an owner value
    (ADR-0087) from a production secret, rendered into the binding by the release's hosted job
    (ADR-0119) and passed to no container, set as no Worker secret, and not required by the
    release's preflight."""
    for path in sorted((ROOT / "workers/app/src").glob("*.js")):
        source = path.read_text(encoding="utf-8")
        names_it = re.search(r"\bFLAGS\b", source) is not None
        assert names_it is (path.name == "hosted_flags.js"), path
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")
    workflow = (ROOT / ".github/workflows/release-image.yml").read_text(encoding="utf-8")

    assert "FLAGSHIP" not in hosted_sh
    assert "FLAGSHIP" not in _handed()
    assert "FLAGSHIP" not in _js("index.js")
    assert "CYRIS_HOSTED_FLAGSHIP_APP_ID" not in (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "FLAGSHIP_APP_ID: ${{ secrets.CYRIS_HOSTED_FLAGSHIP_APP_ID }}" in workflow
    # Only the hosted file binds it, and the default Worker bundles no flag module.
    assert "flagship" not in _toml("wrangler.toml")
    assert "hosted_flags" not in _js("index.js")


def test_the_issue_mail_pilot_is_a_grade_b_var_no_secret_or_container_carries() -> None:
    """One name from the hosted file, where it stays commented out until the operator tries the
    issue mail, to the Worker that mails it (ADR-0081): a stand-in no run container is told."""
    router = _js("router.js").splitlines()
    [at] = [i for i, line in enumerate(router) if '"CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT"' in line]
    hosted = (ROOT / "wrangler.hosted.toml").read_text(encoding="utf-8")

    assert router[at].startswith("export const HOSTED_ISSUE_MAIL_PILOT_TENANT = ")
    assert any(line.startswith("// grade B:") for line in router[at - 4 : at])
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text("utf-8")
    assert re.search(r"^# CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT = ", hosted, re.M)
    assert "env[HOSTED_ISSUE_MAIL_PILOT_TENANT]" in _js("hosted_issue_mail.js")
    # hosted.sh passes it to the deploy with --var (ADR-0087), never as a secret.
    assert not re.search(r"put_(secret|unless_kept) CYRIS_HOSTED_ISSUE_MAIL", hosted_sh)
    assert "ISSUE_MAIL" not in _handed()


def test_the_issue_mail_sends_only_from_its_grade_b_sender_through_a_binding_of_its_own() -> None:
    """The issue mail's sender is on the apex, beside the operator's support, privacy and security
    addresses (ADR-0081): its own binding allows that one address, which is the sender var, and the
    sign-in mail's binding and sender are not what it sends with."""
    router = _js("router.js").splitlines()
    hosted = _toml("wrangler.hosted.toml")
    [binding] = [b for b in hosted["send_email"] if b["name"] == "ISSUE_MAIL"]

    for name in ("CYRIS_HOSTED_ISSUE_MAIL_FROM", "CYRIS_HOSTED_ISSUE_MAIL_FROM_NAME"):
        [at] = [i for i, line in enumerate(router) if f'"{name}"' in line]
        assert any(line.startswith("// grade B:") for line in router[at - 5 : at])
    assert binding["allowed_sender_addresses"] == [hosted["vars"]["CYRIS_HOSTED_ISSUE_MAIL_FROM"]]
    issue_mail = _js("hosted_issue_mail.js")
    assert "env.ISSUE_MAIL.send(" in issue_mail
    assert "env.MAIL" not in issue_mail
    assert "CYRIS_HOSTED_MAIL_FROM" not in issue_mail


def test_a_container_holds_nothing_that_mails_and_its_issue_mail_names_no_address() -> None:
    """The hosted Worker mails a tenant's issue (ADR-0081). The container is handed neither the
    binding nor the sender, and the row it writes has no column a recipient, a sender or a header
    could come from; the Worker reads only the three parts of the mail from it."""
    import sqlite3

    _assert_handed_only_its_own()
    for name in ("MAIL", "CYRIS_HOSTED_MAIL_FROM", "CLOUDFLARE_API_TOKEN"):
        assert not re.search(rf"\b{name}\b", _handed())
    db = sqlite3.connect(":memory:")
    db.executescript(
        (ROOT / "src/cyris/adapters/store/hosted_schema.sql").read_text(encoding="utf-8")
    )
    columns = [row[1] for row in db.execute("PRAGMA table_info(digest_mails)")]
    assert columns == ["date", "period", "subject", "text", "html"]
    assert json.loads(_js_const(_js("hosted_issue_mail.js"), "ISSUE_MAIL_SQL")) == (
        "SELECT subject, text, html FROM digest_mails WHERE date = ? AND period = ?"
    )


def test_the_two_hosts_are_two_hostnames_and_the_container_is_handed_only_the_readers() -> None:
    reader, operator = (
        _toml("wrangler.hosted.toml")["vars"][_host_name(c)]
        for c in ("READER_HOST", "OPERATOR_HOST")
    )

    # Hosts as cyris takes them: no scheme and no path.
    assert HOSTED_HOST.fullmatch(reader)
    assert HOSTED_HOST.fullmatch(operator)
    assert reader.lower() != operator.lower()
    assert "[READER_HOST]: env[READER_HOST]" in _handed()
    assert "OPERATOR_HOST" not in _handed()


def test_the_member_addresses_are_one_name_from_the_worker_to_the_container() -> None:
    name = HOSTED_B_GRADE_ENV_VARS["store.member_addresses"]

    assert f"    {name}: members.join(" in _js("hosted_container.js")


def _model_secrets() -> set[str]:
    """Every secret the model gateway sends a call with (hosted_model.js)."""
    blocks = re.findall(r"^const \w+_SECRETS = \[(.*?)\];", _js("hosted_model.js"), re.M | re.S)
    return {name for block in blocks for name in re.findall(r'"([A-Z][A-Z0-9_]+)"', block)}


def test_a_hosted_container_is_handed_no_secret_of_any_worker() -> None:
    """No name the default Worker forwards as a secret is in a run container's environment: the
    model gateway adds the model's keys on the Worker's side (ADR-0055)."""
    [secrets] = re.findall(r"const SECRETS = \{(.*?)\};", _js("index.js"), re.S)
    known = set(re.findall(r"^\s+([A-Z][A-Z0-9_]+): env\.", secrets, re.M))

    assert _model_secrets() and _model_secrets() <= known
    _assert_handed_only_its_own()
    assert {name for name in known if re.search(rf"\b{name}\b", _handed())} == set()


def test_every_secret_the_model_gateway_sends_with_is_one_hosted_sh_sets() -> None:
    hosted_sh = (ROOT / "scripts/hosted.sh").read_text(encoding="utf-8")

    for name in _model_secrets():
        assert re.search(rf"^\s+put_(?:unless_kept|secret) {name} ", hosted_sh, re.M), name


def _seed() -> dict:
    return json.loads((SRC / "hosted_seed.json").read_text(encoding="utf-8"))


def _seeded_settings(hour: int) -> dict:
    """What the seed writes: the starting values with the seed's own laid over them, then the one
    digest hour it gives the tenant (hosted_seed.js `seedSchedule`), here `hour`."""
    starting = json.loads((ROOT / "src/cyris/settings_starting_values.json").read_text("utf-8"))
    return {**starting, **_seed()["settings"], "general.digest_schedule": [f"{hour:02d}:00"]}


def _tenant_vars(variables: dict, tenants: list[str]) -> list[str]:
    """The vars that name or list tenants: a name for a tenant list, or a value naming a tenant.

    A value names one when it, an item of it, or a comma-separated part of it is a tenant id.
    Any other var, which a later hosted card may add, is not this test's business.
    """
    flagged = []
    for name, value in variables.items():
        items = value if isinstance(value, list) else [value]
        parts = {
            part.strip() for item in items if isinstance(item, str) for part in item.split(",")
        }
        if re.search(r"TENANTS|TENANT_IDS|TENANT_LIST", name) or parts & set(tenants):
            flagged.append(name)
    return flagged


def test_the_tenant_var_check_flags_a_tenant_list_and_nothing_else() -> None:
    tenants = ["alpha", "bravo"]

    assert _tenant_vars({"CYRIS_HOSTED_TENANTS": ["alpha", "bravo"]}, tenants) == [
        "CYRIS_HOSTED_TENANTS"
    ]
    assert _tenant_vars({"CYRIS_HOSTED_TENANT_IDS": []}, tenants) == ["CYRIS_HOSTED_TENANT_IDS"]
    assert _tenant_vars({"ROSTER": "alpha, bravo", "ONLY": ["bravo"]}, tenants) == [
        "ROSTER",
        "ONLY",
    ]
    assert _tenant_vars({"CYRIS_HOSTED_DIGEST_ORIGIN": "https://alpha.example"}, tenants) == []
    assert _tenant_vars({"CYRIS_HOSTED_TENANT_LIMIT": "20", "FLAG": True}, tenants) == []


def test_the_hosted_file_lists_no_tenant() -> None:
    """The registry is the tenant list (ADR-0030): a tenant is a row, never a line of config.

    A hosted var of any other kind may come with a later card; only one naming or listing
    tenants is refused.
    """
    hosted = _toml("wrangler.hosted.toml")

    assert _tenant_vars(hosted.get("vars", {}), list(_seed()["sources"])) == []
    assert [m for m in _imports("hosted.js") if "hostedTenants" in _js(m)] == []


def test_the_seed_names_the_two_tenants_the_runbook_registers() -> None:
    """scripts/hosted.sh registers, seeds, runs and checks the tenants the seed names."""
    tenants = list(_seed()["sources"])

    assert tenants == ["alpha", "bravo"]
    assert all(TENANT_ID.fullmatch(t) for t in tenants)


@pytest.mark.parametrize("hour", range(24))
def test_the_seeded_settings_are_every_required_key_each_valid(hour: int) -> None:
    """Whatever hour the seed spreads a tenant to, a hosted run loads what it wrote (ADR-0042)."""
    settings = _seeded_settings(hour)

    assert set(REQUIRED_KEYS) - set(settings) == set()
    for key, value in settings.items():
        validate_setting(key, value, hosted=True)
    assert settings["llm_provider.provider"] == "anthropic"
    assert settings["llm_provider.model"] == "claude-haiku-5-5"


def test_the_seed_file_names_no_digest_hour_every_tenant_would_share() -> None:
    """The seed spreads each tenant to an hour of its own, so its file names none."""
    assert "general.digest_schedule" not in _seed()["settings"]
    assert _seed()["settings"]["general.timezone"] == "UTC"


def test_the_seeded_sources_are_catalog_feeds_no_two_tenants_share() -> None:
    catalog = {
        f["name"]: f
        for f in json.loads((ROOT / "src/cyris/onboarding_feeds.json").read_text("utf-8"))["feeds"]
    }
    sources = _seed()["sources"]

    for tenant, names in sources.items():
        assert 0 < len(names) == len(set(names)), tenant
        for name in names:
            feed = {k: v for k, v in catalog[name].items() if k not in {"name", "url", "topics"}}
            row = {
                "name": name,
                "url": catalog[name]["url"],
                "type": "rss",
                "config": json.dumps(feed),
            }
            assert source_from_row(row).fetchable, name
    first, second = sources.values()
    assert set(first) & set(second) == set()


# The privacy policy (workers/app/src/hosted_legal.js) states two retention periods set outside the
# Worker's code, from hosted_legal.json: each must be the one in force.
LEGAL = json.loads((SRC / "hosted_legal.json").read_text("utf-8"))


def _lifecycle_dry_run(tmp_path: Path, legal: dict) -> str:
    """What scripts/r2_backup_lifecycle.sh would send, run in a copy of the tree holding `legal`."""
    script = tmp_path / "scripts/r2_backup_lifecycle.sh"
    script.parent.mkdir()
    shutil.copy(ROOT / "scripts/r2_backup_lifecycle.sh", script)
    (tmp_path / "workers/app/src").mkdir(parents=True)
    (tmp_path / "workers/app/src/hosted_legal.json").write_text(json.dumps(legal), "utf-8")
    done = subprocess.run(
        ["bash", str(script), "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": os.environ["PATH"], "CYRIS_HOSTED_BACKUP_BUCKET": "trial-backup-bucket"},
    )
    return done.stdout


FAKE_BUN = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_BUN_LOG"
case " $* " in
  *" lifecycle remove "*)
    [ -n "${FAKE_REMOVE_ERR:-}" ] && { echo "$FAKE_REMOVE_ERR" >&2; exit 1; }
    ;;
  *" lifecycle add "*)
    [ -n "${FAKE_ADD_ERR:-}" ] && { echo "$FAKE_ADD_ERR" >&2; exit 1; }
    ;;
esac
exit 0
"""


def _lifecycle_run(
    tmp_path: Path, *args: str, **fake: str
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the lifecycle script against a fake `bun` first on PATH; return it and the calls."""
    script = tmp_path / "scripts/r2_backup_lifecycle.sh"
    script.parent.mkdir()
    shutil.copy(ROOT / "scripts/r2_backup_lifecycle.sh", script)
    (tmp_path / "workers/app/src").mkdir(parents=True)
    (tmp_path / "workers/app/src/hosted_legal.json").write_text(json.dumps(LEGAL), "utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bun = bin_dir / "bun"
    bun.write_text(FAKE_BUN, "utf-8")
    bun.chmod(0o755)
    log = tmp_path / "bun.log"
    done = subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CYRIS_HOSTED_BACKUP_BUCKET": "trial-backup-bucket",
            "CLOUDFLARE_ACCOUNT_ID": "trial-account",
            "FAKE_BUN_LOG": str(log),
            **fake,
        },
    )
    return done, log.read_text("utf-8").splitlines() if log.exists() else []


def test_lifecycle_existing_rule_is_removed_then_added_with_force(tmp_path: Path) -> None:
    done, calls = _lifecycle_run(tmp_path)

    assert done.returncode == 0, done.stderr
    assert len(calls) == 2
    assert "lifecycle remove trial-backup-bucket --name expire-exports" in calls[0]
    assert "lifecycle add trial-backup-bucket expire-exports" in calls[1]
    assert "--force" in calls[1].split()
    assert f"--expire-days {LEGAL['backup_days']}" in calls[1]


def test_lifecycle_missing_rule_still_adds(tmp_path: Path) -> None:
    err = (
        "Lifecycle rule with ID 'expire-exports' not found in configuration"
        " for 'trial-backup-bucket'"
    )
    done, calls = _lifecycle_run(tmp_path, FAKE_REMOVE_ERR=err)

    assert done.returncode == 0, done.stderr
    assert [c.split()[5] for c in calls] == ["remove", "add"]


def test_lifecycle_other_remove_failure_aborts_without_add(tmp_path: Path) -> None:
    done, calls = _lifecycle_run(tmp_path, FAKE_REMOVE_ERR="Authentication error [code: 10000]")

    assert done.returncode != 0
    assert [c.split()[5] for c in calls] == ["remove"]


def test_lifecycle_dry_run_prints_both_commands_and_runs_neither(tmp_path: Path) -> None:
    done, calls = _lifecycle_run(tmp_path, "--dry-run")

    assert done.returncode == 0, done.stderr
    lines = done.stdout.strip().splitlines()
    assert len(lines) == 2
    assert "lifecycle remove trial-backup-bucket --name expire-exports" in lines[0]
    assert "lifecycle add trial-backup-bucket expire-exports" in lines[1]
    assert "--force" in lines[1].split()
    assert calls == []


def test_lifecycle_add_failing_after_remove_says_no_rule_exists(tmp_path: Path) -> None:
    done, calls = _lifecycle_run(tmp_path, FAKE_ADD_ERR="boom")

    assert done.returncode != 0
    assert [c.split()[5] for c in calls] == ["remove", "add"]
    assert "rerun" in done.stderr.lower()
    assert "not expire" in done.stderr


def test_the_lifecycle_script_is_valid_bash() -> None:
    subprocess.run(["bash", "-n", str(ROOT / "scripts/r2_backup_lifecycle.sh")], check=True)


def test_the_privacy_policys_backup_retention_is_the_lifecycle_scripts_rule(tmp_path: Path) -> None:
    sent = _lifecycle_dry_run(tmp_path, LEGAL)

    assert re.findall(r"--expire-days (\d+)", sent) == [str(LEGAL["backup_days"])]


def test_the_lifecycle_script_follows_backup_days(tmp_path: Path) -> None:
    other = LEGAL["backup_days"] + 17
    sent = _lifecycle_dry_run(tmp_path, {**LEGAL, "backup_days": other})

    assert re.findall(r"--expire-days (\d+)", sent) == [str(other)]


def test_the_lifecycle_script_has_no_period_of_its_own() -> None:
    script = (ROOT / "scripts/r2_backup_lifecycle.sh").read_text("utf-8")

    assert not re.search(r"--expire-days\s+\d", script)


def test_the_privacy_policys_newsletter_hold_is_the_runs() -> None:
    assert LEGAL["newsletter_hold_days"] == UNMATCHED_HOLD_DAYS


# The hosted Worker's retention numbers that no page states are hosted_legal.json's too (ADR-0066):
# the module that applies each reads it there, so an edit of the file and a redeploy change it.
# Each module's vitest suite changes the value it reads and sees the change take effect.
RETENTION_READERS = {
    "exported_issue_days": "hosted_pages.js",
    "content_kept_days": "tenant_buffer.js",
    "content_clear_batch": "tenant_buffer.js",
}


@pytest.mark.parametrize(("key", "module"), RETENTION_READERS.items())
def test_each_retention_number_is_read_from_hosted_legal_json(key: str, module: str) -> None:
    source = (SRC / module).read_text("utf-8")

    assert type(LEGAL[key]) is int and LEGAL[key] > 0
    assert 'import LEGAL from "./hosted_legal.json";' in source
    assert f"LEGAL.{key}" in source


def test_no_worker_module_keeps_a_retention_number_as_a_constant_of_its_own() -> None:
    names = ("EXPORTED_ISSUE_DAYS", "CONTENT_KEPT_DAYS", "CONTENT_CLEAR_BATCH")
    for path in sorted(SRC.glob("*.js")):
        held = [name for name in names if name in path.read_text("utf-8")]
        assert held == [], path.name
