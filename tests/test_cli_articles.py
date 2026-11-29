"""Tests for CLI articles commands."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import seed_d1_settings, seeded_sqlite
from typer.testing import CliRunner

from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.domain.models import Article, ArticleState, Lane
from cyris.entrypoints.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()


@pytest.fixture
def setup_store(tmp_path: Path) -> tuple[Path, Path, Path, D1ArticleStore]:
    """Create a store with test articles and a minimal config."""
    # Create config files
    state = tmp_path / "state.sqlite3"
    toml_content = f'''
[obsidian]
user_vault_path = "{tmp_path / "vault"}"
digest_folder = "Digests"

[agent_vault]
path = "{tmp_path / "agent-vault"}"

[store]
sqlite_path = "{state}"
'''
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(toml_content)
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text("sources: []")

    # Create directories
    (tmp_path / "vault").mkdir()
    (tmp_path / "agent-vault").mkdir()

    # Create store with articles
    store = D1ArticleStore(seeded_sqlite(state))
    now = datetime.now(UTC)
    articles = [
        Article(
            id=1,
            title="Pending Article",
            url="https://example.com/1",
            content="Content 1",
            published_at=now,
            source_name="Source A",
            source_lane=Lane.SKIM,
        ),
        Article(
            id=2,
            title="Another Pending",
            url="https://example.com/2",
            content="Content 2",
            published_at=now,
            source_name="Source B",
            source_lane=Lane.READ,
        ),
    ]
    store.save(articles, now=now)

    return tmp_path, config_path, sources_path, store


def test_articles_list_pending(setup_store: tuple[Path, Path, Path, D1ArticleStore]) -> None:
    """Test articles list with pending state filter."""
    tmp_path, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "list",
            "--state",
            "pending",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    assert "Pending Article" in result.stdout or "PENDING" in result.stdout


def test_articles_list_json(setup_store: tuple[Path, Path, Path, D1ArticleStore]) -> None:
    """Test articles list with JSON format."""
    tmp_path, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "list",
            "--format",
            "json",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert isinstance(data, list)


def test_articles_list_urls(setup_store: tuple[Path, Path, Path, D1ArticleStore]) -> None:
    """Test articles list with URLs format."""
    tmp_path, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "list",
            "--format",
            "urls",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    lines = [line for line in result.stdout.strip().split("\n") if line.startswith("http")]
    assert len(lines) == 2


def _at_run_time(text: str) -> str:
    """`text` built at run time, as argv hands it over: equal, not the same object."""
    return "".join(list(text))


def _listed(config_path: Path, sources_path: Path, *args: str):
    paths = ["--config", str(config_path), "--sources", str(sources_path)]
    return runner.invoke(app, ["articles", "list", *args, *paths])


def test_a_listed_state_is_the_only_state_listed(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    _tmp_path, config_path, sources_path, store = setup_store
    store.update_article_state("https://example.com/2", ArticleState.ACCEPTED)

    def urls(*state: str) -> set[str]:
        result = _listed(config_path, sources_path, "--format", "urls", *state)
        assert result.exit_code == 0, result.output
        return set(result.stdout.split())

    assert urls() == {"https://example.com/1"}
    assert urls("--state", _at_run_time("pending")) == {"https://example.com/1"}
    assert urls("--state", _at_run_time("accepted")) == {"https://example.com/2"}
    assert urls("--state", _at_run_time("all")) == {
        "https://example.com/1",
        "https://example.com/2",
    }


def test_a_typed_format_is_the_format_printed(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    _tmp_path, config_path, sources_path, _store = setup_store

    as_json = _listed(config_path, sources_path, "--format", _at_run_time("json"))
    as_urls = _listed(config_path, sources_path, "--format", _at_run_time("urls"))

    assert as_json.stdout.lstrip().startswith("["), as_json.stdout
    assert {a["url"] for a in json.loads(as_json.stdout)} == {
        "https://example.com/1",
        "https://example.com/2",
    }
    assert sorted(as_urls.stdout.split()) == ["https://example.com/1", "https://example.com/2"]


def test_a_long_title_is_listed_in_the_table(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    _tmp_path, config_path, sources_path, store = setup_store
    # Far longer than a table row shows; the row's width is not this test's to pin.
    title = "A headline that runs on " + "and on " * 40
    store.save(
        [
            Article(
                id=3,
                title=title,
                url="https://example.com/3",
                content="c",
                published_at=datetime.now(UTC),
                source_name="Source A",
                source_lane=Lane.READ,
            )
        ]
    )

    result = _listed(config_path, sources_path)

    assert result.exit_code == 0, result.output
    assert "A headline that runs on" in result.stdout


def test_articles_accept_without_vault(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    """Test accepting articles without vault_path configured."""
    tmp_path, config_path, sources_path, store = setup_store
    # Create config without vault_path
    toml_content = f'''
[obsidian]
digest_folder = "Digests"

[agent_vault]
path = "{tmp_path / "agent-vault"}"

[store]
sqlite_path = "{tmp_path / "state.sqlite3"}"
'''
    config_path.write_text(toml_content)

    result = runner.invoke(
        app,
        [
            "articles",
            "accept",
            "https://example.com/1",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    assert "Accepted 1" in result.stdout
    assert "Exported" not in result.stdout
    # Verify state still updated
    articles = store.get_by_urls(["https://example.com/1"])
    assert len(articles) == 1
    assert articles[0].state == ArticleState.ACCEPTED


def test_articles_accept_not_in_store(setup_store: tuple[Path, Path, Path, D1ArticleStore]) -> None:
    """Test accepting article URL not in store."""
    tmp_path, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "accept",
            "https://example.com/nonexistent",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    assert "Accepted 0" in result.stdout
    assert "Exported" not in result.stdout


def test_articles_reject_defaults_to_not_interested(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    """Rejecting without a reason records the canonical default and triage time."""
    _, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "reject",
            "https://example.com/1",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )

    assert result.exit_code == 0
    rejected = store.list_articles(state=ArticleState.REJECTED)
    assert rejected[0].rejection_reason == "not_interested"
    assert rejected[0].triaged_at is not None


def test_articles_reject_accepts_free_text_reason(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    """An explicit free-text rejection reason is preserved."""
    _, config_path, sources_path, store = setup_store
    result = runner.invoke(
        app,
        [
            "articles",
            "reject",
            "https://example.com/1",
            "--reason",
            "duplicate coverage",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )

    assert result.exit_code == 0
    rejected = store.list_articles(state=ArticleState.REJECTED)
    assert rejected[0].rejection_reason == "duplicate coverage"


def test_articles_clean(setup_store: tuple[Path, Path, Path, D1ArticleStore]) -> None:
    """Test cleaning old rejected articles."""
    tmp_path, config_path, sources_path, store = setup_store
    store.update_article_state("https://example.com/1", ArticleState.REJECTED, reason="x")
    result = runner.invoke(
        app,
        [
            "articles",
            "clean",
            "--confirm",
            "--older-than",
            "0",
            "--config",
            str(config_path),
            "--sources",
            str(sources_path),
        ],
    )
    assert result.exit_code == 0
    assert "1" in result.stdout or "Deleted" in result.stdout


def test_articles_clean_asks_before_it_deletes(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
) -> None:
    _tmp_path, config_path, sources_path, store = setup_store
    store.update_article_state("https://example.com/1", ArticleState.REJECTED, reason="x")

    result = runner.invoke(
        app,
        ["articles", "clean", "--older-than", "0",
         "--config", str(config_path), "--sources", str(sources_path)],
        input="n\n",
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert [a.url for a in store.list_articles(state=ArticleState.REJECTED)] == [
        "https://example.com/1"
    ]


def test_articles_score_persists_tags_when_d1_available(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`articles score` wires persist_tags like run_digest: paid-for tags land in D1."""
    from fakes import FakeLLM, SqliteD1

    import cyris.bootstrap as bootstrap

    _tmp_path, config_path, sources_path, _store = setup_store

    db = SqliteD1()
    seed_d1_settings(db)
    now = datetime.now(UTC)
    D1ArticleStore(db).save(
        [
            Article(
                id=1,
                title="Scorable Article",
                url="https://example.com/scorable",
                content="Content",
                published_at=now,
                source_name="Source A",
                source_lane=Lane.READ,
            )
        ],
        now=now,
    )
    llm = FakeLLM(
        json.dumps({"scores": [{"id": 0, "score": 80, "language": "en", "tags": ["AI Policy"]}]})
    )
    monkeypatch.setattr(bootstrap, "build_d1_client", lambda cfg: db)
    monkeypatch.setattr(bootstrap, "build_llm", lambda cfg: llm)

    result = runner.invoke(
        app,
        ["articles", "score", "--config", str(config_path), "--sources", str(sources_path)],
    )

    assert result.exit_code == 0, result.stdout
    assert db.query("SELECT name FROM tags").rows == [{"name": "ai policy"}]
    assert db.query("SELECT COUNT(*) AS n FROM article_tags").rows == [{"n": 1}]


