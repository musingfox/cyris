"""Tests for newsletter article fetching.

One email = one article whose content is the email body (text or stripped html).
No more per-link expansion; no http_client or network in this path.
"""

import hashlib
import logging
from datetime import datetime

import pytest

from cyris.adapters.fetch.email_parser import ParsedNewsletter
from cyris.adapters.fetch.newsletter import (
    _generate_article_id,
    harvest_url_candidates,
    newsletter_article,
    select_primary_content_url,
    sender_domain,
)
from cyris.domain.models import Article, Lane, SourceConfig, StoredArticle

pytestmark = pytest.mark.unit


@pytest.fixture
def parsed_body():
    return ParsedNewsletter(
        source_name="Test",
        subject="Issue #1",
        from_email="list@example.com",
        date=datetime(2026, 3, 18, tzinfo=None),
        html_content="",
        text_content="body here",
    )


@pytest.fixture
def source_summarize():
    return SourceConfig(name="Test Newsletter", lane=Lane.READ, tags=["tech"])


class TestGenerateArticleId:
    def test_deterministic(self):
        expected = hashlib.sha256(b"Test Newsletterhttps://example.com/1").hexdigest()
        assert _generate_article_id("Test Newsletter", "https://example.com/1") == expected


def _make_parsed(
    subject: str = "Test Subject",
    text_content: str = "本文內容",
    html_content: str = "",
    source_name: str = "Test",
    from_email: str = "list@example.com",
) -> ParsedNewsletter:
    return ParsedNewsletter(
        source_name=source_name,
        subject=subject,
        from_email=from_email,
        date=datetime(2026, 7, 13),
        html_content=html_content,
        text_content=text_content,
    )


