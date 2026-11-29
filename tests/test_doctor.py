"""`cyris doctor` — the checks, and what each verdict tells the reader to do."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import respx
from aiohttp import web
from fakes import make_config, seed_d1_settings

from cyris.adapters.gemini_client import GeminiAPIError
from cyris.bootstrap import build_store, load_effective_config
from cyris.config import REQUIRED_KEYS, Config, LLMProviderConfig
from cyris.diagnostics import doctor
from cyris.domain.models import Lane, SourceConfig

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any D1 a check reaches for is local sqlite, never the real API.

    Without this the backend="d1" cases hit api.cloudflare.com with a bogus
    token and pay the client's full retry backoff for it.

    Patch the name, never `D1Client.__new__`: the class does not define one, so
    monkeypatch's undo writes `object.__new__` onto it as a real attribute, and
    from then on constructing a `D1Client` with keywords raises "object.__new__()
    takes exactly one argument" — in whichever unrelated test happens to run next.
    """
    from fakes import SqliteD1

    db = SqliteD1()
    monkeypatch.setattr("cyris.adapters.store.d1.D1Client", lambda **_kw: db)
    return db


def _config(tmp_path: Path, **app_kwargs) -> Config:
    cfg = make_config(
        sources={"Feed": SourceConfig(name="Feed", url="https://a.test/feed", lane=Lane.SKIM)},
        **app_kwargs,
    )
    cfg.app.agent_vault.path = tmp_path / "agent-vault"
    # A setup with neither sink is its own failure (`digest output`), and every
    # test here is about something else.
    cfg.app.html_output.enabled = True
    return cfg


def _by_name(checks: list[doctor.Check], name: str) -> doctor.Check:
    return next(c for c in checks if c.name.startswith(name))


_MARKS = {"✓": "ok", "!": "warn", "✗": "fail", "–": "skip"}


def _reported(cfg: Config, monkeypatch) -> dict[str, str]:
    """Each check `cyris doctor` prints for `cfg`, name → status, as the reader sees it."""
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    monkeypatch.setattr("cyris.bootstrap.load_effective_config", lambda *a, **k: cfg)
    result = CliRunner().invoke(app, ["doctor"])
    statuses = {}
    for line in result.stdout.splitlines():
        mark, _, rest = line.partition(" ")
        if mark in _MARKS:
            statuses[rest.split(" — ")[0]] = _MARKS[mark]
    return statuses


