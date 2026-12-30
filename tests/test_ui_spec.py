"""Receipts that the reader-facing pages follow docs/design/ui-language.md."""

import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from html.parser import HTMLParser
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from css_rules import (
    COLOUR_EXCEPTIONS,
    COMPONENT_SELECTORS,
    PALETTE_RULES,
    REPO,
    box_shadows,
    canonical_colour,
    colour_literals,
    font_stack_literals,
    gradient_glows,
    include_sites,
    off_spec_transitions,
    off_token_radii,
    parse_style_block,
    receipt_fixtures,
    rem_values,
    spacing_literals,
    split_selector_list,
    style_attributes,
    unscaled_font_sizes,
)

import cyris.entrypoints
from cyris.adapters.output.email_digest import PALETTES, render_digest_email, tokens
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.adapters.output.html_digest import FAVICON, HtmlDigestWriter, theme_script
from cyris.domain.interest_graph import InterestEdge, InterestGraph, InterestNode
from cyris.domain.models import DigestContent
from cyris.entrypoints.triage_server import (
    TriageServer,
    render_labels_page,
    render_onboarding_page,
    render_settings_page,
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from cdp_probe import CHECK_TIMEOUT_S, DRIVER, chromium, require_node  # noqa: E402
from css_computed import find_browser  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.guard]

STYLE = Path(cyris.entrypoints.__file__).parent / "static" / "style.css"
# The tour's sheet, which the build adds to its demo issue alone (ADR-0093).
TOUR_STYLE = STYLE.with_name("tour.css")
WEBSITE = REPO / "website" / "index.html"


def _source(name: str) -> str:
    """A page or stylesheet the literal guards read; settings is the page as served."""
    if name == "style.css":
        return STYLE.read_text()
    if name == "tour.css":
        return TOUR_STYLE.read_text()
    if name == "settings":
        return render_settings_page()
    if name == "labels":
        return render_labels_page()
    if name == "interest":
        graph = InterestGraph(
            nodes=[InterestNode("agents", 2, 0, "up", 1.0), InterestNode("gpu", 0, 2, "down", 0.5)],
            edges=[InterestEdge("agents", "gpu")],
        )
        return HtmlDigestWriter("unused-by-these-tests").render_interest(
            graph, holds_active=True, generated_at="2026-10-17 08:00 UTC", clock_days=7
        )
    if name == "onboarding":
        return render_onboarding_page()
    return dict(zip(("index", "digest", "raw"), receipt_fixtures(), strict=True))[name]


GUARDED = [
    "index",
    "digest",
    "raw",
    "style.css",
    "settings",
    "labels",
    "onboarding",
    "interest",
    "tour.css",
]


def _page_in(page: str, tag: str) -> str:
    """`page` worded from catalog `tag`: an issue's in its own language, else the setting's."""
    if page == "settings":
        return render_settings_page(tag)
    if page == "labels":
        return render_labels_page(tag)
    if page == "onboarding":
        return render_onboarding_page(tag)
    writer = HtmlDigestWriter("unused-by-these-tests", language=tag)
    if page == "interest":
        graph = InterestGraph(nodes=[InterestNode("agents", 1, 0, "up", 1.0)], edges=[])
        return writer.render_interest(graph, holds_active=True, generated_at="", clock_days=7)
    if page == "index":
        return writer.render_index(["2026-01-02-morning.html"])
    if page == "raw":
        return writer.render_raw("2026-01-02", "morning", [], tag)
    content = DigestContent(
        date="2026-01-02",
        period="morning",
        sources_processed=0,
        articles_received=0,
        articles_included=0,
        output_language=tag,
    )
    return writer.render(content)


@pytest.mark.parametrize("tag", ["en", "zh-Hant"])
@pytest.mark.parametrize(
    "page", ["index", "digest", "raw", "settings", "labels", "onboarding", "interest"]
)
def test_every_page_says_its_chrome_is_in_the_catalog_it_is_worded_from(page, tag):
    html = _page_in(page, tag)

    assert re.search(r"<html\b[^>]*>", html).group() == f'<html lang="{tag}">'


def _build_script():
    """`scripts/build_shared_settings.py`, whose `account_terms` the hosted page is built with."""
    spec = importlib.util.spec_from_file_location(
        "build", REPO / "scripts/build_shared_settings.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("tag", ["en", "zh-Hant"])
def test_no_page_says_who_may_use_a_tool(tag: str) -> None:
    """Who may use a third-party tool is that tool's rule, not a line of ours (§4 import dialog)."""
    catalog = json.loads((REPO / "src" / "cyris" / "locales" / f"{tag}.json").read_text())
    keys = [
        k
        for k in catalog
        if re.fullmatch(r"onboarding\.agent_tool_\w+_who|onboarding\.agent_tool_claude_plans", k)
    ]
    assert keys == []
    # The hosted forms: the AI tools category and the import dialog exist only with these.
    hosted = {
        "settings": render_settings_page(tag, READER_SITE_LINKS, _build_script().account_terms()),
        "onboarding": render_onboarding_page(tag, READER_SITE_LINKS, agent_import=True),
    }
    assert 'id="agent-tools"' in hosted["settings"]
    assert 'id="o-agent-site"' in hosted["onboarding"]
    for html in hosted.values():
        assert "agent-who" not in html


def _render_partial(name: str) -> str:
    return HtmlDigestWriter("unused-by-these-tests").env.get_template(name).render()


FOCUS = {"outline: 1px solid var(--accent)", "outline-offset: 2px"}

REDUCED_MOTION = "@media (prefers-reduced-motion: reduce) | *, *::before, *::after"
STILL = {
    "transition: none !important",
    "animation: none !important",
    "scroll-behavior: auto !important",
}

# Section 4's interaction rules, which the components partial carries alongside
# the components themselves.
INTERACTION_KEYS = frozenset({":focus-visible", REDUCED_MOTION})


def _component_key_problems(css: str) -> list[str]:
    keys = set(parse_style_block(f"<style>{css}</style>"))
    expected = COMPONENT_SELECTORS | INTERACTION_KEYS
    return [f"extra {key}" for key in sorted(keys - expected)] + [
        f"missing {key}" for key in sorted(expected - keys)
    ]


def _focus_problems(html: str) -> list[str]:
    declarations = parse_style_block(html).get(":focus-visible")
    if declarations is None:
        return ["missing :focus-visible"]
    return [] if declarations == FOCUS else [f":focus-visible is {sorted(declarations)}"]


@pytest.fixture
async def triage() -> AsyncIterator[TestClient]:
    client = TestClient(TestServer(TriageServer()._app))
    await client.start_server()
    yield client
    await client.close()


# The faces the shared stylesheet draws with, linked ahead of it (static/fonts/README.md).
FONT_AND_STYLE = ["/static/fonts/fonts.css", "/static/style.css"]
# Settings alone adds Google's and Claude's buttons, each drawn to its provider's rules
# (ui-language.md §4).
SETTINGS_STYLES = [*FONT_AND_STYLE, "/static/google-button.css", "/static/claude-button.css"]


async def _stylesheet_hrefs(client: TestClient, path: str) -> list[str]:
    response = await client.get(path)
    assert response.status == 200
    links = re.findall(r"<link\b[^>]*>", await response.text())
    hrefs = [
        match.group(1)
        for link in links
        if 'rel="stylesheet"' in link and (match := re.search(r'href="(/static/[^"]+)"', link))
    ]
    return hrefs


async def _served_rules(client: TestClient, href: str) -> dict[str, set[str] | list[str]]:
    response = await client.get(href)
    assert response.status == 200, f"{href} answered {response.status}"
    return parse_style_block(f"<style>{await response.text()}</style>")


async def test_settings_links_only_the_shared_stylesheet_and_its_fonts(triage: TestClient) -> None:
    assert await _stylesheet_hrefs(triage, "/settings") == SETTINGS_STYLES


async def test_the_shared_stylesheet_carries_no_deck_rule(triage: TestClient) -> None:
    rules = await _served_rules(triage, "/static/style.css")
    deck_only = {".card", "#toast", "#undo-toast", ".nav-btn", "#filter-tabs .tab", ".hidden"}
    assert sorted(deck_only & set(rules)) == []


async def test_the_shared_body_rule_has_no_deck_layout(triage: TestClient) -> None:
    body = (await _served_rules(triage, "/static/style.css"))["body"]
    assert {"background: var(--bg)", "color: var(--text)"} <= set(body)
    properties = {declaration.split(":", 1)[0] for declaration in body}
    assert not properties & {"display", "overflow", "touch-action", "min-height", "font-size"}


@pytest.mark.parametrize("source", GUARDED)
def test_no_colour_literal_outside_the_spec_exceptions(source: str) -> None:
    assert colour_literals(_source(source)) == []


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{color:#e06c75}", ["#e06c75"]),
        (".x{background:rgba(198, 255, 61, 0.5)}", ["rgba(198,255,61,.5)"]),
        (".x{border:1px solid var(--x, #fff)}", ["#fff"]),
        (".x{box-shadow:0 0 12px rgba(198, 255, 61, 0.45)}", ["rgba(198,255,61,.45)"]),
        (":root{--bg:#07070a}", []),
        (".x{border-color:transparent}", []),
        (".x{color:white}", ["white"]),
        (".x{border:1px solid Red}", ["red"]),
        (".x{outline:2px solid black}", ["black"]),
        (".x{color:currentColor;background:inherit}", []),
        (".x{color:var(--red-ish)}", []),
    ],
)
def test_colour_literals_are_reported_in_canonical_form(css: str, reported: list[str]) -> None:
    assert colour_literals(css) == reported


@pytest.mark.parametrize("page", [0, 1, 2], ids=["index", "digest", "raw"])
def test_every_digest_page_shows_keyboard_focus(page: int) -> None:
    assert _focus_problems(receipt_fixtures()[page]) == []


async def test_settings_shows_keyboard_focus(triage: TestClient) -> None:
    assert (await _served_rules(triage, "/static/style.css"))[":focus-visible"] == FOCUS


def test_a_page_without_a_focus_rule_is_reported() -> None:
    assert _focus_problems("<style>a { color: var(--text); }</style>") == ["missing :focus-visible"]


@pytest.mark.parametrize("page", [0, 1, 2], ids=["index", "digest", "raw"])
def test_every_digest_page_stops_motion_on_request(page: int) -> None:
    assert parse_style_block(receipt_fixtures()[page])[REDUCED_MOTION] == STILL


async def test_settings_stops_motion_on_request(triage: TestClient) -> None:
    assert (await _served_rules(triage, "/static/style.css"))[REDUCED_MOTION] == STILL


def test_under_reduced_motion_the_interest_map_neither_breathes_nor_recedes() -> None:
    # The halos' breath and every fade stop under the global rule; receding has no rule outside
    # a no-preference block, so under reduce the stars a hover leaves out keep their opacity.
    rules = parse_style_block(_source("interest"))
    assert rules[REDUCED_MOTION] == STILL
    receding = [key for key in rules if key.endswith(".dim")]
    assert receding == ["@media (prefers-reduced-motion: no-preference) | .graph-map.focus .dim"]


# Section 4 allows one transform, the triage card's drag and fly-out, on raw and on /labels; the
# digest's hover focus moves nothing, and section 2 lists its timings as literal exceptions.
RAW_CARD_MOTION = frozenset(
    {(".card", "transition: border-color var(--t-fast), transform var(--t-fast)")}
)
HOVER_FOCUS = "@media (hover: hover) and (pointer: fine)"
HOVER_FOCUS_ITEMS = ".featured-item, .news-cluster, .headline-item"
HOVER_FOCUS_HOVERED = ".featured-item:hover, .news-cluster:hover, .headline-item:hover"
# The receding rule sits in its own block: reduced motion cancels the release delay, so under
# it nothing recedes (owner, 2026-11-12).
REDUCE = "@media (prefers-reduced-motion: reduce)"
HOVER_FOCUS_RECEDE = f"{HOVER_FOCUS} and (prefers-reduced-motion: no-preference)"
HOVER_FOCUS_RECEDING = (
    ".featured-grid:has(> .featured-item:hover) > .featured-item:not(:hover), "
    ".sand-grid:has(> .news-cluster:hover) > .news-cluster:not(:hover), "
    ".headlines-compact:has(> .headline-item:hover) > .headline-item:not(:hover)"
)
HOVER_FOCUS_TRANSITION = (
    "transition: filter 250ms ease-out var(--hover-focus-release), "
    "opacity 250ms ease-out var(--hover-focus-release), "
    "background-color var(--t-fast), border-color var(--t-fast)"
)
# The release delay is the other timing the hover focus writes: the receding and hovered states
# cancel it so only letting go waits (section 2's exception, owner 2026-11-11).
HOVER_FOCUS_NO_DELAY = "transition-delay: 0s"
DIGEST_HOVER_MOTION = frozenset(
    {
        (f"{HOVER_FOCUS} | {HOVER_FOCUS_ITEMS}", HOVER_FOCUS_TRANSITION),
        (f"{HOVER_FOCUS_RECEDE} | {HOVER_FOCUS_RECEDING}", HOVER_FOCUS_NO_DELAY),
        (f"{HOVER_FOCUS} | {HOVER_FOCUS_HOVERED}", HOVER_FOCUS_NO_DELAY),
    }
)


@pytest.mark.parametrize(
    "page", ["index", "digest", "raw", "settings", "labels", "onboarding", "tour.css"]
)
def test_every_transition_changes_colour_over_the_fast_token(page: str) -> None:
    exempt = {"raw": RAW_CARD_MOTION, "labels": RAW_CARD_MOTION, "digest": DIGEST_HOVER_MOTION}
    allowed = exempt.get(page, frozenset()) | BRAND_MARK_TURN
    assert off_spec_transitions(_source(page), allowed) == []


# The site bar's mark turns on hover, as the landing page's does (owner, 2026-12-06, §2).
BRAND_MARK_TURN = frozenset(
    {(".brand-mark .iris", "transition: transform .5s cubic-bezier(.2, .7, .2, 1)")}
)


def test_the_brand_mark_turn_is_exempt_only_on_the_brand_mark() -> None:
    turn = ".brand-mark .iris{transition:transform .5s cubic-bezier(.2, .7, .2, 1)}"
    assert off_spec_transitions(turn, BRAND_MARK_TURN) == []
    assert len(off_spec_transitions(turn)) == 1
    assert len(off_spec_transitions(turn.replace(".brand-mark .iris", ".x"), BRAND_MARK_TURN)) == 1
    assert len(off_spec_transitions(turn.replace(".5s", "2s"), BRAND_MARK_TURN)) == 1


