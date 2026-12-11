"""What the hourly tick does when no vote Worker is deployed.

`docker/entrypoint.sh` runs `promote-sync` as the last command of the `run` role,
so its failure is the container's. The vote Worker is optional — a deployment
without one must not report every tick as a failure.
"""

import logging
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from cyris.adapters.store.d1 import apply_schema
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.local_d1 import LocalD1Client
from cyris.domain.models import Article, ArticleState, Lane
from cyris.entrypoints.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()


@pytest.fixture
def config_without_promote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.delenv("CYRIS_PROMOTE_WORKER_URL", raising=False)
    monkeypatch.delenv("CYRIS_PROMOTE_SYNC_TOKEN", raising=False)

    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        f"""
[general]
timezone = "Asia/Taipei"

[agent_vault]
path = "{tmp_path / "agent-vault"}"
"""
    )
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text("sources: []")
    (tmp_path / "agent-vault").mkdir()

    return config_path, sources_path


def test_no_vote_worker_is_a_shape_not_a_failure(
    config_without_promote: tuple[Path, Path],
) -> None:
    config_path, sources_path = config_without_promote

    result = runner.invoke(
        app,
        ["promote-sync", "--config", str(config_path), "--sources", str(sources_path)],
    )

    assert result.exit_code == 0
    assert "not configured" in result.output


STORED = "https://example.com/stored"


def test_a_malformed_entry_in_the_queue_does_not_stop_the_votes_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The tick's last command applies every valid vote and acknowledges the entry it skipped."""
    monkeypatch.setenv("CYRIS_PROMOTE_SYNC_TOKEN", "sync-token")
    database = tmp_path / "cyris.sqlite3"
    client = LocalD1Client(database)
    apply_schema(client)
    D1ArticleStore(client).save(
        [
            Article(
                id=1,
                title="Stored",
                url=STORED,
                content="Some text.",
                published_at=datetime.now(UTC),
                source_name="A feed",
                source_lane=Lane.READ,
            )
        ]
    )
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        f'[store]\nbackend = "sqlite"\nsqlite_path = "{database}"\n'
        '[promote]\nworker_url = "https://promote.test"\n'
    )
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text("sources: []")
    listed = MagicMock()
    listed.json.return_value = [{"url": 3, "vote": "up"}, {"url": STORED, "vote": "up"}]
    acked = MagicMock()

    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=listed),
        patch("cyris.adapters.promotions.httpx.post", return_value=acked) as post,
        caplog.at_level(logging.WARNING, logger="cyris.adapters.promotions"),
    ):
        result = runner.invoke(
            app, ["promote-sync", "--config", str(config_path), "--sources", str(sources_path)]
        )

    assert result.exit_code == 0, result.output
    assert "Synced 1 digest vote(s)." in result.output
    assert post.call_args.kwargs["json"] == {"urls": [STORED, 3]}
    [article] = D1ArticleStore(client).get_by_urls([STORED])
    assert article.state == ArticleState.ACCEPTED
    assert "Skipped 1 malformed promotion(s)" in caplog.text
