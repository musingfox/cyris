"""Shared helpers for the tests that hold the reader-facing CSS to the UI spec.

It parses CSS from pages and stylesheets into comparable rules, holds the colour
exceptions the tests allow (the tokens come from ``_tokens.css.j2``), names what
breaks the spec (colour literals, hand-written font stacks, unscaled font sizes,
off-spec transitions, shadows, off-scale spacing, rem sizes, off-token radii, style
attributes, repeated component blocks), maps which CSS partials a page template
includes, and renders the fixed index, digest and raw pages those checks read.
"""

import functools
import re
from collections import Counter
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import Environment, nodes

from cyris.adapters.output.html_digest import PALETTES, HtmlDigestWriter
from cyris.domain.models import (
    ArticleState,
    DigestContent,
    DigestItem,
    DigestSection,
    Lane,
    StoredArticle,
    UsageStats,
)

_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_WHITESPACE = re.compile(r"\s+")

REPO = Path(__file__).resolve().parents[1]

# The colour literals a page may write outside `:root`, in canonical form. Section 2
# of docs/design/ui-language.md points here; a new one is added here, with its reason.
COLOUR_EXCEPTIONS = frozenset(
    {
        "rgba(0,0,0,.55)",  # the landing page's card shadows, darker than --bg
        "#131314",  # the Google button's fill (Google's branding guidelines, Dark style)
        "#8e918f",  # the Google button's 1px stroke
        "#e3e3e3",  # the Google button's text
        # The Google button's Light style, which the light palettes take (the guidelines' row).
        "#747775",  # its 1px stroke
        "#1f1f1f",  # its text
        # The Claude button, as Anthropic's buttons page gives it (static/claude-button.css): both
        # variants' colours, which the page lists and a site may not change, and the logo's.
        "#ffffff",  # the light button's fill, and the Google button's Light fill
        "#f5f4ed",  # the light button's fill on hover
        "#141413",  # the dark button's fill, and the light button's text
        "#87867f",  # the light button's border
        "#262624",  # the dark button's fill on hover
        "#faf9f5",  # the dark button's text
        "#73726c",  # the dark button's border
        "#d97757",  # the logo
    }
)

# Where each palette of docs/design/ui-language.md §2 is declared, keyed as parse_style_block keys
# them: dark-1 on `:root`, each other on its `data-theme`, and light-1 again for a reader who chose
# none while the system asks for light. `adapters/output/palettes.json` holds the values.
PALETTE_RULES = (
    ("dark-1", ":root"),
    ("dark-2", ':root[data-theme="dark-2"]'),
    ("light-1", ':root[data-theme="light-1"]'),
    ("light-2", ':root[data-theme="light-2"]'),
    ("light-1", "@media (prefers-color-scheme: light) | :root:not([data-theme])"),
)

# The settings page's Theme swatches, keyed as parse_style_block keys them: each draws its palette's
# own `bg` and `accent` whatever palette the page is in, and System dark-1's and light-1's beside
# each other, so they write those palettes.json values and no other colour.
SWATCH_RULES = frozenset(f'.swatch[data-palette="{name}"]' for name in ("system", *PALETTES))
_SWATCH_COLOURS = frozenset(
    colours[token].lower() for colours in PALETTES.values() for token in ("bg", "accent")
)

