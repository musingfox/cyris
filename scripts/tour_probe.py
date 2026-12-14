#!/usr/bin/env python3
"""Drive the tour's demo issue in headless Chromium and check what a waiting reader gets (ADR-0093).

pytest holds the built page (`tests/test_build_tour.py`) and vitest the Worker's route and policy
(`workers/app/test/hosted_tour.test.js`), but not what the tour does in a browser: that it walks
from the waiting page's link to its end and back, that every request the page makes is answered by
its stand-in or is one of its own files, that it fits a phone, that its Demo pill covers none of
the site bar's links, and that its pointer lights exactly the element a step names, in that
element's shape, with one line from the coach that ends on the glow, climbs a phone's left margin,
shows nothing under the sheet or a modal and holds still under reduced motion; and that chapter 1
walks by real wheel and touch scrolls, its topic dialog and next-issue explainer close alone, its
vote shows what each arrow does, and a wheel over the coach never switches a layer. This serves the
committed
`workers/app/src/tour.build.json` page, with the policy and the Feedback link the hosted Worker
gives it, and the `/static/` files of the committed builds, in-process, and keeps every request it
serves as a receipt.

Every check carries a sabotage that breaks the thing it reads. `--self-test` runs each check clean,
where it must pass, and sabotaged, where it must fail, so a check that cannot fail is reported
rather than trusted. `--weight` prints what the page's first screen transfers instead (D17 of the
tour's plan): the page and every file it loads but the fonts, gzipped and brotli'd.

This script must never be collected by pytest: it needs Chromium and Node, which makes it a
reviewer-run gate rather than a test. Importing it is safe.
"""

import argparse
import asyncio
import base64
import gzip
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web
from cdp_probe import Check, base_prelude, chromium, require_node, run_all
from css_computed import find_browser

from cyris.i18n import translator

ROOT = Path(__file__).resolve().parents[1]
BUILDS = ROOT / "workers/app/src"
TOUR = json.loads((BUILDS / "tour.build.json").read_text(encoding="utf-8"))
SHARED = json.loads((BUILDS / "shared_settings.build.json").read_text(encoding="utf-8"))
FONTS = json.loads((BUILDS / "shared_fonts.build.json").read_text(encoding="utf-8"))
FILES = {**SHARED["files"], **FONTS["files"], **TOUR["files"]}

KINDS = tuple(TOUR["pages"])
PAGE = "/tour"
# The waiting page's way into the tour, as the hosted wizard the Worker serves names it.
WAIT_LINK = re.search(r'id="o-wait-tour" href="([^"]+)"', SHARED["onboarding"]["en"]["html"])[
    1
].replace("&amp;", "&")
# Where the tour goes back to from the waiting page (static/tour.js `BACK.wait`), marked so the
# page offers a made issue rather than opening it (ADR-0096).
WAITING_PAGE = "/onboarding"
WAITING_MARK = "?from=tour"
WAITING_STEP = "#first-issue"
# The pointer's geometry as the page sets it (static/tour_route.js): the glow's gap round its
# target, how far out from the target the line ends, its dot's radius and its turns'.
GEOMETRY = {
    name: float(
        re.search(rf"export const {name} = ([\d.]+);", FILES["/static/tour_route.js"]["body"])[1]
    )
    for name in ("GAP", "REACH", "DOT_R", "BEND")
}
# A support address no mail reaches, for the Feedback link the Worker adds to the site bar.
SUPPORT = "support@example.invalid"


def tour_policy(origin: str, page: dict) -> str:
    """The hosted Worker's policy for the page, as `tourPolicy` in workers/app/src/hosted_tour.js
    writes it (`hosted_tour.test.js` holds that one): its own files and the build's hashes, and
    fetches to the catalog files alone."""
    hashes = lambda names: " ".join(f"'{name}'" for name in names)  # noqa: E731
    return "; ".join(
        [
            "default-src 'none'",
            f"script-src {origin}/static/ {hashes(page['script_hashes'])}",
            f"style-src {origin}/static/ {hashes(page['style_hashes'])}",
            f"font-src {origin}/static/",
            "img-src 'self'",
            f"connect-src {origin}/static/i18n/",
            "form-action 'none'",
            "base-uri 'none'",
            "frame-ancestors 'none'",
        ]
    )


def with_feedback(html: str, tag: str) -> str:
    """The page as a signed-in reader gets it: the Feedback link before Sign out
    (workers/app/src/hosted_feedback.js), so the site bar holds every link it will."""
    link = (
        f'<a class="label feedback-link" href="mailto:{SUPPORT}">'
        f"{translator(tag)('site.feedback')}</a>"
    )
    marker = '<a class="label signout-link"'
    if html.count(marker) != 1:
        raise ValueError("the page has no one Sign out link to put Feedback before")
    return html.replace(marker, link + marker)


@dataclass
class TourFixture:
    """The demo page and its files; `requests` is every request served, `METHOD path`."""

    app: web.Application
    requests: list[str] = field(default_factory=list)


def build_fixture(kind: str) -> TourFixture:
    page = TOUR["pages"][kind]
    app = web.Application()
    fixture = TourFixture(app)

    @web.middleware
    async def kept(request: web.Request, handler):
        fixture.requests.append(f"{request.method} {request.path}")
        return await handler(request)

    app.middlewares.append(kept)

    async def tour(request: web.Request) -> web.Response:
        origin = f"{request.scheme}://{request.host}"
        return web.Response(
            text=with_feedback(page["html"], kind),
            content_type="text/html",
            headers={
                "Content-Security-Policy": tour_policy(origin, page),
                "Cache-Control": "no-store",
            },
        )

    async def static(request: web.Request) -> web.Response:
        file = FILES.get(request.path)
        if file is None:
            raise web.HTTPNotFound()
        body = base64.b64decode(file["body"]) if file.get("encoding") == "base64" else file["body"]
        return web.Response(
            body=body.encode() if isinstance(body, str) else body,
            headers={"Content-Type": file["type"], "ETag": file["etag"]},
        )

    # A stand-in for the waiting page the tour goes back to: the onboarding probe holds that page.
    async def waiting(request: web.Request) -> web.Response:
        return web.Response(text="<!DOCTYPE html><title>waiting</title>", content_type="text/html")

    app.router.add_get(PAGE, tour)
    app.router.add_get("/static/{path:.+}", static)
    app.router.add_get(WAITING_PAGE, waiting)
    return fixture


def _words(tag: str) -> dict[str, str]:
    t = translator(tag)
    keys = {
        "WELCOME": "tour.welcome_title",
        "START": "tour.start",
        "OPEN": "tour.ch1_open_title",
        "VOTE": "tour.ch1_vote_title",
        "NEXT": "tour.next_title",
        "DONE": "tour.ch1_done_title",
        "DONE_NEXT": "tour.ch1_done_next",
        "BACK": "tour.back",
        "UP_LABEL": "tour.next_up_label",
        "DOWN_LABEL": "tour.next_down_label",
        "SIMILAR": "tour.next_similar_label",
        "CH2": "tour.ch2_stub_title",
        "CH2_NEXT": "tour.ch2_stub_next",
        "CH3": "tour.ch3_stub_title",
        "CH3_NEXT": "tour.ch3_stub_next",
        "END": "tour.end_title",
        "END_BACK": "tour.end_back",
        "INERT": "tour.inert_link",
    }
    layers = {"STORIES": "layer.stories", "TOPICS": "layer.topics", "GLANCE": "layer.glance"}
    return {name: t(key) for name, key in {**keys, **layers}.items()}


