"""The interest map's layout, run as the page runs it: vendored d3-force, then the layout script.

Both files are the ones the page inlines (`INTEREST_SCRIPTS`), loaded into node one after the
other, so the code under test is the shipped code and no copy of it. The graphs are synthetic,
with tags `t00` to `t59`: groups of tags that co-occur mostly within their group, one tag that
co-occurs with most, two trees, disjoint pairs, and trees with a third of the tags left alone.
Each is drawn from a seed, so every run lays out the same graphs. The criteria are the ones the
owner chose the star chart by (2026-11-30): circles of radius 14 never overlap and stay inside
the frame, one graph always lands on the same positions, and co-occurring groups sit apart.
"""

import json
import math
import os
import random
import shutil
import subprocess
from functools import cache
from itertools import combinations

import pytest

from cyris.adapters.output.html_digest import (
    INTEREST_MAP_HEIGHT,
    INTEREST_MAP_WIDTH,
    INTEREST_SCRIPTS,
)

pytestmark = [pytest.mark.unit, pytest.mark.js]

# The criteria's circle: each centre at least two radii from every other, one from the frame.
RADIUS = 14
# A tag's three nearest tags, by distance and then by tag order, and the share of them that must
# be of its own group, on average over the graph.
NEAREST = 3
PURITY = 0.9
GROUPED = ["two-30", "two-60", "three-30", "three-60", "trees-30", "trees-60"]

# Loads the vendored d3-force and the layout script, as the page's two first scripts, then lays
# out every graph on stdin twice and prints both answers.
RUN_LAYOUT = """
const fs = require("node:fs");
const vm = require("node:vm");
const {scripts, graphs, width, height} = JSON.parse(fs.readFileSync(0, "utf8"));
for (const script of scripts) {
    vm.runInThisContext(fs.readFileSync(script, "utf8"), {filename: script});
}
const out = {};
for (const [name, g] of Object.entries(graphs)) {
    out[name] = [0, 1].map(() => interestLayout(g.tags, g.edges, width, height));
}
console.log(JSON.stringify(out));
"""


def _cooccurring(n: int, groups: int, seed: int, *, hub: bool = False, mixed: float = 0.1):
    """Articles of 2 to 4 tags, each from one group but a `mixed` share from any, until every tag
    has been seen and there are at least 2n articles; with `hub`, half of them also carry t00."""
    rng = random.Random(seed)
    tags = [f"t{i:02d}" for i in range(n)]
    # Tag order interleaves the groups, so no group starts out together.
    group = {tag: i % groups for i, tag in enumerate(tags)}
    members = {g: [tag for tag in tags if group[tag] == g] for g in range(groups)}
    pairs: set[tuple[str, str]] = set()
    covered: set[str] = set()
    articles = 0
    while len(covered) < n or articles < 2 * n:
        articles += 1
        k = rng.randint(2, 4)
        if rng.random() < mixed:
            chosen = set(rng.sample(tags, k))
        else:
            g = rng.randrange(groups)
            chosen = set(rng.sample(members[g], min(k, len(members[g]))))
        if hub and rng.random() < 0.5:
            chosen.add("t00")
        covered |= chosen
        pairs |= set(combinations(sorted(chosen), 2))
    return {"tags": tags, "group": group, "edges": sorted(pairs)}


def _sparse(n: int) -> dict[str, dict]:
    """Two random trees, one per group; disjoint pairs; the trees with their last third alone."""
    rng = random.Random(500 + n)
    tags = [f"t{i:02d}" for i in range(n)]
    group = {tag: i % 2 for i, tag in enumerate(tags)}
    edges: set[tuple[str, str]] = set()
    for g in (0, 1):
        m = [tag for tag in tags if group[tag] == g]
        for i in range(1, len(m)):
            edges.add(tuple(sorted((m[i], m[rng.randrange(i)]))))
    half = n // 2
    alone = f"t{2 * n // 3:02d}"
    return {
        f"trees-{n}": {"tags": tags, "group": group, "edges": sorted(edges)},
        f"pairs-{n}": {
            "tags": tags,
            "group": {tag: i % half for i, tag in enumerate(tags)},
            "edges": [(tags[i], tags[i + half]) for i in range(half)],
        },
        f"isolated-{n}": {
            "tags": tags,
            "group": group,
            "edges": sorted(e for e in edges if e[0] < alone and e[1] < alone),
        },
    }


def _graphs() -> dict[str, dict]:
    graphs = {}
    for n in (10, 15, 30, 45, 60):
        graphs[f"two-{n}"] = _cooccurring(n, 2, n)
        graphs[f"three-{n}"] = _cooccurring(n, 3, 100 + n)
        graphs[f"hub-{n}"] = _cooccurring(n, 1, 200 + n, hub=True, mixed=1.0)
    for n in (15, 30, 45, 60):
        graphs.update(_sparse(n))
    return graphs


GRAPHS = _graphs()


@cache
def _layouts() -> dict[str, list[dict[str, list[float]]]]:
    if shutil.which("node") is None:
        assert not os.environ.get("CI"), "CI must provide node"
        pytest.skip("node missing")
    request = {
        "scripts": [str(path) for path in INTEREST_SCRIPTS[:2]],
        "graphs": {name: {"tags": g["tags"], "edges": g["edges"]} for name, g in GRAPHS.items()},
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


def _centres(name: str) -> list[tuple[float, float]]:
    first = _layouts()[name][0]
    return [tuple(first[tag]) for tag in GRAPHS[name]["tags"]]


@pytest.mark.parametrize("name", sorted(GRAPHS))
def test_no_two_circles_overlap(name: str) -> None:
    centres = _centres(name)

    closest = min(math.dist(a, b) for a, b in combinations(centres, 2))

    assert closest >= 2 * RADIUS


@pytest.mark.parametrize("name", sorted(GRAPHS))
def test_every_circle_is_inside_the_frame(name: str) -> None:
    for x, y in _centres(name):
        assert RADIUS <= x <= INTEREST_MAP_WIDTH - RADIUS
        assert RADIUS <= y <= INTEREST_MAP_HEIGHT - RADIUS


@pytest.mark.parametrize("name", sorted(GRAPHS))
def test_one_graph_lays_out_the_same_twice(name: str) -> None:
    first, second = _layouts()[name]

    assert len(first) == len(GRAPHS[name]["tags"])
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