def test_the_hover_focus_transition_is_off_spec_outside_its_exemption() -> None:
    css = f"{HOVER_FOCUS} {{ {HOVER_FOCUS_ITEMS} {{ {HOVER_FOCUS_TRANSITION} }} }}"
    assert len(off_spec_transitions(css)) == 1
    assert off_spec_transitions(css, DIGEST_HOVER_MOTION) == []
    bare = f"{HOVER_FOCUS_ITEMS} {{ {HOVER_FOCUS_TRANSITION} }}"
    assert len(off_spec_transitions(bare, DIGEST_HOVER_MOTION)) == 1
    # The cancelled delay is exempt only on the two hover-focus rules, and only as 0s.
    for media, selector in (
        (HOVER_FOCUS_RECEDE, HOVER_FOCUS_RECEDING),
        (HOVER_FOCUS, HOVER_FOCUS_HOVERED),
    ):
        rule = f"{media} {{ {selector} {{ {HOVER_FOCUS_NO_DELAY} }} }}"
        assert len(off_spec_transitions(rule)) == 1
        assert off_spec_transitions(rule, DIGEST_HOVER_MOTION) == []
    stray = f"{HOVER_FOCUS} {{ .card {{ {HOVER_FOCUS_NO_DELAY} }} }}"
    assert len(off_spec_transitions(stray, DIGEST_HOVER_MOTION)) == 1
    slower = f"{HOVER_FOCUS} {{ {HOVER_FOCUS_HOVERED} {{ transition-delay: 2s }} }}"
    assert len(off_spec_transitions(slower, DIGEST_HOVER_MOTION)) == 1


CARD_MOTION = ".card{transition:border-color var(--t-fast), transform var(--t-fast)}"


def test_the_card_transform_is_off_spec_without_its_exemption() -> None:
    assert len(off_spec_transitions(CARD_MOTION)) == 1


def test_the_card_transform_passes_only_with_its_exemption() -> None:
    assert off_spec_transitions(CARD_MOTION, RAW_CARD_MOTION) == []


@pytest.mark.parametrize(
    "css",
    [
        ".card{transition:all var(--t-fast)}",
        ".card{transition:border-color 150ms, transform 150ms}",
        ".card.dragging{transition:transform var(--t-fast)}",
    ],
)
def test_the_card_exemption_covers_no_other_transition(css: str) -> None:
    assert len(off_spec_transitions(css, RAW_CARD_MOTION)) == 1


# No hover moves anything but the brand mark's turn: the digest's hover focus recedes the rest of
# a layer and moves nothing (owner, 2026-12-19).
BRAND_MARK_HOVER = ".brand:hover .brand-mark .iris"


@pytest.mark.parametrize("page", [0, 1, 2], ids=["index", "digest", "raw"])
def test_no_hover_moves_anything_but_the_brand_mark(page: int) -> None:
    rules = parse_style_block(receipt_fixtures()[page])
    moved = {
        key
        for key, declarations in rules.items()
        if ":hover" in key and _declared(declarations, "transform")
    }
    assert moved == {BRAND_MARK_HOVER}


def test_the_hover_focus_recedes_the_rest_of_a_layer_around_the_item_under_the_pointer() -> None:
    digest = _parsed("digest")
    assert digest[f"{HOVER_FOCUS_RECEDE} | {HOVER_FOCUS_RECEDING}"] == {
        "filter: blur(var(--hover-focus-blur)) grayscale(var(--hover-focus-grayscale))",
        "opacity: var(--hover-focus-opacity)",
        "transition-delay: 0s",
    }
    # The item under the pointer neither glows nor moves (owner, 2026-12-19).
    assert digest[f"{HOVER_FOCUS} | {HOVER_FOCUS_HOVERED}"] == {
        "border-radius: var(--r-card)",
        "transition-delay: 0s",
        "background: var(--surface)",
    }
    assert digest[f"{HOVER_FOCUS} | {HOVER_FOCUS_ITEMS}"] == {HOVER_FOCUS_TRANSITION}
    # No rule blurs on a bare container hover: a pointer in a gap changes nothing.
    assert not [k for k in digest if ":hover >" in k and ":not(:hover)" in k]
    # Reduced motion recedes nothing: the receding rule is only ever in a no-preference block,
    # so no block that applies under reduce blurs, dims, scales or grays an item.
    receding = [k for k in digest if ":not(:hover)" in k]
    assert receding == [f"{HOVER_FOCUS_RECEDE} | {HOVER_FOCUS_RECEDING}"]
    assert not [
        k for k in digest if "(prefers-reduced-motion: reduce)" in k and ":not(:hover)" in k
    ]
    for key, declarations in digest.items():
        if key.startswith(REDUCE):
            assert not [d for d in declarations if d.split(":")[0] in ("filter", "opacity")]


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{transition:color 0.15s}", 1),
        (".x{transition:color var(--t-fast), transform var(--t-fast)}", 1),
        (".x{transition:all var(--t-fast)}", 1),
        (".x{transition-duration:200ms}", 1),
        (".x{transition:background-color var(--t-fast), border-color var(--t-fast)}", 0),
        ("*{transition:none !important}", 0),
    ],
)
def test_an_off_spec_transition_is_reported(css: str, reported: int) -> None:
    assert len(off_spec_transitions(css)) == reported


def test_no_keyframes_override_is_left_under_reduced_motion() -> None:
    _, digest, _ = receipt_fixtures()
    prefix = "@media (prefers-reduced-motion: reduce) | @keyframes"
    assert [key for key in parse_style_block(digest) if key.startswith(prefix)] == []


PROMOTE_KEYS = (
    ".promote-btn.done",
    ".promote-btn.error",
    ".vote-group",
    ".settings-link",
)


@pytest.mark.parametrize("page", ["digest", "raw"])
def test_a_failed_vote_is_marked_in_warn(page: str) -> None:
    html = dict(zip(("index", "digest", "raw"), receipt_fixtures(), strict=True))[page]
    assert parse_style_block(html)[".promote-btn.error"] == {
        "color: var(--warn)",
        "border-color: var(--warn)",
        "background: var(--warn-tint)",
    }
    assert "#e06c75" not in html
    assert "224, 108, 117" not in html


@pytest.mark.parametrize("page", ["digest", "raw"])
@pytest.mark.parametrize("state", ["done", "error"])
def test_hover_keeps_a_voted_buttons_state_colour(page: str, state: str) -> None:
    # The secondary button's hover outranks .promote-btn.done by specificity alone, so the
    # state has to name :hover itself or hovering repaints a cast vote as unvoted.
    html = dict(zip(("index", "digest", "raw"), receipt_fixtures(), strict=True))[page]
    rules = parse_style_block(html)
    colour = next(d for d in rules[f".promote-btn.{state}"] if d.startswith("color:"))
    assert rules[f".promote-btn.{state}:hover"] == {colour}


@pytest.mark.parametrize("key", PROMOTE_KEYS)
def test_digest_and_raw_style_votes_identically(key: str) -> None:
    _, digest, raw = receipt_fixtures()
    assert parse_style_block(digest)[key] == parse_style_block(raw)[key]


@pytest.mark.parametrize("page", [1, 2], ids=["digest", "raw"])
def test_vote_buttons_are_small_secondary_buttons(page: int) -> None:
    html = receipt_fixtures()[page]
    buttons = re.findall(r"<button\b[^>]*data-vote=[^>]*>", html)
    assert buttons
    assert all('class="btn sm secondary promote-btn"' in button for button in buttons)
    named = {'data-vote="up"': "More like this", 'data-vote="down"': "Less like this"}
    for button in buttons:
        [label] = [label for vote, label in named.items() if vote in button]
        assert f'aria-label="{label}" aria-pressed="false"' in button
    copied = {".promote-btn", ".promote-btn:hover", ".promote-btn:disabled"}
    assert sorted(copied & set(parse_style_block(html))) == []


def test_votes_stay_hidden_until_authorized() -> None:
    _, digest, _ = receipt_fixtures()
    assert ".vote-group { display: none;" in digest
    assert ".settings-link { display: none;" in digest


@pytest.mark.parametrize("template", ["digest.html.j2", "raw.html.j2"])
def test_the_vote_partial_takes_no_parameters(template: str) -> None:
    env = HtmlDigestWriter("unused-by-these-tests").env
    assert include_sites(env, template)["_promote.css.j2"] == {}


def test_the_components_partial_defines_exactly_the_listed_components() -> None:
    assert _component_key_problems(_render_partial("_components.css.j2")) == []


def test_a_rule_outside_the_component_list_is_reported_as_extra() -> None:
    planted = _render_partial("_components.css.j2") + "\n.row { padding: 0; }"
    assert _component_key_problems(planted) == ["extra .row"]


BUTTON_SOURCES = ["_components.css.j2", "style.css"]

# :where keeps the guard's specificity at zero. A plain :not(:disabled) would lift
# the secondary hover above .promote-btn.done:hover and repaint a cast vote.
ENABLED = ":where(:not(:disabled))"


def _button_rules(source: str) -> dict[str, set[str] | list[str]]:
    css = _render_partial(source) if source.endswith(".j2") else STYLE.read_text()
    return parse_style_block(f"<style>{css}</style>")


def _unguarded_button_hovers(rules: dict[str, set[str] | list[str]]) -> list[str]:
    return sorted(
        selector
        for key in rules
        for selector in split_selector_list(key)
        if selector.startswith(".btn") and ":hover" in selector and ENABLED not in selector
    )


@pytest.mark.parametrize("source", BUTTON_SOURCES)
def test_a_disabled_button_does_not_change_on_hover(source: str) -> None:
    rules = _button_rules(source)
    assert [key for key in rules if key.startswith(".btn") and ":hover" in key]
    assert _unguarded_button_hovers(rules) == []


def test_an_unguarded_button_hover_is_reported() -> None:
    rules = parse_style_block(
        "<style>.btn.primary:hover{a:1} .btn.danger:where(:not(:disabled)):hover,"
        " .btn.danger:not(:disabled):hover{b:2}</style>"
    )
    assert _unguarded_button_hovers(rules) == [
        ".btn.danger:not(:disabled):hover",
        ".btn.primary:hover",
    ]


@pytest.mark.parametrize("source", BUTTON_SOURCES)
def test_a_pressed_button_only_lowers_its_opacity(source: str) -> None:
    pressed = {key: d for key, d in _button_rules(source).items() if ":active" in key}
    # The toggle tile is pressed as a button is (ui-language.md §4); it is never disabled.
    assert pressed == {f".btn{ENABLED}:active": {"opacity: .7"}, ".tile:active": {"opacity: .7"}}


def test_every_website_button_lowers_its_opacity_when_pressed() -> None:
    # The waitlist's button is disabled while it sends, so `.btn` carries the app's guard; the
    # story's chapter buttons (`.dock-btn`) are pressed as every other button is.
    pressed = {
        key: d for key, d in parse_style_block(WEBSITE.read_text()).items() if ":active" in key
    }
    assert pressed == {
        ".btn:where(:not(:disabled)):active, .language-toggle:active, .theme-toggle:active,"
        " .icon-link:active, .dock-btn:active": {"opacity: .7"}
    }


class _Anchors(HTMLParser):
    """Every <a>'s attributes, including the anchors inside a ``data-zh`` translation."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[dict[str, str | None]] = []
        self.translations: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.anchors.append(dict(attrs))
        if (translation := dict(attrs).get("data-zh")) is not None:
            self.translations.append(translation)


def test_every_website_link_off_the_page_opens_a_new_tab() -> None:
    parser = _Anchors()
    parser.feed(WEBSITE.read_text())
    for translation in parser.translations:
        parser.feed(translation)
    leaving = [a for a in parser.anchors if not a["href"].startswith("#") and "hreflang" not in a]

    assert leaving
    assert [
        a["href"] for a in leaving if (a.get("target"), a.get("rel")) != ("_blank", "noopener")
    ] == []


def test_the_digest_keeps_its_stats_rows_to_the_stats_card() -> None:
    # The stats card writes <div class="row">, so a shared `.row` would restyle it.
    rules = parse_style_block(receipt_fixtures()[1])
    assert ".row" not in rules
    assert ".stats-card .row" in rules


def test_the_digest_score_pill_is_the_component() -> None:
    _, digest, _ = receipt_fixtures()
    assert parse_style_block(digest)[".pill.score"] == {
        "color: var(--accent)",
        "border-color: var(--accent-dim)",
        "background: var(--accent-tint)",
    }


def test_raw_states_are_the_component() -> None:
    _, _, raw = receipt_fixtures()
    rules = parse_style_block(raw)
    assert rules[".state.rejected"] == {"color: var(--text-dim)"}
    assert rules[".state.pending"] == {"color: var(--text-dim)"}
    assert "#6b4a4a" not in raw


async def _served(client: TestClient, path: str) -> str:
    response = await client.get(path)
    assert response.status == 200, f"{path} answered {response.status}"
    return await response.text()


def _site_bar(html: str) -> str:
    match = re.search(r'<header class="site-bar">.*?</header>', html, re.DOTALL)
    assert match, "no site bar"
    return match.group(0)


async def test_settings_opens_with_the_digest_site_bar_marking_settings(
    triage: TestClient,
) -> None:
    env = HtmlDigestWriter("unused-by-these-tests").env
    expected = env.get_template("_site_bar.html.j2").render(
        current="settings", settings_path="settings"
    )
    page = await _served(triage, "/settings")
    assert page.count('<header class="site-bar">') == 1
    assert _site_bar(page) == _site_bar(expected)
    assert '<script type="module" src="/static/settings.js"></script>' in page


def test_onboarding_opens_with_the_digest_site_bar_leading_out_of_the_wizard() -> None:
    env = HtmlDigestWriter("unused-by-these-tests").env
    expected = env.get_template("_site_bar.html.j2").render(current="onboarding")
    page = _source("onboarding")
    assert page.count('<header class="site-bar">') == 1
    assert _site_bar(page) == _site_bar(expected)
    # Settings would send a deployment with no source back here, so the bar's own
    # link carries the wizard's exit mark (ui-language.md §6 onboarding).
    assert '<a class="label settings-link" href="/settings?from=onboarding">' in page
    assert '<script type="module" src="/static/onboarding.js"></script>' in page


@pytest.mark.parametrize("worker", ["hosted_account.js", "hosted_legal.js"])
def test_a_hosted_page_that_writes_its_own_site_bar_draws_the_templates_mark(worker: str) -> None:
    env = HtmlDigestWriter("unused-by-these-tests").env
    bar = env.get_template("_site_bar.html.j2").render()
    mark = re.search(r'<svg class="brand-mark".*?</svg>', bar, re.DOTALL)[0]
    source = (REPO / "workers/app/src" / worker).read_text(encoding="utf-8")
    assert f'{mark}<span class="brand-name">Cyris</span>' in source


def test_the_sign_in_buttons_mark_is_the_templates_ring() -> None:
    bar = HtmlDigestWriter("unused-by-these-tests").env.get_template("_site_bar.html.j2").render()
    shapes = re.search(r'<svg class="brand-mark"[^>]*>(.*?)</svg>', bar, re.DOTALL)[1]
    source = (REPO / "workers/app/src/hosted_login.js").read_text(encoding="utf-8")
    assert f'focusable="false">{shapes}</svg>' in source


def test_onboarding_links_only_the_shared_stylesheet_and_its_fonts() -> None:
    hrefs = re.findall(r'<link\b[^>]*href="(/static/[^"]+)"', _source("onboarding"))
    assert hrefs == FONT_AND_STYLE


def test_onboarding_is_one_column_at_the_prose_measure() -> None:
    rules = parse_style_block(_source("onboarding"))
    assert "max-width: var(--measure)" in rules[".page"]


def test_onboarding_has_no_breakpoint_but_the_specs_phone_one() -> None:
    rules = parse_style_block(_source("onboarding"))
    # The waiting page's ring turns (spec section 6).
    spec = {"@media (max-width: 720px)", "@keyframes wait-turn"}
    assert {key.split(" | ")[0] for key in rules if "@" in key} <= spec


WIZARD_SHADOWS = frozenset(
    {
        (".step", "box-shadow: var(--shadow-card)"),
        (".agent", "box-shadow: var(--shadow-card)"),
        # The opening's stacked-card edge, drawn offset and unblurred: a layered look, no glow.
        (
            ".opening-stack",
            "box-shadow: 3px -3px 0 -1px var(--bg-elev), 3px -3px 0 0 var(--text-dim)",
        ),
    }
)


def test_the_wizard_draws_only_the_card_shadow_and_the_primary_glow() -> None:
    """Spec section 1.2 (owner, 2026-12-06): the step card and the primary button, by token; and
    the waiting page's ring of light (owner, 2026-12-09)."""
    source = _source("onboarding")
    glows = [glow for glow in gradient_glows(source) if not glow.startswith(".wait-ring::before |")]
    assert box_shadows(source, WIZARD_SHADOWS) + glows == []