# The section 4 components `_components.css.j2` defines, keyed as parse_style_block
# keys them. Listed rather than derived so a component that goes missing, or a
# stray selector that slips in, is a difference instead of a new truth.
COMPONENT_SELECTORS = frozenset(
    {
        ".btn",
        ".btn.sm",
        ".btn.primary",
        ".btn.primary:where(:not(:disabled)):hover",
        ".btn.secondary",
        ".btn.secondary:where(:not(:disabled)):hover",
        ".btn.danger",
        ".btn.danger:where(:not(:disabled)):hover, .btn.danger.armed",
        ".btn:where(:not(:disabled)):active",
        ".btn:disabled",
        ".input, .select",
        ".select",
        ".input:focus, .select:focus",
        ".input:disabled, .select:disabled",
        ".input.invalid",
        ".select.invalid",
        '.input[aria-invalid="true"]',
        '.select[aria-invalid="true"]',
        "textarea.input",
        ".field",
        "details.more summary",
        "details.more summary::before",
        "details.more[open] summary::before",
        "details.more p",
        ".choices",
        ".choices.invalid",
        ".choice",
        ".choice:last-child",
        ".choices > .choice:first-child",
        ".choices > .choice:last-child, .sources-check > .choice:last-child",
        ".choices > .choice:only-child",
        ".choices > .choice, .sources-check > .choice",
        ".choices > .choice::after, .sources-check > .choice::after",
        ".choice:hover",
        ".choice input",
        ".choice.unavailable",
        ".choice.unavailable input, .choice.unavailable .name",
        ".choice.unavailable:hover",
        ".sources-check",
        ".sources-check > .label",
        ".sources-check .choice",
        ".choice .name",
        ".tiles",
        ".tile",
        ".tile:hover",
        ".tile:active",
        ".tile::after",
        '.tile[aria-pressed="true"]',
        '.tile[aria-pressed="true"]::after',
        '.tile[aria-pressed="true"] .label',
        ".tile .name",
        ".seg",
        ".seg > *",
        ".seg > *:hover",
        '.seg > [aria-current="page"], .seg > [aria-pressed="true"]',
        ".panel",
        ".panel + .panel",
        ".panel > :first-child",
        ".panel > :last-child",
        ".panel-head",
        ".panel-body",
        ".panel-body .block",
        ".account-list",
        ".account-list strong",
        ".list-row",
        ".list-row:last-child",
        ".list-row:hover",
        ".pill",
        ".pill.score",
        ".state",
        ".state.accepted",
        ".state.pending",
        ".state.rejected",
        ".notice",
        ".notice.err",
        ".label",
        ".data",
        ".display",
        'html[lang^="zh"] .display',
        ".heading",
        'html[lang^="zh"] .heading',
        ".small",
        ".site-bar",
        ".site-bar-inner",
        ".brand",
        ".brand-mark",
        ".brand-mark .plate",
        ".brand-mark .iris",
        ".brand:hover .brand-mark .iris",
        ".brand-name",
        ".site-nav",
        ".site-nav a",
        ".site-nav a:hover",
        '.site-nav a[aria-current="page"]',
        ".page-head",
        ".issue-bar",
        ".issue-bar-inner",
        ".issue-id",
        ".graph-map",
        ".graph-node.up",
        ".graph-node.down",
        ".graph-node.mixed",
        ".read-progress",
        ".read-progress span",
        ".read-progress span + span",
        ".read-progress i",
        "[hidden]",
        ".btn.sm, .brand, .site-nav a, details.more summary",
        ".btn.sm::after, .brand::after, .site-nav a::after",
        "details.more summary::after",
        "@media (max-width: 720px) | .site-nav",
    }
)


CSS_PARTIALS = (
    "_tokens.css.j2",
    "_components.css.j2",
    "_page.css.j2",
    "_masthead.css.j2",
    "_footer.css.j2",
    "_promote.css.j2",
)


def include_sites(env: Environment, template_name: str) -> dict[str, dict[str, object]]:
    """Map each CSS partial a template includes to the parameters it passes.

    Parameters are read from the template's own syntax tree, so a renamed or
    retyped one is seen exactly as Jinja sees it.
    """
    source = env.loader.get_source(env, template_name)[0]
    tree = env.parse(source)
    sites: dict[str, dict[str, object]] = {}
    wrapped: set[int] = set()
    for with_node in tree.find_all(nodes.With):
        parameters = {
            target.name: value.as_const()
            for target, value in zip(with_node.targets, with_node.values, strict=True)
        }
        for include in with_node.find_all(nodes.Include):
            wrapped.add(id(include))
            if (name := include.template.as_const()) in CSS_PARTIALS:
                sites[name] = parameters
    for include in tree.find_all(nodes.Include):
        if id(include) not in wrapped and (name := include.template.as_const()) in CSS_PARTIALS:
            sites[name] = {}
    return sites


