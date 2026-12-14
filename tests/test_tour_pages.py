"""The tour is put into a drawn digest page at one anchor each, or the build stops (ADR-0093).

`tour_pages._dress` adds the tour's catalog file, stylesheet and stand-in to the head, the notice
for words that fail to load to the body, the Demo pill to the issue bar after the date and the page
script before the body's end. A template change that moved one of those anchors must fail the
build, never ship a demo page without the piece. These pages are written by hand, so the anchors
are what each test says, whatever the digest template draws. The invented next issue the
explainer replays is held too: each way's related row is one of its rows, or the build stops; and
so is chapter 3's invented chat: each item an answer cites is one of the issue's Topics cards.
"""

import json
import re

import pytest

from cyris.entrypoints import tour_pages

pytestmark = pytest.mark.unit

ISSUE_ID = (
    '<div class="issue-id"><span class="data">12/11</span><span class="label">0700</span></div>'
)
PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head><title>12/11</title></head>
<body class="digest">
<div class="issue-bar"><div class="issue-bar-inner">{ISSUE_ID}</div></div>
<main></main>
</body>
</html>
"""


def test_each_piece_goes_in_at_its_anchor() -> None:
    page = tour_pages._dress(PAGE, "en")

    assert page.index(f'<script src="{tour_pages.STUB}"></script>') < page.index("</head>")
    assert page.index('id="i18n-failed"') > page.index('<body class="digest">')
    assert '<span class="label">0700</span><span class="pill tour-badge"' in page
    assert page.index(f'src="{tour_pages.ENTRY}"') < page.index("</body>")


def test_a_template_without_the_issue_bars_date_is_refused() -> None:
    with pytest.raises(ValueError, match="0 the issue bar's date"):
        tour_pages._dress(PAGE.replace(ISSUE_ID, '<div class="issue-day">12/11</div>'), "en")


def test_a_date_the_pill_cannot_be_put_beside_is_refused() -> None:
    """The anchor is there, but its block now nests one of its own: where the date ends is not
    known, so the pill is not guessed into place."""
    nested = ISSUE_ID.replace("<span", "<div><span", 1).replace("</span>", "</span></div>", 1)

    with pytest.raises(ValueError, match="the issue bar's date"):
        tour_pages._dress(PAGE.replace(ISSUE_ID, nested), "en")


@pytest.mark.parametrize("anchor", ["</head>", "</body>"])
def test_a_template_with_an_anchor_twice_is_refused(anchor: str) -> None:
    with pytest.raises(ValueError, match=f"2 {anchor}"):
        tour_pages._dress(PAGE.replace(anchor, anchor + anchor), "en")


def test_a_template_without_a_body_is_refused() -> None:
    with pytest.raises(ValueError, match="0 <body>"):
        tour_pages._dress(PAGE.replace('<body class="digest">', ""), "en")


@pytest.mark.parametrize("related", [3, -1, "1", None])
def test_a_next_issue_whose_related_row_is_none_of_its_rows_stops_the_build(
    monkeypatch, related
) -> None:
    """The explainer moves the related row; an index outside the way's list would move nothing,
    and the build says which issue, which way and how many rows it has."""
    data = tour_pages._data()
    broken = {
        **data,
        "issues": {
            **data["issues"],
            "en": {
                **data["issues"]["en"],
                "next_issue": {
                    **data["issues"]["en"]["next_issue"],
                    "down": {**data["issues"]["en"]["next_issue"]["down"], "related": related},
                },
            },
        },
    }
    monkeypatch.setattr(tour_pages, "_data", lambda: broken)

    with pytest.raises(ValueError, match=r"issues\.en\.next_issue\.down\.related .* 3 rows"):
        tour_pages._tour_data("en")


def test_each_catalogs_next_issue_names_a_related_row_of_each_way() -> None:
    for tag in tour_pages._data()["issues"]:
        assert tour_pages._next_issue(tag) == tour_pages._data()["issues"][tag]["next_issue"]


@pytest.mark.parametrize(
    ("where", "change"),
    [
        ("digest.cites[1]", lambda chat: chat["digest"]["cites"][1].update(topic=3)),
        ("history.topic", lambda chat: chat["history"].update(topic=-1)),
        ("history.topic", lambda chat: chat["history"].update(topic="1")),
    ],
)
def test_a_chat_citing_no_topics_card_stops_the_build(monkeypatch, where, change) -> None:
    """Chapter 3 lights the Topics card an answer cites; an index past the cards would light
    nothing, and the build says which catalog, which answer and how many cards there are."""
    data = tour_pages._data()
    chat = json.loads(json.dumps(data["issues"]["en"]["ai_chat"]))
    change(chat)
    broken = {**data, "issues": {**data["issues"], "en": {**data["issues"]["en"], "ai_chat": chat}}}
    monkeypatch.setattr(tour_pages, "_data", lambda: broken)

    with pytest.raises(ValueError, match=rf"issues\.en\.ai_chat\.{re.escape(where)} .* 3 Topics"):
        tour_pages._tour_data("en")


def test_each_catalogs_chat_cites_its_own_topics_cards() -> None:
    for tag in tour_pages._data()["issues"]:
        assert tour_pages._ai_chat(tag) == tour_pages._data()["issues"][tag]["ai_chat"]


def test_the_settings_answers_read_no_key_of_the_builds_environment(monkeypatch) -> None:
    """A provider key or Clef's token in the environment the build runs in changes nothing the demo
    settings page answers, and is back in the environment afterwards."""
    clean = tour_pages.settings_answers("en")
    names = ["ANTHROPIC_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_AI_TOKEN"]
    for name in names:
        monkeypatch.setenv(name, "set-by-the-build-machine")

    assert tour_pages.settings_answers("en") == clean
    assert all(tour_pages.os.environ[name] == "set-by-the-build-machine" for name in names)


def test_the_keys_are_put_back_when_the_answers_fail(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set-by-the-build-machine")
    monkeypatch.setattr(tour_pages, "TriageServer", lambda **_: 1 / 0)

    with pytest.raises(ZeroDivisionError):
        tour_pages.settings_answers("en")
    assert tour_pages.os.environ["ANTHROPIC_API_KEY"] == "set-by-the-build-machine"