async def test_settings_links_nowhere_near_triage(triage: TestClient) -> None:
    assert "/triage" not in await _served(triage, "/settings")


async def test_the_settings_template_is_not_served_as_a_static_file(triage: TestClient) -> None:
    assert (await triage.get("/static/settings.html")).status == 404


async def test_settings_never_forces_a_smooth_scroll(triage: TestClient) -> None:
    assert 'scrollIntoView({behavior: "smooth"})' not in await _served(
        triage, "/static/settings.js"
    )


def _motion_without_preference(script: str) -> list[str]:
    """Name each line that sets a scroll behaviour without asking about reduced motion."""
    return [
        line.strip()
        for line in script.splitlines()
        if "behavior" in line and "prefers-reduced-motion: reduce" not in line
    ]


def test_a_scroll_that_ignores_reduced_motion_is_reported() -> None:
    planted = 'el.scrollIntoView({behavior: "smooth"});'
    assert _motion_without_preference(planted) == [planted]
    assert _motion_without_preference("route();") == []


async def test_every_settings_scroll_asks_for_the_reduced_motion_preference(
    triage: TestClient,
) -> None:
    script = await _served(triage, "/static/settings.js")
    assert _motion_without_preference(script) == []


async def test_each_settings_form_names_its_category(triage: TestClient) -> None:
    ids = set(re.findall(r'\bid="([^"]+)"', await _served(triage, "/settings")))
    for category in ("model", "digest", "pipeline", "notify"):
        assert {f"{category}-form", f"save-{category}", f"{category}-result"} <= ids
    assert ids.isdisjoint({"form", "save", "result"})


def _literal_scroll_offsets(script: str) -> list[str]:
    """Name each line that scrolls by a pixel count written into the script (§1.6)."""
    return [line.strip() for line in script.splitlines() if re.search(r"\bscroll\w*\s*=.*\d", line)]


def test_a_literal_scroll_offset_is_reported() -> None:
    planted = "nav.scrollLeft = link.offsetLeft - 16;"
    assert _literal_scroll_offsets(planted) == [planted]
    assert _literal_scroll_offsets("nav.scrollLeft = link.offsetLeft - gutter;") == []


async def test_settings_scrolls_by_the_spacing_tokens(triage: TestClient) -> None:
    assert _literal_scroll_offsets(await _served(triage, "/static/settings.js")) == []


def _uses_confirm(script: str) -> bool:
    return re.search(r"\bconfirm\(", script) is not None


def test_a_browser_confirm_dialog_is_reported() -> None:
    assert _uses_confirm("if (!confirm(x)) return;")
    assert not _uses_confirm('retire.textContent = "Confirm retire";')


@pytest.mark.parametrize("path", ["/settings", "/static/settings.js"])
async def test_settings_never_asks_the_browser_to_confirm(triage: TestClient, path: str) -> None:
    assert not _uses_confirm(await _served(triage, path))


def test_the_onboarding_script_keeps_the_scroll_and_dialog_rules() -> None:
    script = (STYLE.parent / "onboarding.js").read_text()
    assert _motion_without_preference(script) == []
    assert _literal_scroll_offsets(script) == []
    assert not _uses_confirm(script)
    assert not _uses_confirm(_source("onboarding"))


# The settings categories and their order; docs/design/ui-language.md §6 points here. Inbox, AI
# tools and Account are the hosted edition's alone (ADR-0062, ADR-0067, ADR-0061): only the page the
# hosted Worker serves has them.
SETTINGS_HASHES = [
    "#model",
    "#digest",
    "#interface",
    "#pipeline",
    "#notifications",
    "#sources",
    "#inbox",
    "#tracking",
    "#ai-tools",
    "#account",
]
HOSTED_ONLY_HASHES = ["#inbox", "#ai-tools", "#account"]
# The page the hosted Worker serves, built from this template by scripts/build_shared_settings.py.
HOSTED_PAGES = json.loads(
    (Path(__file__).resolve().parents[1] / "workers/app/src/shared_settings.build.json").read_text(
        "utf-8"
    )
)["pages"]


def _categories(page: str) -> list[str]:
    nav = re.search(r'<nav class="settings-nav".*?</nav>', page, re.DOTALL)
    assert nav, "no category list"
    return re.findall(r'href="([^"]+)"', nav.group(0))


def _hash_targets(html: str) -> set[str]:
    """The element ids a category hash would scroll to, which it must never do."""
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    return ids & {category.lstrip("#") for category in SETTINGS_HASHES}


def test_an_element_named_like_a_category_is_reported() -> None:
    assert _hash_targets('<input id="model">') == {"model"}


async def test_the_category_list_links_every_category_hash(triage: TestClient) -> None:
    local = [category for category in SETTINGS_HASHES if category not in HOSTED_ONLY_HASHES]

    assert _categories(await _served(triage, "/settings")) == local
    for tag, page in HOSTED_PAGES.items():
        assert _categories(page["html"]) == SETTINGS_HASHES, tag


async def test_no_settings_element_is_a_category_hash_target(triage: TestClient) -> None:
    assert _hash_targets(await _served(triage, "/settings")) == set()
    for tag, page in HOSTED_PAGES.items():
        assert _hash_targets(page["html"]) == set(), tag


async def test_a_hidden_settings_field_stays_hidden_whatever_its_display(
    triage: TestClient,
) -> None:
    assert await _stylesheet_hrefs(triage, "/settings") == SETTINGS_STYLES
    rules = await _served_rules(triage, "/static/style.css")
    assert rules["[hidden]"] == {"display: none !important"}


async def test_settings_loads_the_display_font_from_its_own_server(triage: TestClient) -> None:
    page = await _served(triage, "/settings")
    assert 'href="/static/fonts/fonts.css"' in page
    assert not re.search(r'(?:href|src)="https?://', page)
    faces = await _served(triage, "/static/fonts/fonts.css")
    for family in ("Geist", "Geist Mono"):
        assert re.search(rf"font-family: '{family}';[^}}]*font-weight: 100 900", faces)
    for path in re.findall(r"url\((/static/[^)]+)\)", faces):
        assert (await triage.get(path)).status == 200, path


def _declared(rules: set[str] | list[str], prop: str) -> list[str]:
    return [d.split(":", 1)[1].strip() for d in rules if d.split(":", 1)[0] == prop]


@pytest.mark.parametrize("page", [0, 1, 2], ids=["index", "digest", "raw"])
def test_the_brand_mark_is_the_brand_lime_on_its_plate(page: int) -> None:
    rules = parse_style_block(receipt_fixtures()[page])
    mark = rules[".brand-mark"]
    assert _declared(mark, "fill") == ["var(--iris)"]
    assert _declared(rules[".brand-mark .plate"], "fill") == ["var(--iris-plate)"]
    assert _declared(rules[".brand-mark .plate"], "stroke") == ["var(--iris-rim)"]
    assert _declared(mark, "box-shadow") == []
    assert _declared(mark, "animation") == []


def test_no_palette_recolours_the_brand_mark() -> None:
    assert {name: tokens()[name] for name in BRAND} == BRAND
    assert all(BRAND.keys().isdisjoint(palette) for palette in PALETTES.values())


CARD_SHADOW = "box-shadow: var(--shadow-card)"

# Spec section 1.2, decision 3 (owner, 2026-12-06): --shadow-card goes only on a surface raised over
# the page. A resting reading card, such as a Topics card, is not one.
RAISED_SURFACES = {
    "index": {".front-card"},
    "digest": {".topic-dialog", ".source-dialog"},
    "raw": {".card"},
    "labels": {".card"},
    "style.css": set(),
    "settings": set(),
    "interest": set(),
    # The tour's coach, its demo link's line and its next-issue explainer, raised over the page (§1
    # principle 2, §4 coach and next-issue explainer).
    "tour.css": {".tour-coach", ".tour-toast", ".tour-next"},
}


# The tour pointer's two glows (spec §1 principle 2, §4 tour pointer; owner, 2026-12-13), each its
# token on its own rule, and nowhere else.
TOUR_GLOWS = frozenset(
    {
        (".tour-glow-explained", "box-shadow: var(--glow-tour-explained)"),
        (".tour-glow-control", "box-shadow: var(--glow-tour-control)"),
    }
)


def _shadow_exemptions(page: str) -> frozenset[tuple[str, str]]:
    raised = {(selector, CARD_SHADOW) for selector in RAISED_SURFACES[page]}
    tour = TOUR_GLOWS if page == "tour.css" else frozenset()
    return frozenset(raised) | tour


@pytest.mark.parametrize("page", sorted(RAISED_SURFACES))
def test_only_a_raised_surface_or_the_tour_pointer_casts_a_shadow(page: str) -> None:
    """Spec section 1.2: a shadow is only a raised card's, one of RAISED_SURFACES, and a glow
    only the tour pointer's."""
    source = _source(page)
    assert box_shadows(source, _shadow_exemptions(page)) + gradient_glows(source) == []


def test_only_the_tours_raised_surfaces_cast_the_card_shadow() -> None:
    """The coach, the demo link's line and the next-issue explainer, and nothing else of the tour,
    are raised (§1.2)."""
    cast = {
        key
        for key, declarations in parse_style_block(f"<style>{_source('tour.css')}</style>").items()
        if CARD_SHADOW in declarations
    }
    assert cast == RAISED_SURFACES["tour.css"]


_SHADOW_PROPS = ("box-shadow", "text-shadow", "filter", "-webkit-filter")
_SOFT_RING = re.compile(r"(?:^|,)\s*(?:inset\s+)?0\s+0\s+0\s")


def _tour_glows_off_token(css: str, js: str) -> list[str]:
    """What lights the tour other than its two glow tokens on their own rules: another shadow, a
    drop-shadow, or a shadow or filter its script writes."""
    found = [
        f"{key} | {declaration}"
        for key, declarations in parse_style_block(f"<style>{css}</style>").items()
        for declaration in declarations
        if declaration.split(":", 1)[0].strip() in _SHADOW_PROPS and "drop-shadow" in declaration
    ]
    found += box_shadows(
        css, frozenset({(s, CARD_SHADOW) for s in RAISED_SURFACES["tour.css"]}) | TOUR_GLOWS
    )
    found += re.findall(r"style\.(?:boxShadow|textShadow|filter)\b|drop-shadow|box-shadow", js)
    return found


def test_the_tour_glows_only_through_its_tokens() -> None:
    """Spec §1 principle 2 and §4 tour pointer: the pointer is lit by `--glow-tour-explained` and
    `--glow-tour-control` alone, declared with the other tokens, and soft: no unblurred ring that
    reads as an outline."""
    js = (STYLE.parent / "tour.js").read_text() + (STYLE.parent / "tour_route.js").read_text()
    assert _tour_glows_off_token(_source("tour.css"), js) == []
    # A halo, not a frame: each glow fills its own box from the accent, so its light has no hollow
    # middle and no band where it starts.
    rules = parse_style_block(f"<style>{_source('tour.css')}</style>")
    for selector, _ in TOUR_GLOWS:
        fills = [d for d in rules[selector] if d.startswith("background:")]
        assert len(fills) == 1 and "var(--accent)" in fills[0], selector
    token_sources = (_render_partial("_tokens.css.j2"), STYLE.read_text())
    for source in token_sources:
        declared = dict(
            d.split(":", 1)
            for d in parse_style_block(f"<style>{source}</style>")[":root"]
            if d.startswith("--glow-tour-")
        )
        assert set(declared) == {"--glow-tour-explained", "--glow-tour-control"}
        for name, value in declared.items():
            assert "var(--accent)" in value, name
            assert not _SOFT_RING.search(value.strip()), f"{name} draws a hard ring: {value}"


@pytest.mark.parametrize(
    ("css", "js", "reported"),
    [
        (".tour-glow-explained{box-shadow:var(--glow-tour-explained)}", "", 0),
        (".tour-glow-explained{box-shadow:0 0 18px 4px var(--accent)}", "", 1),
        (".tour-glow{box-shadow:var(--glow-tour-control)}", "", 1),
        (".tour-line{filter:drop-shadow(0 0 4px var(--accent))}", "", 1),
        (".tour-line{filter:blur(.4px)}", "", 0),
        ("", "glow.style.boxShadow = x;", 1),
        ("", "lines.filter(Boolean);", 0),
    ],
)
def test_a_tour_glow_off_its_tokens_is_reported(css: str, js: str, reported: int) -> None:
    assert len(_tour_glows_off_token(css, js)) == reported


# Spec §4 Interaction, the tour's exception (owner, 2026-12-13): the tour moves by script, through
# the Web Animations API, and under reduced motion not at all.
_CSS_MOTION = re.compile(
    r"@keyframes|\banimation(?:-[\w-]+)?\s*:|\btransition(?:-[\w-]+)?\s*:[^;}]*transform"
)
_ANIMATE_CALL = re.compile(r"\.animate\(")


def _tour_motion_off_script(css: str, js: str) -> list[str]:
    """What moves the tour outside its one script door: CSS motion, or an animation started
    anywhere but the reduced-motion-guarded `play`."""
    found = _CSS_MOTION.findall(css)
    play = re.search(r"const play = \([^)]*\) =>\s*reduced\.matches \? null : node\.animate\(", js)
    if not play or 'matchMedia("(prefers-reduced-motion: reduce)")' not in js:
        found.append("no reduced-motion guarded play")
    found += [m.group() for m in _ANIMATE_CALL.finditer(js)][1:]
    return found


def test_the_tour_moves_only_by_script() -> None:
    js = (STYLE.parent / "tour.js").read_text()
    assert _tour_motion_off_script(_source("tour.css"), js) == []
    assert off_spec_transitions(_source("tour.css")) == []


