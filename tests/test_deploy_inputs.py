"""The three lists a deploy reads must agree, or a fork deploys half-configured.

A Deploy to Cloudflare button asks for what `.env.example` names and renders the
guidance in `package.json`'s `cloudflare.bindings` beside each field; the Worker
forwards what `workers/app/src/index.js` names into the container. A name in one
and not the others is a secret nobody is asked for, or a field that goes nowhere.
Both fail at the stranger's first run, not here — hence this test.
"""

import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

from cyris.config import B_GRADE_ENV_VARS
from cyris.diagnostics.config_show import IDENTITY, SECRETS

pytestmark = [pytest.mark.unit, pytest.mark.guard]

ROOT = Path(__file__).resolve().parents[1]

# Set by docker/entrypoint.sh for the `run` and `ui` roles, so the deploy form
# deliberately does not ask for them.
_ENTRYPOINT_DEFAULTED = {
    "CYRIS_STORE_BACKEND",
    "CYRIS_HTML_OUTPUT_ENABLED",
    "CYRIS_PROMOTE_PUBLISH_ENABLED",
}


def _env_example() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^([A-Z][A-Z0-9_]+)=", text, re.M))


def _bindings() -> dict[str, str]:
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    return {k: v["description"] for k, v in pkg["cloudflare"]["bindings"].items()}


_WORKER_ONLY = (
    "CYRIS_ACCESS_TEAM_DOMAIN",
    "CYRIS_ACCESS_AUD",
    "DIGEST_ORIGIN",
    "CYRIS_PRIVATE_ARCHIVE",
    "CYRIS_PROMOTE_VOTE_TOKEN",
)


# Read by the scripts, never by the Worker or a deploy form: a service token that
# `cyris doctor --deployment` sends to the Access-guarded Worker.
_SCRIPT_ONLY = (
    "CYRIS_ACCESS_CLIENT_ID",
    "CYRIS_ACCESS_CLIENT_SECRET",
)


