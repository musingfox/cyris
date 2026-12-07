"""Tests for configuration loader."""

import logging
import os
import re
import tomllib
from pathlib import Path
from typing import get_args

import pytest
from fakes import TEST_SETTINGS, load_files, make_config, settings_toml, stored_settings

from cyris.config import REQUIRED_KEYS, LLMProviderConfig
from cyris.domain.models import Lane

pytestmark = pytest.mark.integration


def _copy_example_sources(tmp_path: Path) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
    return path


def _load_tmp(tmp_path: Path, config_path: Path, settings: dict | None = None):
    return load_files(config_path, _copy_example_sources(tmp_path), settings)


def _load_example():
    """The shipped examples, as `cyris settings push` would leave the store."""
    from cyris.entrypoints.cli import _file_settings

    root = Path(__file__).parent.parent
    example = root / "settings.example.toml"
    return load_files(example, root / "sources.example.yaml", _file_settings(example))


class TestLoadConfig:
    def test_load_example_configs(self, tmp_path, monkeypatch):
        """Load the example config files successfully."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")

        cfg = _load_example()

        assert cfg.app.general.timezone == "Asia/Taipei"
        assert cfg.app.llm_provider.model == "claude-haiku-5-5"
        assert cfg.app.llm_provider.api_key == "test-anthropic-key"
        assert cfg.app.digest.preference_source == "cosine"

        # A new deployment ships no feed (ADR-0020): copied as is, it waits for onboarding.
        assert cfg.sources == {}
        assert cfg.awaiting_onboarding()

    def test_the_example_shapes_load_once_uncommented(self, tmp_path):
        """The commented entries teach every source shape, so each must load as written."""
        example = (Path(__file__).parent.parent / "sources.example.yaml").read_text()
        head, shapes = example.split("sources: []\n")
        # An entry's lines are the commented ones that open with `- ` or continue it.
        entries = [
            "  " + line.removeprefix("  # ")
            for line in shapes.splitlines()
            if line.startswith(("  # - ", "  #   "))
        ]
        sources = tmp_path / "sources.yaml"
        sources.write_text(head + "sources:\n" + "\n".join(entries) + "\n")

        cfg = load_files(tmp_path / "nope.toml", sources)

        assert set(cfg.sources) == {"The Verge", "報導者", "Some Email Newsletter"}
        assert cfg.sources["The Verge"].lane == Lane.READ
        # a language override on a non-English feed, in the default lane
        assert cfg.sources["報導者"].language == "zh"
        assert cfg.sources["報導者"].lane == Lane.SKIM
        # email-only newsletter shape: no url, matched by From: header
        assert cfg.sources["Some Email Newsletter"].type == "newsletter"
        assert cfg.sources["Some Email Newsletter"].url is None
        assert cfg.sources["Some Email Newsletter"].email_match == "from:newsletter@example.com"

    def test_missing_config_file(self, tmp_path):
        sources = tmp_path / "sources.yaml"
        sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
        missing = tmp_path / "nope.toml"
        cfg = load_files(missing, sources)
        assert cfg.app.general is None
        assert cfg.app.store.backend == "sqlite"
        assert cfg.config_file_found is False

    def test_present_config_file_is_used(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text("[html_output]\nenabled = true\n")
        sources = tmp_path / "sources.yaml"
        sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
        cfg = load_files(config_file, sources)
        assert cfg.app.html_output.enabled is True
        assert cfg.config_file_found is True

    def test_a_setting_an_older_build_read_does_not_stop_the_load(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text(
            settings_toml().replace("[routing]\n", "[routing]\nsummarize_score_threshold = 70\n")
        )

        cfg = _load_tmp(tmp_path, config_file, TEST_SETTINGS)

        assert cfg.missing_settings == []
        assert "routing.summarize_score_threshold" not in cfg.present_settings()

    def test_malformed_config_file_raises(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text("[general\n")
        sources = tmp_path / "sources.yaml"
        sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
        with pytest.raises(tomllib.TOMLDecodeError):
            load_files(config_file, sources)

    def test_missing_config_file_warns(self, tmp_path, caplog):
        sources = tmp_path / "sources.yaml"
        sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
        missing = tmp_path / "nope.toml"
        with caplog.at_level(logging.WARNING):
            load_files(missing, sources)
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert str(missing) in warnings[0].message

    def test_missing_sources_file(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[general]\ntimezone = "UTC"\n')
        cfg = load_files(config_file, tmp_path / "nope.yaml")
        assert cfg.sources == {}

    def test_missing_sources_waits_for_onboarding_in_doctor(self, tmp_path):
        from cyris.diagnostics.doctor import _check_sources

        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[store]\nbackend = "sqlite"\n')
        cfg = load_files(config_file, tmp_path / "nope.yaml")
        check = _check_sources(cfg)
        assert check.name == "sources"
        assert check.status == "warn"
        assert check.detail == "none in the SQLite store yet — waiting for onboarding"

    def test_sources_file_is_used(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[general]\ntimezone = "UTC"\n')
        sources = tmp_path / "sources.yaml"
        sources.write_text("sources:\n  - name: X\n    url: https://x/feed\n    lane: skim\n")
        cfg = load_files(config_file, sources)
        assert set(cfg.sources) == {"X"}

    def test_missing_required_env_vars(self, tmp_path, monkeypatch):
        """validate_required_keys should raise if env vars are missing."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

        # Use tmp_path so _load_dotenv won't find the real .env
        from cyris.entrypoints.cli import _file_settings

        project_root = Path(__file__).parent.parent
        config_copy = tmp_path / "cyris.toml"
        sources_copy = tmp_path / "sources.yaml"
        config_copy.write_bytes((project_root / "settings.example.toml").read_bytes())
        sources_copy.write_bytes((project_root / "sources.example.yaml").read_bytes())

        cfg = load_files(config_copy, sources_copy, _file_settings(config_copy))

        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
            cfg.validate_required_keys()


