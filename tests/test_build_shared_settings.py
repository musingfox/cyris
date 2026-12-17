"""The shared settings page built into the hosted Worker is the one TriageServer serves (ADR-0043).

`scripts/build_shared_settings.py` renders `settings.html.j2` per catalog, at build time, with the
`/static/` files the page loads and the two parts of `GET /api/settings` only the Python side
answers. Each is held here to what a bare TriageServer serves for the same path, so the hosted
page is the local page, byte for byte, but for its links to the reader site (`ReaderSiteLinks`,
ADR-0029) and its Inbox, AI tools and Account categories (ADR-0062, ADR-0067, ADR-0061). The
built file is
committed, and held here to what the script builds now. What the Worker does with the file is
`workers/app/test/hosted_shared_settings.test.js`'s.
"""

import base64
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urljoin

import pytest
from aiohttp.test_utils import make_mocked_request
from markupsafe import escape

from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.config import SETTINGS_FIELDS
from cyris.entrypoints.tour_pages import render_tour_settings
from cyris.entrypoints.triage_server import (
    STATIC_DIR,
    TriageServer,
    render_onboarding_page,
    render_settings_page,
)
from cyris.i18n import catalogs, translator

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build", ROOT / "scripts/build_shared_settings.py")
build_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_script)


@pytest.fixture(scope="module")
def built() -> dict:
    return build_script.build()


async def _get(path: str) -> bytes:
    """What a bare TriageServer answers `path` with, through its own router: a route's body, or
    the file its `/static/` resource maps the path to."""
    app = TriageServer()._app
    match = await app.router.resolve(make_mocked_request("GET", path))
    if "filename" in match:
        return (STATIC_DIR / match["filename"]).read_bytes()
    response = await match.handler(make_mocked_request("GET", path, match_info=match, app=app))
    assert response.status == 200, path
    return response.body


