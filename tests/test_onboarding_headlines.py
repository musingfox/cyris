"""The opening's headline pool: generic samples, each under a topic label.

`docs/design/ui-language.md` §6 *onboarding* flows headlines into the logo, each with a
topic label above it, and never draws one title twice at once; the page enforces the second
by choosing distinct entries, which holds only while no two entries share a title.
"""

import json
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.guard]

SRC = Path(__file__).resolve().parents[1] / "src" / "cyris"
# The most headlines the stage draws at once (12 at 600px and wider): the pool must hold that many.
MOST_ON_STAGE = 12


def _headlines() -> list[dict]:
    return json.loads((SRC / "onboarding_headlines.json").read_text())["headlines"]


def test_every_entry_is_a_label_and_a_title() -> None:
    entries = _headlines()
    assert entries, "the pool is empty"
    bad = [
        e
        for e in entries
        if set(e) != {"label", "title"} or not e["label"].strip() or not e["title"].strip()
    ]
    assert bad == []


def test_no_label_is_the_name_of_a_catalog_feed() -> None:
    catalog = {e["name"] for e in json.loads((SRC / "onboarding_feeds.json").read_text())["feeds"]}
    assert sorted({e["label"] for e in _headlines()} & catalog) == []


def test_no_two_entries_share_a_title() -> None:
    titles = [e["title"] for e in _headlines()]
    assert len(titles) == len(set(titles))


def test_the_pool_holds_what_the_widest_stage_draws() -> None:
    assert len(_headlines()) >= MOST_ON_STAGE