@pytest.mark.parametrize(
    ("css", "js", "reported"),
    [
        (".x{animation:glow 2s}", "", 1),
        ("@keyframes glow{to{opacity:1}}", "", 1),
        (".x{transition:transform .2s}", "", 1),
        ("", "const play = (node) => node.animate([]);", 1),
        ("", "node.animate([]); node.animate([]);", 2),
    ],
)
def test_tour_motion_outside_its_script_is_reported(css: str, js: str, reported: int) -> None:
    guarded = (
        'const reduced = matchMedia("(prefers-reduced-motion: reduce)");\n'
        "const play = (node, frames) => reduced.matches ? null : node.animate(frames);\n"
    )
    script = js if "const play" in js else guarded + js
    assert len(_tour_motion_off_script(css, script)) == reported


# A phone's media query: up to the spec's one breakpoint (§2), as `max-width` or a range, in whole
# or fractional pixels.
_PHONE_QUERY = re.compile(r"@media\b[^|]*\((?:max-width:\s*|width\s*<=?\s*)(\d+(?:\.\d+)?)px\)")
_HIDDEN = ("display: none", "visibility: hidden")
_CLIPPED = re.compile(r"overflow(?:-[xy])?: (?:hidden|clip)\b")


def _hidden_on_a_phone(css: str) -> list[str]:
    """Each rule in a phone's media query that hides what it styles, or caps its height and hides
    what overflows it in the same rule, as `selector: declaration`. A cap whose body scrolls is the
    coach's and the explainer's, and its clip is set outside the phone's query."""
    found = []
    for key, declarations in parse_style_block(f"<style>{css}</style>").items():
        query = _PHONE_QUERY.match(key)
        if not query or float(query[1]) > 720:
            continue
        found += [f"{key}: {d}" for d in declarations if d.startswith(_HIDDEN)]
        clips = [d for d in declarations if _CLIPPED.match(d)]
        if clips and any(d.startswith("max-height:") for d in declarations):
            found += [f"{key}: {d}" for d in clips]
    return found


def test_the_tour_hides_nothing_on_a_phone() -> None:
    # Spec §6 tour, at 390px: what does not fit scrolls in its panel; the tour probe's
    # tour-nothing-cut-390-* holds what a phone shows.
    assert _hidden_on_a_phone(_source("tour.css")) == []


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        ("@media (max-width: 720px){.x{display:none}}", 1),
        ("@media (max-width: 720px){.x{visibility:hidden}}", 1),
        ("@media (max-width: 720px){.x{max-height:60dvh;overflow:hidden}}", 1),
        ("@media (max-width: 720px){.x{max-height:60dvh;overflow-y:clip}}", 1),
        ("@media (max-width: 720px){.x{max-height:60dvh}}", 0),
        ("@media (max-width: 720px){.x{overflow:hidden}}", 0),
        (".x{max-height:60dvh;overflow:clip;display:none}", 0),
        ("@media (min-width: 721px){.x{display:none}}", 0),
        ("@media (max-width: 720px){.x{display:none !important}}", 1),
        ("@media (max-width: 719.98px){.x{visibility:hidden}}", 1),
        ("@media (width < 720px){.x{display:none}}", 1),
        ("@media (width <= 720px){.x{max-height:60dvh;overflow:clip}}", 1),
    ],
)
def test_a_tour_rule_that_hides_on_a_phone_is_reported(css: str, reported: int) -> None:
    assert len(_hidden_on_a_phone(css)) == reported


# Who may use an AI tool is each tool's rule, which changes outside Cyris (owner, 2026-12-12): no
# line the tour shows says it. The words that would are data beside this file.
WHO_MAY_USE = json.loads((Path(__file__).with_name("tour_who_may_use_words.json")).read_text())
# The keys the tour shows: its own, and those its pages read, chapter 3's tool names and Cyris's
# own consent screen (static/tour.js).
TOUR_KEYS = ("tour.", "onboarding.agent_tool_", "oauth.")


def _catalog(tag: str) -> dict[str, str]:
    entries = json.loads((REPO / "src" / "cyris" / "locales" / f"{tag}.json").read_text())
    return {key: value if tag == "en" else value["text"] for key, value in entries.items()}


def _who_may_use(catalogs: dict[str, dict[str, str]]) -> list[str]:
    """Each tour line, in each catalog, that names a plan, a tier, paying, a subscription or a
    region, as `tag key: word`. A Latin word matches whole, with no letter or digit beside it, in
    every catalog: a tier keeps its Latin name in Traditional Chinese too."""
    whole = lambda word: re.compile(rf"(?<![A-Za-z0-9])(?:{word})(?![A-Za-z0-9])")  # noqa: E731
    found = []
    for tag, catalog in catalogs.items():
        words = [whole(word) for word in WHO_MAY_USE["latin"]] + [
            whole(word) if tag == "en" else re.compile(word) for word in WHO_MAY_USE[tag]
        ]
        for key, text in catalog.items():
            if key.startswith(TOUR_KEYS):
                found += [f"{tag} {key}: {m[0]}" for w in words if (m := w.search(text))]
    return found


def test_no_tour_word_names_who_may_use_a_tool() -> None:
    catalogs = {tag: _catalog(tag) for tag in ("en", "zh-Hant")}
    assert set(catalogs) == set(WHO_MAY_USE) - {"_comment", "latin"}
    assert sum(key.startswith(TOUR_KEYS) for key in catalogs["en"]) > 100
    assert _who_may_use(catalogs) == []


@pytest.mark.parametrize(
    ("tag", "key", "added", "reported"),
    [
        (
            "en",
            "tour.welcome_body",
            " On the Pro plan.",
            ["en tour.welcome_body: Pro", "en tour.welcome_body: plan"],
        ),
        (
            "en",
            "onboarding.agent_tool_grok",
            " (subscription)",
            ["en onboarding.agent_tool_grok: subscription"],
        ),
        (
            "en",
            "tour.welcome_body",
            " For paying users in Europe.",
            ["en tour.welcome_body: paying", "en tour.welcome_body: Europe"],
        ),
        ("en", "oauth.can", " Not in the EU.", ["en oauth.can: EU"]),
        (
            "zh-Hant",
            "oauth.can",
            "限付費方案。",
            ["zh-Hant oauth.can: 付費", "zh-Hant oauth.can: 方案"],
        ),
        # A tier keeps its Latin name in Traditional Chinese, spaced or not.
        (
            "zh-Hant",
            "tour.welcome_body",
            "（需要 Claude Pro）",
            ["zh-Hant tour.welcome_body: Pro"],
        ),
        (
            "zh-Hant",
            "tour.end_title",
            "（Plus 或Team才能用）",
            ["zh-Hant tour.end_title: Plus", "zh-Hant tour.end_title: Team"],
        ),
        (
            "zh-Hant",
            "tour.ch2_gmail_note",
            "歐洲的用戶不能用。",
            ["zh-Hant tour.ch2_gmail_note: 歐洲"],
        ),
        # A word inside another, and an RSS feed (訂閱源), name no plan.
        ("en", "tour.welcome_body", " Planning ahead, the Product team.", []),
        ("zh-Hant", "tour.welcome_body", "加入 RSS 訂閱源。", []),
        # Another line of the catalog is not the tour's.
        ("en", "settings.tab_ai_tools", " Pro plan", []),
    ],
)
def test_a_tour_word_naming_who_may_use_a_tool_is_reported(
    tag: str, key: str, added: str, reported: list[str]
) -> None:
    catalogs = {name: _catalog(name) for name in ("en", "zh-Hant")}
    catalogs[tag][key] += added
    assert _who_may_use(catalogs) == reported


def test_a_resting_card_with_the_card_shadow_is_reported() -> None:
    css = f".news-cluster{{{CARD_SHADOW}}} .front-card{{{CARD_SHADOW}}}"
    assert box_shadows(css, _shadow_exemptions("index")) == [f".news-cluster | {CARD_SHADOW}"]


@pytest.mark.parametrize(
    "page", ["index", "digest", "raw", "style.css", "settings", "labels", "interest"]
)
def test_a_selected_segmented_cell_is_neutral_outside_the_wizard(page: str) -> None:
    """Spec section 4 (owner, 2026-12-06): the selected cell is --surface-2 with --text."""
    for key, declarations in parse_style_block(_source(page)).items():
        if ".seg" in key and ("aria-pressed" in key or "aria-current" in key):
            filled = [
                d for d in declarations if d.split(":")[0] in ("background", "background-color")
            ]
            assert filled == ["background: var(--surface-2)"], key
            assert "color: var(--text)" in declarations, key


def test_the_accent_selected_cell_is_the_wizards_alone() -> None:
    rules = parse_style_block(_source("onboarding"))
    assert "background: var(--accent)" in rules['.step .seg > [aria-pressed="true"]']


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{box-shadow:0 0 24px var(--accent)}", 1),
        ("@media (max-width: 720px){.x{box-shadow:0 1px 0 red}}", 1),
        (".brand-mark{box-shadow:0 0 12px rgba(198,255,61,.45)}", 1),
        (".x{box-shadow:none}", 0),
    ],
)
def test_a_shadow_nothing_names_is_reported(css: str, reported: int) -> None:
    assert len(box_shadows(css)) == reported


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        ("body{background-image:radial-gradient(ellipse at 50% 0, var(--accent-tint), red)}", 1),
        (".x::after{background:linear-gradient(90deg, transparent, var(--accent) 50%)}", 1),
        ("body{background-image:linear-gradient(var(--grid) 1px, transparent 1px)}", 0),
        (".x{background:linear-gradient(180deg, var(--surface), var(--bg-elev))}", 0),
    ],
)
def test_a_glowing_gradient_is_reported(css: str, reported: int) -> None:
    assert len(gradient_glows(css)) == reported


@pytest.mark.parametrize("page", [0, 1, 2], ids=["index", "digest", "raw"])
def test_no_page_rings_the_brand_mark(page: int) -> None:
    assert "0 0 0 4px" not in receipt_fixtures()[page]


@functools.cache
def _parsed(page: str) -> dict[str, set[str] | list[str]]:
    index, digest, raw = receipt_fixtures()
    return parse_style_block({"index": index, "digest": digest, "raw": raw}[page])


# The signed-off role table: (row, pages, key, base). Every base is multiplied by
# --type-scale on the page.
TYPE_ROLES = [
    (1, "index digest raw", "body", "14px"),
    (2, "index digest raw", ".brand-name", "14px"),
    (3, "digest", ".subtitle", "12px"),
    (4, "index raw", ".display", "clamp(36px, 5.2vw, 56px)"),
    (5, "index digest raw", ".footer", "12px"),
    (6, "index digest raw", ".btn", "13px"),
    (9, "digest", ".issue-title", "clamp(56px, 8.75vw, 119px)"),
    (10, "digest", ".stats-card", "14px"),
    (12, "digest", ".section-tag", "12px"),
    (19, "digest", ".meta", "12px"),
    (20, "digest", ".item-title.lg", "19px"),
    (21, "digest", ".featured-item .summary", "18px"),
    (23, "digest", ".pill", "12px"),
    (25, "digest", ".news-cluster .summary", "18px"),
    (27, "digest", ".thematic-block h3::before", "12px"),
    (28, "digest", ".item-title", "18px"),
    (34, "digest", ".headline-item", "14px"),
    (35, "digest", ".headline-item .idx", "14px"),
    (48, "digest", ".headline-item .summary", "14px"),
    (36, "index", ".archive-row .date, .front-card .date", "19px"),
    (40, "raw", ".source-name", "18px"),
    (42, "raw", ".state", "12px"),
    (43, "raw", ".score", "14px"),
    (46, "raw", ".card h2", "26px"),
    (47, "index", ".front-card h2", "22px"),
    (44, "index digest raw", ".label", "12px"),
    (45, "index digest raw", ".data", "14px"),
]
TYPE_CASES = [
    (row, page, key, base) for row, pages, key, base in TYPE_ROLES for page in pages.split()
]


@pytest.mark.parametrize(
    ("row", "page", "key", "base"), TYPE_CASES, ids=[f"{r}-{p}-{k}" for r, p, k, _ in TYPE_CASES]
)
def test_each_font_size_follows_the_role_table(row: int, page: str, key: str, base: str) -> None:
    assert f"font-size: calc({base} * var(--type-scale))" in _parsed(page)[key], f"row {row}"


def test_a_wire_summary_is_small_dim_prose_that_stops_at_the_measure() -> None:
    rules = set(_parsed("digest")[".headline-item .summary"])
    # The small role's size and colour, at the looser line height of 2026-11-02 (spec section 6).
    assert {
        "color: var(--text-dim)",
        "line-height: 1.65",
        "max-width: var(--measure-wide)",
    } <= rules


def test_a_wire_summary_breaks_an_unbroken_token() -> None:
    assert "overflow-wrap: anywhere" in _parsed("digest")[".headline-item .summary"]


def test_the_issue_title_takes_the_issue_title_role() -> None:
    assert (
        "font-size: calc(clamp(56px, 8.75vw, 119px) * var(--type-scale))"
        in _parsed("digest")[".issue-title"]
    )


@pytest.mark.parametrize("page", ["index", "raw"])
def test_the_page_title_is_the_display_component(page: str) -> None:
    assert {
        "font-weight: 600",
        "font-size: calc(clamp(36px, 5.2vw, 56px) * var(--type-scale))",
        "line-height: 1.06",
        "letter-spacing: -.035em",
    } <= set(_parsed(page)[".display"])


def test_the_raw_page_head_is_a_gapped_grid() -> None:
    assert _parsed("raw")[".page-head"] == {
        "display: grid",
        "gap: var(--s-4)",
        "margin-bottom: var(--s-12)",
    }


@pytest.mark.parametrize(
    "key",
    [
        "@media (max-width: 720px) | .site-nav",
    ],
)
def test_labels_keep_one_size_on_narrow_screens(key: str) -> None:
    declarations = _parsed("digest")[key]
    assert [d for d in declarations if d.startswith("font-size")] == []


def test_a_section_tag_is_a_label_with_no_number_or_heading_beside_it() -> None:
    digest = _parsed("digest")
    assert [key for key in digest if ".section-heading" in key or ".section-tag .id" in key] == []


def test_every_item_title_takes_the_title_role_from_one_rule() -> None:
    digest = _parsed("digest")
    assert {
        "font-weight: 600",
        "line-height: 1.3",
        "font-size: calc(18px * var(--type-scale))",
    } <= set(digest[".item-title"])
    assert digest[".item-title.lg"] == {"font-size: calc(19px * var(--type-scale))"}
    assert {".item-title a", ".item-title a:hover"} <= set(digest)
    typeset = ("font-size", "font-weight", "line-height", "letter-spacing", "color")
    per_kind = [
        f"{key} | {declaration}"
        for key, declarations in digest.items()
        if key.endswith((" h3", " h4", " h5", " h3 a", " h4 a", " h5 a"))
        for declaration in declarations
        if declaration.split(":", 1)[0] in typeset
    ]
    assert per_kind == []


