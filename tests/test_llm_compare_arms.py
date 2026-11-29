"""`cyris llm-compare --arm provider:model` — what it accepts and how it refuses."""

import ast
from dataclasses import fields
from pathlib import Path

import pytest
import typer

from cyris.adapters.anthropic_client import AnthropicClient
from cyris.adapters.workers_ai_client import WorkersAIClient
from cyris.bootstrap import Deps
from cyris.entrypoints.cli import _build_arm

pytestmark = pytest.mark.integration


def test_builds_an_arm_from_provider_and_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    label, llm = _build_arm("anthropic:claude-haiku-4-5", "default")

    assert isinstance(llm, AnthropicClient)
    assert label == "anthropic:claude-haiku-4-5"


def test_an_omitted_model_means_the_provider_default(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    label, llm = _build_arm("anthropic", "default")

    assert llm.model == "claude-haiku-5-5"
    assert label == "anthropic:claude-haiku-5-5"  # the label names what actually ran


def test_a_workers_ai_arm_picks_up_the_cloudflare_environment(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "t")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")

    _, llm = _build_arm("workers_ai:@cf/openai/gpt-oss-120b", "default")

    assert isinstance(llm, WorkersAIClient)


def test_an_unknown_provider_is_refused_by_name():
    with pytest.raises(typer.BadParameter, match="unknown provider 'openaii'"):
        _build_arm("openaii:gpt-5.6-luna", "default")


def test_a_missing_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(typer.BadParameter, match="ANTHROPIC_API_KEY is empty"):
        _build_arm("anthropic:claude-haiku-4-5", "default")


def test_workers_ai_with_a_token_but_no_account_says_which_one(monkeypatch):
    """Naming the key here would send the reader to look at a variable that is fine."""
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "t")
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)

    with pytest.raises(typer.BadParameter, match="CLOUDFLARE_ACCOUNT_ID is empty"):
        _build_arm("workers_ai:@cf/openai/gpt-oss-120b", "default")


def test_ai_gateway_with_a_token_but_no_account_says_which_one(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_AIG_TOKEN", "t")
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)

    with pytest.raises(typer.BadParameter, match="CLOUDFLARE_ACCOUNT_ID is empty"):
        _build_arm("ai_gateway:google/gemini-3.8-flash", "default")


def _deps_attrs(source: str) -> set[str]:
    tree = ast.parse(source)
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "deps"
    }


def test_the_cli_only_reads_fields_that_exist_on_deps():
    """`deps.writer.render` survived the vault's deletion for four days.

    Nothing referenced it in a test — `tests/test_compare.py` injects its own
    `render`, so every test passed while `cyris llm-compare` raised
    AttributeError before its first arm ran. A rename is the whole failure mode,
    so the check is structural: every `deps.<name>` in the CLI must be a field
    on the container the composition root actually returns.
    """
    known = {f.name for f in fields(Deps)}

    read = _deps_attrs(Path("src/cyris/entrypoints/cli.py").read_text())

    assert read <= known, f"not on Deps: {sorted(read - known)}"


def test_a_field_that_no_longer_exists_is_named():
    known = {f.name for f in fields(Deps)}

    read = _deps_attrs("rows = compare(render=deps.writer.render)\n")

    assert sorted(read - known) == ["writer"]


def test_a_none_arm_is_refused_as_no_model():
    with pytest.raises(typer.BadParameter, match="none is not a model to compare"):
        _build_arm("none:", "default")


def test_the_cli_exits_2_on_a_none_arm(tmp_path, monkeypatch, d1):
    from fakes import seed_d1_settings
    from typer.testing import CliRunner

    from cyris.adapters.store.source_store import D1SourceStore
    from cyris.domain.models import SourceConfig
    from cyris.entrypoints.cli import app

    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    seed_d1_settings(d1, **{"llm_provider.provider": "anthropic"})
    D1SourceStore(d1).upsert(SourceConfig(name="Feed", url="https://a.test/feed"))
    config = tmp_path / "cyris.toml"
    config.write_text(
        f'[html_output]\nenabled = true\n[agent_vault]\npath = "{tmp_path / "vault"}"\n'
    )

    sources = tmp_path / "sources.yaml"

    result = CliRunner().invoke(
        app,
        [
            "llm-compare",
            "--arm",
            "none:",
            "--config",
            str(config),
            "--sources",
            str(sources),
        ],
    )

    assert result.exit_code == 2
    # The refusal is drawn in a box that wraps at the terminal's width.
    assert "none is not a model to compare" in " ".join(result.output.replace("│", " ").split())


def test_the_cli_compares_the_articles_stored_in_its_window(tmp_path, monkeypatch, d1):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from fakes import seed_d1_settings
    from typer.testing import CliRunner

    from cyris.adapters.store.d1_store import D1ArticleStore
    from cyris.adapters.store.source_store import D1SourceStore
    from cyris.domain.models import Article, Lane, SourceConfig
    from cyris.entrypoints.cli import app

    seed_d1_settings(d1, **{"llm_provider.provider": "openai"})
    D1SourceStore(d1).upsert(SourceConfig(name="Feed", url="https://a.test/feed"))
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    D1ArticleStore(d1).save(
        [
            Article(
                id=1,
                title="In the window",
                url="https://a.test/1",
                content="c",
                published_at=an_hour_ago,
                source_name="Feed",
                source_lane=Lane.READ,
            )
        ],
        now=an_hour_ago,
    )
    monkeypatch.setattr(
        "cyris.bootstrap.build_llm", lambda cfg: SimpleNamespace(model=cfg.model or "stub")
    )
    compared: list = []
    monkeypatch.setattr(
        "cyris.diagnostics.compare.compare_llms",
        lambda arms, articles, *a, **k: compared.append(articles) or [],
    )
    config = tmp_path / "cyris.toml"
    config.write_text(
        f'[html_output]\nenabled = true\n[agent_vault]\npath = "{tmp_path / "vault"}"\n'
    )

    result = CliRunner().invoke(
        app,
        ["llm-compare", "--arm", "anthropic:claude-x", "--config", str(config),
         "--sources", str(tmp_path / "sources.yaml")],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert [[a.url for a in articles] for articles in compared] == [["https://a.test/1"]]
