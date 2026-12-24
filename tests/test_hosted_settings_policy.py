"""A hosted tenant's settings page holds a value to the rule the tenant's run holds it to.

The hosted Worker checks a tenant's save itself (workers/app/src/hosted_settings_rules.js), with no
container started (ADR-0040), and the run then reads the row with `validate_setting`. So each value
the Worker takes must be one the run takes, and each it refuses one the run refuses or one no tenant
may write. `workers/app/test/hosted_settings_cases.json` is the one list both suites read. The
policy file the Worker reads is the one the run pins its settings to, so its caps are checked here
against the run's own: the poll's against `feed_check.py`'s, the seed's model against the policy's.
"""

import json
import re
from pathlib import Path
from typing import get_args

import pytest

from cyris.adapters.fetch import feed_check
from cyris.adapters.hosted import POLICY_PATH, hosted_policy
from cyris.adapters.store.source_store import source_from_row
from cyris.bootstrap import default_models
from cyris.config import GRADE_D_KEYS, validate_setting
from cyris.entrypoints.triage_server import LockReason
from cyris.i18n import LOCALES, resolve

pytestmark = [pytest.mark.unit, pytest.mark.guard]

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "workers/app/test/hosted_settings_cases.json").read_text("utf-8"))
POLICY = hosted_policy()
WORKER = ROOT / "workers/app/src"
TOKENS = ROOT / "src/cyris/adapters/output/templates/_tokens.css.j2"
# Its `:root`: the shared tokens and dark-1's colours, which the other palettes follow.
ROOT_TOKENS = TOKENS.read_text("utf-8").split("}", 1)[0]


def _runs_on(key: str, value: object) -> bool:
    """Whether a hosted run takes `value` for `key`: its rule, and the policy's cap on top."""
    try:
        valid = validate_setting(key, value)
    except ValueError:
        return False
    caps = {**POLICY["max_values"], ARTICLE_CAP: POLICY["max_articles_per_digest"]}
    return valid <= caps.get(key, valid)


ARTICLE_CAP = "digest.max_articles_per_digest"


def _named(case: dict) -> str:
    return f"{case['key']}={case['value']!r}"


@pytest.mark.parametrize("case", CASES["settings"]["accepted"], ids=_named)
def test_a_value_the_page_takes_is_one_the_run_takes_as_it_is(case) -> None:
    assert case["key"] in POLICY["writable_settings"]
    assert _runs_on(case["key"], case["value"])
    assert validate_setting(case["key"], case["value"]) == case["value"]


@pytest.mark.parametrize("case", CASES["settings"]["refused"], ids=_named)
def test_a_value_the_page_refuses_is_one_the_run_refuses_or_no_tenant_writes(case) -> None:
    key, reason = case["key"], case["reason"]
    if reason == "operator_key":
        assert key not in POLICY["writable_settings"]
        assert key in GRADE_D_KEYS or key in POLICY["operator_keys"]
    elif reason == "unknown_key":
        assert key not in GRADE_D_KEYS and key not in POLICY["operator_keys"]
    elif reason == "language_tag":
        # The container keeps any string as the interface language and words an unknown tag in
        # English, so a stored value never stops a run; the page's rule is the tighter (ADR-0102).
        assert key in POLICY["writable_settings"]
        assert isinstance(case["value"], str)
    else:
        assert key in POLICY["writable_settings"]
        assert not _runs_on(key, case["value"])


@pytest.mark.parametrize("key", sorted(POLICY["max_values"]))
def test_a_capped_key_is_a_tenants_and_its_cases_sit_on_the_cap(key) -> None:
    """The cases are the Worker's proof of each cap, so they stand on the policy's number."""
    cap = POLICY["max_values"][key]
    accepted = {c["value"] for c in CASES["settings"]["accepted"] if c["key"] == key}
    refused = {c["value"] for c in CASES["settings"]["refused"] if c["key"] == key}

    assert key in POLICY["writable_settings"]
    assert cap in accepted
    assert cap + 1 in refused


def test_every_writable_key_is_a_settings_key_and_none_is_the_operators() -> None:
    writable = set(POLICY["writable_settings"])

    assert writable <= set(GRADE_D_KEYS)
    assert not writable & {"llm_provider.provider", "llm_provider.model", *POLICY["blank_settings"]}
    # The reader's own addresses are the one notify key a tenant writes: no notify target is.
    assert {key for key in writable if key.startswith("notify.")} == {"notify.own_addresses"}


def test_the_shared_page_locks_for_one_of_the_two_reasons() -> None:
    """The shared settings page locks every key a tenant does not write (ADR-0043), for a reason
    the page words."""
    assert POLICY["shared_page"]["operator_reason"] in get_args(LockReason)


@pytest.mark.parametrize("case", CASES["sources"]["written"], ids=lambda c: c["row"]["name"])
def test_a_source_the_page_writes_is_one_the_run_fetches(case) -> None:
    row = case["row"]

    source = source_from_row({**row, "config": json.dumps(row["config"])})

    assert source.fetchable
    assert source.url == row["url"]
    assert source.lane.value == row["config"]["lane"]
    assert source.tags == row["config"].get("tags", [])


@pytest.mark.parametrize("case", CASES["languages"], ids=lambda c: c["tag"])
def test_the_page_is_worded_in_the_catalog_the_run_words_its_pages_in(case) -> None:
    assert resolve(case["tag"]) == case["catalog"]


