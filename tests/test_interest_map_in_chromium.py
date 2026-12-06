"""The interest page in headless Chromium: the map shows, draws every tag, and keeps its rules.

The page is the one `render_interest` writes, for 36 tags as long as real ones, loaded from a file
under the hosted page's policy, so its inline scripts run as a tenant's do. It is loaded twice, with
reduced motion off and on. A DOM stand-in cannot tell that an SVG element has no `hidden`
property, which once left the whole map at display:none; only a browser can, so this runs one,
as the page probes do. It is `integration`: the data `render_interest` writes into the page is
what the map and layout scripts, modules of their own, draw from (R2(d) in tests/CLAUDE.md).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from interest_graphs import GRAPHS

from cyris.adapters.output.html_digest import (
    INTEREST_MAP_HEIGHT,
    INTEREST_MAP_WIDTH,
    HtmlDigestWriter,
)
from cyris.domain.interest_graph import InterestEdge, InterestGraph, InterestNode

pytestmark = pytest.mark.integration

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from cdp_probe import CDP_SESSION, CHECK_TIMEOUT_S, chromium, require_node  # noqa: E402
from css_computed import find_browser  # noqa: E402

# The hosted page's policy (`sitePolicy` in workers/app/src/hosted_pages.js) as a meta tag can
# carry it: `sandbox` and `frame-ancestors` work only as a header, and a file has none.
HOSTED_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
    "img-src https: data:; connect-src 'none'; form-action 'none'; base-uri 'none'"
)
MOTIONS = ("no-preference", "reduce")
# The policy directives the map's own code depends on: its inline scripts, its styles, its face.
MAP_DIRECTIVES = ("script-src", "style-src", "font-src")
ELLIPSIS = "\u2026"
# The opacity the rest of the map recedes to while a star is pointed at.
RECEDED = 0.16

# What the page drew once its script says it is ready, and which star the hover points at: the
# first with a neighbour and with a tag it does not neighbour, so a hover lights some labels and
# leaves others out. The star is scrolled into view so the pointer can reach it.
DRAWN = """(() => {
  const svg = document.querySelector('.graph-map');
  const data = JSON.parse(document.getElementById('interest-map-data').textContent);
  const near = new Map(data.nodes.map((node) => [node.tag, new Set()]));
  for (const [a, b] of data.edges) { near.get(a).add(b); near.get(b).add(a); }
  const index = data.nodes.findIndex((node) =>
    near.get(node.tag).size > 0 && near.get(node.tag).size < data.nodes.length - 1);
  const hit = svg.querySelectorAll('.graph-hit')[index];
  hit.scrollIntoView({ block: 'center' });
  const box = svg.getBoundingClientRect();
  const inside = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.left >= box.left - 0.5 && r.right <= box.right + 0.5
      && r.top >= box.top - 0.5 && r.bottom <= box.bottom + 0.5;
  };
  const stars = [...svg.querySelectorAll('.graph-node')];
  const labels = [...svg.querySelectorAll('.graph-name')];
  const target = hit.getBoundingClientRect();
  return {
    display: getComputedStyle(svg).display,
    size: [box.width, box.height],
    tags: data.nodes.map((node) => node.tag),
    starsShown: stars.filter(inside).length,
    labels: labels.map((label) => label.textContent),
    labelBoxes: labels.map((label) => {
      const b = label.getBBox();
      return [b.x, b.y, b.width, b.height];
    }),
    animations: document.getAnimations().length,
    violations: window.__violations,
    pointAt: { x: target.left + target.width / 2, y: target.top + target.height / 2 },
    pointedTag: data.nodes[index].tag,
  };
})()"""

HOVERED = """(() => {
  const dim = [...document.querySelectorAll('.graph-map .graph-name.dim')];
  return {
    panel: document.querySelector('.graph-tip').getAttribute('visibility'),
    panelTag: document.querySelector('.graph-tip-tag').textContent,
    lit: document.querySelectorAll('.graph-map .graph-name.lit').length,
    receded: dim.map((label) => Number(getComputedStyle(label).opacity)),
  };
})()"""

LOAD_MAP = f"""
const job = JSON.parse(process.env.PROBE_JOB);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const errors = [];
socket.addEventListener('message', (event) => {{
  const message = JSON.parse(event.data);
  if (message.method === 'Runtime.exceptionThrown') {{
    const details = message.params.exceptionDetails;
    errors.push(details.exception?.description ?? details.text);
  }}
  if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') {{
    errors.push(message.params.args.map((arg) => arg.value ?? arg.description).join(' '));
  }}
}});
await call('Page.enable');
await call('Runtime.enable');
await call('Network.enable');
await blockFonts();
await call('Emulation.setDeviceMetricsOverride',
  {{ width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }});
await call('Page.addScriptToEvaluateOnNewDocument', {{ source:
  "window.__violations = []; document.addEventListener('securitypolicyviolation', " +
  "(event) => window.__violations.push([event.violatedDirective, event.blockedURI]));" }});