class TestNewsletterBodyIsTheArticle:
    def test_summarize_now_body_not_links(self, source_summarize):
        # T1
        p = _make_parsed(
            subject="曼報 #67｜IMAX",
            text_content="本期主文內容……（本文）",
            html_content='<a href="https://xx.list-manage.com/track/click?u=1&id=2">x</a>' * 25,
        )
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.content == "本期主文內容……（本文）"
        assert art.url.startswith("newsletter:")
        # url == 'newsletter:' + sha256(name + subject).hexdigest()
        expected_id = _generate_article_id("Test Newsletter", "曼報 #67｜IMAX")
        assert art.url == f"newsletter:{expected_id}"
        assert art.source_lane == Lane.READ

    def test_track_click_wrapper_not_treated_as_self_link(self):
        # T2: use hostname check on href (not substring), so e= tracking stays out of public url
        html = (
            '<a href="https://xx.list-manage.com/track/click?u=1&id=2&url='
            'https%3A%2F%2Fmailchi.mp%2Fabc%2Fno-28&e=deadbeef00">View this email</a>'
        )
        p = _make_parsed(text_content="本文", html_content=html)
        src = SourceConfig(name="Test", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url.startswith("newsletter:")

    def test_fan_prefers_clean_mailchi_view_link(self):
        # T3
        html = '<a href="https://mailchi.mp/abc/no-28">View this email</a><p>…</p>'
        p = _make_parsed(subject="粉虱通訊 No. 28", text_content="本期開場白……", html_content=html)
        src = SourceConfig(name="粉虱通訊", lane=Lane.FOLLOW, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url == "https://mailchi.mp/abc/no-28"
        assert art.content == "本期開場白……"
        assert art.source_lane == Lane.FOLLOW

    def test_html_unescape_and_whitespace(self):
        # T4
        p = _make_parsed(text_content="", html_content="<div><p>Hello &amp; goodbye</p></div>")
        src = SourceConfig(name="Test", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.content == "Hello & goodbye"
        assert art.url.startswith("newsletter:")

    def test_empty_body_returns_none_and_warns(self, caplog):
        # T5
        p = _make_parsed(subject="Issue #9", text_content="", html_content="")
        src = SourceConfig(name="Test Newsletter", lane=Lane.READ, tags=[])
        with caplog.at_level(logging.WARNING):
            art = newsletter_article(p, src)
        assert art is None
        assert "Issue #9" in caplog.text and "Test Newsletter" in caplog.text

    def test_different_subjects_get_different_urls(self, source_summarize):
        # T6
        p1 = _make_parsed(subject="曼報 #66", text_content="x")
        p2 = _make_parsed(subject="曼報 #67", text_content="y")
        a1 = newsletter_article(p1, source_summarize)
        a2 = newsletter_article(p2, source_summarize)
        assert a1 is not None and a2 is not None and a1.url != a2.url

    def test_parsed_newsletter_has_no_links_field(self):
        # T7
        p = _make_parsed()
        assert hasattr(p, "links") is False

    def test_unconfirmed_body_link_is_not_a_reader_reference(self, source_summarize):
        p = _make_parsed(
            subject="曼報 #67｜IMAX",
            text_content="本期主文內容……（本文）",
            html_content=(
                '<a href="https://xx.list-manage.com/track/click?url='
                'https%3A%2F%2Fexample.com%2Fpost%3Fe%3Dtracking">Read</a>'
            ),
        )
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.ref_urls == []
        assert art.url.startswith("newsletter:")

    def test_external_body_link_does_not_become_a_reference_url(self, source_summarize):
        p = _make_parsed(
            text_content="本文",
            html_content=(
                '<a href="https://mailchi.mp/abc/no-28">View</a>'
                '<a href="https://xx.list-manage.com/track/click?url='
                'https%3A%2F%2Fexample.com%2Fa">Read</a>'
            ),
        )
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.url == "https://mailchi.mp/abc/no-28"
        assert art.ref_urls == []

    def test_plain_text_article_has_no_reference_urls(self, source_summarize):
        art = newsletter_article(
            _make_parsed(text_content="本文", html_content=""), source_summarize
        )
        assert art is not None
        assert art.ref_urls == []

    def test_always_one_article_from_body(self, source_summarize):
        # extra coverage: html only
        p = _make_parsed(text_content="", html_content="<p>only html</p>")
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.content == "only html"

    def test_campaign_archive_normal_host_accepted(self):
        # normal campaign-archive.com host is used as view url
        html = '<a href="https://campaign-archive.com/x?u=1">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url == "https://campaign-archive.com/x?u=1"

    def test_campaign_archive_numbered_host_accepted(self):
        # campaign-archive1.com (and sub) is accepted (old code missed)
        html = '<a href="https://us1.campaign-archive1.com/?u=abc&id=def">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert "campaign-archive1.com" in art.url

    def test_campaign_archive_evil_not_accepted(self):
        # substring evil like campaign-archive.com.evil.net must NOT be adopted
        html = '<a href="https://campaign-archive.com.evil.net/z">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url.startswith("newsletter:")

    def test_mailchi_mp_normal_host_accepted(self):
        html = '<a href="https://mailchi.mp/abc/28">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url == "https://mailchi.mp/abc/28"

    def test_mailchi_mp_subdomain_host_accepted(self):
        html = '<a href="https://us1.mailchi.mp/def/29">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url == "https://us1.mailchi.mp/def/29"

    def test_mailchi_mp_evil_not_accepted(self):
        html = '<a href="https://mailchi.mp.evil.net/evil">View</a>'
        p = _make_parsed(text_content="body", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url.startswith("newsletter:")


# Shaped like the real text/plain bodies — join link first, web-version link
# second, both on the sender's host — but invented.
JOIN_THEN_WEB_VERSION_BODY = (
    "？點擊這裡訂閱 (https://letter.example.com/join) 。\n"
    "\n"
    "閱讀本信件有困難嗎？點擊這裡登入閱讀網頁版 "
    "(https://letter.example.com/posts/power-and-compute-financing) 。\n"
    "https://letter.example.com/\n"
    "\n"
    "** 本期主題：電力與算力融資\n"
)


class TestTextViewUrl:
    def test_labelled_web_version_link_wins_over_the_join_link(self, source_summarize):
        art = newsletter_article(
            _make_parsed(text_content=JOIN_THEN_WEB_VERSION_BODY, html_content=""), source_summarize
        )
        assert art is not None
        assert art.url == ("https://letter.example.com/posts/power-and-compute-financing")

    def test_english_marker(self, source_summarize):
        body = "Hi.\nView in browser (https://example.com/posts/1?utm_source=x)\n"
        art = newsletter_article(_make_parsed(text_content=body, html_content=""), source_summarize)
        assert art is not None
        assert art.url == "https://example.com/posts/1"

    def test_sender_domain_post_wins_over_esp_archive(self, source_summarize):
        art = newsletter_article(
            _make_parsed(
                text_content=JOIN_THEN_WEB_VERSION_BODY,
                html_content='<a href="https://mailchi.mp/abc/28">View</a>',
            ),
            source_summarize,
        )
        assert art is not None
        assert art.url == ("https://letter.example.com/posts/power-and-compute-financing")

    def test_no_marker_stays_synthetic(self, source_summarize):
        body = "本文\n訂閱請點 (https://letter.example.com/join)\n"
        art = newsletter_article(_make_parsed(text_content=body, html_content=""), source_summarize)
        assert art is not None
        assert art.url.startswith("newsletter:")

    def test_nav_line_picks_the_url_after_the_marker_not_the_join_link(self, source_summarize):
        # a footer that collapses nav links onto one line: /join is identical every issue,
        # so adopting it would dedup every later issue away
        body = "訂閱 (https://site.com/join) | 網頁版 (https://site.com/posts/1)\n"
        art = newsletter_article(_make_parsed(text_content=body, html_content=""), source_summarize)
        assert art is not None
        assert art.url == "https://site.com/posts/1"

    def test_trailing_sentence_punctuation_is_not_part_of_the_url(self, source_summarize):
        for body, expected in (
            ("View in browser: https://example.com/posts/1.\n", "https://example.com/posts/1"),
            ("請看網頁版：https://example.com/posts/1。\n", "https://example.com/posts/1"),
        ):
            art = newsletter_article(
                _make_parsed(text_content=body, html_content=""), source_summarize
            )
            assert art is not None
            assert art.url == expected

    def test_mailchimp_click_wrapper_is_unwrapped(self, source_summarize):
        body = (
            "View in browser (https://xx.list-manage.com/track/click?url="
            "https%3A%2F%2Fexample.com%2Fposts%2F1%3Fe%3Dtracking)\n"
        )
        art = newsletter_article(_make_parsed(text_content=body, html_content=""), source_summarize)
        assert art is not None
        assert art.url == "https://example.com/posts/1"


class TestNewsletterIssueUrlUniqueness:
    def test_adjacent_issues_keep_distinct_post_urls(self, source_summarize):
        a = newsletter_article(
            _make_parsed(
                subject="Issue A",
                text_content="訂閱 (https://s.com/join)\n網頁版 (https://s.com/posts/a)",
            ),
            source_summarize,
        )
        b = newsletter_article(
            _make_parsed(
                subject="Issue B",
                text_content="訂閱 (https://s.com/join)\n網頁版 (https://s.com/posts/b)",
            ),
            source_summarize,
        )
        assert a is not None and b is not None
        assert a.url == "https://s.com/posts/a"
        assert b.url == "https://s.com/posts/b"
        assert a.url != b.url
        assert a.url != "https://s.com/join"
        assert b.url != "https://s.com/join"

    def test_join_only_issues_use_distinct_synthetic_urls(self, source_summarize):
        a = newsletter_article(
            _make_parsed(subject="Issue A", text_content="訂閱 (https://s.com/join)"),
            source_summarize,
        )
        b = newsletter_article(
            _make_parsed(subject="Issue B", text_content="訂閱 (https://s.com/join)"),
            source_summarize,
        )
        assert a is not None and b is not None
        assert a.url.startswith("newsletter:")
        assert b.url.startswith("newsletter:")
        assert a.url != b.url


class TestArticleSourceType:
    def test_newsletter_article_says_it_came_from_a_newsletter(self):
        source = SourceConfig(name="NL", type="newsletter", email_match="from:a@s.com")
        parsed = _make_parsed(subject="Issue 1", text_content="body")
        art = newsletter_article(parsed, source)
        assert art is not None
        assert art.source_type == "newsletter"
        assert art.id == _generate_article_id("NL", "Issue 1")
        assert art.url == f"newsletter:{art.id}"

    def test_article_defaults_to_rss(self):
        art = Article(
            id=1,
            title="t",
            url="https://a.com/1",
            content="c",
            published_at=datetime(2026, 9, 1),
            source_name="R",
            source_lane=Lane.SKIM,
        )
        assert art.source_type == "rss"

    def test_source_type_is_not_persisted(self):
        source = SourceConfig(name="NL", type="newsletter", email_match="from:a@s.com")
        art = newsletter_article(_make_parsed(subject="Issue 1", text_content="body"), source)
        assert art is not None
        stored = StoredArticle.from_article(art, first_seen_at=datetime(2026, 9, 1))
        assert stored.to_article().source_type == "rss"


class TestHarvestUrlCandidates:
    def test_html_entity_decoded_and_post_id_stripped(self):
        assert harvest_url_candidates(
            html_content='<a href="https://a.com/p/x?utm_source=n&amp;post_id=7">t</a>',
            text_content="",
        ) == ["https://a.com/p/x"]

    def test_query_survives_a_param_named_like_a_legacy_entity(self):
        # &section= / &times= / &copy= are legacy entities Python expands without a
        # semicolon, so a second unescape pass would collapse the whole query.
        assert harvest_url_candidates(
            html_content='<a href="https://a.com/p/x?ref=y&amp;section=top">t</a>',
            text_content="",
        ) == ["https://a.com/p/x?ref=y&section=top"]

    def test_labelled_url_in_text_strips_trailing_ideographic_full_stop(self):
        assert harvest_url_candidates(
            html_content="",
            text_content="網頁版 (https://a.com/posts/1) 。\n",
        ) == ["https://a.com/posts/1"]

    def test_bare_url_in_text_strips_trailing_period(self):
        assert harvest_url_candidates(
            html_content="",
            text_content="View in browser: https://a.com/posts/1.\n",
        ) == ["https://a.com/posts/1"]

    def test_track_click_unwrapped_and_e_stripped(self):
        assert harvest_url_candidates(
            html_content="",
            text_content="https://xx.list-manage.com/track/click?url=https%3A%2F%2Fa.com%2Fposts%2F1%3Fe%3Dtok",
        ) == ["https://a.com/posts/1"]

    def test_duplicate_anchors_are_kept(self):
        assert harvest_url_candidates(
            html_content='<a href="https://a.com/p/x">1</a><a href="https://a.com/p/x">2</a>',
            text_content="",
        ) == ["https://a.com/p/x", "https://a.com/p/x"]

    def test_only_an_anchors_href_is_a_candidate(self):
        html = (
            '<html><head><link rel="stylesheet" href="https://fonts.pjwu.test/css"></head><body>'
            '<a href="https://pjwu.test/p/1" title="https://pjwu.test/title" class="btn" '
            'data-saferedirecturl="https://www.google.com/url?q=https://pjwu.test/p/1">Read</a>'
            "</body></html>"
        )
        assert harvest_url_candidates(html_content=html) == ["https://pjwu.test/p/1"]

    def test_malformed_html_still_returns_collected_anchors(self):
        assert harvest_url_candidates(
            html_content='<a href="https://a.com/p/x">1</a><b>未閉合',
            text_content="",
        ) == ["https://a.com/p/x"]


class TestSelectPrimaryContentUrl:
    def test_selects_only_unambiguous_configured_sender_content_url(self):
        url = "https://s.com/posts/issue-1"
        assert select_primary_content_url([url, url], "s.com") == url

    def test_deeper_sender_footer_does_not_outrank_article(self):
        assert (
            select_primary_content_url(
                [
                    "https://s.com/posts/issue-1",
                    "https://s.com/about/legal/archive/2026",
                ],
                "s.com",
            )
            is None
        )

    def test_host_frequency_is_not_canonical_confidence(self):
        assert (
            select_primary_content_url(
                [
                    "https://blog.example/a/one",
                    "https://blog.example/a/two",
                    "https://blog.example/a/three",
                ]
            )
            is None
        )

    def test_a_platform_page_shorter_than_its_post_shape_is_not_the_issue(self):
        def chosen(url: str) -> object:
            host = url.split("/")[2]
            try:
                return select_primary_content_url([url], sender_host=host)
            except ValueError as e:  # a page that is no post is not chosen; it does not raise
                return e

        # A creator's list of posts: deep enough to be a page, one part short of a post.
        assert chosen("https://www.patreon.com/a-creator/posts") is None
        post = "https://www.patreon.com/a-creator/posts/an-issue"
        assert chosen(post) == post

    def test_without_a_known_sender_nothing_is_canonical(self):
        assert select_primary_content_url(["https://s.com/posts/issue-1"]) is None

    def test_from_domain_identifies_the_sender_without_a_homepage(self):
        candidates = ["https://blog.acme.com/a/b", "https://www.s.com/posts/issue-1"]
        assert (
            select_primary_content_url(candidates, from_domain="s.com")
            == "https://www.s.com/posts/issue-1"
        )

    def test_a_foreign_host_sorting_after_the_homepage_is_not_the_senders(self):
        own, foreign = "https://pjwu.test/p/one", "https://zeta.test/news/two"
        assert select_primary_content_url([own, foreign], sender_host="pjwu.test") == own
        assert select_primary_content_url([foreign], sender_host="pjwu.test") is None

    def test_a_foreign_host_sorting_after_the_from_domain_is_not_the_senders(self):
        own, foreign = "https://pjwu.test/p/one", "https://zeta.test/news/two"
        # Built at run time, as sender_domain builds it: equal, not the same object.
        domain = "".join(["pjwu", ".test"])
        assert select_primary_content_url([own, foreign], from_domain=domain) == own
        assert select_primary_content_url([foreign], from_domain=domain) is None

    def test_configured_homepage_host_beats_the_from_domain(self):
        candidates = ["https://s.com/posts/issue-1", "https://esp.example/p/issue-1-copy"]
        assert (
            select_primary_content_url(candidates, "s.com", "esp.example")
            == "https://s.com/posts/issue-1"
        )

    def test_query_variants_and_comment_threads_are_one_page(self):
        candidates = [
            "https://x.substack.com/p/my-post",
            "https://x.substack.com/p/my-post/comments",
            "https://x.substack.com/p/my-post?action=share",
        ]
        assert (
            select_primary_content_url(candidates, from_domain="substack.com")
            == "https://x.substack.com/p/my-post"
        )

    def test_one_path_on_two_sender_hosts_is_one_page(self):
        candidates = [
            "https://www.patreon.com/ieo/posts/x-123",
            "https://open.patreon.com/ieo/posts/x-123",
            "https://www.patreon.com/settings/email/ieo",
            "https://www.patreon.com/policy/legal",
        ]
        assert (
            select_primary_content_url(candidates, from_domain="patreon.com")
            == "https://www.patreon.com/ieo/posts/x-123"
        )

    def test_an_alias_of_the_homepage_host_is_the_sender(self):
        candidates = ["https://open.patreon.com/ieo/posts/x-123"]
        assert select_primary_content_url(candidates, "www.patreon.com") == candidates[0]

    def test_one_path_on_two_publications_under_one_domain_stays_ambiguous(self):
        candidates = ["https://alice.substack.com/p/welcome", "https://bob.substack.com/p/welcome"]
        assert select_primary_content_url(candidates, from_domain="substack.com") is None

    def test_platform_pages_that_are_not_posts_do_not_compete(self):
        candidates = [
            "https://www.patreon.com/ieo/posts/x-123",
            "https://www.patreon.com/policy/legal",
            "https://www.patreon.com/settings/email/ieo",
            "https://www.patreon.com/c/ieo/home",
        ]
        assert (
            select_primary_content_url(candidates, "www.patreon.com")
            == "https://www.patreon.com/ieo/posts/x-123"
        )

    def test_a_sender_off_any_platform_is_judged_by_structure_alone(self):
        # No platform rule for this host: a legal page stays a candidate, so the
        # issue is ambiguous rather than rescued by a per-site word list.
        candidates = ["https://s.com/posts/issue-1", "https://s.com/policy/legal"]
        assert select_primary_content_url(candidates, "s.com") is None

    def test_different_queries_without_a_bare_form_stay_ambiguous(self):
        candidates = ["https://s.com/a/read?id=1", "https://s.com/a/read?id=2"]
        assert select_primary_content_url(candidates, "s.com") is None

    def test_a_second_sender_post_keeps_the_issue_ambiguous(self):
        candidates = ["https://x.substack.com/p/my-post", "https://x.substack.com/p/previous-issue"]
        assert select_primary_content_url(candidates, from_domain="substack.com") is None

    def test_shallow_paths_and_esp_hosts_are_not_content_urls(self):
        assert select_primary_content_url(["https://s.com/join"], "s.com") is None
        assert select_primary_content_url(["https://mailchi.mp/abc/no-28"], "s.com") is None


class TestNewsletterViewUrlResolutionOrder:
    def test_esp_archive_guard_when_no_sender_post(self):
        html = '<a href="https://mailchi.mp/abc/28">View</a>'
        p = _make_parsed(text_content="本期開場白……", html_content=html)
        src = SourceConfig(name="t", lane=Lane.READ, tags=[])
        art = newsletter_article(p, src)
        assert art is not None
        assert art.url == "https://mailchi.mp/abc/28"

    def test_language_keyword_guard_when_path_too_shallow(self, source_summarize):
        art = newsletter_article(
            _make_parsed(text_content="網頁版 (https://site.com/x)\n", html_content=""),
            source_summarize,
        )
        assert art is not None
        assert art.url == "https://site.com/x"

    def test_synthetic_url_when_no_links(self):
        src = SourceConfig(name="Test Newsletter", lane=Lane.READ, tags=[])
        art = newsletter_article(
            _make_parsed(
                subject="Issue #1",
                text_content="本文",
                html_content="<p>no links</p>",
                source_name="Test Newsletter",
            ),
            src,
        )
        assert art is not None
        expected = "newsletter:" + hashlib.sha256(b"Test NewsletterIssue #1").hexdigest()
        assert art.url == expected

    def test_primary_url_strips_e_and_utm(self):
        source = SourceConfig(
            name="Test Newsletter",
            type="newsletter",
            homepage="https://site.com/newsletter",
            lane=Lane.READ,
            tags=[],
        )
        art = newsletter_article(
            _make_parsed(
                text_content="hello",
                html_content='<a href="https://site.com/posts/hello?e=tok&utm_source=n">x</a>',
            ),
            source,
        )
        assert art is not None
        assert art.url == "https://site.com/posts/hello"
        assert "e=" not in art.url
        assert "utm_" not in art.url

    def test_from_domain_finds_the_post_without_a_homepage(self, source_summarize):
        art = newsletter_article(
            _make_parsed(
                text_content="hello",
                html_content=(
                    '<a href="https://www.site.com/posts/hello?utm_source=n">x</a>'
                    '<a href="https://blog.other.com/a/quoted">q</a>'
                ),
                from_email="Site Weekly <news@site.com>",
            ),
            source_summarize,
        )
        assert art is not None
        assert art.url == "https://www.site.com/posts/hello"

    def test_esp_archive_link_drops_an_entity_escaped_recipient_param(self, source_summarize):
        html = '<a href="https://mailchi.mp/abc/28?x=1&amp;e=tok&amp;c2id=Z">View</a>'
        art = newsletter_article(
            _make_parsed(text_content="本期開場白……", html_content=html), source_summarize
        )
        assert art is not None
        assert art.url == "https://mailchi.mp/abc/28?x=1"

    def test_labelled_text_link_drops_per_recipient_params(self, source_summarize):
        art = newsletter_article(
            _make_parsed(
                text_content="網頁版 (https://site.com/x?post_id=7&c2id=Z&ref=keep)\n",
                html_content="",
            ),
            source_summarize,
        )
        assert art is not None
        assert art.url == "https://site.com/x?ref=keep"


# Shaped like a Patreon post notification — the post linked from www. and from the
# open. app host, each copy carrying utm_ and the per-recipient post_id and media_id,
# beside the creator home, email settings and legal pages on the same host — but
# invented: the creator, the post and the ids are made up.
PATREON_ISSUE_HTML = (
    "<html><body>"
    '<a href="https://www.patreon.com/fictional-studio/posts/invented-title-100000001'
    "?utm_medium=email&amp;utm_source=post_link&amp;utm_campaign=patron_engagement"
    '&amp;post_id=100000001&amp;media_id=200000002">Invented title</a>'
    "<p>A placeholder paragraph standing in for the post.</p>"
    '<a href="https://open.patreon.com/fictional-studio/posts/invented-title-100000001'
    '?utm_source=app&amp;post_id=100000001">Open in the app</a>'
    '<a href="https://www.patreon.com/c/fictional-studio/home?utm_medium=email">Creator</a>'
    '<a href="https://www.patreon.com/settings/email/fictional-studio">Email settings</a>'
    '<a href="https://www.patreon.com/policy/legal">Legal</a>'
    "</body></html>"
)


class TestAPlatformIssue:
    def test_the_post_link_comes_without_its_tracking_params(self):
        # The From domain is Patreon's mail host, not the post's, so only the configured
        # homepage names the sender; its creator-home path is itself no post.
        source = SourceConfig(
            name="Fictional Studio",
            lane=Lane.READ,
            tags=[],
            homepage="https://www.patreon.com/c/fictional-studio/home?vanity=fictional-studio",
        )
        art = newsletter_article(
            _make_parsed(
                text_content="",
                html_content=PATREON_ISSUE_HTML,
                from_email="list@creator.patreon.com",
            ),
            source,
        )
        assert art is not None
        assert art.url == "https://www.patreon.com/fictional-studio/posts/invented-title-100000001"


# An invented Substack issue from a publication on its own domain: its mail links the post on
# that domain, and on Substack's app host under /pub/<publication>/, once with a reader token.
SUBSTACK_CUSTOM_DOMAIN_ISSUE_HTML = (
    "<html><body>"
    '<a href="https://letters.alice.example/p/invented-post">Invented post</a>'
    "<p>A placeholder paragraph standing in for the post.</p>"
    '<a href="https://open.substack.com/pub/alice/p/invented-post'
    '?redirect=app-store-no-desktop&amp;inbox=true">Read in the app</a>'
    '<a href="https://open.substack.com/pub/alice/p/invented-post'
    '?action=restack-comment&amp;r=abc&amp;token=SECRET">Restack</a>'
    '<a href="https://substack.com/app-link/post?publication_id=1&amp;token=SECRET">Like</a>'
    '<a href="https://substack.com/@alice">Alice</a>'
    "</body></html>"
)


class TestASubstackIssue:
    def test_a_publication_on_its_own_domain_gets_its_substack_post_link(self, source_summarize):
        art = newsletter_article(
            _make_parsed(
                text_content="",
                html_content=SUBSTACK_CUSTOM_DOMAIN_ISSUE_HTML,
                from_email="alice@substack.com",
            ),
            source_summarize,
        )

        assert art is not None
        assert art.url == "https://alice.substack.com/p/invented-post"

    def test_the_app_host_copy_is_the_same_page_as_the_subdomain_post(self):
        candidates = harvest_url_candidates(
            text_content="https://alice.substack.com/p/invented-post\n"
            "https://open.substack.com/pub/alice/p/invented-post?redirect=app-store-no-desktop\n"
        )

        assert (
            select_primary_content_url(candidates, from_domain="substack.com")
            == "https://alice.substack.com/p/invented-post"
        )

    def test_a_token_on_the_app_host_copy_never_reaches_the_link(self):
        candidates = harvest_url_candidates(
            text_content="https://open.substack.com/pub/alice/p/invented-post"
            "?action=restack-comment&r=abc&token=SECRET\n"
        )

        assert candidates == ["https://alice.substack.com/p/invented-post"]

    def test_a_hosted_issue_takes_the_same_link(self, source_summarize):
        art = newsletter_article(
            _make_parsed(
                text_content="",
                html_content=SUBSTACK_CUSTOM_DOMAIN_ISSUE_HTML,
                from_email="alice@substack.com",
            ),
            source_summarize,
            recipient_links=False,
        )

        assert art is not None
        assert art.url == "https://alice.substack.com/p/invented-post"

    def test_a_path_that_names_no_publication_is_left_as_it_is(self):
        url = "https://open.substack.com/pub/not%20a%20name/p/x"
        assert harvest_url_candidates(text_content=url) == [url]


class TestSenderDomain:
    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            ("news@Site.com", "site.com"),
            ("Site Weekly <news@mail.site.com>", "mail.site.com"),
            ("", ""),
            ("no address", ""),
        ],
    )
    def test_reads_the_address_domain(self, header, expected):
        assert sender_domain(header) == expected


class TestSourceHomepageFallback:
    def test_homepage_fills_in_when_no_permalink_is_found(self):
        """A source with no per-issue link still gives the reader somewhere to go."""
        source = SourceConfig(
            name="粉虱通訊",
            type="newsletter",
            homepage="https://example.com/newsletter",
            email_match="from:list@mailchimpapp.com",
            lane=Lane.FOLLOW,
        )
        art = newsletter_article(_make_parsed(text_content="沒有任何本期連結"), source)
        assert art is not None
        # the store's dedup key stays unique per issue — the homepage must not land here
        assert art.url.startswith("newsletter:")
        assert art.ref_urls == ["https://example.com/newsletter"]

    def test_homepage_is_not_added_when_a_permalink_was_found(self):
        source = SourceConfig(
            name="曼報",
            type="newsletter",
            homepage="https://site.com/newsletter",
            lane=Lane.READ,
        )
        art = newsletter_article(
            _make_parsed(text_content="本期 https://site.com/posts/42"), source
        )
        assert art is not None
        assert art.url == "https://site.com/posts/42"
        assert "https://site.com/newsletter" not in art.ref_urls

    def test_recipient_token_is_stripped_from_a_configured_homepage(self):
        """A configured homepage is not exempt from the recipient-token guard."""
        source = SourceConfig(
            name="X",
            type="newsletter",
            homepage="https://example.com/n?e=TOKEN",
            lane=Lane.READ,
        )
        art = newsletter_article(_make_parsed(text_content="沒有任何本期連結"), source)
        assert art is not None
        assert art.ref_urls == ["https://example.com/n"]
        assert "TOKEN" not in str(art.ref_urls)

    def test_esp_archive_homepage_is_accepted(self):
        """A Mailchimp-only newsletter's own site is its campaign-archive page."""
        source = SourceConfig(
            name="粉虱通訊",
            type="newsletter",
            homepage="https://us20.campaign-archive.com/home/?u=abc&id=def",
            lane=Lane.FOLLOW,
        )
        art = newsletter_article(_make_parsed(text_content="沒有任何本期連結"), source)
        assert art is not None
        assert art.ref_urls == ["https://us20.campaign-archive.com/home/?u=abc&id=def"]

    def test_non_http_homepage_is_refused(self):
        source = SourceConfig(
            name="X", type="newsletter", homepage="javascript:alert(1)", lane=Lane.READ
        )
        art = newsletter_article(_make_parsed(text_content="沒有任何本期連結"), source)
        assert art is not None
        assert art.ref_urls == []


class TestAHostedIssueTakesNoWebVersionLink:
    """A web-version link is the recipient's own copy; a hosted tenant's issue never takes one."""

    TOKENED = "https://esp.example/view/eyJzdWJzY3JpYmVyIjoicmVhZGVyIn0"

    def test_the_labelled_web_version_link_is_taken_only_when_allowed(self, source_summarize):
        p = _make_parsed(text_content=f"View in browser ({self.TOKENED})\n\nThis week's letter.")

        self_hosted = newsletter_article(p, source_summarize)
        hosted = newsletter_article(p, source_summarize, recipient_links=False)

        assert self_hosted is not None and self_hosted.url == self.TOKENED
        assert hosted is not None and hosted.url.startswith("newsletter:")
        assert self.TOKENED not in hosted.ref_urls

    def test_the_esp_archive_link_is_not_taken_either(self, source_summarize):
        p = _make_parsed(
            html_content='<a href="https://mailchi.mp/news/issue-9?e=reader">View this email</a>',
        )

        assert newsletter_article(p, source_summarize).url == "https://mailchi.mp/news/issue-9"
        assert newsletter_article(p, source_summarize, recipient_links=False).url.startswith(
            "newsletter:"
        )

    def test_it_keeps_the_senders_canonical_post_and_else_the_homepage(self):
        source = SourceConfig(
            name="Letter", lane=Lane.READ, homepage="https://news.example", tags=["tech"]
        )
        post = _make_parsed(
            from_email="list@news.example",
            text_content="Read it: https://news.example/p/issue-12\n",
        )
        bare = _make_parsed(from_email="list@news.example", text_content=self.TOKENED)

        assert newsletter_article(post, source, recipient_links=False).url == (
            "https://news.example/p/issue-12"
        )
        hosted = newsletter_article(bare, source, recipient_links=False)
        assert hosted.url.startswith("newsletter:")
        assert hosted.ref_urls == ["https://news.example"]


class TestAHostedIssueTakesNoLinkThatMayNameItsRecipient:
    """The reviewer's probe: a sender-host view link with `?token=` is the structural choice."""

    PROBE = "https://news.example/p/issue-12?token=SECRET"

    @staticmethod
    def _letter() -> SourceConfig:
        return SourceConfig(
            name="Letter", lane=Lane.READ, homepage="https://news.example", tags=["tech"]
        )

    def test_a_token_on_the_senders_own_post_link_is_no_link_for_a_hosted_issue(self):
        p = _make_parsed(
            from_email="list@news.example",
            text_content=f"View in browser: {self.PROBE}\n\nThis week's letter.",
        )

        self_hosted = newsletter_article(p, self._letter())
        hosted = newsletter_article(p, self._letter(), recipient_links=False)

        # The self-hosted choice is unchanged: the structural step picks that one post link.
        assert self_hosted.url == self.PROBE
        assert hosted.url.startswith("newsletter:")
        assert hosted.ref_urls == ["https://news.example"]
        assert "SECRET" not in hosted.url + " ".join(hosted.ref_urls)

    @pytest.mark.parametrize("fragment", ["#comments", "#sub=abc"])
    def test_a_fragment_is_stripped_and_the_link_kept(self, fragment: str):
        """A fragment never reaches the server; stripping it keeps a token off the page too."""
        p = _make_parsed(
            from_email="list@news.example",
            html_content=f'<a href="https://news.example/p/issue-12{fragment}">Read</a>',
        )

        hosted = newsletter_article(p, self._letter(), recipient_links=False)

        assert hosted.url == "https://news.example/p/issue-12"
        assert newsletter_article(p, self._letter()).url.endswith(fragment)

    def test_a_tracking_query_the_strip_removes_still_leaves_the_post_link(self):
        p = _make_parsed(
            from_email="list@news.example",
            text_content="Read it: https://news.example/p/issue-12?utm_source=mail&fbclid=x\n",
        )

        assert newsletter_article(p, self._letter(), recipient_links=False).url == (
            "https://news.example/p/issue-12"
        )

    def test_the_bare_post_beside_its_token_variant_is_still_the_one_page(self):
        p = _make_parsed(
            from_email="list@news.example",
            text_content=f"https://news.example/p/issue-12\nView in browser: {self.PROBE}\n",
        )

        assert newsletter_article(p, self._letter(), recipient_links=False).url == (
            "https://news.example/p/issue-12"
        )


class TestASubstackPostLinkKeepsNoQueryOrFragment:
    """A mailed `*.substack.com` post link names its reader in `?r=…&token=…` (invented values)."""

    CLEAN = "https://alice.substack.com/p/invented-post"

    @staticmethod
    def _issue(link: str):
        return _make_parsed(
            from_email="alice@substack.com",
            html_content=f'<html><body><a href="{link}">Read</a></body></html>',
        )

    @pytest.mark.parametrize("recipient_links", [True, False])
    @pytest.mark.parametrize(
        "tail", ["?r=abc&amp;token=FAKE-TOKEN", "?token=FAKE-TOKEN#sub=FAKE", "#comments"]
    )
    def test_the_chosen_link_is_the_bare_post(
        self, source_summarize, tail: str, recipient_links: bool
    ):
        art = newsletter_article(
            self._issue(self.CLEAN + tail), source_summarize, recipient_links=recipient_links
        )

        assert art is not None
        assert art.url == self.CLEAN

    def test_the_bare_substack_host_post_is_cleaned_the_same_way(self):
        url = "https://substack.com/p/invented-post?r=abc&token=FAKE-TOKEN#x"

        assert harvest_url_candidates(text_content=url) == ["https://substack.com/p/invented-post"]

    @pytest.mark.parametrize(
        "url",
        [
            "https://alice.substack.com/p/invented-post/comments?r=abc",
            "https://alice.substack.com/about?r=abc",
            "https://alice.substack.com/@alice?r=abc#x",
            "https://notsubstack.com/p/invented-post?r=abc#x",
            "https://news.example/p/invented-post?r=abc#x",
        ],
    )
    def test_another_path_or_host_is_left_as_it_is(self, url: str):
        assert harvest_url_candidates(text_content=url) == [url]


class TestAnIssuesLinkIsHttpOnly:
    def test_an_esp_host_under_another_scheme_is_no_link(self, source_summarize):
        p = _make_parsed(html_content='<a href="javascript://mailchi.mp/%0aalert(1)">View</a>')

        art = newsletter_article(p, source_summarize)

        assert art is not None
        assert art.url.startswith("newsletter:")
        assert art.ref_urls == []


_STYLED_HTML = (
    "<html><head><title>Subject line as title</title>"
    "<style>body { color: #333; } .a { margin: 0 }</style>"
    "<script>var tracker = 1;</script></head>"
    "<body><p>The real story starts here.</p></body></html>"
)


class TestHtmlOnlyBodyHoldsNoCssOrScript:
    def test_style_script_and_title_are_not_the_body(self, source_summarize):
        p = _make_parsed(text_content="", html_content=_STYLED_HTML)
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.content.startswith("The real story starts here.")
        for leaked in ("color", "margin", "tracker", "Subject line as title"):
            assert leaked not in art.content

    def test_long_css_does_not_fill_the_summary_window(self, source_summarize):
        css = ".rule { color: red; }" * 90
        p = _make_parsed(text_content="", html_content=f"<style>{css}</style><p>Actual words.</p>")
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.content[:1000] == "Actual words."

    def test_unterminated_style_keeps_the_text(self, source_summarize):
        p = _make_parsed(
            text_content="", html_content="<style>p {x}</style><style><p>Body text.</p>"
        )
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert "Body text." in art.content

    def test_a_mail_with_a_text_part_is_unchanged(self, source_summarize):
        p = _make_parsed(text_content="Plain part.", html_content=_STYLED_HTML)
        art = newsletter_article(p, source_summarize)
        assert art is not None
        assert art.content == "Plain part."

    def test_many_unterminated_starts_run_in_linear_time(self):
        import time

        from cyris.adapters.fetch.html_text import drop_non_text_elements

        began = time.monotonic()
        out = drop_non_text_elements("<style " * 100_000 + "text")
        out2 = drop_non_text_elements("<style>" * 100_000 + "text")
        out3 = drop_non_text_elements("<style" * 100_000)
        assert time.monotonic() - began < 1
        assert "text" in out and "text" in out2 and out3
