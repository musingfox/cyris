"""Each converted surface, rendered in English and in zh-Hant, says what that catalog says.

The skeleton of ADR-0027 converts one string on each of five surfaces: the site bar's
Settings on the digest page, the mail's Read online, the Discord message's title, the
/settings script's Discord check, and the triage server's refusal of a settings write with
no store. Every expected text is read from the catalog files, never from `cyris.i18n`; the
Discord title names the issue by the hour its run started, which no catalog words.

A container page's script formats from one file per catalog, which the page names and the
server serves under `/static/i18n/`.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from fakes import make_config

import cyris
from cyris.adapters.notify import build_discord_embeds
from cyris.adapters.output.email_digest import render_digest_email
from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.domain.models import DigestContent
from cyris.entrypoints.triage_server import (
    STATIC_DIR,
    TriageServer,
    render_labels_page,
    render_onboarding_page,
    render_settings_page,
)

pytestmark = pytest.mark.unit

LOCALES = Path(cyris.__file__).parent / "locales"
DATE = "2026-11-16"
DIGEST_URL = f"https://digest.test/{DATE}-morning"
# A requested language and the catalog its UI is worded from: Japanese has no catalog.
LANGUAGES = [("en", "en"), ("ja", "en"), ("zh-Hant", "zh-Hant")]
SURFACE_KEYS = [
    "site.settings",
    "email.read_online",
    "settings.checking_discord",
    "error.no_settings_store",
]


def _text(catalog: str, key: str) -> str:
    entry = json.loads((LOCALES / f"{catalog}.json").read_text(encoding="utf-8"))[key]
    return entry if catalog == "en" else entry["text"]


def _content(language: str) -> DigestContent:
    return DigestContent(
        date=DATE,
        period="morning",
        sources_processed=1,
        articles_received=0,
        articles_included=0,
        output_language=language,
    )


def _html_lang(html: str) -> str:
    return re.search(r'<html lang="([^"]*)">', html)[1]


def _settings_link(html: str) -> str:
    return re.search(r'<a class="label settings-link"[^>]*>([^<]*)</a>', html)[1]


def _named_file(html: str) -> str:
    return re.search(r'<meta name="i18n-catalog" content="([^"]*)">', html)[1]


def _fetch(server: TriageServer, url: str, headers: dict[str, str] | None = None):
    """The server's answer to a GET of `url`, routed by its own router."""

    async def get():
        router = server._app.router
        match = await router.resolve(make_mocked_request("GET", url))
        request = make_mocked_request("GET", url, headers=headers or {}, match_info=match)
        try:
            return await match.handler(request)
        except web.HTTPException as refusal:
            return refusal

    return asyncio.run(get())


def _served(server: TriageServer, html: str) -> dict:
    response = _fetch(server, _named_file(html))
    assert response.status == 200
    return json.loads(response.body)


def _serve(server: TriageServer, path: str, headers: dict[str, str] | None = None) -> str:
    handler = {
        "/settings": server._handle_settings_page,
        "/labels": server._handle_labels_page,
    }[path]
    response = asyncio.run(handler(make_mocked_request("GET", path, headers=headers or {})))
    return response.body.decode()


def _refusal(server: TriageServer, headers: dict[str, str] | None = None) -> dict:
    request = make_mocked_request("POST", "/api/settings/values", headers=headers or {})
    response = asyncio.run(server._settings_body(request))
    assert response.status == 409
    return json.loads(response.body)


@pytest.mark.parametrize("key", SURFACE_KEYS)
def test_each_surface_string_has_a_chinese_text_unlike_its_english(key) -> None:
    assert _text("zh-Hant", key) != _text("en", key)


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_the_digest_pages_chrome_follows_the_interface_language(
    tmp_path, language, catalog
) -> None:
    html = HtmlDigestWriter(tmp_path, language="en", interface_language=catalog).render(
        _content(language)
    )

    assert _settings_link(html) == _text(catalog, "site.settings")
    assert _html_lang(html) == catalog


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_the_raw_page_chrome_follows_the_interface_language(tmp_path, language, catalog) -> None:
    html = HtmlDigestWriter(tmp_path, language="en", interface_language=catalog).render_raw(
        DATE, "morning", [], language
    )

    assert _settings_link(html) == _text(catalog, "site.settings")
    assert _html_lang(html) == catalog


