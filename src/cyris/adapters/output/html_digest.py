"""HTML digest output writer for newspaper-style rendering."""

import functools
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from cyris.domain.interest_graph import InterestGraph
from cyris.domain.layers import Layers, layer_by_lane
from cyris.domain.models import (
    AI_OFF,
    SOURCE_REVIEW_KEPT,
    DigestContent,
    DigestItem,
    DigestSection,
    SourceConfig,
    StoredArticle,
)
from cyris.i18n import issue_day, issue_hour, issue_name, resolve, translator
from cyris.service_layer.degrade import cut
from cyris.service_layer.schedule import PERIOD_ORDER

logger = logging.getLogger(__name__)

# grade A: the upstream project, not this deployment: a fork's pages still credit it, so
# no setting changes it.
PROJECT_URL = "https://readcyris.com/"
# Whether a reader can reach the interest map at all: the `ui` container's `/interest`, the
# archive's Interest link, and the page a hosted tenant's run writes. Off, a run takes down the
# page an earlier hosted run wrote; the renderer and its scripts stay, to be turned back on.
# grade A: the owner took the map down unfinished, to finish later (owner, 2026-11-30).
INTEREST_MAP_ENABLED = False
# The interest map's drawing box, which the page's script lays the map out in.
# grade A: the SVG scales to the page width, so these only set the layout's proportions.
INTEREST_MAP_WIDTH = 480
INTEREST_MAP_HEIGHT = 360
# The interest map's scripts, in the order the page runs them: the vendored d3-force, the layout
# it drives, and the drawing. The page inlines them, since the hosted page's policy runs inline
# script only.
INTEREST_SCRIPTS = (
    Path(__file__).parent / "vendor" / "d3-force.js",
    Path(__file__).parent / "scripts" / "interest_layout.js",
    Path(__file__).parent / "scripts" / "interest_map.js",
)
# How much of a topic's line its unopened card shows; the dialog shows all of it.
# grade A: the owner set the rule in characters, so no CSS line clamp stands in for it
# (2026-11-17).
CARD_LINE_CHARS = 80
# Where the Settings link of a page on a deployment's own host leads: the local server's and the
# app Worker's `/settings`. A hosted tenant's pages name the tenant's own instead.
SETTINGS_PATH = "/settings"
# Where the archive's Interest link leads on a deployment's own host: the `ui` container's
# `/interest`. A hosted tenant's archive names the page its run writes instead (ADR-0048).
INTEREST_PATH = "/interest"
# A copy of website/assets/favicon.svg, because the image ships `src/` only.
# grade A: the upstream project's icon, which a fork's pages still carry.
FAVICON = Path(__file__).parent / "favicon.svg"
# The two faces and the stylesheet that declares them; `TriageServer` serves them as /static/fonts/.
FONTS = Path(__file__).parents[2] / "entrypoints" / "static" / "fonts"
FONT_FILES = (FONTS / "Geist-Variable.woff2", FONTS / "GeistMono-Variable.woff2")
TEMPLATES = Path(__file__).parent / "templates"
# ui-language.md §2's palettes: every page's head script names them (_theme_script.html.j2), and the
# settings page draws each one's swatch from its colours.
PALETTES: dict[str, dict[str, str]] = json.loads(
    (Path(__file__).parent / "palettes.json").read_text(encoding="utf-8")
)


def _hostname(url: str) -> str:
    """Return a URL's hostname for a compact source-link label."""
    return urlsplit(url).hostname or url


# A BCP 47 tag's shape: a two- or three-letter language, then hyphenated subtags. A plain
# language name, which an older `[digest] output_language` may still hold, never matches.
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*")


def _href(url: str) -> str | None:
    return url if url.startswith(("http://", "https://")) else None


def _html_lang(value: str) -> str:
    """`value` as a `lang` attribute: the tag itself, or "" (HTML's unknown) for anything else."""
    return value if value and _LANGUAGE_TAG.fullmatch(value) else ""


@functools.cache
def _font_faces(directory: str) -> Markup:
    css = (FONTS / "fonts.css").read_text(encoding="utf-8")
    return Markup(css[css.index("@font-face") :].replace("/static/fonts/", directory))


@functools.cache
def _interest_scripts() -> tuple[Markup, ...]:
    scripts = tuple(path.read_text(encoding="utf-8") for path in INTEREST_SCRIPTS)
    # An inlined script would end at its first `</script`, in any letter case.
    if any("</script" in script.lower() for script in scripts):
        raise ValueError("an interest map script cannot be inlined: it holds </script")
    return tuple(Markup(script) for script in scripts)