async def test_a_clean_local_setup_has_no_failures(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    cfg = _config(tmp_path, llm_provider={"provider": "anthropic"})

    checks = await doctor.run_checks(cfg)

    assert [c for c in checks if c.status == "fail"] == []


async def test_the_vault_check_is_gone_on_d1_and_creates_no_directory(tmp_path: Path) -> None:
    """The probe used to mkdir the very directory it asked about."""
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    cfg.app.agent_vault.path = tmp_path / "never-created"

    checks = await doctor.run_checks(cfg)

    assert [c for c in checks if c.name == "agent vault"] == []
    assert not (tmp_path / "never-created").exists()


def _sqlite_config(tmp_path: Path) -> Config:
    cfg = _config(tmp_path, store={"backend": "sqlite"})
    cfg.app.store.sqlite_path = tmp_path / "state" / "cyris.sqlite3"
    return cfg


async def test_a_sqlite_store_is_named_with_its_path_and_asks_cloudflare_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    """A local install has no Cloudflare account: any REST call here is a request it cannot make."""
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    cfg = _sqlite_config(tmp_path)
    build_store(cfg)

    with respx.mock:
        anything = respx.route().respond(500)
        checks = await doctor.run_checks(cfg)

    assert anything.call_count == 0
    store = _by_name(checks, "article store")
    assert store.name == "article store (sqlite)"
    assert f"at {cfg.app.store.sqlite_path}" in store.detail
    assert "sqlite_path" in store.fix
    assert _by_name(checks, "store wiring").status == "ok"
    assert _by_name(checks, "settings").detail == "all 27 set in the SQLite store"
    # The file exists, so the check reads it rather than skipping; `TestFeedHealth` has the rows.
    assert _by_name(checks, "feed health").status != "skip"
    # Its pages are still files in the vault, so the vault is still probed.
    assert _by_name(checks, "agent vault").status == "ok"


async def test_a_sqlite_store_that_is_not_there_is_reported_and_left_uncreated(
    tmp_path: Path,
) -> None:
    cfg = _sqlite_config(tmp_path)
    cfg.app.agent_vault.path = tmp_path / "agent-vault"

    with respx.mock:
        anything = respx.route().respond(500)
        checks = await doctor.run_checks(cfg, deployment_url="")

    assert anything.call_count == 0
    store = _by_name(checks, "article store")
    assert store.status == "warn"
    assert f"not created yet at {cfg.app.store.sqlite_path}" in store.detail
    assert "first boot" in store.fix
    assert "sqlite_path" in store.fix
    assert _by_name(checks, "store wiring").status == "skip"
    assert _by_name(checks, "agent vault").status == "ok"
    assert list(tmp_path.iterdir()) == []


async def test_a_vault_that_could_not_be_created_fails(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("a file where a directory should be")
    cfg = _sqlite_config(tmp_path)
    cfg.app.agent_vault.path = tmp_path / "file" / "agent-vault"

    assert _by_name(await doctor.run_checks(cfg), "agent vault").status == "fail"


def test_an_existing_writable_vault_is_reported_ok(tmp_path: Path, monkeypatch) -> None:
    cfg = _sqlite_config(tmp_path)
    cfg.app.agent_vault.path.mkdir()

    assert _reported(cfg, monkeypatch).get("agent vault") == "ok"
    assert list(cfg.app.agent_vault.path.iterdir()) == []


async def test_an_unopenable_sqlite_file_fails_naming_the_path(tmp_path: Path) -> None:
    cfg = _sqlite_config(tmp_path)
    cfg.app.store.sqlite_path.parent.parent.mkdir(parents=True, exist_ok=True)
    cfg.app.store.sqlite_path.parent.write_text("a file where the directory should be")

    check = _by_name(await doctor.run_checks(cfg), "article store")

    assert check.status == "fail"
    assert str(cfg.app.store.sqlite_path) in check.detail
    assert check.fix == "Check [store] sqlite_path names a file this user can write."


def test_an_empty_d1_sources_table_waits_with_the_push_hint(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    cfg.sources = {}

    check = doctor._check_sources(cfg)

    assert check.status == "warn"
    assert check.detail == "none in D1 yet — waiting for onboarding"
    assert check.fix == "Add one on /settings, or run `cyris sources push`."
    assert "bundled" not in check.detail


def test_d1_sources_are_counted_as_from_d1(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    feeds = [SourceConfig(name=f"F{i}", url=f"https://a.test/{i}") for i in range(50)]
    mail = [
        SourceConfig(name=f"M{i}", type="newsletter", email_match=f"from:m{i}@a.test")
        for i in range(2)
    ]
    cfg.sources = {s.name: s for s in feeds + mail}

    check = doctor._check_sources(cfg)

    assert check.status == "ok"
    assert check.detail.startswith("50 RSS, 2 email-only, ")
    assert check.detail.endswith(" — from D1")


async def test_the_sources_check_names_where_they_came_from(tmp_path: Path) -> None:
    cfg = _config(tmp_path, store={"backend": "sqlite"})

    check = _by_name(await doctor.run_checks(cfg), "sources")

    assert check.detail.endswith("— from the SQLite store")


async def test_a_feed_without_a_url_is_no_usable_source(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.sources = {"Feed": SourceConfig(name="Feed", url=None)}

    check = _by_name(await doctor.run_checks(cfg), "sources")

    assert (check.status, check.detail) == ("fail", "no usable sources")


async def test_an_email_only_deployment_has_usable_sources(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.sources = {
        "Letter": SourceConfig(name="Letter", type="newsletter", email_match="news@letter.test")
    }

    assert _by_name(await doctor.run_checks(cfg), "sources").status == "ok"


async def test_no_sources_is_not_a_failure_but_a_wait(tmp_path: Path) -> None:
    """An empty list is a deployment waiting for onboarding, so `doctor` exits 0."""
    cfg = _config(tmp_path, store={"backend": "sqlite"})
    cfg.sources = {}

    check = _by_name(await doctor.run_checks(cfg), "sources")

    assert check.status == "warn"
    assert check.detail == "none in the SQLite store yet — waiting for onboarding"


async def test_a_provider_without_its_key_names_the_variable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    cfg = _config(tmp_path, llm_provider={"provider": "gemini"})

    check = _by_name(await doctor.run_checks(cfg), "llm provider")

    assert check.status == "fail"
    assert "GEMINI_API_KEY" in check.fix


async def test_workers_ai_without_an_account_id_fails(tmp_path: Path, monkeypatch) -> None:
    """A token alone is not enough: the Workers AI REST path is per-account."""
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "ai-token")
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    cfg = _config(tmp_path, llm_provider={"provider": "workers_ai"})

    check = _by_name(await doctor.run_checks(cfg), "llm provider")

    assert check.status == "fail"
    assert "CLOUDFLARE_ACCOUNT_ID" in check.fix


def test_a_missing_provider_defers_to_the_settings_check(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.missing_settings = ["llm_provider.provider"]

    assert doctor._check_llm(cfg) == doctor.Check("llm provider", "skip", "not set — see settings")


def test_a_missing_model_defers_to_the_settings_check(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    cfg = _config(tmp_path, llm_provider={"provider": "gemini"})
    cfg.missing_settings = ["llm_provider.model"]

    assert doctor._check_llm(cfg) == doctor.Check("llm provider", "skip", "not set — see settings")


async def test_vote_similarity_is_ok_for_any_embedding_model(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    vote = cfg.app.vote_similarity
    vote.enabled, vote.provider, vote.model = True, "gemini", "other-embedding"

    check = _by_name(await doctor.run_checks(cfg), "vote similarity")

    assert check == doctor.Check("vote similarity", "ok", "gemini · other-embedding")


async def test_a_leftover_threshold_warns_that_it_is_ignored(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    vote = cfg.app.vote_similarity
    vote.enabled, vote.provider, vote.threshold = True, "gemini", 0.9

    check = _by_name(await doctor.run_checks(cfg), "vote similarity")

    assert check.status == "warn"
    assert "ignored" in check.detail
    assert "ADR-0017" in check.detail
    assert "0.9" in check.detail


async def test_a_leftover_threshold_warns_even_with_the_feature_off(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.vote_similarity.threshold = 0.9

    assert _by_name(await doctor.run_checks(cfg), "vote similarity").status == "warn"


async def test_the_feature_off_without_a_threshold_is_skipped(tmp_path: Path) -> None:
    cfg = _config(tmp_path)

    assert _by_name(await doctor.run_checks(cfg), "vote similarity") == doctor.Check(
        "vote similarity", "skip", "off"
    )


async def test_no_vote_similarity_detail_mentions_a_cutoff_value(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.vote_similarity.enabled = True

    detail = _by_name(await doctor.run_checks(cfg), "vote similarity").detail

    assert " at 0." not in detail
    assert "no calibrated threshold" not in detail


_LLM_KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "CLOUDFLARE_AI_TOKEN")


def test_provider_none_is_reported_as_a_choice(tmp_path: Path, monkeypatch) -> None:
    """Plain excerpts by choice must not read as a broken deployment."""
    for key in _LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    cfg = _config(tmp_path, llm_provider={"provider": "none", "model": ""})

    assert doctor._check_llm(cfg) == doctor.Check(
        "llm provider", "ok", "none — digests list plain excerpts, by choice"
    )


@pytest.mark.parametrize("backend", ["sqlite", "d1"])
def test_a_missing_key_offers_provider_none_on_the_settings_page(
    tmp_path: Path, monkeypatch, backend: str
) -> None:
    for key in _LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    cfg = _config(tmp_path, llm_provider={"provider": "gemini", "model": "m"})
    cfg.app.store.backend = backend

    check = doctor._check_llm(cfg)

    assert check.status == "fail"
    assert check.fix == (
        'Put GEMINI_API_KEY in .env. Or set the provider to "none" on /settings '
        "for plain-excerpt digests."
    )


def test_doctor_on_a_none_provider_config_passes_the_llm_check(tmp_path: Path, monkeypatch) -> None:
    from fakes import seeded_sqlite
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    for key in _LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("CYRIS_STORE_BACKEND", raising=False)
    state = tmp_path / "state.sqlite3"
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        f'[agent_vault]\npath = "{tmp_path / "vault"}"\n\n[store]\nsqlite_path = "{state}"\n'
    )
    seeded_sqlite(state, **{"llm_provider.provider": "none"})

    result = CliRunner().invoke(
        app, ["doctor", "--config", str(config_path), "--sources", str(tmp_path / "s.yaml")]
    )

    assert "✓ llm provider — none" in result.stdout
    assert "✗ llm provider" not in result.stdout


async def test_llm_probe_exposes_structured_gemini_error_details(monkeypatch) -> None:
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com")
    response = httpx.Response(400, request=request)

    class FakeLLM:
        model = "gemini-2.5-flash"

        async def complete(self, prompt, *, max_tokens):
            raise GeminiAPIError(
                code=400,
                status="INVALID_ARGUMENT",
                message=f"The model is invalid; {doctor.LLM_PROBE_PROMPT}. Keep this context.",
                request=request,
                response=response,
            )

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: FakeLLM())
    cfg = LLMProviderConfig(provider="gemini", model="", api_key="key")

    check = await doctor.probe_llm(cfg)

    assert check.status == "fail"
    assert doctor.LLM_PROBE_PROMPT not in check.detail
    assert "[probe text redacted]" in check.detail
    assert "code=400" in check.detail
    assert "status=INVALID_ARGUMENT" in check.detail
    assert "The model is invalid;" in check.detail
    assert "Keep this context." in check.detail


async def test_an_unwired_rss_buffer_warns_with_the_measured_cost(tmp_path: Path) -> None:
    check = _by_name(await doctor.run_checks(_config(tmp_path)), "rss buffer")

    assert check.status == "warn"
    assert "95 of the 179" in check.fix


async def test_the_rss_hint_does_not_tell_a_reader_to_add_a_second_hourly_ingest(
    tmp_path: Path,
) -> None:
    """The server ticks unless --no-schedule, as supercronic does, so a cron line doubles it."""
    check = _by_name(await doctor.run_checks(_config(tmp_path)), "rss buffer")

    assert "--no-schedule" in check.fix
    assert "supercronic" in check.fix
    assert "Run `cyris ingest` hourly" not in check.fix


@pytest.mark.parametrize(
    ("url", "token", "probed"),
    [
        ("https://w.test", "worker-token", True),
        ("https://w.test", "", False),
        ("", "worker-token", False),
    ],
    ids=["both", "url-only", "token-only"],
)
async def test_a_worker_is_probed_only_with_both_its_url_and_token(
    tmp_path: Path, url: str, token: str, probed: bool
) -> None:
    """As the run wires them: a Worker missing either half is not configured, and not asked."""
    cfg = _config(tmp_path)
    for table in (cfg.app.rss, cfg.app.newsletter, cfg.app.promote):
        table.worker_url, table.token = url, token

    with respx.mock:
        stats = respx.get("https://w.test/stats").respond(200, json={})
        letters = respx.get("https://w.test/newsletters").respond(200, json=[])
        other = respx.route().respond(500)
        checks = await doctor.run_checks(cfg)

    statuses = {
        name: _by_name(checks, name).status
        for name in ("rss buffer", "newsletter worker", "promote worker")
    }
    if probed:
        assert statuses == {"rss buffer": "ok", "newsletter worker": "ok", "promote worker": "ok"}
    else:
        assert statuses == {
            "rss buffer": "warn",
            "newsletter worker": "skip",
            "promote worker": "skip",
        }
    assert (stats.call_count, letters.call_count) == ((1, 1) if probed else (0, 0))
    assert other.call_count == 0


async def test_a_working_account_token_is_not_called_invalid(tmp_path: Path, monkeypatch) -> None:
    """The bug this replaced: /user/tokens/verify rejects account-owned tokens,
    so doctor called a token invalid three lines under a check that had just
    used it successfully."""
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "account-owned")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setattr(
        "cyris.adapters.cloudflare.check_pages_access",
        lambda *_a: (True, "can publish to cyris-digest"),
    )
    cfg = _config(tmp_path)
    cfg.app.promote.publish_enabled = True
    cfg.app.promote.pages_project = "cyris-digest"

    check = _by_name(await doctor.run_checks(cfg), "publishing")

    assert check.status == "ok"


async def test_a_token_without_pages_permission_says_so(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "d1-only")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setattr(
        "cyris.adapters.cloudflare.check_pages_access",
        lambda *_a: (False, "Authentication error"),
    )
    cfg = _config(tmp_path)
    cfg.app.promote.publish_enabled = True
    cfg.app.promote.pages_project = "cyris-digest"

    check = _by_name(await doctor.run_checks(cfg), "publishing")

    assert check.status == "fail"
    assert "Pages permission" in check.fix


async def test_a_missing_publish_token_names_its_variable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    cfg = _config(tmp_path)
    cfg.app.promote.publish_enabled = True

    check = _by_name(await doctor.run_checks(cfg), "publishing")

    assert check.status == "fail"
    assert "CLOUDFLARE_API_TOKEN" in check.fix


async def test_publishing_disabled_is_a_skip(tmp_path: Path) -> None:
    check = _by_name(await doctor.run_checks(_config(tmp_path)), "publishing")

    assert check.status == "skip"


async def test_an_unreachable_store_fails_rather_than_reading_as_empty(
    tmp_path: Path, monkeypatch
) -> None:
    from cyris.adapters.store.d1 import D1Error

    def explode(_cfg):
        raise D1Error("no such table: stored_articles")

    monkeypatch.setattr("cyris.bootstrap.build_store", explode)
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"

    check = _by_name(await doctor.run_checks(cfg), "article store")

    assert check.status == "fail"
    assert "no such table" in check.detail


def test_the_command_renders_every_status_and_exits_nonzero_on_failure(monkeypatch) -> None:
    """The report renders by marker lookup, so an unmapped status would raise."""
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    async def fake_checks(_cfg, _path=None, _deployment=""):
        return [
            doctor.Check("fine", "ok", "all good"),
            doctor.Check("partial", "warn", "degraded", "do this"),
            doctor.Check("absent", "skip", "not configured"),
            doctor.Check("broken", "fail", "it is broken", "fix it like this"),
        ]

    monkeypatch.setattr("cyris.diagnostics.doctor.run_checks", fake_checks)
    monkeypatch.setattr("cyris.bootstrap.load_effective_config", lambda *a, **k: None)

    result = CliRunner().invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "✓ fine" in result.stdout
    assert "! partial" in result.stdout
    assert "– absent" in result.stdout
    assert "✗ broken" in result.stdout
    assert "fix it like this" in result.stdout
    assert "do this" in result.stdout
    # A passing check's hint would just be noise.
    assert "1 problem(s)" in result.stdout


def test_the_command_exits_zero_when_nothing_is_broken(monkeypatch) -> None:
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    async def fake_checks(_cfg, _path=None, _deployment=""):
        return [doctor.Check("fine", "ok", "all good")]

    monkeypatch.setattr("cyris.diagnostics.doctor.run_checks", fake_checks)
    monkeypatch.setattr("cyris.bootstrap.load_effective_config", lambda *a, **k: None)

    result = CliRunner().invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "Ready to run." in result.stdout


def test_the_command_does_not_claim_a_config_file_it_never_read(monkeypatch, tmp_path) -> None:
    """No green `config —` banner: the `config file` check is what reports this."""
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    async def fake_checks(cfg, _path=None, _deployment=""):
        return [doctor._check_config_file(cfg, None)]

    monkeypatch.setattr("cyris.diagnostics.doctor.run_checks", fake_checks)

    result = CliRunner().invoke(
        app,
        [
            "doctor",
            "--config",
            str(tmp_path / "nope.toml"),
            "--sources",
            str(tmp_path / "nope.yaml"),
        ],
    )

    assert "✓ config —" not in result.stdout
    assert "! config file — not found" in result.stdout
    assert "baked defaults" not in result.stdout


async def test_a_config_key_this_build_cannot_see_is_a_failure(tmp_path: Path) -> None:
    """The 2026-08-25→27 split: the config asked for D1, the image had no `[store]`.

    Pydantic ignores unknown tables, so the setting vanished and doctor stayed
    green for two days while every run wrote to the wrong store.
    """
    config_path = tmp_path / "cyris.toml"
    config_path.write_text('[general]\ntimezone = "Asia/Taipei"\n\n[from_the_future]\nx = 1\n')

    check = _by_name(await doctor.run_checks(_config(tmp_path), config_path), "build")

    assert check.status == "fail"
    assert "[from_the_future]" in check.detail


async def test_the_resolved_store_class_is_reported_not_the_configured_name(
    tmp_path: Path,
) -> None:
    cfg = _config(tmp_path)
    build_store(cfg)

    check = _by_name(await doctor.run_checks(cfg), "store wiring")

    assert check.status == "ok"
    assert "D1ArticleStore" in check.detail


@pytest.mark.parametrize("class_name", ["JsonStore", "AStore"], ids=["sorts-after", "sorts-before"])
async def test_a_build_wired_to_another_store_class_fails(
    tmp_path: Path, monkeypatch, class_name: str
) -> None:
    other = type(class_name, (), {"count_by_state": lambda self: {"pending": 1}})
    monkeypatch.setattr("cyris.bootstrap.build_store", lambda cfg: other())
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"

    check = _by_name(await doctor.run_checks(cfg), "store wiring")

    assert check.status == "fail"
    assert class_name in check.detail


async def test_a_missing_config_file_on_d1_is_ok_and_names_the_environment(
    tmp_path: Path, monkeypatch
) -> None:
    """A container that ships no file is not a host that forgot the file."""
    # The premise of this case: the identity arrives as env, not as a file.
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    cfg.app.store.database_id = "db"
    cfg.app.store.account_id = "acct"
    cfg.app.store.api_token = "tok"
    cfg.config_file_found = False

    # Unpatched, `_check_store` counts rows over the network on these
    # placeholder credentials and comes back `fail` — tolerating that name below
    # would mean tolerating a real store regression too. Nothing else here does
    # IO: the wiring check only constructs the store.
    with patch.object(
        doctor, "_check_store", lambda _cfg: doctor.Check("article store (d1)", "ok", "stubbed")
    ):
        checks = await doctor.run_checks(cfg)
    check = _by_name(checks, "config file")

    assert check.status == "ok"
    assert "environment" in check.detail.lower()
    assert {c.name for c in checks if c.status in ("warn", "fail")} <= {
        "sources",
        "llm provider",
        "rss buffer",
    }


@pytest.mark.parametrize("backend", ["sqlite", "d1"])
def test_a_missing_config_file_warns_unless_the_environment_named_a_backend(
    tmp_path: Path, backend: str
) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = backend
    cfg.config_file_found = False

    check = doctor._check_config_file(cfg, tmp_path / "typo.toml")

    assert check.status == "warn"
    assert check.detail == "not found"
    assert "CYRIS_" in check.fix


def test_a_missing_config_file_is_fine_once_the_environment_names_the_backend(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "sqlite")
    cfg = _config(tmp_path)
    cfg.app.store.backend = "sqlite"
    cfg.config_file_found = False

    check = doctor._check_config_file(cfg, tmp_path / "typo.toml")

    assert check.status == "ok"
    assert check.detail == "not found — running from the environment"


async def test_a_found_config_file_is_named_in_the_check(tmp_path: Path) -> None:
    config_path = tmp_path / "cyris.toml"
    config_path.write_text('[general]\ntimezone = "Asia/Taipei"\n')
    cfg = _config(tmp_path)
    cfg.config_file_found = True

    check = _by_name(await doctor.run_checks(cfg, config_path), "config file")

    assert check.status == "ok"
    assert str(config_path) in check.detail


async def test_a_run_with_nowhere_to_put_the_digest_is_a_failure(tmp_path: Path) -> None:
    """Neither sink means the run reports ok and leaves only store rows."""
    cfg = _config(tmp_path)
    cfg.app.html_output.enabled = False
    cfg.app.promote.publish_enabled = False

    check = _by_name(await doctor.run_checks(cfg), "digest output")

    assert check.status == "fail"
    assert "html_output" in check.fix and "publish_enabled" in check.fix


async def test_publishing_alone_is_not_a_sink(tmp_path: Path) -> None:
    """`build_deps` builds the publisher inside the `html_output.enabled` branch,
    so publish_enabled on its own publishes nothing — the check has to say so
    rather than report a sink that does not exist."""
    cfg = _config(tmp_path)
    cfg.app.html_output.enabled = False
    cfg.app.promote.publish_enabled = True

    check = _by_name(await doctor.run_checks(cfg), "digest output")

    assert check.status == "fail"
    assert "no effect" in check.fix


async def test_publishing_is_named_when_it_is_on(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.promote.publish_enabled = True

    check = _by_name(await doctor.run_checks(cfg), "digest output")

    assert check.status == "ok"
    assert "Pages" in check.detail


class TestDeploymentProvenance:
    """`doctor` on a laptop reports the laptop, so dating production is a comparison.

    The online half has one source — the deployment reporting the sha baked into
    its own image — because Cloudflare documents no way to read the image a
    Worker version references (docs/spec/revert-carries-the-image.md).
    """

    @pytest.fixture(autouse=True)
    def _no_inherited_git_env(self, monkeypatch) -> None:
        # `git rebase -x` exports GIT_DIR to the command it runs; inherited here, it
        # points these throwaway repos at the real one (it once set core.bare there).
        for key in [k for k in os.environ if k.startswith("GIT_")]:
            monkeypatch.delenv(key)

    @staticmethod
    def _repo(tmp_path: Path, commits: int) -> list[str]:
        import subprocess

        run = lambda *a: subprocess.run(  # noqa: E731 - one line, used four times below
            a, cwd=tmp_path, check=True, capture_output=True, text=True
        )
        run("git", "init", "-q", "-b", "main")
        run("git", "config", "user.email", "t@test")
        run("git", "config", "user.name", "t")
        shas = []
        for i in range(commits):
            (tmp_path / f"{i}.txt").write_text(str(i), encoding="utf-8")
            run("git", "add", "-A")
            # --no-verify: a global hook may reject a subject that is not
            # Conventional Commits, and these messages are fixture noise.
            run("git", "commit", "-qm", f"chore: c{i}", "--no-verify")
            shas.append(
                subprocess.run(
                    ("git", "rev-parse", "HEAD"),
                    cwd=tmp_path,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            )
        return shas

    def test_the_same_commit_is_reported_as_the_same_commit(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        head = self._repo(tmp_path, 1)[-1]
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", head)
        assert check.status == "ok"
        assert head[:7] in check.detail

    def test_a_checkout_ahead_of_production_counts_the_commits_and_warns(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Warn, not fail: local ahead of production is every working day.

        A check that is red every day is a check nobody reads, and this one has
        to be worth pasting into a support conversation.
        """
        shas = self._repo(tmp_path, 4)
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", shas[0])
        assert check.status == "warn"
        assert "3 commits ahead" in check.detail

    def test_a_deployment_newer_than_the_checkout_says_so(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        import subprocess

        shas = self._repo(tmp_path, 3)
        subprocess.run(
            ("git", "checkout", "-q", shas[0]), cwd=tmp_path, check=True, capture_output=True
        )
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", shas[-1])
        assert check.status == "warn"
        assert "2 commits ahead of HEAD" in check.detail

    def test_an_image_with_no_sha_is_the_failure_this_check_exists_for(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        self._repo(tmp_path, 1)
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", "")
        assert check.status == "fail"
        assert "--build-arg" in check.fix

    def test_a_commit_this_checkout_never_had_is_unanswerable(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        self._repo(tmp_path, 1)
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", "0" * 40)
        assert check.status == "fail"

    def test_without_a_checkout_the_sha_is_still_reported(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Inside the container there is no git tree — the sha alone still answers."""
        monkeypatch.chdir(tmp_path)
        check = doctor._compare_build_sha("https://x.workers.dev", "a" * 40)
        assert check.status == "ok"
        assert "aaaaaaa" in check.detail

    async def test_a_deployment_that_does_not_answer_fails_and_names_its_url(
        self, monkeypatch
    ) -> None:
        async def refuse(_base: str) -> str:
            raise RuntimeError("connection refused")

        self._service_token(monkeypatch)
        monkeypatch.setattr(doctor, "_fetch_build_sha", refuse)
        check = await doctor._check_deployment("https://digest.example.com/")
        assert check.status == "fail"
        assert "did not answer" in check.detail
        assert "https://digest.example.com" in check.fix
        assert "workers.dev" not in check.fix

    @staticmethod
    def _service_token(monkeypatch) -> None:
        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_ID", "cid")
        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_SECRET", "sek-9f3")

    async def test_the_build_read_carries_the_service_token_and_no_sign_in(
        self, monkeypatch
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        seen: list[tuple[str, str | None, str | None]] = []

        async def record(request: web.Request, _response: web.StreamResponse) -> None:
            seen.append(
                (
                    request.path,
                    request.headers.get("CF-Access-Client-Id"),
                    request.headers.get("CF-Access-Client-Secret"),
                )
            )

        async def build(_request: web.Request) -> web.Response:
            return web.json_response({"git_sha": "f" * 40})

        app = web.Application()
        app.on_response_prepare.append(record)
        app.router.add_get("/api/build", build)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            sha = await doctor._fetch_build_sha(str(server.make_url("")).rstrip("/"))
        finally:
            await server.close()
        assert sha == "f" * 40
        assert seen == [("/api/build", "cid", "sek-9f3")]

    @pytest.mark.parametrize(
        "missing",
        [
            ["CYRIS_ACCESS_CLIENT_SECRET"],
            ["CYRIS_ACCESS_CLIENT_ID"],
            ["CYRIS_ACCESS_CLIENT_ID", "CYRIS_ACCESS_CLIENT_SECRET"],
        ],
    )
    async def test_an_unset_service_token_variable_is_named_before_any_request(
        self, monkeypatch, missing: list[str]
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        hits: list[str] = []

        async def record(request: web.Request, _response: web.StreamResponse) -> None:
            hits.append(request.path)

        app = web.Application()
        app.on_response_prepare.append(record)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            for name in missing:
                monkeypatch.delenv(name)
            check = await doctor._check_deployment(str(server.make_url("")))
        finally:
            await server.close()
        assert check.status == "fail"
        for name in missing:
            assert name in check.fix
        if "CYRIS_ACCESS_CLIENT_SECRET" not in missing:
            assert "CYRIS_ACCESS_CLIENT_SECRET" not in check.fix
        if "CYRIS_ACCESS_CLIENT_ID" not in missing:
            assert "CYRIS_ACCESS_CLIENT_ID" not in check.fix
        assert "sek-9f3" not in check.detail + check.fix
        assert hits == []

    async def test_a_deployment_that_predates_the_endpoint_is_reported_over_the_wire(
        self, monkeypatch
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        hits: list[str] = []

        async def record(request: web.Request, _response: web.StreamResponse) -> None:
            hits.append(request.path)

        app = web.Application()
        app.on_response_prepare.append(record)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            check = await doctor._check_deployment(str(server.make_url("")))
        finally:
            await server.close()
        assert check.status == "fail"
        assert "predates the endpoint" in check.detail
        assert hits == ["/api/build"]

    @pytest.mark.parametrize("status", [200, 302, 401, 403, 404, 500])
    async def test_the_service_token_never_appears_in_any_outcome(
        self, monkeypatch, caplog, status: int
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        async def build(_request: web.Request) -> web.Response:
            if status == 200:
                return web.json_response({"git_sha": "f" * 40})
            if status == 302:
                return web.Response(status=302, headers={"Location": "/elsewhere"})
            if status == 403:
                return web.json_response({"error": "forbidden", "detail": "no"}, status=403)
            return web.Response(status=status)

        app = web.Application()
        app.router.add_get("/api/build", build)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            with caplog.at_level("DEBUG"):
                check, _sha = await doctor._deployment(str(server.make_url("")))
        finally:
            await server.close()
        assert "sek-9f3" not in check.detail + check.fix
        assert "sek-9f3" not in caplog.text

    async def test_the_service_token_never_appears_when_the_host_refuses(
        self, monkeypatch, caplog
    ) -> None:
        import socket

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self._service_token(monkeypatch)
        with caplog.at_level("DEBUG"):
            check, _sha = await doctor._deployment(f"http://127.0.0.1:{port}")
        assert check.status == "fail"
        assert "did not answer" in check.detail
        assert "sek-9f3" not in check.detail + check.fix
        assert "sek-9f3" not in caplog.text

    @pytest.mark.parametrize(
        ("secret", "sent"),
        [("sek-9f3 ", ["sek-9f3"]), ("sek-9f3\n", ["sek-9f3"]), ("sek-9f3\nx", [])],
    )
    async def test_a_pasted_service_token_is_trimmed_and_never_leaked(
        self, monkeypatch, caplog, secret: str, sent: list[str]
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        seen: list[str | None] = []

        async def build(request: web.Request) -> web.Response:
            seen.append(request.headers.get("CF-Access-Client-Secret"))
            return web.json_response({"git_sha": "f" * 40})

        app = web.Application()
        app.router.add_get("/api/build", build)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            monkeypatch.setenv("CYRIS_ACCESS_CLIENT_SECRET", secret)
            with caplog.at_level("DEBUG"):
                check, _sha = await doctor._deployment(str(server.make_url("")))
        finally:
            await server.close()
        assert seen == sent
        if not sent:
            assert check.status == "fail"
            assert "CYRIS_ACCESS_CLIENT_SECRET" in check.fix
            assert "CYRIS_ACCESS_CLIENT_ID" not in check.fix
        assert "sek-9f3" not in check.detail + check.fix
        assert "sek-9f3" not in caplog.text

    async def test_a_deployment_older_than_the_endpoint_is_not_blamed_on_its_hostname(
        self, monkeypatch
    ) -> None:
        """The 2026-09-15 observation against the real deployment.

        Sign-in succeeded and `/api/build` answered 404, so the host is right
        and the image is simply older than the endpoint. Answering that with
        the workers.dev hint would send the reader after the wrong cause.
        """

        async def absent(_base: str) -> str:
            raise doctor._EndpointAbsentError("https://x.workers.dev")

        self._service_token(monkeypatch)
        monkeypatch.setattr(doctor, "_fetch_build_sha", absent)
        check = await doctor._check_deployment("https://x.workers.dev")
        assert check.status == "fail"
        assert "predates the endpoint" in check.detail
        assert "workers.dev" not in check.fix

    async def test_not_passing_a_deployment_skips_rather_than_guessing(
        self, tmp_path: Path
    ) -> None:
        cfg = _config(tmp_path)
        checks = await doctor.run_checks(cfg)
        check = _by_name(checks, "deployment image")
        assert check.status == "skip"
        assert "--deployment" in check.fix

    async def _answer(self, monkeypatch, respond) -> tuple[doctor.Check, list[str]]:
        """Run the deployment check against a server whose /api/build is `respond`."""
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        hits: list[str] = []

        async def record(request: web.Request, _response: web.StreamResponse) -> None:
            hits.append(request.path)

        app = web.Application()
        app.on_response_prepare.append(record)
        app.router.add_get("/api/build", respond)
        server = TestServer(app)
        await server.start_server()
        try:
            self._service_token(monkeypatch)
            check, _sha = await doctor._deployment(str(server.make_url("")))
        finally:
            await server.close()
        return check, hits

    async def test_a_redirect_to_access_login_names_the_service_auth_policy(
        self, monkeypatch
    ) -> None:
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        away_hits: list[str] = []

        async def login_page(request: web.Request) -> web.Response:
            away_hits.append(request.path)
            return web.Response(text="login")

        away_app = web.Application()
        away_app.router.add_route("*", "/{tail:.*}", login_page)
        away = TestServer(away_app)
        await away.start_server()
        try:
            location = str(away.make_url("/access/login"))

            async def redirect(_request: web.Request) -> web.Response:
                return web.Response(status=302, headers={"Location": location})

            check, hits = await self._answer(monkeypatch, redirect)
        finally:
            await away.close()
        assert check.status == "fail"
        assert "Service Auth" in check.fix
        assert hits == ["/api/build"]
        assert away_hits == []

    async def test_a_refused_token_says_it_may_be_expired(self, monkeypatch) -> None:
        async def unauthorised(_request: web.Request) -> web.Response:
            return web.Response(status=401)

        check, hits = await self._answer(monkeypatch, unauthorised)
        assert check.status == "fail"
        assert "refused the service token — Unauthorized" in check.detail
        assert "refused" in check.fix
        assert "expired" in check.fix
        assert hits == ["/api/build"]

    async def test_a_worker_refusal_names_the_settings_and_quotes_its_detail(
        self, monkeypatch
    ) -> None:
        async def forbidden(_request: web.Request) -> web.Response:
            return web.json_response(
                {"error": "forbidden", "detail": "CYRIS_ACCESS_AUD is not set"}, status=403
            )

        check, hits = await self._answer(monkeypatch, forbidden)
        assert check.status == "fail"
        for text in ("CYRIS_ACCESS_TEAM_DOMAIN", "CYRIS_ACCESS_AUD", "CYRIS_ACCESS_AUD is not set"):
            assert text in check.fix
        assert hits == ["/api/build"]

    async def test_a_worker_refusal_with_an_html_body_still_gets_its_fix(self, monkeypatch) -> None:
        async def forbidden(_request: web.Request) -> web.Response:
            return web.Response(status=403, text="<html>Forbidden</html>", content_type="text/html")

        check, hits = await self._answer(monkeypatch, forbidden)
        assert check.status == "fail"
        assert "CYRIS_ACCESS_AUD" in check.fix
        assert hits == ["/api/build"]

    async def test_any_other_status_is_reported_by_number(self, monkeypatch) -> None:
        async def broken(_request: web.Request) -> web.Response:
            return web.Response(status=500)

        check, hits = await self._answer(monkeypatch, broken)
        assert check.status == "fail"
        assert "/api/build answered 500" in check.detail
        assert "Service Auth" not in check.fix
        assert hits == ["/api/build"]

    def test_each_refusal_gets_a_different_fix(self) -> None:
        fixes = {doctor._refusal_fix(status, "") for status in (302, 401, 403)}
        assert len(fixes) == 3


def _discord_transport(responses: list, seen: list) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return responses.pop(0)

    return httpx.MockTransport(handler)


async def test_a_url_that_is_not_a_webhook_is_rejected_without_a_request() -> None:
    seen: list[str] = []

    check = await doctor.probe_discord(
        "https://example.com/foo", transport=_discord_transport([], seen)
    )

    assert check.name == "discord probe"
    assert check.status == "fail"
    assert check.detail == "not a Discord webhook URL"
    assert seen == []


async def test_the_masked_value_is_refused_without_a_request() -> None:
    """The settings page prefills the mask; saving it unedited must not cost a
    round-trip to Discord only to be told the token is wrong."""
    from cyris.adapters.notify import WEBHOOK_MASK

    seen: list[str] = []

    check = await doctor.probe_discord(
        f"https://discord.com/api/webhooks/1/{WEBHOOK_MASK}",
        transport=_discord_transport([], seen),
    )

    assert check.status == "fail"
    assert check.detail == "that is the masked value, not a webhook URL"
    assert seen == []


async def test_a_json_body_that_is_not_an_object_is_reported_not_raised() -> None:
    """An intercepting proxy answering with a JSON array is enough: `.get` on it
    would throw, and a probe that throws is a worse diagnostic than one that
    reports."""
    seen: list[str] = []
    responses = [httpx.Response(500, json=["upstream is unhappy"])]

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/1/tok",
        transport=_discord_transport(responses, seen),
    )

    assert check.status == "fail"
    assert len(seen) == 1


async def test_a_live_webhook_is_named_back_to_the_reader() -> None:
    seen: list[str] = []
    responses = [httpx.Response(200, json={"id": "123", "name": "digest-bot"})]

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/123/probe-live",
        transport=_discord_transport(responses, seen),
    )

    assert seen == ["https://discord.com/api/webhooks/123/probe-live"]
    assert check.status == "ok"
    assert "digest-bot" in check.detail


async def test_a_wrong_token_is_reported_with_its_status() -> None:
    seen: list[str] = []
    responses = [httpx.Response(401, json={"message": "Invalid Webhook Token"})]

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/123/probe-bad-token",
        transport=_discord_transport(responses, seen),
    )

    assert len(seen) == 1
    assert check.status == "fail"
    assert "401" in check.detail


async def test_a_deleted_webhook_is_reported_with_its_status() -> None:
    seen: list[str] = []
    responses = [httpx.Response(404, json={"message": "Unknown Webhook"})]

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/123/probe-deleted",
        transport=_discord_transport(responses, seen),
    )

    assert len(seen) == 1
    assert check.status == "fail"
    assert "404" in check.detail


async def test_being_rate_limited_says_so_in_discords_own_words() -> None:
    """The body carries the reason, so it is read before the status is judged —
    a 429 with no explanation reads as a broken webhook, which it is not."""
    seen: list[str] = []
    responses = [httpx.Response(429, json={"message": "You are being rate limited."})]

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/123/probe-limited",
        transport=_discord_transport(responses, seen),
    )

    assert check.status == "fail"
    assert "You are being rate limited." in check.detail
    assert len(seen) == 1


async def test_an_unreachable_discord_is_a_failed_check_not_an_exception() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ConnectError("boom")

    check = await doctor.probe_discord(
        "https://discord.com/api/webhooks/123/probe-offline",
        transport=httpx.MockTransport(handler),
    )

    assert len(seen) == 1
    assert check.status == "fail"
    assert "boom" in check.detail


async def test_a_set_webhook_is_reported_without_its_url_or_a_home(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/123/abcTOKEN"

    check = _by_name(await doctor.run_checks(cfg), "discord")

    assert check.status == "ok"
    assert check.detail == "webhook set"
    said = f"{check.name} {check.detail} {check.fix}"
    assert "abcTOKEN" not in said
    assert "CYRIS_DISCORD_WEBHOOK_URL" not in said


async def test_an_empty_webhook_is_notifications_off(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.notify.discord_webhook_url = ""

    check = _by_name(await doctor.run_checks(cfg), "discord")

    assert check.status == "skip"
    assert check.detail == "off — runs finish without a message"
    assert check.fix == "Set one on /settings to get a message per digest."
    assert "CYRIS_DISCORD_WEBHOOK_URL" not in check.fix


async def test_a_missing_webhook_defers_to_the_settings_check(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.missing_settings = ["notify.discord_webhook_url"]

    check = _by_name(await doctor.run_checks(cfg), "discord")

    assert check.status == "skip"
    assert check.detail == "not set — see settings"


async def test_a_config_left_on_the_old_stanza_fails_the_build_check(
    tmp_path: Path, monkeypatch
) -> None:
    """A stanza this build moved must be loud, even nested one level down.

    `[general.notify]` sits under a table name that is still valid, so a
    top-level-only comparison reports green while the webhook silently stops
    arriving — the 2026-08-25 failure the build check exists to prevent.
    """
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        '[general]\ntimezone = "Asia/Taipei"\n\n'
        '[general.notify]\ndiscord_webhook_url = "https://discord.com/api/webhooks/1/stale"\n\n'
        f'[agent_vault]\npath = "{tmp_path / "agent-vault"}"\n'
    )
    from fakes import load_files

    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(
        "sources:\n  - name: Origin Feed\n    url: https://origin.test/feed\n    lane: skim\n"
    )
    cfg = load_files(config_path, sources_path)
    cfg.app.html_output.enabled = True

    checks = await doctor.run_checks(cfg, config_path)

    build = _by_name(checks, "build")
    assert build.status == "fail"
    assert "[general] notify" in build.detail
    assert _by_name(checks, "discord").status == "skip"


async def test_the_run_reports_one_discord_check_and_a_missing_webhook_is_not_a_failure(
    tmp_path: Path, monkeypatch
) -> None:

    checks = await doctor.run_checks(_config(tmp_path))

    discord = [c for c in checks if c.name == "discord"]
    assert len(discord) == 1
    assert discord[0].status == "skip"


class TestLastRun:
    """`--deployment` also says which sha production's last run executed."""

    @staticmethod
    def _d1_config(tmp_path: Path) -> Config:
        cfg = _config(tmp_path)
        cfg.app.store.backend = "d1"
        cfg.app.store.database_id = "db"
        cfg.app.store.account_id = "acct"
        cfg.app.store.api_token = "tok"
        return cfg

    @staticmethod
    def _with_run(monkeypatch, build_sha: str | None):
        from fakes import SqliteD1

        from cyris.adapters.store.runs import D1RunLog

        db = SqliteD1()
        if build_sha is not None:
            D1RunLog(db, build_sha).record({"status": "ok", "period": "morning", "dry_run": False})
        monkeypatch.setattr("cyris.bootstrap.build_d1_client", lambda _cfg: db)
        return db

    async def test_not_asked_skips(self, tmp_path: Path) -> None:
        checks = await doctor.run_checks(_config(tmp_path), deployment_url="")
        assert _by_name(checks, "last run").status == "skip"

    def test_a_sqlite_store_with_no_run_skips(self, tmp_path: Path) -> None:
        assert doctor._check_last_run(_config(tmp_path), "abc").status == "skip"

    def test_no_recorded_run_skips(self, tmp_path: Path, monkeypatch) -> None:
        self._with_run(monkeypatch, None)
        assert doctor._check_last_run(self._d1_config(tmp_path), "abc").status == "skip"

    def test_a_last_run_on_the_deployed_sha_is_ok(self, tmp_path: Path, monkeypatch) -> None:
        from cyris.adapters.store.runs import D1RunLog

        db = self._with_run(monkeypatch, "abc1234def")
        check = doctor._check_last_run(self._d1_config(tmp_path), "abc1234def")
        assert check.status == "ok"
        assert "abc1234" in check.detail
        assert D1RunLog(db, "").last()["finished_at"] in check.detail

    def test_a_last_run_on_another_sha_warns(self, tmp_path: Path, monkeypatch) -> None:
        self._with_run(monkeypatch, "aaaaaaa1")
        check = doctor._check_last_run(self._d1_config(tmp_path), "bbbbbbb2")
        assert check.status == "warn"
        assert "aaaaaaa" in check.detail
        assert "bbbbbbb" in check.detail

    def test_a_last_run_without_a_sha_warns(self, tmp_path: Path, monkeypatch) -> None:
        self._with_run(monkeypatch, "")
        assert doctor._check_last_run(self._d1_config(tmp_path), "abc1234").status == "warn"

    def test_an_unreadable_run_table_warns(self, tmp_path: Path, monkeypatch) -> None:
        from cyris.adapters.store.d1 import D1Error

        class Down:
            def query(self, sql, params=None):
                raise D1Error("HTTP 500")

        monkeypatch.setattr("cyris.bootstrap.build_d1_client", lambda _cfg: Down())
        check = doctor._check_last_run(self._d1_config(tmp_path), "abc1234")
        assert check.status == "warn"
        assert "HTTP 500" in check.detail

    @pytest.mark.parametrize(
        ("ran", "deployed"),
        [("bbbbbbb2", "aaaaaaa1"), ("aaaaaaa1", "bbbbbbb2")],
        ids=["later", "earlier"],
    )
    async def test_a_last_run_on_another_sha_than_the_deployment_warns(
        self, tmp_path: Path, monkeypatch, ran: str, deployed: str
    ) -> None:
        """Right after a release the two differ either way round; neither is the deployed image."""
        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_ID", "cid")
        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_SECRET", "sek-9f3")
        self._with_run(monkeypatch, ran)

        with respx.mock:
            build = respx.get("https://dep.test/api/build").respond(200, json={"git_sha": deployed})
            other = respx.route().respond(500)
            checks = await doctor.run_checks(
                self._d1_config(tmp_path), deployment_url="https://dep.test"
            )

        assert build.call_count == 1
        assert other.call_count == 0
        assert _by_name(checks, "last run").status == "warn"

    async def test_the_line_follows_the_deployment_image_from_one_fetch(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        calls: list[str] = []

        async def fetch(base: str) -> str:
            calls.append(base)
            return "abc1234def"

        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_ID", "cid")
        monkeypatch.setenv("CYRIS_ACCESS_CLIENT_SECRET", "sek-9f3")
        monkeypatch.setattr(doctor, "_fetch_build_sha", fetch)
        self._with_run(monkeypatch, "abc1234def")

        checks = await doctor.run_checks(
            self._d1_config(tmp_path), deployment_url="https://x.workers.dev"
        )

        names = [c.name for c in checks]
        assert names.index("last run") == names.index("deployment image") + 1
        assert _by_name(checks, "last run").status == "ok"
        assert len(calls) == 1


class TestFeedHealth:
    """A feed that keeps failing, or has stored nothing for a month, is named — as a warning."""

    @staticmethod
    def _db(monkeypatch, *feeds: str):
        from fakes import SqliteD1

        db = SqliteD1()
        for name in feeds:
            db.query(
                "INSERT INTO sources (name, url, type) VALUES (?, ?, 'rss')",
                [name, f"https://{name}.test/feed"],
            )
        db.query("INSERT INTO sources (name, type) VALUES ('Letter', 'newsletter')")
        monkeypatch.setattr("cyris.bootstrap.build_d1_client", lambda _cfg: db)
        return db

    @staticmethod
    def _article(db, source: str, age: timedelta) -> None:
        seen = (datetime.now(UTC) - age).isoformat()
        db.query(
            "INSERT INTO stored_articles (url, published_at, source_name, source_lane, "
            "first_seen_at) VALUES (?, ?, ?, 'skim', ?)",
            [f"https://{source}.test/{seen}", seen, source, seen],
        )

    def test_a_sqlite_store_not_created_yet_is_skipped_and_left_so(self, tmp_path: Path) -> None:
        cfg = _sqlite_config(tmp_path)

        check = doctor._check_feed_health(cfg)

        assert (check.status, "not created yet" in check.detail) == ("skip", True)
        assert not cfg.app.store.sqlite_path.exists()

    def test_a_sqlite_store_reports_the_health_cyris_ingest_recorded(self, tmp_path: Path) -> None:
        """The same row reads as unhealthy on a file as on D1: three failed polls in a row."""
        from fakes import seeded_sqlite

        from cyris.adapters.store.feed_health import D1FeedHealthWriter
        from cyris.adapters.store.source_store import D1SourceStore

        cfg = _sqlite_config(tmp_path)
        cfg.app.store.sqlite_path.parent.mkdir()
        db = seeded_sqlite(cfg.app.store.sqlite_path)
        D1SourceStore(db).upsert(SourceConfig(name="Feed", url="https://a.test/feed"))
        self._article(db, "Feed", timedelta(days=2))

        assert doctor._check_feed_health(cfg).detail.startswith("1 RSS feed")
        for _ in range(3):
            D1FeedHealthWriter(db).record([("Feed", "HTTP 503")], datetime.now(UTC))
        check = doctor._check_feed_health(cfg)

        assert check.status == "warn"
        assert "Feed (3 failures in a row · HTTP 503)" in check.detail

    def test_feeds_that_poll_and_publish_are_ok(self, tmp_path: Path, monkeypatch) -> None:
        db = self._db(monkeypatch, "fine")
        self._article(db, "fine", timedelta(days=2))

        check = doctor._check_feed_health(TestLastRun._d1_config(tmp_path))

        assert check.status == "ok"
        assert "1 RSS feed" in check.detail

    def test_each_unhealthy_feed_is_named_with_its_reason_and_last_error(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        db = self._db(monkeypatch, "fine", "failing", "silent")
        self._article(db, "fine", timedelta(days=2))
        self._article(db, "failing", timedelta(days=2))
        self._article(db, "silent", timedelta(days=45))
        db.query(
            "INSERT INTO feed_health (name, consecutive_failures, last_error, last_failed_at) "
            "VALUES ('failing', 3, 'HTTP 503', '2026-10-08T11:00:00.000Z')"
        )

        check = doctor._check_feed_health(TestLastRun._d1_config(tmp_path))

        assert check.status == "warn"
        assert "failing (3 failures in a row · HTTP 503)" in check.detail
        assert "silent (no article in 30 days)" in check.detail
        assert "fine" not in check.detail
        assert "Letter" not in check.detail
        assert check.fix

    def test_a_feed_never_polled_with_no_article_warns(self, tmp_path: Path, monkeypatch) -> None:
        self._db(monkeypatch, "3Blue1Brown")

        check = doctor._check_feed_health(TestLastRun._d1_config(tmp_path))

        assert check.status == "warn"
        assert "3Blue1Brown (no article stored yet)" in check.detail

    def test_an_unreadable_table_warns(self, tmp_path: Path, monkeypatch) -> None:
        from cyris.adapters.store.d1 import D1Error

        class Down:
            def query(self, sql, params=None):
                raise D1Error("HTTP 500")

        monkeypatch.setattr("cyris.bootstrap.build_d1_client", lambda _cfg: Down())
        check = doctor._check_feed_health(TestLastRun._d1_config(tmp_path))
        assert check.status == "warn"
        assert "HTTP 500" in check.detail

    async def test_the_report_carries_the_check(self, tmp_path: Path) -> None:
        checks = await doctor.run_checks(_sqlite_config(tmp_path))
        assert _by_name(checks, "feed health").status == "skip"


async def test_egress_probe_reads_colo_and_location_from_the_trace() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="fl=1\ncolo=YVR\nloc=CA\nip=1.2.3.4\n")

    assert await doctor.probe_egress(httpx.MockTransport(handler)) == {
        "colo": "YVR",
        "loc": "CA",
    }
    assert len(seen) == 1


async def test_egress_probe_reports_rather_than_raises() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ConnectError("no route")

    result = await doctor.probe_egress(httpx.MockTransport(handler))

    assert len(seen) == 1
    assert "no route" in result["error"]


async def test_llm_probe_prompt_satisfies_openai_json_mode(monkeypatch) -> None:
    """OpenAIClient always sends `response_format: json_object`, and OpenAI 400s
    any such request whose messages never say "json" — so a bare "ping" made
    every OpenAI model look broken."""
    prompts = []

    class FakeLLM:
        model = "gpt-5-mini"

        async def complete(self, prompt, *, max_tokens):
            prompts.append(prompt)

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: FakeLLM())

    check = await doctor.probe_llm(LLMProviderConfig(provider="openai", model="", api_key="key"))

    assert check.status == "ok"
    assert "json" in prompts[0].lower()


async def test_the_llm_probe_skips_provider_none() -> None:
    check = await doctor.probe_llm(LLMProviderConfig(provider="none", model=""))

    assert check.status == "skip"
    assert check.detail == "none — no model to call"
    assert "ANTHROPIC_API_KEY" not in check.detail


async def test_a_slow_llm_fails_within_the_probe_bound(monkeypatch) -> None:
    """The clients wait 120 s per attempt and retry twice; a Save must not wait that out."""

    class SlowLLM:
        model = "slow-model"

        async def complete(self, prompt, *, max_tokens):
            await asyncio.sleep(60)

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: SlowLLM())
    monkeypatch.setattr("cyris.diagnostics.doctor.LLM_PROBE_TIMEOUT_SECONDS", 0.1)
    cfg = LLMProviderConfig(provider="anthropic", model="", api_key="key")

    check = await asyncio.wait_for(doctor.probe_llm(cfg), timeout=5)

    assert check.status == "fail"
    assert check.detail == "slow-model did not answer within 0.1 s"
    assert "Wait a minute and save again" in check.fix


async def test_a_refused_llm_says_what_to_check_next(monkeypatch) -> None:
    class RefusingLLM:
        model = "typo-model"

        async def complete(self, prompt, *, max_tokens):
            raise RuntimeError("404 model not found")

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: RefusingLLM())
    cfg = LLMProviderConfig(provider="anthropic", model="typo-model", api_key="key")

    check = await doctor.probe_llm(cfg)

    assert check.detail == "typo-model refused: 404 model not found"
    assert "model name" in check.fix and "ANTHROPIC_API_KEY" in check.fix


GATEWAY_RUN_URL = (
    "https://gateway.ai.cloudflare.com/v1/acct-1/default/google-ai-studio"
    "/v1beta/models/gemini-3-pro:generateContent"
)


@pytest.mark.parametrize(
    ("status", "body", "names", "fix"),
    [
        (
            401,
            {"success": False, "error": [{"code": 2009, "message": "Unauthorized"}]},
            "AI Gateway refused the request",
            ("Provider Keys", "AI Gateway Run"),
        ),
        (
            404,
            {
                "error": {
                    "code": 404,
                    "message": "models/gemini-3-pro is not found",
                    "status": "NOT_FOUND",
                }
            },
            "AI Gateway refused the model",
            ("model name",),
        ),
    ],
)
async def test_an_ai_gateway_probe_names_which_side_refused(
    backoff_sleeps, status, body, names, fix
) -> None:
    cfg = LLMProviderConfig(
        provider="ai_gateway", model="google/gemini-3-pro", api_key="cf", account_id="acct-1"
    )
    async with respx.mock:
        route = respx.post(GATEWAY_RUN_URL).mock(return_value=httpx.Response(status, json=body))
        check = await doctor.probe_llm(cfg)

    error = body["error"][0] if isinstance(body["error"], list) else body["error"]
    assert route.call_count == 1
    assert route.calls[0].request.headers["cf-aig-authorization"] == "Bearer cf"
    assert check.status == "fail"
    assert names in check.detail
    assert f"code={error['code']}" in check.detail and error["message"] in check.detail
    assert all(part in check.fix for part in fix)


async def test_ai_gateway_without_an_account_id_fails(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_AIG_TOKEN", "aig-token")
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    cfg = _config(tmp_path, llm_provider={"provider": "ai_gateway"})

    check = _by_name(await doctor.run_checks(cfg), "llm provider")

    assert check.status == "fail"
    assert "CLOUDFLARE_ACCOUNT_ID" in check.fix


async def test_ai_gateway_without_its_token_names_it_and_ignores_the_embedding_token(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("CLOUDFLARE_AIG_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "embed-token")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
    cfg = _config(tmp_path, llm_provider={"provider": "ai_gateway"})

    check = _by_name(await doctor.run_checks(cfg), "llm provider")

    assert check.status == "fail"
    assert "CLOUDFLARE_AIG_TOKEN" in check.detail
    assert "CLOUDFLARE_EMBEDDING_API_TOKEN" not in check.fix


async def test_an_llm_with_no_key_says_which_variable_to_set(monkeypatch) -> None:
    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: None)
    cfg = LLMProviderConfig(provider="openai", model="", api_key="")

    check = await doctor.probe_llm(cfg)

    assert check.status == "fail"
    assert check.fix == "Set OPENAI_API_KEY on this deployment, then save again."


def test_a_d1_deployment_missing_a_setting_fails_naming_it(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    cfg.missing_settings = ["general.timezone"]

    assert doctor._check_settings(cfg) == doctor.Check(
        "settings",
        "fail",
        "missing in D1: general.timezone",
        "Set them on /settings, or run `cyris settings push`.",
    )


def test_a_complete_d1_deployment_passes(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"

    assert doctor._check_settings(cfg) == doctor.Check("settings", "ok", "all 27 set in D1")


def test_a_d1_home_without_the_effort_passes_naming_its_default(tmp_path: Path, d1) -> None:
    seed_d1_settings(d1, omit=["llm_provider.reasoning_effort"])
    cfg = load_effective_config(tmp_path / "nope.toml", tmp_path / "nope.yaml")

    assert doctor._check_settings(cfg) == doctor.Check(
        "settings", "ok", "26 of 27 set in D1; default for llm_provider.reasoning_effort"
    )


def test_a_stored_effort_outside_the_four_fails_the_settings_check(tmp_path: Path, d1) -> None:
    seed_d1_settings(d1, **{"llm_provider.reasoning_effort": "xhigh"})
    cfg = load_effective_config(tmp_path / "nope.toml", tmp_path / "nope.yaml")

    assert doctor._check_settings(cfg) == doctor.Check(
        "settings",
        "fail",
        "missing in D1: llm_provider.reasoning_effort",
        "Set them on /settings, or run `cyris settings push`.",
    )


async def test_a_sqlite_store_with_no_settings_fails_listing_every_key(tmp_path: Path) -> None:
    from fakes import load_files

    (tmp_path / "cyris.toml").write_text('[store]\nbackend = "sqlite"\n')
    cfg = load_files(tmp_path / "cyris.toml", tmp_path / "nope.yaml")

    settings = _by_name(await doctor.run_checks(cfg), "settings")

    assert settings.status == "fail"
    assert settings.detail == f"missing in the SQLite store: {', '.join(sorted(REQUIRED_KEYS))}"
    assert settings.fix == "Walk the wizard at /onboarding, or set them on /settings."


async def test_no_file_at_all_warns_and_fails_listing_every_key(
    tmp_path: Path, monkeypatch
) -> None:
    from fakes import load_files

    monkeypatch.delenv("CYRIS_STORE_BACKEND", raising=False)
    cfg = load_files(tmp_path / "nope.toml", tmp_path / "nope.yaml")

    checks = await doctor.run_checks(cfg)

    settings = _by_name(checks, "settings")
    assert settings.status == "fail"
    assert settings.detail == f"missing in the SQLite store: {', '.join(sorted(REQUIRED_KEYS))}"
    assert _by_name(checks, "config file").status == "warn"
    assert _by_name(checks, "config file").detail == "not found"


def test_doctor_on_an_empty_d1_fails_on_settings(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from cyris.entrypoints.cli import app

    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    monkeypatch.setenv("CYRIS_STORE_DATABASE_ID", "db")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")

    result = CliRunner().invoke(
        app,
        ["doctor", "--config", str(tmp_path / "nope.toml"), "--sources", str(tmp_path / "s.yaml")],
    )

    assert result.exit_code == 1
    assert "✗ settings — missing in D1:" in result.stdout


async def test_a_d1_deployment_whose_file_sets_a_runtime_setting_fails(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    config_path = tmp_path / "cyris.toml"
    config_path.write_text('[llm_provider]\nprovider = "gemini"\n')

    check = _by_name(await doctor.run_checks(cfg, config_path), "file settings")

    assert check.status == "fail"
    assert check.detail == (
        "this deployment reads these from D1 and ignores cyris.toml's [llm_provider] provider"
    )
    assert check.fix == (
        "Delete them from cyris.toml. If D1 lacks any, run `cyris settings push` first."
    )


def test_file_keys_outside_grade_d_do_not_trigger_it(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        '[store]\nbackend = "d1"\n\n[vote_similarity]\nthreshold = 0.5\n\n'
        '[llm_provider]\napi_key = "k"\n'
    )

    assert doctor._check_file_settings(cfg, config_path) == [
        doctor.Check("file settings", "ok", "cyris.toml sets no runtime settings")
    ]


def test_several_ignored_keys_are_named_in_order(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.store.backend = "d1"
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        '[llm_provider]\nprovider = "gemini"\n\n[digest]\nmax_articles_per_digest = 3\n'
    )

    [check] = doctor._check_file_settings(cfg, config_path)

    assert check.detail.endswith(
        "cyris.toml's [digest] max_articles_per_digest, [llm_provider] provider"
    )


async def test_an_explicit_custom_domain_is_the_digest_link(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    cfg.app.promote.custom_domain = "digest.example.org"

    check = _by_name(await doctor.run_checks(cfg), "digest link")

    assert check.status == "ok"
    assert "digest.example.org" in check.detail


async def test_no_worker_name_means_no_domain_lookup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CYRIS_APP_WORKER_NAME", raising=False)

    check = _by_name(await doctor.run_checks(_config(tmp_path)), "digest link")

    assert check.status == "skip"


def _worker_env(monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    monkeypatch.setenv("CYRIS_APP_WORKER_NAME", "cyris-app")


async def test_a_detected_custom_domain_is_the_digest_link(tmp_path: Path, monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setattr(
        "cyris.adapters.cloudflare.list_worker_domains", lambda *_a: ["digest.example.org"]
    )

    check = _by_name(await doctor.run_checks(_config(tmp_path)), "digest link")

    assert check.status == "ok"
    assert "digest.example.org" in check.detail


async def test_a_worker_without_a_custom_domain_links_to_pages_dev(
    tmp_path: Path, monkeypatch
) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setattr("cyris.adapters.cloudflare.list_worker_domains", lambda *_a: [])

    check = _by_name(await doctor.run_checks(_config(tmp_path)), "digest link")

    assert check.status == "warn"
    assert "pages.dev" in check.detail


async def test_a_token_that_cannot_list_domains_names_the_permission(
    tmp_path: Path, monkeypatch
) -> None:
    _worker_env(monkeypatch)

    def denied(*_a):
        raise RuntimeError("Authentication error")

    monkeypatch.setattr("cyris.adapters.cloudflare.list_worker_domains", denied)

    check = _by_name(await doctor.run_checks(_config(tmp_path)), "digest link")

    assert check.status == "warn"
    assert "Authentication error" in check.detail
    assert "Workers Scripts Read" in check.fix


async def test_mail_with_no_address_is_off(tmp_path: Path) -> None:
    check = _by_name(await doctor.run_checks(_config(tmp_path)), "mail")

    assert check.status == "skip"
    assert "off" in check.detail


async def test_mail_names_both_addresses_it_would_use(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    cfg = _config(tmp_path)
    cfg.app.notify.email_to = "me@example.org"
    cfg.app.notify.email_from = "digest@example.org"

    check = _by_name(await doctor.run_checks(cfg), "mail")

    assert check.status == "ok"
    assert "me@example.org" in check.detail and "digest@example.org" in check.detail


async def test_mail_without_cloudflare_credentials_warns(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    cfg = _config(tmp_path)
    cfg.app.notify.email_to = "me@example.org"
    cfg.app.notify.email_from = "digest@example.org"

    check = _by_name(await doctor.run_checks(cfg), "mail")

    assert check.status == "warn"
    assert "CLOUDFLARE_API_TOKEN" in check.detail


@pytest.mark.parametrize("only", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"])
async def test_mail_with_only_one_cloudflare_credential_warns(
    tmp_path: Path, monkeypatch, only: str
) -> None:
    """Sending needs both, so either one alone is the same warning as neither."""
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.setenv(only, "value-0123456789")
    cfg = _config(tmp_path)
    cfg.app.notify.email_to = "me@example.org"

    assert _by_name(await doctor.run_checks(cfg), "mail").status == "warn"


def test_mail_skips_when_only_another_notify_setting_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """Any missing notify key leaves the whole table unset, the mail keys stored or not."""
    from fakes import load_files, stored_settings

    monkeypatch.delenv("CYRIS_STORE_BACKEND", raising=False)
    cfg = load_files(
        tmp_path / "cyris.toml",
        tmp_path / "nope.yaml",
        stored_settings(omit=["notify.discord_webhook_url"]),
    )
    assert cfg.app.notify is None
    assert "notify.email_to" not in cfg.missing_settings

    assert _reported(cfg, monkeypatch).get("mail") == "skip"


async def test_a_notify_table_missing_only_the_mail_keys_is_reported_not_raised(
    tmp_path: Path, monkeypatch
) -> None:
    from fakes import load_files, stored_settings

    # The state an upgraded deployment starts in: the webhook stored, the mail keys not.
    monkeypatch.delenv("CYRIS_STORE_BACKEND", raising=False)
    cfg = load_files(
        tmp_path / "cyris.toml",
        tmp_path / "nope.yaml",
        stored_settings(omit=["notify.email_to", "notify.email_from"]),
    )

    checks = await doctor.run_checks(cfg)

    assert "notify.email_to" in _by_name(checks, "settings").detail
    assert _by_name(checks, "discord").detail == "not set — see settings"
    assert _by_name(checks, "mail").detail == "not set — see settings"


async def test_a_probe_that_spent_its_output_budget_thinking_still_passes(monkeypatch) -> None:
    """The model accepted the request; only the probe's 128 tokens ran out."""
    from cyris.adapters.gemini_client import OutputBudgetSpentError

    class ThinkingLLM:
        model = "gemini-3.8-flash"

        async def complete(self, prompt, *, max_tokens):
            raise OutputBudgetSpentError("gemini-3.8-flash returned no output")

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: ThinkingLLM())
    cfg = LLMProviderConfig(provider="gemini", model="", api_key="key")

    check = await doctor.probe_llm(cfg)

    assert check.status == "ok"
    assert "accepted the request" in check.detail


async def test_a_plain_runtime_error_still_fails_the_probe(monkeypatch) -> None:
    class BrokenLLM:
        model = "gemini-3.8-flash"

        async def complete(self, prompt, *, max_tokens):
            raise RuntimeError("returned no candidates")

    monkeypatch.setattr("cyris.bootstrap.build_llm", lambda _cfg: BrokenLLM())
    cfg = LLMProviderConfig(provider="gemini", model="", api_key="key")

    check = await doctor.probe_llm(cfg)

    assert check.status == "fail"


class TestASqliteInstallIsNeverToldToPush:
    """`settings push` and `sources push` force backend d1: on sqlite they write to Cloudflare."""

    def test_a_missing_setting_points_at_settings(self, tmp_path: Path) -> None:
        cfg = _sqlite_config(tmp_path)
        cfg.missing_settings = ["general.timezone"]

        check = doctor._check_settings(cfg)

        assert check.status == "fail"
        assert "push" not in check.fix
        assert "/settings" in check.fix

    def test_no_source_points_at_onboarding(self, tmp_path: Path) -> None:
        cfg = _sqlite_config(tmp_path)
        cfg.sources = {}

        check = doctor._check_sources(cfg)

        assert "push" not in check.fix
        assert "/onboarding" in check.fix

    def test_ignored_file_settings_point_at_settings(self, tmp_path: Path) -> None:
        config_path = tmp_path / "cyris.toml"
        config_path.write_text('[general]\ntimezone = "UTC"\n')

        [check] = doctor._check_file_settings(_sqlite_config(tmp_path), config_path)

        assert check.status == "fail"
        assert "push" not in check.fix
        assert "/settings" in check.fix