const seen = {{}};
for (const motion of job.motions) {{
  await call('Emulation.setEmulatedMedia',
    {{ features: [{{ name: 'prefers-reduced-motion', value: motion }}] }});
  await call('Page.navigate', {{ url: 'about:blank' }});
  await settled(`location.href === 'about:blank'`);
  await call('Page.navigate', {{ url: job.url }});
  await settled(`location.protocol === 'file:'`);
  await settled(`!!document.querySelector('.graph-map.ready')`);
  const drawn = await evaluate({json.dumps(DRAWN)});
  await call('Input.dispatchMouseEvent',
    {{ type: 'mouseMoved', x: drawn.pointAt.x, y: drawn.pointAt.y, button: 'none', buttons: 0 }});
  await sleep(job.settle);
  await settled(
    "document.getAnimations().every((a) => !(a instanceof CSSTransition) || " +
    "a.playState === 'finished')");
  seen[motion] = {{ ...drawn, hovered: await evaluate({json.dumps(HOVERED)}) }};
}}
seen.errors = errors;
process.stdout.write(JSON.stringify(seen));
socket.close();
"""


def _skip_unless_ci(reason: str) -> None:
    """Skipping is right on a machine without a browser, and wrong in CI."""
    assert not os.environ.get("CI"), f"CI must provide Chromium and Node: {reason}"
    pytest.skip(reason)


def _graph() -> InterestGraph:
    """The 36 long tags, with votes and holds spread over them so every kind of star is drawn."""
    graph = GRAPHS["words-36"]
    nodes = []
    for i, tag in enumerate(graph["tags"]):
        up, down = i % 3, (i // 3) % 2
        up = up or (0 if down else 1)
        polarity = "up" if up > down else "down" if down > up else "mixed"
        nodes.append(InterestNode(tag, up, down, polarity, (i % 5) / 5 if down else 0.0))
    return InterestGraph(nodes=nodes, edges=[InterestEdge(a, b) for a, b in graph["edges"]])


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> dict:
    try:
        browser = find_browser(None)
        require_node()
    except SystemExit as missing:
        _skip_unless_ci(f"no browser to load the interest page in ({missing})")
    page = HtmlDigestWriter("unused").render_interest(
        _graph(), holds_active=True, generated_at="2026-11-30T12:00:00+00:00", clock_days=7
    )
    policy = f'<meta http-equiv="Content-Security-Policy" content="{HOSTED_POLICY}">'
    path = tmp_path_factory.mktemp("interest") / "interest.html"
    path.write_text(page.replace("<head>", f"<head>\n    {policy}", 1), encoding="utf-8")
    # Past the hover's 250ms fade, so a receded label has reached its opacity.
    job = {"url": path.as_uri(), "motions": MOTIONS, "settle": 800}
    with chromium(browser) as socket_url:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", CDP_SESSION + LOAD_MAP],
            env={**os.environ, "CDP_WS": socket_url, "PROBE_JOB": json.dumps(job)},
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
        )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_maps_scripts_styles_and_fonts_run_under_the_hosted_policy(loaded: dict) -> None:
    """The map's inline scripts and styles, and the font its labels ask for, are allowed.

    Only those directives are the map's: its scripts, its rules and the CSSOM properties it sets,
    and its face. An img-src or connect-src refusal comes from the rest of the page, the favicon
    a file: page links beside it and the site bar's probe, and says nothing of the map. A
    directive is matched by its start, since Chromium names `script-src-elem` or `style-src-attr`.
    """
    assert loaded["errors"] == []
    for motion in MOTIONS:
        refused = [v for v in loaded[motion]["violations"] if v[0].startswith(MAP_DIRECTIVES)]
        assert refused == []


@pytest.mark.parametrize("motion", MOTIONS)
def test_the_map_is_shown_with_a_star_and_a_label_for_every_tag(loaded: dict, motion: str) -> None:
    seen = loaded[motion]

    assert seen["display"] != "none"
    assert min(seen["size"]) > 0
    assert seen["starsShown"] == len(seen["tags"]) == len(_graph().nodes)
    # A tag too long for its label is drawn as its start and an ellipsis.
    for label, tag in zip(seen["labels"], seen["tags"], strict=True):
        assert label == tag or (label.endswith(ELLIPSIS) and tag.startswith(label[:-1]))


@pytest.mark.parametrize("motion", MOTIONS)
def test_no_two_drawn_labels_overlap_and_each_is_inside_the_map(loaded: dict, motion: str) -> None:
    boxes = loaded[motion]["labelBoxes"]

    for i, (ax, ay, aw, ah) in enumerate(boxes):
        assert ax >= 0 and ax + aw <= INTEREST_MAP_WIDTH
        assert ay >= 0 and ay + ah <= INTEREST_MAP_HEIGHT
        for bx, by, bw, bh in boxes[i + 1 :]:
            assert min(ax + aw, bx + bw) <= max(ax, bx) or min(ay + ah, by + bh) <= max(ay, by)


@pytest.mark.parametrize("motion", MOTIONS)
def test_pointing_at_a_star_opens_its_panel_and_lights_its_neighbours(
    loaded: dict, motion: str
) -> None:
    hovered = loaded[motion]["hovered"]

    assert hovered["panel"] == "visible"
    assert hovered["panelTag"] == loaded[motion]["pointedTag"]
    assert hovered["lit"] >= 2
    assert hovered["receded"]


def test_without_reduced_motion_the_halos_breathe_and_the_rest_recedes(loaded: dict) -> None:
    seen = loaded["no-preference"]

    assert seen["animations"] > 0
    assert all(abs(opacity - RECEDED) < 0.01 for opacity in seen["hovered"]["receded"])


def test_under_reduced_motion_nothing_moves_and_nothing_recedes(loaded: dict) -> None:
    seen = loaded["reduce"]

    assert seen["animations"] == 0
    assert all(opacity == 1 for opacity in seen["hovered"]["receded"])