def issue_language(content: DigestContent, current: str) -> str:
    """The language an issue's own pages are worded in: its stored one, else the current setting."""
    return content.output_language or current


@functools.cache
def _environment(tag: str, search_path: tuple[Path, ...]) -> Environment:
    env = Environment(
        loader=FileSystemLoader([*search_path, TEMPLATES]),
        # default=True matters: select_autoescape matches on the template's own
        # extension, and these are named *.html.j2, so the .j2 suffix left every
        # template unescaped — feed-controlled titles and URLs went out raw.
        autoescape=select_autoescape(["html", "xml"], default=True),
    )
    env.filters["hostname"] = _hostname
    env.filters["card_line"] = functools.partial(cut, length=CARD_LINE_CHARS)
    # `is web_link`: a URL a page may put in an href. A feed or a mail names any scheme, and a
    # `javascript:` link would run on the page; a synthetic `newsletter:` URL links nowhere.
    env.tests["web_link"] = lambda url: _href(str(url)) is not None
    env.globals["project_url"] = PROJECT_URL
    env.globals["t"] = translator(tag)
    # An issue is named by its run's start, never by its period, which stays in file names
    # and links only.
    env.globals["issue_day"] = functools.partial(issue_day, env.globals["t"])
    env.globals["issue_hour"] = functools.partial(issue_hour, env.globals["t"])
    env.globals["issue_name"] = functools.partial(issue_name, env.globals["t"])
    env.globals["ui_lang"] = tag
    # A page rendered with `links` of its own links its site by those instead (`SiteLinks`).
    env.globals["links"] = SITE_LINKS
    env.globals["palettes"] = PALETTES
    return env


def environment(language: str, *search_path: Path) -> Environment:
    """The one Jinja environment for pages worded in `language`, its `t` bound to that catalog.

    Cached by the catalog `language` resolves to, not the raw tag. `search_path` is read before
    this module's templates, which is how the container pages reach the site bar partial.
    """
    return _environment(resolve(language), search_path)


def theme_script() -> str:
    """Every page's head script, `<script>…</script>`: the one each template includes, for a page
    the hosted Worker writes itself (scripts/build_shared_settings.py, ADR-0114); no words."""
    return environment("en").get_template("_theme_script.html.j2").render().strip()


@dataclass(frozen=True)
class Story:
    """One story card: a single article, or the Top story's group under its one summary.

    The LLM writes a single summary for a whole group, and every item carries a copy,
    so a group rendered item by item printed that summary once per article. A group
    is one card instead, titled by its heading, with each article listed beneath it.
    """

    title: str
    summary: str
    members: tuple[DigestItem, ...]

    @property
    def grouped(self) -> bool:
        return len(self.members) > 1

    @property
    def link(self) -> str | None:
        return None if self.grouped else self.members[0].link

    @property
    def passed_through(self) -> bool:
        return not self.grouped and self.members[0].passed_through

    @property
    def score(self) -> float | None:
        return max((m.score for m in self.members if m.score is not None), default=None)

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(s for m in self.members for s in m.sources))

    @property
    def urls(self) -> list[str]:
        return [u for m in self.members for u in m.urls]

    @property
    def ref_urls(self) -> list[str]:
        return [] if self.grouped else self.members[0].ref_urls


def _stories(section: DigestSection) -> list[Story]:
    if section.summary is not None and len(section.items) > 1:
        return [Story(section.heading, section.summary, tuple(section.items))]
    return [Story(item.title, item.summary, (item,)) for item in section.items]


def _features(content: DigestContent) -> list[Story]:
    """The issue's summarized stories in reading order; the first is its Top story.

    `layer_by_score` puts the Top story first and every Features card after it as
    one article. Only the first section may become a group: any later one is drawn
    as its articles, each under its own summary, so a group summary never reaches a
    Features card. The archive's headline card takes its title from the first.
    """
    sections = [*content.featured_articles, *content.thematic_summaries]
    if not sections:
        return []
    first, *rest = sections
    return [*_stories(first), *(Story(i.title, i.summary, (i,)) for s in rest for i in s.items)]