def test_an_issue_stored_with_no_language_takes_the_current_setting(tmp_path) -> None:
    html = HtmlDigestWriter(tmp_path, language="zh-Hant").render(_content(""))

    assert _settings_link(html) == _text("zh-Hant", "site.settings")
    assert _html_lang(html) == "zh-Hant"


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_the_archive_follows_the_current_setting(tmp_path, language, catalog) -> None:
    html = HtmlDigestWriter(tmp_path, language=language).render_index([f"{DATE}-morning.html"])

    assert _settings_link(html) == _text(catalog, "site.settings")
    assert _html_lang(html) == catalog


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_the_mails_read_online_follows_the_issue(language, catalog) -> None:
    html = render_digest_email(_content(language), digest_url=DIGEST_URL)

    button = re.search(r'<a class="btn primary" href="([^"]*)">([^<]*)</a>', html)
    assert button.groups() == (DIGEST_URL, _text(catalog, "email.read_online"))
    assert _html_lang(html) == catalog


def test_the_mails_design_tokens_still_reach_its_layout() -> None:
    html = render_digest_email(_content("zh-Hant"), digest_url=DIGEST_URL)

    assert re.search(r"\.wrap \{ max-width: [^;{}]+;", html)
    assert "{{" not in html


@pytest.mark.parametrize(
    ("language", "title"),
    [("en", "11/16 0800"), ("ja", "11/16 0800"), ("zh-Hant", "11/16 0800")],
)
def test_the_discord_title_follows_the_issue(language, title) -> None:
    started = datetime(2026, 11, 16, 8, 5, tzinfo=timezone(timedelta(hours=8)))
    content = _content(language).model_copy(update={"started_at": started})

    assert build_discord_embeds(content, digest_url=DIGEST_URL)[-1]["title"] == title


def test_the_discord_title_never_shows_the_period() -> None:
    content = _content("zh-Hant").model_copy(update={"period": "noon"})

    assert build_discord_embeds(content)[-1]["title"] == "11/16"


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_settings_names_the_file_of_its_saved_language(language, catalog) -> None:
    server = TriageServer(values={"digest.output_language": language})
    html = _serve(server, "/settings")

    assert _named_file(html) == f"/static/i18n/{catalog}.json"
    assert _served(server, html)["settings.checking_discord"] == {
        "tag": catalog,
        "text": _text(catalog, "settings.checking_discord"),
    }
    assert _settings_link(html) == _text(catalog, "site.settings")
    assert _html_lang(html) == catalog


@pytest.mark.parametrize("catalog", ["en", "zh-Hant"])
def test_the_file_is_json_revalidated_by_a_strong_etag(catalog) -> None:
    response = _fetch(TriageServer(), f"/static/i18n/{catalog}.json")

    assert response.status == 200
    assert response.content_type == "application/json"
    assert response.headers["Cache-Control"] == "no-cache"
    assert re.fullmatch(r'"[^"]+"', response.headers["ETag"])


@pytest.mark.parametrize("if_none_match", ["{etag}", "W/{etag}", '"other", {etag}', "*"], ids=str)
def test_the_file_answers_a_matching_if_none_match_with_304(if_none_match) -> None:
    server = TriageServer()
    url = "/static/i18n/zh-Hant.json"
    etag = _fetch(server, url).headers["ETag"]

    response = _fetch(server, url, {"If-None-Match": if_none_match.format(etag=etag)})

    assert response.status == 304
    assert response.body is None
    assert response.headers["ETag"] == etag
    assert response.headers["Cache-Control"] == "no-cache"


def test_the_file_answers_a_stale_if_none_match_in_full() -> None:
    response = _fetch(TriageServer(), "/static/i18n/en.json", {"If-None-Match": '"stale"'})

    assert response.status == 200
    assert "settings.checking_discord" in json.loads(response.body)


@pytest.mark.parametrize("tag", ["ja", "zh-TW", "zh-hant", "EN"])
def test_a_tag_with_no_catalog_of_its_own_has_no_file(tag) -> None:
    assert _fetch(TriageServer(), f"/static/i18n/{tag}.json").status == 404


def test_the_static_files_beside_the_messages_are_still_served() -> None:
    assert _fetch(TriageServer(), "/static/i18n.js").status == 200


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_a_write_with_no_store_is_refused_in_the_saved_language(language, catalog) -> None:
    body = _refusal(TriageServer(values={"digest.output_language": language}))

    assert body == {"ok": False, "error": _text(catalog, "error.no_settings_store")}


@pytest.mark.parametrize(
    ("header", "catalog"), [("zh-TW,zh;q=0.9,en;q=0.8", "zh-Hant"), ("fr", "en"), ("", "en")]
)
def test_with_no_saved_language_settings_follows_the_browser(header, catalog) -> None:
    server = TriageServer(values={})
    headers = {"Accept-Language": header} if header else {}

    html = _serve(server, "/settings", headers)

    assert _html_lang(html) == catalog
    assert _settings_link(html) == _text(catalog, "site.settings")
    assert _named_file(html) == f"/static/i18n/{catalog}.json"
    assert _served(server, html)["settings.checking_discord"]["tag"] == catalog
    assert _refusal(server, headers)["error"] == _text(catalog, "error.no_settings_store")


