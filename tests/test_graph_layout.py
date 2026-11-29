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
import re

import pytest

from cyris.adapters.output.html_digest import (
    INTEREST_MAP_HEIGHT,
    INTEREST_MAP_WIDTH,
    HtmlDigestWriter,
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

# Maps, as (tags, co-occurring pairs), on which a broken start, force or step once drew two tags
# over each other, 7 to 10 tags each.
OVERLAP_MAPS = {
    "two_cliques_of_5": (
        ["agents", "ai", "c++", "compilers", "devops", "linux", "math", "rust", "startups", "web"],
        [
            ("agents", "ai"),
            ("agents", "compilers"),
            ("agents", "math"),
            ("agents", "web"),
            ("ai", "compilers"),
            ("ai", "math"),
            ("ai", "web"),
            ("c++", "devops"),
            ("c++", "linux"),
            ("c++", "rust"),
            ("c++", "startups"),
            ("compilers", "math"),
            ("compilers", "web"),
            ("devops", "linux"),
            ("devops", "rust"),
            ("devops", "startups"),
            ("linux", "rust"),
            ("linux", "startups"),
            ("math", "web"),
            ("rust", "startups"),
        ],
    ),
    "star_of_10": (
        [
            "alignment",
            "hardware",
            "linux",
            "ml",
            "rust",
            "startups",
            "typescript",
            "zig",
            "資安",
            "開源",
        ],
        [
            ("alignment", "hardware"),
            ("hardware", "linux"),
            ("hardware", "ml"),
            ("hardware", "rust"),
            ("hardware", "startups"),
            ("hardware", "typescript"),
            ("hardware", "zig"),
            ("hardware", "資安"),
            ("hardware", "開源"),
        ],
    ),
    "cycle_of_10": (
        ["audio", "c++", "hardware", "japan", "rust", "startups", "taiwan", "vim", "web", "資安"],
        [
            ("audio", "web"),
            ("audio", "資安"),
            ("c++", "rust"),
            ("c++", "startups"),
            ("hardware", "vim"),
            ("hardware", "資安"),
            ("japan", "startups"),
            ("japan", "taiwan"),
            ("rust", "web"),
            ("taiwan", "vim"),
        ],
    ),
    "tree_of_5_and_5_loners": (
        ["x01", "x10", "x11", "x22", "x28", "x42", "x48", "x51", "x67", "x73"],
        [("x01", "x28"), ("x10", "x28"), ("x22", "x28"), ("x22", "x67")],
    ),
    "connected_10_with_14_pairs": (
        ["x00", "x08", "x24", "x34", "x36", "x42", "x53", "x57", "x60", "x70"],
        [
            ("x00", "x24"),
            ("x00", "x34"),
            ("x00", "x36"),
            ("x00", "x42"),
            ("x00", "x60"),
            ("x08", "x42"),
            ("x08", "x53"),
            ("x08", "x70"),
            ("x24", "x42"),
            ("x24", "x57"),
            ("x24", "x70"),
            ("x34", "x36"),
            ("x36", "x60"),
            ("x57", "x70"),
        ],
    ),
    "connected_9_and_1_loner": (
        ["x01", "x03", "x11", "x19", "x24", "x37", "x42", "x52", "x72", "x75"],
        [
            ("x03", "x37"),
            ("x11", "x19"),
            ("x11", "x42"),
            ("x11", "x52"),
            ("x19", "x52"),
            ("x24", "x52"),
            ("x24", "x72"),
            ("x37", "x72"),
            ("x42", "x72"),
            ("x52", "x75"),
            ("x72", "x75"),
        ],
    ),
    "parts_of_5_3_and_1_loner": (
        ["ai2", "ai5", "ai7", "db5", "llm5", "ops7", "rust7", "web0", "web2"],
        [
            ("ai5", "web0"),
            ("ai7", "web0"),
            ("ai7", "web2"),
            ("db5", "llm5"),
            ("db5", "ops7"),
            ("rust7", "web2"),
        ],
    ),
    "parts_of_7_and_2_loners": (
        ["wp1", "wp5", "wp9", "wq2", "wq8", "wr4", "wr6", "ws3", "ws6"],
        [
            ("wp1", "wr6"),
            ("wp5", "wq2"),
            ("wp9", "ws6"),
            ("wq2", "wr6"),
            ("wq2", "ws6"),
            ("wr4", "ws6"),
        ],
    ),
    "parts_of_5_3_2": (
        ["wp11", "wp7", "wq10", "wq11", "wq2", "wr2", "wr7", "wr8", "ws2", "ws9"],
        [
            ("wp11", "wr2"),
            ("wp7", "wq11"),
            ("wp7", "wr7"),
            ("wq10", "wq2"),
            ("wq11", "ws9"),
            ("wr2", "ws2"),
            ("wr7", "wr8"),
        ],
    ),
    "connected_10_with_21_pairs": (
        ["wp3", "wp8", "wq2", "wq9", "wr4", "wr5", "wr8", "ws0", "ws1", "ws10"],
        [
            ("wp3", "wq2"),
            ("wp3", "wq9"),
            ("wp3", "wr4"),
            ("wp3", "ws1"),
            ("wp8", "wr4"),
            ("wp8", "wr8"),
            ("wp8", "ws0"),
            ("wp8", "ws1"),
            ("wp8", "ws10"),
            ("wq2", "wq9"),
            ("wq2", "wr5"),
            ("wq9", "wr4"),
            ("wr4", "wr5"),
            ("wr4", "wr8"),
            ("wr4", "ws0"),
            ("wr4", "ws1"),
            ("wr5", "ws1"),
            ("wr5", "ws10"),
            ("wr8", "ws0"),
            ("ws0", "ws1"),
            ("ws0", "ws10"),
        ],
    ),
    "connected_10_with_23_pairs": (
        ["wp11", "wq0", "wq10", "wq3", "wq4", "wq7", "wr8", "ws5", "ws8", "ws9"],
        [
            ("wp11", "wq10"),
            ("wp11", "wq4"),
            ("wp11", "ws5"),
            ("wp11", "ws9"),
            ("wq0", "wq3"),
            ("wq0", "wq7"),
            ("wq0", "ws8"),
            ("wq0", "ws9"),
            ("wq10", "wq3"),
            ("wq10", "wq4"),
            ("wq10", "wq7"),
            ("wq10", "wr8"),
            ("wq10", "ws8"),
            ("wq10", "ws9"),
            ("wq3", "wq4"),
            ("wq3", "ws5"),
            ("wq3", "ws8"),
            ("wq4", "ws5"),
            ("wq4", "ws9"),
            ("wq7", "ws8"),
            ("ws5", "ws8"),
            ("ws5", "ws9"),
            ("ws8", "ws9"),
        ],
    ),
    "parts_of_7_and_3_loners": (
        ["ai2", "ai4", "db1", "db6", "db9", "ops6", "ops9", "rust3", "web6", "web9"],
        [
            ("ai2", "ai4"),
            ("ai2", "ops6"),
            ("ai4", "web6"),
            ("db1", "ops6"),
            ("db1", "web6"),
            ("db1", "web9"),
            ("db9", "web6"),
        ],
    ),
    "parts_of_3_2_and_4_loners": (
        ["ai5", "ai8", "llm4", "rust1", "rust3", "rust7", "web0", "web7", "web9"],
        [("rust3", "web9"), ("rust7", "web0"), ("rust7", "web7"), ("web0", "web7")],
    ),
    "parts_of_7_and_1_loner": (
        ["ai4", "ai9", "db3", "db9", "llm5", "ops4", "web3", "web9"],
        [
            ("ai4", "db3"),
            ("ai4", "llm5"),
            ("ai4", "web9"),
            ("ai9", "db3"),
            ("llm5", "ops4"),
            ("web3", "web9"),
        ],
    ),
    "parts_of_3_2_and_5_loners": (
        ["ai1", "ai5", "ai6", "db2", "db7", "llm7", "llm9", "ops2", "rust6", "web9"],
        [("ai1", "ai5"), ("ai1", "web9"), ("ai6", "llm9")],
    ),
    "parts_of_5_2_and_3_loners": (
        ["ai0", "db0", "llm1", "llm7", "ops7", "rust1", "rust3", "rust4", "web6", "web7"],
        [("ai0", "llm7"), ("db0", "rust1"), ("llm1", "ops7"), ("llm1", "rust1"), ("ops7", "rust3")],
    ),
    "connected_9_with_16_pairs": (
        ["ai5", "db1", "db3", "ops7", "rust2", "rust8", "web0", "web1", "web5"],
        [
            ("ai5", "db1"),
            ("ai5", "ops7"),
            ("ai5", "web0"),
            ("ai5", "web1"),
            ("db1", "db3"),
            ("db1", "ops7"),
            ("db1", "web0"),
            ("db1", "web5"),
            ("db3", "ops7"),
            ("db3", "rust8"),
            ("db3", "web1"),
            ("ops7", "web1"),
            ("rust2", "web5"),
            ("rust8", "web0"),
            ("rust8", "web5"),
            ("web0", "web1"),
        ],
    ),
    "parts_of_4_3_and_3_loners": (
        ["ai4", "db1", "llm1", "llm8", "ops4", "ops5", "rust4", "web6", "web8", "web9"],
        [("ai4", "rust4"), ("ai4", "web9"), ("llm8", "web6"), ("llm8", "web8"), ("ops4", "web6")],
    ),
    "connected_10_with_12_pairs": (
        ["ai5", "ai8", "db4", "llm1", "ops8", "rust4", "web2", "web4", "web6", "web8"],
        [
            ("ai5", "db4"),
            ("ai5", "llm1"),
            ("ai8", "web2"),
            ("ai8", "web4"),
            ("db4", "rust4"),
            ("db4", "web6"),
            ("db4", "web8"),
            ("llm1", "ops8"),
            ("rust4", "web4"),
            ("rust4", "web8"),
            ("web2", "web4"),
            ("web4", "web6"),
        ],
    ),
    "one_pair_and_5_loners": (
        ["ai1", "db2", "db7", "db8", "llm9", "ops6", "rust4"],
        [("db2", "db7")],
    ),
    "nearly_complete_10": (
        ["ai1", "ai2", "ai5", "db2", "db9", "llm5", "ops2", "ops4", "rust3", "rust6"],
        [
            ("ai1", "ai2"),
            ("ai1", "ai5"),
            ("ai1", "db2"),
            ("ai1", "db9"),
            ("ai1", "llm5"),
            ("ai1", "ops2"),
            ("ai1", "ops4"),
            ("ai1", "rust3"),
            ("ai1", "rust6"),
            ("ai2", "ai5"),
            ("ai2", "db2"),
            ("ai2", "db9"),
            ("ai2", "llm5"),
            ("ai2", "ops2"),
            ("ai2", "ops4"),
            ("ai2", "rust3"),
            ("ai5", "db9"),
            ("ai5", "llm5"),
            ("ai5", "ops4"),
            ("ai5", "rust3"),
            ("db2", "db9"),
            ("db2", "llm5"),
            ("db2", "ops2"),
            ("db2", "ops4"),
            ("db2", "rust3"),
            ("db2", "rust6"),
            ("db9", "llm5"),
            ("db9", "ops2"),
            ("db9", "ops4"),
            ("db9", "rust3"),
            ("db9", "rust6"),
            ("llm5", "ops2"),
            ("llm5", "ops4"),
            ("llm5", "rust3"),
            ("llm5", "rust6"),
            ("ops2", "ops4"),
            ("ops2", "rust3"),
            ("ops2", "rust6"),
            ("ops4", "rust3"),
            ("ops4", "rust6"),
            ("rust3", "rust6"),
        ],
    ),
}


# The group tests lay out in a 4:3 box of their own, not the page's: the group graphs are
# calibrated at 4:3, and in a wider box a group's far ends can sit farther apart than the nearest
# tags of two groups with the layout unchanged, so a new page ratio would fail them for nothing.
GROUP_WIDTH, GROUP_HEIGHT = 480.0, 360.0

# Maps of co-occurring groups in the group box turned upright, as (tags, co-occurring pairs,
# groups), keyed by their group sizes. In a box whose width the margin divides, a start radius of
# 0 in x would put every tag on one vertical line.
TALL_BOX_GROUPS = {
    "3-3-3-2": (
        [
            "LLM",
            "ai",
            "compilers",
            "databases",
            "hardware",
            "python",
            "space",
            "typescript",
            "wasm",
            "z-index",
            "zig",
        ],
        [
            ("LLM", "ai"),
            ("LLM", "compilers"),
            ("ai", "compilers"),
            ("databases", "hardware"),
            ("databases", "python"),
            ("hardware", "python"),
            ("space", "typescript"),
            ("space", "wasm"),
            ("typescript", "wasm"),
            ("z-index", "zig"),
        ],
        [
            ["LLM", "ai", "compilers"],
            ["databases", "hardware", "python"],
            ["space", "typescript", "wasm"],
            ["z-index", "zig"],
        ],
    ),
    "3-3-3-3": (
        [
            "alignment",
            "cloud",
            "hardware",
            "llm",
            "networking",
            "os",
            "rust",
            "taiwan",
            "typescript",
            "wasm",
            "web",
            "開源",
        ],
        [
            ("alignment", "cloud"),
            ("alignment", "hardware"),
            ("cloud", "hardware"),
            ("llm", "networking"),
            ("llm", "os"),
            ("networking", "os"),
            ("rust", "taiwan"),
            ("rust", "typescript"),
            ("taiwan", "typescript"),
            ("wasm", "web"),
            ("wasm", "開源"),
            ("web", "開源"),
        ],
        [
            ["alignment", "cloud", "hardware"],
            ["llm", "networking", "os"],
            ["rust", "taiwan", "typescript"],
            ["wasm", "web", "開源"],
        ],
    ),
    "3-4-4": (
        [
            "LLM",
            "a11y",
            "alignment",
            "c++",
            "devops",
            "japan",
            "networking",
            "python",
            "swift",
            "人工智慧",
            "資安",
        ],
        [
            ("LLM", "a11y"),
            ("LLM", "alignment"),
            ("a11y", "alignment"),
            ("c++", "devops"),
            ("c++", "japan"),
            ("c++", "networking"),
            ("devops", "japan"),
            ("devops", "networking"),
            ("japan", "networking"),
            ("python", "swift"),
            ("python", "人工智慧"),
            ("python", "資安"),
            ("swift", "人工智慧"),
            ("swift", "資安"),
            ("人工智慧", "資安"),
        ],
        [
            ["LLM", "a11y", "alignment"],
            ["c++", "devops", "japan", "networking"],
            ["python", "swift", "人工智慧", "資安"],
        ],
    ),
}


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


# Groups of co-occurring tags, each group contiguous in tag order, as their sizes. The layout
# starts tags on a circle in tag order, so groups whose tags alternate start mixed and can stay
# mixed, clean as it is (a-c, b-d ends with each pair across the box). Two groups of 2 to 8 tags,
# three of 2 to 5 and four of 2 or 3; (4, 2) and (5, 3) are left out: how far apart their groups
# end depends on ITERATIONS and the cooling, so they would pin a tuning, not the property.
GROUP_SIZES = [
    *((a, b) for a in range(2, 9) for b in range(2, 9) if (a, b) not in {(4, 2), (5, 3)}),
    *itertools.product(range(2, 6), repeat=3),
    *itertools.product(range(2, 4), repeat=4),
]


def _groups(sizes) -> tuple[InterestGraph, list[list[str]]]:
    tags = [f"g{i:02d}" for i in range(sum(sizes))]
    groups, start = [], 0
    for size in sizes:
        groups.append(tags[start : start + size])
        start += size
    return _graph(tags, [p for g in groups for p in itertools.combinations(g, 2)]), groups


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


def _circles(html: str) -> list[tuple[float, float, float]]:
    out = []
    for tag in re.findall(r"<circle\b[^>]*>", html):
        attr = dict(re.findall(r'\b(cx|cy|r)="([^"]+)"', tag))
        out.append((float(attr["cx"]), float(attr["cy"]), float(attr["r"])))
    return out


def _within_and_across(points, groups) -> tuple[float, float]:
    """The farthest two tags of one group, and the nearest two of different groups."""
    within = max(
        math.dist(points[a], points[b]) for g in groups for a, b in itertools.combinations(g, 2)
    )
    across = min(
        math.dist(points[a], points[b])
        for g, h in itertools.combinations(groups, 2)
        for a in g
        for b in h
    )
    return within, across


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


@pytest.mark.parametrize(
    "graph",
    [
        *(pytest.param(g, id=f"{len(g.nodes)}-{len(g.edges)}") for g in _few_tags(1)),
        *(pytest.param(_graph(*m), id=name) for name, m in OVERLAP_MAPS.items()),
    ],
)
def test_a_handful_of_tags_never_draw_over_each_other(graph) -> None:
    # The page draws each tag as a circle; its radius is read from the page, not restated.
    html = HtmlDigestWriter("unused").render_interest(
        graph, holds_active=True, generated_at="", clock_days=7
    )

    circles = _circles(html)
    assert len(circles) == len(graph.nodes)
    for (ax, ay, ar), (bx, by, br) in itertools.combinations(circles, 2):
        assert math.hypot(ax - bx, ay - by) >= ar + br


@pytest.mark.parametrize("sizes", GROUP_SIZES, ids=str)
def test_tags_that_co_occur_sit_closer_than_tags_of_another_group(sizes) -> None:
    graph, groups = _groups(sizes)

    points = layout(graph, width=GROUP_WIDTH, height=GROUP_HEIGHT)

    within, across = _within_and_across(points, groups)
    assert within < across


@pytest.mark.parametrize("name", sorted(TALL_BOX_GROUPS))
def test_co_occurring_groups_sit_apart_in_a_tall_box(name) -> None:
    tags, edges, groups = TALL_BOX_GROUPS[name]

    points = layout(_graph(tags, edges), width=GROUP_HEIGHT, height=GROUP_WIDTH)

    within, across = _within_and_across(points, groups)
    assert within < across
