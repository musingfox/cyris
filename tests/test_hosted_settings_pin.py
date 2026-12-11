"""A hosted tenant's run takes its provider, model, embedder, vote order, notify targets and article
cap from the policy.

A tenant's reader writes its settings on the hosted Worker, which refuses these keys (ADR-0040),
but the run container can write any row of its own database through its gateway. So the run's
settings load pins them, whatever the rows say: the provider and model the hosted policy names,
the operator's Workers AI embedder and the policy's vote order (ADR-0049), every notify target
blank, and an article cap, or a seed count or snippet length, above the policy's clamped to it. A
self-hosted load reads its rows as it always has.
"""

from pathlib import Path

import pytest
from fakes import seed_d1_settings
from test_hosted_run_wiring import _files, _hosted_env, _through
from test_tenant_gateway import FakeGateway

from cyris import bootstrap
from cyris.adapters.hosted import hosted_policy, pin_tenant_settings
from cyris.adapters.store.d1 import apply_schema
from cyris.adapters.store.local_d1 import LocalD1Client
from cyris.adapters.store.source_store import D1SourceStore
from cyris.config import validate_setting
from cyris.domain.models import Lane, SourceConfig

pytestmark = pytest.mark.integration

POLICY = hosted_policy()

# What a tenant's own container could write over its seed.
REWRITTEN = {
    "llm_provider.provider": "gemini",
    "llm_provider.model": "gemini-3-pro",
    "vote_similarity.provider": "gemini",
    "digest.preference_source": "clef",
    "notify.discord_webhook_url": "https://discord.com/api/webhooks/1/tok",
    "notify.email_to": "anyone@a.test",
    "notify.email_from": "cyris@a.test",
}


def _hosted_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **rows):
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    seed_d1_settings(gateway.db, **rows)
    _through(gateway, monkeypatch)
    return bootstrap.load_effective_config(*_files(tmp_path))


def test_a_tenants_run_takes_the_policys_model_and_no_notify_target_whatever_its_rows_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _hosted_load(tmp_path, monkeypatch, **REWRITTEN)

    assert cfg.app.llm_provider.provider == POLICY["provider"]
    assert cfg.app.llm_provider.model == POLICY["model"]
    assert cfg.app.notify.discord_webhook_url == ""
    assert cfg.app.notify.email_to == ""
    assert cfg.app.notify.email_from == ""
    assert cfg.missing_settings == []


def test_a_tenants_run_embeds_on_the_operators_workers_ai_whatever_embedder_its_rows_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vote similarity's switch is the tenant's; the embedder it runs on is the operator's."""
    cfg = _hosted_load(
        tmp_path,
        monkeypatch,
        **{
            "vote_similarity.provider": "gemini",
            "vote_similarity.model": "gemini-embedding-001",
            "vote_similarity.enabled": True,
        },
    )

    assert cfg.app.vote_similarity.provider == POLICY["embedding_provider"] == "workers_ai"
    assert cfg.app.vote_similarity.model == POLICY["embedding_model"]
    assert cfg.app.vote_similarity.enabled is True
    assert cfg.missing_settings == []


def test_a_tenants_run_orders_by_the_policys_vote_order_never_clef_whatever_its_rows_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The vote order is the policy's whatever a row the container wrote says (ADR-0049). The
    Worker holds the Workers AI tokens Clef would ask with, and no container is handed them
    (ADR-0055), so a tenant's run has no Clef either way."""
    cfg = _hosted_load(
        tmp_path,
        monkeypatch,
        **{"digest.preference_source": "clef", "vote_similarity.enabled": True},
    )

    assert cfg.app.digest.preference_source == POLICY["preference_source"] == "cosine"
    assert cfg.missing_settings == []


def test_a_tenants_article_cap_above_the_policys_is_the_policys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = POLICY["max_articles_per_digest"]

    cfg = _hosted_load(tmp_path, monkeypatch, **{"digest.max_articles_per_digest": cap * 10})

    assert cfg.app.digest.max_articles_per_digest == cap