def test_a_saved_language_outranks_the_browsers() -> None:
    server = TriageServer(values={"digest.output_language": "en"})

    html = _serve(server, "/settings", {"Accept-Language": "zh-TW"})

    assert _html_lang(html) == "en"


def test_a_legacy_language_name_is_worded_in_english_not_by_the_browser() -> None:
    server = TriageServer(values={"digest.output_language": "Traditional Chinese"})

    html = _serve(server, "/settings", {"Accept-Language": "zh-TW"})

    assert _html_lang(html) == "en"


class _Settings:
    def set(self, values) -> None:
        pass


def test_a_saved_language_takes_effect_on_the_next_request() -> None:
    server = TriageServer(settings=_Settings(), values={"digest.output_language": "en"})
    assert _html_lang(_serve(server, "/labels")) == "en"

    assert server._store({"digest.output_language": "zh-Hant"}) is None

    assert _html_lang(_serve(server, "/labels")) == "zh-Hant"
    assert _html_lang(_serve(server, "/settings")) == "zh-Hant"
    assert _named_file(_serve(server, "/labels")) == "/static/i18n/zh-Hant.json"


def test_a_saved_interface_language_outranks_the_output_language_and_the_browser() -> None:
    server = TriageServer(values={"interface.language": "zh-Hant", "digest.output_language": "en"})

    html = _serve(server, "/settings", {"Accept-Language": "en"})

    assert _html_lang(html) == "zh-Hant"
    assert _settings_link(html) == _text("zh-Hant", "site.settings")


def test_the_interface_language_leaves_the_output_language_to_the_issues() -> None:
    server = TriageServer(values={"interface.language": "en", "digest.output_language": "zh-Hant"})

    assert _html_lang(_serve(server, "/labels")) == "en"


@pytest.mark.parametrize("interface", ["", None])
def test_an_empty_or_unsaved_interface_language_falls_to_the_output_language(interface) -> None:
    values = {"digest.output_language": "zh-Hant"}
    if interface is not None:
        values["interface.language"] = interface
    server = TriageServer(values=values)

    assert _html_lang(_serve(server, "/settings", {"Accept-Language": "en"})) == "zh-Hant"


@pytest.mark.parametrize(
    ("values", "header", "catalog"),
    [
        ({}, "zh-TW,zh;q=0.9", "zh-Hant"),
        ({"interface.language": ""}, "zh-TW,zh;q=0.9", "zh-Hant"),
        ({"interface.language": ""}, "fr", "en"),
        ({}, "", "en"),
    ],
)
def test_with_no_interface_or_output_language_the_browser_then_english_decide(
    values, header, catalog
) -> None:
    html = _serve(TriageServer(values=values), "/settings", {"Accept-Language": header})

    assert _html_lang(html) == catalog


def test_an_interface_language_with_no_catalog_renders_english() -> None:
    server = TriageServer(values={"interface.language": "ja", "digest.output_language": "zh-Hant"})

    assert _html_lang(_serve(server, "/settings", {"Accept-Language": "zh-TW"})) == "en"


def test_an_unset_interface_language_changes_no_existing_deployments_language() -> None:
    saved = {"digest.output_language": "zh-Hant"}
    before = _serve(TriageServer(values=dict(saved)), "/settings")
    after = _serve(TriageServer(values={**saved, "interface.language": ""}), "/settings")

    assert _html_lang(before) == _html_lang(after) == "zh-Hant"
    assert after == before


def test_a_saved_interface_language_takes_effect_on_the_next_request() -> None:
    server = TriageServer(settings=_Settings(), values={"digest.output_language": "en"})
    assert _html_lang(_serve(server, "/settings")) == "en"

    assert server._store({"interface.language": "zh-Hant"}) is None

    assert _html_lang(_serve(server, "/settings")) == "zh-Hant"


@pytest.mark.parametrize(
    ("interface", "output", "tag"),
    [("zh-Hant", "en", "zh-Hant"), ("", "zh-Hant", "zh-Hant"), ("", "en", "en")],
)
def test_the_archive_and_alerts_take_the_interface_language_then_the_output_language(
    tmp_path, interface, output, tag
) -> None:
    app = make_config(interface={"language": interface}, digest={"output_language": output}).app

    assert app.interface_language == tag
    html = HtmlDigestWriter(
        tmp_path, language=output, interface_language=app.interface_language
    ).render_index([f"{DATE}-morning.html"])
    assert _html_lang(html) == tag