def tour_prelude(tag: str) -> str:
    words = "\n".join(f"const {name} = {json.dumps(text)};" for name, text in _words(tag).items())
    return f"""
{words}
const coach = () => $(".tour-coach");
const coachTitle = () => coach()?.querySelector(".tour-title")?.textContent;
const onStep = (title, ms = 5000) =>
  waitFor(() => coachTitle() === title, `the step ${{title}}`, ms);
// The buttons that move the tour on: the coach's, but Leave tour.
const actions = () => $$(".tour-actions .btn", coach()).filter(visible).map((b) => b.textContent);
const stepInAddress = () => new URLSearchParams(location.search).get("step");
const press = (hook) => $(`[data-tour="${{hook}}"]`, coach()).click();
// Welcome to the end card, by what each step asks: Start; the dock's own Skip to Topics and on to
// Briefs, and its Back to Topics; the named Topics card opened and closed by the bar's Back; ↑ on
// the voted card, and Back to this issue; then each card's one button. `look` sees each step, the
// topic dialog's and the explainer's too.
const walkToEnd = async (look = () => {{}}) => {{
  await onStep(WELCOME);
  await look("welcome");
  press("start");
  const layers = [["stories", STORIES, ".layer-skip"], ["topics", TOPICS, ".layer-skip"],
    ["glance", GLANCE, ".layer-back"]];
  for (const [name, title, dock] of layers) {{
    await onStep(title);
    await look(name);
    await waitFor(() => visible($(dock)), `the dock's ${{dock}}`);
    $(dock).click();
  }}
  await onStep(OPEN);
  await look("open");
  $("#topic-1 .topic-open").click();
  await waitFor(() => shown($('#topic-1-dialog[open] [data-tour="dialog-back"]')),
    "the topic dialog");
  await sleep(700);
  await look("dialog");
  $('[data-tour="dialog-back"]', $("#topic-1-dialog")).click();
  await onStep(VOTE);
  await look("vote");
  $('#topic-3 [data-vote="up"]').click();
  await waitFor(() => shown(explainer()), "the explainer");
  await sleep(300);
  await look("next");
  $('[data-tour="next-back"]').click();
  await onStep(DONE);
  await look("done");
  press("next");
  await onStep(CH2);
  await look("newsletters");
  press("next");
  await onStep(CH3);
  await look("tools");
  press("next");
  await onStep(END);
  await look("end");
}};
const explainer = () => $('[data-tour="next-issue"]');
// The steps a modal covers the coach in.
const MODAL_STEPS = new Set(["dialog", "next"]);
// Drawn at all: `visible` asks for an offset parent, which a fixed element never has.
const shown = (el) => !!el && el.getClientRects().length > 0;
const overlaps = (a, b) =>
  a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
// The pointer (spec §4 tour pointer). What each step names, found by the probe on its own: from
// the element's id down, so no page-wide query the tour itself makes can stand in for it.
// `explained` is what the step explains, `controls` what it asks to press; a step under a modal
// names nothing.
const byId = (id) => document.getElementById(id);
const voteOf = (card, way) => [...byId(card).getElementsByClassName("promote-btn")]
  .find((b) => b.dataset.vote === way);
const POINTED = {{
  stories: () => ({{ explained: byId("story-1")?.getElementsByClassName("item-title")[0]
    ?.getElementsByTagName("a")[0] }}),
  topics: () => ({{ explained: byId("topic-1")?.getElementsByClassName("topic-open")[0] }}),
  glance: () => ({{ explained: byId("headline-1")?.getElementsByClassName("text")[0]
    ?.getElementsByTagName("a")[0] }}),
  open: () => ({{ controls: [byId("topic-1")?.getElementsByClassName("topic-open")[0]] }}),
  vote: () => ({{ explained: byId("topic-3")?.getElementsByClassName("topic-open")[0],
    controls: [voteOf("topic-3", "up"), voteOf("topic-3", "down")] }}),
}};
const {{ GAP, REACH, DOT_R, BEND }} = {json.dumps(GEOMETRY)};
// The box the line ends on: REACH outside the named target's.
const reached = (el) => {{
  const r = el.getBoundingClientRect();
  return {{ left: r.left - REACH, top: r.top - REACH,
    right: r.right + REACH, bottom: r.bottom + REACH }};
}};
const glowOf = (kind) => $(`[data-tour="glow-${{kind}}"]`);
const lineSvg = () => $(".tour-line-svg");
// The coach's box as drawn, read so that nothing set on the element itself can misreport it.
const coachBox = () => coach().getClientRects()[0];
// The line's route in the window's pixels, as drawn: its path's corners and ends, each command's
// end point, moved by wherever its SVG is drawn.
const route = () => {{
  const d = $('[data-tour="line"]').getAttribute("d");
  const at = lineSvg().getBoundingClientRect();
  return [...d.matchAll(/([MLA])([^MLA]*)/g)].map(([, command, args]) => {{
    const n = args.trim().split(/[\\s,]+/).map(Number);
    return {{ command, n, x: n.at(-2) + at.left, y: n.at(-1) + at.top }};
  }});
}};
const NEAR = 3;
const onEdge = (p, b) =>
  ((Math.abs(p.x - b.left) <= NEAR || Math.abs(p.x - b.right) <= NEAR)
    && p.y >= b.top - NEAR && p.y <= b.bottom + NEAR)
  || ((Math.abs(p.y - b.top) <= NEAR || Math.abs(p.y - b.bottom) <= NEAR)
    && p.x >= b.left - NEAR && p.x <= b.right + NEAR);
const centre = (el) => {{
  const r = el.getBoundingClientRect();
  return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
}};
// What is wrong with one glow on its named target, or nothing: the glow is on that element, its box
// the element's with the gap all round at the element's own radius grown by the gap, and never an
// ancestor's box.
const glowProblems = (what, glow, target, gap = GAP) => {{
  if (!shown(glow)) return [`${{what}}: no glow`];
  if (glow.tourTarget !== target)
    return [`${{what}}: the glow is on ${{named(glow.tourTarget)}}, `
      + `not the named ${{named(target)}}`];
  const problems = [];
  const g = glow.getBoundingClientRect();
  const t = target.getBoundingClientRect();
  const off = ["left", "top", "right", "bottom"].map((side) =>
    Math.round((side === "left" || side === "top" ? t[side] - g[side] : g[side] - t[side]) * 10)
      / 10);
  if (off.some((out) => Math.abs(out - gap) > 1))
    problems.push(`${{what}}: the glow sits ${{off}} px outside its target, not ${{gap}}`);
  // Never an ancestor's: no element round the target, larger than it, has the glow's box.
  for (let up = target.parentElement; up && up !== document.body; up = up.parentElement) {{
    const a = up.getBoundingClientRect();
    const larger = a.width > t.width + 1 || a.height > t.height + 1;
    const fits = Math.abs(g.width - a.width - 2 * gap) <= 2
      && Math.abs(g.height - a.height - 2 * gap) <= 2;
    if (larger && fits) problems.push(`${{what}}: the glow is ${{named(up)}}'s box`);
  }}
  const radius = (el) => parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0;
  if (Math.abs(radius(glow) - (radius(target) + gap)) > 0.5)
    problems.push(`${{what}}: the glow's radius is ${{radius(glow)}}, `
      + `not its target's ${{radius(target)}} and the gap`);
  return problems;
}};
// What is wrong with the pointer on the step shown, or "": a step that names targets lights exactly
// those elements, each with its own glow, and draws a line from the coach to one of them; a step
// that names none, or one under a modal, lights nothing.
const pointerProblems = (step) => {{
  const named = POINTED[step]?.() ?? {{}};
  const controls = named.controls ?? [];
  const lit = $$('[data-tour="glow-control"]').filter(shown);
  const problems = [];
  if (!named.explained && shown(glowOf("explained")))
    problems.push(`${{step}}: an explained glow shows`);
  if (lit.length !== controls.length)
    problems.push(`${{step}}: ${{lit.length}} control glows for ${{controls.length}} controls`);
  if (named.explained) problems.push(...glowProblems(`${{step}} explained`, glowOf("explained"),
    named.explained));
  // Two controls on one line: each glow half the space between them out, so they never overlap.
  const gapOf = (control) => controls.reduce((gap, other) => {{
    if (other === control) return gap;
    const r = control.getBoundingClientRect();
    const o = other.getBoundingClientRect();
    if (o.top >= r.bottom || r.top >= o.bottom) return gap;
    const space = Math.max(o.left - r.right, r.left - o.right);
    return space >= 0 ? Math.min(gap, space / 2) : gap;
  }}, GAP);
  controls.forEach((control, i) => problems.push(...glowProblems(`${{step}} control ${{i + 1}}`,
    lit.find((glow) => glow.tourTarget === control) ?? lit[i], control, gapOf(control))));
  for (let i = 1; i < lit.length; i++)
    for (let k = 0; k < i; k++)
      if (overlaps(lit[i].getBoundingClientRect(), lit[k].getBoundingClientRect()))
        problems.push(`${{step}}: two control glows overlap into one`);
  const any = named.explained || controls.length;
  if (any && !shown(lineSvg())) problems.push(`${{step}}: no line`);
  if (!any && shown(lineSvg())) problems.push(`${{step}}: a line with nothing named`);
  return problems;
}};
"""