def _worker_env() -> set[str]:
    js = (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8")
    router = (ROOT / "workers/app/src/router.js").read_text(encoding="utf-8")
    forwarded = set(re.findall(r"^\s+([A-Z][A-Z0-9_]+): env\.", js, re.M))
    worker_only = {name for name in _WORKER_ONLY if name in js + router}
    return forwarded | worker_only


def test_env_example_and_deploy_form_name_the_same_variables() -> None:
    assert _env_example() == set(_bindings())


def test_config_show_lists_every_name_the_container_can_read() -> None:
    """`cyris config show` cannot read `.env.example`, which the image does not ship.

    A Worker-only name never reaches the container, so it is left out.
    """
    assert _env_example() - set(_WORKER_ONLY) - set(SECRETS) - set(IDENTITY.values()) == set()
    assert set(SECRETS) <= _env_example()


# Turns the local server's Host and Origin check off. The Worker's code sets it, so
# merging deploys it and a Preview or a trial gets it, with nothing to provision.
_WORKER_SET = "CYRIS_BEHIND_APP_WORKER"


def test_only_the_app_workers_code_sets_the_setting_that_turns_the_check_off() -> None:
    """A compose install runs the same `ui` role and must keep the check by having no way in.

    A deploy-form field, a `[vars]` line or a default in the image would hand it to a
    deployment that is not behind the Worker; a `[vars]` line would also miss a
    Preview, which inherits none (`docs/architecture.md`, *Where a Preview's settings
    live*), and refuse every request to it.
    """
    js = (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8")
    assert re.search(rf'^\s+{_WORKER_SET}: "true",?$', js, re.M)
    elsewhere = [
        ".env.example",
        "cyris.toml.example",
        "settings.example.toml",
        "package.json",
        "wrangler.toml",
        "docker-compose.yml",
        "Dockerfile",
        "docker/entrypoint.sh",
        "docker/crontab",
        ".github/workflows/deploy.yml",
        ".github/workflows/release-image.yml",
        "scripts/provision_trial.py",
        "scripts/deploy_trial.py",
    ]
    assert [p for p in elsewhere if _WORKER_SET in (ROOT / p).read_text(encoding="utf-8")] == []
    assert _WORKER_SET not in IDENTITY.values()


def test_a_compose_install_publishes_its_ui_on_this_machine_only() -> None:
    """The role listens on every address in the container, and nothing signs a reader in."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    ui = compose["services"]["ui"]
    # The address is fixed; only the host port may come from the environment.
    assert ui["ports"] == ["127.0.0.1:${CYRIS_UI_PORT:-8766}:8766"]
    assert "CYRIS_ROLE=ui" in ui["environment"]
    # The role's own default is d1, which a local install does not have.
    assert "CYRIS_STORE_BACKEND=${CYRIS_STORE_BACKEND:-sqlite}" in ui["environment"]


# A name on a line of Worker JavaScript: read from `env`, quoted, or an object key.
_JS_NAME = re.compile(r'\benv\.([A-Z][A-Z0-9_]*)\b|"([A-Z][A-Z0-9_]+)"|^\s+([A-Z][A-Z0-9_]+):')


def _note_above(lines: list[str], i: int, grades: str) -> range | None:
    """The comment block directly above line `i`, if it holds a `// grade <X>:` note."""
    top = i
    while top > 0 and lines[top - 1].lstrip().startswith("//"):
        top -= 1
    notes = tuple(f"// grade {grade}:" for grade in grades)
    if any(lines[j].lstrip().startswith(notes) for j in range(top, i)):
        return range(top, i)
    return None


def _noted(js: str, grades: str = "ABC") -> set[str]:
    """The names in `js` whose line follows a comment block that holds a grade note."""
    lines = js.splitlines()
    return {
        name
        for i, line in enumerate(lines)
        if _note_above(lines, i, grades)
        for match in _JS_NAME.finditer(line)
        for name in match.groups()
        if name
    }


def test_the_setting_that_turns_the_check_off_is_graded_a() -> None:
    js = (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8")
    assert _WORKER_SET in _noted(js, "A")


def _wrangler_vars() -> dict[str, str]:
    return tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8")).get("vars", {})


def test_every_variable_the_worker_reads_is_asked_for() -> None:
    assert _worker_env() - set(_bindings()) == _ENTRYPOINT_DEFAULTED | set(_wrangler_vars())


def test_worker_only_names_stay_in_the_worker() -> None:
    """A name the container is handed is not Worker-only; the two lists must not overlap."""
    js = (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8")
    forwarded = set(re.findall(r"^\s+([A-Z][A-Z0-9_]+): env\.", js, re.M))
    assert forwarded & set(_WORKER_ONLY) == set()


def test_the_worker_name_the_container_asks_about_is_the_deployed_name() -> None:
    """A different name lists another Worker's domains, or none, and the link goes wrong."""
    config = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    assert _wrangler_vars()["CYRIS_APP_WORKER_NAME"] == config["name"]


def test_the_deploy_form_asks_for_nothing_the_worker_ignores() -> None:
    assert set(_bindings()) - _worker_env() == set()


def test_every_worker_directory_deploys_on_its_own() -> None:
    """Each Worker ships the files a Deploy to Cloudflare button needs.

    The button treats the directory it points at as the whole
    repository, so a subdirectory Worker needs its own wrangler.toml and
    package.json. Without `cloudflare.bindings` the deploy page renders the
    fields bare, and an untokened Worker answers 401 to every pull it exists to
    serve — a fork that looks deployed and returns nothing.
    """
    for worker in sorted(p.parent for p in ROOT.glob("workers/*/wrangler.toml")):
        name = worker.name
        readme = worker / "README.md"
        assert readme.is_file(), f"workers/{name} has no README"

        pkg_path = worker / "package.json"
        assert pkg_path.is_file(), f"workers/{name} has no package.json"
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        assert pkg.get("cloudflare", {}).get("bindings"), f"workers/{name} declares no bindings"


def test_container_placement_excludes_asia_pacific() -> None:
    """Gemini and OpenAI refuse requests from Hong Kong, which `APAC` placement includes.

    On 2026-09-08 every Gemini call from the Container started failing with
    `FAILED_PRECONDITION: User location is not supported`, while the same key
    answered from the Worker; unconstrained placement is nearest-to-request.
    """
    config = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    regions = config["containers"][0]["constraints"]["regions"]
    assert regions
    assert set(regions) <= {"ENAM", "WNAM", "EEUR", "WEUR"}


def _container_image_name() -> str:
    """The registry repository `wrangler deploy` builds into, from the tracked config."""
    containers = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))["containers"]
    [container] = containers
    return container["name"]