def test_every_meta_row_is_one_base_rule() -> None:
    digest = _parsed("digest")
    # A sand card pins its meta row to the bottom, and nothing more (spec section 6).
    assert sorted(key for key in digest if ".meta" in key) == [".meta", ".news-cluster > .meta"]
    assert digest[".news-cluster > .meta"] == {"margin-top: auto"}
    layout = {"display: flex", "flex-wrap: wrap", "align-items: center", "gap: var(--s-3)"}
    # A meta row speaks in the one label voice, so its type is the .label rule's, exactly.
    assert digest[".meta"] == layout | digest[".label"]


# Spec section 3 (owner, 2026-12-19): no text is uppercased, and the label role is Geist in normal
# case with no tracking, in every language, so nothing keys a label on the page's lang.
REPO = Path(__file__).resolve().parent.parent
UPPERCASE = re.compile(r"text-transform\s*:\s*uppercase", re.IGNORECASE)
READER_STYLE_SOURCES = sorted(
    [
        *(REPO / "src/cyris").rglob("*.j2"),
        *(REPO / "src/cyris").rglob("*.css"),
        *(REPO / "workers/app/src").glob("*.js"),
        REPO / "website/index.html",
    ]
)


@pytest.mark.parametrize("path", READER_STYLE_SOURCES, ids=lambda p: str(p.relative_to(REPO)))
def test_no_text_is_uppercased(path: Path) -> None:
    assert UPPERCASE.findall(path.read_text(encoding="utf-8")) == []


# Spec section 3 (owner, 2026-12-19): a heading never singles out a word in --accent.
def test_no_heading_marks_a_word_out() -> None:
    catalogs = [REPO / "src/cyris/locales" / f"{tag}.json" for tag in ("en", "zh-Hant")]
    marked = [path.name for path in catalogs if "{#em}" in path.read_text(encoding="utf-8")]
    assert marked == []
    assert "<em>" not in (REPO / "website/index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("source", ["_components.css.j2", "style.css"])
def test_the_label_role_is_geist_in_normal_case(source: str) -> None:
    rules = _button_rules(source)
    # The label role, and the state text it speaks a state in (spec §4 state text).
    for selector in (".label", ".state"):
        assert "font-family: var(--font-sans)" in rules[selector]
        assert [d for d in rules[selector] if d.startswith("letter-spacing")] == []
    keyed_on_lang = [key for key in rules if 'lang^="zh"]' in key]
    assert [key for key in keyed_on_lang if ".label" in key or ".state" in key] == []


def _email_in(tag: str) -> str:
    content = DigestContent(
        date="2026-01-02",
        period="morning",
        sources_processed=0,
        articles_received=0,
        articles_included=0,
        output_language=tag,
    )
    return render_digest_email(content)


@pytest.mark.parametrize("tag", ["en", "zh-Hant"])
def test_the_mails_labels_are_the_label_role_in_every_language(tag: str) -> None:
    rules = parse_style_block(_email_in(tag))
    label = rules[".brand, .section-tag, .meta"]
    assert [d for d in label if d.startswith("letter-spacing")] == []


def test_the_masthead_takes_the_digest_head_rules() -> None:
    digest = _parsed("digest")
    assert {
        "display: grid",
        "grid-template-columns: minmax(0, 1fr) min(37vw, 320px)",
        "gap: var(--s-12)",
        "align-items: end",
    } <= set(digest[".headline-block"])
    assert digest["@media (max-width: 720px) | .headline-block"] == {
        "grid-template-columns: minmax(0, 1fr)",
        "gap: var(--s-6)",
    }
    # A title wider than a phone's column, as it is before the webfont lands, is
    # clipped rather than scrolling the page sideways.
    assert "overflow-x: clip" in digest[".headline-block"]
    assert "padding: var(--s-4) var(--s-5)" in digest[".stats-card"]
    assert "padding: var(--s-2) 0" in digest[".stats-card .row"]
    assert ".stats-card .label" not in digest
    narrow = "@media (max-width: 880px) | "
    assert [k for k in digest if k in (narrow + ".headline-block", narrow + ".stats-card")] == []


def test_a_short_last_row_of_features_leaves_its_empty_cells_blank() -> None:
    digest = _parsed("digest")
    grid = digest[".featured-grid"]
    assert [d for d in grid if d.startswith("background")] == []
    assert "gap: 1px" not in grid
    # Decision 2 (owner, 2026-12-06): the layer is one rounded panel whose rows stay hairline rows,
    # not a card per article.
    assert {"border: 1px solid var(--border)", "border-radius: var(--r-card)"} <= grid
    row = digest[".featured-item"]
    assert "border-bottom: 1px solid var(--border)" in row
    assert [d for d in row if d.startswith(("border-right", "border-radius", "box-shadow"))] == []
    assert [d for d in row if d.startswith(("margin", "gap"))] == []


def test_the_story_image_is_the_specs_greyscale_box() -> None:
    digest = _parsed("digest")
    assert {
        "aspect-ratio: 1200 / 630",
        "object-fit: cover",
        "border: 1px solid var(--border)",
        "background: var(--surface)",
        "filter: grayscale(1)",
        "opacity: .55",
        "transition: filter var(--t-fast), opacity var(--t-fast)",
    } <= digest[".featured-item > .story-image"]
    assert digest[".featured-item:is(:hover, :focus-within:not(.quiet:focus)) > .story-image"] == {
        "filter: none",
        "opacity: 1",
    }
    assert (
        "grid-template-columns: 280px minmax(0, 1fr)"
        in digest[".featured-item:has(> .story-image)"]
    )
    assert (
        "grid-template-columns: 112px minmax(0, 1fr)"
        in digest["@media (max-width: 720px) | .featured-item:has(> .story-image)"]
    )


def test_a_topic_card_spans_its_image_across_the_top_in_the_same_greyscale() -> None:
    digest = _parsed("digest")
    assert {
        "margin: calc(-1 * var(--s-6)) calc(-1 * var(--s-6)) var(--s-5)",
        "width: calc(100% + 2 * var(--s-6))",
        "aspect-ratio: 1200 / 630",
        "object-fit: cover",
        "border-bottom: 1px solid var(--border)",
        "border-radius: var(--r-card) var(--r-card) 0 0",
        "background: var(--surface)",
        "filter: grayscale(1)",
        "opacity: .55",
        "transition: filter var(--t-fast), opacity var(--t-fast)",
    } <= digest[".news-cluster > .story-image"]
    assert digest[".news-cluster:is(:hover, :focus-within:not(.quiet:focus)) > .story-image"] == {
        "filter: none",
        "opacity: 1",
    }
    assert {
        "display: flex",
        "flex-direction: column",
        "background: color-mix(in srgb, var(--bg-elev) 90%, var(--surface))",
        "border: 1px solid color-mix(in srgb, var(--border-strong) 60%, transparent)",
        "border-radius: var(--r-card)",
        "padding: var(--s-6)",
    } <= digest[".news-cluster"]
    assert digest[".news-cluster:hover"] == {"border-color: var(--border-strong)"}


def test_topic_cards_of_one_row_are_one_height() -> None:
    assert {
        "grid-template-columns: repeat(auto-fill, minmax(min(100%, 340px), 1fr))",
        "gap: var(--s-8) var(--s-6)",
        "align-items: stretch",
    } <= _parsed("digest")[".sand-grid"]


BODY_TRACKS = "grid-template-columns: minmax(0, 1fr)"


def test_stories_are_one_article_per_row_at_every_width() -> None:
    digest = _parsed("digest")
    assert BODY_TRACKS in digest[".featured-grid"]
    # The hover focus names the grid under @media too, but sets no columns on it.
    narrowed = [
        key
        for key, declarations in digest.items()
        if key.startswith("@media")
        and "featured-grid" in key
        and _declared(declarations, "grid-template-columns")
    ]
    assert narrowed == []


def test_the_digest_breaks_only_at_the_spec_breakpoint() -> None:
    digest = _parsed("digest")
    widths = {key.split(" | ")[0] for key in digest if key.startswith("@media (max-width")}
    assert widths == {"@media (max-width: 720px)"}
    assert digest["@media (max-width: 720px) | .section"] == {"margin-bottom: var(--s-12)"}


# Section 4 sets the pill's padding by value; it is the one spacing literal on the page.
PILL_PADDING = frozenset({(".pill", "padding: 2px 10px")})


@pytest.mark.parametrize("page", ["digest", "index", "tour.css"])
def test_every_digest_and_archive_spacing_is_on_the_scale(page: str) -> None:
    assert spacing_literals(_source(page), PILL_PADDING) == []


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{padding:28px 0}", 1),
        ("@media (max-width: 720px){.x{padding:16px 12px 60px}}", 1),
        (".x{gap:1px}", 1),
        (".x{margin:-3px}", 1),
        (".x{margin:0 -0.5em}", 1),
        (".x{margin:var(--s-8) 0 var(--s-6)}", 0),
        (".x{margin:0 auto}", 0),
        (".x{width:24px;min-width:36px;left:0}", 0),
    ],
)
def test_a_spacing_off_the_scale_is_reported(css: str, reported: int) -> None:
    assert len(spacing_literals(css)) == reported


def test_the_pill_padding_passes_only_with_its_exemption() -> None:
    assert len(spacing_literals(".pill{padding:2px 10px}")) == 1
    assert spacing_literals(".pill{padding:2px 10px}", PILL_PADDING) == []


def test_the_digest_passes_its_masthead_scale_spacing() -> None:
    sites = include_sites(HtmlDigestWriter("unused-by-these-tests").env, "digest.html.j2")
    assert sites["_masthead.css.j2"] == {
        "masthead_padding": "var(--s-8) 0 var(--s-6)",
        "masthead_margin": "var(--s-12)",
        "subtitle_margin": "var(--s-5)",
    }


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_every_footer_comes_from_the_shared_partial(page: str) -> None:
    sites = include_sites(HtmlDigestWriter("unused-by-these-tests").env, f"{page}.html.j2")
    assert sites["_footer.css.j2"] == {}


# Every block of digest prose: the empty or degraded note and each item's summary.
DIGEST_PROSE = (
    ".issue-note",
    ".featured-item .summary",
    ".news-cluster .summary",
)


@pytest.mark.parametrize("key", DIGEST_PROSE)
def test_digest_prose_stops_at_the_measure(key: str) -> None:
    assert _declared(_parsed("digest")[key], "max-width") == ["var(--measure-wide)"]


def test_archive_rows_share_the_list_row_and_wrap_on_phones() -> None:
    index = _parsed("index")
    # The row itself is the shared list row; the archive adds only its columns.
    assert 'class="list-row archive-row"' in _source("index")
    assert index[".archive-row"] == {"grid-template-columns: 170px 110px 1fr auto"}
    assert ".archive-row:hover" not in index
    # A row without a count keeps its buttons in the last column, right-aligned.
    assert "grid-column: 4" in index[".archive-row .actions"]
    phone = index["@media (max-width: 720px) | .archive-row"]
    assert {"grid-template-columns: 1fr auto", "row-gap: var(--s-2)"} <= phone
    wrapped = index["@media (max-width: 720px) | .archive-row .small, .archive-row .actions"]
    assert "grid-column: 1 / -1" in wrapped
    assert [key for key in index if "digest-item" in key] == []
    widths = {key.split(" | ")[0] for key in index if key.startswith("@media (max-width")}
    assert widths == {"@media (max-width: 720px)"}


def test_the_digest_link_takes_taps_over_its_whole_card_or_row() -> None:
    rules = _parsed("index")
    # The card and the row are the containing block of the Digest link's hit area.
    assert rules[".archive-row, .front-card"] == {"position: relative"}
    assert rules[".btn.sm.digest-link"] == {"position: static"}
    assert rules[".btn.sm.digest-link::after"] == {"inset: 0"}


def test_the_headline_card_rules() -> None:
    index = _parsed("index")
    card = index[".front-card"]
    assert {
        "background: color-mix(in srgb, var(--bg-elev) 90%, var(--surface))",
        "border: 1px solid color-mix(in srgb, var(--border-strong) 75%, transparent)",
        "border-radius: var(--r-card)",
        "box-shadow: var(--shadow-card)",
        "padding: var(--s-8)",
        "display: grid",
        "gap: var(--s-4)",
        "margin-bottom: var(--s-5)",
    } <= card
    assert index["@media (max-width: 720px) | .front-card"] == {"padding: var(--s-5)"}
    assert index[".latest"] == {"color: var(--accent)"}
    assert "font-weight: 600" in index[".front-card h2"]


def test_a_same_day_row_dims_its_date() -> None:
    assert _parsed("index")[".archive-row.same-day .date"] == {"color: var(--text-dim)"}


def test_the_receipt_archive_carries_the_card_title() -> None:
    assert '<h2 lang="">Featured Story</h2>' in _source("index")


def test_the_empty_archive_is_one_small_sentence_with_no_accent() -> None:
    html = HtmlDigestWriter("unused-by-these-tests").render_index([])
    assert '<p class="small">No digests yet. Run <code class="data">cyris run</code>' in html
    assert [key for key in parse_style_block(html) if "empty" in key or "code" in key] == []


def test_the_raw_state_column_fits_the_larger_state_label() -> None:
    raw = _parsed("raw")
    assert "grid-template-columns: 96px 56px 1fr auto" in raw[".raw-row"]
    assert "grid-template-columns: 96px 1fr auto" in raw["@media (max-width: 720px) | .raw-row"]


def test_the_triage_card_rules() -> None:
    raw = _parsed("raw")
    card = raw[".card"]
    assert {
        "background: color-mix(in srgb, var(--bg-elev) 90%, var(--surface))",
        "border: 1px solid color-mix(in srgb, var(--border-strong) 75%, transparent)",
        "border-radius: var(--r-step)",
        "box-shadow: var(--shadow-card)",
        "touch-action: pan-y",
        "transition: border-color var(--t-fast), transform var(--t-fast)",
    } <= card
    assert raw["@media (max-width: 720px) | .card"] == {
        "border-radius: var(--r-step-sm)",
        "padding: var(--s-5)",
    }
    assert raw[".card.lean-up"] == {"border-color: var(--accent)"}
    assert raw[".card.lean-down"] == {"border-color: var(--warn)"}
    assert raw[".card:hover"] == {"border-color: var(--text-faint)"}
    assert "height: 56px" in raw[".deck-actions .btn"]
    assert "max-width: 600px" in raw[".deck-wrap"]


def test_the_triage_card_stays_still_under_reduced_motion() -> None:
    raw = _parsed("raw")
    assert raw["@media (prefers-reduced-motion: reduce) | .card"] == {"transform: none !important"}
    assert raw[REDUCED_MOTION] == STILL


def test_the_card_transform_is_the_only_one_the_raw_page_needs_let_through() -> None:
    assert off_spec_transitions(_source("raw"), BRAND_MARK_TURN) == [
        ".card | transition: border-color var(--t-fast), transform var(--t-fast)"
    ]