def test_articles_score_takes_only_pending_articles_unless_forced(
    setup_store: tuple[Path, Path, Path, D1ArticleStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fakes import FakeLLM, SqliteD1

    import cyris.bootstrap as bootstrap

    _tmp_path, config_path, sources_path, _store = setup_store
    db = SqliteD1()
    seed_d1_settings(db)
    now = datetime.now(UTC)
    store = D1ArticleStore(db)
    store.save(
        [
            Article(
                id=n,
                title=f"{state.value} story",
                url=f"https://example.com/{state.value}",
                content="Content",
                published_at=now,
                source_name="Source A",
                source_lane=Lane.READ,
            )
            for n, state in enumerate([ArticleState.PENDING, ArticleState.ACCEPTED])
        ],
        now=now,
    )
    store.update_article_state("https://example.com/accepted", ArticleState.ACCEPTED)
    monkeypatch.setattr(bootstrap, "build_d1_client", lambda cfg: db)

    def scored(*force: str) -> str:
        llm = FakeLLM(json.dumps({"scores": [{"id": 0, "score": 80, "language": "en"}]}))
        monkeypatch.setattr(bootstrap, "build_llm", lambda cfg: llm)
        paths = ["--config", str(config_path), "--sources", str(sources_path)]
        result = runner.invoke(app, ["articles", "score", *force, *paths])
        assert result.exit_code == 0, result.output
        return "\n".join(call["prompt"] for call in llm.calls)

    unforced = scored()
    forced = scored("--force")

    assert "pending story" in unforced and "accepted story" not in unforced
    assert "pending story" in forced and "accepted story" in forced
