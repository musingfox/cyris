"""Reader journeys: what a reader does and sees, written in tests/e2e/features/*.feature.

Each step reaches cyris only through `e2e.editions`, which runs the edition the `edition`
fixture names behind the proxy and its fakes. A Then holds what the reader can see. What the
fakes received is checked after every journey, in the scenario's own test body, as
docs/spec/e2e-asserts-what-the-fakes-received.md requires of every end-to-end test.
"""

import html
import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import pytest
from e2e import editions
from pytest_bdd import given, parsers, scenario, then, when

from cyris.i18n import translator

pytestmark = pytest.mark.e2e

FEATURES = "e2e/features"
# Hours before the start, each inside the run's 24-hour window.
NEW_ARTICLE_AGES = (1, 2, 3)


# The editions each journey runs on (tests/e2e/editions.py).
FIRST_ISSUE_EDITIONS = ["local", "hosted", "hosted-browser"]
ADDING_A_FEED_EDITIONS = ["local", "hosted"]
DAILY_ISSUE_EDITIONS = ["local", "hosted"]
PRIVATE_ISSUES_EDITIONS = ["hosted"]
ISSUE_MAIL_EDITIONS = ["hosted"]
NEWSLETTER_INBOX_EDITIONS = ["hosted"]
STOPPING_A_NEWSLETTER_EDITIONS = ["hosted"]
AI_TOOL_EDITIONS = ["hosted"]
AI_TOOL_SOURCE_EDITIONS = ["hosted"]
VOTING_EDITIONS = ["local", "hosted"]
SIGNING_IN_EDITIONS = ["hosted"]
CHANGING_FEEDS_EDITIONS = ["local", "hosted"]
DELETING_AN_ACCOUNT_EDITIONS = ["hosted"]


@pytest.fixture
def edition(request) -> editions.Edition:
    return editions.EDITIONS[request.param]


@pytest.fixture
def limits() -> dict[str, timedelta]:
    return editions.LIMITS


def _feed(host: str, called: str) -> editions.Feed:
    now = datetime.now(UTC)
    return editions.Feed(
        # The fakes' channel title, which the feed check names a feed by.
        name="e2e feed",
        url=f"https://{host}/rss",
        items=tuple(
            {
                "title": f"{called} article {hours}h",
                "url": f"https://news.e2e.test/posts/{called.lower()}-{hours}",
                "content": f"The article from {hours} hours ago, short enough to be a teaser.",
                "published_at": (now - timedelta(hours=hours)).isoformat(),
            }
            for hours in NEW_ARTICLE_AGES
        ),
    )


@pytest.fixture
def feed() -> editions.Feed:
    return _feed("feeds.e2e.test", "Journey")


@pytest.fixture
def other_feed() -> editions.Feed:
    """A feed whose articles no other feed holds, so an issue showing one was made from it."""
    return _feed("other-feeds.e2e.test", "Elsewhere")


@pytest.fixture
def removed_feed() -> editions.Feed:
    return _feed("removed-feeds.e2e.test", "Unwanted")


@pytest.fixture
def page() -> editions.Page:
    """A publisher's home page that links no feed."""
    return editions.Page(
        url="https://www.e2e.test/",
        html="<!doctype html><html><head><title>A publisher</title></head>"
        "<body><p>Posts, and no feed.</p></body></html>",
    )


@pytest.fixture
def newsletters() -> tuple[editions.Newsletter, editions.Newsletter]:
    """Two issues of one newsletter."""
    return tuple(
        editions.Newsletter(
            sender="editor@letters.e2e.test",
            subject=f"The {which} letter",
            text=f"This is the {which} letter of the week, with no web version of its own.",
        )
        for which in ("first", "second")
    )


@pytest.fixture
def reader(edition, feed, other_feed, removed_feed, page, newsletters, tmp_path):
    web = [feed, other_feed, removed_feed, page, *newsletters]
    with edition.new_reader(tmp_path, web=web) as reader:
        yield reader