RuleDeclarations = set[str] | list[str]


def _normalized_declaration(declaration: str) -> str:
    """Normalize a declaration without changing declaration ordering."""
    property_name, value = declaration.split(":", 1)
    return f"{property_name.strip()}: {_WHITESPACE.sub(' ', value).strip()}"


def _split_declarations(css: str) -> list[str]:
    """Split declarations while respecting strings and parenthesized values."""
    declarations: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    escaped = False
    for index, character in enumerate(css):
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
        elif character in {"'", '"'}:
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == ";" and depth == 0:
            if declaration := css[start:index].strip():
                declarations.append(_normalized_declaration(declaration))
            start = index + 1
    if declaration := css[start:].strip():
        declarations.append(_normalized_declaration(declaration))
    return declarations


def _matching_brace(css: str, opening: int) -> int:
    """Find an opening brace's mate, accounting for quoted CSS strings."""
    depth = 0
    quote: str | None = None
    escaped = False
    for index in range(opening, len(css)):
        character = css[index]
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in {"'", '"'}:
            quote = character
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unclosed CSS rule")


def _parse_rules(css: str, prefixes: tuple[str, ...], rules: dict[str, RuleDeclarations]) -> None:
    position = 0
    while position < len(css):
        while position < len(css) and css[position].isspace():
            position += 1
        if position == len(css):
            return
        opening = css.find("{", position)
        if opening == -1:
            return
        selector = css[position:opening].strip()
        closing = _matching_brace(css, opening)
        contents = css[opening + 1 : closing]
        if selector.startswith("@"):
            _parse_rules(contents, (*prefixes, selector), rules)
        elif selector:
            key = " | ".join((*prefixes, selector))
            declarations = _split_declarations(contents)
            existing = rules.get(key)
            if existing is None:
                ordered = selector in {"body", ":root"} and not prefixes
                rules[key] = declarations if ordered else set(declarations)
            elif isinstance(existing, list):
                existing.extend(declarations)
            else:
                existing.update(declarations)
        position = closing + 1


def parse_style_block(html: str) -> dict[str, RuleDeclarations]:
    """Return normalized CSS rules from every inline ``<style>`` block in HTML.

    Rules under at-rules retain their complete ancestor path so changes to a media
    query or keyframe scope cannot masquerade as a top-level rule change.
    ``body`` alone preserves declaration order because its background shorthand
    must precede its background longhands. A selector declared more than once at
    the same path merges rather than overwrites, so no block can be dropped from
    the receipt by a later one repeating its selector.
    """
    rules: dict[str, RuleDeclarations] = {}
    for style in re.findall(r"<style\b[^>]*>(.*?)</style\s*>", html, re.DOTALL | re.IGNORECASE):
        _parse_rules(_COMMENT.sub("", style), (), rules)
    return rules


# Keywords such as transparent, currentColor and inherit are not colours of their
# own, so they stay out of this list.
_NAMED_COLOURS = (
    "aqua|black|blue|fuchsia|gray|grey|green|lime|maroon|navy|olive|orange|purple|red|"
    "silver|teal|white|yellow|beige|brown|coral|crimson|cyan|gold|indigo|ivory|khaki|"
    "magenta|orchid|pink|plum|salmon|tan|tomato|violet|wheat"
)
_COLOUR = re.compile(
    rf"#[0-9a-fA-F]{{3,8}}\b|\b(?:rgba?|hsla?)\([^)]*\)|(?<![\w-])(?:{_NAMED_COLOURS})(?![\w-])",
    re.IGNORECASE,
)