def test_raw_rows_put_the_title_on_its_own_line_at_the_one_breakpoint() -> None:
    raw = _parsed("raw")
    assert "grid-column: 1 / -1" in raw["@media (max-width: 720px) | .raw-row a"]
    assert [key for key in raw if key.startswith("@media (max-width: 640px)")] == []


def test_raw_rows_are_list_rows_with_their_own_columns() -> None:
    raw = _parsed("raw")
    # The row itself is the shared list row; raw adds its columns and baseline.
    assert 'class="list-row raw-row"' in _source("raw")
    assert raw[".raw-row"] == {
        "grid-template-columns: 96px 56px 1fr auto",
        "align-items: baseline",
    }
    assert ".raw-row:hover" not in raw
    old = {".source-group", ".source-head", ".source-count", ".article", ".article a"}
    assert sorted(old & set(raw)) == []


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_every_page_scales_its_inherited_text(page: str) -> None:
    body = _parsed(page)["body"]
    assert "font-size: calc(14px * var(--type-scale))" in body
    assert isinstance(body, list) and body[0].startswith("font-family")


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_the_body_has_no_gutter_so_a_bar_can_span_the_viewport(page: str) -> None:
    assert [d for d in _parsed(page)["body"] if d.startswith("padding")] == []


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_the_container_carries_the_page_gutters_outside_its_width(page: str) -> None:
    assert {
        "padding: var(--s-6) var(--s-4) var(--s-20)",
        "box-sizing: content-box",
    } <= set(_parsed(page)[".container"])


def test_the_raw_page_is_as_wide_as_the_spec_sets_it() -> None:
    assert "max-width: 960px" in _parsed("raw")[".container"]


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_a_link_takes_its_parents_colour_by_default(page: str) -> None:
    assert _parsed(page)["a"] == {"color: inherit"}


def test_only_digest_content_links_take_the_accent() -> None:
    digest = _parsed("digest")
    assert digest[":where(main) a"] == {
        "color: var(--accent)",
        "text-decoration: none",
        "background: none",
        "border: none",
    }
    assert digest[":where(main) a:hover"] == {"color: var(--text)"}


def test_the_digest_keeps_the_page_gutters_at_every_width() -> None:
    assert [key for key in _parsed("digest") if key.endswith("| .container")] == []


@pytest.mark.parametrize("source", GUARDED)
def test_no_font_size_escapes_the_type_scale(source: str) -> None:
    assert unscaled_font_sizes(_source(source)) == []


_SIZE_ATTRIBUTE = re.compile(r'<[^>]*\sfont-size="[^"]*"')


@pytest.mark.parametrize("source", [*GUARDED, "website"])
def test_no_markup_sizes_text_outside_the_stylesheet(source: str) -> None:
    """An SVG `font-size` attribute escapes every CSS guard, and the type scale with it."""
    text = {"website": WEBSITE}.get(source)
    assert _SIZE_ATTRIBUTE.findall(text.read_text() if text else _source(source)) == []


@pytest.mark.parametrize(
    "css",
    [
        ".x{font-size:11px}",
        ".x{font-size:clamp(28px, 3.5vw, 40px)}",
        "@media (max-width: 880px){.x{font-size:9px}}",
        ".x{font:600 14px Geist}",
        ".x{font-size:calc(14px * 1)}",
    ],
)
def test_an_unscaled_font_size_is_reported(css: str) -> None:
    assert len(unscaled_font_sizes(css)) == 1


def test_a_scaled_clamp_is_not_reported() -> None:
    assert (
        unscaled_font_sizes(".x{font-size:calc(clamp(46px, 7vw, 84px) * var(--type-scale))}") == []
    )


@pytest.mark.parametrize("source", GUARDED)
def test_every_font_stack_is_a_token(source: str) -> None:
    assert font_stack_literals(_source(source)) == []


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{font-family:'Geist Mono', monospace}", 1),
        (".x{font:500 1em 'Geist', sans-serif}", 1),
        (".x{font-family:var(--font-mono)}", 0),
        (":root{--font-sans:'Geist', system-ui, sans-serif}", 0),
    ],
)
def test_a_hand_written_font_stack_is_reported(css: str, reported: int) -> None:
    assert len(font_stack_literals(css)) == reported


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{padding:.5rem}", 1),
        (".x{margin:0 1.2rem 0 0}", 1),
        (".x{letter-spacing:.1em}", 0),
        (".x{padding:var(--s-2)}", 0),
    ],
)
def test_a_rem_size_is_reported(css: str, reported: int) -> None:
    assert len(rem_values(css)) == reported


@pytest.mark.parametrize(
    ("css", "reported"),
    [
        (".x{border-radius:8px}", 1),
        (".x{border-top-left-radius:4px}", 1),
        (".x{border-radius:var(--r-control)}", 0),
        (".x{border-radius:var(--r-tag)}", 0),
        (".x{border-radius:var(--r-card)}", 0),
        (".x{border-radius:var(--r-field)}", 0),
        (".x{border-radius:var(--r-step)}", 0),
        (".x{border-radius:var(--r-step-sm)}", 0),
        (".x{border-radius:var(--r-card) var(--r-card) 0 0}", 0),
        (".x{border-radius:var(--r-card) 4px 0 0}", 1),
        (".x{border-radius:16px}", 1),
        (".d{border-radius:50%}", 0),
    ],
)
def test_a_radius_off_the_tokens_is_reported(css: str, reported: int) -> None:
    assert len(off_token_radii(css)) == reported


def test_a_style_attribute_is_reported() -> None:
    assert len(style_attributes('<p style="margin:8px">x</p>')) == 1
    assert style_attributes("<style>p { margin: 0; }</style><p>x</p>") == []


@pytest.mark.parametrize("source", ["style.css", "settings", "labels", "onboarding", "tour.css"])
def test_no_size_is_written_in_rem(source: str) -> None:
    assert rem_values(_source(source)) == []


@pytest.mark.parametrize(
    "source",
    [
        "style.css",
        "settings",
        "labels",
        "onboarding",
        "index",
        "digest",
        "raw",
        "interest",
        "tour.css",
    ],
)
def test_every_radius_is_a_shape_token(source: str) -> None:
    assert off_token_radii(_source(source)) == []


def test_the_interest_tag_table_takes_the_table_row() -> None:
    """Spec section 4, table row (owner, 2026-12-06): the label role's head, hairline rows."""
    rules = parse_style_block(_source("interest"))
    assert "color: var(--text-dim)" in rules[".panel > table th"]
    assert "border-bottom: 1px solid var(--border)" in rules[".panel > table td"]
    assert "border-bottom: 0" in rules[".panel > table tr:last-child td"]


def test_the_settings_category_list_is_pills_with_a_quiet_current_one() -> None:
    """Spec section 6, settings (owner, 2026-12-06): the accent stays with the dots."""
    rules = parse_style_block(_source("settings"))
    link = set(rules[".settings-nav a"])
    assert {"border-radius: var(--r-tag)", "border: 1px solid transparent"} <= link
    assert {"background: var(--surface-2)", "color: var(--text)"} <= set(
        rules['.settings-nav a[aria-current="page"]']
    )
    assert not [d for d in link | set(rules[".settings-nav"]) if d.startswith("border-left")]


def test_the_settings_page_styles_nothing_through_an_attribute() -> None:
    assert style_attributes(_source("settings")) == []


def test_the_settings_page_breaks_only_where_the_spec_does() -> None:
    queries = {key.split(" | ")[0] for key in parse_style_block(_source("settings")) if "@" in key}
    assert queries <= {"@media (max-width: 720px)", "@media (prefers-reduced-motion: reduce)"}


def test_the_settings_page_scales_its_text_without_a_body_gutter() -> None:
    body = parse_style_block(_source("settings"))["body"]
    assert "font-size: calc(14px * var(--type-scale))" in body
    assert [d for d in body if d.startswith("padding")] == []


class _SmallText(HTMLParser):
    """The text of every small paragraph on a page: with no fold for help, a reader sees each."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self._text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "p" and ("class", "small") in attrs:
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "p" and self._text is not None:
            self.texts.append("".join(self._text).strip())
            self._text = None

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text.append(data)


def _longer_than_two_sentences(html: str) -> list[str]:
    parser = _SmallText()
    parser.feed(html)
    return [text for text in parser.texts if len(re.findall(r"[.!?](?:\s|$)", text)) > 2]


def test_a_third_sentence_is_reported() -> None:
    planted = '<p class="small">One. Two. Three.</p><p class="small">Four. Five.</p>'
    assert _longer_than_two_sentences(planted) == ["One. Two. Three."]


@pytest.mark.parametrize("page", ["settings", "onboarding"])
def test_help_is_one_or_two_sentences(page: str) -> None:
    """§4 field: help is in view and short; the background goes to the docs."""
    assert _longer_than_two_sentences(_source(page)) == []


# A line that reports the control's state, not what the setting does, sits below the control.
STATE_LINES = {
    "timezone-detected",
    "o-timezone-detected",
    "o-language-detected",
    "o-hour-suggested",
    "notify-state",
    "o-no-key",
}
CHOICE_CLASSES = {"choices", "tiles", "add-feed", "field-row"}


class _HelpOrder(HTMLParser):
    """The help paragraphs of each field that come after its first control."""

    def __init__(self) -> None:
        super().__init__()
        self.late: list[str] = []
        self._divs: list[list | None] = []  # a field's [seen a control], else None
        self._help: list[str] | None = None

    def _fields(self) -> list[list]:
        return [d for d in self._divs if d is not None]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "div":
            self._divs.append([False] if "field" in classes else None)
        if tag in {"input", "select", "textarea"} or (
            tag == "div" and CHOICE_CLASSES & set(classes)
        ):
            for field in self._fields():
                field[0] = True
        if tag == "p" and "small" in classes and a.get("id") not in STATE_LINES:
            fields = self._fields()
            if fields and fields[-1][0]:
                self._help = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self._divs:
            self._divs.pop()
        if tag == "p" and self._help is not None:
            self.late.append("".join(self._help).strip())
            self._help = None

    def handle_data(self, data: str) -> None:
        if self._help is not None:
            self._help.append(data)


def _help_after_a_control(html: str) -> list[str]:
    parser = _HelpOrder()
    parser.feed(html)
    return parser.late


def test_help_after_a_control_is_reported() -> None:
    planted = (
        '<div class="field"><label>A</label><p class="small">Before.</p><input></div>'
        '<div class="field"><label>B</label><input><p class="small">After.</p></div>'
        '<div class="field"><label>C</label><div class="field-row"><input></div>'
        '<p class="small">Row.</p></div>'
        '<div class="field"><label>D</label><input>'
        '<p class="small" id="notify-state">State.</p></div>'
    )
    assert _help_after_a_control(planted) == ["After.", "Row."]


@pytest.mark.parametrize("page", ["settings", "onboarding"])
def test_a_fields_help_precedes_its_control(page: str) -> None:
    """§4 field: the name, the help, the dependency line, then the control."""
    assert _help_after_a_control(_source(page)) == []


FORM_CONTROLS = {"input", "select", "textarea", "button"}


class _Folds(HTMLParser):
    """Each `details` on a page, as its summary's text and whether it holds a form control."""

    def __init__(self) -> None:
        super().__init__()
        self.folds: list[tuple[str, bool]] = []
        self._open: list[dict] = []
        self._summary: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "details":
            self._open.append({"summary": "", "controls": False})
        elif tag == "summary" and self._open:
            self._summary = []
        elif tag in FORM_CONTROLS:
            for fold in self._open:
                fold["controls"] = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "summary" and self._summary is not None:
            self._open[-1]["summary"] = "".join(self._summary).strip()
            self._summary = None
        elif tag == "details" and self._open:
            fold = self._open.pop()
            self.folds.append((fold["summary"], fold["controls"]))

    def handle_data(self, data: str) -> None:
        if self._summary is not None:
            self._summary.append(data)


def _folds_off_spec(html: str) -> list[str]:
    """Each fold that hides help rather than settings, or names none of them."""
    parser = _Folds()
    parser.feed(html)
    return [
        summary
        for summary, controls in parser.folds
        if not controls or summary.casefold() == "more"
    ]


def test_a_fold_of_help_or_a_bare_more_is_reported() -> None:
    planted = (
        '<details class="more"><summary>More</summary><p class="small">Why.</p></details>'
        '<details class="more"><summary>More</summary><input id="a"></details>'
        '<details class="more"><summary>Advanced: retry limits</summary>'
        '<div class="field"><input id="b"></div></details>'
        '<details class="more"><summary>Notes</summary><p class="small">Why.</p></details>'
    )
    assert _folds_off_spec(planted) == ["More", "More", "Notes"]


@pytest.mark.parametrize("page", ["settings", "onboarding"])
def test_a_fold_holds_settings_and_names_them(page: str) -> None:
    """§4 settings fold: help is never folded, and no summary is a bare More."""
    assert _folds_off_spec(_source(page)) == []


def test_a_settings_source_name_takes_the_title_role() -> None:
    """§3 gives source names the title role, 18–19px."""
    name = parse_style_block(_source("settings"))["table.src .name"]
    assert "font-size: calc(18px * var(--type-scale))" in name


# The old page's inline form and table rules, which the ticket moved to shared components.
OLD_SETTINGS_RULES = {
    "fieldset",
    "legend",
    "label.provider",
    "input[type=text]",
    "select",
    "button",
    "button[disabled]",
    "table.sources",
}


def _inline_rules_shared_with_the_stylesheet(page: str) -> list[str]:
    inline = set(parse_style_block(page)) - {"body"}
    shared = set(parse_style_block(f"<style>{STYLE.read_text()}</style>"))
    return sorted(inline & (shared | OLD_SETTINGS_RULES))


def test_an_inline_copy_of_a_shared_rule_is_reported() -> None:
    planted = _source("settings") + "<style>.btn { color: var(--text); }</style>"
    assert _inline_rules_shared_with_the_stylesheet(planted) == [".btn"]


def test_the_settings_page_keeps_only_its_own_layout_inline() -> None:
    assert _inline_rules_shared_with_the_stylesheet(_source("settings")) == []


GROUNDS = ("bg", "bg-elev", "surface", "surface-2")
_FAINT_TEXT = re.compile(r"(?<![\w-])color\s*:\s*var\(--text-faint\)")