@pytest.mark.parametrize("edition", FIRST_ISSUE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/first_issue.feature",
    "A reader with no sources gets a first issue from the feed they add",
)
def test_first_issue(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", ADDING_A_FEED_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/adding_a_feed.feature",
    "A page with no feed is refused and not saved",
)
def test_a_page_with_no_feed(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DAILY_ISSUE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/daily_issue.feature",
    "The issue is in the archive soon after the reader's hour",
)
def test_daily_issue(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DAILY_ISSUE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/daily_issue.feature",
    "A day with nothing new makes no issue",
)
def test_a_day_with_nothing_new(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DAILY_ISSUE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/daily_issue.feature",
    "A reader who moves their hour to later the same day gets another issue",
)
def test_moving_the_hour(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DAILY_ISSUE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/daily_issue.feature",
    "The hour a reader moved away from makes no issue",
)
def test_the_old_hour(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", PRIVATE_ISSUES_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/private_issues.feature",
    "A reader cannot open another reader's issue",
)
def test_private_issues(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", ISSUE_MAIL_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/issue_mail.feature",
    "A reader who gets issues by mail is mailed the day's issue",
)
def test_issue_mail(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", ISSUE_MAIL_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/issue_mail.feature",
    "A reader who moves their hour to later the same day is mailed that issue too",
)
def test_issue_mail_after_moving_the_hour(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", NEWSLETTER_INBOX_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/newsletter_inbox.feature",
    "Gmail's verification mail is in the inbox and in no issue",
)
def test_newsletter_inbox(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", STOPPING_A_NEWSLETTER_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/stopping_a_newsletter.feature",
    "A stopped sender's mail is in no later issue",
)
def test_stopping_a_newsletter(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", AI_TOOL_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/reading_from_an_ai_tool.feature",
    "A disconnected AI tool reads nothing more",
)
def test_reading_from_an_ai_tool(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", AI_TOOL_SOURCE_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/adding_a_source_from_an_ai_tool.feature",
    "A feed the AI tool adds is in the next issue",
)
def test_adding_a_source_from_an_ai_tool(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", VOTING_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/voting_on_a_story.feature",
    "A vote stays on its story and leaves the issue as it was",
)
def test_voting_on_a_story(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DELETING_AN_ACCOUNT_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/deleting_an_account.feature",
    "A reader's account is paused, then gone",
)
def test_deleting_an_account(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DELETING_AN_ACCOUNT_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/deleting_an_account.feature",
    "A reader who cancels the deletion reads on",
)
def test_cancelling_a_deletion(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", DELETING_AN_ACCOUNT_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/deleting_an_account.feature",
    "A reader is reminded before their account is deleted",
)
def test_reminded_of_a_deletion(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", SIGNING_IN_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/signing_in.feature",
    "A reader who signed out signs in again with a mailed link",
)
def test_signing_in_again(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", SIGNING_IN_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/signing_in.feature",
    "Someone new asks for a link when every place is taken",
)
def test_no_place_to_sign_up(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", CHANGING_FEEDS_EDITIONS, indirect=True)
@scenario(
    f"{FEATURES}/changing_feeds.feature",
    "The next issue is made from the feeds the reader kept",
)
def test_changing_feeds(reader) -> None:
    reader.assert_what_the_fakes_received()


@pytest.mark.parametrize("edition", ["local"], indirect=True)
def test_without_the_feeds_fake_the_feed_is_never_added(edition, feed, tmp_path) -> None:
    """Self-check: with no fake serving the feed, the feed check's request is left unclaimed,
    nothing is saved, and the check every journey ends on fails
    (docs/spec/e2e-egress-fails-closed.md)."""
    with edition.new_reader(tmp_path, web=[]) as reader:
        with pytest.raises(AssertionError, match="/api/onboarding/feed-check"):
            reader.add_feed(feed)
        assert reader.sources() == []
        with pytest.raises(
            AssertionError, match=r"requests no fake claims: \['GET feeds\.e2e\.test/rss"
        ):
            reader.assert_what_the_fakes_received()


@given("a reader with no sources")
def _(reader) -> None:
    assert reader.sources() == []


@given("a reader whose issues come out at this hour")
def _(reader) -> None:
    reader.choose_this_hour()


@given("a reader who forwards their newsletters from Gmail")
def _(reader) -> None:
    assert reader.inbox() == []


@given("a reader whose issue shows a newsletter from a new sender", target_fixture="issue")
def _(reader, other_feed, newsletters, limits) -> editions.Issue:
    reader.choose_an_hour_to_come()
    reader.add_feed(other_feed)
    reader.is_mailed(newsletters[0])
    reader.start_first_issue()
    issue = reader.first_issue_within(limits["first issue limit"])
    assert issue.ready, issue.diagnostics
    assert newsletters[0].subject in issue.page
    return issue


@given("a reader with an issue")
def _(reader, feed, limits) -> None:
    reader.choose_an_hour_to_come()
    reader.add_feed(feed)
    reader.start_first_issue()
    issue = reader.first_issue_within(limits["first issue limit"])
    assert issue.ready, issue.diagnostics


def _todays_issue_an_hour_ago(reader, feed, limits) -> None:
    """The first issue, which takes today's date once the hour the basics chose has begun."""
    reader.add_feed(feed)
    reader.start_first_issue()
    issue = reader.first_issue_within(limits["first issue limit"])
    assert issue.ready, issue.diagnostics
    reader.an_hour_since_their_issue()


@given("a reader whose issue of today came out an hour ago")
def _(reader, feed, limits) -> None:
    _todays_issue_an_hour_ago(reader, feed, limits)


@given("a reader who was mailed today's issue an hour ago")
def _(reader, feed, limits) -> None:
    reader.get_issues_by_mail()
    _todays_issue_an_hour_ago(reader, feed, limits)


@when("they move their hour to later today", target_fixture="had")
def _(reader) -> set[str]:
    """The addresses in their archive before it."""
    had = set(reader.issue_pages())
    reader.choose_this_hour()
    assert had == set(reader.todays_pages()) != set()
    return had


@when("they move their hour to one still to come", target_fixture="had")
def _(reader) -> set[str]:
    """The addresses in their archive before it."""
    had = set(reader.issue_pages())
    assert had
    reader.choose_an_hour_to_come()
    return had


@given("every place in the beta is taken")
def _(reader) -> None:
    reader.every_place_is_taken()


@given("an AI tool they connected to their digest", target_fixture="tool")
def _(reader) -> editions.AiTool:
    return reader.connect_an_ai_tool()


@given("a reader who gets their issues by mail")
def _(reader) -> None:
    reader.choose_this_hour()
    reader.get_issues_by_mail()


@given("a feed with new articles among their sources")
@when("they add a feed with new articles")
def _(reader, feed) -> None:
    reader.add_feed(feed)


@when("they add the address of a page that links no feed", target_fixture="told")
def _(reader, page) -> str:
    return reader.add_address(page.url)


@when("they start the first issue")
def _(reader) -> None:
    reader.start_first_issue()


@given("two readers who each have an issue", target_fixture="other_reader")
def _(reader, feed, other_feed, limits) -> editions.Reader:
    other = reader.another_reader()
    for each, theirs in ((reader, feed), (other, other_feed)):
        each.add_feed(theirs)
        each.start_first_issue()
        issue = each.first_issue_within(limits["first issue limit"])
        assert issue.ready, issue.diagnostics
    return other


@when("one opens the address of the other's issue", target_fixture="shown")
def _(reader, other_reader, other_feed) -> dict[str, str]:
    """Each page of the other's issue, every one of which shows the other its articles."""
    theirs = other_reader.issue_pages()
    assert theirs
    for path, page in theirs.items():
        assert all(item["title"] in page for item in other_feed.items), path
    return {path: reader.shown_at(path) for path in theirs}


@when("Gmail sends its verification mail to their Cyris address", target_fixture="mailed")
def _(reader) -> editions.Verification:
    return reader.gmail_asks_to_verify()


@when("they stop that sender from the issue")
def _(reader, issue, newsletters) -> None:
    reader.stop_sender(issue, newsletters[0].sender)


@when("the sender mails another newsletter", target_fixture="mailed")
def _(reader, newsletters) -> editions.Newsletter:
    reader.is_mailed(newsletters[1])
    return newsletters[1]


@when("the tool asks for the latest issue", target_fixture="answered")
def _(tool) -> tuple[str, str]:
    return tool.latest_issue()


@when("the tool adds a feed with new articles")
def _(tool, other_feed) -> None:
    tool.add_feed(other_feed)


@when("they disconnect all AI tools")
def _(reader) -> None:
    reader.disconnect_all_ai_tools()


@when("they sign out", target_fixture="signed_out_of")
def _(reader) -> str:
    """The address of their issue, which was open to them until then."""
    path = min(reader.issue_pages(), key=len)
    reader.sign_out()
    return path


@when("they ask there for a sign-in link and open it", target_fixture="landed")
def _(reader, signed_out_of) -> str:
    reader.ask_for_a_link(reader.sent_to(signed_out_of))
    return reader.open_the_mailed_link()


@when("someone new opens the sign-in page", target_fixture="sign_in_page")
def _(reader) -> str:
    return reader.sign_in_page()


@when("they and the reader each ask for a sign-in link", target_fixture="told_each")
def _(reader) -> tuple[editions.Told, editions.Told]:
    # The newcomer first: a mail to them would be out by the time the reader's is.
    return reader.someone_new_asks_for_a_link(), reader.ask_for_a_link()


@given("their next issue is due this hour")
def _(reader) -> None:
    reader.choose_this_hour()


@when("one deletes their account with the link they are mailed", target_fixture="signed_out_of")
@when("they delete their account with the link they are mailed", target_fixture="signed_out_of")
def _(reader) -> str:
    """The address of their issue, which was open to them until then."""
    path = min(reader.issue_pages(), key=len)
    reader.delete_account()
    return path


@when("another newsletter is sent to their address")
def _(reader, newsletters) -> None:
    reader.is_mailed(newsletters[1])


@when("their hour comes, and a newsletter to their address")
def _(reader, newsletters) -> None:
    reader.hour_comes_while_paused(newsletters[0])


@when("they cancel the deletion on the page they are shown")
def _(reader, signed_out_of) -> None:
    paused = reader.paused_at(signed_out_of)
    assert paused.offers_to_cancel
    reader.cancel_deletion(paused.page)


@when(
    parsers.re(r"it is <(?P<limit>[^>]+)> before the day it is deleted"),
    target_fixture="due_day",
)
def _(reader, limits, limit) -> str:
    return reader.deletion_is_near(limits[limit])


@when("that day comes")
def _(reader) -> None:
    reader.deletion_day_comes()


@when("they and the other reader each ask for a sign-in link")
def _(reader, other_reader) -> None:
    # The deleted one first: a mail to them would be out by the time the other's is.
    reader.ask_for_a_link_in_vain()
    other_reader.ask_for_a_link()


@when("they vote a story down", target_fixture="voted_on")
def _(reader, feed) -> tuple[str, str]:
    """The issue's address, and its page before the vote."""
    path = min(reader.issue_pages(), key=len)
    before, votes = reader.opened(path)
    assert votes == {}
    reader.vote_down(path, feed.items[0])
    return path, before


@when("they open the issue again", target_fixture="opened")
def _(reader, voted_on) -> tuple[str, dict[str, str]]:
    return reader.opened(voted_on[0])


@when("they add another feed with new articles")
def _(reader, other_feed) -> None:
    reader.add_feed(other_feed)


@when("they add two more feeds with new articles")
def _(reader, other_feed, removed_feed) -> None:
    reader.add_feed(other_feed)
    reader.add_feed(removed_feed)


@when("the old hour comes")
@when("an hour passes before their issue is due")
def _(reader) -> None:
    reader.an_hour_passes()


@when("they remove one of the two")
def _(reader, removed_feed) -> None:
    reader.remove_feed(removed_feed)


@when("their next issue is made", target_fixture="next_issue")
def _(reader, limits) -> editions.Issue:
    reader.choose_this_hour()
    reader.hour_comes()
    issue = reader.todays_issue_within(limits["on-time limit"])
    assert issue.ready, issue.diagnostics
    return issue


@when("their next hour comes, with nothing new since", target_fixture="had")
def _(reader) -> set[str]:
    """The addresses in their archive before it."""
    had = set(reader.issue_pages())
    assert had
    reader.choose_this_hour()
    reader.hour_comes()
    reader.hour_is_over()
    return had


@then("their archive lists the issue they had, and no other")
def _(reader, had) -> None:
    assert set(reader.issue_pages()) == had


@when("the hour comes")
@when("their hour comes")
def _(reader) -> None:
    reader.hour_comes()


@then(
    parsers.re(r"within <(?P<limit>[^>]+)> the archive lists today's issue"),
    target_fixture="issue",
)
def _(reader, limits, limit) -> editions.Issue:
    issue = reader.todays_issue_within(limits[limit])
    assert issue.ready, issue.diagnostics
    return issue


@then(
    parsers.re(r"within <(?P<limit>[^>]+)> the archive lists another issue of today's"),
    target_fixture="issue",
)
def _(reader, had, limits, limit) -> editions.Issue:
    issue = reader.todays_issue_within(limits[limit], besides=had)
    assert issue.ready, issue.diagnostics
    return issue


@then("it shows the added feed's articles, and not the earlier issue's")
def _(issue, feed, other_feed) -> None:
    shown = [issue.text, issue.html] if isinstance(issue, editions.Mail) else [issue.page]
    for each in shown:
        assert all(item["title"] in each for item in other_feed.items), each
        assert not any(item["title"] in each for item in feed.items), each


@then(
    parsers.re(r"within <(?P<limit>[^>]+)> they are mailed another issue"),
    target_fixture="issue",
)
def _(reader, limits, limit) -> editions.Mail:
    return reader.mailed_issue_within(limits[limit])


@then("its link opens an issue they did not have")
def _(reader, had, issue, other_feed) -> None:
    path = reader.issue_link(issue)
    page = reader.issue_pages()[path]
    assert path not in had
    assert all(item["title"] in page for item in other_feed.items), path


@then("the issue they had is open to them as before")
def _(reader, had, feed, other_feed) -> None:
    pages = reader.issue_pages()
    assert had < pages.keys()
    for path in had:
        assert all(item["title"] in pages[path] for item in feed.items), path
        assert not any(item["title"] in pages[path] for item in other_feed.items), path


@then(
    parsers.re(r"within <(?P<limit>[^>]+)> their first issue is ready"),
    target_fixture="issue",
)
def _(reader, limits, limit) -> editions.Issue:
    issue = reader.first_issue_within(limits[limit])
    assert issue.ready, issue.diagnostics
    return issue


@then(
    parsers.re(r"within <(?P<limit>[^>]+)> they are mailed today's issue"),
    target_fixture="mail",
)
def _(reader, limits, limit) -> editions.Mail:
    return reader.mailed_issue_within(limits[limit])


@then("the mail shows the feed's new articles")
def _(mail, feed) -> None:
    for item in feed.items:
        assert item["title"] in mail.html
        assert item["title"] in mail.text


@then("its link opens that issue")
def _(reader, mail, feed) -> None:
    path = reader.issue_link(mail)
    # The one issue there is, so the one the mail was made from.
    assert path in reader.issue_pages()
    page = reader.shown_at(path)
    assert all(item["title"] in page for item in feed.items), path
    subject = translator(editions.UI_LANGUAGE)("mail.subject", issue="\n")
    named = mail.subject.removeprefix(subject.rstrip())
    assert named != mail.subject and named.strip() in page, mail.subject


@then("it says how to stop these mails")
def _(reader, mail) -> None:
    label = translator(editions.UI_LANGUAGE)("issue_mail.unsubscribe")
    stops = re.search(rf"{re.escape(label)}: ({re.escape(editions.READER_ORIGIN)}/\S+)", mail.text)
    assert stops, mail.text
    assert f'href="{stops[1]}">{label}</a>' in html.unescape(mail.html), mail.html
    assert reader.shown_at(stops[1].removeprefix(editions.READER_ORIGIN))


@then("it shows the feed's new articles")
def _(issue, feed) -> None:
    for item in feed.items:
        assert item["title"] in issue.page, issue.diagnostics


@then(parsers.re(r"within <(?P<limit>[^>]+)> it is in their inbox"))
def _(reader, mailed, limits, limit) -> None:
    deadline = time.monotonic() + limits[limit].total_seconds()
    while not (waiting := reader.inbox()) and time.monotonic() < deadline:
        time.sleep(editions.POLL_SECONDS)
    [mail] = waiting
    assert (mail["sender"], mail["subject"]) == (mailed.sender, mailed.subject)
    assert mail["codes"] == [mailed.code]
    assert mail["confirm"]["url"] == mailed.link
    # The page shows the one it confirms with only in a mail with no code, and its links always.
    assert mailed.link in [link["url"] for link in mail["links"]]


@then("it shows the feed's articles, and not that mail")
def _(reader, mailed, feed) -> None:
    pages = reader.todays_pages()
    assert pages
    for path, page in pages.items():
        assert all(item["title"] in page for item in feed.items), path
        for mark in mailed.marks:
            assert mark not in page, path


@then("the feed is among their sources")
def _(reader, other_feed) -> None:
    assert urlsplit(other_feed.url).hostname in reader.sources()


@then("it shows the articles of the feed the tool added")
def _(next_issue, other_feed) -> None:
    for item in other_feed.items:
        assert item["title"] in next_issue.page


@then("it gets their latest issue and its link")
def _(reader, answered, feed) -> None:
    text, link = answered
    page = reader.shown_at(link)
    for item in feed.items:
        assert item["title"] in text
        assert item["title"] in page


@then("the tool can read nothing of theirs")
def _(tool) -> None:
    assert tool.is_shut_out()


@then("it shows the articles of the feed they kept")
def _(next_issue, other_feed) -> None:
    assert all(item["title"] in next_issue.page for item in other_feed.items), next_issue.page


@then("it shows none of the feed they removed")
def _(reader, removed_feed) -> None:
    pages = reader.todays_pages()
    assert pages
    for path, page in pages.items():
        assert not any(item["title"] in page for item in removed_feed.items), path


@then("their issue asks them to sign in")
def _(reader, signed_out_of) -> None:
    assert reader.sent_to(signed_out_of) == f"/login?next={quote(signed_out_of, safe='')}"


@then(
    "each of their pages says when it will be deleted, and offers to cancel", target_fixture="day"
)
def _(reader, signed_out_of, feed) -> str:
    """Their issue, its raw page, their archive and their settings."""
    days = set()
    for path in (signed_out_of, f"{signed_out_of}-raw", "/issues", "/settings"):
        paused = reader.paused_at(path)
        assert paused.offers_to_cancel, path
        assert not any(item["title"] in paused.page for item in feed.items), path
        days.add(paused.deleted_from)
    [day] = days
    assert day in reader.days_a_deletion_asked_for_now_is_due()
    return day


@then("they are mailed the same day")
def _(reader, day) -> None:
    t = translator(editions.UI_LANGUAGE)
    mail = reader.mailed_that_it_is_paused()
    assert mail.subject == t("account_mail.pending_subject", date=day)
    assert t("account_mail.pending_body", date=day) in mail.text


@then("they are mailed that day, and how to cancel, once")
def _(reader, due_day) -> None:
    t = translator(editions.UI_LANGUAGE)
    mail = reader.reminded_once()
    assert mail.subject == t("account_mail.reminder_subject", date=due_day)
    assert t("account_mail.reminder_body", date=due_day) in mail.text
    sign_in = f"{editions.READER_ORIGIN}/login"
    assert t("account_mail.cancel_how", login=sign_in) in mail.text


@then("the issue they had is open to them again, and no other was made")
def _(reader, signed_out_of, feed) -> None:
    pages = reader.issue_pages()
    assert all(path.startswith(signed_out_of) for path in pages), pages.keys()
    assert all(item["title"] in pages[signed_out_of] for item in feed.items)


@then("it shows the added feed's articles and that newsletter, and not the first")
def _(reader, other_feed, newsletters) -> None:
    pages = reader.todays_pages()
    assert pages
    for path, page in pages.items():
        assert all(item["title"] in page for item in other_feed.items), path
        assert newsletters[1].subject in page, path
        assert newsletters[0].subject not in page, path


@then("only the other reader is mailed one")
def _(reader) -> None:
    assert reader.mailed_a_link() == [editions.OTHER_READER_EMAIL]


@then("the other reader still has their issue")
def _(other_reader, other_feed) -> None:
    pages = other_reader.issue_pages()
    assert pages
    for path, page in pages.items():
        assert all(item["title"] in page for item in other_feed.items), path


@then("it takes them back to their issue")
def _(reader, signed_out_of, landed, feed) -> None:
    assert landed == signed_out_of
    page = reader.shown_at(landed)
    assert all(item["title"] in page for item in feed.items), page


@then("it says a new address cannot sign up, and links the waitlist")
def _(sign_in_page) -> None:
    t = translator(editions.UI_LANGUAGE)
    assert t("sign_in.full_notice") in html.unescape(sign_in_page), sign_in_page
    assert f'href="{editions.WAITLIST}"' in sign_in_page, sign_in_page


@then("both are told the same, that a link comes if the address can sign in")
def _(told_each) -> None:
    newcomer, reader = told_each
    assert newcomer == reader
    sent = translator(editions.UI_LANGUAGE)("sign_in.sent", minutes=editions.LINK_MINUTES)
    assert sent in html.unescape(newcomer.page), newcomer.page


@then("only the reader is mailed a link, which still signs them in")
def _(reader) -> None:
    assert reader.mailed_a_link() == [editions.READER_EMAIL]
    reader.open_the_mailed_link()
    assert reader.sources() == []


@then("it is as it was, with their vote on the story")
def _(opened, voted_on, feed) -> None:
    assert opened == (voted_on[1], {feed.items[0]["url"]: "down"})


@then("the earlier issue still shows their vote")
def _(reader, voted_on, feed) -> None:
    _, votes = reader.opened(voted_on[0])
    assert votes == {feed.items[0]["url"]: "down"}


@then("they see nothing of the other's issue")
def _(shown, other_feed) -> None:
    for path, page in shown.items():
        for item in other_feed.items:
            assert item["title"] not in page, path
            assert item["url"] not in page, path


@then("they are told there is no feed there")
def _(reader, told, page) -> None:
    assert told == reader.told_no_feed(page.url)


@then("they still have no sources")
def _(reader) -> None:
    assert reader.sources() == []
