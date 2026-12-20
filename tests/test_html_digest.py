"""Tests for HTML digest rendering."""

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import pytest
from css_rules import parse_style_block, receipt_fixtures, text_langs

from cyris.adapters.output import html_digest
from cyris.adapters.output.hosted_pages import INTEREST_PAGE, READER_SITE_LINKS, SETTINGS_PAGE
from cyris.adapters.output.html_digest import PROJECT_URL, HtmlDigestWriter
from cyris.domain.models import (
    NO_LLM_MODEL,
    ArticleState,
    DigestContent,
    DigestItem,
    DigestSection,
    Lane,
    SourceConfig,
    StoredArticle,
    UsageStats,
)
from cyris.domain.selection import digest_urls
from cyris.entrypoints.tour_pages import demo_issue
from cyris.i18n import translator

pytestmark = pytest.mark.unit

CREDIT = f'// <a href="{PROJECT_URL}">cyris</a>'


def test_render_with_featured_article(sample_digest_content):
    """C1 Test 1: Featured article renders with DOCTYPE, title, date, styles."""
    # Modify sample to have a featured section with score
    sample_digest_content.featured_articles = [
        DigestSection(
            heading="Featured",
            items=[
                DigestItem(
                    title="GPT-5 Released",
                    summary="OpenAI announced GPT-5 today.",
                    sources=["TechCrunch"],
                    urls=["https://tc.com/gpt5"],
                    score=9.2,
                )
            ],
        )
    ]

    writer = HtmlDigestWriter(Path("/tmp/html-test"))
    html = writer.render(sample_digest_content)

    assert "<!DOCTYPE html>" in html
    assert "GPT-5 Released" in html
    assert "2026-03-16" in html
    assert "<style>" in html


# What the tour's build adds to its demo page, and only to it (ADR-0093): any of it in an issue a
# run wrote would put the tour on a reader's real issue.
TOUR_MARKS = ("/static/tour", "tour_stub", "tour_digest", "tour.css", "i18n-catalog", "tour-")
# The tour pointer's two glows are in the token set every page declares (ui-language.md §2), as
# every token is; a declaration lights nothing, so they are no part of the tour on an issue.
TOUR_GLOW_TOKENS = re.compile(r"--glow-tour-(?:explained|control):[^;]*;")


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("tag", ["en", "zh-Hant"])
def test_an_issue_never_names_the_tour(tmp_path, sample_digest_content, tag, hosted):
    """The tour is added by the build to the demo issue alone: `render` never draws it, for an
    issue of the demo's own content either."""
    links = READER_SITE_LINKS if hosted else html_digest.SITE_LINKS
    writer = HtmlDigestWriter(tmp_path, language=tag, links=links, hosted=hosted)

    for content in (sample_digest_content, demo_issue(tag)):
        html = writer.render(content)
        assert len(TOUR_GLOW_TOKENS.findall(html)) == 2
        html = TOUR_GLOW_TOKENS.sub("", html)
        assert [mark for mark in TOUR_MARKS if mark in html] == []


