"""The interest map's layout, run as the page runs it: vendored d3-force, then the layout script.

Both files are the ones the page inlines (`INTEREST_SCRIPTS`), loaded into node one after the
other, so the code under test is the shipped code and no copy of it. The graphs are synthetic
(`interest_graphs`), with tags `t00` to `t59`: groups of tags that co-occur mostly within their
group, one tag that co-occurs with most, two trees, disjoint pairs, and trees with a third of the
tags left alone. Others carry long tags: generic technical words, 60 tags of 15 to 26 characters
with 8% of their pairs co-occurring, and one tag longer than the frame. Each is drawn from a
seed, so every run lays out the same graphs. The criteria are the ones the owner chose the
star chart by (2026-11-30): circles of radius 14 never overlap and stay inside the frame, one
graph always lands on the same positions, and co-occurring groups sit apart; and, since tags as
long as real ones once drew over each other, no label box meets another or a star, every one is
inside the frame, and a label too long is cut with an ellipsis. The long-tagged graphs are laid
out at every type scale.

It runs one repo module, the layout script, behind the vendored bundle it reads: the page is
rendered only to read the label's size from its stylesheet, a fixture input.
"""

import json
import math
import os
import re
import shutil
import subprocess
from functools import cache
from itertools import combinations
from typing import get_args

import pytest
from interest_graphs import GRAPHS, WORDED

from cyris.adapters.output.html_digest import (
    INTEREST_MAP_HEIGHT,
    INTEREST_MAP_WIDTH,
    INTEREST_SCRIPTS,
    HtmlDigestWriter,
)
from cyris.config import DigestConfig
from cyris.domain.interest_graph import InterestGraph, InterestNode

pytestmark = pytest.mark.unit

# The criteria's circle: each centre at least two radii from every other, one from the frame.
RADIUS = 14
# A tag's three nearest tags, by distance and then by tag order, and the share of them that must
# be of its own group, on average over the graph.
NEAREST = 3
PURITY = 0.9
GROUPED = ["two-30", "two-60", "three-30", "three-60", "trees-30", "trees-60"]
# A Geist Mono glyph's advance and the label's letter spacing, in em: the least width a label's
# box may have to hold its tag.
GLYPH_EM = 0.6 + 0.06
ELLIPSIS = "\u2026"
TYPE_SCALES = get_args(DigestConfig.model_fields["type_scale"].annotation)
# Loads the vendored d3-force and the layout script, as the page's two first scripts, then lays
# out each job's graph `runs` times at its label size and prints every answer.
RUN_LAYOUT = """
const fs = require("node:fs");
const vm = require("node:vm");
const {scripts, jobs, width, height} = JSON.parse(fs.readFileSync(0, "utf8"));
for (const script of scripts) {
    vm.runInThisContext(fs.readFileSync(script, "utf8"), {filename: script});
}
const out = {};
for (const {key, tags, edges, size, runs} of jobs) {
    out[key] = Array.from({length: runs}, () => interestLayout(tags, edges, width, height, size));
}
console.log(JSON.stringify(out));
"""


def _label_size() -> float:
    """The label's font size at type scale 1, as the interest page's stylesheet sets it."""
    page = HtmlDigestWriter("unused").render_interest(
        InterestGraph(nodes=[InterestNode("a", 1, 0, "up", 0.0)], edges=[]),
        holds_active=False,
        generated_at="",
        clock_days=7,
    )
    rule = re.search(r"\.graph-name \{[^}]*font-size: calc\(([\d.]+)px \* var\(--type-scale", page)
    assert rule is not None
    return float(rule.group(1))


LABEL_SIZE = _label_size()
# Every graph at type scale 1, twice, and the long-labelled ones once more at each other scale.
SCALED = [
    (name, scale)
    for name in sorted(GRAPHS)
    for scale in TYPE_SCALES
    if scale == 1 or name in WORDED
]