@dataclass(frozen=True)
class HeadlineCard:
    """What the archive's headline card says beyond its issue's date and period.

    None is absent, as in the history rows; a count of 0 is a count and shows.
    The lead and the topics each carry their own `lang`: a single lead is an
    article's title, its own or the
    summarize step's translation, while a group's heading and the topics are model-written.
    """

    lead: str | None = None
    count: int | None = None
    topics: str | None = None
    lead_lang: str = ""
    topics_lang: str = ""


class SiteLinks:
    """Where a page links the pages of its own site: an issue, its raw page, the archive, the icon.

    These are the file names themselves, relative, as a Pages site and a local archive serve
    them, and a mail's absolute links built on them. A hosted tenant's site is served at the root
    of the reader host under other names (`hosted_pages.ReaderSiteLinks`, ADR-0029); the files
    are stored under these names in either edition.
    """

    archive = "index.html"
    favicon = "favicon.svg"
    # Not `/static/fonts/`: the app Worker sends `/static/` to the container, which no page view
    # may wake, so a Pages site carries its own copy here, and the local server answers it too.
    fonts = "fonts/"

    def font_faces(self) -> Markup:
        """The `@font-face` rules of a page, from this site's own fonts."""
        return _font_faces(self.fonts)

    def assets(self) -> dict[str, bytes]:
        """Files every deployment of the site carries beside its pages, by file name."""
        published = {FAVICON.name: FAVICON, **{f"{self.fonts}{f.name}": f for f in FONT_FILES}}
        return {name: path.read_bytes() for name, path in published.items()}

    def issue(self, date: str, period: str) -> str:
        return HtmlDigestWriter.digest_filename(date, period)

    def raw(self, date: str, period: str) -> str:
        return HtmlDigestWriter.raw_filename(date, period)

    def archive_url(self, site: str) -> str:
        """The archive of `site`, absolute: its root, or its `index.html` when `site` has a path.

        A site at a host's root keeps `/`, the address a self-hosted mail has always linked.
        """
        return f"{site}/index.html" if urlsplit(site).path else f"{site}/"

    def raw_url(self, site: str, date: str, period: str) -> str:
        """An issue's raw page in `site`, absolute, at the clean URL Pages serves it at."""
        return f"{site}/{self.raw(date, period).removesuffix('.html')}"


# The links of every page that names no others: the settings, labels and onboarding pages a
# deployment's own server renders, and any page rendered with none named.
SITE_LINKS = SiteLinks()


