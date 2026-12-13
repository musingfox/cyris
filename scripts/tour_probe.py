#!/usr/bin/env python3
"""Drive the tour's demo issue in headless Chromium and check what a waiting reader gets (ADR-0093).

pytest holds the built page (`tests/test_build_tour.py`) and vitest the Worker's route and policy
(`workers/app/test/hosted_tour.test.js`), but not what the tour does in a browser: that it walks
from the waiting page's link to its end and back, that every request the page makes is answered by
its stand-in or is one of its own files, that it fits a phone, and that its Demo pill covers none of
the site bar's links. This serves the committed `workers/app/src/tour.build.json` page, with the
policy and the Feedback link the hosted Worker gives it, and the `/static/` files of the committed
builds, in-process, and keeps every request it serves as a receipt.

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
        "CH2": "tour.ch2_stub_title",
        "CH2_NEXT": "tour.ch2_stub_next",
        "CH3": "tour.ch3_stub_title",
        "CH3_NEXT": "tour.ch3_stub_next",
        "END": "tour.end_title",
        "END_BACK": "tour.end_back",
        "INERT": "tour.inert_link",
    }
    return {name: t(key) for name, key in keys.items()} | {"STORIES": t("layer.stories")}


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
// Welcome to the end card, by what each step asks: Start, the dock's own Skip to Topics, then the
// stand-in chapters' one button each.
const walkToEnd = async (look = () => {{}}) => {{
  await onStep(WELCOME);
  look("welcome");
  press("start");
  await onStep(STORIES);
  look("stories");
  await waitFor(() => visible($(".layer-skip")), "the dock's Skip");
  $(".layer-skip").click();
  await onStep(CH2);
  look("newsletters");
  press("next");
  await onStep(CH3);
  look("tools");
  press("next");
  await onStep(END);
  look("end");
}};
// Drawn at all: `visible` asks for an offset parent, which a fixed element never has.
const shown = (el) => !!el && el.getClientRects().length > 0;
const overlaps = (a, b) =>
  a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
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


CHECKS = [
    Check(
        id="tour-skeleton-walk",
        fixture="en",
        path=WAIT_LINK,
        act="""
            await onStep(WELCOME);
            expect(document.activeElement === $(".tour-title", coach()),
              "focus is not on the step");
            expect(same(actions(), [START]), `welcome offers ${actions()}`);
            press("start");
            await onStep(STORIES);
            // A step that asks for something on the page has no button: doing it moves on.
            expect(same(actions(), []), `the step offers ${actions()}`);
            expect(stepInAddress() === "stories", location.search);
            await waitFor(() => visible($(".layer-skip")), "the dock's Skip");
            $(".layer-skip").click();
            await onStep(CH2);
            expect(same(actions(), [CH2_NEXT]), `chapter 2 offers ${actions()}`);
            press("next");
            await onStep(CH3);
            expect(same(actions(), [CH3_NEXT]), `chapter 3 offers ${actions()}`);
            press("next");
            await onStep(END);
            expect(same(actions(), [END_BACK]), `the end offers ${actions()}`);
            expect(stepInAddress() === "end", location.search);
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
            await onStep(CH2);
            expect(stepInAddress() === "newsletters", location.search);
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
