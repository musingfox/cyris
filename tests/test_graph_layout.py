"""The interest graph layout: deterministic, inside the margin, co-occurring tags close.

The properties are pinned, never a coordinate. The graphs are seeded or listed, so each run
draws the same ones, and a layout that passes keeps its properties on these graphs, not on every
graph. Every graph here keeps its property with 10% to spare under the shipped tuning and under
ITERATIONS 150 to 500, a cooling divisor of 8 to 20 and EPSILON 1e-6 or 1e-12, so a retuned
constant does not fail a test: the graphs pin the properties, not where one tuning lands.
"""

import itertools
import math
import random

import pytest

from cyris.adapters.output.html_digest import (
    INTEREST_MAP_HEIGHT,
    INTEREST_MAP_WIDTH,
)
from cyris.domain.graph_layout import MARGIN, layout
from cyris.domain.interest_graph import (
    MAX_INTEREST_NODES,
    InterestEdge,
    InterestGraph,
    InterestNode,
)

pytestmark = pytest.mark.unit

WIDTH, HEIGHT = float(INTEREST_MAP_WIDTH), float(INTEREST_MAP_HEIGHT)
# layout takes any box: the page's, larger ones at the same ratio, and the page's turned upright.
BOXES = [
    (WIDTH, HEIGHT),
    *((WIDTH * scale / 3, HEIGHT * scale / 3) for scale in (4, 5, 6)),
    (HEIGHT, WIDTH),
]


def _graph(tags, edges) -> InterestGraph:
    nodes = [InterestNode(tag, 1, 0, "up", 0.0) for tag in tags]
    return InterestGraph(nodes=nodes, edges=[InterestEdge(a, b) for a, b in edges])


def _two_pairs(tags=("a", "b", "c", "d")):
    return _graph(tags, [("a", "b"), ("c", "d")])


def _dist(points, a, b):
    (ax, ay), (bx, by) = points[a], points[b]
    return math.hypot(ax - bx, ay - by)


def _few_tags(seed: int) -> list[InterestGraph]:
    """Graphs of 2 to 10 tags, from no co-occurrence to most pairs co-occurring.

    Ten at most: near the most tags the interest graph keeps, tags pushed into a corner of the
    box can land on one point, clean as it is.
    """
    rnd = random.Random(seed)
    graphs = []
    for count, density, _ in itertools.product(range(2, 11), (0.0, 0.2, 0.4, 0.7), range(3)):
        tags = sorted(rnd.sample([f"tag{i:02d}" for i in range(40)], count))
        edges = [p for p in itertools.combinations(tags, 2) if rnd.random() < density]
        graphs.append(_graph(tags, edges))
    return graphs


def _full_maps() -> list[InterestGraph]:
    """Maps of the most tags the interest graph keeps: a ring, no edges, and clusters of ten."""
    tags = [f"t{i:02d}" for i in range(MAX_INTEREST_NODES)]
    rnd = random.Random(11)
    clusters = [
        p
        for c in range(len(tags) // 10)
        for p in itertools.combinations(tags[c * 10 : (c + 1) * 10], 2)
        if rnd.random() < 0.3
    ]
    return [
        _graph(tags, [(tags[i], tags[(i + 1) % len(tags)]) for i in range(len(tags))]),
        _graph(tags, []),
        _graph(tags, clusters),
    ]


def _margin_cases():
    page = [*_full_maps(), *_few_tags(1)]
    others = _few_tags(1)[::9]
    return [((WIDTH, HEIGHT), g) for g in page] + [(b, g) for b in BOXES[1:] for g in others]


def test_the_same_graph_lays_out_the_same_way_twice() -> None:
    graph = _two_pairs()

    assert layout(graph, width=WIDTH, height=HEIGHT) == layout(graph, width=WIDTH, height=HEIGHT)


def test_tags_that_co_occur_sit_closer_than_tags_that_do_not() -> None:
    points = layout(_two_pairs(), width=WIDTH, height=HEIGHT)

    assert _dist(points, "a", "b") < _dist(points, "a", "c")
    assert _dist(points, "c", "d") < _dist(points, "b", "c")


def test_one_node_sits_at_the_centre_and_an_empty_graph_has_no_points() -> None:
    assert layout(_graph(["a"], []), width=WIDTH, height=HEIGHT) == {"a": (WIDTH / 2, HEIGHT / 2)}
    assert layout(_graph([], []), width=WIDTH, height=HEIGHT) == {}


def test_node_order_in_the_graph_does_not_change_the_positions() -> None:
    forward = _two_pairs(("a", "b", "c", "d"))
    reversed_order = _two_pairs(("d", "c", "b", "a"))

    assert layout(forward, width=WIDTH, height=HEIGHT) == layout(
        reversed_order, width=WIDTH, height=HEIGHT
    )


def _box_id(box, graph) -> str:
    return f"{box[0]:g}x{box[1]:g}-{len(graph.nodes)}-{len(graph.edges)}"


@pytest.mark.parametrize(
    "box,graph", [pytest.param(b, g, id=_box_id(b, g)) for b, g in _margin_cases()]
)
def test_every_tag_keeps_the_margin_from_the_frame(box, graph) -> None:
    width, height = box
    margin = MARGIN * min(width, height)

    points = layout(graph, width=width, height=height)

    assert len(points) == len(graph.nodes)
    for x, y in points.values():
        assert margin <= x <= width - margin
        assert margin <= y <= height - margin
