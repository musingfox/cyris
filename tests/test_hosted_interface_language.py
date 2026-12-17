"""A hosted tenant's interface language, apart from its output language (ADR-0102).

The tenant writes `interface.language` on the hosted Worker's settings page, which keeps it in the
tenant's own database beside `digest.output_language`. The Worker words the account pages and mail,
`/authorize`, the signed-in chrome of the legal pages, the tour and the MCP tools in it
(workers/app/test); this file holds the run's side: the policy and the seed that carry the key, the
run's load that reads it, and the issue mail that keeps the issue's own language.
"""

import json
from pathlib import Path

import pytest
from fakes import SqliteD1, seed_d1_settings
from test_hosted_run_wiring import _files, _hosted_env, _through
from test_tenant_gateway import FakeGateway

from cyris import bootstrap
from cyris.adapters.hosted import keep_digest_mail
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.adapters.store.settings import D1Settings
from cyris.adapters.store.tenant_gateway import apply_hosted_schema
from cyris.config import GRADE_D_KEYS, OPTIONAL_SETTINGS, validate_setting
from cyris.domain.models import DigestContent
from cyris.i18n import translator

pytestmark = pytest.mark.integration

KEY = "interface.language"
ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "workers/app/src"
POLICY = json.loads((WORKER / "hosted_settings_policy.json").read_text("utf-8"))
SEED = json.loads((WORKER / "hosted_seed.json").read_text("utf-8"))["settings"]
TOUR = json.loads((ROOT / "src/cyris/tour_issue.json").read_text("utf-8"))["settings"]


def _issue(language: str) -> DigestContent:
    return DigestContent(
        date="2026-12-10",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=0,
        output_language=language,
    )


def _hosted_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **rows):
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    seed_d1_settings(gateway.db, **rows)
    _through(gateway, monkeypatch)
    return bootstrap.load_effective_config(*_files(tmp_path))


def test_a_tenant_writes_the_interface_language_and_the_seed_starts_it_empty() -> None:
    assert KEY in GRADE_D_KEYS
    assert KEY in POLICY["writable_settings"]
    assert KEY in OPTIONAL_SETTINGS
    # Unset is the empty string: a tenant seeded with it, and the tour's demo tenant, hold no
    # language of their own, so the page does not mark the key missing.
    assert SEED[KEY] == TOUR[KEY] == OPTIONAL_SETTINGS[KEY] == ""
    assert validate_setting(KEY, "") == ""
    assert validate_setting(KEY, "zh-Hant") == "zh-Hant"


def test_a_tenants_run_reads_the_interface_language_beside_the_output_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _hosted_load(tmp_path, monkeypatch, **{KEY: "zh-Hant", "digest.output_language": "en"})

    assert cfg.app.interface.language == "zh-Hant"
    assert cfg.app.interface_language == "zh-Hant"
    assert cfg.app.digest.output_language == "en"
    assert cfg.missing_settings == []


def test_an_empty_interface_language_falls_back_to_the_output_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _hosted_load(tmp_path, monkeypatch, **{KEY: "", "digest.output_language": "zh-Hant"})

    assert cfg.app.interface.language == ""
    assert cfg.app.interface_language == "zh-Hant"


def test_a_tenant_with_no_interface_row_still_loads_and_follows_its_output_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tenant made before the key was seeded holds no row for it; its run must still start."""
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    seed_d1_settings(gateway.db, omit=[KEY], **{"digest.output_language": "zh-Hant"})
    assert KEY not in D1Settings(gateway.db).all()
    _through(gateway, monkeypatch)

    cfg = bootstrap.load_effective_config(*_files(tmp_path))

    assert cfg.app.interface_language == "zh-Hant"
    assert cfg.missing_settings == []


async def test_the_issue_mail_keeps_the_output_language_while_the_pages_follow_the_interface(
    tmp_path: Path,
) -> None:
    """An issue is made in the output language: its mail says so whatever the interface language is,
    and only the chrome of its pages is the interface's."""
    content = _issue("zh-Hant")
    db = SqliteD1()
    apply_hosted_schema(db)

    await keep_digest_mail(db, content, "https://app.test/20261210-1", links=READER_SITE_LINKS)
    [kept] = db.query("SELECT subject, text, html FROM digest_mails").rows
    page = HtmlDigestWriter(tmp_path, language="zh-Hant", interface_language="en").render(content)

    assert '<html lang="zh-Hant"' in kept["html"]
    assert kept["subject"] == translator("zh-Hant")("mail.subject", issue="12/10")
    assert '<html lang="en"' in page
    assert translator("en")("site.settings") in page