@cache
def _layouts() -> dict[str, list[dict]]:
    if shutil.which("node") is None:
        assert not os.environ.get("CI"), "CI must provide node"
        pytest.skip("node missing")
    jobs = [
        {
            "key": f"{name}@{scale}",
            "tags": GRAPHS[name]["tags"],
            "edges": GRAPHS[name]["edges"],
            "size": LABEL_SIZE * scale,
            "runs": 2 if scale == 1 else 1,
        }
        for name, scale in SCALED
    ]
    request = {
        "scripts": [str(path) for path in INTEREST_SCRIPTS[:2]],
        "jobs": jobs,
        "width": INTEREST_MAP_WIDTH,
        "height": INTEREST_MAP_HEIGHT,
    }
    result = subprocess.run(
        ["node", "-e", RUN_LAYOUT],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def _layout(name: str, scale: float = 1) -> dict:
    return _layouts()[f"{name}@{scale}"][0]


def _centres(name: str, scale: float = 1) -> list[tuple[float, float]]:
    first = _layout(name, scale)["centres"]
    return [tuple(first[tag]) for tag in GRAPHS[name]["tags"]]


def _boxes(name: str, scale: float) -> list[tuple[float, float, float, float]]:
    labels = _layout(name, scale)["labels"]
    return [tuple(labels[tag]["box"]) for tag in GRAPHS[name]["tags"]]


def _scaled_id(case: tuple[str, float]) -> str:
    return f"{case[0]}@{case[1]}"


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_no_two_circles_overlap(case: tuple[str, float]) -> None:
    centres = _centres(*case)

    closest = min(math.dist(a, b) for a, b in combinations(centres, 2))

    assert closest >= 2 * RADIUS


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_every_circle_is_inside_the_frame(case: tuple[str, float]) -> None:
    for x, y in _centres(*case):
        assert RADIUS <= x <= INTEREST_MAP_WIDTH - RADIUS
        assert RADIUS <= y <= INTEREST_MAP_HEIGHT - RADIUS


@pytest.mark.parametrize("name", sorted(GRAPHS))
def test_one_graph_lays_out_the_same_twice(name: str) -> None:
    first, second = _layouts()[f"{name}@1"]

    assert len(first["centres"]) == len(GRAPHS[name]["tags"])
    assert first == second


@pytest.mark.parametrize("name", GROUPED)
def test_co_occurring_groups_sit_apart(name: str) -> None:
    tags, group = GRAPHS[name]["tags"], GRAPHS[name]["group"]
    centres = _centres(name)
    shares = []
    for i, centre in enumerate(centres):
        others = sorted(
            (j for j in range(len(tags)) if j != i),
            key=lambda j: (math.dist(centre, centres[j]), j),
        )
        shares.append(sum(group[tags[j]] == group[tags[i]] for j in others[:NEAREST]) / NEAREST)

    assert sum(shares) / len(shares) >= PURITY


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_no_two_labels_overlap(case: tuple[str, float]) -> None:
    boxes = _boxes(*case)

    for (ax, ay, aw, ah), (bx, by, bw, bh) in combinations(boxes, 2):
        apart_x = min(ax + aw, bx + bw) <= max(ax, bx)
        apart_y = min(ay + ah, by + bh) <= max(ay, by)
        assert apart_x or apart_y


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_every_label_is_inside_the_frame(case: tuple[str, float]) -> None:
    for x, y, w, h in _boxes(*case):
        assert x >= 0 and x + w <= INTEREST_MAP_WIDTH
        assert y >= 0 and y + h <= INTEREST_MAP_HEIGHT


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_no_label_covers_another_tags_star(case: tuple[str, float]) -> None:
    centres = _centres(*case)

    for i, (x, y, w, h) in enumerate(_boxes(*case)):
        for j, (cx, cy) in enumerate(centres):
            assert i == j or not (x <= cx <= x + w and y <= cy <= y + h)


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_each_label_box_holds_its_text_centred_on_its_point(case: tuple[str, float]) -> None:
    name, scale = case
    labels = _layout(name, scale)["labels"]
    size = LABEL_SIZE * scale

    for tag in GRAPHS[name]["tags"]:
        (x, y, w, h), (ax, ay), text = labels[tag]["box"], labels[tag]["at"], labels[tag]["text"]
        assert w >= len(text) * GLYPH_EM * size
        assert h >= size
        assert math.isclose(ax, x + w / 2)
        assert y < ay < y + h


@pytest.mark.parametrize("case", SCALED, ids=_scaled_id)
def test_a_label_is_its_tag_or_the_tags_start_cut_with_an_ellipsis(case: tuple[str, float]) -> None:
    labels = _layout(*case)["labels"]

    for tag in GRAPHS[case[0]]["tags"]:
        text = labels[tag]["text"]
        assert text == tag or (text.endswith(ELLIPSIS) and tag.startswith(text[:-1]))


def test_a_tag_longer_than_the_frame_is_cut_to_fit_it() -> None:
    overlong = GRAPHS["one-overlong"]["tags"][0]

    for scale in TYPE_SCALES:
        label = _layout("one-overlong", scale)["labels"][overlong]
        x, _, w, _ = label["box"]
        assert label["text"] != overlong
        assert x >= 0 and x + w <= INTEREST_MAP_WIDTH