# A page's palette as the stylesheets select it: the reader's `data-theme` (None when they chose
# none) and the system's colour scheme.
LIGHT_SCHEME = "@media (prefers-color-scheme: light)"
_PALETTE_SCOPE = re.compile(
    r'(?::root(?:\[data-theme="([\w-]+)"\]|(:not\(\[data-theme\]\)))?\s+)?(.+)'
)


def declarations_under(
    css_source: str, selector: str, theme: str | None, scheme: str
) -> dict[str, str]:
    """What `selector`'s rules declare for a reader with `theme` under the system's `scheme`.

    A rule counts when it names `selector` bare, scoped to that `data-theme`, or scoped to no
    `data-theme` under the light-scheme media query while the system is light. Later rules win, as
    the scoped ones would by their higher specificity.
    """
    drawn: dict[str, str] = {}
    for key, declarations in _rules(css_source).items():
        media, _, selectors = key.rpartition(" | ")
        if media and not (media == LIGHT_SCHEME and scheme == "light"):
            continue
        for item in split_selector_list(selectors):
            scope, unset, target = _PALETTE_SCOPE.fullmatch(item.strip()).groups()
            if target != selector or (scope and scope != theme) or (unset and theme is not None):
                continue
            drawn.update(d.split(": ", 1) for d in declarations)
    return drawn


def canonical_colour(literal: str) -> str:
    """Lowercase, drop whitespace, and write ``0.5`` as ``.5``."""
    return re.sub(r"(?<![\d.])0\.", ".", _WHITESPACE.sub("", literal.lower()))


def colour_literals(css_source: str) -> list[str]:
    """Return every colour literal outside the palette rules that ``COLOUR_EXCEPTIONS`` lacks; a
    Theme swatch's rule may also write the palettes' own ``bg`` and ``accent``.

    Declaration values are scanned in canonical form, so ``rgba(198, 255, 61,
    0.45)`` and ``rgba(198,255,61,.45)`` are one literal.
    """
    palettes = {key for _, key in PALETTE_RULES}
    found = []
    for key, declarations in _rules(css_source).items():
        if key in palettes:
            continue
        allowed = COLOUR_EXCEPTIONS | (_SWATCH_COLOURS if key in SWATCH_RULES else frozenset())
        for declaration in declarations:
            for literal in _COLOUR.findall(declaration.split(":", 1)[1]):
                if (colour := canonical_colour(literal)) not in allowed:
                    found.append(colour)
    return found


def mirror_diff(style_css: str, partial_css: str) -> list[str]:
    """Name rules whose declarations differ between static and partial CSS."""
    style = _rules(style_css)
    partial = _rules(partial_css)
    style.pop("body", None)
    return sorted(key for key in set(style) | set(partial) if style.get(key) != partial.get(key))


def _rules(source: str) -> dict[str, RuleDeclarations]:
    """Parse an HTML page's style blocks, or bare CSS when there are none."""
    return parse_style_block(source if "<style" in source else f"<style>{source}</style>")


def root_declarations(css_source: str) -> list[str]:
    """Return ordered ``:root`` declarations from CSS or an HTML style block."""
    declarations = _rules(css_source)[":root"]
    assert isinstance(declarations, list)
    return declarations


def split_selector_list(selector: str) -> list[str]:
    """Split a selector list on its top-level commas, normalizing whitespace."""
    parts: list[str] = []
    depth = 0
    start = 0
    for index, character in enumerate(selector):
        if character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
        elif character == "," and depth == 0:
            parts.append(selector[start:index])
            start = index + 1
    parts.append(selector[start:])
    return [key for part in parts if (key := _WHITESPACE.sub(" ", part).strip())]


def _count_selectors(css: str, counts: Counter[str]) -> None:
    position = 0
    while (opening := css.find("{", position)) != -1:
        selector = css[position:opening].strip()
        closing = _matching_brace(css, opening)
        if selector.startswith("@"):
            _count_selectors(css[opening + 1 : closing], counts)
        else:
            counts.update(split_selector_list(selector))
        position = closing + 1