def _workflow_image_name(rel: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")
    [name] = re.findall(r"^\s+IMAGE_NAME:\s*(\S+)", text, re.M)
    return name


def test_the_container_image_name_is_stated_rather_than_derived() -> None:
    """Left unset, wrangler derives it from the Worker name plus the class name.

    A derived name is one nothing in this repo can be held to, and the release
    workflow carries an IMAGE_NAME of its own — so the two drift with no diff to
    notice.
    """
    assert _container_image_name()


def test_every_deploy_path_pushes_to_one_registry_repository() -> None:
    """A local `wrangler deploy` and a CI deploy must land in the same repository.

    On 2026-09-21 they did not: the tracked config left the name to wrangler
    (`cyris-app-cyriscontainer`) while both workflows said `cyris-app`, so each
    path pointed the live container application at an image the other had never
    written. A CI deploy after a local one silently served the older code — the
    shape that ships a reverted security fix with a green deploy log.
    """
    names = {
        "wrangler.toml": _container_image_name(),
        "release-image.yml": _workflow_image_name(".github/workflows/release-image.yml"),
        "deploy.yml": _workflow_image_name(".github/workflows/deploy.yml"),
    }

    assert len(set(names.values())) == 1, names


def _worker_js() -> str:
    """The app Worker's index.js and router.js, the two files that read its environment."""
    return "\n".join(
        (ROOT / f"workers/app/src/{name}").read_text(encoding="utf-8")
        for name in ("index.js", "router.js")
    )


def _worker_reads(js: str) -> set[str]:
    """Every environment name `js` reads, the Worker's Durable Object binding left out."""
    config = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    bindings = {b["name"] for b in config["durable_objects"]["bindings"]}
    return set(re.findall(r"\benv\.([A-Z][A-Z0-9_]*)\b", js)) - bindings


def _without_note(js: str, name: str) -> str:
    """`js` with the grade note above `name`'s noted line taken out."""
    lines = js.splitlines()
    for i, line in enumerate(lines):
        block = _note_above(lines, i, "ABC")
        if block and name in {n for m in _JS_NAME.finditer(line) for n in m.groups() if n}:
            return "\n".join(lines[: block.start] + lines[block.stop :])
    raise AssertionError(f"{name} carries no grade note")


def _worker_secrets() -> set[str]:
    """The keys of `SECRETS` in workers/app/src/index.js: the grade-C names it forwards."""
    js = (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8")
    block = re.search(r"^const SECRETS = \{(.*?)^\};", js, re.M | re.S)
    assert block, "SECRETS is gone from workers/app/src/index.js"
    return set(re.findall(r"^\s+([A-Z][A-Z0-9_]+):", block[1], re.M))


def ungraded_names(js: str, secrets: set[str], b_grade: set[str]) -> list[str]:
    """Names the Worker source `js` reads that no grade in code holds.

    Grade C is `SECRETS` in index.js, grade B `B_GRADE_ENV_VARS`, and any grade a
    `// grade <X>:` note beside the name in index.js or router.js, which is where a
    Worker-only name says its grade.
    """
    return sorted(_worker_reads(js) - secrets - b_grade - _noted(js))


def test_every_name_the_worker_reads_is_graded() -> None:
    assert ungraded_names(_worker_js(), _worker_secrets(), set(B_GRADE_ENV_VARS.values())) == []


@pytest.mark.parametrize("name", sorted(_worker_secrets()))
def test_the_grading_guard_names_a_secret_dropped_from_the_list(name: str) -> None:
    secrets = _worker_secrets() - {name}
    assert ungraded_names(_worker_js(), secrets, set(B_GRADE_ENV_VARS.values())) == [name]


@pytest.mark.parametrize(
    "name", sorted(set(B_GRADE_ENV_VARS.values()) & _worker_reads(_worker_js()))
)
def test_the_grading_guard_names_an_identity_dropped_from_the_list(name: str) -> None:
    b_grade = set(B_GRADE_ENV_VARS.values()) - {name}
    assert ungraded_names(_worker_js(), _worker_secrets(), b_grade) == [name]


@pytest.mark.parametrize("name", _WORKER_ONLY)
def test_the_grading_guard_names_a_worker_only_name_whose_note_is_gone(name: str) -> None:
    js = _without_note(_worker_js(), name)
    assert ungraded_names(js, _worker_secrets(), set(B_GRADE_ENV_VARS.values())) == [name]


def test_access_settings_are_required() -> None:
    bindings = _bindings()
    for name in ("CYRIS_ACCESS_TEAM_DOMAIN", "CYRIS_ACCESS_AUD"):
        assert bindings[name].startswith("**Required.**"), name


def test_example_asks_for_the_access_settings() -> None:
    assert {"CYRIS_ACCESS_TEAM_DOMAIN", "CYRIS_ACCESS_AUD"} <= _env_example()


def test_private_archive_description_names_no_cookie_login() -> None:
    description = _bindings()["CYRIS_PRIVATE_ARCHIVE"]
    assert "/login" not in description
    assert "cookie" not in description.lower()


def test_script_credentials_are_commented_and_in_no_binding_or_worker() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in _SCRIPT_ONLY:
        assert f"# {name}=" in text, name
        assert not re.search(rf"^{name}=", text, re.M), name
    shipped = (
        json.dumps(_bindings()),
        (ROOT / "src/cyris/diagnostics/config_show.json").read_text(encoding="utf-8"),
        (ROOT / "workers/app/src/index.js").read_text(encoding="utf-8"),
        (ROOT / "workers/app/src/router.js").read_text(encoding="utf-8"),
    )
    for name in _SCRIPT_ONLY:
        assert not any(name in part for part in shipped), name