def test_the_settings_routes_word_from_every_catalog_there_is() -> None:
    source = (WORKER / "hosted_settings.js").read_text("utf-8")
    imported = set(re.findall(r'from "\.\./\.\./\.\./src/cyris/locales/([\w-]+)\.json"', source))

    assert imported == {path.stem for path in LOCALES.glob("*.json")}


def test_the_poll_caps_are_the_feed_checks() -> None:
    assert POLICY["poll"]["max_redirects"] == feed_check.MAX_REDIRECTS
    assert POLICY["poll"]["max_feed_bytes"] == feed_check.MAX_BYTES


def test_the_seed_names_the_policys_model() -> None:
    seed = json.loads((WORKER / "hosted_seed.json").read_text("utf-8"))["settings"]

    assert seed["llm_provider.provider"] == POLICY["provider"]
    assert seed["llm_provider.model"] == POLICY["model"]
    assert all(seed[key] == "" for key in POLICY["blank_settings"])
    assert (
        POLICY["max_articles_per_digest"]
        >= json.loads((ROOT / "src/cyris/settings_starting_values.json").read_text("utf-8"))[
            "digest.max_articles_per_digest"
        ]
    )


# No table here says which provider serves a model, so this holds only the slip a switch invites:
# `provider` changed and `model` left at the default of the provider it came from. The Worker
# would forward that model to the new provider, which refuses every call, and every tenant's issue
# falls back to excerpts.
def test_the_policys_model_is_not_another_providers_default() -> None:
    theirs = {model for name, model in default_models().items() if name != POLICY["provider"]}

    assert POLICY["model"] not in theirs


# The Worker's own page, its tokens in one `const STYLE`: the legal pages. The settings page is
# settings.html.j2's, styled by the /static/style.css every edition serves.
def test_the_legal_pages_tokens_are_the_specs() -> None:
    declared = dict(re.findall(r"(--[\w-]+):\s*([^;}\n]+?)\s*;", ROOT_TOKENS))
    source = (WORKER / "hosted_legal.js").read_text("utf-8")
    root = source.split("const STYLE = `", 1)[1].split("}", 1)[0]
    used = {name: value.strip() for name, value in re.findall(r"(--[\w-]+):([^;}]+)", root)}

    assert used
    assert used == {name: declared[name] for name in used}


# The sign-in page's own sheet: the same tokens, in the system faces (the Google button's Google
# Sans is its own, google-button.css), and the raised card of §6 account (owner, 2026-12-06).
def test_the_sign_in_pages_tokens_are_the_specs() -> None:
    declared = dict(re.findall(r"(--[\w-]+):\s*([^;}\n]+?)\s*;", ROOT_TOKENS))
    source = (WORKER / "hosted_login.js").read_text("utf-8")
    sheet = source.split("const STYLE =", 1)[1].split(";\n", 1)[0]
    root = sheet.split("}", 1)[0]
    used = {
        name: value.strip().strip('"')
        for name, value in re.findall(r"(--[\w-]+):([^;}]+)", root)
        if name not in ("--font-sans", "--font-mono")
    }

    assert used
    assert used == {name: declared[name] for name in used}
    assert "border-radius:var(--r-step)" in sheet
    assert "box-shadow:var(--shadow-card)" in sheet
    assert "border-radius:var(--r-tag)" in sheet


# The OAuth consent page is the sign-in card, whose sheet styles its secondary button too: it
# declares no token of its own.
def test_the_consent_page_declares_no_token_of_its_own() -> None:
    source = (WORKER / "hosted_oauth.js").read_text("utf-8")
    sheet = source.split("const CONSENT_STYLE =", 1)[1].split(";\n", 1)[0]
    login = (WORKER / "hosted_login.js").read_text("utf-8").split("const STYLE =", 1)[1]

    assert re.findall(r"(--[\w-]+):", sheet) == []
    assert "button.secondary{" in login
    assert "import { AUTHORIZE_PATH, STYLE }" in source


# The sign-in mail's dark colours and shared spacing, in one `const TOKENS`; its light colours are
# palettes.json's light-1, which it imports.
def test_the_sign_in_mails_tokens_are_the_specs() -> None:
    declared = dict(re.findall(r"--([\w-]+):\s*([^;}\n]+?)\s*;", ROOT_TOKENS))
    source = (WORKER / "hosted_sign_in_mail.js").read_text("utf-8")
    block = source.split("const TOKENS = {", 1)[1].split("};", 1)[0]
    used = dict(re.findall(r'"?([\w-]+)"?:\s*"([^"]+)"', block))

    assert used
    assert used == {name: declared[name] for name in used}


def test_the_image_carries_the_policy_where_the_run_reads_it() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
    workdir = re.search(r"^WORKDIR (\S+)$", dockerfile, re.M)[1]
    relative = "workers/app/src/hosted_settings_policy.json"

    assert re.search(r"^COPY src \./src$", dockerfile, re.M)
    assert f"COPY {relative} {workdir}/{relative}" in dockerfile.splitlines()
    assert f"!{relative}" in (ROOT / ".dockerignore").read_text("utf-8").splitlines()
    assert ROOT / relative == POLICY_PATH