def rule_occurrences(css_source: str) -> Counter[str]:
    """Count how many rule blocks name each selector, at-rule scopes included.

    ``parse_style_block`` merges a repeated selector into one key, which is what
    a receipt wants and exactly what hides a page restyling a shared component
    with a second block of its own. This counts the blocks instead.
    """
    counts: Counter[str] = Counter()
    styles = re.findall(r"<style\b[^>]*>(.*?)</style\s*>", css_source, re.DOTALL | re.IGNORECASE)
    for style in styles or [css_source]:
        _count_selectors(_COMMENT.sub("", style), counts)
    return counts


_SCALED = re.compile(r"calc\(.+\*\s*var\(--type-scale\)\)")
_LENGTH = re.compile(r"(?<![\w-])\d*\.?\d+(?:px|r?em|%|pt|v[wh]|ch|ex)\b")


def unscaled_font_sizes(css_source: str) -> list[str]:
    """Name every font size a source sets without multiplying ``--type-scale``.

    Reads every rule, at-rule scopes included: a ``font-size`` whose value is not
    ``calc(<base> * var(--type-scale))``, and a ``font`` shorthand carrying a
    length, since that length is a font size too.
    """
    found = []
    for key, declarations in _rules(css_source).items():
        for declaration in declarations:
            prop, value = (part.strip() for part in declaration.split(":", 1))
            if (prop == "font-size" and not _SCALED.fullmatch(value)) or (
                prop == "font" and _LENGTH.search(value)
            ):
                found.append(f"{key} | {declaration}")
    return found


_FONT_NAME = re.compile(r"Geist", re.IGNORECASE)


def font_stack_literals(css_source: str) -> list[str]:
    """Name every font stack written out by hand instead of through a ``--font-*`` token.

    ``:root`` is where the tokens themselves spell the stacks, so it is skipped.
    """
    found = []
    for key, declarations in _rules(css_source).items():
        if key == ":root":
            continue
        for declaration in declarations:
            prop, value = (part.strip() for part in declaration.split(":", 1))
            if prop in {"font-family", "font"} and _FONT_NAME.search(value):
                found.append(f"{key} | {declaration}")
    return found


_OFF_SPEC_MOTION = re.compile(r"(?<![\w-])(?:all|transform)(?![\w-])|(?<![\w-])\d*\.?\d+m?s\b")


def off_spec_transitions(
    css_source: str, exempt: frozenset[tuple[str, str]] = frozenset()
) -> list[str]:
    """Name every transition that moves ``transform`` or ``all``, or times itself.

    The spec's section 4 lets a transition change colours and opacity only, over
    ``--t-fast``, so a literal duration is as much a miss as a forbidden property.
    ``exempt`` lets through exact ``(rule key, declaration)`` pairs the spec
    allows by name, and nothing near them.
    """
    found = []
    for key, declarations in _rules(css_source).items():
        for declaration in declarations:
            prop, value = (part.strip() for part in declaration.split(":", 1))
            if (key, declaration) in exempt:
                continue
            if prop.startswith("transition") and _OFF_SPEC_MOTION.search(value):
                found.append(f"{key} | {declaration}")
    return found


def box_shadows(css_source: str, exempt: frozenset[tuple[str, str]] = frozenset()) -> list[str]:
    """Name every shadow a source draws that the spec does not allow by name.

    ``exempt`` lets through exact ``(rule key, declaration)`` pairs the spec allows
    by name, such as the digest's hover focus glow, and nothing near them.
    """
    return [
        f"{key} | {declaration}"
        for key, declarations in _rules(css_source).items()
        for declaration in declarations
        if declaration.split(":", 1)[0].strip() == "box-shadow"
        and declaration.split(":", 1)[1].strip() != "none"
        and (key, declaration) not in exempt
    ]


_ACCENT_GRADIENT = re.compile(r"gradient\([^;]*var\(--accent")