def prelude(tag: str) -> str:
    return base_prelude() + tour_prelude(tag)


def _requests_stay_home(fixture: TourFixture) -> str | None:
    """Every request served is the page, one of its files, or the icon: no route was asked."""
    strays = [
        r for r in fixture.requests if not re.fullmatch(r"GET (/tour|/static/.+|/favicon\.svg)", r)
    ]
    return f"asked {strays}" if strays else None


# Recorded from before the page loads: every request the policy refused.
VIOLATIONS = """{
window.__violations = [];
document.addEventListener("securitypolicyviolation",
  (e) => window.__violations.push(`${e.violatedDirective} ${e.blockedURI}`));
}"""


def restyled(selector: str, declarations: dict[str, str]) -> str:
    """A sabotage: `declarations` set on each match of `selector`, as `!important` inline styles.
    The page's policy refuses a `<style>` a script adds (`cdp_probe.restyle`), but not the CSSOM."""
    return f"""for (const el of $$({json.dumps(selector)})) for (const [name, value] of
        Object.entries({json.dumps(declarations)})) el.style.setProperty(name, value, "important");
        await sleep(50);"""


# A sabotage: the Demo pill centred in the site bar, where the prototype put it.
CENTRED_BADGE = restyled(
    ".tour-badge",
    {
        "position": "fixed",
        "top": "calc((var(--bar-h) - 26px) / 2)",
        "left": "0",
        "right": "0",
        "margin": "0 auto",
        "width": "max-content",
        "z-index": "35",
    },
)


def _fits(kind: str, width: int) -> Check:
    return Check(
        id=f"tour-fits-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=width,
        height=844,
        act="""
            ctx.problems = [];
            ctx.look = (what) => {
              const page = overflow(what);
              if (page) ctx.problems.push(page);
              const box = coach().getBoundingClientRect();
              if (box.left < 0 || box.right > viewport() || box.bottom > innerHeight)
                ctx.problems.push(`${what}: the coach is at ${JSON.stringify(box)}`);
              // Its head and its actions are in view, inside the card.
              for (const part of [".tour-head", ".tour-actions"]) {
                const r = $(part, coach()).getBoundingClientRect();
                if (r.top < box.top - 0.5 || r.bottom > box.bottom + 0.5)
                  ctx.problems.push(`${what}: ${part} is cut by the coach`);
              }
              // The head's chapter, `N / M` and `Leave tour` on one line.
              const head = [...$(".tour-head", coach()).children]
                .map((c) => c.getBoundingClientRect());
              if (head.some((r) => r.top >= head[0].bottom))
                ctx.problems.push(`${what}: the coach's head breaks onto a second line`);
              const badge = $('[data-tour="badge"]');
              if (!shown(badge) || badge.getBoundingClientRect().right > viewport())
                ctx.problems.push(`${what}: the Demo pill is hidden or cut`);
            };
            await walkToEnd(ctx.look);
        """,
        script="""
            ctx.look("again");
            expect(!ctx.problems.length, ctx.problems.join("; "));
        """,
        sabotage=restyled(".tour-coach", {"left": "0", "right": "auto", "width": "480px"}),
    )


# Pressing a demo link, an article's title, and waiting for the line that says it opens nothing.
_PRESS_DEMO_LINK = """
    await onStep(STORIES);
    $('.featured-item a[href="#"]').click();
    await waitFor(() => shown($('[data-tour="toast"]')), "the demo link's line");
"""
# The line is opaque: what is under it does not show through.
_TOAST_OPAQUE = """
    const toast = $('[data-tour="toast"]');
    const colour = getComputedStyle(toast).backgroundColor;
    const alpha = Number((/\\/\\s*([\\d.]+)\\s*\\)$/.exec(colour)
      || /^rgba\\([^,]+,[^,]+,[^,]+,\\s*([\\d.]+)\\)$/.exec(colour) || [0, 1])[1]);
    expect(alpha === 1, `the line shows the page through it: ${colour}`);
    const line = toast.getBoundingClientRect();
    expect(!overlaps(line, coach().getBoundingClientRect()), "the line covers the coach");
    expect(line.left >= 0 && line.right <= viewport(), `the line is cut: ${JSON.stringify(line)}`);
"""


def _toast(kind: str, width: int, height: int) -> Check:
    """Where there is a free column, the line sits in it, over no text of the page; on a phone it
    has none, so the line is opaque over what it covers."""
    clear = width > 720
    return Check(
        id=f"tour-toast-{'clear-of-text' if clear else 'opaque'}-{width}"
        + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=stories&from=wait",
        width=width,
        height=height,
        act=_PRESS_DEMO_LINK,
        script=_TOAST_OPAQUE
        + (
            """
    // Every element of the page that holds text of its own, as far as it is drawn.
    const texts = $$(".site-bar *, .issue-bar *, main *, .layer-dock *").filter((el) =>
      shown(el) && [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()));
    const under = texts.filter((el) => overlaps(el.getBoundingClientRect(), line));
    expect(!under.length, `the line covers ${under.map(named).join(", ")}`);
"""
            if clear
            else ""
        ),
        # The line back over the page's text, or see-through.
        sabotage=restyled(".tour-toast", {"right": "auto", "left": "16px"})
        if clear
        else restyled(".tour-toast", {"background": "var(--accent-tint)"}),
    )


def _date_one_line(kind: str, width: int, height: int) -> Check:
    """The masthead's date, and the issue bar's, stay on one line once the coach's column takes its
    share of the window."""
    return Check(
        id=f"tour-date-one-line-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=width,
        height=height,
        act="await onStep(WELCOME);",
        script="""
            const lines = (el) => {
              const range = document.createRange();
              range.selectNodeContents(el);
              return new Set([...range.getClientRects()].map((r) => Math.round(r.bottom))).size;
            };
            for (const selector of [".issue-title", ".issue-id .data"]) {
              const n = lines($(selector));
              expect(n === 1, `${selector} "${$(selector).textContent}" is on ${n} lines`);
            }
        """,
        # The stats column sized by the window's width, as if the coach's column were the page's.
        sabotage=restyled(".headline-block", {"grid-template-columns": "minmax(0, 1fr) 37vw"}),
    )


