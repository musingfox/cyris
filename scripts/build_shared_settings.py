#!/usr/bin/env python3
"""Build the shared settings page, and the onboarding wizard, into the hosted Worker (ADR-0043).

The hosted Worker runs no Python, so the pages `TriageServer` renders per request from
`settings.html.j2` and `onboarding.html.j2` are rendered here, at build time, once per UI
catalog, and written with every `/static/` file they load into one JSON module the Worker imports:
`workers/app/src/shared_settings.build.json`. Git does not hold the three files this writes: the
templates, `static/` and the catalogs are their one source, and `scripts/check.sh build` runs this
before anything reads them, which the gate, `just test`, the release's hosted deploy and
`scripts/hosted.sh deploy` do (ADR-0115). A vitest or pytest run started by hand reads whatever
the last build left.

What the file holds, so the Worker serves the page exactly as the local edition does:

* `pages`: each catalog's page, with the SHA-256 of each inline script and style, which the
  Worker's policy allows and nothing else inline. Its archive and icon links are the reader
  site's (`hosted_pages.ReaderSiteLinks`, ADR-0029), and it has the Inbox and Account
  categories, whose words state the commitments and the support address of
  `workers/app/src/hosted_legal.json` (`account_terms`, ADR-0062, ADR-0061): the two ways it
  differs from the local page.
* `onboarding`: each catalog's wizard, as `pages` holds each page, with the reader site's links and
  without the steps whose keys the operator holds (`ONBOARDING_HIDDEN_STEPS`, ADR-0064) and the
  votes step (ADR-0097), and with
  the import from the reader's AI tool, which only this edition's MCP endpoint serves (ADR-0076).
* `files`: each `/static/` path a page loads and each module those import, with its type and its
  ETag; and each catalog's browser messages, `/static/i18n/<tag>.json`, as `TriageServer` serves
  them.
* `workers/app/src/shared_fonts.build.json`: each font, and the Google button's G, that a loaded
  stylesheet names, as `files` holds a file but with its body in base64 and `"encoding": "base64"`,
  in a file of its own, split off while the build was committed and the two faces' base64 would
  have taken the first one past the size a commit may hold (ADR-0115).
* `theme_script`: every page's head script, which sets the reader's theme before it paints, and
  its hash, for the pages the Worker writes itself (ADR-0114).
* `sent_as_shown` and `languages`: the two parts of `GET /api/settings` that only the Python side
  can answer, as `TriageServer` answers them; and `key_env`, the variables each provider's key is
  read from, which the Worker checks against the keys its operator set to answer `configured`.
* `workers/app/src/tour.build.json`: the tour's demo pages (ADR-0093), each catalog's as `pages`
  holds each page: its demo issue in `pages` (`tour_pages.render_tour_digest`) and its demo
  settings page in `settings_pages`, the settings page built here with the tour in it
  (`tour_pages.render_tour_settings`), which carries the answers `TriageServer` makes for its
  routes; `gmail_mail`, the invented Gmail verification mail the Worker reads with its own
  `mailView` as it serves the settings page (ADR-0098); `inbox_placeholder`, the invented address
  the mail names, which the Worker replaces with the reader's own (ADR-0100); and the `/static/`
  files the demo pages load that the settings page and the wizard do not, as `files` holds a file.
  A file of its own, split off for the same reason as the fonts' file.

Usage: `uv run python scripts/build_shared_settings.py [--out PATH]`.
"""

import argparse
import base64
import hashlib
import json
import math
import re
import sys
from collections.abc import Collection, Mapping
from pathlib import Path, PurePosixPath

