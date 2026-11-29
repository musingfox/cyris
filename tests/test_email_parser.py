"""Tests for email newsletter parsing."""

from datetime import UTC, datetime, timedelta

import pytest

from cyris.adapters.fetch.email_parser import (
    is_content_url,
    is_web_url,
    parse_newsletter,
    strip_tracking_params,
    unwrap_tracking_redirect,
)

pytestmark = pytest.mark.unit


class TestParseNewsletter:
    def test_valid_payload(self):
        payload = {
            "from": "list@example.com",
            "subject": "Issue #1",
            "html": '<a href="https://example.com/article">Link</a>',
            "text": "Plain text",
            "headers": {"Date": "Tue, 18 Mar 2026 08:00:00 +0800"},
        }
        result = parse_newsletter(payload, "Test Newsletter")
        assert result.subject == "Issue #1"
        assert result.from_email == "list@example.com"
        assert not hasattr(result, "links")
        assert result.source_name == "Test Newsletter"

    def test_missing_subject(self):
        with pytest.raises(ValueError, match="subject"):
            parse_newsletter({"from": "x@example.com"}, "Test")

    def test_missing_from(self):
        with pytest.raises(ValueError, match="from"):
            parse_newsletter({"subject": "Issue"}, "Test")

    def test_no_links(self):
        payload = {
            "from": "list@example.com",
            "subject": "Issue",
            "html": "No links",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert not hasattr(result, "links")


class TestStripTrackingParams:
    def test_strips_mailchimp_e_param(self):
        # T1
        url = "https://mailchi.mp/manny-li/067-imax?e=deadbeef00"
        assert strip_tracking_params(url) == "https://mailchi.mp/manny-li/067-imax"

    def test_keeps_non_tracking_query_params(self):
        # T2
        url = "https://us1.campaign-archive.com/?u=abc123&id=def456&e=deadbeef00"
        assert strip_tracking_params(url) == "https://us1.campaign-archive.com/?u=abc123&id=def456"

    def test_strips_utm_params_keeps_others(self):
        # T3
        url = "https://example.com/post?utm_source=news&utm_medium=email&ref=keep"
        assert strip_tracking_params(url) == "https://example.com/post?ref=keep"

    def test_no_query_params_unchanged(self):
        # T4
        url = "https://example.com/post"
        assert strip_tracking_params(url) == url

    def test_non_url_returns_as_is(self):
        # T5
        assert strip_tracking_params("not a url at all") == "not a url at all"

    def test_strips_c_param(self):
        # pinning: c param stripped (required fix)
        url = "https://example.com/?c=abc123&ref=keep"
        assert strip_tracking_params(url) == "https://example.com/?ref=keep"

    @pytest.mark.parametrize(
        "url",
        [
            "mailto:editor@pjwu.test?subject=Hello%20there&utm_source=x",
            "//cdn.pjwu.test/p/1?utm_source=x",
        ],
        ids=["mailto", "scheme-relative"],
    )
    def test_a_link_without_scheme_or_host_is_returned_verbatim(self, url):
        assert strip_tracking_params(url) == url

    def test_a_blank_non_tracking_parameter_is_kept(self):
        url = "https://pjwu.test/p?ref=&id=7&utm_source=x"
        assert strip_tracking_params(url) == "https://pjwu.test/p?ref=&id=7"


class TestNewsletterSendDateParsed:
    def test_iso_z_date_parsed_to_utc(self):
        # T1
        payload = {
            "from": "list@example.com",
            "subject": "Issue",
            "html": "",
            "text": "",
            "headers": {"Date": "2026-07-28T04:00:00.000Z"},
        }
        result = parse_newsletter(payload, "Test")
        assert result.date == datetime(2026, 7, 28, 4, 0, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("header", "instant"),
        [
            ("2026-11-03T08:00:00Z", datetime(2026, 11, 3, 8, tzinfo=UTC)),
            ("2026-11-03T08:00:00+08:00", datetime(2026, 11, 3, 0, tzinfo=UTC)),
            ("2026-11-03T08:00:00", datetime(2026, 11, 3, 8, tzinfo=UTC)),
        ],
        ids=["z", "offset", "naive"],
    )
    def test_an_iso_date_header_is_read_as_its_own_instant(self, header, instant):
        payload = {"from": "list@pjwu.test", "subject": "Issue", "headers": {"Date": header}}
        result = parse_newsletter(payload, "Test")
        assert result.date.tzinfo is not None
        assert result.date == instant

    def test_rfc2822_with_positive_offset(self):
        # T2
        payload = {
            "from": "list@example.com",
            "subject": "Issue",
            "html": "",
            "text": "",
            "headers": {"Date": "Tue, 18 Mar 2026 08:00:00 +0800"},
        }
        result = parse_newsletter(payload, "Test")
        assert result.date.utcoffset() == timedelta(hours=8)
        assert result.date.hour == 8

    def test_invalid_date_falls_back_to_now_utc(self):
        # T3
        payload = {
            "from": "list@example.com",
            "subject": "Issue",
            "html": "",
            "text": "",
            "headers": {"Date": "not a date"},
        }
        result = parse_newsletter(payload, "Test")
        assert result.date.tzinfo is not None

    def test_missing_date_falls_back_to_now_utc(self):
        # T4
        payload = {
            "from": "list@example.com",
            "subject": "Issue",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.date.tzinfo is not None


class TestNewsletterSubjectPrefixStripped:
    def test_strips_fwd_prefix(self):
        # T1
        payload = {
            "from": "x@example.com",
            "subject": "Fwd: 粉虱通訊 No. 28｜夏天的尾巴",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "粉虱通訊 No. 28｜夏天的尾巴"

    def test_strips_nested_fwd_re(self):
        # T2
        payload = {
            "from": "x@example.com",
            "subject": "Fwd: Re: Issue #1",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "Issue #1"

    def test_re_colon_only_keeps_original(self):
        # T3
        payload = {
            "from": "x@example.com",
            "subject": "Re:",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "Re:"

    def test_no_colon_not_prefix(self):
        # T4
        payload = {
            "from": "x@example.com",
            "subject": "Reflections on IMAX",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "Reflections on IMAX"

    def test_missing_subject_raises_before_strip(self):
        # T5
        with pytest.raises(ValueError, match="subject"):
            parse_newsletter({"from": "x@example.com"}, "Test")

    def test_strips_chinese_forward_prefix(self):
        # pinning: 轉寄: stripped
        payload = {
            "from": "x@example.com",
            "subject": "轉寄: 粉虱通訊 No. 28",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "粉虱通訊 No. 28"

    def test_strips_chinese_reply_prefix(self):
        # pinning: 回覆: stripped
        payload = {
            "from": "x@example.com",
            "subject": "回覆: Issue #1",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "Issue #1"

    def test_tolerates_leading_trailing_whitespace_in_prefix(self):
        # pinning: tolerate leading/trailing ws around prefix
        payload = {
            "from": "x@example.com",
            "subject": "  轉寄:   foo bar  ",
            "html": "",
            "text": "",
            "headers": {},
        }
        result = parse_newsletter(payload, "Test")
        assert result.subject == "foo bar"


class TestRejectedPathSegments:
    def test_checkout_pages_carrying_subscriber_tokens_are_not_content(self):
        assert is_content_url("https://www.patreon.com/checkout/ieo?rid=8675309") is False

    def test_a_slug_that_merely_starts_with_checkout_is_content(self):
        assert is_content_url("https://blog.example.com/checkout-ux-redesign") is True

    def test_non_share_paths_on_content_hosts_are_content(self):
        assert is_content_url("https://blog.example.com/share/my-article") is True
        assert is_content_url("https://blog.example.com/articles/sharer-pattern") is True


class TestUnwrapTrackClickUrl:
    def test_unwraps_and_cleans_tracking_params(self):
        url = (
            "https://xx.list-manage.com/track/click?u=1&id=2&"
            "url=https%3A%2F%2Fexample.com%2Fpost%3Futm_source%3Dnl&e=deadbeef00"
        )
        result = unwrap_tracking_redirect(url)
        assert result == "https://example.com/post"
        assert "e=" not in result

    def test_non_tracking_url_is_unchanged(self):
        url = "https://example.com/a?x=1"
        assert unwrap_tracking_redirect(url) == url

    def test_track_click_without_target_is_unchanged(self):
        url = "https://xx.list-manage.com/track/click?u=1&id=2"
        assert unwrap_tracking_redirect(url) == url

    def test_non_list_manage_track_click_is_unchanged(self):
        url = "https://evil.net/track/click?url=https%3A%2F%2Fx.com"
        assert unwrap_tracking_redirect(url) == url

    @pytest.mark.parametrize("url", [123, None, "", "http://[::1"])
    def test_returns_unparseable_inputs_unchanged(self, url):
        assert unwrap_tracking_redirect(url) == url

    def test_unwraps_track_click_with_trailing_path(self):
        url = (
            "https://xx.list-manage.com/track/click/?"
            "url=https%3A%2F%2Fexample.com%2Fa%3Futm_source%3Dnl"
        )
        assert unwrap_tracking_redirect(url) == "https://example.com/a"


class TestIsContentUrl:
    def test_campaign_archive_is_not_content(self):
        assert is_content_url("https://us1.campaign-archive1.com/?u=a&id=b") is False

    def test_list_manage_track_click_is_not_content(self):
        assert is_content_url("https://xx.list-manage.com/track/click?u=1") is False

    def test_mailto_is_not_content(self):
        assert is_content_url("mailto:someone@example.com") is False

    def test_image_url_is_not_content(self):
        assert is_content_url("https://cdn.example.com/logo.png") is False

    def test_patreon_post_is_content(self):
        assert (
            is_content_url("https://www.patreon.com/ieo/posts/ai-guang-tong-ye-166524353") is True
        )


class TestStripTrackingParamsExtra:
    def test_default_keeps_post_id(self):
        assert (
            strip_tracking_params("https://x.com/a/b?post_id=1&utm_source=n")
            == "https://x.com/a/b?post_id=1"
        )

    def test_extra_post_id_is_stripped(self):
        assert (
            strip_tracking_params(
                "https://x.com/a/b?post_id=1&utm_source=n",
                extra_params=frozenset({"post_id"}),
            )
            == "https://x.com/a/b"
        )

    def test_extra_c2id_and_media_id_stripped_keeps_ref(self):
        assert (
            strip_tracking_params(
                "https://x.com/a/b?c2id=Z&media_id=9&ref=keep",
                extra_params=frozenset({"c2id", "media_id"}),
            )
            == "https://x.com/a/b?ref=keep"
        )

    def test_extra_params_that_repeat_a_base_key_still_strip_it(self):
        assert (
            strip_tracking_params(
                "https://pjwu.test/p/1?fbclid=abc&post_id=9&ref=keep",
                extra_params=frozenset({"fbclid", "post_id"}),
            )
            == "https://pjwu.test/p/1?ref=keep"
        )

    def test_non_url_with_extra_params_unchanged(self):
        assert (
            strip_tracking_params("not a url at all", extra_params=frozenset({"post_id"}))
            == "not a url at all"
        )


class TestLinkRulesComeFromData:
    """The hosts and path shapes live in keywords.json; these pin what it means."""

    def test_a_share_host_is_rejected_only_on_its_own_share_path(self):
        assert is_content_url("https://www.linkedin.com/share/") is False
        assert is_content_url("https://www.linkedin.com/share/x") is False
        # path_segment_prefix, not a substring: a real article whose slug merely
        # starts with the same letters stays a content URL.
        assert is_content_url("https://www.linkedin.com/share-tips-for-writers") is True

    def test_a_path_that_sorts_before_a_rules_prefix_is_not_that_rule(self):
        from cyris.adapters.fetch.keywords import is_media_link

        assert is_content_url("https://www.linkedin.com/share/offsite") is False
        assert is_content_url("https://www.linkedin.com/pulse/an-article") is True
        assert is_media_link("youtube.com", "/shorts/a-clip") is True
        assert is_media_link("youtube.com", "/@channel") is False

    def test_every_share_host_in_the_data_is_actually_matched(self):
        for url in (
            "https://facebook.com/sharer/sharer.php?u=x",
            "https://www.linkedin.com/share/x",
            "https://t.me/share/url?url=x",
            "https://twitter.com/intent/tweet?url=x",
            "https://x.com/intent/post?url=x",
        ):
            assert is_content_url(url) is False, url

    def test_a_subdomain_of_a_rejected_host_is_rejected_too(self):
        assert is_content_url("https://us1.list-manage.com/subscribe") is False
        assert is_content_url("https://mailchi.mp/abc/issue") is False

    def test_the_tracking_redirect_target_param_comes_from_the_data(self):
        wrapped = "https://us1.list-manage.com/track/click?u=1&id=2&url=https%3A%2F%2Fe.com%2Fa"
        assert unwrap_tracking_redirect(wrapped) == "https://e.com/a"
        # Same host, not a click wrapper: left alone rather than half-parsed.
        assert unwrap_tracking_redirect("https://us1.list-manage.com/profile?u=1") == (
            "https://us1.list-manage.com/profile?u=1"
        )


def test_rss_worker_mirrors_base_tracking_params() -> None:
    """The Worker's hand-kept copy must equal keywords.json's list.

    A Worker bundle cannot import the Python package's data file, so the two
    lists are kept in step by hand. They key the same articles: the URL is D1's
    primary key on the Worker side and the dedup key in the article store, so a
    parameter stripped on one side and kept on the other stores one article twice.
    """
    import re
    from pathlib import Path

    from cyris.adapters.fetch.keywords import base_tracking_params

    parse_js = Path(__file__).resolve().parents[1] / "workers" / "rss" / "src" / "parse.js"
    match = re.search(r"const TRACKING_KEYS = new Set\(\[(.*?)\]\)", parse_js.read_text(), re.S)
    assert match, "TRACKING_KEYS not found in workers/rss/src/parse.js"
    assert set(re.findall(r'"([^"]+)"', match.group(1))) == set(base_tracking_params())


def test_click_wrapper_host_is_rejected_and_never_a_view_url() -> None:
    """view_url_hosts is deliberately narrower than reject_hosts.

    list-manage.com carries the tracking wrapper whose encoded target is the real
    mailchi link. Treating it as the public view URL would publish the per-recipient
    `e=` parameter, so it must fail both tests, not just the reject one.
    """
    from cyris.adapters.fetch.keywords import is_rejected_host, is_view_url_host

    assert is_rejected_host("us1.list-manage.com")
    assert not is_view_url_host("us1.list-manage.com")
    assert is_view_url_host("mailchi.mp")
    assert is_view_url_host("us7.campaign-archive3.com")


@pytest.mark.parametrize(
    ("url", "web"),
    [
        ("https://a.test/1", True),
        ("HTTP://a.test/1", True),
        ("javascript:alert(1)", False),
        ("data:text/html,x", False),
        ("newsletter:42", False),
        ("https:", False),
        ("/relative", False),
        ("http://[x/", False),
        ("", False),
    ],
)
def test_only_an_http_address_with_a_host_is_a_web_url(url: str, web: bool) -> None:
    assert is_web_url(url) is web