def gradient_glows(css_source: str) -> list[str]:
    """Name every radial gradient, and every gradient painted from an accent token."""
    return [
        f"{key} | {declaration}"
        for key, declarations in _rules(css_source).items()
        for declaration in declarations
        if "radial-gradient(" in declaration or _ACCENT_GRADIENT.search(declaration)
    ]


_SPACING = re.compile(
    r"(?:margin|padding|scroll-margin|scroll-padding)(?:-[\w-]+)?|(?:row-|column-)?gap"
)
_SCALE_TOKEN = re.compile(r"var\(--s-\d+\)")
_SPACING_LENGTH = re.compile(r"(?<![\w.-])-?(\d*\.?\d+)(?:px|r?em|%)(?![\w%])")


def spacing_literals(
    css_source: str, exempt: frozenset[tuple[str, str]] = frozenset()
) -> list[str]:
    """Name every margin, padding or gap that sets a length off the spacing scale.

    The scale's ``var(--s-N)`` tokens, ``0`` and ``auto`` pass; any other nonzero
    length is a literal. Widths, offsets and track sizes are geometry, not
    spacing, so they are not read. ``exempt`` lets through exact ``(rule key,
    declaration)`` pairs the spec sets by value, and nothing near them.
    """
    found = []
    for key, declarations in _rules(css_source).items():
        for declaration in declarations:
            prop, value = (part.strip() for part in declaration.split(":", 1))
            if (key, declaration) in exempt or not _SPACING.fullmatch(prop):
                continue
            lengths = _SPACING_LENGTH.findall(_SCALE_TOKEN.sub("", value))
            if any(float(number) for number in lengths):
                found.append(f"{key} | {declaration}")
    return found


_REM = re.compile(r"(?<![\w-])\d*\.?\d+rem\b")


def rem_values(css_source: str) -> list[str]:
    """Name every declaration sized in ``rem``; the spec's section 2 sizes in px."""
    return [
        f"{key} | {declaration}"
        for key, declarations in _rules(css_source).items()
        for declaration in declarations
        if _REM.search(declaration.split(":", 1)[1])
    ]


_SHAPE_TOKENS = {
    "var(--r-control)",
    "var(--r-tag)",
    "var(--r-card)",
    "var(--r-field)",
    "var(--r-step)",
    "var(--r-step-sm)",
    "50%",
}


def _is_shape(value: str) -> bool:
    """A radius is one shape token, or the corners of a longhand each a shape token or ``0``."""
    return all(part in _SHAPE_TOKENS | {"0"} for part in value.split())


def off_token_radii(css_source: str, exempt: frozenset[str] = frozenset()) -> list[str]:
    """Name every radius that is not a shape token or the round dot's ``50%``.

    A row at the end of a rounded list may round only its outer corners: each corner of the
    value is then a shape token or ``0``. `exempt` holds the `selector | declaration` strings a
    page is allowed by name.
    """
    found = []
    for key, declarations in _rules(css_source).items():
        for declaration in declarations:
            prop, value = (part.strip() for part in declaration.split(":", 1))
            off = re.fullmatch(r"border(-\w+)*-radius", prop) and not _is_shape(value)
            if off and f"{key} | {declaration}" not in exempt:
                found.append(f"{key} | {declaration}")
    return found


def style_attributes(html: str) -> list[str]:
    """Return every ``style`` attribute in HTML, which no CSS guard would otherwise read."""
    return re.findall(r"<[a-zA-Z][^>]*?\sstyle\s*=\s*(?:\"[^\"]*\"|'[^']*')", html)


_VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)


class _TextLangs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str | None]] = []
        self.runs: dict[str, str | None] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_ELEMENTS:
            return
        inherited = self.stack[-1][1] if self.stack else None
        self.stack.append((tag, dict(attrs).get("lang", inherited)))

    def handle_endtag(self, tag: str) -> None:
        while self.stack and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data: str) -> None:
        if data.strip() and self.stack and self.stack[-1][0] not in ("script", "style"):
            self.runs.setdefault(data.strip(), self.stack[-1][1])