class HtmlDigestWriter:
    """Renders DigestContent as a newspaper-style HTML page."""

    @staticmethod
    def digest_filename(date: str, period: str) -> str:
        """The digest page's file name; its extensionless form is the issue's URL."""
        return f"{date}-{period}.html"

    @staticmethod
    def raw_filename(date: str, period: str) -> str:
        """The raw page's file name; the archive links to it only under this name."""
        return f"{date}-{period}-raw.html"

    def __init__(
        self,
        output_dir: Path,
        language: str = "",
        interface_language: str = "",
        starts: Callable[[], Mapping[tuple[str, str], datetime]] | None = None,
        settings_path: str = SETTINGS_PATH,
        interest_path: str = INTEREST_PATH,
        links: SiteLinks = SITE_LINKS,
        list_sources: Callable[[], Mapping[str, SourceConfig]] | None = None,
        forwarded_urls: Callable[[], Collection[str]] | None = None,
        hosted: bool = False,
    ):
        """Initialize writer with output directory.

        The promote Worker's URL and bearer used to be constructor arguments,
        rendered into the page so a reader's browser could call the Worker
        directly. The private-votes change moved the vote to the app
        Worker's `POST /api/vote`, which attaches the token server-side, and the
        buttons now gate on probing that route rather than on anything the
        renderer knows. Both arguments outlived their last read by four days.

        Args:
            output_dir: Directory to write HTML digests
            language: The current `digest.output_language`: an issue stored with none is
                worded in it
            interface_language: The interface language, which words the archive and the
                interest page (ADR-0102); "" is `language`
            starts: Reads each stored issue's `started_at`; `write_index` names the
                archive's rows by it
            settings_path: Where every page's Settings link leads: `/settings` on a
                deployment's own host, and the shared settings page at the hosted Worker's
                reader site's root (`hosted_pages.SETTINGS_PAGE`, ADR-0040, ADR-0029)
            interest_path: Where the archive's Interest link leads: `/interest` on a
                deployment's own host, and the interest page a hosted tenant's run writes, at the
                reader site's root (`hosted_pages.INTEREST_PAGE`, ADR-0048, ADR-0029)
            links: Where every page links an issue, its raw page, the archive and the icon: the
                file names on a deployment's own site, a hosted tenant's reader URLs on the
                hosted Worker (`hosted_pages.ReaderSiteLinks`, ADR-0029)
            list_sources: Reads the sources as the store holds them at render time, so a card
                whose source cyris made and the reader has not decided on is marked new, and
                one whose source the reader stopped is marked stopped, a source made this very
                run included; a page's probe corrects a mark a later decision outdated. None
                marks nothing
            forwarded_urls: The URL of each article this run read from a forward the reader
                sent from their own address, so a mark whose items all came that way says its
                mail arrives by forwarding. None, as on a rerender, says it of none
            hosted: Whether this is a hosted tenant's site, whose reader neither chooses a provider
                nor sets a key, so a degraded issue's notice does not send them to Settings
                (ADR-0081)
        """
        self.output_dir = Path(output_dir)
        self.language = language
        # The explicit interface language, or "": an unset one words each issue's pages in that
        # issue's own language, as before (ADR-0102).
        self.interface_setting = interface_language
        self.interface_language = interface_language or language
        self.starts = starts
        self.settings_path = settings_path
        self.interest_path = interest_path
        self.links = links
        self.list_sources = list_sources
        self.forwarded_urls = forwarded_urls
        self.hosted = hosted

    def _source_marks(self, layers: Layers) -> dict[str, tuple[str, int, bool]]:
        """Each story card's source with a review to show, by name: the review, its item count,
        and whether each of those items arrived as a forward from the reader's own address. A
        kept source is an ordinary one, so it carries no mark.

        The count is every item of this issue the source is named on, in any layer, which the
        mark's dialog states. Nothing is marked when the sources cannot be read: the mark is an
        annotation, never the page.
        """
        if self.list_sources is None:
            return {}
        try:
            listed = self.list_sources()
        except Exception:  # noqa: BLE001 - the mark is an annotation, never the page
            logger.warning("Could not read the sources to mark new ones", exc_info=True)
            return {}
        items = [
            *(p.item for p in layers.pebbles),
            *(m for s in layers.sand for m in s.members),
            *(w.item for w in layers.water),
        ]
        named = Counter(name for item in items for name in set(item.sources))
        forwarded_urls = set(self.forwarded_urls()) if self.forwarded_urls else set()
        relayed = Counter(
            name
            for item in items
            if forwarded_urls.intersection(item.urls)
            for name in set(item.sources)
        )
        carded = {name for p in layers.pebbles for name in p.item.sources}
        return {
            name: (source.review, named[name], relayed[name] == named[name])
            for name, source in listed.items()
            if name in carded and source.review not in (None, SOURCE_REVIEW_KEPT)
        }

    @property
    def env(self) -> Environment:
        """The environment of the pages about the deployment, worded in the interface language."""
        return environment(self.interface_language)

    def site_assets(self) -> dict[str, bytes]:
        """Files every deployment of the site carries beside its pages, by file name."""
        return self.links.assets()

    def render(self, content: DigestContent, raw_page: bool = False, degraded: bool = False) -> str:
        """Transform DigestContent into complete HTML document.

        Args:
            content: Digest content to render
            raw_page: Whether this issue's raw page is emitted; only then does the
                issue bar link to it
            degraded: Whether the run wanted an LLM and could not use one
                (`is_degraded_run`); the body then opens with a warn notice

        Returns:
            Complete HTML string with inline styles

        Raises:
            jinja2.TemplateNotFound: If template is missing
        """
        template = environment(
            self.interface_setting or issue_language(content, self.language)
        ).get_template("digest.html.j2")
        layers = layer_by_lane(content)
        # The issue's own record, so a re-render in a later month says what the run did.
        ai_paused = content.ai_paused is not None

        return template.render(
            settings_path=self.settings_path,
            links=self.links,
            date=content.date,
            period=content.period,
            # The receipt the publish step's live check reads back (`publish._page_is_live`).
            slug=Path(self.digest_filename(content.date, content.period)).stem,
            started_at=content.started_at,
            sources_processed=content.sources_processed,
            articles_received=content.articles_received,
            articles_included=content.articles_included,
            triage_pending_count=content.triage_pending_count,
            usage=content.usage,
            layers=layers,
            raw_page=raw_page,
            degraded=degraded,
            hosted=self.hosted,
            ai_paused=ai_paused,
            ai_off=content.ai_paused == AI_OFF,
            content_lang=_html_lang(content.output_language),
            source_marks=self._source_marks(layers),
        )

    def write(
        self,
        content: DigestContent,
        dry_run: bool = False,
        raw_page: bool = False,
        degraded: bool = False,
    ) -> Path:
        """Persist rendered HTML to disk and regenerate index.

        Args:
            content: Digest content to write
            dry_run: If True, print to stdout instead of writing
            raw_page: Whether this issue's raw page was written
            degraded: Passed through to `render`

        Returns:
            Path to written file (or would-be path in dry_run mode)

        Raises:
            OSError: If output directory cannot be created
        """
        html = self.render(content, raw_page=raw_page, degraded=degraded)
        file_path = self.output_dir / self.digest_filename(content.date, content.period)

        if dry_run:
            print(html)
            return file_path

        self.output_dir.mkdir(parents=True, exist_ok=True)

        file_path.write_text(html, encoding="utf-8")

        self.write_index(self.output_dir, content=content)
        for name, data in self.site_assets().items():
            asset = self.output_dir / name
            asset.parent.mkdir(exist_ok=True)
            asset.write_bytes(data)

        return file_path

    def render_index(
        self,
        filenames: list[str],
        *,
        content: DigestContent | None = None,
        counts: Mapping[tuple[str, str], int] | None = None,
        starts: Mapping[tuple[str, str], datetime] | None = None,
        period_order: Sequence[str] = PERIOD_ORDER,
    ) -> str:
        """The archive page, from the list of files the site is made of.

        Takes names rather than a directory because the archive no longer has to
        be a directory: with the site published from a manifest, the list comes
        from D1. `write_index` keeps the directory-scanning behaviour for the
        unconfigured local case.

        A day's issues follow `period_order`, the order the schedule fires them
        in, latest first; a label outside it sorts below the known ones of its day.

        The headline card is `content`'s issue when it is listed, so a run's own
        archive leads with it; otherwise the first issue. The rest go in month panels,
        each row showing its article count when `counts` has one for it.

        Each issue is named by its run's start from `starts`, `content`'s own for its
        issue, and by its date alone when neither has one.
        """
        template = self.env.get_template("index.html.j2")

        digest_pattern = re.compile(r"(\d{4}-\d{2}-\d{2})-(.+)\.html$")
        present = set(filenames)
        digests = []
        for name in filenames:
            if name.endswith("-raw.html"):
                continue
            match = digest_pattern.match(name)
            if match:
                date, period = match.groups()
                raw = self.raw_filename(date, period)
                digests.append(
                    {
                        "date": date,
                        "period": period,
                        "started_at": (starts or {}).get((date, period)),
                        "filename": name,
                        # Only an issue whose raw page exists links to it: no dead entries.
                        "raw_filename": raw if raw in present else None,
                    }
                )

        rank = {period: i for i, period in enumerate(period_order)}
        digests.sort(
            key=lambda d: (d["date"], rank.get(d["period"], -1), d["period"]), reverse=True
        )

        latest = digests[0] if digests else None
        card = HeadlineCard()
        if content is not None:
            this_run = self.digest_filename(content.date, content.period)
            listed = next((d for d in digests if d["filename"] == this_run), None)
            if listed is not None:
                # What the card says beyond date and period is known only for the
                # issue this run is rendering, and only from memory.
                latest = listed
                latest["started_at"] = content.started_at
                features = _features(content)
                # A cluster's members are its URLs: one item can hold a whole story.
                largest = sorted(
                    content.news_clusters,
                    key=lambda section: -sum(len(item.urls) for item in section.items),
                )
                content_lang = _html_lang(content.output_language)
                card = HeadlineCard(
                    lead=(features[0].title or None) if features else None,
                    count=content.articles_included,
                    topics=" · ".join(section.heading for section in largest[:2]) or None,
                    lead_lang=content_lang if features and features[0].grouped else "",
                    topics_lang=content_lang,
                )

        months: dict[str, list[dict]] = {}
        for digest in digests:
            if digest is not latest:
                rows = months.setdefault(digest["date"][:7], [])
                # Label-independent: whatever a day's periods are called, and however
                # many there are, its second row onward says it continues the day.
                digest["same_day"] = bool(rows) and rows[-1]["date"] == digest["date"]
                digest["count"] = (counts or {}).get((digest["date"], digest["period"]))
                rows.append(digest)

        return template.render(
            settings_path=self.settings_path,
            links=self.links,
            interest_path=self.interest_path if INTEREST_MAP_ENABLED else None,
            digests=digests,
            latest=latest,
            card=card,
            months=[{"month": month, "issues": issues} for month, issues in months.items()],
        )

    def write_index(self, digest_dir: Path, content: DigestContent | None = None) -> Path:
        """Persist the index page to disk.

        Args:
            digest_dir: Directory to write index.html
            content: This run's digest, so the headline card leads with it

        Returns:
            Path to written index.html
        """
        names = [p.name for p in digest_dir.iterdir() if p.is_file()] if digest_dir.exists() else []
        starts = {}
        if self.starts is not None:
            # A failed read costs the rows their times, never the index its issues.
            try:
                starts = self.starts()
            except Exception as e:
                logger.error("Failed to read the archive's issue starts: %s", e)
        html = self.render_index(names, content=content, starts=starts)
        index_path = digest_dir / "index.html"

        digest_dir.mkdir(parents=True, exist_ok=True)

        index_path.write_text(html, encoding="utf-8")
        return index_path

    def write_raw(
        self,
        date: str,
        period: str,
        articles: list[StoredArticle],
        language: str,
        *,
        started_at: datetime | None = None,
    ) -> Path:
        """Render this run's judged and still-pending articles, grouped by source.

        Args:
            date: Digest date (``YYYY-MM-DD``).
            period: Digest period (``morning``/``evening``).
            articles: What this run judged, plus whatever is still pending. Rows an
                earlier run in the overlapping window judged are the caller's to drop.
            language: The issue's `output_language`, passed to `render_raw`.
            started_at: The issue's `started_at`, passed to `render_raw`.

        Returns:
            Path to the written raw page.
        """
        html = self.render_raw(date, period, articles, language, started_at=started_at)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        file_path = self.output_dir / self.raw_filename(date, period)
        file_path.write_text(html, encoding="utf-8")
        return file_path

    def render_raw(
        self,
        date: str,
        period: str,
        articles: list[StoredArticle],
        language: str,
        *,
        started_at: datetime | None = None,
    ) -> str:
        """The companion page's HTML: the given articles, grouped by source.

        The chrome is worded in the interface language; `language`, the issue's `output_language`,
        marks the group list's content ("" is the current setting). Named, as the digest page is, by
        `started_at`, the issue's `started_at`.
        """
        groups: dict[str, list[StoredArticle]] = {}
        for a in articles:
            groups.setdefault(a.source_name, []).append(a)

        rendered_groups = [
            {
                "name": name,
                # Highest score first; unscored articles trail the ranked ones.
                "articles": sorted(items, key=lambda a: (a.score is None, -(a.score or 0.0))),
            }
            for name, items in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ]

        return (
            environment(self.interface_setting or language or self.language)
            .get_template("raw.html.j2")
            .render(
                settings_path=self.settings_path,
                links=self.links,
                date=date,
                period=period,
                started_at=started_at,
                total=len(articles),
                content_lang=_html_lang(language or self.language),
                groups=rendered_groups,
            )
        )

    def render_interest(
        self, graph: InterestGraph, *, holds_active: bool, generated_at: str, clock_days: int
    ) -> str:
        """The interest page: the graph as a map, and the same figures in a table.

        The page's script lays the map out and draws it from `map_nodes` and `map_edges`.
        `holds_active` says whether any suppression is active at all: a hold lights a node only
        through its downvote's tags, so an unlit map is not proof that nothing is held.
        """
        map_nodes = [
            {
                "tag": node.tag,
                "polarity": node.polarity,
                "brightness": node.brightness,
                "up": node.up,
                "down": node.down,
                "days_left": node.brightness * clock_days,
            }
            for node in graph.nodes
        ]
        return self.env.get_template("interest.html.j2").render(
            settings_path=self.settings_path,
            links=self.links,
            graph=graph,
            map_nodes=map_nodes,
            map_edges=[[edge.a, edge.b] for edge in graph.edges],
            map_scripts=_interest_scripts(),
            width=INTEREST_MAP_WIDTH,
            height=INTEREST_MAP_HEIGHT,
            lit=any(node.brightness > 0 for node in graph.nodes),
            holds_active=holds_active,
            generated_at=generated_at,
            clock_days=clock_days,
            current="interest",
        )