# The browser formatter, run as the page runs it: `static/i18n.js` fetches the file the
# page's meta names, answered here with `status` and `catalog`, before `t` is exported.
RUNNER = """
import { pathToFileURL } from "node:url";
const [module, url, status, catalog, calls] = process.argv.slice(2);
const fetched = [];
const notice = { hidden: true };
globalThis.document = {
  querySelector: (selector) =>
    selector === 'meta[name="i18n-catalog"]' ? { content: url } : null,
  getElementById: (id) => id === "i18n-failed" ? notice : null,
};
globalThis.fetch = async (input) => {
  fetched.push(String(input));
  if (status === "offline") throw new TypeError("Failed to fetch");
  return new Response(catalog, { status: Number(status) });
};
let t;
try {
  ({ t } = await import(pathToFileURL(module).href));
} catch (error) {
  console.log(JSON.stringify({ fetched, shown: !notice.hidden, error: String(error.message) }));
  process.exit(0);
}
const results = JSON.parse(calls).map(([key, values]) => {
  try {
    return { text: t(key, values) };
  } catch (error) {
    return { error: String(error.message) };
  }
});
console.log(JSON.stringify({ fetched, shown: !notice.hidden, results }));
"""
URL = "/static/i18n/en.json"


def _in_browser(
    tmp_path: Path,
    catalog: dict,
    calls: list,
    url: str = URL,
    status: int | str = 200,
) -> dict:
    bun = shutil.which("bun")
    if bun is None:
        assert not os.environ.get("CI"), "CI must provide bun, which scripts/check.sh runs"
        pytest.skip("bun is not installed")
    runner = tmp_path / "runner.mjs"
    runner.write_text(RUNNER, encoding="utf-8")
    module = STATIC_DIR / "i18n.js"
    args = [url, str(status), json.dumps(catalog), json.dumps(calls)]
    result = subprocess.run(
        [bun, str(runner), str(module), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _format_in_browser(tmp_path: Path, catalog: dict, calls: list, url: str = URL) -> list[dict]:
    answer = _in_browser(tmp_path, catalog, calls, url)
    assert answer["fetched"] == [url]
    return answer["results"]


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
def test_the_settings_script_formats_its_message_as_python_words_it(
    tmp_path, language, catalog
) -> None:
    server = TriageServer(values={"digest.output_language": language})
    html = _serve(server, "/settings")

    results = _format_in_browser(
        tmp_path, _served(server, html), [["settings.checking_discord", {}]], _named_file(html)
    )

    assert results == [{"text": _text(catalog, "settings.checking_discord")}]


def test_the_browser_formatter_throws_when_the_file_is_not_served(tmp_path) -> None:
    answer = _in_browser(tmp_path, {}, [], status=404)

    assert answer["fetched"] == [URL]
    assert "404" in answer["error"]


@pytest.mark.parametrize(
    ("catalog", "status"),
    [({}, 404), ({}, "offline")],
    ids=["not served", "network down"],
)
def test_the_page_shows_its_refresh_notice_when_the_catalog_does_not_load(
    tmp_path, catalog, status
) -> None:
    answer = _in_browser(tmp_path, catalog, [], status=status)

    assert "error" in answer
    assert answer["shown"]


def test_the_page_shows_no_notice_when_the_catalog_loads(tmp_path) -> None:
    answer = _in_browser(tmp_path, {}, [])

    assert not answer["shown"]


@pytest.mark.parametrize(("language", "catalog"), LANGUAGES)
@pytest.mark.parametrize(
    "render", [render_settings_page, render_onboarding_page, render_labels_page]
)
def test_each_page_carries_the_refresh_notice_hidden_in_its_language(
    render, language, catalog
) -> None:
    text = _text(catalog, "site.text_load_failed")

    assert f'<p class="notice err" id="i18n-failed" role="alert" hidden>{text}</p>' in render(
        language
    )


def test_the_browser_formatter_throws_on_a_missing_variable_and_isolates_nothing(
    tmp_path,
) -> None:
    catalog = {"a.hello": {"tag": "en", "text": "Hello {$name}"}}

    results = _format_in_browser(
        tmp_path, catalog, [["a.hello", {}], ["a.hello", {"name": "Ada"}], ["a.absent", {}]]
    )

    assert "name" in results[0]["error"]
    assert results[1] == {"text": "Hello Ada"}
    assert "a.absent" in results[2]["error"]


def test_a_raw_page_is_chromed_in_the_interface_and_its_list_marked_as_the_output(tmp_path) -> None:
    """The companion page is an issue's page: its chrome follows the interface language, and the
    list of its articles is marked with the issue's output language (ADR-0102)."""
    html = HtmlDigestWriter(tmp_path, language="zh-Hant", interface_language="en").render_raw(
        DATE, "morning", [], "zh-Hant"
    )

    assert _html_lang(html) == "en"
    assert 'id="raw-groups" lang="zh-Hant"' in html