class TestPublishingSettingsFromEnv:
    def test_no_file_reads_enabled_and_pages_project(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_HTML_OUTPUT_ENABLED", "true")
        monkeypatch.setenv("CYRIS_PROMOTE_PUBLISH_ENABLED", "1")
        monkeypatch.setenv("CYRIS_PROMOTE_PAGES_PROJECT", "cyris-digest")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.html_output.enabled is True
        assert cfg.app.promote.publish_enabled is True
        assert cfg.app.promote.pages_project == "cyris-digest"

    def test_enabled_false_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_HTML_OUTPUT_ENABLED", "false")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.html_output.enabled is False

    def test_invalid_bool_raises(self, monkeypatch):
        from pydantic import ValidationError

        from cyris.config import AppConfig

        monkeypatch.setenv("CYRIS_HTML_OUTPUT_ENABLED", "maybe")
        with pytest.raises(ValidationError):
            AppConfig.model_validate({})

    def test_file_bool_wins_over_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_HTML_OUTPUT_ENABLED", "true")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text("[html_output]\nenabled = false\n")
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.html_output.enabled is False

    def test_empty_file_pages_project_yields_to_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_PROMOTE_PAGES_PROJECT", "cyris-digest")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[promote]\npages_project = ""\n')
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.promote.pages_project == "cyris-digest"

    def test_custom_domain_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_PROMOTE_CUSTOM_DOMAIN", "digest.example.org")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.promote.custom_domain == "digest.example.org"


class TestStoreBackendFromEnv:
    def test_env_selects_d1_store(self, monkeypatch):
        from cyris.bootstrap import build_store

        monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
        monkeypatch.setenv("CYRIS_STORE_DATABASE_ID", "abc")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
        cfg = make_config()
        assert cfg.app.store.is_cloudflare is True
        assert cfg.app.store.database_id == "abc"
        assert type(build_store(cfg)).__name__ == "D1ArticleStore"

    def test_no_file_defaults_to_sqlite(self, tmp_path):
        from cyris.bootstrap import build_store

        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.store.backend == "sqlite"
        assert type(build_store(cfg)).__name__ == "D1ArticleStore"

    def test_an_empty_file_defaults_to_sqlite(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text("")
        assert _load_tmp(tmp_path, config_file).app.store.backend == "sqlite"

    def test_a_store_table_with_only_sqlite_path_defaults_to_sqlite(self, tmp_path):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text(f'[store]\nsqlite_path = "{tmp_path / "x.sqlite3"}"\n')
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.store.backend == "sqlite"
        assert cfg.app.store.sqlite_path == tmp_path / "x.sqlite3"

    @pytest.mark.parametrize("backend", ["d1", "sqlite"])
    def test_a_backend_in_the_file_wins_over_the_default(self, tmp_path, backend):
        config_file = tmp_path / "cyris.toml"
        config_file.write_text(f'[store]\nbackend = "{backend}"\n')
        assert _load_tmp(tmp_path, config_file).app.store.backend == backend

    @pytest.mark.parametrize("backend", ["d1", "sqlite"])
    @pytest.mark.parametrize("toml", [None, "", "[store]\n"], ids=["no-file", "empty", "bare"])
    def test_the_environment_names_one_the_file_does_not(
        self, tmp_path, monkeypatch, backend, toml
    ):
        monkeypatch.setenv("CYRIS_STORE_BACKEND", backend)
        config_file = tmp_path / "cyris.toml"
        if toml is not None:
            config_file.write_text(toml)
        assert _load_tmp(tmp_path, config_file).app.store.backend == backend

    def test_invalid_backend_raises(self, monkeypatch):
        from pydantic import ValidationError

        monkeypatch.setenv("CYRIS_STORE_BACKEND", "postgres")
        with pytest.raises(ValidationError, match="backend"):
            make_config()

    def test_sqlite_is_the_sql_store_without_cloudflare(self, tmp_path, monkeypatch):
        """The tables are shared; only Cloudflare's edges ask for Cloudflare's keys."""
        from cyris import bootstrap
        from cyris.adapters.store.local_d1 import LocalD1Client

        monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
        monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
        path = tmp_path / "state" / "cyris.sqlite3"
        cfg = make_config(store={"backend": "sqlite", "sqlite_path": str(path)})

        assert cfg.app.store.is_cloudflare is False
        assert cfg.missing_store_keys() == []
        client = bootstrap.build_d1_client(cfg)
        assert isinstance(client, LocalD1Client)
        assert client.path == path
        assert type(bootstrap.build_store(cfg)).__name__ == "D1ArticleStore"

    def test_a_sqlite_install_is_never_told_to_push(self):
        """`settings push` and `sources push` force backend d1: on sqlite they reach Cloudflare."""
        from cyris.config import IncompleteSettingsError

        cfg = make_config(store={"backend": "sqlite"})
        cfg.missing_settings = ["general.timezone"]

        with pytest.raises(IncompleteSettingsError) as raised:
            cfg.require_complete_settings()
        assert "push" not in str(raised.value)
        assert "/settings" in str(raised.value)
        assert "push" not in cfg.onboarding_wait()
        assert "/onboarding" in cfg.onboarding_wait()

    def test_a_d1_deployment_is_still_offered_the_push_commands(self):
        cfg = make_config(store={"backend": "d1"})
        cfg.missing_settings = ["general.timezone"]

        with pytest.raises(ValueError, match="cyris settings push"):
            cfg.require_complete_settings()
        assert "cyris sources push" in cfg.onboarding_wait()

    def test_sqlite_path_defaults_beside_the_vault_not_in_it(self, monkeypatch):
        monkeypatch.delenv("CYRIS_STORE_SQLITE_PATH")
        cfg = make_config(store={"backend": "sqlite"})
        assert cfg.app.store.sqlite_path == Path("state/cyris.sqlite3")
        assert not cfg.app.store.sqlite_path.resolve().is_relative_to(
            cfg.app.agent_vault.path.resolve()
        )

    @pytest.mark.parametrize("value", ["", None])
    def test_sqlite_path_comes_from_env_when_the_file_leaves_it_empty(
        self, tmp_path, monkeypatch, value
    ):
        monkeypatch.setenv("CYRIS_STORE_SQLITE_PATH", str(tmp_path / "x.sqlite3"))
        store = {"backend": "sqlite"} if value is None else {"backend": "sqlite", "sqlite_path": ""}
        cfg = make_config(store=store)
        assert cfg.app.store.sqlite_path == tmp_path / "x.sqlite3"

    def test_blank_sqlite_path_is_the_default(self, monkeypatch):
        monkeypatch.delenv("CYRIS_STORE_SQLITE_PATH")
        cfg = make_config(store={"backend": "sqlite", "sqlite_path": ""})
        assert cfg.app.store.sqlite_path == Path("state/cyris.sqlite3")

    def test_a_store_takes_its_sqlite_path_as_a_path(self, tmp_path):
        from cyris.config import StoreConfig

        path = tmp_path / "state" / "cyris.sqlite3"

        try:
            store = StoreConfig(sqlite_path=path)
        except TypeError as e:  # the field's own type is a value, not a crash
            store = e

        assert isinstance(store, StoreConfig) and store.sqlite_path == path, store

    @pytest.mark.parametrize("inside", ["agent-vault/cyris.sqlite3", "agent-vault/state/c.db"])
    def test_sqlite_path_inside_the_vault_is_refused(self, inside):
        """compose bind-mounts the vault; a host process and a container corrupt one file."""
        with pytest.raises(ValueError, match="inside the agent vault"):
            make_config(store={"backend": "sqlite", "sqlite_path": inside})

    def test_a_d1_deployment_ignores_its_unused_sqlite_path(self):
        d1 = {"backend": "d1", "database_id": "db", "account_id": "a", "api_token": "t"}
        inside = "agent-vault/cyris.sqlite3"

        try:
            cfg = make_config(store={**d1, "sqlite_path": inside})
        except ValueError as e:  # D1 never opens it, so nothing is refused over it
            cfg = e

        assert not isinstance(cfg, ValueError), cfg
        assert cfg.app.store.backend == "d1"

    @staticmethod
    def _vault_config(vault: Path, sqlite_path: Path):
        return make_config(
            store={"backend": "sqlite", "sqlite_path": str(sqlite_path)},
            agent_vault={"path": str(vault)},
        )

    @pytest.mark.parametrize("spelling", ["AGENT-VAULT", "Agent-Vault"])
    def test_the_vault_under_another_case_is_refused_where_the_filesystem_ignores_case(
        self, tmp_path, spelling
    ):
        """macOS APFS: `AGENT-VAULT/x.sqlite3` is a file in `agent-vault/`. Vacuous on Linux."""
        vault = tmp_path / "agent-vault"
        vault.mkdir()
        if not (tmp_path / spelling).exists():
            pytest.skip("this filesystem tells the two spellings apart")
        with pytest.raises(ValueError, match="inside the agent vault"):
            self._vault_config(vault, tmp_path / spelling / "x.sqlite3")

    def test_a_symlink_into_the_vault_is_refused(self, tmp_path):
        vault = tmp_path / "agent-vault"
        vault.mkdir()
        (tmp_path / "state").symlink_to(vault)
        with pytest.raises(ValueError, match="inside the agent vault"):
            self._vault_config(vault, tmp_path / "state" / "x.sqlite3")

    def test_a_path_that_climbs_back_into_the_vault_is_refused(self, tmp_path):
        vault = tmp_path / "agent-vault"
        (tmp_path / "state").mkdir()
        with pytest.raises(ValueError, match="inside the agent vault"):
            self._vault_config(vault, tmp_path / "state" / ".." / "agent-vault" / "x.sqlite3")

    def test_a_directory_beside_the_vault_is_not_refused(self, tmp_path):
        vault = tmp_path / "agent-vault"
        vault.mkdir()
        (tmp_path / "agent-vault-state").mkdir()
        cfg = self._vault_config(vault, tmp_path / "agent-vault-state" / "x.sqlite3")
        assert cfg.app.store.sqlite_path == tmp_path / "agent-vault-state" / "x.sqlite3"

    def test_a_relative_sqlite_path_in_the_file_starts_at_the_files_directory(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text('[store]\nbackend = "sqlite"\nsqlite_path = "db/x.sqlite3"\n')

        cfg = load_files(config_file, tmp_path / "nope.yaml")

        assert cfg.app.store.sqlite_path == tmp_path / "inst" / "db" / "x.sqlite3"

    def test_a_relative_sqlite_path_from_the_environment_starts_there_too(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CYRIS_STORE_SQLITE_PATH", "db/x.sqlite3")
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text('[store]\nbackend = "sqlite"\n')

        cfg = load_files(config_file, tmp_path / "nope.yaml")

        assert cfg.app.store.sqlite_path == tmp_path / "inst" / "db" / "x.sqlite3"

    def test_the_default_sqlite_path_starts_at_the_files_directory(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CYRIS_STORE_SQLITE_PATH")
        monkeypatch.chdir(tmp_path)
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text('[store]\nbackend = "sqlite"\n')

        cfg = load_files(config_file, tmp_path / "nope.yaml")

        assert cfg.app.store.sqlite_path == tmp_path / "inst" / "state" / "cyris.sqlite3"

    def test_an_absolute_sqlite_path_is_kept(self, tmp_path):
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text(
            f'[store]\nbackend = "sqlite"\nsqlite_path = "{tmp_path / "x.sqlite3"}"\n'
        )

        cfg = load_files(config_file, tmp_path / "nope.yaml")

        assert cfg.app.store.sqlite_path == tmp_path / "x.sqlite3"

    def test_with_no_config_file_a_relative_sqlite_path_starts_at_the_working_directory(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CYRIS_STORE_BACKEND", "sqlite")
        monkeypatch.setenv("CYRIS_STORE_SQLITE_PATH", "db/x.sqlite3")

        cfg = load_files(tmp_path / "inst" / "nope.toml", tmp_path / "nope.yaml")

        assert cfg.app.store.sqlite_path == Path("db/x.sqlite3")

    def test_the_vault_path_still_starts_at_the_working_directory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text('[store]\nbackend = "sqlite"\n[agent_vault]\npath = "v"\n')

        cfg = load_files(config_file, tmp_path / "nope.yaml")

        assert cfg.app.agent_vault.path == Path("v")

    def test_the_vault_refusal_asks_about_the_anchored_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        config_file = tmp_path / "inst" / "cyris.toml"
        config_file.parent.mkdir()
        config_file.write_text(
            f'[store]\nbackend = "sqlite"\nsqlite_path = "v/x.sqlite3"\n'
            f'[agent_vault]\npath = "{tmp_path / "inst" / "v"}"\n'
        )

        with pytest.raises(ValueError, match="inside the agent vault"):
            load_files(config_file, tmp_path / "nope.yaml")

    def test_a_vault_at_the_working_directory_is_refused_naming_the_fix(
        self, tmp_path, monkeypatch
    ):
        """The default path falls inside this vault, and the reader never wrote either line."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("CYRIS_STORE_SQLITE_PATH")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[agent_vault]\npath = "."\n')

        with pytest.raises(ValueError) as refused:
            load_files(config_file, tmp_path / "nope.yaml")

        assert "state/cyris.sqlite3 is inside the agent vault" in str(refused.value)
        assert "Set [store] sqlite_path to a file outside the vault." in str(refused.value)

    def test_file_backend_wins_over_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[store]\nbackend = "sqlite"\n')
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.store.backend == "sqlite"

    def test_empty_database_id_yields_to_env(self, monkeypatch):
        import tomllib

        monkeypatch.setenv("CYRIS_STORE_DATABASE_ID", "abc")
        raw = tomllib.loads('[store]\nbackend = "d1"\ndatabase_id = ""\n')
        cfg_app = make_config(store=raw["store"]).app
        assert cfg_app.store.database_id == "abc"

    def test_d1_without_database_id_names_env_var(self, monkeypatch):

        monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
        cfg = make_config()
        with pytest.raises(ValueError, match="CYRIS_STORE_DATABASE_ID"):
            cfg.validate_required_keys()

    def test_d1_client_refuses_empty_credentials_before_any_request(self, monkeypatch):
        """`backend = d1` with blank creds must name the variable, not retry HTTP 4x."""
        from cyris import bootstrap
        from cyris.adapters.store import d1 as d1_module

        monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
        monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
        monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)

        constructed: list[object] = []

        class ExplodingD1Client:
            def __init__(self, **kwargs):
                constructed.append(kwargs)
                raise AssertionError("D1Client must not be constructed without credentials")

        monkeypatch.setattr(d1_module, "D1Client", ExplodingD1Client)

        cfg = make_config()
        with pytest.raises(ValueError, match="CYRIS_STORE_DATABASE_ID"):
            bootstrap.build_d1_client(cfg)
        assert constructed == []

    def test_b_grade_registry_names_store_keys(self):
        from cyris.config import B_GRADE_ENV_VARS

        assert B_GRADE_ENV_VARS["store.backend"] == "CYRIS_STORE_BACKEND"
        assert B_GRADE_ENV_VARS["store.database_id"] == "CYRIS_STORE_DATABASE_ID"

    def test_the_sqlite_path_is_local_identity_the_worker_never_forwards(self):
        from cyris.config import B_GRADE_ENV_VARS, LOCAL_B_GRADE_ENV_VARS

        assert LOCAL_B_GRADE_ENV_VARS["store.sqlite_path"] == "CYRIS_STORE_SQLITE_PATH"
        assert "store.sqlite_path" not in B_GRADE_ENV_VARS


class TestEmptyEnvIsUnset:
    def test_blank_b_grade_vars_leave_defaults(self, tmp_path, monkeypatch):
        """`cp .env.example .env` exports every CYRIS_* key as "" — that is not a value.

        The autouse fixture clears these, so set them back explicitly.
        """
        from cyris.config import B_GRADE_ENV_VARS

        for name in B_GRADE_ENV_VARS.values():
            monkeypatch.setenv(name, "")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.store.backend == "sqlite"
        assert cfg.app.html_output.enabled is False
        assert cfg.app.promote.publish_enabled is False
        assert cfg.app.rss.worker_url == ""


class TestWorkerUrlsFromEnv:
    def test_rss_url_and_token_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_RSS_WORKER_URL", "https://rss.example.dev")
        monkeypatch.setenv("CYRIS_WORKER_TOKEN", "t")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.rss.worker_url == "https://rss.example.dev"
        assert cfg.app.rss.token == "t"

    def test_promote_url_does_not_bleed_into_newsletter(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_PROMOTE_WORKER_URL", "https://p.example.dev")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.promote.worker_url == "https://p.example.dev"
        assert cfg.app.newsletter.worker_url == ""

    def test_the_run_reads_only_the_promote_sync_token(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_PROMOTE_TOKEN", "the-old-single-bearer")
        monkeypatch.delenv("CYRIS_PROMOTE_SYNC_TOKEN", raising=False)
        assert _load_tmp(tmp_path, tmp_path / "nope.toml").app.promote.token == ""

        monkeypatch.setenv("CYRIS_PROMOTE_SYNC_TOKEN", "sync")
        assert _load_tmp(tmp_path, tmp_path / "nope.toml").app.promote.token == "sync"

    def test_file_newsletter_url_wins_over_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_NEWSLETTER_WORKER_URL", "https://env.example")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[newsletter]\nworker_url = "https://file.example"\n')
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.newsletter.worker_url == "https://file.example"

    def test_empty_file_rss_url_yields_to_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_RSS_WORKER_URL", "https://env.example")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text('[rss]\nworker_url = ""\n')
        cfg = _load_tmp(tmp_path, config_file)
        assert cfg.app.rss.worker_url == "https://env.example"

    def test_newsletter_recipient_links_are_off_unless_set(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CYRIS_NEWSLETTER_RECIPIENT_LINKS", raising=False)
        assert _load_tmp(tmp_path, tmp_path / "nope.toml").app.newsletter.recipient_links is False

    def test_newsletter_recipient_links_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_NEWSLETTER_RECIPIENT_LINKS", "true")
        assert _load_tmp(tmp_path, tmp_path / "nope.toml").app.newsletter.recipient_links is True

    def test_file_newsletter_recipient_links_win_over_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_NEWSLETTER_RECIPIENT_LINKS", "true")
        config_file = tmp_path / "cyris.toml"
        config_file.write_text("[newsletter]\nrecipient_links = false\n")
        assert _load_tmp(tmp_path, config_file).app.newsletter.recipient_links is False

    def test_newsletter_url_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_NEWSLETTER_WORKER_URL", "https://nl.example.dev")
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml")
        assert cfg.app.newsletter.worker_url == "https://nl.example.dev"


def _table(model, table: str, **overrides):
    """One settings table built from TEST_SETTINGS, with `overrides` on top."""
    values = {
        key.split(".", 1)[1]: value
        for key, value in TEST_SETTINGS.items()
        if key.split(".", 1)[0] == table
    }
    return model(**{**values, **overrides})


class TestRoutingConfig:
    def test_routing_config_valid(self):
        """RoutingConfig accepts valid threshold."""
        from cyris.config import RoutingConfig

        config = _table(RoutingConfig, "routing", score_threshold=70)
        assert config.score_threshold == 70

    def test_routing_config_invalid(self):
        """RoutingConfig rejects threshold > 100."""
        from pydantic import ValidationError

        from cyris.config import RoutingConfig

        with pytest.raises(ValidationError, match="score_threshold"):
            _table(RoutingConfig, "routing", score_threshold=150)

        with pytest.raises(ValidationError, match="score_threshold"):
            _table(RoutingConfig, "routing", score_threshold=-10)


class TestDigestConfigSnippetLength:
    def test_digest_config_both_custom_snippet_lengths(self):
        """DigestConfig accepts both custom snippet lengths."""
        from cyris.config import DigestConfig

        config = _table(
            DigestConfig, "digest", scoring_snippet_length=800, summarize_snippet_length=1200
        )
        assert config.scoring_snippet_length == 800
        assert config.summarize_snippet_length == 1200

    def test_digest_config_filter_snippet_length_custom(self):
        """DigestConfig accepts custom filter_snippet_length."""
        from cyris.config import DigestConfig

        config = _table(DigestConfig, "digest", filter_snippet_length=800)
        assert config.filter_snippet_length == 800

    def test_digest_config_filter_snippet_length_validation(self):
        """DigestConfig rejects negative filter_snippet_length."""
        from pydantic import ValidationError

        from cyris.config import DigestConfig

        with pytest.raises(ValidationError, match="filter_snippet_length"):
            _table(DigestConfig, "digest", filter_snippet_length=-1)

        with pytest.raises(ValidationError, match="filter_snippet_length"):
            _table(DigestConfig, "digest", filter_snippet_length=0)


class TestLLMProvider:
    def test_gemini_provider_reads_gemini_key(self, monkeypatch):
        """provider=gemini injects GEMINI_API_KEY instead of ANTHROPIC_API_KEY."""
        from cyris.config import LLMProviderConfig

        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "g-key")
        config = LLMProviderConfig(provider="gemini", model="")
        assert config.api_key == "g-key"

    def test_workers_ai_reads_its_own_token_and_account(self, monkeypatch):
        from cyris.config import LLMProviderConfig

        monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "ai-token")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
        config = LLMProviderConfig(provider="workers_ai", model="")
        assert config.api_key == "ai-token"
        assert config.account_id == "acct-1"

    def test_workers_ai_falls_back_to_the_embedding_token(self, monkeypatch):
        """Same 'Workers AI -> Read' permission, so an embed-compare setup needs nothing new."""
        from cyris.config import LLMProviderConfig

        monkeypatch.delenv("CLOUDFLARE_AI_TOKEN", raising=False)
        monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "embed-token")
        assert LLMProviderConfig(provider="workers_ai", model="").api_key == "embed-token"

    def test_ai_gateway_reads_its_own_token_and_account(self, monkeypatch):
        """The gateway's Run permission is not Workers AI -> Read, so CLOUDFLARE_AI_TOKEN is out."""
        from cyris.config import LLMProviderConfig

        monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "ai-token")
        monkeypatch.setenv("CLOUDFLARE_AIG_TOKEN", "aig-token")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
        config = LLMProviderConfig(provider="ai_gateway", model="")
        assert config.api_key_env_var == "CLOUDFLARE_AIG_TOKEN"
        assert (config.api_key, config.account_id) == ("aig-token", "acct-1")

    def test_ai_gateway_never_falls_back_to_another_cloudflare_token(self, monkeypatch):
        """The gateway answers 401 code 2009 to a Workers AI token."""
        from cyris.config import LLMProviderConfig

        monkeypatch.delenv("CLOUDFLARE_AIG_TOKEN", raising=False)
        monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "ai-token")
        monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "embed-token")
        assert LLMProviderConfig(provider="ai_gateway", model="").api_key == ""

    def test_ai_gateway_needs_no_provider_key(self, monkeypatch):
        """The provider's key lives in the gateway (BYOK); the three LLM keys can go."""
        from cyris.config import LLMProviderConfig

        for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("CLOUDFLARE_AIG_TOKEN", "aig-token")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
        assert LLMProviderConfig(provider="ai_gateway", model="").api_key == "aig-token"

    def test_workers_ai_never_uses_the_d1_pages_token(self, monkeypatch):
        """CLOUDFLARE_API_TOKEN carries D1 and Pages; using it here would 403 confusingly."""
        from cyris.config import LLMProviderConfig

        monkeypatch.delenv("CLOUDFLARE_AI_TOKEN", raising=False)
        monkeypatch.delenv("CLOUDFLARE_EMBEDDING_API_TOKEN", raising=False)
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "d1-pages-token")
        assert LLMProviderConfig(provider="workers_ai", model="").api_key == ""

    def test_invalid_provider_rejected(self):
        """Unknown provider values fail validation."""
        from pydantic import ValidationError

        from cyris.config import LLMProviderConfig

        with pytest.raises(ValidationError):
            LLMProviderConfig(provider="mistral", model="")

    def test_missing_gemini_key_named_in_error(self, monkeypatch):
        """validate_required_keys names GEMINI_API_KEY when provider=gemini."""
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        cfg = make_config(llm_provider={"provider": "gemini"})
        with pytest.raises(ValueError, match="GEMINI_API_KEY"):
            cfg.validate_required_keys()


class TestValidateSetting:
    """One rule per grade-D key, wherever the value comes from."""

    @pytest.mark.parametrize(
        ("key", "value", "expected"),
        [
            ("general.timezone", "Europe/Berlin", "Europe/Berlin"),
            ("general.digest_schedule", ["20:00", "08:00"], ["08:00", "20:00"]),
            ("digest.max_articles_per_digest", 400, 400),
            ("routing.score_threshold", 0, 0),
            ("digest.output_language", "x-klingon", "x-klingon"),
            ("digest.style_prompt", "", ""),
            ("llm_provider.model", "", ""),
            ("vote_similarity.model", "", ""),
            ("notify.discord_webhook_url", "", ""),
            ("digest.preference_source", "cosine", "cosine"),
            ("digest.preference_source", "clef", "clef"),
            ("notify.own_addresses", "", ""),
            (
                "notify.own_addresses",
                " a@x.example,b+c@y.example  d@z.example ",
                "a@x.example, b+c@y.example, d@z.example",
            ),
        ],
    )
    def test_an_acceptable_value_comes_back(self, key, value, expected):
        from cyris.config import validate_setting

        assert validate_setting(key, value) == expected

    @pytest.mark.parametrize(
        ("key", "value", "match"),
        [
            ("general.timezone", "Mars/Base", "Mars/Base"),
            ("general.digest_schedule", ["08:30", "20:00"], "whole hour"),
            ("digest.max_articles_per_digest", 0, None),
            ("digest.filter_snippet_length", 0, None),
            ("routing.score_threshold", 101, None),
            ("general.digest_window_hours", 169, None),
            ("general.ingest_window_days", 0, None),
            ("general.ingest_window_days", 31, None),
            ("digest.output_language", "  ", None),
            ("llm_provider.provider", None, "required"),
            ("vote_similarity.provider", "openai", None),
            ("digest.preference_source", True, "Input should be 'cosine' or 'clef'"),
            ("digest.preference_source", "embedding", "Input should be 'cosine' or 'clef'"),
            ("digest.bogus", 1, "not a settings key"),
            ("notify.own_addresses", "a@x.example, me", "not an email address: me"),
        ],
    )
    def test_an_unacceptable_value_is_refused(self, key, value, match):
        from cyris.config import validate_setting

        with pytest.raises(ValueError, match=match):
            validate_setting(key, value)

    def test_a_stored_unknown_timezone_counts_as_missing(self, tmp_path):
        cfg = _load_tmp(tmp_path, tmp_path / "nope.toml", {"general.timezone": "Mars/Base"})

        assert "general.timezone" in cfg.missing_settings
        assert "general.timezone" not in cfg.present_settings()


class TestProviderNone:
    """`provider = "none"` is a deliberate excerpt-only deployment, not a missing key."""

    LLM_KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "CLOUDFLARE_AI_TOKEN")

    def test_it_passes_the_key_check_with_no_llm_key(self, monkeypatch):
        for name in self.LLM_KEYS:
            monkeypatch.delenv(name, raising=False)
        cfg = make_config(llm_provider={"provider": "none", "model": ""})

        assert cfg.validate_required_keys() is None

    def test_it_does_not_pull_an_llm_key_into_the_config(self, monkeypatch):
        from cyris.config import LLMProviderConfig

        monkeypatch.setenv("ANTHROPIC_API_KEY", "sentinel-anthropic-key")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
        cfg = LLMProviderConfig(provider="none", model="")

        assert cfg.api_key == ""
        assert cfg.account_id == ""
        assert "sentinel-anthropic-key" not in cfg.model_dump_json()

    def test_it_names_no_key_variable(self):
        from cyris.config import LLMProviderConfig

        assert LLMProviderConfig(provider="none", model="").api_key_env_var == ""

    def test_it_is_a_valid_setting_while_empty_is_not(self):
        from cyris.config import validate_setting

        assert validate_setting("llm_provider.provider", "none") == "none"
        with pytest.raises(ValueError):
            validate_setting("llm_provider.provider", "")

    def test_a_real_provider_without_its_key_still_fails(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        cfg = make_config(llm_provider={"provider": "anthropic"})

        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
            cfg.validate_required_keys()

    def test_it_chooses_no_llm(self):
        assert LLMProviderConfig(provider="none", model="").chooses_no_llm

    @pytest.mark.parametrize(
        "provider",
        [p for p in get_args(LLMProviderConfig.model_fields["provider"].annotation) if p != "none"],
    )
    def test_every_other_provider_chooses_an_llm(self, provider):
        assert not LLMProviderConfig(provider=provider, model="").chooses_no_llm

    @pytest.mark.parametrize("provider", ["anthropic", "gemini", "openai"])
    def test_each_real_provider_without_its_key_names_its_variable(self, monkeypatch, provider):
        for name in self.LLM_KEYS:
            monkeypatch.delenv(name, raising=False)
        cfg = make_config(llm_provider={"provider": provider, "model": "", "api_key": ""})
        env = cfg.app.llm_provider.api_key_env_var

        try:
            refusal = cfg.validate_required_keys()
        except ValueError as e:
            refusal = e

        assert isinstance(refusal, ValueError) and env in str(refusal), refusal


class TestSettingsFromTheStoreOnly:
    """Every runtime setting comes from the store and nowhere else."""

    ENV_WEBHOOK = "https://discord.com/api/webhooks/1/envTOKEN"

    def _load(self, tmp_path: Path, stored: dict | None = None, body: str | None = None):
        config_file = tmp_path / "cyris.toml"
        if body is not None:
            config_file.write_text(body)
        return _load_tmp(tmp_path, config_file, stored)

    def test_no_file_means_every_key_is_missing(self, tmp_path):
        cfg = self._load(tmp_path)

        assert cfg.missing_settings == sorted(REQUIRED_KEYS)
        assert cfg.present_settings() == {}
        assert cfg.config_file_found is False

    def test_a_store_without_the_vote_order_judge_leaves_the_digest_unset(self, tmp_path):
        cfg = self._load(tmp_path, stored_settings(omit=["digest.preference_source"]))

        assert cfg.app.digest is None
        assert cfg.missing_settings == ["digest.preference_source"]

    def test_a_store_with_one_key_leaves_the_other_twenty_four_missing(self, tmp_path):
        cfg = self._load(tmp_path, {"general.timezone": "UTC"})

        assert len(cfg.missing_settings) == 24
        assert "general.timezone" not in cfg.missing_settings
        assert cfg.present_settings() == {"general.timezone": "UTC"}

    def test_the_environment_never_supplies_the_webhook(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CYRIS_DISCORD_WEBHOOK_URL", self.ENV_WEBHOOK)

        cfg = self._load(tmp_path, {"general.timezone": "UTC"})

        assert "notify.discord_webhook_url" in cfg.missing_settings
        assert "envTOKEN" not in cfg.model_dump_json()

    def test_an_empty_webhook_is_present_and_means_off(self, tmp_path):
        cfg = self._load(tmp_path, {"notify.discord_webhook_url": ""})

        assert "notify.discord_webhook_url" not in cfg.missing_settings
        assert cfg.present_settings()["notify.discord_webhook_url"] == ""

    def test_provider_none_is_a_present_value(self, tmp_path):
        cfg = self._load(tmp_path, {"llm_provider.provider": "none", "llm_provider.model": ""})

        assert "llm_provider.provider" not in cfg.missing_settings
        assert "llm_provider.model" not in cfg.missing_settings
        assert cfg.present_settings()["llm_provider.provider"] == "none"

    def test_the_shipped_example_sets_every_key(self):
        assert _load_example().missing_settings == []

    @pytest.mark.parametrize("key", REQUIRED_KEYS)
    def test_each_omitted_key_is_reported_missing(self, tmp_path, monkeypatch, key):
        monkeypatch.setenv("CYRIS_DISCORD_WEBHOOK_URL", self.ENV_WEBHOOK)

        cfg = self._load(tmp_path, stored_settings(omit=[key]))

        assert cfg.missing_settings == [key]
        assert key not in cfg.present_settings()
        assert "envTOKEN" not in cfg.model_dump_json()

    def test_the_webhook_is_read_from_the_notify_table(self, tmp_path):
        url = "https://discord.com/api/webhooks/1/tok"

        cfg = self._load(tmp_path, stored_settings(**{"notify.discord_webhook_url": url}))

        assert cfg.app.notify.discord_webhook_url == url

    def test_the_old_nested_stanza_is_not_read_as_the_webhook(self, tmp_path):
        """A config left on [general.notify] does not set the webhook: it is missing."""
        cfg = self._load(
            tmp_path,
            stored_settings(omit=["notify.discord_webhook_url"]),
            '[general.notify]\ndiscord_webhook_url = "https://discord.com/api/webhooks/1/old"\n',
        )

        assert cfg.app.notify is None
        assert "notify.discord_webhook_url" in cfg.missing_settings

    def test_general_no_longer_carries_a_notify_field(self):
        from cyris.config import GeneralConfig

        assert "notify" not in GeneralConfig.model_fields

    def test_the_shipped_example_omits_general_notify(self):
        example = Path(__file__).parent.parent / "settings.example.toml"

        assert "[general.notify]" not in example.read_text()

    def test_the_webhook_env_var_name_is_gone(self):
        with pytest.raises(ImportError):
            from cyris.config import DISCORD_WEBHOOK_ENV_VAR  # noqa: F401

    def test_a_missing_key_blanks_only_its_own_table(self, tmp_path):
        absent = next(k for k in sorted(REQUIRED_KEYS) if k.startswith("vote_similarity."))

        cfg = self._load(tmp_path, stored_settings(omit=[absent]))

        assert cfg.app.vote_similarity is None
        built = ("general", "notify", "llm_provider", "digest", "routing")
        assert [t for t in built if getattr(cfg.app, t) is None] == []


def test_the_example_sources_file_has_no_tier_key() -> None:
    example = (Path(__file__).parent.parent / "sources.example.yaml").read_text()

    assert not re.search(r"^\s*tier:", example, re.MULTILINE)  # legacy-tier


def test_the_sources_files_default_language_fills_only_auto(tmp_path: Path) -> None:
    from cyris.config import read_config_files

    sources = tmp_path / "sources.yaml"
    sources.write_text(
        "defaults:\n  language: zh-Hant\nsources:\n"
        "  - {name: A, url: 'https://a.example/rss'}\n"
        "  - {name: B, url: 'https://b.example/rss', language: auto}\n"
        "  - {name: C, url: 'https://c.example/rss', language: ar}\n",
        encoding="utf-8",
    )

    raw = read_config_files(tmp_path / "cyris.toml", sources)

    assert {n: s.language for n, s in raw.sources.items()} == {
        "A": "zh-Hant",
        "B": "zh-Hant",
        "C": "ar",
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any directory")
def test_a_directory_one_may_write_but_not_enter_cannot_take_a_file(tmp_path: Path) -> None:
    from cyris.config import can_create

    locked = tmp_path / "write-only"
    locked.mkdir()
    locked.chmod(0o200)
    try:
        assert can_create(locked / "x.sqlite3") is False
    finally:
        locked.chmod(0o700)
    assert can_create(locked / "x.sqlite3") is True