def _badge_clear(kind: str, width: int) -> Check:
    return Check(
        id=f"tour-badge-clear-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=width,
        act="""
            await onStep(WELCOME);
            // The links the probe opens for a signed-in reader, and the Worker's Feedback.
            await waitFor(() => visible($(".settings-link")) && visible($(".signout-link")),
              "the signed-in site bar");
        """,
        script="""
            const badge = $('[data-tour="badge"]');
            expect(shown(badge), "no Demo pill");
            const pill = badge.getBoundingClientRect();
            expect(pill.left >= 0 && pill.right <= viewport(), `the pill is cut: ${pill.right}`);
            const links = [$(".brand"), ...$$(".site-nav a").filter(visible)];
            expect(links.length === 5, `the site bar shows ${links.map(named)}`);
            const covered = links.filter((link) => overlaps(link.getBoundingClientRect(), pill));
            expect(!covered.length, `the Demo pill covers ${covered.map(named).join(", ")}`);
            for (const link of links) {
              const r = link.getBoundingClientRect();
              expect(lands(link, r.left + r.width / 2, r.top + r.height / 2),
                `a tap on ${named(link)} lands on ${named(document.elementFromPoint(
                  r.left + r.width / 2, r.top + r.height / 2))}`);
            }
        """,
        sabotage=CENTRED_BADGE,
    )


def ruled(css: str) -> str:
    """A sabotage installed before the page loads: `css` added to the tour's stylesheet once it has
    loaded, through the CSSOM, which the page's policy leaves open where it refuses a `<style>`."""
    return f"""{{
addEventListener("load", () => {{
  const sheet = [...document.styleSheets].find((s) => (s.href || "").endsWith("/static/tour.css"));
  sheet.insertRule({json.dumps(css)}, sheet.cssRules.length);
}});
}}"""


# A sabotage, installed before the page loads: the tour's own query for a step's target answers with
# the container round it, the card round a title or the vote group round an arrow, as a step that
# named the container would light it.
GLOW_ON_CARD = """{
const real = Document.prototype.querySelector;
const named = [".item-title a", ".topic-open", ".text a", '[data-vote="up"]', '[data-vote="down"]'];
Document.prototype.querySelector = function (selector) {
  const found = real.call(this, selector);
  return found && named.some((tail) => selector.endsWith(tail))
    ? found.parentElement.closest(".featured-item, .news-cluster, .headline-item, .vote-group")
    : found;
};
}"""
# A sabotage, installed before the page loads: the page's script is told no reader asked for less
# motion, whatever the browser says.
MOTION_IGNORED = """{
const real = window.matchMedia.bind(window);
window.matchMedia = (query) => query.includes("prefers-reduced-motion")
  ? Object.assign(real("(min-width: 1px) and (max-width: 0px)"), { media: query })
  : real(query);
}"""
# The Features step, its target lit and its line drawn, its motion over.
_ON_STORIES_LIT = """
    await onStep(STORIES);
    await waitFor(() => shown(glowOf("explained")) && shown(lineSvg()), "the glow and its line");
    await sleep(900);
"""


def _glow_on_target(kind: str, width: int, height: int) -> Check:
    """Override 1 of the tour's M3 and M5: every step that points lights exactly each element it
    names, the vote step both its ↑ and its ↓, each glow that element's box with the gap all round
    at its own radius, never an ancestor's; a step that names nothing, or one under the topic dialog
    or the explainer, lights nothing. Walked from the welcome card to the end."""
    return Check(
        id=f"pointer-glow-is-the-named-target-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=width,
        height=height,
        sabotage_preload=GLOW_ON_CARD,
        act="""
            ctx.problems = [];
            await walkToEnd(async (step) => {
              if (POINTED[step]) await waitFor(() => shown(lineSvg()), "the line");
              await sleep(150);
              ctx.problems.push(...pointerProblems(step));
            });
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
    )


def _line_reaches_glow(kind: str) -> Check:
    return Check(
        id="pointer-line-reaches-glow-1440" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=stories&from=wait",
        width=1440,
        height=900,
        act=_ON_STORIES_LIT,
        script="""
            const points = route();
            const target = POINTED.stories().explained;
            const card = coachBox();
            const [start, out] = points;
            const end = points.at(-1);
            // Every run is horizontal or vertical, every turn a quarter circle.
            for (let i = 1; i < points.length; i++) {
              const a = points[i - 1], b = points[i];
              if (b.command === "L") expect(Math.abs(a.x - b.x) < 0.5 || Math.abs(a.y - b.y) < 0.5,
                `a slanted run from ${a.x},${a.y} to ${b.x},${b.y}`);
              if (b.command === "A") expect(b.n[0] === b.n[1]
                && Math.abs(Math.abs(b.x - a.x) - b.n[0]) < 0.5
                && Math.abs(Math.abs(b.y - a.y) - b.n[0]) < 0.5,
                `a turn that is not a quarter circle: ${b.n}`);
            }
            expect(onEdge(start, card),
              `the line starts at ${start.x},${start.y}, off the coach's edge`);
            expect(out.x < card.left || out.x > card.right
              || out.y < card.top || out.y > card.bottom,
              "the line leaves the coach inward");
            expect(onEdge(end, reached(target)),
              `the line ends at ${end.x},${end.y}, not ${REACH}px out from its target`);
            const dot = $('[data-tour="line-end"]').getBoundingClientRect();
            const mid = { x: dot.left + dot.width / 2, y: dot.top + dot.height / 2 };
            expect(Math.hypot(mid.x - end.x, mid.y - end.y) <= NEAR,
              "the dot is not at the line's end");
            // The dot rests in the glow's light, clear of the target's text.
            const t = target.getBoundingClientRect();
            const clear = Math.max(t.left - dot.right, dot.left - t.right, t.top - dot.bottom,
              dot.top - t.bottom);
            expect(clear >= REACH - DOT_R - 1, `the dot is ${clear}px from its target's text`);
            expect(getComputedStyle($('[data-tour="line"]')).strokeDashoffset.startsWith("0"),
              "the line has not drawn out");
        """,
        # The line drawn a little below where it was routed.
        sabotage=restyled(".tour-line-svg", {"translate": "0 24px"}),
    )


def _line_left_margin(kind: str) -> Check:
    """On a phone the step scrolls its title above the sheet, and the line climbs the window's
    left margin, left of the page's content, into the title's left edge."""
    return Check(
        id="pointer-line-left-margin-390" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=390,
        height=844,
        act="""
            await onStep(WELCOME);
            press("start");
        """
        + _ON_STORIES_LIT,
        script="""
            const title = POINTED.stories().explained.getBoundingClientRect();
            const sheet = coachBox();
            const bar = $(".site-bar").getBoundingClientRect().bottom;
            expect(title.bottom <= sheet.top && title.top >= bar,
              `the title is at ${title.top}-${title.bottom}, not above the sheet at ${sheet.top}`);
            const content = document.getElementById("story-1").getBoundingClientRect().left;
            const points = route();
            const vertical = points.slice(1).filter((p, i) => p.command === "L"
              && Math.abs(p.x - points[i].x) < 0.5 && Math.abs(p.y - points[i].y) > 1);
            expect(vertical.length, "the line has no vertical run");
            const off = vertical.filter((p) => p.x >= content);
            expect(!off.length, `a vertical run at x ${off.map((p) => Math.round(p.x))}, `
              + `not left of the content at ${content}`);
            expect(onEdge(points.at(-1), reached(POINTED.stories().explained)),
              "the line does not end by its target");
            // Every turn is a full quarter circle, the bottom one off the sheet as well.
            const turns = points.filter((p) => p.command === "A").map((p) => p.n[0]);
            expect(turns.length && turns.every((r) => r === BEND),
              `the line turns at radii ${turns}`);
        """,
        # The line moved in over the page's text.
        sabotage=restyled(".tour-line-svg", {"translate": "40px 0"}),
    )


def _none_under_sheet(kind: str) -> Check:
    """A target the reader has scrolled back under the sheet gets neither glow nor line."""
    return Check(
        id="pointer-none-under-sheet-390" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=stories&from=wait",
        width=390,
        height=844,
        act=_ON_STORIES_LIT
        + """
            // The reader scrolls up until the title is under the sheet.
            const title = POINTED.stories().explained.getBoundingClientRect();
            scrollBy({ top: title.top - (coachBox().top + 24), behavior: "instant" });
            await sleep(200);
        """,
        script="""
            const title = POINTED.stories().explained.getBoundingClientRect();
            expect(overlaps(title, coachBox()), `the title at ${title.top} is not under the sheet`);
            expect(!shown(glowOf("explained")) && !shown(glowOf("control")),
              "a glow shows under the sheet");
            expect(!shown(lineSvg()), "a line ends under the sheet");
        """,
        # The tour mismeasures the sheet: its own box, as the page reads it, is empty.
        sabotage="""
            coach().getBoundingClientRect = () => new DOMRect(0, 0, 0, 0);
            await sleep(100);
        """,
    )


def _still(kind: str) -> Check:
    """Under reduced motion the pointer and the coach are simply there: nothing animates."""
    return Check(
        id="pointer-still-reduced-motion" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=1440,
        height=900,
        media=(("prefers-reduced-motion", "reduce"),),
        sabotage_preload=MOTION_IGNORED,
        act="""
            await onStep(WELCOME);
            press("start");
            await onStep(STORIES);
            await waitFor(() => shown(glowOf("explained")) && shown(lineSvg()),
              "the glow and its line");
        """,
        script="""
            const moving = document.getAnimations().map((a) => named(a.effect?.target));
            expect(!moving.length, `still moving: ${moving.join(", ")}`);
            expect(getComputedStyle(glowOf("explained")).opacity === "1",
              "the glow is not at rest");
            expect(getComputedStyle($('[data-tour="line"]')).strokeDashoffset.startsWith("0"),
              "the line is not drawn whole");
            expect(getComputedStyle($('[data-tour="line-end"]')).opacity === "1",
              "the dot is not there");
        """,
    )


def _head_and_action(kind: str, height: int) -> Check:
    """At 390 wide each card's head and actions are in view, inside the card, above the dock and
    pressable. On a short window, 390 by 360, a card longer than the sheet's most scrolls between
    them, so neither is cut."""
    short = height < 844
    return Check(
        id="coach-head-and-action-in-view-390"
        + ("-short" if short else "")
        + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=WAIT_LINK,
        width=390,
        height=height,
        act="""
            ctx.problems = [];
            await walkToEnd(async (step) => {
              if (MODAL_STEPS.has(step)) return;
              await sleep(600);
              const card = coachBox();
              const dock = $(".layer-dock").getBoundingClientRect();
              if (card.top < 0 || card.bottom > dock.top + 0.5)
                ctx.problems.push(`${step}: the coach is at ${card.top}-${card.bottom}`);
              for (const part of [".tour-head", ".tour-actions"]) {
                const r = $(part, coach()).getBoundingClientRect();
                if (r.top < card.top - 0.5 || r.bottom > card.bottom + 0.5)
                  ctx.problems.push(`${step}: ${part} is cut by the coach`);
              }
              const action = $(".tour-actions .btn", coach());
              if (action && !lands(action, centre(action).x, centre(action).y))
                ctx.problems.push(`${step}: its action cannot be pressed`);
            });
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
        # Short: the body no longer gives way, so the card keeps its most and its foot is cut.
        # Tall: the sheet sits at the window's foot, under the dock.
        sabotage_preload=ruled(
            ".tour-body { flex: none !important; }"
            if short
            else ".tour-coach { bottom: 0 !important; z-index: 1 !important; }"
        ),
    )


