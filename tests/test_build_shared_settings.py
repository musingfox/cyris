"""The shared settings page built into the hosted Worker is the one TriageServer serves (ADR-0043).

`scripts/build_shared_settings.py` renders `settings.html.j2` per catalog, at build time, with the
`/static/` files the page loads and the two parts of `GET /api/settings` only the Python side
answers. Each is held here to what a bare TriageServer serves for the same path, so the hosted
page is the local page, byte for byte, but for its links to the reader site (`ReaderSiteLinks`,
ADR-0029) and its Inbox and Account categories (ADR-0062, ADR-0061). The built file is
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

from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.entrypoints.triage_server import STATIC_DIR, TriageServer, render_settings_page
from cyris.i18n import catalogs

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


def _categories(html: str) -> list[str]:
    nav = re.search(r'<nav class="settings-nav".*?</nav>', html, re.DOTALL)[0]
    return re.findall(r'data-tab="([^"]+)"', nav)


def test_only_the_hosted_page_has_the_inbox_and_account_categories(built) -> None:
    """A local or cloud deployment has no inbox and no account: the hosted page's Inbox follows
    Sources (ADR-0062), and its Account is the last (ADR-0061)."""
    for tag, page in built["pages"].items():
        local = _categories(render_settings_page(tag))
        assert "inbox" not in local and "account" not in local
        sources = local.index("sources") + 1
        assert _categories(page["html"]) == [*local[:sources], "inbox", *local[sources:], "account"]
        assert 'data-tab="inbox"' not in render_settings_page(tag)
        assert 'id="mail-tpl"' not in render_settings_page(tag)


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
    for page in built["pages"].values():
        scripts = re.findall(r"<script>(.*?)</script>", page["html"], re.DOTALL)
        styles = re.findall(r"<style>(.*?)</style>", page["html"], re.DOTALL)
        assert scripts and styles
        assert page["script_hashes"] == [_hash(block) for block in scripts]
        assert page["style_hashes"] == [_hash(block) for block in styles]


async def test_each_file_is_what_triageserver_serves_at_its_path(built) -> None:
    for path, file in built["files"].items():
        assert file["body"].encode() == await _get(path), path


def test_the_files_are_what_the_pages_load_and_what_their_modules_import(built) -> None:
    loaded = {
        path
        for page in built["pages"].values()
        for path in re.findall(r'(?:src|href)="(/static/[^"]+)"', page["html"])
    }
    catalog_files = {f"/static/i18n/{tag}.json" for tag in catalogs()}

    assert loaded <= set(built["files"])
    assert catalog_files <= set(built["files"])
    assert {"/static/i18n.js", "/static/vendor/messageformat.js"} <= set(built["files"])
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
    assert out.read_text("utf-8") == build_script.OUT.read_text("utf-8"), (
        f"{build_script.OUT.relative_to(ROOT)} is stale: run "
        "`uv run python scripts/build_shared_settings.py` and commit the file it writes"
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