def _contrast(a: str, b: str) -> float:
    def luminance(colour: str) -> float:
        channels = [int(colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted([luminance(a), luminance(b)], reverse=True)
    return (high + 0.05) / (low + 0.05)


def _over(tint: str, ground: str) -> str:
    """An ``rgba()`` tint laid over an opaque hex ground, as the hex a reader sees."""
    *rgb, alpha = (float(v) for v in re.findall(r"[\d.]+", tint))
    base = [int(ground.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    blended = (round(c * alpha + b * (1 - alpha)) for c, b in zip(rgb, base, strict=True))
    return "#" + "".join(f"{c:02x}" for c in blended)


BRAND = {"iris": "#bfe47a", "iris-plate": "#11111a", "iris-rim": "#2a2a40"}


def test_the_page_tokens_are_the_first_dark_palette() -> None:
    colours = {k: v for k, v in tokens().items() if v.startswith(("#", "rgba(")) and k not in BRAND}
    assert colours == PALETTES["dark-1"]


@pytest.mark.parametrize("palette", PALETTES)
def test_every_palette_names_the_same_colours(palette: str) -> None:
    assert list(PALETTES[palette]) == list(PALETTES["dark-1"])


@pytest.mark.parametrize("ground", GROUNDS)
@pytest.mark.parametrize("ink", ["text", "text-dim", "accent", "warn"])
@pytest.mark.parametrize("palette", PALETTES)
def test_every_text_colour_reads_on_every_background(palette: str, ink: str, ground: str) -> None:
    colours = PALETTES[palette]
    assert _contrast(colours[ink], colours[ground]) >= 4.5


@pytest.mark.parametrize("ground", GROUNDS)
@pytest.mark.parametrize("palette", PALETTES)
def test_the_faint_mark_shows_on_every_background(palette: str, ground: str) -> None:
    colours = PALETTES[palette]
    assert _contrast(colours["text-faint"], colours[ground]) >= 3


@pytest.mark.parametrize("fill", ["accent", "accent-hover"])
@pytest.mark.parametrize("palette", PALETTES)
def test_the_primary_buttons_label_reads_on_its_fill(palette: str, fill: str) -> None:
    colours = PALETTES[palette]
    assert _contrast(colours["bg"], colours[fill]) >= 4.5


# A feature's score pill sits on the page, the lead's on its card.
@pytest.mark.parametrize("ground", ["bg", "surface"])
@pytest.mark.parametrize("palette", PALETTES)
def test_the_score_pill_reads_on_its_tint(palette: str, ground: str) -> None:
    colours = PALETTES[palette]
    assert _contrast(colours["accent"], _over(colours["accent-tint"], colours[ground])) >= 4.5


# Settings, labels and onboarding link style.css, so its palettes are theirs.
@pytest.mark.parametrize("source", ["index", "digest", "raw", "interest", "style.css"])
def test_every_page_declares_the_four_palettes_and_follows_the_system(source: str) -> None:
    text = _source(source)
    rules = parse_style_block(text if "<style" in text else f"<style>{text}</style>")
    for palette, key in PALETTE_RULES:
        declared = dict((part.strip() for part in d.split(":", 1)) for d in rules[key])
        scheme = "light" if palette.startswith("light") else "dark"
        colours = {
            n[2:]: canonical_colour(v) for n, v in declared.items() if n[2:] in PALETTES[palette]
        }
        assert declared["color-scheme"] == scheme, key
        assert colours == {n: canonical_colour(v) for n, v in PALETTES[palette].items()}, key


def _faint_text(source: str) -> list[str]:
    return _FAINT_TEXT.findall(source)


def test_faint_text_is_reported_and_a_faint_border_is_not() -> None:
    planted = ".x { color: var(--text-faint); } .y { border-color: var(--text-faint); }"
    assert _faint_text(planted) == ["color: var(--text-faint)"]


@pytest.mark.parametrize("source", [*GUARDED, "website"])
def test_no_text_is_coloured_faint(source: str) -> None:
    text = {"website": WEBSITE}.get(source)
    assert _faint_text(text.read_text() if text else _source(source)) == []


def _website_tokens(selector: str) -> dict[str, str]:
    """The custom properties a website rule sets, by name without ``--``, values canonical."""
    rules = parse_style_block(WEBSITE.read_text())[selector]
    pairs = (d.split(":", 1) for d in rules if d.startswith("--"))
    return {name.strip()[2:]: canonical_colour(value) for name, value in pairs}


def test_the_websites_dark_tokens_are_the_page_tokens() -> None:
    page = {k: canonical_colour(v) for k, v in tokens().items()}
    # The serif stack is the landing page's alone: the app pages no longer have one. The tour
    # pointer's two glows are the tour's alone (§1 principle 2): the landing page draws no tour.
    # The landing page writes its dark primary hover as a literal (WEBSITE_DARK_LITERALS).
    app_only = {"glow-tour-explained", "glow-tour-control", "accent-hover"}
    expected = {k: v for k, v in page.items() if k not in app_only}
    website = _website_tokens(":root")
    assert website.pop("font-serif").startswith("'instrumentserif'")
    assert website == expected


def test_the_websites_light_tokens_are_the_one_light_palette() -> None:
    light = {k: canonical_colour(v) for k, v in PALETTES["light-1"].items()}

    assert _website_tokens(':root[data-theme="light"]') == light


def test_the_websites_theme_colour_follows_each_palettes_background() -> None:
    page = WEBSITE.read_text()
    (initial,) = re.findall(r'<meta name="theme-color" content="([^"]+)">', page)
    (light, dark) = re.search(r"metaTheme\.content = light \? '([^']+)' : '([^']+)'", page).groups()

    assert {"initial": initial, "light": light, "dark": dark} == {
        "initial": tokens()["bg"],
        "light": PALETTES["light-1"]["bg"],
        "dark": tokens()["bg"],
    }


# The landing page still writes two dark-1 colours as literals that the app now takes from tokens:
# its primary hover (dark-1's `--accent-hover`) and its bar's ground (`--bg` at 88%).
WEBSITE_DARK_LITERALS = {PALETTES["dark-1"]["accent-hover"], "rgba(7,7,10,.88)"}


def test_the_website_writes_no_colour_outside_its_palettes_and_the_spec_exceptions() -> None:
    light = re.compile(r':root\[data-theme="light"\]\s*\{[^}]*\}')
    outside = light.sub("", WEBSITE.read_text(), count=1)

    assert set(colour_literals(outside)) <= COLOUR_EXCEPTIONS | WEBSITE_DARK_LITERALS


def test_the_websites_light_primary_label_reads_on_hover() -> None:
    rules = parse_style_block(WEBSITE.read_text())
    light = {
        name.strip(): value.strip()
        for name, value in (d.split(":", 1) for d in rules[':root[data-theme="light"]'])
    }

    def resolve(value: str) -> str:
        var = re.fullmatch(r"var\((--[\w-]+)\)", value)
        return light[var.group(1)] if var else value

    (label,) = _declared(rules[".btn.primary"], "color")
    (ground,) = _declared(rules[':root[data-theme="light"] .btn.primary:hover'], "background")
    assert _contrast(resolve(label), resolve(ground)) >= 4.5


SETTINGS_JS = STYLE.with_name("settings.js")


def test_a_source_lane_is_a_plain_pill() -> None:
    lane_span = r"<span class=(.*?)>\$\{(?:esc\()?(?:t\(`lane\.\$\{)?s\.lane(?:\}`\))?\)?\}</span>"
    lane_spans = re.findall(lane_span, SETTINGS_JS.read_text())
    assert lane_spans == ['"pill"']


def test_the_websites_secondary_button_is_the_apps() -> None:
    html = WEBSITE.read_text()
    website = parse_style_block(html)
    app = parse_style_block(f"<style>{_render_partial('_components.css.j2')}</style>")
    hover = ".btn.secondary:where(:not(:disabled)):hover"
    for key in (".btn.secondary", hover):
        assert website[key] == app[key]
    assert set(re.findall(r'<a class="(btn\b[^"]*)"', html)) == {"btn primary", "btn secondary"}
    hovers = [key for key in website if ".btn" in key and ":hover" in key and "primary" not in key]
    assert hovers == [hover]


_SIZE = re.compile(
    r"calc\((?:clamp\((\d+)px, *([\d.]+)vw, *(\d+)px\)|(\d+)px) \* var\(--type-scale\)\)"
)
ZH = 'html[lang="zh-Hant"] '


def _font_px(declarations: set[str] | list[str], viewport: int) -> float:
    """The font size a rule sets at `viewport` px wide, from `font-size` or the `font` shorthand."""
    (match,) = [m for d in declarations if d.startswith("font") and (m := _SIZE.search(d))]
    low, vw, high, fixed = match.groups()
    if fixed:
        return float(fixed)
    return min(max(float(low), float(vw) * viewport / 100), float(high))


class _SecondLevelHeadings(HTMLParser):
    """Each <h2>'s class, None for an <h2> with no class."""

    def __init__(self) -> None:
        super().__init__()
        self.classes: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "h2":
            self.classes.append(dict(attrs).get("class"))


@pytest.mark.parametrize("lang", ["en", "zh-Hant"])
def test_the_landing_h1_is_larger_than_every_h2(lang: str) -> None:
    rules = parse_style_block(WEBSITE.read_text())

    def size(key: str, viewport: int) -> float:
        # A Chinese rule that sets no font keeps the English rule's size.
        override = rules.get(ZH + key) if lang == "zh-Hant" else None
        if override and not any(d.startswith("font") for d in override):
            override = None
        return _font_px(override or rules[key], viewport)

    # The page's every h2, by the rule that sizes it, so an h2 added later has to be named here:
    # the story's first chapter tag, then the two sections' headings.
    headings = _SecondLevelHeadings()
    headings.feed(WEBSITE.read_text())
    assert headings.classes == ["chapter-tag", "section-heading", "section-heading"]
    for viewport in (320, 360, 390, 720, 960, 1200, 1440, 1920):
        h1 = size(".hero h1", viewport)
        for h2 in (".chapter-tag", ".section-heading"):
            assert h1 > size(h2, viewport), f"{lang} at {viewport}px: h1 {h1} vs {h2}"
    # The hero line's role in ui-language.md §3 (owner, 2026-12-03: the approved landing page).
    assert size(".hero h1", 1920) == 84
    hero = rules[".hero h1"]
    assert "letter-spacing: -.038em" in hero
    assert [d for d in hero if d.startswith("font:") and ")/1.03 " in d]


def test_the_landing_page_stops_motion_on_request() -> None:
    assert parse_style_block(WEBSITE.read_text())[REDUCED_MOTION] == STILL


def _skip_unless_ci(reason: str) -> None:
    """Skipping is right on a machine without a browser, and wrong in CI."""
    assert not os.environ.get("CI"), f"CI must provide Chromium and Node: {reason}"
    pytest.skip(reason)


# Script drives the story's drawing, and no stylesheet rule reaches it, so
# the page runs in Chromium, as the page probes run theirs, with reduced motion
# emulated. A loop shows however it is scheduled: a frame or a timeout is counted when the
# page asks for it, since a loop asks again on every turn, and an interval each time it runs.
# Counted when it runs, a frame would include the one a loop asked for just before reduced
# motion turned on: it runs once to find the loop must stop, and a slow runner can run it
# after any settling wait.
COUNT_CALLBACKS = """(() => {
  window.__ran = 0;
  for (const name of ['requestAnimationFrame', 'setTimeout']) {
    const schedule = window[name];
    window[name] = function (...args) { window.__ran++; return schedule.apply(window, args); };
  }
  const every = window.setInterval;
  window.setInterval = function (callback, ...rest) {
    const counted = typeof callback !== 'function' ? callback
      : function (...args) { window.__ran++; return callback.apply(this, args); };
    return every.call(window, counted, ...rest);
  };
})();"""
LANDING_MOTION = """
const job = JSON.parse(process.env.PROBE_JOB);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const reduce = (on) => call('Emulation.setEmulatedMedia', { features: [
  { name: 'prefers-reduced-motion', value: on ? 'reduce' : 'no-preference' }] });
const open = async (reduced) => {
  await reduce(reduced);
  await call('Page.navigate', { url: 'about:blank' });
  await settled(`location.href === 'about:blank'`);
  await call('Page.navigate', { url: job.url });
  await settled(`location.protocol === 'file:'`);
  await sleep(job.settle);
};
const ran = async (ms) => {
  const before = await evaluate('window.__ran');
  await sleep(ms);
  return (await evaluate('window.__ran')) - before;
};
// Polled, not one fixed glimpse, so a slow runner that starts the motion late still
// sees it; a page that never moves still returns 0 at the deadline.
const moving = async () => {
  const before = await evaluate('window.__ran');
  for (const end = Date.now() + job.deadline; Date.now() < end; await sleep(job.poll)) {
    const now = await evaluate('window.__ran');
    if (now > before) return now - before;
  }
  return 0;
};
const drawn = () => evaluate(`document.getElementById('flow-canvas').dataset.frame === 'end'`);
await call('Page.enable');
await call('Network.enable');
// The waitlist's verification widget is a third party's script, with timers of its own
// that are not the page's motion.
await call('Network.setBlockedURLs', { urls: [
  '*fonts.googleapis.com*', '*fonts.gstatic.com*', '*challenges.cloudflare.com*'] });
await call('Emulation.setDeviceMetricsOverride',
  { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
await call('Page.addScriptToEvaluateOnNewDocument', { source: job.count });
const seen = {};
await open(true);
seen.fromLoad = { ran: await ran(job.window), drawn: await drawn() };
await open(false);
// At the top the story's drawing is already close enough to the view to run.
const top = await moving();
await reduce(true);
await sleep(job.settle);
seen.atTop = { before: top, ran: await ran(job.window) };
await open(false);
// Into the story's last chapter, where the drawing is pinned in view and keeps flowing. Past the
// story the page stops drawing once the drawing has settled, so there would be nothing to stop;
// `instant`, because the page asks for smooth scrolling and that would make the timing vary.
await evaluate(`(() => {
  const track = document.getElementById('story-track');
  const stage = document.getElementById('story-stage');
  const root = document.documentElement;
  const bar = parseFloat(getComputedStyle(root).getPropertyValue('--bar-h')) || 60;
  const span = track.offsetHeight - stage.offsetHeight;
  const top = track.getBoundingClientRect().top + scrollY - bar + 0.95 * span;
  scrollTo({ top, behavior: 'instant' });
})()`);
await sleep(job.skip);
const drawing = await moving();
await reduce(true);
await sleep(job.settle);
seen.duringDrawing = { before: drawing, ran: await ran(job.window), drawn: await drawn() };
process.stdout.write(JSON.stringify(seen));
socket.close();
"""


@pytest.fixture(scope="module")
def landing_motion() -> dict[str, dict]:
    """What the landing page ran under reduced motion, from the start and turned on later."""
    try:
        browser = find_browser(None)
        require_node()
    except SystemExit as missing:
        _skip_unless_ci(f"no browser to run the landing page in ({missing})")
    job = {
        "url": WEBSITE.as_uri(),
        "count": COUNT_CALLBACKS,
        "settle": 200,
        # A loop ticking slower than this window can pass unseen.
        "window": 1000,
        "poll": 20,
        "deadline": 5000,
        # Past the scroll's own frame, with the drawing moving in the last chapter.
        "skip": 400,
    }
    # The driver's connection, up to where it reads its own job.
    connect = DRIVER[: DRIVER.index("const job = ")]
    with chromium(browser) as socket_url:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", connect + LANDING_MOTION],
            env={**os.environ, "CDP_WS": socket_url, "PROBE_JOB": json.dumps(job)},
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
        )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_under_reduced_motion_the_landing_page_runs_no_loop_and_shows_the_end(
    landing_motion: dict[str, dict],
) -> None:
    assert landing_motion["fromLoad"] == {"ran": 0, "drawn": True}


def test_reduced_motion_turned_on_at_the_top_stops_it(
    landing_motion: dict[str, dict],
) -> None:
    seen = landing_motion["atTop"]
    assert seen["before"] > 0, "nothing was moving at the top, so stopping it shows nothing"
    assert seen["ran"] == 0


def test_reduced_motion_turned_on_while_the_drawing_moves_stops_it_at_its_end(
    landing_motion: dict[str, dict],
) -> None:
    seen = landing_motion["duringDrawing"]
    assert seen["before"] > 0, "the drawing was not moving, so stopping it shows nothing"
    assert seen["ran"] == 0
    assert seen["drawn"]


def _edition_cards() -> dict[str, str]:
    page = WEBSITE.read_text()
    local, cloud, hosted = re.findall(r'<a class="edition.*?</a>', page, re.DOTALL)
    return {"local": local, "cloud": cloud, "hosted": hosted}


SENTENCE_ENDS = {"en": r"[.;!?]", "zh": r"[。；！？]"}
# A limit that something is missing is stated with one of these. The Chinese are whole
# negated forms, because a bare 不 or 無 also opens 不只, 不僅 and 無論.
DENIALS = {
    "en": r"\b(?:no|not|never|cannot|without)\b|n't",
    "zh": r"沒有|不能|無法|不支援|不提供|未提供",
}
# What a limit says is needed stops being needed with one of these: `no` within a
# few words of the need, or a denied verb of needing.
NEEDS_NOTHING = {
    "en": r"\bno\s+(?:[\w-]+\s+){{0,3}}?(?:{needs})"
    r"|(?:\bnot|n't|\bnever)\s+(?:\w+\s+)?(?:need|requir)",
    "zh": r"不需|無需|無須|毋須|不必|不用|免|不要",
}


# A limit is the words it cannot be stated without, found in one sentence, not the
# sentence itself, and whether that sentence denies something or names a need.
# `Worker` alone, because `Workers` is the Cloudflare plan the card also names.
@pytest.mark.parametrize(
    ("card", "limit", "en", "zh", "denied"),
    [
        (
            "local",
            "newsletter",
            [r"\bnewsletter", r"\bworker\b", r"\bdomain\b"],
            ["電子報", r"Worker(?!s)", "網域"],
            False,
        ),
        (
            "cloud",
            "vote",
            [r"\bvot", r"\bworker\b", r"\bsign|\blog"],
            ["投票", r"Worker(?!s)", "登入"],
            False,
        ),
    ],
)
def test_an_edition_card_that_names_newsletters_or_voting_states_that_limit(
    card: str, limit: str, en: list[str], zh: list[str], denied: bool
) -> None:
    """A card that names newsletters or voting states that limit, in both languages.

    The cards' limit text left when the owner ruled the landing page a product page with no
    technical details (2026-12-03), so no card names either today; this holds the first that does.
    """
    body = re.search(r'<p data-zh="([^"]*)">(.*?)</p>', _edition_cards()[card], re.DOTALL)
    assert body, f"the {card} card has no sentence"
    texts = {"en": body[2].strip(), "zh": body[1].strip()}
    assert all(texts.values()), f"the {card} card's sentence is empty in a language: {texts}"
    # Both languages name the capability or neither does, so the limit is held in both or none.
    named = {
        language: bool(re.search(words[0], texts[language], re.IGNORECASE))
        for language, words in (("en", en), ("zh", zh))
    }
    assert named["en"] == named["zh"], f"the {card} card names {limit} in one language only"
    for language, text, words in (("en", texts["en"], en), ("zh", texts["zh"], zh)):
        if not named[language]:
            continue
        sentences = [
            sentence
            for sentence in re.split(SENTENCE_ENDS[language], text)
            if all(re.search(word, sentence, re.IGNORECASE) for word in words)
        ]
        assert sentences, f"{language}: no sentence names all of {words}"
        if denied:
            stated = [s for s in sentences if re.search(DENIALS[language], s, re.IGNORECASE)]
        else:
            nothing = NEEDS_NOTHING[language].format(needs="|".join(words[1:]))
            stated = [s for s in sentences if not re.search(nothing, s, re.IGNORECASE)]
        assert stated, f"{language}: {sentences} no longer state the {limit} limit"


async def test_the_local_server_authorizes_votes() -> None:
    """`cyris triage-ui` hands its server a SQLite store; only that is read here (ADR-0044)."""
    # The local card no longer speaks of votes (owner, 2026-12-03), so no card claim is checked.
    app = TriageServer(article_store=object(), store_is_local=True)._app
    app.freeze()
    request = make_mocked_request("GET", "/api/vote", headers={"Host": "127.0.0.1"}, app=app)
    probe = await app._handle(request)
    assert json.loads(probe.text) == {"authorized": True, "theme": "system"}


@pytest.mark.parametrize(
    "retired",
    [
        # Votes order items within a layer (domain/layers.py); "reorder" reads as reshuffling
        # the whole issue.
        "reorder",
        "調整之後各期的排序",
        "data-pre",
        # News paragraphs are no longer written (ADR-0023): a Topics card lists its articles.
        "cites each",
        "引用每一篇",
        # A new local install goes through the wizard (docs/install-local.md).
        "sources.example.yaml",
    ],
)
def test_the_landing_page_drops_a_claim_the_product_does_not_keep(retired: str) -> None:
    assert retired not in WEBSITE.read_text()


# The owner's lead (2026-12-30).
DESCRIPTION_LEAD = {
    "en": "Cyris turns the RSS feeds and newsletters you choose into one digest.",
    "zh": "Cyris 把你選的 RSS 與電子報整理成一份摘要。",
}


def test_every_landing_description_is_one_text_per_language_with_the_same_lead() -> None:
    page = WEBSITE.read_text()
    tags = re.findall(r'<meta [^>]*description"[^>]*>', page)
    english = [re.search(r' content="([^"]*)"', tag)[1] for tag in tags]
    chinese = [re.search(r' data-zh-content="([^"]*)"', tag)[1] for tag in tags]
    assert len(tags) == 3
    assert len(set(english)) == 1
    assert len(set(chinese)) == 1
    assert english[0].startswith(DESCRIPTION_LEAD["en"])
    assert chinese[0].startswith(DESCRIPTION_LEAD["zh"])


def test_an_unavailable_choice_dims_everything_but_its_state() -> None:
    rules = parse_style_block(f"<style>{_render_partial('_components.css.j2')}</style>")
    assert rules[".choice.unavailable"] == {"cursor: not-allowed"}
    assert rules[".choice.unavailable input, .choice.unavailable .name"] == {"opacity: .5"}


# Every installation renders these files, so an example in them must suit any reader's
# deployment: RFC 2606 domains for addresses, and no date from one deployment's history.
# `static/vendor/` and `static/fonts/` are third-party files as built, with their notes; no example.
# `static/google-g.png` and `static/google-g-light.png` are Google's images, not text.
PRODUCT_FILES = sorted(
    path
    for path in Path(cyris.__file__).parent.rglob("*")
    if path.is_file()
    and {"templates", "static"} & set(path.parts)
    and not {"vendor", "fonts"} & set(path.parts)
    and path.suffix != ".png"
)
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
RESERVED_SUFFIXES = (".example", ".invalid", ".test")
COMMENTS = re.compile(r"/\*.*?\*/|\{#.*?#\}|<!--.*?-->|^\s*//.*?$", re.DOTALL | re.MULTILINE)


def _unreserved_addresses(text: str) -> list[str]:
    domains = re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text)
    return [d for d in domains if d not in RESERVED_DOMAINS and not d.endswith(RESERVED_SUFFIXES)]


def _dates_outside_comments(text: str) -> list[str]:
    return re.findall(r"\b\d{4}-\d{2}-\d{2}\b", COMMENTS.sub("", text))


def test_the_product_files_are_found() -> None:
    names = {path.name for path in PRODUCT_FILES}
    assert {"settings.html.j2", "digest.html.j2", "settings.js", "style.css"} <= names


def test_an_address_on_a_real_domain_is_reported() -> None:
    planted = 'placeholder="from:hi@letter.com" value="you@example.com" x="a@b.test"'
    assert _unreserved_addresses(planted) == ["letter.com"]


def test_a_date_outside_a_comment_is_reported() -> None:
    planted = "/* 2026-08-30 */\n  // 2026-08-31\n{# 2026-09-01 #}<p>before 2026-09-18</p>"
    assert _dates_outside_comments(planted) == ["2026-09-18"]


@pytest.mark.parametrize("path", PRODUCT_FILES, ids=lambda path: path.name)
def test_a_product_example_suits_any_deployment(path: Path) -> None:
    text = path.read_text()
    assert _unreserved_addresses(text) == []
    assert _dates_outside_comments(text) == []


@pytest.mark.parametrize("page, control", [("settings", "timezone"), ("onboarding", "o-timezone")])
def test_the_timezone_names_no_region_of_its_own(page: str, control: str) -> None:
    # Its options are the reader's browser's zones, filled in by the script.
    assert f'<select class="select" id="{control}"></select>' in _source(page)


PAGES = ["index", "digest", "raw", "settings", "labels", "onboarding", "interest"]


def _head(html: str) -> str:
    return html[: html.index("</head>")]


@pytest.mark.parametrize("page", PAGES)
def test_every_page_links_the_favicon(page: str) -> None:
    assert '<link rel="icon" href="favicon.svg" type="image/svg+xml">' in _head(_source(page))


@pytest.mark.parametrize("page", PAGES)
def test_every_page_describes_itself(page: str) -> None:
    descriptions = re.findall(r'<meta name="description" content="([^"]+)">', _head(_source(page)))
    assert len(descriptions) == 1
    assert "Cyris" in descriptions[0]


@pytest.mark.parametrize("page", PAGES)
def test_every_page_asks_for_native_controls_in_either_scheme(page: str) -> None:
    assert re.findall(r'<meta name="color-scheme"[^>]*>', _head(_source(page))) == [
        '<meta name="color-scheme" content="light dark">'
    ]


def test_the_published_favicon_is_the_websites() -> None:
    assert FAVICON.read_bytes() == (REPO / "website" / "assets" / "favicon.svg").read_bytes()


@pytest.mark.parametrize("palette", PALETTES)
def test_the_interest_graph_text_and_fills_reach_their_contrast(palette: str) -> None:
    colours = PALETTES[palette]
    for ground in ("bg", "bg-elev"):
        for name in ("accent", "text-dim", "text-faint"):
            assert _contrast(colours[name], colours[ground]) >= 3
        assert _contrast(colours["text"], colours[ground]) >= 4.5


def _mix_share_at(fill: str, b: float) -> float:
    """The share of the polarity colour in a node's `color-mix` fill at brightness `b`."""
    share = re.search(
        r"var\(--(?:accent|text-dim)\) calc\(([\d.]+)% \+ ([\d.]+)% \* var\(--b\)\)", fill
    )
    assert share is not None, fill
    return float(share.group(1)) + float(share.group(2)) * b


@pytest.mark.parametrize("polarity", ["up", "down"])
def test_an_unheld_node_keeps_its_polarity_and_a_hold_brightens_it(polarity: str) -> None:
    css = _render_partial("_components.css.j2")
    [fill] = [
        d
        for d in parse_style_block(f"<style>{css}</style>")[f".graph-node.{polarity}"]
        if d.startswith("fill:")
    ]

    assert 0 < _mix_share_at(fill, 0) < _mix_share_at(fill, 1) == 100


# Section 1 principle 8: ornaments the owner removed because they read as a generated page
# (2026-12-19, 2026-12-20). The hover focus's glow and lift and the logo's glow are held by
# test_no_hover_moves_anything_but_the_brand_mark, test_only_a_raised_surface_or_the_tour_pointer_
# casts_a_shadow and test_the_brand_mark_is_a_flat_accent_ring.
REMOVED_ORNAMENT_SOURCES = [*GUARDED, "website"]


def _rules_in(source: str) -> dict:
    text = WEBSITE.read_text() if source == "website" else _source(source)
    return parse_style_block(text if "<style" in text else f"<style>{text}</style>")


@pytest.mark.parametrize("source", REMOVED_ORNAMENT_SOURCES)
def test_the_current_page_link_changes_only_its_colour_and_weight(source: str) -> None:
    current = {
        key: declarations
        for key, declarations in _rules_in(source).items()
        if '.site-nav a[aria-current="page"]' in key or ".nav-links" in key
    }
    assert [key for key in current if "::after" in key or "::before" in key] == []
    lines = ("border-bottom", "text-decoration", "box-shadow")
    drawn = {
        key: sorted(
            x for x in declarations if x.split(":")[0] in lines and not x.endswith(": none")
        )
        for key, declarations in current.items()
    }
    assert {key: found for key, found in drawn.items() if found} == {}


@pytest.mark.parametrize("source", REMOVED_ORNAMENT_SOURCES)
def test_no_section_marker_has_a_line_before_it(source: str) -> None:
    markers = (".section-tag", ".chapter-tag", ".section-kicker")
    keys = _rules_in(source)
    assert [k for k in keys if any(m in k for m in markers) and "::before" in k] == []


@pytest.mark.parametrize("source", REMOVED_ORNAMENT_SOURCES)
def test_no_page_draws_a_grid_behind_it(source: str) -> None:
    rules = _rules_in(source)
    assert [d for d in rules.get("body", []) if d.startswith("background-image")] == []
    # --grid is the interest chart's gridline colour, a mark of data and nothing else.
    gridded = {k for k, d in rules.items() if any("var(--grid)" in x for x in d)}
    assert gridded <= {".graph-gridline"}


def test_the_briefs_rows_number_themselves_without_padding() -> None:
    digest = receipt_fixtures()[1]
    assert re.findall(r'<span class="idx">([^<]*)</span>', digest)[:2] == ["1", "2"]


# Every page a reader opens, which sets the reader's theme before it is first drawn (ADR-0114).
THEMED_PAGES = ["index", "digest", "raw", "settings", "labels", "onboarding", "interest"]
_FIRST_STYLE = re.compile(r'<style\b|<link rel="stylesheet"')


@pytest.mark.parametrize("page", THEMED_PAGES)
def test_each_page_sets_the_theme_in_its_head_before_any_style(page: str) -> None:
    html = _source(page)
    script = html.index(theme_script())

    assert html.count(theme_script()) == 1
    assert script < _FIRST_STYLE.search(html).start()
    assert script < html.index("</head>")


def test_the_settings_page_offers_system_and_each_palette_with_its_swatch() -> None:
    html = _source("settings")
    group = re.search(
        r'<div class="choices" id="themes" role="radiogroup"[^>]*>(.*?)</div>', html, re.S
    )[1]

    radios = re.findall(r'<input type="radio" name="theme" value="([\w-]+)">', group)
    swatches = re.findall(r'<span class="swatch" data-palette="([\w-]+)"></span>', group)
    assert radios == swatches == ["system", *PALETTES]
