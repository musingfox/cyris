"""`--dry-run` previews the run; it must not consume what the run consumes.

Skipping the writes inside `run_digest` is not enough. Two edges wired in
`bootstrap` take rather than read — the newsletter queue deletes what it hands
over, and a vote sync stamps human verdicts in the store before draining its own
queue. A preview that touched either would destroy state no later run can
rebuild, which is the opposite of previewing.
"""

from pathlib import Path

import pytest
from fakes import TEST_SETTINGS, load_files

from cyris.bootstrap import build_deps

pytestmark = pytest.mark.integration

CONFIG = """
[agent_vault]
path = "{vault}"

[newsletter]
worker_url = "https://newsletter.test"

[promote]
worker_url = "https://promote.test"
"""

SOURCES = """
sources:
  - name: "A"
    url: "https://a.test/feed"
"""


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("CYRIS_WORKER_TOKEN", "tok")
    monkeypatch.setenv("CYRIS_PROMOTE_SYNC_TOKEN", "promote-tok")
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(CONFIG.format(vault=tmp_path), encoding="utf-8")
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(SOURCES, encoding="utf-8")
    return load_files(config_path, sources_path, TEST_SETTINGS)


def _newsletter_source(deps):
    return next(s for s in deps.fetch_sources if type(s).__name__ == "CloudflareNewsletterSource")


def test_a_run_acks_the_newsletter_queue(cfg) -> None:
    assert _newsletter_source(build_deps(cfg))._ack_enabled is True


def test_the_run_acks_the_newsletter_queue_through_the_source_it_pulled(cfg) -> None:
    deps = build_deps(cfg)
    assert deps.ack_newsletters == _newsletter_source(deps).ack_processed


def test_a_newsletter_worker_without_its_token_is_not_pulled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.delenv("CYRIS_WORKER_TOKEN", raising=False)
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(CONFIG.format(vault=tmp_path), encoding="utf-8")
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(SOURCES, encoding="utf-8")

    deps = build_deps(load_files(config_path, sources_path, TEST_SETTINGS))

    assert [s for s in deps.fetch_sources if type(s).__name__ == "CloudflareNewsletterSource"] == []
    assert deps.ack_newsletters is None


def test_a_preview_leaves_the_newsletter_queue_alone(cfg) -> None:
    assert _newsletter_source(build_deps(cfg, dry_run=True))._ack_enabled is False


def test_a_run_may_create_newsletter_sources(cfg) -> None:
    assert _newsletter_source(build_deps(cfg))._create_source is not None


def test_a_preview_creates_no_newsletter_source(cfg) -> None:
    assert _newsletter_source(build_deps(cfg, dry_run=True))._create_source is None


def test_a_preview_still_fetches_newsletters(cfg) -> None:
    """Not by dropping the source: what the preview shows must be what the run
    would digest, and email-only sources are half of some windows."""
    names = [type(s).__name__ for s in build_deps(cfg, dry_run=True).fetch_sources]

    assert "CloudflareNewsletterSource" in names


@pytest.mark.parametrize(("table", "expected"), [("", False), ("recipient_links = true\n", True)])
def test_the_newsletter_source_takes_recipient_links_from_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: str, expected: bool
) -> None:
    monkeypatch.setenv("CYRIS_WORKER_TOKEN", "tok")
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        CONFIG.format(vault=tmp_path).replace("[promote]", f"{table}\n[promote]"), encoding="utf-8"
    )
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(SOURCES, encoding="utf-8")

    source = _newsletter_source(build_deps(load_files(config_path, sources_path, TEST_SETTINGS)))

    assert source.recipient_links is expected


def test_the_newsletter_source_knows_the_readers_addresses_from_both_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Beside the preview's rules: the one other thing `build_deps` hands this source."""
    monkeypatch.setenv("CYRIS_WORKER_TOKEN", "tok")
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(CONFIG.format(vault=tmp_path), encoding="utf-8")
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(SOURCES, encoding="utf-8")
    settings = {
        **TEST_SETTINGS,
        "notify.email_to": "Me@Mail.example",
        "notify.own_addresses": "me+x@work.example, alt@home.example",
    }

    source = _newsletter_source(build_deps(load_files(config_path, sources_path, settings)))

    assert source._own == {"me@mail.example", "me@work.example", "alt@home.example"}


def test_the_digest_marks_what_the_newsletter_source_read_from_a_forward(
    cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cfg.app.html_output, "enabled", True)
    deps = build_deps(cfg)
    source = _newsletter_source(deps)
    source.forwarded.add("newsletter:1")

    assert deps.html_writer.forwarded_urls() == {"newsletter:1"}


def test_a_run_syncs_votes(cfg) -> None:
    assert build_deps(cfg).sync_promotions is not None


def test_a_preview_does_not_sync_votes(cfg) -> None:
    """`sync_promotions` accepts, rejects and stamps `triaged_at` before acking —
    every one of those a human decision the pipeline may not invent."""
    assert build_deps(cfg, dry_run=True).sync_promotions is None