def test_render_escapes_feed_controlled_fields(sample_digest_content):
    """Feed-supplied titles and URLs must not be able to add attributes or tags.

    The templates are named *.html.j2, so select_autoescape's extension match left
    them unescaped until `default=True` was added.
    """
    from html.parser import HTMLParser

    sample_digest_content.featured_articles = [
        DigestSection(
            heading="Featured",
            items=[
                DigestItem(
                    title="<img src=x onerror=alert(1)>",
                    summary="S",
                    sources=["Src"],
                    # Both quote styles: href is double-quoted, data-urls single-quoted.
                    urls=["https://evil.test/?q=1\" onclick=\"alert(2)&x=' onmouseover='alert(3)"],
                )
            ],
        )
    ]

    html = HtmlDigestWriter(Path("/tmp/html-escape-test")).render(sample_digest_content)

    injected: list[str] = []

    class Collector(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "img":
                injected.append("img")
            injected.extend(k for k, _ in attrs if k.startswith("on"))

    Collector().feed(html)
    assert injected == []


def test_render_empty_sections(tmp_path):
    """C1 Test 2: Empty digest renders valid HTML without sections."""
    content = DigestContent(
        date="2026-03-16",
        period="morning",
        sources_processed=0,
        articles_received=0,
        articles_included=0,
        usage=UsageStats(input_tokens=0, output_tokens=0, api_calls=0, model="claude-sonnet-4-6"),
    )

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(content)

    assert "<!DOCTYPE html>" in html
    assert "<style>" in html
    # Should not contain section headings or content when empty
    for label in SECTION_LABELS:
        assert label not in html


SECTION_LABELS = (
    "Tracking",
    "Features",
    "Topics",
    "Briefs",
)

EMPTY_SENTENCE = "the run kept no article"
DEGRADED_NOTICE = (
    '<p class="notice err issue-note">Some or all of this issue is unscored or plain excerpts'
)


def _body(html: str) -> str:
    return html[html.index("<main>") : html.index("</main>")]


def _issue(articles_included: int = 0) -> DigestContent:
    return DigestContent(
        date="2026-03-16",
        period="morning",
        sources_processed=2,
        articles_received=7,
        articles_included=articles_included,
        usage=UsageStats(model=NO_LLM_MODEL),
    )


def test_an_empty_issue_says_why_and_links_all_articles(tmp_path):
    body = _body(HtmlDigestWriter(tmp_path).render(_issue(), raw_page=True))

    assert EMPTY_SENTENCE in body
    assert '<a href="2026-03-16-morning-raw.html">All articles</a>' in body


def test_an_empty_issue_without_a_raw_page_links_nothing(tmp_path):
    body = _body(HtmlDigestWriter(tmp_path).render(_issue(), raw_page=False))

    assert EMPTY_SENTENCE in body
    assert "<a " not in body


def test_an_issue_with_articles_has_no_empty_sentence(tmp_path):
    body = _body(HtmlDigestWriter(tmp_path).render(_issue(articles_included=3), raw_page=True))

    assert "kept none" not in body


@pytest.mark.parametrize("degraded", [True, False])
def test_only_a_degraded_issue_opens_with_the_warn_notice(tmp_path, degraded):
    html = HtmlDigestWriter(tmp_path).render(_issue(articles_included=3), degraded=degraded)

    assert (DEGRADED_NOTICE in _body(html)) is degraded


class _MainText(HTMLParser):
    """Every stripped text node inside <main>, and the heading levels there in order."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self.levels: list[int] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "main":
            self._inside = True
        elif self._inside and re.fullmatch(r"h[1-6]", tag):
            self.levels.append(int(tag[1]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "main":
            self._inside = False

    def handle_data(self, data: str) -> None:
        if self._inside and data.strip():
            self.texts.append(data.strip())


def _main_text(html: str) -> _MainText:
    parser = _MainText()
    parser.feed(html)
    return parser


@pytest.mark.parametrize("label", SECTION_LABELS)
def test_each_section_names_itself_once(label):
    assert _main_text(receipt_fixtures()[1]).texts.count(label) == 1


def test_each_body_section_is_headed_by_its_tag_alone():
    digest = receipt_fixtures()[1]
    assert digest.count('<h2 class="section-tag"><span class="label">') == len(SECTION_LABELS)
    assert 'class="id"' not in digest
    assert "section-heading" not in digest


def test_the_heading_outline_skips_no_level():
    levels = _main_text(receipt_fixtures()[1]).levels
    assert levels
    previous = 1  # the masthead's issue title
    for level in levels:
        assert level <= previous + 1, levels
        previous = level
    assert max(levels) <= 4


def test_clusters_are_headed_at_h3_and_radar_items_are_rows():
    digest = receipt_fixtures()[1]
    assert re.search(r'<div class="news-cluster" id="topic-1" lang="[^"]*">\s*<h3', digest)
    assert '<div class="headline-item" id="headline-1">' in digest
    assert "<h5" not in digest


def test_every_body_title_carries_the_title_class_and_block_titles_the_large_one():
    digest = receipt_fixtures()[1]
    main = digest[digest.index("<main>") : digest.index("</main>")]
    dialogs = re.findall(r"<dialog\b.*?</dialog>", main, flags=re.DOTALL)
    h3s = re.findall(r"<h3\b[^>]*>", re.sub(r"<dialog\b.*?</dialog>", "", main, flags=re.DOTALL))
    h4s = re.findall(r"<h4\b[^>]*>", main)
    # In page order: the tracked topic, the five pebble cards (two features, the thematic
    # one, the radar item and the followed one) and the sand block. Water rows carry none.
    assert h3s == [
        '<h3 class="item-title lg">',
        *['<h3 class="item-title lg" lang="">'] * 5,
        '<h3 class="item-title lg">',
    ]
    # The sand block's dialog titles each of its two members at the title role's 18px.
    (dialog,) = dialogs
    assert re.findall(r"<h3\b[^>]*>", dialog) == ['<h3 class="item-title">'] * 2
    # The tracked hit.
    assert h4s == ['<h4 class="item-title">']


def test_render_optional_score(tmp_path):
    """C1 Test 3: DigestItem with score=None renders without error."""
    content = DigestContent(
        date="2026-03-16",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(
            input_tokens=100, output_tokens=50, api_calls=1, model="claude-sonnet-4-6"
        ),
        featured_articles=[
            DigestSection(
                heading="Featured",
                items=[
                    DigestItem(
                        title="No Score Article",
                        summary="This article has no score.",
                        sources=["Test"],
                        urls=["https://test.com"],
                        score=None,  # Explicitly None
                    )
                ],
            )
        ],
    )

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(content)

    assert "<!DOCTYPE html>" in html
    assert "No Score Article" in html
    # Should not display score when None
    assert 'class="pill score"' not in html


def test_write_creates_file(tmp_path, sample_digest_content):
    """C2 Test 1: write(dry_run=False) creates file and index."""
    writer = HtmlDigestWriter(tmp_path)
    path = writer.write(sample_digest_content, dry_run=False)

    expected_path = tmp_path / "2026-03-16-morning.html"
    assert path == expected_path
    assert path.exists()

    content = path.read_text()
    assert content.startswith("<!DOCTYPE html>")

    # Index should also exist
    index_path = tmp_path / "index.html"
    assert index_path.exists()


def test_write_puts_the_favicon_beside_the_pages(tmp_path, sample_digest_content):
    HtmlDigestWriter(tmp_path).write(sample_digest_content)

    assert (tmp_path / "favicon.svg").read_bytes() == html_digest.FAVICON.read_bytes()


def test_write_dry_run(tmp_path, sample_digest_content, capsys):
    """C2 Test 2: write(dry_run=True) prints but does not create file."""
    writer = HtmlDigestWriter(tmp_path)
    path = writer.write(sample_digest_content, dry_run=True)

    expected_path = tmp_path / "2026-03-16-morning.html"
    assert path == expected_path
    assert not path.exists()  # File should NOT exist

    # Check stdout was used
    captured = capsys.readouterr()
    assert "<!DOCTYPE html>" in captured.out


@pytest.mark.parametrize("page", ["digest", "raw"])
def test_a_page_is_written_into_a_directory_not_made_yet(tmp_path, sample_digest_content, page):
    writer = HtmlDigestWriter(tmp_path / "agent-vault" / "html")
    write = {
        "digest": lambda: writer.write(sample_digest_content),
        "raw": lambda: writer.write_raw("2026-04-15", "evening", [], "en"),
    }[page]

    try:
        path = write()
    except OSError as e:  # a fresh install's first run writes the page; it is not refused
        path = e

    assert isinstance(path, Path) and path.is_file(), path


def test_render_index_with_digests(tmp_path):
    """C3 Test 1: Index with multiple digest files shows links in desc order."""
    # Create digest files
    (tmp_path / "2026-04-15-morning.html").write_text("<html>test</html>")
    (tmp_path / "2026-04-14-evening.html").write_text("<html>test</html>")
    (tmp_path / "2026-04-14-morning.html").write_text("<html>test</html>")

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render_index([f.name for f in tmp_path.iterdir() if f.is_file()])

    assert "<!DOCTYPE html>" in html
    # One Digest entry per issue
    assert html.count(">Digest</a>") == 3
    # First link should be most recent (2026-04-15-morning.html)
    assert html.index("2026-04-15-morning.html") < html.index("2026-04-14-evening.html")


def test_render_index_empty(tmp_path):
    """C3 Test 2: Empty directory renders valid HTML with no links."""
    writer = HtmlDigestWriter(tmp_path)
    html = writer.render_index([f.name for f in tmp_path.iterdir() if f.is_file()])

    assert "<!DOCTYPE html>" in html
    assert ">Digest</a>" not in html
    assert not re.search(r'href="\d{4}-', html)
    assert "No digests yet" in html
    assert '<code class="data">cyris run</code>' in html
    assert "cyris digest" not in html


def test_render_index_ignores_non_digests(tmp_path):
    """C3 Test 3: Index ignores non-digest files."""
    (tmp_path / "2026-04-15-morning.html").write_text("<html>test</html>")
    (tmp_path / "index.html").write_text("<html>index</html>")
    (tmp_path / "random.txt").write_text("random")
    (tmp_path / "not-a-digest.html").write_text("<html>other</html>")

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render_index([f.name for f in tmp_path.iterdir() if f.is_file()])

    assert "<!DOCTYPE html>" in html
    # Should only have one entry (2026-04-15-morning.html)
    assert html.count(">Digest</a>") == 1
    assert "2026-04-15-morning.html" in html


def _issue_order(html: str, names: list[str]) -> list[str]:
    """The given digest pages in the order the archive first links them."""
    return sorted(names, key=lambda name: html.index(f'href="{name}"'))


def test_a_days_later_issue_is_listed_above_its_earlier_one(tmp_path):
    names = ["2026-04-15-morning.html", "2026-04-15-evening.html", "2026-04-14-evening.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names)

    assert _issue_order(html, names) == [
        "2026-04-15-evening.html",
        "2026-04-15-morning.html",
        "2026-04-14-evening.html",
    ]


def test_the_same_day_order_is_read_from_the_period_order(tmp_path):
    names = ["2026-04-15-morning.html", "2026-04-15-evening.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names, period_order=("evening", "morning"))

    assert _issue_order(html, names) == ["2026-04-15-morning.html", "2026-04-15-evening.html"]


def test_any_number_of_issues_a_day_follows_the_period_order(tmp_path):
    names = ["2026-04-15-dawn.html", "2026-04-15-noon.html", "2026-04-15-dusk.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names, period_order=("dawn", "noon", "dusk"))

    assert _issue_order(html, names) == [
        "2026-04-15-dusk.html",
        "2026-04-15-noon.html",
        "2026-04-15-dawn.html",
    ]


def test_a_label_outside_the_period_order_follows_the_known_ones_of_its_day(tmp_path):
    names = [
        "2026-04-15-alpha.html",
        "2026-04-15-morning.html",
        "2026-04-15-zeta.html",
        "2026-04-15-evening.html",
    ]

    html = HtmlDigestWriter(tmp_path).render_index(names)

    assert _issue_order(html, names) == [
        "2026-04-15-evening.html",
        "2026-04-15-morning.html",
        "2026-04-15-zeta.html",
        "2026-04-15-alpha.html",
    ]


def _tight(html: str) -> str:
    """The markup with the whitespace between tags removed."""
    return re.sub(r">\s+<", "><", html)


def test_a_months_issues_share_one_panel_headed_by_the_month_and_its_count(tmp_path):
    names = [
        "2026-09-02-morning.html",
        "2026-08-31-evening.html",
        "2026-08-31-morning.html",
        "2026-08-30-morning.html",
    ]

    html = _tight(HtmlDigestWriter(tmp_path).render_index(names))

    assert '<span class="data">2026-08</span><span class="label">3 issues</span>' in html


def test_the_newer_month_panel_comes_first(tmp_path):
    names = [
        "2026-08-02-morning.html",
        "2026-08-01-morning.html",
        "2026-07-31-evening.html",
        "2026-07-30-evening.html",
    ]

    html = _tight(HtmlDigestWriter(tmp_path).render_index(names))

    assert html.index('<span class="data">2026-08</span>') < html.index(
        '<span class="data">2026-07</span>'
    )
    assert '<span class="data">2026-07</span><span class="label">2 issues</span>' in html


def test_an_archive_row_holds_its_day_its_hour_and_the_issues_two_views(tmp_path):
    names = ["2026-08-31-morning.html", "2026-08-31-morning-raw.html", "2026-09-02-morning.html"]
    started = datetime(2026, 8, 31, 8, 5, tzinfo=timezone(timedelta(hours=8)))

    html = _tight(
        HtmlDigestWriter(tmp_path).render_index(names, starts={("2026-08-31", "morning"): started})
    )

    assert (
        '<div class="list-row archive-row"><span class="date">8/31</span>'
        '<span class="label">0800</span><span class="actions">'
        '<a class="btn secondary sm digest-link" href="2026-08-31-morning.html">Digest</a>'
        '<a class="btn secondary sm" href="2026-08-31-morning-raw.html">All articles</a>'
        "</span></div>"
    ) in html
    assert "digest-list" not in html
    assert "digest-item" not in html


def test_an_empty_archive_has_no_panel(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index([])

    assert "No digests yet" in html
    assert '<code class="data">cyris run</code>' in html
    assert 'class="panel"' not in html
    assert f"{CREDIT} &middot; 0 issues<" in html


def _content(date: str, period: str, **fields) -> DigestContent:
    return DigestContent(
        date=date,
        period=period,
        sources_processed=1,
        articles_received=1,
        articles_included=fields.pop("articles_included", 1),
        usage=UsageStats(),
        **fields,
    )


def _card(html: str) -> str:
    """The headline card's markup, whitespace between tags removed."""
    match = re.search(r'<article class="front-card">.*?</article>', _tight(html), re.DOTALL)
    assert match, "no headline card"
    return match.group(0)


def _card_line(date: str, period: str) -> str:
    """The card's link to its issue's digest page: the stored date and period, not the name."""
    return f'<a class="btn secondary sm digest-link" href="{date}-{period}.html">'


SAME_DAY = ["2026-04-15-morning.html", "2026-04-15-evening.html", "2026-04-15-evening-raw.html"]


def test_the_newest_issue_is_the_headline_card_not_a_row(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(SAME_DAY)

    card = _card(html)
    assert _card_line("2026-04-15", "evening") in card
    assert 'href="2026-04-15-evening-raw.html">All articles</a>' in card
    assert html.count('href="2026-04-15-evening.html"') == 1
    tight = _tight(html)
    assert '<span class="data">2026-04</span><span class="label">1 issue</span>' in tight
    panel = tight[tight.index('<section class="panel">') :]
    assert 'href="2026-04-15-morning.html"' in panel
    assert 'href="2026-04-15-evening.html"' not in panel


def test_this_runs_issue_is_the_headline_card_when_the_renderer_is_told(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(
        SAME_DAY, content=_content("2026-04-15", "morning")
    )

    assert _card_line("2026-04-15", "morning") in _card(html)
    panel = _tight(html)[_tight(html).index('<section class="panel">') :]
    assert 'href="2026-04-15-evening.html"' in panel
    assert 'href="2026-04-15-morning.html"' not in panel


def test_a_run_whose_issue_is_not_listed_leaves_the_newest_on_the_card(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(
        SAME_DAY, content=_content("2026-04-16", "evening")
    )

    assert _card_line("2026-04-15", "evening") in _card(html)


def test_an_older_issue_rendered_again_is_the_card_not_the_newest(tmp_path):
    names = ["2026-04-20-evening.html", "2026-04-10-evening.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names, content=_content("2026-04-10", "evening"))

    assert _card_line("2026-04-10", "evening") in _card(html)


def test_a_single_issue_is_the_card_with_no_panel_below_it(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(["2026-04-15-evening.html"])

    assert _card_line("2026-04-15", "evening") in _card(html)
    assert 'class="panel"' not in html
    assert f"{CREDIT} &middot; 1 issue<" in html


def test_an_empty_archive_has_no_headline_card(tmp_path):
    assert 'class="front-card"' not in HtmlDigestWriter(tmp_path).render_index([])


def test_the_footer_counts_the_card_issue_too(tmp_path):
    names = ["2026-04-15-evening.html", "2026-04-15-morning.html", "2026-04-14-evening.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names)

    assert f"{CREDIT} &middot; 3 issues<" in html


def test_no_archive_link_opens_inside_another(tmp_path):
    names = [*SAME_DAY, "2026-04-14-evening.html", "2026-04-14-evening-raw.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names, content=_content("2026-04-15", "evening"))

    depth = 0
    for tag in re.findall(r"<a\b|</a>", html):
        depth += 1 if tag == "<a" else -1
        assert depth in (0, 1)
    assert depth == 0


def _items(*titles: str, urls: int = 1) -> list[DigestItem]:
    return [
        DigestItem(
            title=title,
            summary="S",
            sources=["Src"],
            urls=[f"https://example.test/{title}/{n}" for n in range(urls)],
        )
        for title in titles
    ]


def _card_for(tmp_path, content: DigestContent | None) -> str:
    """The headline card of an archive holding one 2026-04-15 evening issue."""
    names = ["2026-04-15-evening.html", "2026-04-14-evening.html"]
    return _card(HtmlDigestWriter(tmp_path).render_index(names, content=content))


def test_the_card_carries_the_story_the_digest_leads_with(tmp_path):
    content = _content(
        "2026-04-15",
        "evening",
        featured_articles=[
            DigestSection(heading="F", items=_items("Cloudflare Containers GA", "Second"))
        ],
        thematic_summaries=[DigestSection(heading="T", items=_items("Thematic"))],
    )

    assert '<h2 lang="">Cloudflare Containers GA</h2>' in _card_for(tmp_path, content)
    assert "Cloudflare Containers GA" in _body(HtmlDigestWriter(tmp_path).render(content))


def test_without_features_the_card_leads_with_the_first_thematic_story(tmp_path):
    content = _content(
        "2026-04-15",
        "evening",
        thematic_summaries=[DigestSection(heading="T", items=_items("Thematic lead"))],
    )

    assert '<h2 lang="">Thematic lead</h2>' in _card_for(tmp_path, content)


def test_a_run_with_no_lead_story_shows_no_card_title(tmp_path):
    assert "<h2" not in _card_for(tmp_path, _content("2026-04-15", "evening"))


def test_a_lead_story_with_an_empty_title_shows_no_card_title(tmp_path):
    content = _content(
        "2026-04-15",
        "evening",
        featured_articles=[DigestSection(heading="F", items=_items(""))],
    )

    assert "<h2" not in _card_for(tmp_path, content)


def _group(summary: str | None = "Shared summary") -> DigestSection:
    """A two-article summarize group; summary=None is the degraded shape, one excerpt each."""
    members = (("Alpha", "A", "https://a.test/1", 7.0), ("Beta", "B", "https://b.test/2", 8.0))
    return DigestSection(
        heading="Group heading",
        summary=summary,
        items=[
            DigestItem(
                title=title,
                summary=summary or f"{title} excerpt",
                sources=[source],
                urls=[url],
                score=score,
            )
            for title, source, url, score in members
        ],
    )


def _main_of(tmp_path, *featured: DigestSection) -> str:
    html = HtmlDigestWriter(tmp_path).render(
        _content("2026-04-15", "evening", featured_articles=list(featured))
    )
    return html[html.index("<main>") : html.index("</main>")]


def _feature_main(tmp_path, section: DigestSection) -> str:
    """<main> of a digest whose lead is a single article, so `section` lands in Features."""
    return _main_of(tmp_path, DigestSection(heading="L", items=_items("Lead")), section)


def test_each_article_in_a_group_keeps_its_own_link_and_vote(tmp_path):
    main = _main_of(tmp_path, _group())
    for title, url in (("Alpha", "https://a.test/1"), ("Beta", "https://b.test/2")):
        assert re.search(
            rf'<h3 class="item-title lg" lang=""><a href="{url}"[^>]*>{title}</a></h3>', main
        )
        assert f"data-urls='[\"{url}\"]'" in main
    assert 'data-urls=\'["https://a.test/1", "https://b.test/2"]\'' not in main


def test_a_degraded_section_keeps_one_card_per_excerpt(tmp_path):
    main = _feature_main(tmp_path, _group(summary=None))
    assert "Alpha excerpt" in main and "Beta excerpt" in main
    assert "Group heading" not in main


def test_a_one_article_group_renders_as_its_article(tmp_path):
    section = DigestSection(heading="Group heading", summary="S", items=_items("Only"))
    main = _feature_main(tmp_path, section)
    assert '<a href="https://example.test/Only/0" target="_blank" rel="noopener">Only</a>' in main
    assert "Group heading" not in main


def test_a_group_lead_gives_the_card_its_heading(tmp_path):
    content = _content("2026-04-15", "evening", featured_articles=[_group()])
    assert '<h2 lang="">Group heading</h2>' in _card_for(tmp_path, content)


def test_a_group_leads_card_carries_the_issues_language_with_features_after_it(tmp_path):
    content = _content(
        "2026-04-15",
        "evening",
        output_language="zh-Hant",
        featured_articles=[_group(), DigestSection(heading="Gamma", items=_items("Gamma"))],
    )

    assert '<h2 lang="zh-Hant">Group heading</h2>' in _card_for(tmp_path, content)


def test_the_card_title_is_escaped(tmp_path):
    content = _content(
        "2026-04-15",
        "evening",
        featured_articles=[DigestSection(heading="F", items=_items("<b>x</b>"))],
    )

    assert '<h2 lang="">&lt;b&gt;x&lt;/b&gt;</h2>' in _card_for(tmp_path, content)


def test_without_content_the_card_has_no_title(tmp_path):
    assert "<h2" not in _card_for(tmp_path, None)


@pytest.mark.parametrize(
    ("included", "shown"), [(22, "22 articles"), (1, "1 article"), (0, "0 articles")]
)
def test_the_card_counts_the_articles_the_digest_included(tmp_path, included, shown):
    content = _content("2026-04-15", "evening", articles_included=included)

    assert f'<span class="data">{shown}</span>' in _card_for(tmp_path, content)


def test_without_content_the_card_has_no_count(tmp_path):
    assert 'class="data"' not in _card_for(tmp_path, None)


def _clusters(*clusters: tuple[str, list[int]]) -> DigestContent:
    """An issue whose news clusters hold items with the given URL counts."""
    return _content(
        "2026-04-15",
        "evening",
        news_clusters=[
            DigestSection(
                heading=heading,
                items=[
                    item
                    for n, urls in enumerate(sizes)
                    for item in _items(f"{heading}{n}", urls=urls)
                ],
            )
            for heading, sizes in clusters
        ],
    )


@pytest.mark.parametrize(
    ("clusters", "line"),
    [
        ((("Small", [2]), ("Big", [5]), ("Mid", [3])), "Big · Mid"),
        ((("Split", [1, 1]), ("Wide", [5])), "Wide · Split"),
        ((("First", [2]), ("Second", [2]), ("Third", [2])), "First · Second"),
        ((("Only", [3]),), "Only"),
    ],
    ids=["largest-two", "members-are-urls", "ties-keep-order", "one-cluster"],
)
def test_the_card_names_the_two_largest_stories(tmp_path, clusters, line):
    assert f'<p class="small" lang="">{line}</p>' in _card_for(tmp_path, _clusters(*clusters))


def test_a_run_without_news_clusters_shows_no_topic_line(tmp_path):
    assert 'class="small"' not in _card_for(tmp_path, _content("2026-04-15", "evening"))


def test_the_card_topics_are_escaped(tmp_path):
    card = _card_for(tmp_path, _clusters(("<script>alert(1)</script>", [1])))

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in card
    assert "<script>alert(1)" not in card


def _row_classes(html: str) -> list[tuple[str, str]]:
    """(date and period its digest link names, class attribute) of every archive row, in order."""
    return [
        (f"{date} {period}", cls)
        for cls, date, period in re.findall(
            r'<div class="(list-row archive-row[^"]*)">.*?'
            r'digest-link" href="(\d{4}-\d{2}-\d{2})-([^"]+)\.html"',
            _tight(html),
        )
    ]


@pytest.mark.parametrize(
    ("labels", "order"), [(("dusk", "noon", "dawn"), ("dawn", "noon", "dusk")), ("cba", "abc")]
)
def test_a_days_later_rows_are_marked_as_the_same_day(tmp_path, labels, order):
    late, mid, early = labels
    names = [
        "2026-04-16-evening.html",
        f"2026-04-15-{late}.html",
        f"2026-04-15-{mid}.html",
        f"2026-04-15-{early}.html",
        "2026-04-14-evening.html",
    ]

    html = HtmlDigestWriter(tmp_path).render_index(names, period_order=order)

    assert _row_classes(html) == [
        (f"2026-04-15 {late}", "list-row archive-row"),
        (f"2026-04-15 {mid}", "list-row archive-row same-day"),
        (f"2026-04-15 {early}", "list-row archive-row same-day"),
        ("2026-04-14 evening", "list-row archive-row"),
    ]


def test_a_row_below_the_card_of_its_own_day_is_not_marked(tmp_path):
    names = ["2026-04-15-morning.html", "2026-04-15-evening.html"]

    html = HtmlDigestWriter(tmp_path).render_index(names)

    assert _card_line("2026-04-15", "evening") in _card(html)
    assert _row_classes(html) == [("2026-04-15 morning", "list-row archive-row")]


def test_a_panels_first_row_is_never_marked(tmp_path):
    names = [
        "2026-05-01-evening.html",
        "2026-05-01-morning.html",
        "2026-04-30-evening.html",
        "2026-04-30-morning.html",
        "2026-03-31-evening.html",
    ]

    html = _tight(HtmlDigestWriter(tmp_path).render_index(names))

    firsts = re.findall(
        r'<section class="panel"><div class="panel-head">.*?</div><div class="([^"]*)"', html
    )
    assert firsts == ["list-row archive-row", "list-row archive-row", "list-row archive-row"]


def test_the_second_issue_of_each_day_in_a_month_is_marked_same_day(tmp_path):
    names = [
        "2026-04-16-evening.html",
        "2026-04-15-evening.html",
        "2026-04-15-morning.html",
        "2026-04-14-evening.html",
        "2026-04-14-morning.html",
    ]

    html = HtmlDigestWriter(tmp_path).render_index(names)

    assert _row_classes(html) == [
        ("2026-04-15 evening", "list-row archive-row"),
        ("2026-04-15 morning", "list-row archive-row same-day"),
        ("2026-04-14 evening", "list-row archive-row"),
        ("2026-04-14 morning", "list-row archive-row same-day"),
    ]


def _rows(html: str) -> list[str]:
    """Every archive row's markup, whitespace between tags removed."""
    return re.findall(r'<div class="list-row archive-row[^"]*">.*?</div>', _tight(html))


COUNTED = ["2026-09-02-morning.html", "2026-08-31-morning.html"]


@pytest.mark.parametrize(("n", "shown"), [(18, "18 articles"), (1, "1 article")])
def test_a_row_shows_its_recorded_article_count(tmp_path, n, shown):
    html = HtmlDigestWriter(tmp_path).render_index(COUNTED, counts={("2026-08-31", "morning"): n})

    (row,) = _rows(html)
    assert (
        f'<span class="label"></span><span class="small">{shown}</span><span class="actions">'
        in (row)
    )


def test_a_row_without_a_record_shows_no_count(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(COUNTED, counts={})

    assert [row for row in _rows(html) if 'class="small"' in row] == []


def test_a_count_for_an_unlisted_issue_adds_no_row(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(COUNTED, counts={("2020-01-01", "morning"): 3})

    assert html.count(">Digest</a>") == len(COUNTED)
    assert "2020-01-01" not in html


def test_the_card_takes_no_count_from_the_recorded_counts(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(COUNTED, counts={("2026-09-02", "morning"): 7})

    assert 'class="data"' not in _card(html)


def test_write_index(tmp_path):
    """C4 Test 1: write_index creates index.html with links."""
    # Create one digest
    (tmp_path / "2026-04-15-morning.html").write_text("<html>test</html>")

    writer = HtmlDigestWriter(tmp_path)
    index_path = writer.write_index(tmp_path)

    assert index_path == tmp_path / "index.html"
    assert index_path.exists()

    content = index_path.read_text()
    assert "<!DOCTYPE html>" in content
    assert "2026-04-15-morning.html" in content


def test_the_written_archive_names_its_issues_by_their_starts(tmp_path):
    names = ["2026-04-15-evening.html", "2026-04-14-evening.html"]
    for name in names:
        (tmp_path / name).write_text("<html></html>")
    starts = {
        ("2026-04-15", "evening"): datetime(2026, 4, 15, 18, 5, tzinfo=UTC),
        ("2026-04-14", "evening"): datetime(2026, 4, 14, 19, 40, tzinfo=UTC),
    }
    writer = HtmlDigestWriter(tmp_path, starts=lambda: starts)

    written = writer.write_index(tmp_path).read_text(encoding="utf-8")

    assert writer.render_index(names, starts=starts) != writer.render_index(names)
    assert written == writer.render_index(names, starts=starts)


def test_the_local_archive_leads_with_this_runs_issue(tmp_path):
    (tmp_path / "2026-04-15-evening.html").write_text("x")
    content = _content(
        "2026-04-16",
        "morning",
        articles_included=5,
        featured_articles=[DigestSection(heading="F", items=_items("Local lead"))],
    )

    HtmlDigestWriter(tmp_path).write(content)

    index = (tmp_path / "index.html").read_text()
    card = _card(index)
    assert _card_line("2026-04-16", "morning") in card
    assert '<h2 lang="">Local lead</h2>' in card
    assert '<span class="data">5 articles</span>' in card
    assert [row for row in _rows(index) if 'class="small"' in row] == []


def _card_of(card: html_digest.HeadlineCard) -> str:
    """The headline card the archive template draws from `card` alone."""
    issue = {
        "date": "2026-04-16",
        "period": "morning",
        "started_at": None,
        "filename": "x.html",
        "raw_filename": None,
    }
    template = HtmlDigestWriter("unused").env.get_template("index.html.j2")
    return _card(template.render(digests=[issue], latest=issue, card=card, months=[]))


def test_a_card_field_set_to_none_is_left_off():
    card = _card_of(html_digest.HeadlineCard())
    assert "<h2" not in card
    assert 'class="data"' not in card
    assert 'class="small"' not in card


def test_a_card_count_of_zero_still_shows():
    assert '<span class="data">0 articles</span>' in _card_of(html_digest.HeadlineCard(count=0))


def test_the_archive_checks_an_absent_field_one_way():
    source = (Path(html_digest.__file__).parent / "templates" / "index.html.j2").read_text()
    conditions = re.findall(r"{%\s*if\s+((?:card|digest)\b[^%]*?)\s*%}", source)
    assert len(conditions) == 4
    assert [c for c in conditions if not c.endswith(" is not none")] == []


@pytest.mark.parametrize(
    ("language", "n", "said"),
    [("en", 0, "0 issues"), ("en", 1, "1 issue"), ("en", 2, "2 issues"), ("zh-Hant", 1, "1 期")],
)
def test_the_archive_counts_issues_by_its_catalogs_plural(language, n, said):
    env = HtmlDigestWriter("unused", language=language).env
    assert env.from_string('{{ t("index.issues", count=n) }}').render(n=n) == said


def test_no_template_spells_its_own_plural():
    templates = (Path(html_digest.__file__).parent / "templates").glob("*.j2")
    spelled = re.compile(r"==\s*1\s+else\s+[\"']s[\"']")
    assert [t.name for t in templates if spelled.search(t.read_text())] == []


def test_a_digest_is_named_by_its_date_and_period():
    assert HtmlDigestWriter.digest_filename("2026-04-16", "evening") == "2026-04-16-evening.html"


def test_the_digest_and_its_archive_card_follow_one_file_name(tmp_path, monkeypatch):
    monkeypatch.setattr(
        HtmlDigestWriter, "digest_filename", staticmethod(lambda d, p: f"{d}-{p}-v2.html")
    )
    # A newer issue on disk, so only the card's lookup can put this run on it.
    (tmp_path / "2026-04-17-morning.html").write_text("x")
    content = _content(
        "2026-04-16",
        "morning",
        featured_articles=[DigestSection(heading="F", items=_items("Renamed lead"))],
    )

    path = HtmlDigestWriter(tmp_path).write(content)

    assert path == tmp_path / "2026-04-16-morning-v2.html"
    assert '<h2 lang="">Renamed lead</h2>' in _card((tmp_path / "index.html").read_text())


def test_an_index_written_without_a_run_shows_only_the_newest_issue_on_its_card(tmp_path):
    (tmp_path / "2026-04-15-evening.html").write_text("x")

    card = _card(HtmlDigestWriter(tmp_path).write_index(tmp_path).read_text())

    assert _card_line("2026-04-15", "evening") in card
    assert "<h2" not in card
    assert 'class="data"' not in card


def test_config_html_output_enabled():
    """C5 Test 1: Config with html_output enabled parses correctly."""
    import tempfile
    import tomllib

    toml_content = """
    [html_output]
    enabled = true
    output_dir = "/tmp/digests"
    """

    with tempfile.NamedTemporaryFile(mode="w", suffix=".toml", delete=False) as f:
        f.write(toml_content)
        f.flush()

        with open(f.name, "rb") as rf:
            raw = tomllib.load(rf)

        from fakes import make_config

        config = make_config(html_output=raw["html_output"]).app

        assert config.html_output.enabled is True
        assert config.html_output.output_dir == "/tmp/digests"

        # Cleanup
        Path(f.name).unlink()


def test_config_html_output_defaults():
    """C5 Test 2: Config without html_output uses defaults."""
    from fakes import make_config

    config = make_config().app

    assert config.html_output.enabled is False
    assert config.html_output.output_dir == "agent-vault/html"


def test_all_sections_render(tmp_path):
    """Integration test: All section types render correctly."""
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=5,
        articles_received=20,
        articles_included=10,
        usage=UsageStats(
            input_tokens=1000, output_tokens=500, api_calls=3, model="claude-sonnet-4-6"
        ),
        featured_articles=[
            DigestSection(
                heading="Top Stories",
                items=[
                    DigestItem(
                        title="Featured Story",
                        summary="Lead story summary.",
                        sources=["Source A"],
                        urls=["https://a.com"],
                        score=9.5,
                    ),
                    DigestItem(
                        title="Second Feature",
                        summary="Secondary feature.",
                        sources=["Source B"],
                        urls=["https://b.com"],
                        score=8.7,
                    ),
                ],
            )
        ],
        news_clusters=[
            DigestSection(
                heading="Tech Industry",
                items=[
                    DigestItem(
                        title="Cluster 1",
                        summary="News cluster summary.",
                        sources=["News A", "News B"],
                        urls=["https://na.com", "https://nb.com"],
                    )
                ],
            )
        ],
        thematic_summaries=[
            DigestSection(
                heading="AI Research",
                description="Latest developments in AI",
                items=[
                    DigestItem(
                        title="Research Paper",
                        summary="Paper summary.",
                        sources=["ArXiv"],
                        urls=["https://arxiv.org/1234"],
                    )
                ],
            )
        ],
        attention_sections=[
            DigestSection(
                heading="Worth Watching",
                items=[
                    DigestItem(
                        title="Attention Item",
                        summary="Brief snippet.",
                        sources=["Blog"],
                        urls=["https://blog.com"],
                    )
                ],
            )
        ],
        filtered_headlines=[
            DigestItem(
                title="Headline 1",
                summary="Brief summary",
                sources=["News"],
                urls=["https://news.com/1"],
            ),
            DigestItem(
                title="Headline 2",
                summary="Another summary",
                sources=["News"],
                urls=["https://news.com/2"],
            ),
        ],
        triage_pending_count=5,
    )

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(content)

    # Check all sections present
    assert "Featured Story" in html
    assert "Second Feature" in html
    assert "Tech Industry" in html
    # Thematic summaries render as cards, not as a section of their own
    assert "Research Paper" in html
    assert "Thematic Summaries" not in html
    assert "Attention Item" in html
    assert "Headline 1" in html
    assert "5 awaiting triage" in html


def _wire_rows(html: str) -> list[str]:
    """Each Wire row's markup, up to the next row or the section's end."""
    wire = html.split('class="headlines-compact"', 1)[1].split("</section>", 1)[0]
    return re.split(r'<div class="headline-item" id="headline-\d+">', wire)[1:]


def test_a_wire_row_shows_its_summary_below_its_title_and_before_its_votes(tmp_path):
    content = DigestContent(
        date="2026-04-15",
        period="morning",
        sources_processed=1,
        articles_received=2,
        articles_included=2,
        filtered_headlines=[
            DigestItem(
                title="Wire with",
                summary="The one sentence the filter wrote.",
                sources=["W"],
                urls=["https://w.test/1"],
            ),
            DigestItem(title="Wire without", summary="", sources=["W"], urls=["https://w.test/2"]),
        ],
    )

    with_summary, without = _wire_rows(HtmlDigestWriter(tmp_path).render(content))

    title = '<a href="https://w.test/1" target="_blank" rel="noopener">Wire with</a>'
    assert f'{title}<p class="summary">The one sentence the filter wrote.</p>' in with_summary
    assert with_summary.index('class="summary"') < with_summary.index('class="vote-group"')
    assert ">Wire without</a>" in without
    assert 'class="summary"' not in without


def _cluster_digest(n_sources: int) -> DigestContent:
    return DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        news_clusters=[
            DigestSection(
                heading="Tech",
                items=[
                    DigestItem(
                        title="Cluster",
                        summary="s",
                        sources=[f"S{i}" for i in range(n_sources)],
                        urls=[f"https://n{i}.com" for i in range(n_sources)],
                    )
                ],
            )
        ],
    )


def test_vote_buttons_use_arrows_not_emoji(tmp_path):
    """Bare emoji ignore `color`, so .done could never tint them to the accent."""
    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(_cluster_digest(2))

    button = (
        '<button class="btn sm secondary promote-btn" data-vote="{0}" title="{1}"'
        ' aria-label="{1}" aria-pressed="false">{2}</button>'
    )
    assert button.format("up", "More like this", "↑") in html
    assert button.format("down", "Less like this", "↓") in html
    assert "👍" not in html
    assert "👎" not in html


def test_news_cluster_vote_group_carries_story_id(tmp_path):
    """T1: a cluster with a story_id renders it as data-story-id on its vote-group span."""
    content = _cluster_digest(2)
    content.news_clusters[0].story_id = "2026-08-28-morning-0"

    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(content)

    assert 'class="vote-group" data-story-id="2026-08-28-morning-0" data-urls=' in html


def test_news_cluster_without_story_id_renders_unchanged(tmp_path):
    """T2: story_id=None emits no data-story-id; the page is otherwise identical."""
    writer = HtmlDigestWriter(tmp_path)
    html = writer.render(_cluster_digest(2))

    assert "data-story-id" not in html
    # The vote-group span keeps its pre-story shape.
    assert '<span class="vote-group" data-urls=' in html


def test_fan_item_links_to_newsletter_references_but_votes_on_store_url(tmp_path):
    """Newsletter references are reader links; the store URL remains the vote key."""
    item = DigestItem(
        title="Newsletter item",
        summary="s",
        sources=["Newsletter"],
        urls=["newsletter:abc"],
        ref_urls=["https://r1.com/a", "https://r2.com/b"],
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        fan_sections=[DigestSection(heading="Fan", items=[item])],
    )

    html = HtmlDigestWriter(tmp_path).render(content)

    assert '<a href="https://r1.com/a" target="_blank" rel="noopener">Newsletter item</a>' in html
    assert "r2.com" not in html
    assert "data-urls='[\"newsletter:abc\"]'" in html
    assert "data-urls='[&#34;https://r1.com/a&#34;" not in html


def test_mixed_cluster_references_render_while_votes_use_store_urls(tmp_path):
    item = DigestItem(
        title="Mixed cluster",
        summary="s",
        sources=["Source A", "Newsletter"],
        urls=["https://store.example/a", "newsletter:202"],
        ref_urls=[
            "https://store.example/a",
            "https://ref.example/one",
            "https://ref.example/two",
        ],
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=2,
        articles_received=2,
        articles_included=2,
        usage=UsageStats(),
        news_clusters=[DigestSection(heading="Mixed", items=[item])],
    )

    html = HtmlDigestWriter(tmp_path).render(content)

    for url in item.ref_urls:
        assert f'<a href="{url}" target="_blank" rel="noopener">' in html
    assert 'data-urls=\'["https://store.example/a", "newsletter:202"]\'' in html


def test_single_newsletter_article_does_not_render_body_links_as_sources(tmp_path):
    """A newsletter's body links do not turn its one article into many sources."""
    item = DigestItem(
        title="Newsletter item",
        summary="s",
        sources=["Newsletter"],
        urls=["newsletter:abc"],
        ref_urls=["https://article.example/story", "https://footer.example/privacy"],
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        featured_articles=[DigestSection(heading="Features", items=[item, item])],
    )

    html = HtmlDigestWriter(tmp_path).render(content)

    assert "2 sources" not in html
    assert "footer.example" not in html
    assert html.count('<span class="source-tag">Newsletter</span>') == 2
    assert html.count("data-urls='[\"newsletter:abc\"]'") == 2


def test_fan_item_without_references_keeps_its_store_url(tmp_path):
    """Non-newsletter fan items retain their existing reader link."""
    item = DigestItem(
        title="Mailchimp item",
        summary="s",
        sources=["Newsletter"],
        urls=["https://mailchi.mp/x"],
        ref_urls=[],
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        fan_sections=[DigestSection(heading="Fan", items=[item])],
    )

    html = HtmlDigestWriter(tmp_path).render(content)

    assert (
        '<a href="https://mailchi.mp/x" target="_blank" rel="noopener">Mailchimp item</a>' in html
    )


def test_fan_item_with_one_reference_keeps_existing_source_markup(tmp_path):
    """A single original link changes the destination, not the source label."""
    item = DigestItem(
        title="Newsletter item",
        summary="s",
        sources=["Newsletter"],
        urls=["newsletter:abc"],
        ref_urls=["https://r1.com/a"],
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        fan_sections=[DigestSection(heading="Fan", items=[item])],
    )

    html = HtmlDigestWriter(tmp_path).render(content)

    assert '<span class="source-tag">Newsletter</span>' in html
    assert '<a href="https://r1.com/a" target="_blank" rel="noopener">r1.com</a>' not in html


def test_synthetic_store_url_never_becomes_an_href(sample_digest_content, tmp_path):
    """A newsletter:<id> store URL is a dead link: render the title and source unlinked."""
    sample_digest_content.featured_articles = [
        DigestSection(
            heading="Featured",
            items=[
                DigestItem(
                    title="曼報本期",
                    summary="內文",
                    sources=["曼報"],
                    urls=["newsletter:deadbeef"],
                )
            ],
        )
    ]

    html = HtmlDigestWriter(tmp_path).render(sample_digest_content)

    assert "曼報本期" in html
    assert "newsletter:deadbeef" not in html.replace("data-urls='[\"newsletter:deadbeef\"]'", "")


def _stored(title, source, state=ArticleState.PENDING, score=None):
    now = datetime.now(UTC)
    return StoredArticle(
        url=f"https://example.com/{abs(hash(title))}",
        original_id=abs(hash(title)),
        title=title,
        content="",
        published_at=now,
        source_name=source,
        source_lane=Lane.SKIM,
        state=state,
        first_seen_at=now,
        score=score,
    )


def test_write_raw_groups_by_source_and_escapes(tmp_path):
    """Raw page groups articles per source and escapes feed-controlled titles."""
    writer = HtmlDigestWriter(tmp_path)
    articles = [
        _stored("Kept", "Src A", state=ArticleState.ACCEPTED, score=0.9),
        _stored("Unscored", "Src A"),
        _stored("<script>alert(1)</script> & co", "Src B", state=ArticleState.REJECTED),
    ]

    path = writer.write_raw("2026-08-20", "morning", articles, "en")
    html = path.read_text(encoding="utf-8")

    assert path == tmp_path / "2026-08-20-morning-raw.html"
    assert "Src A" in html and "Src B" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; co" in html
    # Scored article precedes the unscored one within its source group
    assert html.index("Kept") < html.index("Unscored")
    assert "3 articles" in html
    assert 'href="2026-08-20-morning.html"' in html


def test_a_raw_group_lists_its_articles_highest_score_first(tmp_path):
    scored = [("zero", 0.0), ("thirty", 30.0), ("one", 1.0), ("eighty", 80.0), ("unscored", None)]
    articles = [_stored(f"art-{title}", "Src", score=score) for title, score in scored]

    html = HtmlDigestWriter(tmp_path).render_raw("2026-04-15", "evening", articles, "en")

    assert sorted((a.title for a in articles), key=html.index) == [
        "art-eighty",
        "art-thirty",
        "art-one",
        "art-zero",
        "art-unscored",
    ]


def test_raw_groups_go_largest_first_then_by_name(tmp_path):
    sizes = {"Aaaa-source": 1, "Bb-source": 2, "Cc-source": 2}
    articles = [
        _stored(f"{name} {n}", name, score=10.0)
        for name, size in sizes.items()
        for n in range(size)
    ]

    html = HtmlDigestWriter(tmp_path).render_raw("2026-04-15", "evening", articles, "en")

    assert sorted(sizes, key=html.index) == ["Bb-source", "Cc-source", "Aaaa-source"]


def test_the_raw_page_links_only_an_http_address(tmp_path):
    """A stored URL of any other scheme is shown as its title with no href, never as a link."""
    writer = HtmlDigestWriter(tmp_path)
    articles = [
        _stored("Script", "Src").model_copy(update={"url": "javascript:alert(document.cookie)"}),
        _stored("Letter", "Src").model_copy(update={"url": "newsletter:42"}),
        _stored("Web", "Src").model_copy(update={"url": "https://a.test/web"}),
    ]

    html = writer.render_raw("2026-08-20", "morning", articles, "en")

    assert 'href="javascript:' not in html
    assert 'href="newsletter:42"' not in html
    assert 'href="https://a.test/web"' in html
    assert '<a target="_blank" rel="noopener" lang="">Script</a>' in html


def test_index_skips_raw_pages(tmp_path):
    """A raw companion is an entry on its issue's row, not an issue of its own."""
    writer = HtmlDigestWriter(tmp_path)
    (tmp_path / "2026-08-20-morning.html").write_text("x")
    (tmp_path / "2026-08-20-morning-raw.html").write_text("x")

    index = writer.render_index([f.name for f in tmp_path.iterdir() if f.is_file()])

    assert index.count(">Digest</a>") == 1
    assert index.count(">All articles</a>") == 1
    assert 'href="2026-08-20-morning.html">Digest</a>' in index
    assert 'href="2026-08-20-morning-raw.html">All articles</a>' in index


def test_an_issue_without_a_raw_page_offers_only_its_digest(tmp_path):
    """No dead link: All articles appears only when the raw page exists."""
    index = HtmlDigestWriter(tmp_path).render_index(["2026-08-20-morning.html"])

    assert 'href="2026-08-20-morning.html">Digest</a>' in index
    assert ">All articles</a>" not in index


def test_the_archive_links_the_raw_page_under_the_name_write_raw_gave_it(tmp_path):
    writer = HtmlDigestWriter(tmp_path)
    raw = writer.write_raw("2026-08-20", "morning", [_stored("Article", "Src")], "en")

    index = writer.render_index(["2026-08-20-morning.html", raw.name])

    assert f'href="{raw.name}">All articles</a>' in index


def test_write_raw_renders_vote_buttons(tmp_path):
    """Rejected articles get up/down buttons so the raw page can pull them back."""
    writer = HtmlDigestWriter(tmp_path)
    articles = [_stored("Dropped", "Src A", state=ArticleState.REJECTED)]

    html = writer.write_raw("2026-08-20", "morning", articles, "en").read_text(encoding="utf-8")

    assert html.count('class="vote-group"') == 1
    assert 'data-vote="up"' in html and 'data-vote="down"' in html
    # The vote goes to the app Worker, which holds the token
    assert '"/api/vote"' in html or "'/api/vote'" in html


def test_no_template_reaches_for_a_credential():
    """The private-votes invariant, checked where it can still break.

    It used to be checked by handing the writer a token and grepping the output
    for it. That stopped meaning anything once the writer stopped taking one —
    a renderer holding no credential cannot leak one, so the assertion could
    only pass. What can regress is a template reaching for a value again, so
    the templates are what this reads.
    """
    templates = sorted((Path(html_digest.__file__).parent / "templates").glob("*.j2"))
    assert templates, "no templates found — this test would pass on an empty glob"

    forbidden = ("promote_token", "bearer", "authorization", "api_key", "secret")
    offenders = [
        f"{path.name}: {word}"
        for path in templates
        for word in forbidden
        if word in path.read_text().lower()
    ]

    assert offenders == []


def test_the_published_page_votes_through_the_app_worker(tmp_path):
    """Buttons on the page, and the only route they may call."""
    writer = HtmlDigestWriter(tmp_path)
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        featured_articles=[
            DigestSection(
                heading="Featured",
                items=[
                    DigestItem(
                        title="Article",
                        summary="Summary",
                        sources=["Src"],
                        urls=["https://example.com/1"],
                    )
                ],
            )
        ],
    )

    digest_html = writer.render(content)
    raw_html = writer.render_raw("2026-04-15", "evening", [_stored("Article", "Src")], "en")

    # Present on both surfaces, hidden until the capability probe answers
    assert 'class="vote-group"' in digest_html
    assert 'class="vote-group"' in raw_html
    assert '"/api/vote"' in digest_html or "'/api/vote'" in digest_html
    assert '"/api/vote"' in raw_html or "'/api/vote'" in raw_html


def test_vote_buttons_hidden_by_default_shown_by_capability_probe(tmp_path):
    """Vote buttons are hidden by default and shown by capability probe (Access check)."""
    writer = HtmlDigestWriter(tmp_path)
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        featured_articles=[
            DigestSection(
                heading="Featured",
                items=[
                    DigestItem(
                        title="Article",
                        summary="Summary",
                        sources=["Src"],
                        urls=["https://example.com/1"],
                    )
                ],
            )
        ],
    )

    html = writer.render(content)

    # Vote groups should have display: none by default
    assert ".vote-group { display: none;" in html
    # Capability probe should exist and use GET with redirect: manual
    assert "fetch('/api/vote'" in html or 'fetch("/api/vote"' in html
    assert "method: 'GET'" in html or 'method: "GET"' in html
    assert "redirect: 'manual'" in html or 'redirect: "manual"' in html
    # Probe must parse JSON and check authorized === true, not just 2xx status
    assert "await resp.json()" in html or "await resp.json ()" in html
    assert "data.authorized !== true" in html or "data.authorized === true" in html
    # Probe should set display: inline-flex when authorized
    assert "style.display = 'inline-flex'" in html or 'style.display = "inline-flex"' in html


def test_settings_link_hidden_by_default_shown_by_capability_probe(tmp_path):
    """Settings link is hidden by default and shown by same capability probe as votes."""
    writer = HtmlDigestWriter(tmp_path)
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
    )

    html = writer.render(content)

    # Settings link should be present but hidden by default
    assert '<a class="label settings-link" href="/settings">Settings' in html
    assert ".settings-link { display: none;" in html
    # Capability probe must parse JSON and check authorized, not just 2xx
    assert "await resp.json()" in html or "await resp.json ()" in html
    assert "data.authorized !== true" in html or "data.authorized === true" in html
    # Probe should show it when authorized
    assert "'.settings-link'" in html or '".settings-link"' in html
    assert "style.display = 'inline'" in html or 'style.display = "inline"' in html


def test_the_archive_hides_settings_behind_the_same_probe(tmp_path):
    """The archive gates Settings on the /api/vote probe, and carries no vote code.

    A visitor with no session is the bypass path: the archive has to treat it as
    unauthorized like digest and raw do, and has nothing it could vote with.
    """
    html = HtmlDigestWriter(tmp_path).render_index([])

    assert ".settings-link { display: none;" in html
    assert "fetch('/api/vote'" in html
    assert "redirect: 'manual'" in html
    assert "if (!resp.ok) return;" in html
    assert "data.authorized !== true" in html
    assert "document.querySelectorAll('.settings-link')" in html
    assert "method: 'POST'" not in html
    assert "DIGEST_DATE" not in html


def test_digest_and_raw_probe_once_and_keep_their_votes(tmp_path):
    pages = _issue_pages(tmp_path)

    for html in (pages["digest"], pages["raw"]):
        # The probe's GET and the vote's POST; a page with a source mark adds its decision's.
        assert html.count("fetch('/api/vote'") == 2
        assert "DIGEST_DATE" in html


@pytest.mark.parametrize("page", ["digest", "raw"])
def test_every_vote_goes_through_the_one_cast_vote_path(tmp_path, page):
    html = _issue_pages(tmp_path)[page]

    assert html.count("async function castVote(group, vote)") == 1
    assert len(re.findall(r"fetch\('/api/vote', \{\s*method: 'POST'", html)) == 1


REVEAL_GATED = "document.querySelectorAll('.gated').forEach((g) => g.hidden = false);"
AUTHORIZED_CHECK = "data.authorized !== true"


def _gated_reveal_problems(script: str) -> list[str]:
    """A gated control may be revealed only after the probe said authorized."""
    if REVEAL_GATED not in script:
        return ["the probe reveals no gated control"]
    if script.index(REVEAL_GATED) < script.index(AUTHORIZED_CHECK):
        return ["gated controls are revealed before the authorization check"]
    return []


def test_the_probe_reveals_gated_controls_only_once_authorized(tmp_path):
    script = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()

    assert _gated_reveal_problems(script) == []
    early = REVEAL_GATED + script.replace(REVEAL_GATED, "")
    assert _gated_reveal_problems(early) == [
        "gated controls are revealed before the authorization check"
    ]


RAW_VIEWS = (
    '<div class="seg gated" role="group" aria-label="Article view" id="raw-views" hidden>'
    '<button type="button" data-raw-view="list" aria-pressed="true">List</button>'
    '<button type="button" data-raw-view="triage" aria-pressed="false">Triage</button></div>'
)


def test_the_raw_view_switch_sits_hidden_at_the_end_of_the_page_head(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert raw.count(RAW_VIEWS) == 1
    assert raw.index('class="page-head"') < raw.index(RAW_VIEWS)
    assert raw.index(RAW_VIEWS) < raw.index('<section class="panel">')
    assert parse_style_block(raw)["[hidden]"] == {"display: none !important"}


def test_the_raw_page_holds_both_views_before_its_footer(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert '<div class="deck-wrap" id="raw-triage" hidden>' in raw
    assert (
        raw.index('id="raw-groups"')
        < raw.index('id="raw-triage"')
        < raw.index(f'<div class="footer">{CREDIT}</div>')
    )
    assert raw.index('id="raw-groups"') < raw.index('<section class="panel">')


TRIAGE_MARKUP = (
    '<span class="label" id="t-remaining"></span>',
    '<article class="card" id="t-card" tabindex="0" role="link">'
    '<span class="label" id="t-source"></span><h2 id="t-title"></h2></article>',
    '<div class="deck-actions" id="t-actions">'
    '<button class="btn danger" type="button" id="t-down" data-dir="down">Down</button>'
    '<button class="btn primary" type="button" id="t-up" data-dir="up">Up</button></div>',
    '<p class="small" id="t-hint">Swipe left for down, right for up;'
    " with the card focused, ← and → do the same."
    " Tap the card to open the article in a new tab.</p>",
)


def test_the_triage_view_holds_one_card_and_its_two_buttons(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]
    triage = raw[raw.index('id="raw-triage"') : raw.index('<div class="footer">')]

    for markup in TRIAGE_MARKUP:
        assert markup in triage
    assert re.findall(r"<button\b[^>]*data-vote", triage) == []


VOTE_FAILED = '<p class="notice err" id="t-error" role="alert" hidden></p>'


def test_a_failed_triage_vote_is_explained_under_its_buttons(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert raw.count(VOTE_FAILED) == 1
    assert raw.index('id="t-actions"') < raw.index(VOTE_FAILED) < raw.index('id="t-hint"')


def test_an_unconfigured_vote_is_told_by_the_app_workers_own_503_code(tmp_path):
    router = Path(__file__).resolve().parents[1] / "workers" / "app" / "src" / "router.js"
    [code] = re.findall(r'json\(\{ error: "[^"]+", code: "([^"]+)" \}, 503\)', router.read_text())
    raw = _issue_pages(tmp_path)["raw"]

    assert f"body.code === '{code}'" in raw
    assert "body.error ===" not in raw


def test_the_raw_page_fetches_only_to_vote_and_to_probe(tmp_path):
    assert _issue_pages(tmp_path)["raw"].count("fetch(") == 2


def test_the_issue_bar_switch_is_never_gated(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert '<nav class="seg" aria-label="Issue views">' in raw


EVENING_START = datetime(2026, 4, 15, 20, 5, tzinfo=timezone(timedelta(hours=8)))


def _issue_pages(tmp_path, **writer_args) -> dict[str, str]:
    """Archive, digest and raw for one 2026-04-15 evening issue."""
    writer = HtmlDigestWriter(tmp_path, **writer_args)
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        started_at=EVENING_START,
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
    )
    raw = writer.render_raw(
        "2026-04-15", "evening", [_stored("Article", "Src")], "en", started_at=EVENING_START
    )
    return {
        "index": writer.render_index(["2026-04-15-evening.html", "2026-04-15-evening-raw.html"]),
        "digest": writer.render(content, raw_page=True),
        "raw": raw,
    }


def _site_bar(html: str) -> str:
    match = re.search(r'<header class="site-bar">.*?</header>', html, re.DOTALL)
    assert match, "no site bar"
    return match.group(0)


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_every_page_opens_with_the_site_bar(tmp_path, page):
    html = _issue_pages(tmp_path)[page]

    assert html.count('<header class="site-bar">') == 1
    assert html.index('<header class="site-bar">') < html.index('class="container"')
    bar = _site_bar(html)
    assert 'aria-current="page">Archive</a>' in bar
    assert '<a class="label settings-link" href="/settings">Settings</a>' in bar
    assert 'class="brand-name">Cyris<' in bar
    assert '<svg class="brand-mark" viewBox="0 0 128 128" aria-hidden="true"' in bar


# The landing page's ring mark (website/index.html), drawn in the site bar.
_RING = '<path d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/>'
BRAND_MARK = (
    '<svg class="brand-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false">'
    + '<rect class="plate" x="2" y="2" width="124" height="124" rx="28" stroke-width="4"/>'
    + '<g transform="matrix(.72 0 0 .72 17.92 17.92)"><g class="iris">'
    + _RING
    + _RING.replace("<path ", '<path transform="rotate(120 64 64)" ')
    + _RING.replace("<path ", '<path transform="rotate(240 64 64)" ')
    + '<circle cx="64" cy="64" r="12"/></g></g></svg>'
)

# The partial's output when no page names itself current, line for line.
SITE_BAR_ON_THE_ARCHIVE = "\n".join(
    [
        '    <header class="site-bar">',
        '        <div class="site-bar-inner">',
        '            <a class="brand" href="index.html">'
        + BRAND_MARK
        + '<span class="brand-name">Cyris</span></a>',
        '            <nav class="site-nav" aria-label="Site">',
        '                <a class="label" href="index.html" aria-current="page">Archive</a>',
        '                <a class="label settings-link" href="/settings">Settings</a>',
        '                <a class="label signin-link" href="/login" hidden>Sign in</a>',
        '                <a class="label signout-link" href="/logout" hidden>Sign out</a>',
        "            </nav>",
        "        </div>",
        "    </header>",
    ]
)


def test_the_site_bar_marks_the_archive_unless_told_otherwise(tmp_path):
    bar = HtmlDigestWriter(tmp_path).env.get_template("_site_bar.html.j2").render()

    assert bar == SITE_BAR_ON_THE_ARCHIVE


def _reader_pages(tmp_path) -> dict[str, str]:
    """`_issue_pages` as a hosted tenant's run renders them (bootstrap.build_deps)."""
    return _issue_pages(tmp_path, settings_path=SETTINGS_PAGE, links=READER_SITE_LINKS)


def test_a_hosted_tenants_pages_link_the_reader_site_at_the_hosts_root(tmp_path):
    """Each link a page makes to its own site is a URL the hosted Worker serves at the reader
    host's root, from any page there; no URL names the tenant (ADR-0029). workers/app/test/
    hosted_pages.test.js serves each of them."""
    pages = _reader_pages(tmp_path)
    served_at = {"index": "/issues", "digest": "/20260415-2", "raw": "/20260415-2-raw"}

    for name, html in pages.items():
        assert _own_links(html) == {
            "/issues",
            "/favicon.svg",
            "/settings",
            "/login",
            "/logout",
            "/20260415-2",
            "/20260415-2-raw",
        }, name
        assert "/t/" not in html, name
        bar = _site_bar(html)
        archive = re.search(r'<a class="label" href="([^"]+)"[^>]*>Archive</a>', bar)
        assert urljoin(served_at[name], archive[1]) == "/issues", name
        assert '<a class="label settings-link" href="/settings">Settings</a>' in bar, name


class _NamedLinks(html_digest.SiteLinks):
    """Links no page makes by default, so each one a page draws from them is seen."""

    archive = "/past"
    favicon = "/icon.svg"

    def issue(self, date: str, period: str) -> str:
        return f"/issue/{date}/{period}"

    def raw(self, date: str, period: str) -> str:
        return f"/issue/{date}/{period}/all"


def _own_links(html: str) -> set[str]:
    """Every href a page makes to its own site: no scheme, no fragment."""
    hrefs = re.findall(r"""(?:href|data-gated-href)=["']([^"']*)["']""", html)
    return {h for h in hrefs if not re.match(r"[a-z]+:", h) and not h.startswith("#")}


def test_a_writer_given_links_links_its_site_by_them_on_every_page(tmp_path):
    """The URL builder reaches every link a page makes to its site: the issue bar, the archive's
    rows, the site bar, the icon and the empty issue's raw link."""
    pages = _issue_pages(tmp_path, links=_NamedLinks())
    empty = HtmlDigestWriter(tmp_path, links=_NamedLinks()).render(
        _content("2026-04-15", "evening", articles_included=0), raw_page=True
    )

    expected = {
        "/past",
        "/icon.svg",
        "/settings",
        "/login",
        "/logout",
        "/issue/2026-04-15/evening",
        "/issue/2026-04-15/evening/all",
    }
    for name, html in pages.items():
        assert _own_links(html) == expected, name
    assert 'href="/issue/2026-04-15/evening/all"' in empty.split('class="small issue-note"')[1]


def test_the_default_links_are_the_file_names_each_page_has_always_linked(tmp_path):
    pages = _issue_pages(tmp_path)

    for name, html in pages.items():
        assert _own_links(html) == {
            "index.html",
            "favicon.svg",
            "/settings",
            "/login",
            "/logout",
            "2026-04-15-evening.html",
            "2026-04-15-evening-raw.html",
        }, name


def test_the_site_bar_can_mark_settings_as_the_current_page(tmp_path):
    env = HtmlDigestWriter(tmp_path).env
    wrapper = '{% with current="settings" %}{% include "_site_bar.html.j2" %}{% endwith %}'

    bar = env.from_string(wrapper).render()

    assert '<a class="label settings-link" href="/settings" aria-current="page">Settings</a>' in bar
    assert bar.count("aria-current") == 1


def test_settings_links_the_archive_only_once_the_probe_says_signed_in(tmp_path):
    """/settings links the archive only once the /api/vote probe answers authorized.

    The Archive link has its own class, `archive-link`, so a probe that leaves `.gated`
    closed (a local `cyris triage-ui` answers `votes: false`) still opens it.
    """
    env = HtmlDigestWriter(tmp_path).env
    wrapper = '{% with current="settings" %}{% include "_site_bar.html.j2" %}{% endwith %}'

    bar = env.from_string(wrapper).render()

    assert '<a class="label archive-link" href="index.html" hidden>Archive</a>' in bar
    assert '<a class="brand" data-gated-href="index.html">' in bar
    assert ' href="index.html"><svg class="brand-mark"' not in bar
    probe = env.get_template("_probe_script.html.j2").render()
    assert "document.querySelectorAll('.gated').forEach((g) => g.hidden = false);" in probe
    assert "document.querySelectorAll('.archive-link').forEach((a) => a.hidden = false);" in probe
    assert "a.href = a.dataset.gatedHref" in probe


def test_the_probe_links_sign_in_to_login_with_this_page_as_next(tmp_path):
    """Sign in links /login with this page as next; it is shown only on an Access redirect."""
    html = HtmlDigestWriter(tmp_path).render_index([])

    assert '<a class="label signin-link" href="/login" hidden>Sign in</a>' in html
    assert "encodeURIComponent(location.pathname + location.search)" in html
    assert "a.href = '/login?next=' + next;" in html


def test_every_page_carries_a_hidden_sign_out_the_hosted_probe_opens(tmp_path):
    """A hosted reader signs out from any page; the link to the Worker's /logout ships hidden, and
    only the hosted answer, `settings_link: true`, opens it (tests/test_local_pages.py runs it)."""
    pages = _reader_pages(tmp_path)

    for name, html in pages.items():
        bar = _site_bar(html)
        assert '<a class="label signout-link" href="/logout" hidden>Sign out</a>' in bar, name
    probe = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()
    opened = probe.split("if (data.settings_link === true) {", 1)[1].split("}", 1)[0]
    assert "document.querySelectorAll('.signout-link').forEach((a) => a.hidden = false);" in opened


def test_the_probe_checks_the_access_redirect_before_it_parses_an_answer(tmp_path):
    script = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()

    assert script.index("resp.type === 'opaqueredirect'") < script.index("resp.json()")


def test_the_probe_returns_on_403_before_it_touches_any_sign_in_link(tmp_path):
    script = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()

    assert "if (resp.status === 403) return;" in script
    refusal = script.index("if (resp.status === 403) return;")
    assert refusal < script.index("a.href = '/login?next='")


def test_the_probe_shows_sign_in_only_on_an_access_redirect(tmp_path):
    script = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()
    catch = script[script.index("} catch {") : script.index("function showSignIn()")]

    assert script.count("showSignIn()") == 2
    assert "showSignIn" not in catch
    assert "if (!resp.ok) return;" in script


def probe_outcomes_missing(source: str) -> list[str]:
    """The refusals the probe must still name: the Worker's 403 and the Access redirect."""
    missing = []
    if "if (resp.status === 403) return;" not in source:
        missing.append("403")
    if "if (resp.type === 'opaqueredirect') return showSignIn();" not in source:
        missing.append("opaqueredirect")
    return missing


def test_the_probe_names_both_refusals_and_a_copy_without_them_is_flagged(tmp_path):
    script = HtmlDigestWriter(tmp_path).env.get_template("_probe_script.html.j2").render()

    assert probe_outcomes_missing(script) == []
    no_403 = script.replace("if (resp.status === 403) return;", "")
    assert probe_outcomes_missing(no_403) == ["403"]
    no_redirect = script.replace("if (resp.type === 'opaqueredirect') return showSignIn();", "")
    assert probe_outcomes_missing(no_redirect) == ["opaqueredirect"]


def test_the_vote_names_the_access_refusal_and_the_redirect(tmp_path):
    templates = Path(html_digest.__file__).parent / "templates"
    script = (templates / "_promote_script.html.j2").read_text()

    assert 'accessNotSetUp: {{ t("vote.access_not_set_up") | tojson }},' in script
    assert translator("en")("vote.access_not_set_up").startswith(
        "Access is not set up for this deployment."
    )
    assert "if (resp.status === 403) return VOTE_FAILED.accessNotSetUp;" in script
    assert "if (resp.type === 'opaqueredirect') return VOTE_FAILED.signedOut;" in script


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_the_site_bar_has_no_triage(tmp_path, page):
    """The deck is retiring (spec section 5), and /triage is a 404 in production."""
    bar = _site_bar(_issue_pages(tmp_path)[page])

    assert "Triage" not in bar
    assert "/triage" not in bar


def test_the_old_masthead_brand_and_meta_strip_are_gone(tmp_path):
    pages = _issue_pages(tmp_path)

    assert 'class="mast-row"' not in pages["digest"]
    assert 'class="meta-strip"' not in pages["digest"]
    assert ".meta-strip" not in parse_style_block(pages["digest"])
    for html in pages.values():
        assert "<strong>CYRIS</strong> // " not in html


def test_the_digest_switches_to_its_raw_page_from_the_issue_bar(tmp_path):
    digest = _issue_pages(tmp_path)["digest"]

    assert '<span class="data">4/15</span><span class="label">2000</span>' in digest
    assert '<a href="2026-04-15-evening.html" aria-current="page">Digest</a>' in digest
    assert '<a href="2026-04-15-evening-raw.html">All articles</a>' in digest


def test_a_digest_without_a_raw_page_offers_no_all_articles(tmp_path):
    """The raw page is only emitted when the run collected something; no dead link."""
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
    )

    digest = HtmlDigestWriter(tmp_path).render(content)

    assert '<a href="2026-04-15-evening.html" aria-current="page">Digest</a>' in digest
    assert ">All articles</a>" not in digest
    assert "-raw.html" not in digest


def test_the_raw_page_switches_back_to_its_digest_from_the_issue_bar(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert '<span class="data">4/15</span><span class="label">2000</span>' in raw
    assert '<a href="2026-04-15-evening.html">Digest</a>' in raw
    assert '<a href="2026-04-15-evening-raw.html" aria-current="page">All articles</a>' in raw


def test_the_issue_bar_sits_under_the_site_bar_on_issue_pages_only(tmp_path):
    pages = _issue_pages(tmp_path)

    for page in ("digest", "raw"):
        html = pages[page]
        assert (
            html.index('class="site-bar"')
            < html.index('class="issue-bar"')
            < html.index('class="container"')
        ), page
    assert 'class="issue-bar"' not in pages["index"]


@pytest.mark.parametrize("page", ["digest", "raw"])
def test_an_issue_links_only_to_its_own_two_views(tmp_path, page):
    """No previous or next issue (spec section 5): the reader reads today's issue."""
    html = _issue_pages(tmp_path)[page]

    dated = set(re.findall(r'href="(\d{4}-\d{2}-\d{2}-[^"]*\.html)"', html))
    assert dated == {"2026-04-15-evening.html", "2026-04-15-evening-raw.html"}


def test_the_raw_subtitle_leaves_date_and_period_to_the_issue_bar(tmp_path):
    articles = [_stored(f"Article {n}", "Src") for n in range(3)]
    raw = HtmlDigestWriter(tmp_path).render_raw("2026-04-15", "evening", articles, "en")

    assert "3 articles" in raw
    assert "· EVENING ·" not in raw


@pytest.mark.parametrize(
    ("articles", "label"),
    [
        (
            [("A", "Src A"), ("B", "Src A"), ("C", "Src B")],
            '<span class="label">All articles · 3 articles · 2 sources</span>',
        ),
        ([("A", "Src A")], '<span class="label">All articles · 1 article · 1 source</span>'),
        ([], '<span class="label">All articles · 0 articles · 0 sources</span>'),
    ],
)
def test_the_raw_page_head_counts_articles_and_sources(tmp_path, articles, label):
    stored = [_stored(title, source) for title, source in articles]
    raw = HtmlDigestWriter(tmp_path).render_raw("2026-04-15", "evening", stored, "en")

    assert label in raw


def test_the_raw_page_opens_with_the_spec_page_head(tmp_path):
    raw = _issue_pages(tmp_path)["raw"]

    assert '<h1 class="display">What this run judged</h1>' in raw
    assert (
        '<p class="small">Everything the run decided on, plus what is still pending.'
        " The digest is a selection of these.</p>"
    ) in raw
    assert 'class="masthead"' not in raw
    assert 'class="subtitle"' not in raw


ARCHIVE_PAGE_HEAD = (
    '<span class="label">Archive</span>',
    '<h1 class="display">Every issue</h1>',
    '<p class="small">Cyris collects articles from RSS feeds and newsletters and selects the'
    " ones worth reading into a digest.</p>",
)


def test_the_archive_opens_with_the_spec_page_head(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index([])

    head = html[html.index('class="container"') :]
    assert head.index('<div class="page-head">') < head.index(ARCHIVE_PAGE_HEAD[0])
    positions = [head.index(part) for part in ARCHIVE_PAGE_HEAD]
    assert positions == sorted(positions)


def test_the_archive_masthead_is_gone(tmp_path):
    html = HtmlDigestWriter(tmp_path).render_index(["2026-04-15-evening.html"])

    assert 'class="masthead"' not in html
    assert 'class="subtitle"' not in html


def _footer(html: str) -> str:
    """Everything from the footer to the page's scripts."""
    return html[html.index('class="footer"') :].split("<script", 1)[0]


@pytest.mark.parametrize("page", ["index", "digest", "raw"])
def test_a_footer_links_only_to_the_project(tmp_path, page):
    html = _issue_pages(tmp_path)[page]

    assert re.findall(r'<a href="([^"]*)"', _footer(html)) == [PROJECT_URL]
    assert _footer(html).count("<a") == 1
    rules = parse_style_block(html)
    assert ".footer a" not in rules
    assert ".footer a:hover" not in rules


def test_the_footers_say_only_what_made_the_page(tmp_path):
    pages = _issue_pages(tmp_path)

    digest_footer = _footer(pages["digest"])
    assert f'// Generated by <a href="{PROJECT_URL}">Cyris</a>' in digest_footer
    assert "tokens" in digest_footer and "api calls" in digest_footer
    assert f'<div class="footer">{CREDIT}</div>' in pages["raw"]


def test_the_archive_footer_counts_its_issues(tmp_path):
    writer = HtmlDigestWriter(tmp_path)
    two = writer.render_index(["2026-04-15-evening.html", "2026-04-15-morning.html"])
    one = writer.render_index(["2026-04-15-evening.html"])

    assert f"{CREDIT} &middot; 2 issues<" in two
    assert f"{CREDIT} &middot; 1 issue<" in one
    assert "local-first" not in two


@pytest.mark.parametrize("tag", ["en", "ja", "zh-Hant", "pt-BR", "zh-Hant-TW"])
def test_a_bcp47_tag_is_its_own_lang(tag):
    assert html_digest._html_lang(tag) == tag


@pytest.mark.parametrize(
    "value", ["Traditional Chinese", "繁體中文", "English", "Deutsch", "auto", ""]
)
def test_anything_else_is_htmls_unknown_language(value):
    assert html_digest._html_lang(value) == ""


def _every_section(output_language: str) -> DigestContent:
    def item(title: str) -> DigestItem:
        return DigestItem(
            title=title,
            summary=f"{title} summary.",
            sources=["Src"],
            urls=[f"https://x.test/{title}"],
        )

    cluster = DigestItem(
        title="Cluster",
        summary="Cluster summary.",
        sources=["A", "B", "C"],
        urls=["https://a.test/1", "https://b.test/1", "https://c.test/1"],
    )
    return DigestContent(
        date="2026-04-15",
        period="morning",
        sources_processed=1,
        articles_received=6,
        articles_included=6,
        output_language=output_language,
        featured_articles=[DigestSection(heading="Features", items=[item("Lead"), item("Second")])],
        news_clusters=[DigestSection(heading="Cluster heading", items=[cluster])],
        fan_sections=[
            DigestSection(
                heading="Fan heading",
                items=[item("Fan").model_copy(update={"passed_through": True})],
            )
        ],
        attention_sections=[DigestSection(heading="Radar heading", items=[item("Radar")])],
        filtered_headlines=[item("Wire")],
    )


WRITTEN_TEXT = [
    "Lead summary.",
    "Second summary.",
    "Cluster heading",
    "Cluster summary.",
    "Wire",
    "Wire summary.",
]
TITLE_TEXT = ["Lead", "Second"]
PASSED_THROUGH_TEXT = [
    "Fan",
    "Radar",
    "Radar summary.",
    "Fan summary.",
]
DIGEST_CHROME_TEXT = [
    "Features",
    "Topics",
    "Briefs",
    "Sources",
    "Included",
    "3 articles",
]


def _langs_of(langs: dict[str, str | None], texts: list[str]) -> dict[str, str | None]:
    return {text: langs[text] for text in texts}


def test_the_digest_chrome_is_english_and_its_written_content_carries_the_output_language(
    tmp_path,
):
    html = HtmlDigestWriter(tmp_path).render(_every_section("ja"))
    langs = text_langs(html)

    assert '<html lang="en">' in html
    assert _langs_of(langs, DIGEST_CHROME_TEXT) == dict.fromkeys(DIGEST_CHROME_TEXT, "en")
    assert _langs_of(langs, WRITTEN_TEXT) == dict.fromkeys(WRITTEN_TEXT, "ja")


def test_an_articles_own_title_leaves_its_language_unknown_beside_its_summary(tmp_path):
    langs = text_langs(HtmlDigestWriter(tmp_path).render(_every_section("ja")))

    assert _langs_of(langs, TITLE_TEXT) == dict.fromkeys(TITLE_TEXT, "")


def _grouped_lead(output_language: str) -> DigestContent:
    """`_every_section` with its Lead and Second sharing the Top story under one summary."""
    content = _every_section(output_language)
    group = content.featured_articles[0]
    content.featured_articles = [
        group.model_copy(update={"heading": "Group heading", "summary": "Group summary."})
    ]
    return content


def test_untranslated_sections_leave_their_language_unknown(tmp_path):
    langs = text_langs(HtmlDigestWriter(tmp_path).render(_every_section("ja")))

    assert _langs_of(langs, PASSED_THROUGH_TEXT) == dict.fromkeys(PASSED_THROUGH_TEXT, "")


def _with_passed_through(content: DigestContent, *titles: str) -> DigestContent:
    """`content` with the items titled `titles` marked as an excerpt fallback."""
    for item in (
        *(i for s in content.featured_articles for i in s.items),
        *content.filtered_headlines,
    ):
        item.passed_through = item.title in titles
    return content


def test_an_excerpt_fallback_leaves_its_language_unknown_beside_written_text(tmp_path):
    content = _with_passed_through(_every_section("ja"), "Second", "Wire")
    langs = text_langs(HtmlDigestWriter(tmp_path).render(content))

    fallback = ["Second", "Second summary.", "Wire", "Wire summary."]
    written = ["Lead summary.", "Cluster heading", "Cluster summary."]
    assert _langs_of(langs, fallback) == dict.fromkeys(fallback, "")
    assert _langs_of(langs, written) == dict.fromkeys(written, "ja")


def test_a_top_story_from_an_excerpt_fallback_leaves_its_language_unknown(tmp_path):
    content = _with_passed_through(_every_section("ja"), "Lead")
    langs = text_langs(HtmlDigestWriter(tmp_path).render(content))

    assert _langs_of(langs, ["Lead", "Lead summary."]) == dict.fromkeys(
        ["Lead", "Lead summary."], ""
    )
    written = ["Second summary.", "Wire"]
    assert _langs_of(langs, written) == dict.fromkeys(written, "ja")


def test_every_vote_group_says_its_titles_are_english(tmp_path):
    html = HtmlDigestWriter(tmp_path).render(_every_section("ja"))
    groups = re.findall(r'<span class="vote-group"[^>]*>', html)

    # One per item, and the sand card's repeated in its dialog.
    assert len(groups) == 7
    assert all(' lang="en"' in group for group in groups)


def test_a_plain_language_name_leaves_the_content_language_unknown(tmp_path):
    html = HtmlDigestWriter(tmp_path).render(_every_section("Traditional Chinese"))
    langs = text_langs(html)

    assert "Traditional Chinese" not in html
    assert _langs_of(langs, WRITTEN_TEXT) == dict.fromkeys(WRITTEN_TEXT, "")
    assert langs["Features"] == "en"


def _archive_langs(tmp_path, content: DigestContent) -> tuple[str, dict[str, str | None]]:
    html = HtmlDigestWriter(tmp_path).render_index(
        ["2026-04-15-morning.html", "2026-04-14-morning.html"], content=content
    )
    return html, text_langs(html)


def test_the_archive_card_carries_its_issues_language(tmp_path):
    html, langs = _archive_langs(tmp_path, _every_section("ko"))

    assert '<html lang="en">' in html
    assert langs["Cluster heading"] == "ko"
    assert langs["Latest"] == langs["4/14"] == "en"


def test_the_archive_card_title_takes_its_leads_language(tmp_path):
    _, single = _archive_langs(tmp_path, _every_section("ko"))
    _, grouped = _archive_langs(tmp_path, _grouped_lead("ko"))

    assert single["Lead"] == ""
    assert grouped["Group heading"] == "ko"


def test_a_raw_title_has_no_reliable_language_so_it_is_unknown(tmp_path):
    scored = _stored("中文標題", "Src").model_copy(update={"language": "zh"})
    unscored = _stored("Unscored title", "Src")
    html = HtmlDigestWriter(tmp_path).render_raw("2026-04-15", "morning", [scored, unscored], "en")
    langs = text_langs(html)

    assert '<html lang="en">' in html
    assert langs["中文標題"] == langs["Unscored title"] == ""
    assert langs["Src"] == "en"
    assert "title.lang = next.querySelector('a').lang;" in html


# ---- tracked topics: their own section, after the Top story ----------------------------


def _tracked_issue(tmp_path, topics: list[DigestSection]) -> str:
    content = _every_section("ja")
    content.tracked_topics = topics
    return HtmlDigestWriter(tmp_path).render(content)


_HIT = DigestItem(
    title="那家做 Constitutional AI 的公司",
    summary="",
    sources=["Wire"],
    urls=["https://wire.test/hit"],
)


def test_a_tracked_topic_and_its_hits_leave_their_language_unknown(tmp_path):
    langs = text_langs(_tracked_issue(tmp_path, [DigestSection(heading="Anthropic", items=[_HIT])]))

    assert _langs_of(langs, ["Anthropic", _HIT.title]) == {"Anthropic": "", _HIT.title: ""}
    assert langs["Tracking"] == "en"


def test_an_issue_with_no_hit_has_no_tracking_section(tmp_path):
    html = _tracked_issue(tmp_path, [])

    assert "Tracking" not in _main_text(html).texts
    assert html == HtmlDigestWriter(tmp_path).render(_every_section("ja"))


# ---- the page is three layers, pebble, sand and water ---------------------------


def _layer_item(title: str, url: str | None = None) -> DigestItem:
    return DigestItem(
        title=title,
        summary=f"{title} summary.",
        sources=["Src"],
        urls=[url or f"https://x.test/{title}"],
    )


def _layers_issue(**fields) -> DigestContent:
    """Top story, a feature, a cluster, a following article, a radar item and two rows."""
    content = DigestContent(
        date="2026-04-15",
        period="morning",
        sources_processed=1,
        articles_received=6,
        articles_included=6,
        usage=UsageStats(model=NO_LLM_MODEL),
        featured_articles=[DigestSection(heading="Lead", items=[_layer_item("Lead")])],
        thematic_summaries=[
            DigestSection(heading="Tech feature", items=[_layer_item("Tech feature")])
        ],
        news_clusters=[
            DigestSection(
                heading="Health cluster",
                story_id="story-health",
                items=[
                    DigestItem(
                        title="Health cluster item",
                        summary="Cluster summary.",
                        sources=["A", "B"],
                        urls=["https://a.test/health", "https://b.test/health"],
                    )
                ],
            )
        ],
        fan_sections=[DigestSection(heading="Health fan", items=[_layer_item("Health fan")])],
        attention_sections=[DigestSection(heading="Radar", items=[_layer_item("Tech radar")])],
        filtered_headlines=[_layer_item("Tech wire"), _layer_item("Second wire")],
    )
    return content.model_copy(update=fields)


_MARKER = re.compile(r'class="section-tag"><span class="label">([^<]*)</span>')


def _markers(html: str) -> list[str]:
    return _MARKER.findall(_body(html))


def test_a_page_with_nothing_in_it_draws_no_marker_and_keeps_its_note(tmp_path):
    html = HtmlDigestWriter(tmp_path).render(_issue(0))

    assert EMPTY_SENTENCE in _body(html)
    assert 'class="section-tag"' not in _body(html)


def test_a_cluster_keeps_its_story_id_and_every_url_is_shown_and_voted_once(tmp_path):
    content = _layers_issue()
    html = HtmlDigestWriter(tmp_path).render(content)

    assert 'data-story-id="story-health"' in html
    # The topic dialog repeats its card's vote; every other url is voted on once.
    cards = re.sub(r"<dialog\b.*?</dialog>", "", html, flags=re.DOTALL)
    votes = re.findall(r"data-urls='([^']*)'", cards)
    for url in digest_urls(content):
        assert url in html, url
        assert sum(url in vote for vote in votes) == 1, url


def test_the_archive_card_draws_its_lead_and_clusters(tmp_path):
    content = _layers_issue()
    index = HtmlDigestWriter(tmp_path).render_index(["2026-04-15-morning.html"], content=content)

    assert "Lead" in index
    assert "Health cluster" in index


_VOID = {"meta", "link", "br", "img", "input", "hr"}


class _Node:
    def __init__(self, tag: str, attrs: dict[str, str | None], parent: "_Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[_Node] = []
        self.text = ""

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def text_content(self) -> str:
        return self.text + "".join(child.text_content() for child in self.children)

    def find_all(self, match) -> list["_Node"]:
        found = [self] if match(self) else []
        for child in self.children:
            found.extend(child.find_all(match))
        return found


class _Dom(HTMLParser):
    """The page as a tree, so a test can ask what sits inside which element."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.root = _Node("root", {}, None)
        self._open = [self.root]
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, dict(attrs), self._open[-1])
        self._open[-1].children.append(node)
        if tag not in _VOID:
            self._open.append(node)

    def handle_endtag(self, tag: str) -> None:
        while len(self._open) > 1:
            if self._open.pop().tag == tag:
                return

    def handle_data(self, data: str) -> None:
        self._open[-1].text += data


def test_the_archive_links_the_interest_map_for_a_signed_in_reader_only(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_digest, "INTEREST_MAP_ENABLED", True)
    html = HtmlDigestWriter(tmp_path).render_index(["2026-10-17-morning.html"])

    link = re.search(
        r'<p class="small gated" hidden>[^<]*<a href="/interest">Interest map</a>', html
    )
    assert link is not None
    assert "interest.html" not in html


def test_a_tenants_archive_links_the_interest_map_its_run_wrote(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the hosted Worker the link names the map the tenant's run wrote, at the reader site's
    root, which the probe opens for its signed-in reader as it does on every edition (ADR-0048,
    tests/test_local_pages.py)."""
    monkeypatch.setattr(html_digest, "INTEREST_MAP_ENABLED", True)
    writer = HtmlDigestWriter(tmp_path, interest_path=INTEREST_PAGE, links=READER_SITE_LINKS)

    html = writer.render_index(["2026-10-17-morning.html"])

    link = re.search(
        r'<p class="small gated" hidden>[^<]*<a href="/interest">Interest map</a>', html
    )
    assert link is not None


@pytest.mark.parametrize("links", [html_digest.SITE_LINKS, READER_SITE_LINKS])
def test_with_the_map_off_the_archive_links_no_interest_map(tmp_path, links) -> None:
    """`INTEREST_MAP_ENABLED` is off: no edition's archive leads a reader to the map."""
    writer = HtmlDigestWriter(tmp_path, interest_path=INTEREST_PAGE, links=links)

    html = writer.render_index(["2026-10-17-morning.html"])

    assert f'href="{INTEREST_PAGE}"' not in html
    assert "Interest map" not in html


def test_the_interest_page_is_never_an_issue_row_or_counted(tmp_path) -> None:
    html = HtmlDigestWriter(tmp_path).render_index(["2026-10-17-morning.html", "interest.html"])
    bare = HtmlDigestWriter(tmp_path).render_index(["2026-10-17-morning.html"])

    assert html.count("2026-10-17") == bare.count("2026-10-17")
    assert "1 issue" in html
    assert "2 issue" not in html


# Every token a source name or a host could leak as: each article's source and its host.
_WIRE_SOURCES = ("SRC-WIRE-A", "SRC-WIRE-B", "SRC-WIRE-C", "SRC-LONE", "SRC-HEADLINE")
_WIRE_HOSTS = ("wire-a.example.test", "wire-b.example.test", "wire-c.example.test")


def _member(n: str, source: str, host: str) -> DigestItem:
    return DigestItem(
        title=f"Report {n}",
        summary=f"Excerpt {n}",
        sources=[source],
        urls=[f"https://{host}/{n}"],
        score=7.5,
        passed_through=True,
    )


def _three_layer_issue() -> DigestContent:
    """Two pebbles, a three-article topic, a one-article topic, a headline and a tracked hit."""
    members = [
        _member(n, source, host)
        for n, source, host in zip("abc", _WIRE_SOURCES, _WIRE_HOSTS, strict=False)
    ]
    topic = DigestSection(
        heading="Three reports of one event",
        story_id="2026-10-29-morning-abc",
        tags=["Anthropic"],
        members=members,
        items=[
            DigestItem(
                title="Three reports of one event",
                summary="The model's cluster summary.",
                sources=[m.sources[0] for m in members],
                urls=[m.urls[0] for m in members],
                score=7.5,
            )
        ],
    )
    lone = DigestItem(
        title="One report",
        summary="Its summary.",
        sources=["SRC-LONE"],
        urls=["https://lone.example.test/1"],
        score=6.0,
    )
    return DigestContent(
        date="2026-10-29",
        period="morning",
        sources_processed=4,
        articles_received=8,
        articles_included=8,
        featured_articles=[
            DigestSection(
                heading="Read",
                items=[
                    DigestItem(
                        title="A long read",
                        summary="Why it matters.",
                        sources=["SRC-PEBBLE"],
                        urls=["https://pebble.example.test/read"],
                        score=9.1,
                    )
                ],
            )
        ],
        fan_sections=[
            DigestSection(
                heading="SRC-FAN",
                items=[
                    DigestItem(
                        title="A followed post",
                        summary="",
                        sources=["SRC-FAN"],
                        urls=["https://fan.example.test/post"],
                    )
                ],
            )
        ],
        news_clusters=[
            topic,
            DigestSection(
                heading="One report",
                story_id="2026-10-29-morning-lone",
                items=[lone],
                members=[lone.model_copy(update={"passed_through": True})],
            ),
        ],
        filtered_headlines=[
            DigestItem(
                title="A headline",
                summary="The filter's sentence.",
                sources=["SRC-HEADLINE"],
                urls=["https://headline.example.test/1"],
                score=5.0,
            )
        ],
        tracked_topics=[
            DigestSection(
                heading="Tracked topic",
                items=[
                    DigestItem(
                        title="A tracked hit",
                        summary="",
                        sources=["SRC-TRACKED"],
                        urls=["https://tracked.example.test/hit"],
                    )
                ],
            )
        ],
    )


def _three_layer_dom() -> tuple[str, _Node]:
    html = HtmlDigestWriter(Path("/tmp/html-test")).render(_three_layer_issue())
    return html, _Dom(html).root


def _by_class(root: _Node, name: str) -> list[_Node]:
    return root.find_all(lambda n: name in n.classes)


def _vote_urls(node: _Node) -> list[list[str]]:
    return [json.loads(g.attrs["data-urls"]) for g in _by_class(node, "vote-group")]


def test_every_pebble_sand_and_water_item_has_exactly_one_vote_group() -> None:
    _, root = _three_layer_dom()

    pebbles = _by_class(root, "featured-item")
    sand = _by_class(root, "news-cluster")
    water = _by_class(root, "headline-item")
    assert (len(pebbles), len(sand), len(water)) == (2, 1, 2)
    for item in (*pebbles, *sand, *water):
        assert len(_by_class(item, "vote-group")) == 1, item.text_content()
    # The sand card's vote is repeated in its dialog, for the same topic.
    assert len(_by_class(root, "vote-group")) == 6


STORY_IMAGE = "https://pebble.example.test/read.jpg"


def _pictured_issue() -> DigestContent:
    issue = _three_layer_issue()
    issue.featured_articles[0].items[0].image_url = STORY_IMAGE
    return issue


def test_a_pebble_with_a_picture_opens_with_its_image_box_and_one_without_has_none() -> None:
    root = _Dom(HtmlDigestWriter(Path("/tmp/html-test")).render(_pictured_issue())).root

    pictured, plain = _by_class(root, "featured-item")
    (image,) = _by_class(pictured, "story-image")
    assert pictured.children[0] is image
    assert image.tag == "img"
    assert image.attrs == {
        "class": "story-image",
        "src": STORY_IMAGE,
        "alt": "",
        "loading": "lazy",
        "decoding": "async",
        "referrerpolicy": "no-referrer",
    }
    assert _by_class(plain, "story-image") == []


TOPIC_IMAGE = "https://wire-b.example.test/b.jpg"


def test_a_topic_whose_member_has_a_picture_opens_its_card_with_that_image() -> None:
    issue = _three_layer_issue()
    issue.news_clusters[0].members[1].image_url = TOPIC_IMAGE
    root = _Dom(HtmlDigestWriter(Path("/tmp/html-test")).render(issue)).root

    (sand,) = _by_class(root, "news-cluster")
    (image,) = _by_class(sand, "story-image")
    assert sand.children[0] is image
    assert image.tag == "img"
    assert image.attrs == {
        "class": "story-image",
        "src": TOPIC_IMAGE,
        "alt": "",
        "loading": "lazy",
        "decoding": "async",
        "referrerpolicy": "no-referrer",
    }


def test_a_topic_with_no_pictured_member_has_no_image_box() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    assert _by_class(sand, "story-image") == []
    assert sand.find_all(lambda n: n.tag == "img") == []


def test_no_item_outside_stories_and_topics_shows_a_picture() -> None:
    issue = _pictured_issue()
    for section in (*issue.news_clusters, *issue.tracked_topics):
        for item in section.items:
            item.image_url = STORY_IMAGE
    # A topic of one article is a water row, whose member's picture stays unshown.
    for member in issue.news_clusters[1].members:
        member.image_url = STORY_IMAGE
    for item in issue.filtered_headlines:
        item.image_url = STORY_IMAGE
    root = _Dom(HtmlDigestWriter(Path("/tmp/html-test")).render(issue)).root

    images = root.find_all(lambda n: n.tag == "img")
    assert [image.parent.classes for image in images] == [{"featured-item"}]


def test_every_pebble_sand_and_water_item_carries_its_own_id_for_in_page_links() -> None:
    # The layer script switches to the layer of a `#id` it is sent to (ui-language section 4).
    _, root = _three_layer_dom()

    ids = {
        kind: [n.attrs.get("id") for n in _by_class(root, kind)]
        for kind in ("featured-item", "news-cluster", "headline-item")
    }
    assert ids == {
        "featured-item": ["story-1", "story-2"],
        "news-cluster": ["topic-1"],
        "headline-item": ["headline-1", "headline-2"],
    }
    every_id = [n.attrs["id"] for n in root.find_all(lambda n: "id" in n.attrs)]
    assert len(every_id) == len(set(every_id))


def test_the_layers_are_drawn_by_script_alone_so_without_it_every_layer_shows() -> None:
    # ui-language section 6: without script the three layers show stacked, with no dock,
    # no edge and nothing hidden; the script adds all of it.
    html, _ = _three_layer_dom()
    markup = re.sub(r"<(script|style)>.*?</\1>", "", html, flags=re.DOTALL)

    assert "<script>" in html
    for drawn_by_script in ("layered", "layer-dock", "layer-edge", "read-progress", "layer-in"):
        assert drawn_by_script not in markup
    assert " hidden" not in markup.split("<main>", 1)[1]
    assert _markers(markup) == ["Tracking", "Features", "Topics", "Briefs"]


def test_each_layer_carries_its_fixed_key_and_tracking_carries_none() -> None:
    """The reading report names a layer by its `data-layer` key, never by the translated title."""
    html, root = _three_layer_dom()

    sections = [n for n in root.find_all(lambda n: n.tag == "section")]
    keyed = {n.attrs["data-layer"]: n for n in sections if "data-layer" in n.attrs}
    assert list(keyed) == ["stories", "topics", "glance"]
    assert [bool(_by_class(keyed[key], cls)) for key, cls in _LAYER_GRIDS] == [True, True, True]
    (tracking,) = [
        n for n in sections if "Tracking" in n.text_content() and "data-layer-words" not in n.attrs
    ]
    assert "data-layer" not in tracking.attrs
    assert html.count("data-layer=") == 3


_LAYER_GRIDS = [
    ("stories", "featured-grid"),
    ("topics", "sand-grid"),
    ("glance", "headlines-compact"),
]


def test_the_keys_do_not_follow_the_page_language(tmp_path) -> None:
    issue = _three_layer_issue().model_copy(update={"output_language": "zh-Hant"})

    html = HtmlDigestWriter(tmp_path, language="zh-Hant").render(issue)

    assert re.findall(r' data-layer="([^"]+)"', html) == ["stories", "topics", "glance"]
    assert "Features" not in re.findall(r' data-layer="([^"]+)"', html)


def test_the_reading_script_comes_before_the_layers_script_that_tells_it_of_the_first_layer() -> (
    None
):
    """The layers script shows its first layer as it runs, and the report hears the event only if
    its listener is already there."""
    html, _ = _three_layer_dom()

    assert html.index("// Reading report.") < html.index("// The digest's layers (UI spec")
    assert html.index("document.addEventListener('cyris:layer'") < html.index(
        "document.dispatchEvent(new CustomEvent('cyris:layer'"
    )


def test_tracking_sits_above_the_pebbles_and_lists_links_without_votes() -> None:
    html, root = _three_layer_dom()

    (tracking,) = [
        s
        for s in root.find_all(lambda n: n.tag == "section")
        if "Tracking" in s.text_content() and "A tracked hit" in s.text_content()
    ]
    assert _by_class(tracking, "vote-group") == []
    assert _by_class(tracking, "meta") == []
    assert '<a href="https://tracked.example.test/hit" target="_blank"' in html
    assert "SRC-TRACKED" not in html
    assert _markers(html) == ["Tracking", "Features", "Topics", "Briefs"]


def test_a_sand_vote_is_cast_for_every_member_url_under_its_story_id() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    (group,) = _by_class(sand, "vote-group")
    assert json.loads(group.attrs["data-urls"]) == [
        f"https://{host}/{n}" for n, host in zip("abc", _WIRE_HOSTS, strict=True)
    ]
    assert group.attrs["data-story-id"] == "2026-10-29-morning-abc"
    # The dialog's vote is the card's: the same topic, over the same urls.
    (repeated,) = _by_class(_dialog_of(root, sand), "vote-group")
    assert repeated.attrs == group.attrs


def test_a_one_article_topic_is_a_row_that_keeps_its_story_id() -> None:
    _, root = _three_layer_dom()

    lone, headline = _by_class(root, "headline-item")
    (group,) = _by_class(lone, "vote-group")
    assert group.attrs["data-story-id"] == "2026-10-29-morning-lone"
    assert "data-story-id" not in _by_class(headline, "vote-group")[0].attrs


def _dialog_of(root: _Node, card: _Node) -> _Node:
    """The topic dialog a sand card's heading button opens, by its `commandfor`."""
    (button,) = _by_class(card, "topic-open")
    (dialog,) = root.find_all(lambda n: n.attrs.get("id") == button.attrs["commandfor"])
    return dialog


def test_the_topic_dialog_lists_each_member_title_link_source_and_excerpt() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    dialog = _dialog_of(root, sand)
    rows = _by_class(dialog, "topic-member")
    links = [
        (a.text_content(), a.attrs["href"])
        for row in rows
        for a in row.find_all(lambda n: n.tag == "a")
    ]
    assert links == [
        (f"Report {n}", f"https://{host}/{n}") for n, host in zip("abc", _WIRE_HOSTS, strict=True)
    ]
    assert [_by_class(row, "label")[0].text_content() for row in rows] == list(_WIRE_SOURCES[:3])
    assert [_by_class(row, "topic-member-excerpt")[0].text_content() for row in rows] == [
        f"Excerpt {n}" for n in "abc"
    ]
    # The members are the sources' own text (spec section 1, principle 7).
    (members,) = _by_class(dialog, "topic-members")
    assert members.attrs["lang"] == ""


def test_the_topic_dialog_shows_the_cards_heading_line_and_count() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    dialog = _dialog_of(root, sand)
    assert dialog.tag == "dialog"
    assert "topic-dialog" in dialog.classes
    (title,) = _by_class(dialog, "topic-dialog-title")
    assert dialog.attrs["aria-labelledby"] == title.attrs["id"]
    assert title.text_content() == "Three reports of one event"
    (line,) = _by_class(dialog, "topic-dialog-line")
    assert (line.text_content(), line.attrs["lang"]) == ("Excerpt a", "")
    (meta,) = _by_class(dialog, "meta")
    assert meta.children[0].text_content() == "3 articles"
    assert meta.children[0].attrs["lang"] == "en"
    (close,) = _by_class(dialog, "topic-dialog-close")
    assert close.text_content() == "Close"
    # Without script the browser's own command closes it, where the browser has one.
    assert (close.attrs["commandfor"], close.attrs["command"]) == (dialog.attrs["id"], "close")


def test_the_sand_heading_is_a_button_that_opens_its_dialog() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    (h3,) = sand.find_all(lambda n: n.tag == "h3")
    (button,) = h3.children
    assert button.tag == "button"
    assert button.attrs["type"] == "button"
    assert "topic-open" in button.classes
    assert button.text_content() == "Three reports of one event"
    assert (button.attrs["aria-haspopup"], button.attrs["command"]) == ("dialog", "show-modal")
    assert _dialog_of(root, sand).attrs["id"] == "topic-1-dialog"


def test_a_sand_card_has_no_fold_and_its_meta_row_holds_only_the_vote() -> None:
    html, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    assert sand.find_all(lambda n: n.tag in ("details", "summary")) == []
    assert "src-fold" not in html
    (meta,) = _by_class(sand, "meta")
    assert [child.classes for child in meta.children] == [{"vote-group"}]
    assert "articles" not in sand.text_content()


def test_a_member_with_no_stored_excerpt_has_no_excerpt_line() -> None:
    issue = _three_layer_issue()
    issue.news_clusters[0].members[1].summary = ""
    root = _Dom(HtmlDigestWriter(Path("/tmp/html-test")).render(issue)).root

    rows = _by_class(root, "topic-member")
    assert [len(_by_class(row, "topic-member-excerpt")) for row in rows] == [1, 0, 1]


def test_the_sand_line_is_its_first_members_excerpt_and_says_it_is_untranslated() -> None:
    html, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    (line,) = [p for p in sand.children if "summary" in p.classes]
    assert (line.text_content(), line.attrs["lang"]) == ("Excerpt a", "")
    assert "The model's cluster summary." not in html


def test_an_unopened_topic_card_cuts_its_line_at_80_characters_and_the_dialog_keeps_it_whole() -> (
    None
):
    line = "".join(f"w{n:03d} " for n in range(30)).rstrip()
    issue = _three_layer_issue()
    topic = issue.news_clusters[0]
    first, *rest = topic.members
    topic.members = [first.model_copy(update={"summary": line}), *rest]
    assert len(line) > 80
    html = HtmlDigestWriter(Path("/tmp/html-test")).render(issue)
    root = _Dom(html).root

    (sand,) = _by_class(root, "news-cluster")
    (card_line,) = [p for p in sand.children if "summary" in p.classes]
    assert card_line.text_content() == line[:80].rstrip() + "…"
    dialog = _dialog_of(root, sand)
    (dialog_line,) = _by_class(dialog, "topic-dialog-line")
    assert dialog_line.text_content() == line
    first_row, *_ = _by_class(dialog, "topic-member")
    assert _by_class(first_row, "topic-member-excerpt")[0].text_content() == line


def test_a_topic_card_whose_line_fits_in_80_characters_shows_it_without_an_ellipsis() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    (card_line,) = [p for p in sand.children if "summary" in p.classes]
    assert card_line.text_content() == "Excerpt a"


def test_no_source_name_or_host_shows_outside_the_topic_dialog_but_a_pebbles_source() -> None:
    html, _ = _three_layer_dom()
    main = _body(html)
    outside = re.sub(r"<dialog\b.*?</dialog>", "", main, flags=re.DOTALL)
    # Hosts are allowed inside an href or a vote's data, never as text.
    text = re.sub(r"<[^>]*>", " ", outside)

    for token in (*_WIRE_SOURCES, *_WIRE_HOSTS, "lone.example.test", "headline.example.test"):
        assert token not in text, token
    for source in ("SRC-PEBBLE", "SRC-FAN"):
        assert f'<span class="source-tag">{source}</span>' in outside


def test_no_item_shows_a_score_pill() -> None:
    html, _ = _three_layer_dom()

    assert "pill score" not in _body(html)
    for score in ("9.1", "7.5", "6.0", "5.0"):
        assert score not in re.sub(r"<[^>]*>", " ", _body(html))


def test_a_topic_shows_its_tags_on_their_own_row_above_its_vote() -> None:
    _, root = _three_layer_dom()

    (sand,) = _by_class(root, "news-cluster")
    (tags,) = _by_class(sand, "tags")
    (meta,) = _by_class(sand, "meta")
    assert [p.text_content() for p in _by_class(tags, "pill")] == ["Anthropic"]
    assert not _by_class(meta, "pill")
    assert tags.parent is meta.parent


def test_a_low_score_read_item_is_an_untranslated_pebble_and_a_wire_row_keeps_the_language(
    tmp_path,
):
    content = _content(
        "2026-04-15",
        "morning",
        output_language="en",
        attention_sections=[DigestSection(heading="Radar", items=_items("Radar item"))],
        filtered_headlines=_items("Wire item"),
    )

    root = _Dom(HtmlDigestWriter(tmp_path).render(content)).root

    (radar,) = _by_class(root, "featured-item")
    (wire,) = _by_class(root, "headline-item")
    assert "Radar item" in radar.text_content() and radar.attrs["lang"] == ""
    assert "lang" not in wire.attrs
    assert wire.parent.attrs["lang"] == "en"


def test_a_legacy_cluster_stored_without_members_renders_as_sand_and_votes_on_its_urls(tmp_path):
    content = _layers_issue()
    root = _Dom(HtmlDigestWriter(tmp_path).render(content)).root

    (sand,) = _by_class(root, "news-cluster")
    assert "Health cluster" in sand.text_content()
    assert "Cluster summary." in sand.text_content()
    assert _vote_urls(sand) == [["https://a.test/health", "https://b.test/health"]]
    dialog = _dialog_of(root, sand)
    assert [a.text_content() for a in dialog.find_all(lambda n: n.tag == "a")] == ["A", "B"]
    # A member built from a link has no excerpt of its own.
    assert _by_class(dialog, "topic-member-excerpt") == []


def _two_source_issue() -> DigestContent:
    items = [
        DigestItem(title=f"From {name}", summary="s", sources=[name], urls=[f"newsletter:{n}"])
        for n, name in enumerate(["writer@new.example", "Ordinary"])
    ]
    return DigestContent(
        date="2026-11-26",
        period="morning",
        sources_processed=2,
        articles_received=2,
        articles_included=2,
        usage=UsageStats(),
        fan_sections=[DigestSection(heading="Fan", items=items)],
    )


def _held(**reviews: str | None) -> dict[str, SourceConfig]:
    return {
        name.replace("_at_", "@").replace("_", "."): SourceConfig(
            name=name.replace("_at_", "@").replace("_", "."), review=review
        )
        for name, review in reviews.items()
    }


def _source_marks(html: str) -> list[tuple[str, str, str, str]]:
    """Each source mark: its source, review, item count and text."""
    return re.findall(
        r'<span class="pill source-mark" data-source="([^"]+)" data-review="([^"]+)"'
        r' data-items="([^"]+)" lang="en">([^<]+)</span>',
        html,
    )


def test_a_card_whose_source_has_a_review_is_marked_with_it_and_its_item_count(tmp_path):
    held = _held(writer_at_new_example="new", Ordinary=None)
    html = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(_two_source_issue())

    assert _source_marks(html) == [
        ("writer@new.example", "new", "1 item from it in this issue", "New source")
    ]
    assert html.count('<dialog class="source-dialog" id="source-dialog"') == 1
    held.update(_held(writer_at_new_example="declined"))
    stopped = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(_two_source_issue())
    assert _source_marks(stopped) == [
        ("writer@new.example", "declined", "1 item from it in this issue", "Stopped")
    ]


def test_a_marks_count_is_every_item_of_the_issue_that_names_its_source(tmp_path):
    content = _two_source_issue()
    first = content.fan_sections[0].items[0]
    content.fan_sections[0].items.append(
        first.model_copy(update={"title": "Again", "urls": ["newsletter:9"]})
    )
    held = _held(writer_at_new_example="new")
    html = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(content)

    assert {count for _, _, count, _ in _source_marks(html)} == {"2 items from it in this issue"}


def test_the_mark_is_what_the_store_holds_at_each_render(tmp_path):
    held = _held(writer_at_new_example="new", Ordinary=None)
    writer = HtmlDigestWriter(tmp_path, list_sources=lambda: held)
    first = writer.render(_two_source_issue())
    held.update(_held(writer_at_new_example="kept"))
    kept = writer.render(_two_source_issue())

    assert len(_source_marks(first)) == 1
    assert _source_marks(kept) == []
    assert 'id="source-dialog"' not in kept


def test_a_mark_whose_items_all_arrived_forwarded_says_so_in_its_dialog(tmp_path):
    held = _held(writer_at_new_example="new", Ordinary="new")
    content = _two_source_issue()
    first = content.fan_sections[0].items[0]
    content.fan_sections[0].items.append(
        first.model_copy(update={"title": "Again", "urls": ["newsletter:9"]})
    )
    forwarded = {"newsletter:0", "newsletter:9", "newsletter:1x"}
    html = HtmlDigestWriter(
        tmp_path, list_sources=lambda: held, forwarded_urls=lambda: forwarded
    ).render(content)
    one_direct = HtmlDigestWriter(
        tmp_path, list_sources=lambda: held, forwarded_urls=lambda: {"newsletter:0"}
    ).render(content)

    assert re.findall(r'data-source="([^"]+)"[^>]* data-forwarded', html) == [
        "writer@new.example",
        "writer@new.example",
    ]
    assert "data-forwarded" not in one_direct
    assert "Its mail in this issue arrived forwarded from your own address." in html
    assert "'forwarded' in mark.dataset" in html


def test_a_render_told_of_no_forwards_marks_none(tmp_path):
    held = _held(writer_at_new_example="new")
    html = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(_two_source_issue())

    assert len(_source_marks(html)) == 1
    assert "data-forwarded" not in html


def test_no_card_is_marked_when_the_sources_cannot_be_read(tmp_path):
    def broken() -> dict[str, SourceConfig]:
        raise RuntimeError("store down")

    html = HtmlDigestWriter(tmp_path, list_sources=broken).render(_two_source_issue())

    assert _source_marks(html) == []
    assert 'id="source-dialog"' not in html
    assert "From writer@new.example" in html


def test_a_decision_goes_through_the_vote_door_and_never_the_settings_server(tmp_path):
    held = _held(writer_at_new_example="new")
    html = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(_two_source_issue())
    decision = html[html.index("async function sendDecision(name, decision)") :]

    assert "/api/sources" not in html
    assert decision.index("fetch('/api/vote'") < decision.index(
        "JSON.stringify({ source: name, decision: decision })"
    )
    assert "'X-Cyris-Vote': voteToken()" in decision[: decision.index("signal:")]


def test_the_marks_open_only_where_the_probe_opens_the_votes(tmp_path):
    held = _held(writer_at_new_example="new")
    html = HtmlDigestWriter(tmp_path, list_sources=lambda: held).render(_two_source_issue())
    probe = html[html.index("// Capability probe") :]

    assert probe.index("data.votes === false") < probe.index("new CustomEvent('cyris:signed-in'")
    assert "document.addEventListener('cyris:signed-in'" in html
    # Rendered as a plain tag: only the signed-in event makes it a button.
    assert '<button type="button" class="pill source-mark"' not in html


def test_only_the_digest_page_carries_the_reading_script(tmp_path):
    """The reading report is an issue page's: not the raw page's, the archive's or an email's.

    Whether it does anything is the page's <meta name="cyris-view"> a hosted Worker puts there
    (workers/app/test/reading_script.test.js runs the script itself); a page rendered here has none.
    """
    writer = HtmlDigestWriter(tmp_path)
    content = _issue()

    digest = writer.render(content)

    assert "navigator.sendBeacon('/api/read'" in digest
    assert '<meta name="cyris-view" content=' not in digest
    assert "navigator.sendBeacon" not in writer.render_raw("2026-04-15", "evening", [], "en")
    assert "navigator.sendBeacon" not in writer.render_index([])