def test_a_tenants_article_cap_within_the_policys_and_its_other_settings_are_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _hosted_load(
        tmp_path,
        monkeypatch,
        **{"digest.max_articles_per_digest": 150, "digest.style_prompt": "Short."},
    )

    assert cfg.app.digest.max_articles_per_digest == 150
    assert cfg.app.digest.style_prompt == "Short."


# The tuning keys a tenant writes on its settings page (ADR-0040's update note), each with the
# value a save puts in its row and the config field a run reads it from.
TUNING = {
    "digest.vote_half_life_days": (30, ("digest", "vote_half_life_days")),
    "digest.topic_lifetime_days": (14, ("digest", "topic_lifetime_days")),
    "vote_similarity.max_seeds": (321, ("vote_similarity", "max_seeds")),
    "digest.scoring_snippet_length": (1500, ("digest", "scoring_snippet_length")),
    "digest.summarize_snippet_length": (2000, ("digest", "summarize_snippet_length")),
    "digest.filter_snippet_length": (300, ("digest", "filter_snippet_length")),
}


def test_every_tuning_key_the_policy_opens_is_one_this_file_runs() -> None:
    opened = {key for key in POLICY["writable_settings"] if key in TUNING}

    assert opened == set(TUNING)


@pytest.mark.parametrize("key", TUNING)
def test_a_saved_tuning_key_reaches_the_tenants_run_config(
    key: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value, (table, field) = TUNING[key]

    cfg = _hosted_load(tmp_path, monkeypatch, **{key: value})

    assert getattr(getattr(cfg.app, table), field) == value
    assert cfg.missing_settings == []


def _tenant_load(
    tenant: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sources: list[SourceConfig],
    **rows,
):
    """`tenant`'s run config over its own gateway, holding the settings and sources it saved."""
    _hosted_env(monkeypatch, tenant)
    gateway = FakeGateway(tenant)
    apply_schema(gateway.db)
    seed_d1_settings(gateway.db, **rows)
    for source in sources:
        D1SourceStore(gateway.db).upsert(source)
    _through(gateway, monkeypatch)
    home = tmp_path / tenant
    home.mkdir()
    return bootstrap.load_effective_config(*_files(home))


def test_two_tenants_each_run_on_the_settings_and_sources_they_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each tenant's run loads its own database, so what one saves never reaches the other's."""
    alpha_cap, bravo_cap = 120, 40
    assert 0 < bravo_cap < alpha_cap <= POLICY["max_articles_per_digest"]
    alpha_sources = [
        SourceConfig(name="Alpha Daily", url="https://alpha.test/feed", lane=Lane.READ),
        SourceConfig(name="Shared Name", url="https://alpha.test/shared", lane=Lane.FOLLOW),
    ]
    bravo_sources = [
        SourceConfig(name="Bravo Weekly", url="https://bravo.test/feed", lane=Lane.SKIM),
        SourceConfig(name="Shared Name", url="https://bravo.test/shared", lane=Lane.SKIM),
    ]

    alpha = _tenant_load(
        "alpha",
        tmp_path,
        monkeypatch,
        alpha_sources,
        **{"digest.max_articles_per_digest": alpha_cap, "digest.output_language": "zh-Hant"},
    )
    bravo = _tenant_load(
        "bravo",
        tmp_path,
        monkeypatch,
        bravo_sources,
        **{"digest.max_articles_per_digest": bravo_cap, "digest.output_language": "ja"},
    )

    assert alpha.app.store.tenant_id == "alpha"
    assert bravo.app.store.tenant_id == "bravo"
    assert alpha.app.digest.max_articles_per_digest == alpha_cap
    assert alpha.app.digest.output_language == "zh-Hant"
    assert bravo.app.digest.max_articles_per_digest == bravo_cap
    assert bravo.app.digest.output_language == "ja"
    assert alpha.sources == {s.name: s for s in alpha_sources}
    assert bravo.sources == {s.name: s for s in bravo_sources}
    assert alpha.missing_settings == bravo.missing_settings == []


# The largest whole number the Worker takes (a JS safe integer), and the least it refuses that JSON
# writes with an exponent: the first is above every cap, so the run takes the cap in its place; the
# second is read back as a float config.py refuses.
LARGEST_TAKEN = 2**53 - 1
SMALLEST_FLOAT_WRITTEN = 1e21


@pytest.mark.parametrize("key", POLICY["max_values"])
def test_the_largest_whole_number_the_worker_takes_runs_as_the_cap(
    key: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, field = TUNING[key][1]

    cfg = _hosted_load(tmp_path, monkeypatch, **{key: LARGEST_TAKEN})

    assert getattr(getattr(cfg.app, table), field) == POLICY["max_values"][key]
    with pytest.raises(ValueError):
        validate_setting(key, SMALLEST_FLOAT_WRITTEN)


CAPPED = {
    "digest.max_articles_per_digest": POLICY["max_articles_per_digest"],
    **POLICY["max_values"],
}


@pytest.mark.parametrize("key", CAPPED)
def test_a_value_above_its_cap_is_the_cap_and_the_stored_row_is_not_changed(key: str) -> None:
    stored = {key: CAPPED[key] + 1}

    pinned = pin_tenant_settings(stored)

    assert pinned[key] == CAPPED[key]
    assert stored == {key: CAPPED[key] + 1}


@pytest.mark.parametrize("key", CAPPED)
@pytest.mark.parametrize("offset", [0, -1])
def test_a_value_at_or_under_its_cap_is_its_own(key: str, offset: int) -> None:
    assert pin_tenant_settings({key: CAPPED[key] + offset})[key] == CAPPED[key] + offset


@pytest.mark.parametrize("key", CAPPED)
def test_a_capped_key_with_no_row_gets_none(key: str) -> None:
    assert key not in pin_tenant_settings({})


@pytest.mark.parametrize("key", CAPPED)
@pytest.mark.parametrize("invalid", ["many", 0, -5, 1.5, None])
def test_a_value_the_rule_refuses_is_left_for_the_load_to_report(key: str, invalid) -> None:
    assert pin_tenant_settings({key: invalid})[key] == invalid


def test_a_cap_over_one_key_leaves_the_other_keys_alone() -> None:
    pinned = pin_tenant_settings(
        {"vote_similarity.max_seeds": 10**6, "digest.scoring_snippet_length": 1500}
    )

    assert pinned["vote_similarity.max_seeds"] == POLICY["max_values"]["vote_similarity.max_seeds"]
    assert pinned["digest.scoring_snippet_length"] == 1500


def test_a_cap_the_rule_refuses_is_left_for_the_load_to_report() -> None:
    assert (
        pin_tenant_settings({"digest.max_articles_per_digest": "many"})[
            "digest.max_articles_per_digest"
        ]
        == "many"
    )
    assert "digest.max_articles_per_digest" not in pin_tenant_settings({})


def test_a_self_hosted_load_reads_its_rows_as_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYRIS_STORE_TENANT_ID", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    path = tmp_path / "state.sqlite3"
    config = tmp_path / "cyris.toml"
    config.write_text(f'[store]\nbackend = "sqlite"\nsqlite_path = "{path}"\n', encoding="utf-8")
    local = LocalD1Client(path)
    apply_schema(local)
    seed_d1_settings(local, **{**REWRITTEN, "digest.max_articles_per_digest": 5000})

    cfg = bootstrap.load_effective_config(config, tmp_path / "sources.yaml")

    assert cfg.app.llm_provider.provider == "gemini"
    assert cfg.app.llm_provider.model == "gemini-3-pro"
    assert cfg.app.notify.discord_webhook_url == REWRITTEN["notify.discord_webhook_url"]
    assert cfg.app.digest.max_articles_per_digest == 5000
    assert cfg.app.vote_similarity.provider == "gemini"
    assert cfg.app.digest.preference_source == "clef"