# A record, from before the page loads, of every step the tour's address names in turn.
STEPS_SEEN = """{
window.__steps = [];
const real = History.prototype.replaceState;
History.prototype.replaceState = function (state, title, url) {
  const step = url && new URL(url, location.href).searchParams.get("step");
  if (step && window.__steps.at(-1) !== step) window.__steps.push(step);
  return real.call(this, state, title, url);
};
}"""


def _wheel_walk() -> Check:
    """Chapter 1's layers walked by a real mouse wheel (spec §6 tour): Topics' end scrolled to and
    then past, on to Briefs; then, at Briefs' top, scrolled on up, back to Topics and the open step.
    Each pull is a fresh gesture that starts at the edge, as the layers script counts one."""
    down, up = 120, -120
    return Check(
        id="ch1-walk-by-scroll-wheel",
        fixture="en",
        path=f"{PAGE}?step=topics&from=wait",
        preload=STEPS_SEEN,
        act="""
            await onStep(TOPICS);
            await waitFor(() => visible($(".layer-skip")), "the dock");
            scrollTo(0, document.documentElement.scrollHeight);
            await sleep(600);
        """,
        gestures=(
            *({"wheel": down} for _ in range(4)),
            {"wait": 900},
            *({"wheel": up} for _ in range(4)),
            {"wait": 900},
        ),
        script="""
            await onStep(OPEN);
            expect(same(window.__steps, ["topics", "glance", "open"]),
              `the steps went ${window.__steps}`);
        """,
        # The page never takes the pull.
        sabotage="""addEventListener("wheel",
            (e) => e.stopImmediatePropagation(), {capture: true});""",
    )


def _touch_walk(kind: str) -> Check:
    """Chapter 1 walked by a real touch on a phone: at Topics' end, a finger drawn up from the
    window's foot past it moves on to Briefs."""
    return Check(
        id="ch1-walk-by-scroll-touch" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=topics&from=wait",
        width=390,
        height=844,
        act="""
            await onStep(TOPICS);
            await waitFor(() => visible($(".layer-skip")), "the dock");
            scrollTo(0, document.documentElement.scrollHeight);
            await sleep(600);
        """,
        # From the dock's label, which is fixed: a press on the page would first scroll its target
        # to the window's middle, off the layer's end.
        gestures=(
            {"press": ".layer-dock .layer-where", "pointer": "touch"},
            {"move": 0, "dy": -220},
            {"release": True},
            {"wait": 900},
        ),
        script="""
            await onStep(GLANCE);
            expect(stepInAddress() === "glance", location.search);
        """,
        # The page never takes the touch.
        sabotage="""addEventListener("touchmove",
            (e) => e.stopImmediatePropagation(), {capture: true});""",
    )


# The open step with the named Topics card's dialog opened from its title, the tour's bar in it.
_DIALOG_OPEN = """
    await onStep(OPEN);
    $("#topic-1 .topic-open").click();
    await waitFor(() => shown($('#topic-1-dialog[open] [data-tour="dialog-back"]')),
      "the topic dialog's Back");
    await sleep(800);
"""
# Back in the dialog, the dialog closed and the tour still running, on to the vote step.
_DIALOG_CLOSED = f"""
    await waitFor(() => !$("#topic-1-dialog").open, "the dialog to close", 3000);
    await onStep(VOTE);
    expect(location.pathname === {json.dumps(PAGE)}, location.href);
    expect(stepInAddress() === "vote", location.search);
    expect(document.activeElement === $(".tour-title", coach()),
      `focus is on ${{named(document.activeElement)}}`);
"""