def text_langs(html: str) -> dict[str, str | None]:
    """Each visible text run in a page, mapped to the `lang` it inherits (first occurrence)."""
    parser = _TextLangs()
    parser.feed(html)
    return parser.runs


def _item(title: str, url: str, source: str) -> DigestItem:
    return DigestItem(title=title, summary=f"{title} summary.", sources=[source], urls=[url])


def _raw_article(
    title: str, source: str, state: ArticleState, score: float | None
) -> StoredArticle:
    timestamp = datetime(2026, 1, 2, tzinfo=UTC)
    return StoredArticle(
        url=f"https://example.test/{title.lower().replace(' ', '-')}",
        original_id=title,
        title=title,
        content="Receipt fixture article.",
        published_at=timestamp,
        source_name=source,
        source_lane=Lane.SKIM,
        state=state,
        first_seen_at=timestamp,
        score=score,
    )


@functools.cache
def receipt_fixtures() -> tuple[str, str, str]:
    """Render fixed index, complete digest, and raw-page receipt inputs.

    The digest mirrors ``test_all_sections_render`` so each digest section has a
    reachable fixture. Fixed dates and records keep snapshots stable across runs.
    """
    writer = HtmlDigestWriter("/tmp/css-receipt")
    content = DigestContent(
        date="2026-01-02",
        period="morning",
        sources_processed=5,
        articles_received=20,
        articles_included=10,
        usage=UsageStats(input_tokens=1000, output_tokens=500, api_calls=3, model="receipt"),
        featured_articles=[
            DigestSection(
                heading="Top Stories",
                items=[
                    _item("Featured Story", "https://featured.test/story", "Source A"),
                    _item("Second Feature", "https://featured.test/second", "Source B"),
                ],
            )
        ],
        # A topic of two reports is a sand block; a topic of one is a water row.
        news_clusters=[
            DigestSection(
                heading="Tech Industry",
                items=[
                    DigestItem(
                        title="Tech Industry",
                        summary="Tech Industry summary.",
                        sources=["News A", "News B"],
                        urls=["https://news.test/a", "https://news.test/b"],
                    )
                ],
                members=[
                    _item("Report A", "https://news.test/a", "News A"),
                    _item("Report B", "https://news.test/b", "News B"),
                ],
                tags=["chips"],
                story_id="2026-01-02-morning-tech",
            ),
            DigestSection(
                heading="Lone report",
                items=[_item("Cluster", "https://news.test/cluster", "News A")],
            ),
        ],
        thematic_summaries=[
            DigestSection(
                heading="AI Research",
                description="Latest developments in AI",
                items=[_item("Research Paper", "https://arxiv.org/1234", "ArXiv")],
            )
        ],
        attention_sections=[
            DigestSection(
                heading="Worth Watching",
                items=[_item("Attention Item", "https://blog.test/item", "Blog")],
            )
        ],
        filtered_headlines=[
            _item("Headline 1", "https://news.test/one", "News"),
            _item("Headline 2", "https://news.test/two", "News"),
        ],
        fan_sections=[
            DigestSection(heading="Fan", items=[_item("Fan Item", "https://fan.test/item", "Fan")])
        ],
        tracked_topics=[
            DigestSection(
                heading="Tracked Topic",
                items=[_item("Tracked Hit", "https://tracked.test/hit", "Source C")],
            )
        ],
        triage_pending_count=5,
    )
    digest_html = writer.render(content)
    index_html = writer.render_index(
        ["2026-01-02-morning.html", "2026-01-01-evening.html"], content=content
    )
    raw_html = writer.render_raw(
        "2026-01-02",
        "morning",
        [
            _raw_article("Accepted Article", "Source A", ArticleState.ACCEPTED, 0.9),
            _raw_article("Pending Article", "Source A", ArticleState.PENDING, None),
            _raw_article("Rejected Article", "Source B", ArticleState.REJECTED, 0.2),
        ],
        "en",
    )
    return index_html, digest_html, raw_html