from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.adapters.output.html_digest import theme_script
from cyris.entrypoints.tour_pages import (
    gmail_mail,
    inbox_placeholder,
    render_tour_digest,
    render_tour_settings,
)
from cyris.entrypoints.triage_server import (
    BROWSER_MESSAGES,
    STATIC_DIR,
    key_env,
    render_onboarding_page,
    render_settings_page,
    sent_as_shown,
)
from cyris.i18n import browser_file, catalogs
from cyris.service_layer.prompts import _language_names

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "workers/app/src/shared_settings.build.json"
LEGAL = ROOT / "workers/app/src/hosted_legal.json"
STATIC = "/static/"
TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".woff2": "font/woff2",
    ".png": "image/png",
}
# A font file, or the Google button's G (google-button.css), is binary, so the build holds it as
# base64 and says so; the Worker decodes it.
BINARY = {".woff2", ".png"}
# A font does not go into OUT: the base64 of the two faces took that file past what a commit may
# hold (the pre-commit hook's 614,400 bytes) while the build was committed (ADR-0115), so the Worker
# imports them from this file.
FONTS_OUT = ROOT / "workers/app/src/shared_fonts.build.json"
# The tour's demo pages and the files only they load, beside OUT for the same reason (ADR-0093).
TOUR_OUT = ROOT / "workers/app/src/tour.build.json"
# What a page names of this server's own: its scripts and styles, and the catalog file its meta
# names. A module's `import ... from "./x.js"` names another.
LOADS = re.compile(r'<(?:script|link)\b[^>]*\b(?:src|href)="(/static/[^"]+)"')
FONTS = re.compile(r"url\((/static/[^)]+)\)")
CATALOG = re.compile(r'<meta name="i18n-catalog" content="(/static/i18n/[^"]+)">')
IMPORTS = re.compile(r"""^\s*import\b[^;]*?\bfrom\s+["'](\./[^"']+)["']""", re.MULTILINE)
# The wizard's steps the hosted edition leaves off: notifications, whose targets a hosted run pins
# blank, and the model, whose provider and model are the policy's (ADR-0040, ADR-0055); and votes,
# which the tour teaches on a digest page while the first issue is made (ADR-0097).
# grade A: notify's and model's every choice is the operator's on the hosted edition (ADR-0064);
# votes is the owner's call to start the first issue one step sooner (ADR-0097).
ONBOARDING_HIDDEN_STEPS = ("notify", "model", "votes")
INLINE = {
    "script_hashes": re.compile(r"<script>(.*?)</script>", re.DOTALL),
    "style_hashes": re.compile(r"<style>(.*?)</style>", re.DOTALL),
}


def _hash(text: str) -> str:
    """A CSP source for an inline block: `sha256-` and the base64 of its UTF-8's digest."""
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def _etag(body: str) -> str:
    return f'"{hashlib.sha256(body.encode()).hexdigest()[:32]}"'


def _static(path: str) -> dict[str, str]:
    """One file under `static/`, by its served path, as the Worker serves it."""
    relative = PurePosixPath(path).relative_to(STATIC)
    source = (STATIC_DIR / relative).resolve()
    if not source.is_relative_to(STATIC_DIR.resolve()):
        raise ValueError(f"{path} is outside {STATIC_DIR}")
    if source.suffix in BINARY:
        body = base64.b64encode(source.read_bytes()).decode()
        return {
            "type": TYPES[source.suffix],
            "body": body,
            "etag": _etag(body),
            "encoding": "base64",
        }
    body = source.read_text(encoding="utf-8")
    return {"type": TYPES[source.suffix], "body": body, "etag": _etag(body)}


def _module_closure(paths: list[str]) -> list[str]:
    """`paths` and every module the scripts among them import, relatively, in first-seen order."""
    seen: list[str] = []
    queue = list(paths)
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.append(path)
        if path.endswith(".js"):
            body = _static(path)["body"]
            parent = PurePosixPath(path).parent
            queue += [str(parent / name.removeprefix("./")) for name in IMPORTS.findall(body)]
        elif path.endswith(".css"):
            queue += FONTS.findall(_static(path)["body"])
    return seen


def account_terms(legal_path: Path = LEGAL) -> dict[str, str]:
    """What the Account and Inbox categories state, from the operator's commitments in
    `hosted_legal.json`: the grace period, the backups' lifetime, R2's removal after it, the
    longest a deleted row stays in them (`BACKUP_MOST_DAYS` in workers/app/src/hosted_legal.js,
    which tests/test_build_shared_settings.py holds to this), the logs' period, how long mail no
    source takes waits, and the support address."""
    legal = json.loads(legal_path.read_text(encoding="utf-8"))
    most = legal["backup_days"] + math.ceil(legal["backup_removal_hours"] / 24)
    return {
        "grace_days": str(legal["deletion_grace_days"]),
        "backup_days": str(legal["backup_days"]),
        "removal_hours": str(legal["backup_removal_hours"]),
        "most_days": str(most),
        "log_days": str(legal["log_days"]),
        "hold_days": str(legal["newsletter_hold_days"]),
        "support": legal["contacts"]["support"],
    }


