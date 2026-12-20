"""No grade-D setting has a value in code: a table missing a key is left unbuilt.

The one exception is an optional key (`"optional": true` in the settings registry).
It is held to a single key whose code default is itself a value it can store.
"""

import inspect
from pathlib import Path

import pytest
from fakes import TEST_SETTINGS, SqliteD1, load_files, make_config, stored_settings
from pydantic import ValidationError
from typer.testing import CliRunner

from cyris.config import (
    GRADE_D_KEYS,
    OPTIONAL_SETTINGS,
    REQUIRED_KEYS,
    AppConfig,
    DigestConfig,
    GeneralConfig,
    InterfaceConfig,
    LLMProviderConfig,
    NotifyConfig,
    RoutingConfig,
    VoteSimilarityConfig,
    read_config_files,
    resolve_config,
    validate_setting,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parent.parent
TABLES = {
    "general": GeneralConfig,
    "notify": NotifyConfig,
    "llm_provider": LLMProviderConfig,
    "digest": DigestConfig,
    "interface": InterfaceConfig,
    "routing": RoutingConfig,
    "vote_similarity": VoteSimilarityConfig,
}

# The tables a home can leave unbuilt: `interface` holds only optional keys, so it is always built.
REQUIRED_TABLES = tuple(
    table for table in TABLES if any(key.startswith(f"{table}.") for key in REQUIRED_KEYS)
)


def _table_values(table: str) -> dict:
    return {
        key.split(".", 1)[1]: value
        for key, value in TEST_SETTINGS.items()
        if key.split(".", 1)[0] == table
    }


@pytest.mark.parametrize("key", GRADE_D_KEYS)
def test_every_runtime_setting_is_required_unless_it_is_optional(key):
    table, field = key.split(".", 1)
    assert TABLES[table].model_fields[field].is_required() is (key not in OPTIONAL_SETTINGS)


def test_the_optional_exceptions_are_the_default_mode_the_addresses_the_window_and_the_interface():
    assert OPTIONAL_SETTINGS == {
        "llm_provider.reasoning_effort": "default",
        "general.ingest_window_days": 8,
        "notify.own_addresses": "",
        "interface.language": "",
        "interface.theme": "system",
    }


@pytest.mark.parametrize("key", OPTIONAL_SETTINGS)
def test_an_optional_keys_default_is_a_value_it_can_store(key):
    assert validate_setting(key, OPTIONAL_SETTINGS[key]) == OPTIONAL_SETTINGS[key]


@pytest.mark.parametrize("key", REQUIRED_KEYS)
def test_a_table_without_one_setting_does_not_build(key):
    table, field = key.split(".", 1)
    values = _table_values(table)
    del values[field]

    with pytest.raises(ValidationError) as exc:
        TABLES[table].model_validate(values)

    assert (field,) in [err["loc"] for err in exc.value.errors()]


def test_an_app_config_needs_every_settings_table():
    with pytest.raises(ValidationError) as exc:
        AppConfig.model_validate({})

    locations = {err["loc"][0] for err in exc.value.errors()}
    assert set(REQUIRED_TABLES) <= locations


def test_a_store_missing_one_key_leaves_only_that_table_unbuilt(tmp_path):
    cfg = load_files(
        tmp_path / "cyris.toml",
        tmp_path / "sources.yaml",
        stored_settings(omit=["digest.style_prompt"]),
    )

    assert cfg.app.digest is None
    assert cfg.app.general.timezone == TEST_SETTINGS["general.timezone"]
    assert cfg.missing_settings == ["digest.style_prompt"]


@pytest.fixture
def empty_d1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A D1 deployment on a fresh sqlite with no tables; returns its cyris.toml."""
    db = SqliteD1(with_schema=False)
    # Patched by name: see test_doctor.
    monkeypatch.setattr("cyris.adapters.store.d1.D1Client", lambda **_kw: db)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    monkeypatch.delenv("CYRIS_PROMOTE_SYNC_TOKEN", raising=False)
    config = tmp_path / "cyris.toml"
    config.write_text('[store]\nbackend = "d1"\ndatabase_id = "db"\n')
    return config


def test_an_empty_d1_leaves_every_settings_table_unbuilt(tmp_path, empty_d1):
    from cyris.bootstrap import load_effective_config

    cfg = load_effective_config(empty_d1, tmp_path / "sources.yaml")

    assert [getattr(cfg.app, table) for table in REQUIRED_TABLES] == [None] * len(REQUIRED_TABLES)
    assert cfg.app.interface.language == ""
    assert cfg.missing_settings == sorted(REQUIRED_KEYS)


def test_commands_on_an_empty_d1_refuse_without_a_traceback(tmp_path, empty_d1, caplog):
    from cyris.entrypoints.cli import app

    args = ["--config", str(empty_d1), "--sources", str(tmp_path / "s.yaml")]
    runner = CliRunner()

    sync = runner.invoke(app, ["promote-sync", *args])
    run = runner.invoke(app, ["run", "--if-due", *args])
    doctor = runner.invoke(app, ["doctor", *args])

    assert sync.exit_code == 0, sync.output
    assert "Promotion sync not configured" in sync.output
    assert run.exit_code == 1
    assert run.exception is None or isinstance(run.exception, SystemExit)
    assert "Missing settings in D1" in caplog.text
    for text in (run.output, caplog.text):
        assert "Traceback" not in text and "AttributeError" not in text
    assert doctor.exit_code == 1
    assert "✗ settings" in doctor.output
    assert "Traceback" not in doctor.output


def test_make_config_overrides_one_value_and_keeps_the_rest():
    cfg = make_config(digest={"max_articles_per_digest": 3})

    assert cfg.app.digest.max_articles_per_digest == 3
    for key, value in TEST_SETTINGS.items():
        if key == "digest.max_articles_per_digest":
            continue
        table, field = key.split(".", 1)
        assert getattr(getattr(cfg.app, table), field) == value, key
    assert set(TEST_SETTINGS) == set(GRADE_D_KEYS)


def test_one_setting_validates_while_its_siblings_are_required():
    assert validate_setting("digest.max_articles_per_digest", 3) == 3


def test_the_example_config_builds_every_settings_table():
    from cyris.entrypoints.cli import _file_settings

    example = ROOT / "settings.example.toml"
    raw = read_config_files(example, ROOT / "sources.example.yaml")

    cfg = resolve_config(raw, d1_settings=_file_settings(example))

    assert all(getattr(cfg.app, table) is not None for table in TABLES)


def _grade_d_parameters():
    from cyris.adapters.fetch import article_page
    from cyris.service_layer import (
        digest_pipeline,
        filtering,
        prompts,
        scoring,
        summarize,
        vote_order,
        vote_similarity,
    )

    pipeline = digest_pipeline.DigestPipeline
    return [
        (pipeline.__init__, "summarize_snippet_length"),
        (pipeline.__init__, "filter_snippet_length"),
        (pipeline.__init__, "style_prompt"),
        (pipeline.process, "timezone"),
        (filtering.filter_articles, "filter_snippet_length"),
        (filtering.filter_articles, "style_prompt"),
        (summarize.summarize_articles, "snippet_length"),
        (summarize.summarize_articles, "style_prompt"),
        (scoring.score_articles_batch, "snippet_length"),
        (scoring.score_in_batches, "snippet_length"),
        (vote_similarity.judge_by_votes, "max_seeds"),
        (vote_order.VoteOrder.__init__, "rank"),
        (vote_order.VoteOrder.__init__, "source"),
        (vote_order.VoteOrder.__init__, "snippet_length"),
        (prompts.build_filter_prompt, "snippet_length"),
        (prompts.build_summarize_prompt, "snippet_length"),
        (prompts.build_scoring_prompt, "snippet_length"),
        (prompts.build_filter_system_prompt, "style_prompt"),
        (prompts.build_summarize_system_prompt, "style_prompt"),
        (article_page.lengthen_articles, "summarize_snippet_length"),
        (article_page.read_pages, "summarize_snippet_length"),
    ]


@pytest.mark.parametrize(
    ("func", "name"),
    _grade_d_parameters(),
    ids=lambda v: v if isinstance(v, str) else v.__qualname__,
)
def test_no_callable_carries_a_runtime_setting_as_a_default(func, name):
    """A caller that leaves a setting out must fail, not run on an old number."""
    param = inspect.signature(func).parameters[name]
    assert param.default is inspect.Parameter.empty
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