def _dialog_back(kind: str) -> Check:
    return Check(
        id="ch1-dialog-back-closes" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=open&from=wait",
        act=_DIALOG_OPEN
        + """
            const bar = $('#topic-1-dialog [data-tour="dialog-bar"]');
            expect($(".pill", bar).textContent === $('[data-tour="badge"]').textContent,
              "the bar has no Demo pill");
            expect(same($$("button", bar).map((b) => b.textContent), [BACK]),
              `the bar offers ${$$("button", bar).map((b) => b.textContent)}`);
        """,
        gestures=(
            {"press": '#topic-1-dialog [data-tour="dialog-back"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 900},
        ),
        script=_DIALOG_CLOSED,
        # Back does nothing.
        sabotage="""document.addEventListener("click", (e) => {
            if (e.target.closest('[data-tour="dialog-back"]')) e.stopPropagation(); }, true);""",
    )


# A sabotage, installed before the page loads: the tour cannot see an open dialog, so Esc in one
# reaches the tour's own Esc, which leaves.
DIALOG_UNSEEN = """{
const real = Document.prototype.querySelector;
Document.prototype.querySelector = function (selector) {
  return selector === "dialog[open]" ? null : real.call(this, selector);
};
}"""


def _dialog_esc() -> Check:
    return Check(
        id="ch1-esc-in-dialog-closes-only-dialog",
        fixture="en",
        path=f"{PAGE}?step=open&from=wait",
        focused=True,
        act=_DIALOG_OPEN,
        gestures=({"key": "Escape"}, {"wait": 1200}),
        script=_DIALOG_CLOSED,
        sabotage_preload=DIALOG_UNSEEN,
    )


# The vote step, the named card's ↑ pressed by a real pointer, and the explainer open on it.
_EXPLAINER_ON = """
    await onStep(VOTE);
    await waitFor(() => shown(lineSvg()), "the vote step's line");
"""


def _explainer_esc() -> Check:
    """Esc in the explainer closes it alone: the tour runs on, to the end of chapter 1."""
    return Check(
        id="ch1-esc-in-explainer-closes-only-it",
        fixture="en",
        path=f"{PAGE}?step=vote&from=wait",
        focused=True,
        act=_EXPLAINER_ON
        + """
            $('#topic-3 [data-vote="up"]').click();
            await waitFor(() => shown(explainer()), "the explainer");
            await sleep(300);
        """,
        gestures=({"key": "Escape"}, {"wait": 600}),
        script=f"""
            expect(!explainer(), "the explainer is still open");
            await onStep(DONE);
            expect(location.pathname === {json.dumps(PAGE)}, location.href);
            expect(!$$("[inert]").length, "the page is still inert");
        """,
        # The explainer never hears its Esc.
        sabotage="""addEventListener("keydown", (e) => {
            if (e.key === "Escape") e.stopImmediatePropagation(); }, true);""",
    )


def _explainer_unlit() -> Check:
    """No glow or line draws over the explainer's scrim: the pointer hides while it is open, as it
    does under a topic dialog, though the step it opened from still names ↑ and ↓."""
    return Check(
        id="ch1-no-pointer-over-explainer",
        fixture="en",
        path=f"{PAGE}?step=vote&from=wait",
        act=_EXPLAINER_ON
        + """
            $('#topic-3 [data-vote="up"]').click();
            await waitFor(() => shown(explainer()), "the explainer");
        """,
        sabotage="""explainer().removeAttribute("aria-modal"); await sleep(1200);""",
        script="""
            await sleep(400);
            const lit = $$(".tour-glow").filter(shown).map((g) => named(g.tourTarget));
            expect(!lit.length, `lit over the explainer: ${lit}`);
            expect(!shown(lineSvg()), "a line draws over the explainer");
        """,
    )


# The browser's own store, kept from before the page's stand-in gives the page one of its own.
OWN_STORAGE = """{ window.__ownStorage = window.localStorage; }"""


def _vote_up_and_down() -> Check:
    """The vote step, once with ↑ and once with ↓ (the address's hash names which): another card's
    vote names the card to press and moves nothing on; the named card's arrow, pressed, opens the
    explainer with ↑ and ↓ each labelled, the one pressed marked, the related row first under ↑
    and last under ↓, and the vote similarity case under ↓ alone. Nothing reaches the browser's
    own storage."""
    return Check(
        id="ch1-vote-up-and-down",
        fixture="en",
        path=(f"{PAGE}?step=vote&from=wait#up", f"{PAGE}?step=vote&from=wait#down"),
        preload=OWN_STORAGE,
        # The pressed mark on the other arrow's case.
        sabotage="""
            const mark = $('[data-tour="yours"]');
            $(`[data-case="${ctx.way === "up" ? "down" : "up"}"] .tour-case-head`).append(mark);
        """,
        act=_EXPLAINER_ON
        + """
            ctx.way = location.hash.slice(1);
            $('#topic-2 [data-vote="up"]').click();
            await waitFor(() => shown($('[data-tour="note"]')), "the note naming the card");
            expect(stepInAddress() === "vote", `another card's vote moved on: ${location.search}`);
            $(`#topic-3 [data-vote="${ctx.way}"]`).click();
            await waitFor(() => shown(explainer()), "the explainer");
            // The replay's end: the ↓ case's card thinned to a Brief.
            await waitFor(() => $('[data-tour="similar-card"].thinned'), "the replay", 5000);
            await sleep(700);
        """,
        script="""
            const way = ctx.way;
            const other = way === "up" ? "down" : "up";
            const kase = (w) => $(`[data-case="${w}"]`, explainer());
            expect(explainer().dataset.dir === way,
              `the explainer is for ${explainer().dataset.dir}`);
            expect($(".tour-case-name", kase("up")).textContent === UP_LABEL
              && $(".tour-case-name", kase("down")).textContent === DOWN_LABEL,
              "↑ and ↓ are not each labelled");
            const yours = (w) => $('[data-tour="yours"]', kase(w));
            expect(shown(yours(way)) && !yours(other), `the pressed mark is not on ${way} alone`);
            const edge = (w) => getComputedStyle(kase(w)).borderTopColor;
            expect(edge(way) !== edge(other), "the pressed case has no edge of its own");
            const rows = (w) => $$(".tour-row", kase(w));
            expect(rows("up")[0].classList.contains("related"),
              "the related row is not first under ↑");
            expect(rows("down").at(-1).classList.contains("related"),
              "the related row is not last under ↓");
            expect($('[data-tour="similar-label"]', kase("down"))?.textContent === SIMILAR
              && !$('[data-tour="next-similar"]', kase("up")),
              "the vote similarity case is not under ↓");
            expect(window.__ownStorage.length === 0,
              `the browser's storage holds ${window.__ownStorage.length} items`);
            expect(window.localStorage !== window.__ownStorage,
              "the page has the browser's storage");
        """,
        receipt=_requests_stay_home,
    )


def _explainer_fits_390(kind: str) -> Check:
    """The explainer at 390 by 844: inside the window, nothing past its sides, its body scrolling
    under a foot whose buttons are in view and take a tap."""
    return Check(
        id="ch1-next-issue-fits-390" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=next&vote=down&from=wait",
        width=390,
        height=844,
        act="""
            await waitFor(() => shown(explainer()), "the explainer");
            await waitFor(() => $('[data-tour="similar-card"].thinned'), "the replay", 5000);
            await sleep(700);
        """,
        script="""
            const card = explainer().getBoundingClientRect();
            expect(card.left >= 0 && card.right <= viewport() && card.top >= 0
              && card.bottom <= innerHeight, `the explainer is at ${JSON.stringify(card)}`);
            const past = $$("*", explainer()).filter((el) => shown(el)
              && el.getBoundingClientRect().right > card.right + 0.5).map(named);
            expect(!past.length, `past the explainer's side: ${past}`);
            const foot = $('[data-tour="next-actions"]').getBoundingClientRect();
            expect(foot.top >= card.top && foot.bottom <= card.bottom + 0.5,
              "the foot is cut by the explainer");
            for (const button of $$("button", $('[data-tour="next-actions"]')))
              expect(lands(button, centre(button).x, centre(button).y),
                `${named(button)} cannot be pressed`);
            const body = $(".tour-next-body");
            expect(body.scrollHeight > body.clientHeight
              && getComputedStyle(body).overflowY === "auto", "the body does not scroll");
        """,
        # The card grows to its content and its foot runs off the window.
        sabotage=restyled(".tour-next", {"max-height": "none"}),
    )


def _wheel_in_coach() -> Check:
    """A wheel over the coach scrolls the coach and never pulls the layer under it, though the page
    is at the layer's end."""
    return Check(
        id="ch1-wheel-in-coach-never-switches-layer",
        fixture="en",
        path=f"{PAGE}?step=topics&from=wait",
        act="""
            await onStep(TOPICS);
            await waitFor(() => visible($(".layer-skip")), "the dock");
            scrollTo(0, document.documentElement.scrollHeight);
            await sleep(900);
        """,
        gestures=(
            {"wheel": 120, "at": ".tour-coach .tour-body"},
            {"wait": 30},
            {"wheel": 120, "at": ".tour-coach .tour-body"},
            {"wait": 30},
            {"wheel": 120, "at": ".tour-coach .tour-body"},
            {"wait": 30},
            {"wheel": 120, "at": ".tour-coach .tour-body"},
            {"wait": 900},
        ),
        script="""
            expect(stepInAddress() === "topics", `the step is ${stepInAddress()}`);
            const layer = $("main > .section[data-layer]:not([hidden])").dataset.layer;
            expect(layer === "topics", `the layer shown is ${layer}`);
        """,
        sabotage_preload=COACH_OPEN,
    )


# A sabotage, installed before the page loads: the coach's isolation gone, every wheel and touch on
# it passed on to the window, as if the tour no longer kept them.
COACH_OPEN = """{
const real = Event.prototype.stopPropagation;
Event.prototype.stopPropagation = function () {
  if (this.currentTarget?.classList?.contains("tour-coach")) return;
  return real.call(this);
};
}"""


def _cue_at_edge(kind: str, width: int, height: int) -> Check:
    """The scroll cue (spec §6 tour): from 720px up it is hidden while the window is short of the
    layer's end and shows once it gets there, in the page's column, clear of the coach and above the
    dock; below 720px it is in the sheet from the start."""
    phone = width <= 720
    return Check(
        id=f"ch1-scroll-cue-shown-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=f"{PAGE}?step=stories&from=wait",
        width=width,
        height=height,
        act="""
            await onStep(STORIES);
            await waitFor(() => $('[data-tour="scroll-cue"]'), "the cue");
            await sleep(300);
            ctx.before = shown($('[data-tour="scroll-cue"]'));
            scrollTo(0, document.documentElement.scrollHeight);
            await sleep(1200);
        """,
        script=(
            """
            const cue = $('[data-tour="scroll-cue"]');
            expect(cue.dataset.dir === "down", `the cue points ${cue.dataset.dir}`);
            expect(shown(cue) && getComputedStyle(cue).visibility === "visible"
              && getComputedStyle(cue).opacity === "1", "the cue is not shown at the layer's end");
            """
            + (
                """
            expect(coach().contains(cue), "the cue is not in the sheet");
            expect(ctx.before, "the cue waited for the layer's end in the sheet");
            """
                if phone
                else """
            expect(!ctx.before, "the cue showed before the layer's end");
            const r = cue.getBoundingClientRect();
            expect(!overlaps(r, coachBox()), "the cue covers the coach");
            expect(r.bottom <= $(".layer-dock").getBoundingClientRect().top,
              "the cue is under the dock");
            """
            )
        ),
        sabotage=restyled(".tour-cue", {"display": "none"}),
    )


def _pressed_in_view_390() -> Check:
    """At 390 a ↓ opens the explainer with its ↓ case below the fold: the explainer scrolls it into
    view, then replays the next issue there, so the move is seen."""
    return Check(
        id="ch1-next-issue-pressed-in-view-390",
        fixture="en",
        path=f"{PAGE}?step=vote&from=wait",
        width=390,
        height=844,
        sabotage_preload="""{
            Element.prototype.scrollBy = function () {};
            Element.prototype.scrollTo = function () {};
        }""",
        act=_EXPLAINER_ON
        + """
            $('#topic-3 [data-vote="down"]').click();
            await waitFor(() => shown(explainer()), "the explainer");
            const kase = $('[data-case="down"]', explainer());
            const body = $(".tour-next-body", explainer());
            const inView = () => {
              const v = body.getBoundingClientRect();
              const r = kase.getBoundingClientRect();
              return r.top >= v.top - 1 && (r.bottom <= v.bottom + 1 || r.height > v.height);
            };
            ctx.first = inView();
            ctx.atReplay = null;
            new MutationObserver(() => { if (ctx.atReplay === null) ctx.atReplay = inView(); })
              .observe($('[data-tour="next-state"]'), { childList: true, characterData: true,
                subtree: true });
            ctx.inView = inView;
            await waitFor(() => $('[data-tour="similar-card"].thinned'), "the replay", 6000);
            await sleep(400);
        """,
        script="""
            expect(!ctx.first, "the ↓ case was in view at 390 from the start: nothing to check");
            expect(ctx.inView(), "the ↓ case is not in view");
            expect(ctx.atReplay === true,
              `the replay began with the ↓ case in view: ${ctx.atReplay}`);
        """,
    )


CHECKS = [
    Check(
        id="tour-skeleton-walk",
        fixture="en",
        path=WAIT_LINK,
        act="""
            ctx.offered = [];
            await walkToEnd(async (step) => {
              if (step === "welcome") expect(document.activeElement === $(".tour-title", coach()),
                "focus is not on the step");
              if (!MODAL_STEPS.has(step)) ctx.offered.push([stepInAddress() ?? step, actions()]);
            });
            // A step that asks for something on the page has no button: doing it moves on.
            const wanted = [["welcome", [START]], ["stories", []], ["topics", []], ["glance", []],
              ["open", []], ["vote", []], ["done", [DONE_NEXT]], ["newsletters", [CH2_NEXT]],
              ["tools", [CH3_NEXT]], ["end", [END_BACK]]];
            expect(same(ctx.offered, wanted), `offered ${JSON.stringify(ctx.offered)}`);
        """,
        gestures=(
            {"press": '[data-tour="back"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(WAITING_PAGE)},
              "the waiting page");
            expect(location.search === {json.dumps(WAITING_MARK)}, location.href);
            expect(location.hash === {json.dumps(WAITING_STEP)}, location.hash);
        """,
        # The end's one button does nothing.
        sabotage="""document.addEventListener("click", (e) => {
            if (e.target.closest('[data-tour="back"]')) e.stopPropagation(); }, true);""",
        receipt=lambda fixture: (
            None if f"GET {WAITING_PAGE}" in fixture.requests else "never reached the waiting page"
        ),
    ),
    Check(
        id="tour-stories-by-scroll",
        fixture="en",
        path=f"{PAGE}?step=stories&from=wait",
        act="""
            await onStep(STORIES);
            await waitFor(() => visible($(".layer-skip")), "the dock");
            scrollTo(0, document.documentElement.scrollHeight);
            await sleep(600);
        """,
        gestures=(
            {"wheel": 120},
            {"wait": 30},
            {"wheel": 120},
            {"wait": 30},
            {"wheel": 120},
            {"wait": 30},
            {"wheel": 120},
            {"wait": 600},
        ),
        script="""
            await onStep(TOPICS);
            expect(stepInAddress() === "topics", location.search);
        """,
        # The page never takes the pull.
        sabotage="""addEventListener("wheel",
            (e) => e.stopImmediatePropagation(), {capture: true});""",
    ),
    Check(
        id="tour-no-request-leaves",
        fixture="en",
        path=WAIT_LINK,
        preload=VIOLATIONS,
        act="""
            await walkToEnd();
            // The page's probe was answered in the page: the votes and the site bar opened.
            await waitFor(() => $$(".vote-group").some(visible), "the vote buttons");
            $('a[href="#"]').click();
            await waitFor(() => shown($('[data-tour="toast"]')), "the demo link's line");
            await sleep(300);
        """,
        script="""
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
            const strays = performance.getEntriesByType("resource").map((e) => new URL(e.name))
              .filter((u) => u.origin !== location.origin
                || !(u.pathname.startsWith("/static/") || u.pathname === "/favicon.svg"))
              .map((u) => u.href);
            expect(!strays.length, `requested ${strays}`);
            expect($('[data-tour="toast"]').textContent === INERT, "no demo link line");
        """,
        # A request the stand-in does not answer: the reading report's beacon.
        sabotage="""navigator.sendBeacon("/api/read", "{}"); await sleep(200);""",
        receipt=_requests_stay_home,
    ),
    *(_fits(kind, 390) for kind in KINDS),
    *(_badge_clear(kind, width) for kind in KINDS for width in (375, 390)),
    *(_toast(kind, width, height) for kind in KINDS for width, height in ((1280, 800), (390, 844))),
    *(_date_one_line(kind, 1280, 800) for kind in KINDS),
    _date_one_line("en", 1440, 900),
    *(
        _glow_on_target(kind, width, height)
        for kind in KINDS
        for width, height in ((1440, 900), (390, 844))
    ),
    *(_line_reaches_glow(kind) for kind in KINDS),
    *(_line_left_margin(kind) for kind in KINDS),
    *(_none_under_sheet(kind) for kind in KINDS),
    _still("en"),
    *(_head_and_action(kind, 844) for kind in KINDS),
    # English words are the longer: the zh-Hant cards fit the short sheet whole.
    _head_and_action("en", 360),
    _wheel_walk(),
    *(_touch_walk(kind) for kind in KINDS),
    *(_dialog_back(kind) for kind in KINDS),
    _dialog_esc(),
    _explainer_esc(),
    _explainer_unlit(),
    _vote_up_and_down(),
    *(_explainer_fits_390(kind) for kind in KINDS),
    _wheel_in_coach(),
    *(_cue_at_edge(kind, 1440, 900) for kind in KINDS),
    _cue_at_edge("en", 390, 844),
    _pressed_in_view_390(),
    Check(
        id="focus-on-step-title-no-ring",
        fixture="en",
        path=WAIT_LINK,
        focused=True,
        act="""
            await onStep(WELCOME);
            $('[data-tour="start"]', coach()).focus();
        """,
        # Started from the keyboard, so the browser would draw a ring on what takes focus next.
        gestures=({"key": "Enter"},),
        script="""
            await onStep(STORIES);
            const title = $(".tour-title", coach());
            expect(document.activeElement === title,
              `focus is on ${named(document.activeElement)}`);
            const ring = getComputedStyle(title);
            expect(ring.outlineStyle === "none" || parseFloat(ring.outlineWidth) === 0,
              `the title draws a ring: ${ring.outline}`);
        """,
        sabotage_preload=ruled(
            ".tour-title:focus { outline: 1px solid var(--accent) !important; }"
        ),
    ),
]


def weight() -> list[tuple[str, int, int, int]]:
    """What the first screen of each catalog's page transfers but the fonts, the browser keeps:
    each file's path, its bytes, gzipped (level 9) and brotli'd (quality 11, by Node's zlib)."""
    rows = []
    for tag, page in TOUR["pages"].items():
        loads = re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="(/static/[^"]+)"', page["html"])
        catalog = re.search(r'<meta name="i18n-catalog" content="([^"]+)">', page["html"])[1]
        seen, queue = [], [*loads, catalog]
        while queue:
            path = queue.pop(0)
            if path in seen:
                continue
            seen.append(path)
            if path.endswith(".js"):
                parent = path.rsplit("/", 1)[0]
                queue += [
                    f"{parent}/{name.removeprefix('./')}"
                    for name in re.findall(
                        r"""^\s*import\b[^;]*?\bfrom\s+["'](\./[^"']+)["']""",
                        FILES[path]["body"],
                        re.MULTILINE,
                    )
                ]
        bodies = [(f"{PAGE} ({tag})", page["html"])] + [(p, FILES[p]["body"]) for p in seen]
        script = (
            "const zlib = require('zlib');"
            "const bodies = JSON.parse(require('fs').readFileSync(0));"
            "process.stdout.write(JSON.stringify(bodies.map((b) => zlib.brotliCompressSync("
            "Buffer.from(b), {params: {[zlib.constants.BROTLI_PARAM_QUALITY]: 11}}).length)));"
        )
        brotli = json.loads(
            subprocess.run(
                ["node", "-e", script],
                input=json.dumps([body for _, body in bodies]),
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        for (path, body), br in zip(bodies, brotli, strict=True):
            raw = body.encode()
            rows.append((path, len(raw), len(gzip.compress(raw, 9)), br))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=None, help="Chromium binary (else $CYRIS_CHROMIUM)")
    parser.add_argument("--only", action="append", default=[], metavar="ID", help="run one check")
    parser.add_argument(
        "--self-test", action="store_true", help="also run every check sabotaged; each must fail"
    )
    parser.add_argument(
        "--weight", action="store_true", help="print the first screen's transfer size, and stop"
    )
    args = parser.parse_args()
    if args.weight:
        require_node()
        print(f"{'':40} {'bytes':>8} {'gzip -9':>8} {'br 11':>8}")
        totals: dict[str, list[int]] = {}
        page = None
        for path, *sizes in weight():
            if path.startswith(f"{PAGE} ("):
                page = path
                totals[page] = [0, 0, 0]
            totals[page] = [a + b for a, b in zip(totals[page], sizes, strict=True)]
            print(f"{path:40} {sizes[0]:>8} {sizes[1]:>8} {sizes[2]:>8}")
        for page, sizes in totals.items():
            print(f"{'first screen of ' + page:40} {sizes[0]:>8} {sizes[1]:>8} {sizes[2]:>8}")
        return

    known = {check.id for check in CHECKS}
    if unknown := sorted(set(args.only) - known):
        parser.error(f"unknown check: {', '.join(unknown)}")
    checks = [check for check in CHECKS if not args.only or check.id in args.only]

    browser = find_browser(args.browser)
    require_node()
    good = True
    with chromium(browser) as socket_url:
        for kind in KINDS:
            mine = [check for check in checks if check.fixture == kind]
            if mine:
                good &= asyncio.run(
                    run_all(mine, socket_url, args.self_test, build_fixture, prelude(kind))
                )
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