def _page(html: str) -> dict:
    """A built page: its HTML and the hash of each inline script and style it holds."""
    hashes = {name: [_hash(block) for block in rule.findall(html)] for name, rule in INLINE.items()}
    return {"html": html, **hashes}


def _theme_script() -> dict[str, str]:
    """The head script every page carries, and its hash, for the pages the Worker writes itself
    (the account, document, sign-in and operator pages), which allow it by that hash (ADR-0114)."""
    html = theme_script()
    [script] = INLINE["script_hashes"].findall(html)
    return {"html": html, "hash": _hash(script)}


def build() -> dict:
    pages: dict[str, dict] = {}
    onboarding: dict[str, dict] = {}
    files: dict[str, dict[str, str]] = {}
    loaded: list[str] = []
    account = account_terms()
    for tag in catalogs():
        html = render_settings_page(tag, READER_SITE_LINKS, account)
        pages[tag] = _page(html)
        wizard = render_onboarding_page(
            tag, READER_SITE_LINKS, ONBOARDING_HIDDEN_STEPS, agent_import=True
        )
        onboarding[tag] = _page(wizard)
        loaded += [path for path in LOADS.findall(html + wizard) if path not in loaded]
        served = browser_file(tag, BROWSER_MESSAGES)
        catalog_path = CATALOG.search(html)[1]
        files[catalog_path] = {
            "type": TYPES[".json"],
            "body": served.body.decode(),
            "etag": served.etag,
        }
    fonts: dict[str, dict[str, str]] = {}
    for path in _module_closure(loaded):
        (fonts if PurePosixPath(path).suffix in BINARY else files)[path] = _static(path)
    return {
        "_comment": "GENERATED by scripts/build_shared_settings.py; do not edit (ADR-0043).",
        "pages": pages,
        "onboarding": onboarding,
        "files": dict(sorted(files.items())),
        "fonts": dict(sorted(fonts.items())),
        "sent_as_shown": sent_as_shown(),
        "languages": [{"tag": tag, "name": name} for tag, name in _language_names().items()],
        "key_env": key_env(),
        "theme_script": _theme_script(),
    }


def build_tour(shared: Collection[str], settings_pages: Mapping[str, str]) -> dict:
    """The tour's demo pages per catalog, each catalog's demo settings page made from
    `settings_pages`, the settings page this script builds for it, and each `/static/` file they
    load that is not in `shared`, the paths the settings build already holds."""
    pages: dict[str, dict] = {}
    settings: dict[str, dict] = {}
    loaded: list[str] = []
    for tag in catalogs():
        html = render_tour_digest(tag)
        pages[tag] = _page(html)
        demo = render_tour_settings(settings_pages[tag], tag)
        settings[tag] = _page(demo)
        loaded += [path for path in LOADS.findall(html + demo) if path not in loaded]
    files = {path: _static(path) for path in _module_closure(loaded) if path not in shared}
    return {
        "_comment": "GENERATED by scripts/build_shared_settings.py; do not edit (ADR-0093).",
        "pages": pages,
        "settings_pages": settings,
        "gmail_mail": gmail_mail(),
        "inbox_placeholder": inbox_placeholder(),
        "files": dict(sorted(files.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    built = build()
    tour = build_tour(
        {*built["files"], *built["fonts"]},
        {tag: page["html"] for tag, page in built["pages"].items()},
    )
    fonts = {
        "_comment": "GENERATED by scripts/build_shared_settings.py; do not edit (ADR-0043).",
        "files": built.pop("fonts"),
    }
    args.out.write_text(json.dumps(built, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    args.out.with_name(FONTS_OUT.name).write_text(
        json.dumps(fonts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    args.out.with_name(TOUR_OUT.name).write_text(
        json.dumps(tour, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"{args.out}: {len(built['pages'])} pages, {len(built['files'])} files", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