def _hash(text: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def test_every_catalog_has_the_page_triageserver_renders_in_it(built) -> None:
    assert set(built["pages"]) == set(catalogs())
    for tag, page in built["pages"].items():
        account = build_script.account_terms()
        assert page["html"] == render_settings_page(tag, READER_SITE_LINKS, account)


# The wizard's steps on the hosted edition: the local wizard's, but the two whose keys the
# operator holds (ADR-0064).
HOSTED_STEPS = ["basics", "sources", "first-issue"]


def _steps(html: str) -> list[str]:
    return re.findall(r'<li class="label" data-step="([^"]+)">', html)


def test_every_catalog_has_the_wizard_triageserver_renders_without_the_operators_steps(
    built,
) -> None:
    """The hosted wizard is the local one, with the reader site's links (ADR-0064), and without
    the votes step (ADR-0097): basics, sources and first issue."""
    assert set(built["onboarding"]) == set(catalogs())
    for tag, page in built["onboarding"].items():
        hidden = build_script.ONBOARDING_HIDDEN_STEPS
        hosted = render_onboarding_page(tag, READER_SITE_LINKS, hidden, agent_import=True)
        assert page["html"] == hosted
        assert _steps(page["html"]) == HOSTED_STEPS
        local = [*HOSTED_STEPS[:2], "votes", "notify", "model", HOSTED_STEPS[2]]
        assert _steps(render_onboarding_page(tag)) == local


def test_only_the_hosted_wizard_has_the_import_from_an_ai_tool_and_holds_no_token(built) -> None:
    """It connects the tool over the hosted edition's MCP endpoint (ADR-0076)."""
    for tag, page in built["onboarding"].items():
        assert 'id="o-agent"' in page["html"] and 'id="o-ways"' in page["html"]
        assert "cyris_mcp_" not in page["html"]
        local = render_onboarding_page(tag)
        assert 'id="o-agent"' not in local and 'id="o-ways"' not in local


def test_the_hidden_steps_write_only_what_the_operator_holds() -> None:
    """The notifications step writes only the notify targets a hosted run pins blank, and the
    model step's own choice is the policy's provider and model, which no tenant writes. The votes
    step is left off for another reason, the owner's (ADR-0097): the tour teaches voting on a
    digest page, and the first issue starts one step sooner."""
    policy = json.loads((ROOT / "workers/app/src/hosted_settings_policy.json").read_text("utf-8"))
    routes = {key: field["route"] for key, field in SETTINGS_FIELDS.items()}
    notify = {key for key, route in routes.items() if route in ("notify", "email")}
    model = {key for key, route in routes.items() if route == "llm"}

    assert build_script.ONBOARDING_HIDDEN_STEPS == ("notify", "model", "votes")
    assert notify and notify <= set(policy["blank_settings"])
    assert model and not (notify | model) & set(policy["writable_settings"])


def test_the_hosted_wizard_leads_to_the_reader_sites_pages(built) -> None:
    """Served at `/onboarding` on the reader host: its archive is `/issues`, and its way out the
    settings page with the wizard's exit mark."""
    for page in built["onboarding"].values():
        settings, index, brand, icon = _links(page["html"])
        assert urljoin("/onboarding", settings) == "/settings?from=onboarding"
        assert urljoin("/onboarding", index) == urljoin("/onboarding", brand) == "/issues"
        assert urljoin("/onboarding", icon) == "/favicon.svg"
        assert 'href="/settings?from=onboarding"' in page["html"]


def _categories(html: str) -> list[str]:
    nav = re.search(r'<nav class="settings-nav".*?</nav>', html, re.DOTALL)[0]
    return re.findall(r'data-tab="([^"]+)"', nav)


def test_only_the_hosted_page_has_the_inbox_ai_tools_and_account_categories(built) -> None:
    """A local or cloud deployment has no inbox, no AI tools and no account: the hosted page's
    Inbox follows Sources (ADR-0062), its AI tools come just before Account (ADR-0067), and its
    Account is the last (ADR-0061)."""
    for tag, page in built["pages"].items():
        local = _categories(render_settings_page(tag))
        assert not {"inbox", "ai-tools", "account"} & set(local)
        sources = local.index("sources") + 1
        hosted = [*local[:sources], "inbox", *local[sources:], "ai-tools", "account"]
        assert _categories(page["html"]) == hosted
        assert 'data-tab="inbox"' not in render_settings_page(tag)
        assert 'id="mail-tpl"' not in render_settings_page(tag)


# The hosted page's three entries to the demo tour, by where each sits and where it leads
# (settings.html.j2's `data-replay`); the tour's return address is in static/tour.js.
REPLAYS = {
    "tour": "/tour?step=welcome&amp;from=settings",
    "inbox": "/tour/settings?step=nl-address&amp;from=settings-inbox#inbox",
    "ai-tools": "/tour?step=ai-tool&amp;from=settings-ai-tools",
}


def test_only_the_hosted_page_offers_the_tour_again(built) -> None:
    """The hosted page's head offers the whole tour, its Inbox and AI tools heads each a chapter,
    in the catalog's words; a local or cloud page has none, and the demo settings page, built from
    the hosted one, has none either: a replay from inside the demo makes no sense."""
    for tag, page in built["pages"].items():
        t = translator(tag)
        html = page["html"]
        assert re.findall(r'<a [^>]*data-replay="([^"]+)"', html) == list(REPLAYS)
        for name, href in REPLAYS.items():
            assert f'href="{href}" data-replay="{name}">' in html
        head = html[html.index('<div class="page-head">') : html.index('<div class="settings">')]
        assert f'data-replay="tour">{escape(t("settings.replay_all"))}</a>' in head
        assert head.index("</h1>") < head.index("data-replay")
        for name, key in (
            ("inbox", "settings.replay_inbox"),
            ("ai-tools", "settings.replay_ai_tools"),
        ):
            start = re.search(rf'<section class="tab[^"]*" data-tab="{name}"', html).start()
            tab = html[start : html.index('<div class="form">', start)]
            assert tab.index('class="tab-head"') < tab.index("data-replay")
            assert f'data-replay="{name}">{escape(t(key))}</a>' in tab
        assert "data-replay" not in render_settings_page(tag)
        assert "data-replay" not in render_tour_settings(html, tag)


def _tab(html: str, name: str) -> str:
    """One category's panel of a built page, up to the next category's."""
    start = html.index(f'<section class="tab" data-tab="{name}"')
    return html[start : html.index("</section>", start)]


async def test_only_the_hosted_page_has_the_mcp_token_field_and_holds_no_token(built) -> None:
    """The reader's own MCP token is the hosted edition's (ADR-0067): a local or cloud deployment
    serves no such field, TriageServer's own /settings included, and the page as built holds no
    token, which only the answer that made one carries. The field is the AI tools category's, no
    longer Account's."""
    served = (await _get("/settings")).decode()
    for tag, page in built["pages"].items():
        local = render_settings_page(tag)
        for html in (local, served):
            assert 'id="mcp-field"' not in html
            assert 'id="agent-guide"' not in html
            assert "/api/account/mcp" not in html
        assert 'id="mcp-field"' in _tab(page["html"], "ai-tools")
        assert 'id="mcp-field"' not in _tab(page["html"], "account")
        assert "cyris_mcp_" not in page["html"]


def test_the_ai_tools_help_is_in_view_and_advanced_holds_the_key(built) -> None:
    """The caution sits under the tool guide, outside Advanced, so help is never folded
    (ui-language.md §4 settings fold); Advanced, closed as served, holds the key's controls. Each
    slot a made key fills is empty in the page as built."""
    for tag, page in built["pages"].items():
        tab = _tab(page["html"], "ai-tools")
        t = translator(tag)
        guide = tab.index('id="agent-guide"')
        fold = tab.index('<details class="more" id="agent-advanced">')
        assert guide < tab.index(str(escape(t("mcp_token.help_caution")))) < fold
        assert fold < tab.index('id="mcp-field"') < tab.index('id="mcp-create"')
        slots = ("agent-command", "agent-setup", "agent-connector-url", "agent-url", "mcp-token")
        for slot in slots:
            assert re.search(rf'<code (?:class="[^"]+" )?id="{slot}"></code>', tab), slot


def test_every_slot_the_inbox_script_fills_is_in_the_hosted_pages_mail_template(built) -> None:
    """`static/inbox.js` fills a mail's card from the page's `#mail-tpl` by its `data-` slots,
    which workers/app/test/inbox_card.test.js stands in for: each is in every hosted page."""
    script = (STATIC_DIR / "inbox.js").read_text("utf-8")
    slots = set(re.findall(r'"\[(data-[a-z-]+)\]"', script))

    assert slots
    for page in built["pages"].values():
        template = re.search(r'<template id="mail-tpl">(.*?)</template>', page["html"], re.DOTALL)
        assert template, "no mail template"
        assert {slot for slot in slots if f" {slot}" not in template[1]} == set()


def test_the_mail_template_says_why_a_held_forward_is_not_read_in_each_language(built) -> None:
    """A forward a run held for want of its original sender gets one of two error notices on its
    card (`static/inbox.js`, `noticeOf` in workers/app/src/hosted_inbox.js), each hidden until the
    card shows it, in the page's own words."""
    for tag, page in built["pages"].items():
        template = re.search(r'<template id="mail-tpl">(.*?)</template>', page["html"], re.DOTALL)
        for notice in ("attachment", "sender"):
            text = escape(catalogs()[tag].texts[f"inbox.notice_{notice}"])
            line = f'<p class="notice err" data-notice-{notice} hidden>{text}</p>'
            assert line in template[1], (tag, notice)


def test_the_account_terms_are_the_operators_commitments(tmp_path) -> None:
    """The grace period and the backups' stay the Account category states, and the newsletter
    hold and the support address the Inbox category states, are hosted_legal.json's."""
    legal = json.loads(build_script.LEGAL.read_text("utf-8"))
    changed = tmp_path / "hosted_legal.json"
    other = {**legal, "deletion_grace_days": 21, "backup_removal_hours": 25}
    changed.write_text(json.dumps(other), "utf-8")

    assert build_script.account_terms() == {
        "grace_days": str(legal["deletion_grace_days"]),
        "backup_days": str(legal["backup_days"]),
        "removal_hours": str(legal["backup_removal_hours"]),
        "most_days": str(legal["backup_days"] + 1),
        "log_days": str(legal["log_days"]),
        "hold_days": str(legal["newsletter_hold_days"]),
        "support": legal["contacts"]["support"],
    }
    assert build_script.account_terms(changed)["grace_days"] == "21"
    assert build_script.account_terms(changed)["most_days"] == str(legal["backup_days"] + 2)


def test_the_longest_stay_in_the_backups_is_the_policys() -> None:
    """The category's `most_days` is the privacy policy's `{$most}`: one formula on both sides."""
    source = (ROOT / "workers/app/src/hosted_legal.js").read_text("utf-8")

    assert re.findall(r"^export const BACKUP_MOST_DAYS = (.+);$", source, re.M) == [
        "LEGAL.backup_days + Math.ceil(LEGAL.backup_removal_hours / 24)"
    ]


def _links(html: str) -> tuple[str, str, str, str]:
    """The page's Settings, Archive, brand and icon links."""
    bar = re.search(r'<header class="site-bar">.*?</header>', html, re.DOTALL)[0]
    [settings] = re.findall(r'<a class="label settings-link" href="([^"]+)"', bar)
    [index] = re.findall(r'<a class="label archive-link" href="([^"]+)"', bar)
    [brand] = re.findall(r'<a class="brand" data-gated-href="([^"]+)"', bar)
    [icon] = re.findall(r'<link rel="icon" href="([^"]+)"', html)
    return settings, index, brand, icon


def test_the_hosted_pages_links_lead_to_the_reader_site_at_the_hosts_root(built) -> None:
    """Served at `/settings` on the reader host, it links the archive at `/issues` (ADR-0029)."""
    for page in built["pages"].values():
        settings, index, brand, icon = _links(page["html"])
        assert urljoin("/settings", settings) == "/settings"
        assert urljoin("/settings", index) == urljoin("/settings", brand) == "/issues"
        assert urljoin("/settings", icon) == "/favicon.svg"
        assert "index.html" not in page["html"]


def test_the_local_pages_links_lead_within_the_site_it_is_served_in() -> None:
    """Locally and on a cloud deployment it is served at `/settings`, beside `/index.html`."""
    for tag in catalogs():
        settings, index, brand, icon = _links(render_settings_page(tag))
        assert urljoin("/settings", settings) == "/settings"
        assert urljoin("/settings", index) == urljoin("/settings", brand) == "/index.html"
        assert urljoin("/settings", icon) == "/favicon.svg"


def test_each_page_names_the_hash_of_each_inline_block_and_no_other(built) -> None:
    for page in [*built["pages"].values(), *built["onboarding"].values()]:
        scripts = re.findall(r"<script>(.*?)</script>", page["html"], re.DOTALL)
        styles = re.findall(r"<style>(.*?)</style>", page["html"], re.DOTALL)
        assert scripts and styles
        assert page["script_hashes"] == [_hash(block) for block in scripts]
        assert page["style_hashes"] == [_hash(block) for block in styles]


async def test_each_file_is_what_triageserver_serves_at_its_path(built) -> None:
    for path, file in {**built["files"], **built["fonts"]}.items():
        binary = file.get("encoding") == "base64"
        body = base64.b64decode(file["body"]) if binary else file["body"].encode()
        assert body == await _get(path), path


def test_the_files_are_what_the_pages_load_and_what_their_modules_import(built) -> None:
    loaded = {
        path
        for page in [*built["pages"].values(), *built["onboarding"].values()]
        for path in re.findall(r'(?:src|href)="(/static/[^"]+)"', page["html"])
    }
    catalog_files = {f"/static/i18n/{tag}.json" for tag in catalogs()}

    assert loaded <= set(built["files"])
    assert catalog_files <= set(built["files"])
    assert {"/static/i18n.js", "/static/vendor/messageformat.js", "/static/onboarding.js"} <= set(
        built["files"]
    )
    assert all(path.startswith("/static/") for path in built["files"])


async def test_the_contract_parts_only_python_answers_are_triageservers(built) -> None:
    app = TriageServer()._app
    request = make_mocked_request("GET", "/api/settings", app=app)
    match = await app.router.resolve(request)
    answer = json.loads((await match.handler(request)).text)

    assert built["sent_as_shown"] == answer["sent_as_shown"]
    assert built["languages"] == answer["languages"]
    # Each provider's key is named by the first variable the build lists for it.
    for part in ("providers", "embedding_providers"):
        named = {p["name"]: p["env_var"] for p in answer[part] if p["name"] != "none"}
        assert {name: env[0] for name, env in built["key_env"][part].items()} == named


def test_no_file_outside_static_is_built() -> None:
    with pytest.raises(ValueError, match="outside"):
        build_script._static("/static/../triage_server.py")


def test_the_build_writes_the_module_the_worker_imports(tmp_path) -> None:
    out = tmp_path / "built.json"

    assert build_script.main(["--out", str(out)]) == 0
    assert json.loads(out.read_text("utf-8"))["pages"].keys() == set(catalogs())
    assert build_script.OUT == ROOT / "workers/app/src/shared_settings.build.json"
    assert STATIC_DIR.is_dir()


def test_the_committed_build_is_what_the_script_builds_now(tmp_path) -> None:
    """The Worker, vitest and every other test import the committed file, never a fresh build, so
    a template, `static/` or catalog change committed without it reaches none of them."""
    out = tmp_path / "built.json"

    assert build_script.main(["--out", str(out)]) == 0
    for fresh, committed in (
        (out, build_script.OUT),
        (tmp_path / build_script.FONTS_OUT.name, build_script.FONTS_OUT),
    ):
        assert fresh.read_text("utf-8") == committed.read_text("utf-8"), (
            f"{committed.relative_to(ROOT)} is stale: run "
            "`uv run python scripts/build_shared_settings.py` and commit the files it writes"
        )


def test_run_as_a_command_it_answers_with_argparses_usage() -> None:
    """`python scripts/build_shared_settings.py --help` reaches argparse, and writes nothing."""
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_shared_settings.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("usage:")


def test_a_long_url_in_a_mail_wraps_inside_the_inbox_panel(built) -> None:
    """The Inbox's grids take `minmax(0, 1fr)`, not the implicit auto column, which grows to the
    longest URL's min-content and pushes the panel past its column; the mail's list items wrap
    anywhere. Only the Inbox's grids are set: the shared `.panel-body`, `.block` and
    `.account-list` rules stay as the other panels have them."""
    for page in built["pages"].values():
        css = re.search(r"<style>(.*?)</style>", page["html"], re.DOTALL)[1]
        grids = (
            ".inbox-tab .form, .inbox-tab .field, .inbox-mail .panel-body,"
            " .inbox-mail .block, .inbox-mail .account-list"
        )
        assert grids + " { grid-template-columns: minmax(0, 1fr); }" in css
        assert 'class="tab inbox-tab" data-tab="inbox"' in page["html"]
        wraps = r"\.inbox-mail \.account-list li, \.inbox-mail \[data-confirm\]"
        assert re.search(wraps + r"\s*\{[^}]*overflow-wrap:\s*anywhere", css)
    style = (STATIC_DIR / "style.css").read_text("utf-8")
    assert re.search(r"\.panel-body\s*\{[^}]*display:\s*grid;[^}]*\}", style)
    assert "minmax" not in re.search(r"\.panel-body\s*\{[^}]*\}", style)[0]


def test_the_hosted_inbox_teaches_forwarding_from_gmail_in_both_languages(built) -> None:
    """The Inbox category states the whole flow (ADR-0062): subscribe with your own email, add the
    address under Gmail's Forwarding and POP/IMAP, open the verification message's link or enter its
    code, then forward only newsletters with a filter. The local page, which has no Inbox, has
    none."""
    keys = [
        "guide_label",
        "guide_subscribe",
        "guide_add",
        "guide_verify",
        "guide_filter",
        "confirm",
    ]
    for tag, page in built["pages"].items():
        for key in keys:
            assert str(escape(catalogs()[tag].texts[f"inbox.{key}"])) in page["html"], (tag, key)
        assert "Forwarding and POP/IMAP" in page["html"]
        assert "Forwarding and POP/IMAP" not in render_settings_page(tag)
