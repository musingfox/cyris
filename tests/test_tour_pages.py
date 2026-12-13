"""The tour is put into a drawn digest page at one anchor each, or the build stops (ADR-0092).

`tour_pages._dress` adds the tour's catalog file, stylesheet and stand-in to the head, the notice
for words that fail to load to the body, the Demo pill to the issue bar after the date and the page
script before the body's end. A template change that moved one of those anchors must fail the
build, never ship a demo page without the piece. These pages are written by hand, so the anchors
are what each test says, whatever the digest template draws.
"""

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
