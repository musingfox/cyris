#!/usr/bin/env python3
"""Drive the tour's demo pages in headless Chromium and check what a waiting reader gets (ADR-0093).

pytest holds the built pages (`tests/test_build_tour.py`) and vitest the Worker's routes and policy
(`workers/app/test/hosted_tour.test.js`), but not what the tour does in a browser: that it walks
from the waiting page's link through chapter 1 to the demo settings page and from chapter 2's end
back, that every request the pages make is answered by their stand-in or is one of their own files,
that they fit a phone, that the Demo pill covers none of the site bar's links, and that the pointer
lights exactly the element a step names, in that element's shape, with one line from the coach that
ends on the glow, climbs a phone's left margin, shows nothing under the sheet or a modal and holds
still under reduced motion; that chapter 1 walks by real wheel and touch scrolls, its topic dialog
and next-issue explainer close alone, its vote shows what each arrow does, and a wheel over the
coach never switches a layer; and that chapter 2 walks by what each step asks to Keep and to Stop,
lights each of its targets in the Inbox, the simulated window and the source dialog, resumes Gmail's
state on a reload, and writes nothing: no token on its page, every save answered in the page in
words, no store or cookie written, the clipboard given the reader's own address by Copy and
nothing when they have none, and the confirmation link opening nothing; that
chapter 3 presses through a tool's connecting one screen at a time, each labelled as a demo, asks
one question at a time, lights the items each answer cites, fits a phone's sheet, and sends and
stores nothing on `Yes, add them` or on `Not now`; that the end card's primary goes back where
the tour was opened and its `Connect my AI tool` to the settings page's AI tools; and, across the
whole tour, that every step opens by its own address with no error from the page's scripts, nothing
of any step is cut at 390px, the tour walks from welcome to the end card by keys alone with focus
always shown, nothing of it moves under reduced motion, and each page's first screen transfers
within `FIRST_SCREEN_GZIP_BUDGET`. This serves
the built `workers/app/src/tour.build.json` pages (`scripts/check.sh build` first), with the
policy and the Feedback link the hosted Worker gives them and, on the settings page, an invented
reader's own newsletter address in place of the demo's and the Gmail mail naming it as the Worker's
own `mailView` reads it (run under Node), or, in each catalog's `:not-ready` fixture, the build's
page for a reader with no address (ADR-0100); and the `/static/` files of the builds, in-process,
and keeps every request it serves as a receipt.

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
import functools
import gzip
import json
import re
import subprocess
from dataclasses import dataclass, field, replace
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
# Each catalog's demo settings page as the Worker serves it to a reader with no newsletter address
# yet (ADR-0100): `<tag>:not-ready`. A fixture named by its catalog alone serves a reader with one,
# `OWN_ADDRESS`, invented, as an operator's inbound domain would write it.
NOT_READY = ":not-ready"
FIXTURES = (*KINDS, *(f"{kind}{NOT_READY}" for kind in KINDS))
OWN_ADDRESS = "k7q2xmzt4vbnr5hj6wcd3fgsla@in.example.invalid"
PAGE = "/tour"
# The demo settings page, chapter 2's (workers/app/src/hosted_tour.js `TOUR_SETTINGS_PAGE`), and
# where chapter 2 opens on each page: the address chapter 1's end goes to, and the new source's
# step the settings page's last card goes to.
SETTINGS_PAGE = "/tour/settings"
SETTINGS_START = f"{SETTINGS_PAGE}?step=nl-address&from=wait#inbox"
SOURCE_START = f"{PAGE}?step=nl-source&from=wait"
TOOL_START = f"{PAGE}?step=ai-tool&from=wait"
CHAT_START = f"{PAGE}?step=ai-chat&tool=claude&asked=0&from=wait"
# The waiting page's way into the tour, as the hosted wizard the Worker serves names it.
WAIT_LINK = re.search(r'id="o-wait-tour" href="([^"]+)"', SHARED["onboarding"]["en"]["html"])[
    1
].replace("&amp;", "&")
# Where the tour goes back to from the waiting page (static/tour.js `BACK.wait`), marked so the
# page offers a made issue rather than opening it (ADR-0096).
WAITING_PAGE = "/onboarding"
# Where the end card's `Connect my AI tool` goes: the reader's own settings, at its AI tools.
OWN_SETTINGS = "/settings"
AI_TOOLS = "#ai-tools"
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
# How long a new line takes to draw out (static/tour.js), which a look at it waits for.
GLIDE_MS = int(re.search(r"const GLIDE_MS = (\d+);", FILES["/static/tour.js"]["body"])[1])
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


@functools.cache
def gmail_mail(own: str | None = OWN_ADDRESS) -> str:
    """The elements the hosted Worker adds to the demo settings page (workers/app/src/hosted_tour.js
    `demoHead`): the invented Gmail mail as its own `mailView` reads it, run here under Node, once,
    when the page is first asked for; and with the reader's own address `own`, the mail naming it in
    place of the build's placeholder, and the address itself. The swap is re-implemented here, not
    run: the Worker's own is held by `workers/app/test/hosted_tour.test.js` ("puts in a tenant's own
    address, as their Inbox shows it, and the Gmail mail names it in place of the demo's", and
    "writes the address into the mail as it is, with no replacement pattern expanded")."""
    mail = dict(TOUR["gmail_mail"])
    if own:
        mail["text"] = mail["text"].replace(TOUR["inbox_placeholder"], own)
    script = (
        f"import {{ mailView }} from {json.dumps((BUILDS / 'hosted_inbox.js').as_uri())};"
        "let input = ''; for await (const chunk of process.stdin) input += chunk;"
        "process.stdout.write(JSON.stringify(mailView(JSON.parse(input))));"
    )
    view = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(mail),
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    def island(element: str, body: str) -> str:
        body = body.replace("<", "\\u003c")
        return f'<script type="application/json" id="{element}">{body}</script>\n'

    return island("tour-mail", view) + (island("tour-address", json.dumps(own)) if own else "")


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
    """The demo page and its files; `requests` is every request served, `METHOD path`, and `served`
    each answered one's path, type and body as it went out."""

    app: web.Application
    requests: list[str] = field(default_factory=list)
    served: list[tuple[str, str, bytes]] = field(default_factory=list)


def build_fixture(name: str) -> TourFixture:
    kind, not_ready, rest = name.partition(NOT_READY)
    if rest or kind not in KINDS:
        raise ValueError(f"no tour fixture {name}")
    own = None if not_ready else OWN_ADDRESS
    page = TOUR["pages"][kind]
    app = web.Application()
    fixture = TourFixture(app)

    @web.middleware
    async def kept(request: web.Request, handler):
        fixture.requests.append(f"{request.method} {request.path}")
        response = await handler(request)
        if response.status == 200 and isinstance(response.body, bytes):
            fixture.served.append((request.path_qs, response.content_type, response.body))
        return response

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

    # The demo settings page, as the Worker serves it: the mail its mailView read in the head, and
    # the reader's own address when the fixture's reader has one.
    settings_page = TOUR["settings_pages"][kind]

    async def settings(request: web.Request) -> web.Response:
        origin = f"{request.scheme}://{request.host}"
        html = settings_page["html"].replace("</head>", f"{gmail_mail(own)}</head>", 1)
        return web.Response(
            text=with_feedback(html, kind),
            content_type="text/html",
            headers={
                "Content-Security-Policy": tour_policy(origin, settings_page),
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
    app.router.add_get(SETTINGS_PAGE, settings)
    app.router.add_get("/static/{path:.+}", static)
    app.router.add_get(WAITING_PAGE, waiting)
    # And for the reader's own settings page, which the end card's second button opens.
    app.router.add_get(OWN_SETTINGS, waiting)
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
        "ADDRESS": "tour.ch2_address_title",
        "GMAIL": "tour.ch2_gmail_title",
        "GMAIL_ADD": "tour.gmail_add",
        "GMAIL_FILTER": "tour.gmail_create_filter",
        "GMAIL_FORWARD": "tour.gmail_forward_it",
        "SIMULATED": "tour.simulated",
        "GMAIL_NOTE": "tour.ch2_gmail_note",
        "TO_ISSUE": "tour.ch2_back_title",
        "TO_ISSUE_NEXT": "tour.ch2_back_next",
        "SOURCE": "digest.source_new",
        "CH2_DONE": "tour.ch2_done_title",
        "CH2_KEPT": "tour.ch2_done_kept",
        "CH2_STOPPED": "tour.ch2_done_stopped",
        "CH2_NEXT": "tour.ch2_done_next",
        "AWAY_INBOX": "tour.ch2_away_inbox",
        "SAVES_NOTHING": "tour.saves_nothing",
        "COPIED": "inbox.copied",
        "ADDRESS_DEMO": "tour.ch2_address_body",
        "ADDRESS_OWN": "tour.ch2_address_body_own",
        "PICK": "tour.ch3_pick_title",
        "CH3_NOTE": "tour.ch3_note",
        "LINKED_NEXT": "tour.ch3_linked_next",
        "AGREE": "tour.ch3_agree",
        "DECLINE": "tour.ch3_decline",
        "ADDED": "tour.ch3_added",
        "DECLINED": "tour.ch3_declined",
        "CH3_NEXT": "tour.ch3_done_next",
        "ALLOW": "oauth.allow",
        "END": "tour.end_title",
        "END_BACK": "tour.end_back",
        "END_BACK_SETTINGS": "tour.end_back_settings",
        "END_CONNECT": "tour.end_connect",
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
// Welcome to chapter 1's end card, by what each step asks: Start; the dock's own Skip to Topics
// and on to Briefs, and its Back to Topics; the named Topics card opened and closed by the bar's
// Back; ↑ on the voted card, and Back to this issue. `look` sees each step, the topic dialog's and
// the explainer's too. The end card's one button goes to the demo settings page, which a gesture
// presses, since the act's page goes with it.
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
}};
// Chapter 2 on the demo settings page, from its address to the card back to the issue, by what
// each step asks: the page's Copy; in the simulated window Add a forwarding address; the waiting
// mail's confirmation link; Create filter and Forward it. Its button to the issue is a gesture's.
const gmailState = () => new URLSearchParams(location.search).get("gmail");
const windowPress = () => $('[data-tour="window-press"]', coach());
const CONFIRM = "#inbox-mail [data-confirm] a";
const walkSettings = async (look = () => {{}}) => {{
  await onStep(ADDRESS);
  await waitFor(() => shown($("#inbox-copy")), "the page's Copy");
  await look("nl-address");
  $("#inbox-copy").click();
  await waitFor(() => gmailState() === "forward" && windowPress(), "Gmail's first state");
  await look("nl-gmail:forward");
  windowPress().click();
  await waitFor(() => gmailState() === "verify" && shown($(CONFIRM)), "the verification mail");
  await sleep(300);
  await look("nl-gmail:verify");
  $(CONFIRM).click();
  await waitFor(() => gmailState() === "filter" && windowPress(), "Create filter");
  await look("nl-gmail:filter");
  windowPress().click();
  await waitFor(() => gmailState() === "forward-it" && windowPress(), "Forward it");
  await look("nl-gmail:forward-it");
  windowPress().click();
  await onStep(TO_ISSUE);
  await look("nl-back");
}};
// Chapter 2 on the issue: the new source's mark, `decision` in its dialog, then each card's one
// button to the end.
const walkSource = async (decision, look = () => {{}}) => {{
  await onStep(SOURCE);
  await waitFor(() => $("button.source-mark"), "the source mark as a button");
  await look("nl-source");
  $("button.source-mark").click();
  await waitFor(() => stepInAddress() === "nl-dialog" && $("#source-dialog[open]"),
    "the source dialog");
  await sleep(300);
  await look("nl-dialog");
  $(`#source-dialog [data-decision="${{decision}}"]`).click();
  await onStep(CH2_DONE);
  await look("nl-done");
  press("next");
  await onStep(PICK);
}};
// Chapter 3 on the issue, from the tools to the end card, by what each step asks: `tool` pressed;
// each connecting screen's one button in the simulated window; the linked card's button on; each
// question the window's foot offers, in turn; `decision` on the proposal; the button to the end.
// A press in the window cuts each answer short to its end, as a reader's press does, so each is
// seen whole.
const windowState = () => $('[data-tour="window"]', coach())?.dataset.state;
const footButtons = () => [...coach().getElementsByClassName("tour-window-foot")]
  .flatMap((foot) => [...foot.getElementsByTagName("button")]);
const cutShort = () => $('[data-tour="window"]', coach())
  ?.dispatchEvent(new PointerEvent("pointerdown", {{ bubbles: true }}));
const walkTool = async (decision = "agree", look = () => {{}}, tool = "claude") => {{
  await onStep(PICK);
  await look("ai-tool");
  [...coach().getElementsByTagName("button")].find((b) => b.dataset.tool === tool).click();
  for (let seen = 0; seen < 6; seen++) {{
    await waitFor(() => stepInAddress() === "ai-connect" && windowState(), "a connecting screen");
    const state = windowState();
    await look(`ai-connect:${{state}}`);
    if (state === "linked") break;
    cutShort();
    windowPress().click();
    await waitFor(() => windowState() !== state, `the screen after ${{state}}`);
  }}
  press("next");
  await waitFor(() => stepInAddress() === "ai-chat" && windowState() === "chat", "the chat");
  for (let asked = 0; asked < 3; asked++) {{
    await waitFor(() => footButtons().length === 1, "a question");
    await look(`ai-chat:${{asked}}`);
    footButtons()[0].click();
    cutShort();
  }}
  await waitFor(() => footButtons().length === 2, "the proposal");
  await look("ai-chat:3");
  $(`[data-tour="${{decision}}"]`, coach()).click();
  cutShort();
  await waitFor(() => $(`[data-tour="${{decision === "agree" ? "added" : "declined"}}"]`, coach()),
    "the answer to the proposal");
  await look("ai-chat:decided");
  press("next");
  await onStep(END);
  await look("end");
}};
// Whichever walk the page the check opened is at.
const walkHere = (look) => location.pathname === {json.dumps(SETTINGS_PAGE)}
  ? walkSettings(look)
  : stepInAddress() === "nl-source" ? walkSource("keep", look)
  : stepInAddress() === "ai-tool" ? walkTool("agree", look) : walkToEnd(look);
const explainer = () => $('[data-tour="next-issue"]');
// The steps a modal covers the coach in.
const MODAL_STEPS = new Set(["dialog", "next", "nl-dialog"]);
// Drawn at all: `visible` asks for an offset parent, which a fixed element never has.
const shown = (el) => !!el && el.getClientRects().length > 0;
const overlaps = (a, b) =>
  a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
// The pointer (spec §4 tour pointer). What each step names, found by the probe on its own: from
// the element's id down, so no page-wide query the tour itself makes can stand in for it.
// `explained` is what the step explains, `controls` what it asks to press; a step under a modal
// names nothing.
const byId = (id) => document.getElementById(id);
const inboxTab = () => [...document.getElementsByClassName("tab")]
  .find((t) => t.dataset.tab === "inbox");
const guideStep = (n) => inboxTab()?.getElementsByTagName("ol")[0]?.children[n - 1];
const windowButton = () => [...coach().getElementsByTagName("button")]
  .find((b) => b.dataset.tour === "window-press");
const confirmLink = () => [...(byId("inbox-mail")?.getElementsByTagName("a") ?? [])]
  .find((a) => a.parentElement.hasAttribute("data-confirm"));
const topicTitle = (card) => byId(card)?.getElementsByClassName("topic-open")[0];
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
  // Chapter 2: the Inbox's address and Copy; each of Gmail's states, the page's guide step that
  // says it and the window's one button, or the waiting mail's confirmation link; the new source's
  // mark; and in its dialog, Keep and Stop.
  "nl-address": () => ({{ explained: byId("inbox-address"), controls: [byId("inbox-copy")] }}),
  "nl-gmail:forward": () => ({{ explained: guideStep(2), controls: [windowButton()] }}),
  "nl-gmail:verify": () => ({{ explained: guideStep(3), controls: [confirmLink()] }}),
  "nl-gmail:filter": () => ({{ explained: guideStep(4), controls: [windowButton()] }}),
  "nl-gmail:forward-it": () => ({{ explained: guideStep(4), controls: [windowButton()] }}),
  "nl-source": () => ({{ controls: [document.getElementsByClassName("source-mark")[0]] }}),
  "nl-dialog": () => ({{ controls: ["keep", "stop"].map((way) =>
    [...byId("source-dialog").getElementsByTagName("button")]
      .find((b) => b.dataset.decision === way)) }}),
  // Chapter 3: each of the five tools; each connecting screen's one button in the window, and on
  // the linked screen nothing; in the chat what the window's foot offers, and the titles of the
  // Topics cards each answer cites (the first answer two, the next two the card they ask about).
  "ai-tool": () => ({{ controls: [...coach().getElementsByTagName("button")]
    .filter((b) => b.dataset.tool) }}),
  ...Object.fromEntries(["form", "detected", "connector", "consent"]
    .map((state) => [`ai-connect:${{state}}`, () => ({{ controls: [windowButton()] }})])),
  "ai-connect:linked": () => ({{}}),
  "ai-chat:0": () => ({{ controls: footButtons() }}),
  "ai-chat:1": () => ({{ explained: [topicTitle("topic-1"), topicTitle("topic-3")],
    controls: footButtons() }}),
  "ai-chat:2": () => ({{ explained: [topicTitle("topic-2")], controls: footButtons() }}),
  "ai-chat:3": () => ({{ explained: [topicTitle("topic-2")], controls: footButtons() }}),
  "ai-chat:decided": () => ({{ explained: [topicTitle("topic-2")] }}),
}};
const {{ GAP, REACH, DOT_R, BEND }} = {json.dumps(GEOMETRY)};
// How long a new line takes to draw out (static/tour.js GLIDE_MS).
const GLIDE = {GLIDE_MS};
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
// In the page's view: under the site bar, above the dock or a phone's sheet, clear of the coach;
// a target in the coach or an open dialog is in view where it is drawn. A target out of view is lit
// by nothing (spec §4 tour pointer).
const inView = (el) => {{
  const r = el.getBoundingClientRect();
  if (coach().contains(el) || el.closest("dialog[open]")) return r.height > 0;
  const top = $(".site-bar")?.getBoundingClientRect().bottom ?? 0;
  const dock = $(".layer-dock");
  const bottom = dock?.getClientRects().length ? dock.getBoundingClientRect().top : innerHeight;
  return r.top >= top && r.bottom <= bottom && !overlaps(r, coachBox());
}};
const glowProblems = (what, glow, target, gap = GAP) => {{
  if (target && !inView(target))
    return shown(glow) && glow.tourTarget === target ? [`${{what}}: lit out of view`] : [];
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
  const explained = [named.explained ?? []].flat();
  const lit = $$('[data-tour="glow-control"]').filter(shown);
  const litExplained = $$('[data-tour="glow-explained"]').filter(shown);
  const problems = [];
  const told = explained.filter((item) => inView(item));
  if (litExplained.length !== told.length)
    problems.push(`${{step}}: ${{litExplained.length}} explained glows `
      + `for ${{told.length}} in view`);
  const seen = controls.filter((control) => inView(control));
  if (lit.length !== seen.length)
    problems.push(`${{step}}: ${{lit.length}} control glows for ${{seen.length}} controls in view`);
  explained.forEach((item, i) => problems.push(...glowProblems(`${{step}} explained ${{i + 1}}`,
    litExplained.find((glow) => glow.tourTarget === item) ?? litExplained[i], item)));
  // Two controls on one line, or one above the other: each glow half the space between them out,
  // so they never overlap.
  const gapOf = (control) => controls.reduce((gap, other) => {{
    if (other === control) return gap;
    const r = control.getBoundingClientRect();
    const o = other.getBoundingClientRect();
    const row = o.top < r.bottom && r.top < o.bottom;
    const column = o.left < r.right && r.left < o.right;
    if (!row && !column) return gap;
    const space = row ? Math.max(o.left - r.right, r.left - o.right)
      : Math.max(o.top - r.bottom, r.top - o.bottom);
    return space >= 0 ? Math.min(gap, space / 2) : gap;
  }}, GAP);
  controls.forEach((control, i) => problems.push(...glowProblems(`${{step}} control ${{i + 1}}`,
    lit.find((glow) => glow.tourTarget === control) ?? lit[i], control, gapOf(control))));
  for (let i = 1; i < lit.length; i++)
    for (let k = 0; k < i; k++)
      if (overlaps(lit[i].getBoundingClientRect(), lit[k].getBoundingClientRect()))
        problems.push(`${{step}}: two control glows overlap into one`);
  // Over an open dialog no line is drawn: the coach is under its backdrop; nor to a control in the
  // coach itself, which is lit where it is.
  const any = [...explained, ...controls.filter((el) => el && !coach().contains(el))]
    .some((el) => el && inView(el)) && !$("dialog[open]");
  if (any && !shown(lineSvg())) problems.push(`${{step}}: no line`);
  if (!any && shown(lineSvg())) problems.push(`${{step}}: a line with nothing named`);
  return problems;
}};
// What the drawn line runs over, as `x,y over <what>`: every point along it, every 2px, that lies
// in a word's box or a control's box on the page, but its own target's, the coach's and the
// pointer's. The line passes over nothing but its way to its target.
const lineHits = () => {{
  if (!shown(lineSvg())) return [];
  const target = lineSvg().tourTarget;
  const pointer = $('[data-tour="pointer"]');
  const skip = (el) => !el || coach().contains(el) || pointer.contains(el)
    || (target && (target.contains(el) || el.contains(target)));
  const boxes = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {{
    if (!node.textContent.trim() || skip(node.parentElement)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) boxes.push([r, node.parentElement]);
  }}
  for (const el of document.querySelectorAll("a, button, input, select, textarea, [role=link]")) {{
    if (skip(el)) continue;
    for (const r of el.getClientRects()) boxes.push([r, el]);
  }}
  const live = boxes.filter(([r]) => r.width > 2 && r.height > 2);
  const hits = [];
  const points = route();
  for (let i = 1; i < points.length; i++) {{
    const a = points[i - 1], b = points[i];
    const n = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.y - a.y) / 2));
    for (let k = 0; k <= n; k++) {{
      const x = a.x + ((b.x - a.x) * k) / n, y = a.y + ((b.y - a.y) * k) / n;
      const hit = live.find(([r]) => x > r.left + 1 && x < r.right - 1 && y > r.top + 1
        && y < r.bottom - 1);
      if (hit && !hits.some((h) => h.el === hit[1]))
        hits.push({{ el: hit[1], at: `${{Math.round(x)}},${{Math.round(y)}}` }});
    }}
  }}
  return hits.map((h) => `${{h.at}} over ${{named(h.el)}}`);
}};
// Until the page has stopped scrolling a step's target into place.
const still = async () => {{
  let last = null;
  for (let i = 0; i < 60; i++) {{
    const now = `${{scrollX}},${{scrollY}}`;
    if (now === last) return;
    last = now;
    await sleep(100);
  }}
}};
"""


def prelude(tag: str) -> str:
    return base_prelude() + tour_prelude(tag)


def _requests_stay_home(fixture: TourFixture) -> str | None:
    """Every request served is the page, one of its files, or the icon: no route was asked."""
    strays = [
        r
        for r in fixture.requests
        if not re.fullmatch(r"GET (/tour|/tour/settings|/static/.+|/favicon\.svg)", r)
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
              // And the chapter's name inside its own box, which the tops above do not see.
              const range = document.createRange();
              range.selectNodeContents($(".tour-head", coach()).firstElementChild);
              const lines = new Set([...range.getClientRects()].filter((r) => r.width > 0)
                .map((r) => Math.round(r.top))).size;
              if (lines > 1) ctx.problems.push(`${what}: the chapter's name is on ${lines} lines`);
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
# the container round it, the card round a title, the vote group round an arrow, the line round
# Copy, the list round a guide step, the window's body round its button, the block round the
# confirmation link, the meta row round the source mark or the actions round Keep and Stop, as a
# step that named the container would light it.
GLOW_ON_CARD = """{
const real = Document.prototype.querySelector;
const named = [/\\.item-title a$/, /\\.topic-open$/, /\\.text a$/, /\\[data-vote="(up|down)"\\]$/,
  /#inbox-(copy|address)$/, /li:nth-child\\(\\d\\)$/, /\\[data-tour="window-press"\\]$/,
  /\\[data-confirm\\] a$/, /\\.source-mark$/, /\\[data-decision="(keep|stop)"\\]$/,
  /\\[data-tour="(tool|ask|agree|decline)"\\](\\[data-tool="\\w+"\\])?$/];
const round = ".featured-item, .news-cluster, .headline-item, .vote-group, .actions-line, ol, "
  + ".tour-window-row, .tour-window-body, .tour-window-foot, .tour-tools, [data-confirm], .meta, "
  + ".source-dialog-actions";
Document.prototype.querySelector = function (selector) {
  const found = real.call(this, selector);
  return found && named.some((tail) => tail.test(selector))
    ? found.parentElement.closest(round)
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
            const cue = () => $('[data-tour="scroll-cue"]');
            const up = () => shown(cue()) && getComputedStyle(cue()).visibility === "visible"
              && getComputedStyle(cue()).opacity === "1";
            // Two frames: the cue decides whether to show on the frame after it is added. On a
            // phone it shows at once, so that is waited for, as long as it takes.
            await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
            ctx.before = innerWidth <= 720
              ? await waitFor(up, "the cue in the sheet").then(() => true, () => false)
              : shown(cue());
            scrollTo(0, document.documentElement.scrollHeight);
            // Then shown and its entrance over, however long the page takes to get there.
            await waitFor(up, "the cue at the layer's end").catch(() => {});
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


def _ch2_glow(kind: str, width: int, height: int) -> Check:
    """Override 1 of the tour's M6: every chapter 2 step that points lights exactly each element it
    names, Copy and the address, each of Gmail's states its page's guide step and its window's
    button or the waiting mail's confirmation link, the new source's mark, and in its dialog Keep
    and Stop each on itself; never a container round one; the cards that inform light nothing.
    Walked on the demo settings page from its address, and on the issue from the new source."""
    return Check(
        id=f"ch2-glow-is-the-named-target-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=(SETTINGS_START, SOURCE_START),
        width=width,
        height=height,
        sabotage_preload=GLOW_ON_CARD,
        act="""
            ctx.problems = [];
            await walkHere(async (step) => {
              // The step settles: its target scrolled into view and lit, the last one's line gone.
              await sleep(250);
              await waitFor(() => !pointerProblems(step).length, `${step}'s pointer`, 3000)
                .catch(() => {});
              ctx.problems.push(...pointerProblems(step));
            });
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
    )


def _ch2_walk(decision: str) -> Check:
    """Chapter 2 walked by what each step asks (spec §6 tour): on the demo settings page Copy, the
    simulated window's Add a forwarding address, the waiting mail's confirmation link, Create
    filter and Forward it, its last card's button to the issue; there the new source's mark and
    `decision` in its dialog, which the stand-in takes and the mark shows, the chapter's end saying
    what it did, and its one button to chapter 3. Every request the two pages make is one of theirs,
    and the policy refuses none."""
    review = "kept" if decision == "keep" else "declined"
    said = "CH2_KEPT" if decision == "keep" else "CH2_STOPPED"
    return Check(
        id=f"ch2-walk-{decision}",
        fixture="en",
        path=SETTINGS_START,
        # Copy writes the reader's own address to the clipboard, which the headless browser refuses:
        # the recorder takes it as made.
        preload=VIOLATIONS + WRITES,
        act="""
            ctx.offered = [];
            await walkSettings(async (step) => {
              ctx.offered.push([step, actions()]);
              if (step === "nl-gmail:forward" || step === "nl-gmail:verify") {
                const pill = $('[data-tour="window"] [data-tour="window-pill"]', coach());
                expect(pill?.textContent === SIMULATED && pill.closest(".tour-window-bar"),
                  `${step}: the window's frame carries no Demo screen pill`);
              }
            });
            expect($("#inbox-copy-result").textContent === COPIED,
              `Copy said ${$("#inbox-copy-result").textContent || "nothing"}`);
            const wanted = [["nl-address", []], ["nl-gmail:forward", []], ["nl-gmail:verify", []],
              ["nl-gmail:filter", []], ["nl-gmail:forward-it", []], ["nl-back", [TO_ISSUE_NEXT]]];
            expect(same(ctx.offered, wanted), `offered ${JSON.stringify(ctx.offered)}`);
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
        """,
        gestures=(
            {"press": '[data-tour="next"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(PAGE)}, "the issue");
            expect(stepInAddress() === "nl-source", location.href);
            await walkSource({json.dumps(decision)}, async (step) => {{
              if (step !== "nl-done") return;
              const decided = new URLSearchParams(location.search).get("decision");
              expect(decided === {json.dumps(decision)}, location.href);
              const mark = $(".source-mark");
              expect(mark.dataset.review === {json.dumps(review)},
                `the mark shows ${{mark.dataset.review}}`);
              await still();
              expect(inView(mark), "the repainted mark is out of view at the chapter's end");
              expect(coach().textContent.includes({said}), "the end does not say what it did");
            }});
            expect(!window.__violations.length, `refused: ${{window.__violations.join(", ")}}`);
        """,
        # The dialog's decisions are lost before the page or the tour hears them.
        sabotage_preload="""addEventListener("click", (e) => {
            if (e.target.closest?.("#source-dialog [data-decision]")) e.stopImmediatePropagation();
        }, true);""",
        receipt=lambda fixture: (
            _requests_stay_home(fixture)
            or (None if f"GET {PAGE}" in fixture.requests else "never reached the issue")
        ),
    )


def _ch2_no_write_leaves() -> Check:
    """Override 3 of M6: a save on the demo settings page, through its own form, is answered in the
    page with the sentence that a demo saves nothing; the walk and the save send nothing but the
    page's own files, and the policy refuses nothing, for the stand-in asked nothing of a route."""
    return Check(
        id="ch2-no-write-leaves",
        fixture="en",
        path=SETTINGS_START,
        preload=VIOLATIONS,
        act="""
            await walkSettings();
            location.hash = "digest";
            await waitFor(() => !byId("digest-form").hidden, "the Digest category");
            const scale = byId("type-scale");
            scale.value = scale.value === "1" ? "1.125" : "1";
            scale.dispatchEvent(new Event("input", { bubbles: true }));
            scale.dispatchEvent(new Event("change", { bubbles: true }));
            await waitFor(() => !byId("save-digest").disabled, "Save, once a value changed");
            byId("save-digest").click();
            await waitFor(() => shown(byId("digest-result")), "the save's answer");
            await sleep(300);
        """,
        script="""
            expect(byId("digest-result").textContent.includes(SAVES_NOTHING),
              `the save said: ${byId("digest-result").textContent}`);
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
            const strays = performance.getEntriesByType("resource").map((e) => new URL(e.name))
              .filter((u) => u.origin !== location.origin
                || !(u.pathname.startsWith("/static/") || u.pathname === "/favicon.svg"))
              .map((u) => u.href);
            expect(!strays.length, `requested ${strays}`);
        """,
        # A write the stand-in does not answer, sent past it.
        sabotage="""navigator.sendBeacon("/api/settings/values", "{}"); await sleep(200);""",
        receipt=_requests_stay_home,
    )


# Recorded from before the page loads: every write to the browser's own stores and cookie (by
# `document.cookie` or `cookieStore`), and apart from them each text written to the clipboard, by
# the prototypes the page's stand-in's own replacements do not share. A headless browser has no
# clipboard to write to: a write it refuses is taken as made, as a reader's would be.
WRITES = """{
window.__writes = [];
window.__copied = [];
window.__ownStorage = window.localStorage;
window.__ownSession = window.sessionStorage;
for (const name of ["setItem", "removeItem", "clear"]) {
  const real = Storage.prototype[name];
  Storage.prototype[name] = function (...args) {
    window.__writes.push(`storage.${name}`);
    return real.apply(this, args);
  };
}
if (window.CookieStore) {
  for (const name of ["set", "delete"]) {
    const real = CookieStore.prototype[name];
    CookieStore.prototype[name] = function (...args) {
      window.__writes.push(`cookieStore.${name}`);
      return real.apply(this, args);
    };
  }
}
const cookie = Object.getOwnPropertyDescriptor(Document.prototype, "cookie");
Object.defineProperty(Document.prototype, "cookie", {
  configurable: true,
  get() { return cookie.get.call(this); },
  set(value) { window.__writes.push("cookie"); cookie.set.call(this, value); },
});
if (window.Clipboard) {
  const write = Clipboard.prototype.writeText;
  Clipboard.prototype.writeText = function (...args) {
    window.__copied.push(String(args[0]));
    return write.apply(this, args).catch(() => {});
  };
}
}"""


def _ch2_no_token() -> Check:
    """Override 3 of M6: the demo settings page carries no vote token and no form token, so no route
    that writes would take a request from it."""
    return Check(
        id="ch2-no-token",
        fixture="en",
        path=SETTINGS_START,
        act="""await onStep(ADDRESS);""",
        script="""
            const tokens = [...document.getElementsByTagName("meta")]
              .filter((m) => /^cyris-(vote|form)-token$/.test(m.name)).map((m) => m.name);
            expect(!tokens.length, `the page carries ${tokens}`);
        """,
        # A token in the head, as the Worker puts in the reader's own settings page.
        sabotage="""const meta = document.createElement("meta");
            meta.name = "cyris-form-token"; meta.content = "x"; document.head.append(meta);""",
    )


# What the Inbox's Copy is pressed with on the step that asks for it.
_COPY = """
    await onStep(ADDRESS);
    await waitFor(() => shown(byId("inbox-copy")), "Copy");
    ctx.said = $(".tour-text", coach()).textContent;
    byId("inbox-copy").click();
    await waitFor(() => shown(byId("inbox-copy-result")), "Copy's answer");
"""


def _ch2_clipboard_own() -> Check:
    """ADR-0100: a reader with a newsletter address sees it in the demo's Inbox, is told it is
    their own, and the page's Copy, pressed as the step asks, writes exactly that address to the
    clipboard, so they can paste it into Gmail."""
    return Check(
        id="ch2-clipboard-gets-the-address",
        fixture="en",
        path=SETTINGS_START,
        focused=True,
        preload=WRITES,
        act=_COPY,
        script=f"""
            const own = {json.dumps(OWN_ADDRESS)};
            expect(byId("inbox-address").textContent === own,
              `the Inbox shows ${{byId("inbox-address").textContent}}`);
            expect(ctx.said === ADDRESS_OWN, `the step said ${{ctx.said}}`);
            expect(byId("inbox-copy-result").textContent === COPIED,
              `Copy said ${{byId("inbox-copy-result").textContent}}`);
            expect(JSON.stringify(window.__copied) === JSON.stringify([own]),
              `the clipboard got ${{JSON.stringify(window.__copied)}}`);
        """,
        # A different address written to the clipboard, past the stand-in.
        sabotage="""await Object.getOwnPropertyDescriptor(Navigator.prototype, "clipboard")
            .get.call(navigator).writeText("someone-else@in.example.invalid");""",
    )


def _ch2_clipboard() -> Check:
    """Override 3 of M6, for a reader with no address yet (ADR-0100): the demo's invented address
    is shown and called the demo's, and the page's Copy, pressed as the step asks, says it copied as
    the real page does, writes nothing to the reader's clipboard, and the step moves on."""
    return Check(
        id="ch2-clipboard-gets-nothing",
        fixture=f"en{NOT_READY}",
        path=SETTINGS_START,
        focused=True,
        preload=WRITES,
        act=_COPY,
        script=f"""
            expect(byId("inbox-address").textContent === {json.dumps(TOUR["inbox_placeholder"])},
              `the Inbox shows ${{byId("inbox-address").textContent}}`);
            expect(ctx.said === ADDRESS_DEMO, `the step said ${{ctx.said}}`);
            expect(byId("inbox-copy-result").textContent === COPIED,
              `Copy said ${{byId("inbox-copy-result").textContent}}`);
            expect(!window.__copied.length, "the clipboard was written");
            await onStep(GMAIL);
        """,
        # The reader's clipboard written, past the stand-in.
        sabotage="""await Object.getOwnPropertyDescriptor(Navigator.prototype, "clipboard")
            .get.call(navigator).writeText("x");""",
    )


def _ch2_no_storage() -> Check:
    """Override 3 of M6: the whole of chapter 2's settings part writes nothing to the browser's own
    stores or cookie: the step is in the address."""
    return Check(
        id="ch2-no-storage-no-cookie",
        fixture="en",
        path=SETTINGS_START,
        preload=WRITES,
        act="""await walkSettings();""",
        script="""
            expect(!window.__writes.length, `wrote ${window.__writes.join(", ")}`);
            expect(window.__ownStorage.length === 0 && window.__ownSession.length === 0,
              "the browser's stores hold something");
            expect(document.cookie === "", `the page's cookie is ${document.cookie}`);
        """,
        # The browser's own store and cookie written.
        sabotage="""window.__ownStorage.setItem("x", "1"); document.cookie = "x=1";""",
    )


_VERIFY = f"{SETTINGS_PAGE}?step=nl-gmail&gmail=verify&from=wait#inbox"
# The waiting mail's confirmation link, as the tour's CONFIRM names it.
CONFIRM_LINK = "#inbox-mail [data-confirm] a"
# Recorded from before the page loads: a window the page opened, and a middle-click a link with an
# address left to the browser, which opens that address in a new tab.
OPENS = """{
window.__opened = [];
window.open = (...args) => { window.__opened.push(args[0]); return null; };
addEventListener("auxclick", (e) => {
  const link = e.target.closest?.("a[href]");
  if (link && !e.defaultPrevented) window.__opened.push(link.href);
});
}"""
# A sabotage, installed before the page loads: the tour cannot take a link's address off.
KEEPS_HREF = """{
const remove = Element.prototype.removeAttribute;
Element.prototype.removeAttribute = function (name) {
  if (name === "href") return;
  return remove.call(this, name);
};
}"""
_AT_THE_MAIL = """
    await onStep(GMAIL);
    await waitFor(() => shown($(CONFIRM)), "the verification mail");
    $(CONFIRM).scrollIntoView({ block: "center" });
    await sleep(300);
"""


def _ch2_confirm_opens_nothing() -> Check:
    """ADR-0098: the waiting mail's confirmation link, pressed for real at the step that asks for
    it, moves the step on and opens nothing: no navigation, no new window, no request."""
    return Check(
        id="ch2-confirm-link-opens-nothing",
        fixture="en",
        path=_VERIFY,
        preload=VIOLATIONS + OPENS,
        act=_AT_THE_MAIL,
        gestures=(
            {"press": "#inbox-mail [data-confirm] a", "pointer": "mouse"},
            {"release": True},
            {"wait": 600},
        ),
        script=f"""
            expect(location.pathname === {json.dumps(SETTINGS_PAGE)}, location.href);
            expect(gmailState() === "filter", `the step is ${{location.search}}`);
            expect(!window.__opened.length, `opened ${{window.__opened}}`);
            expect(!window.__violations.length, `refused: ${{window.__violations.join(", ")}}`);
            const strays = performance.getEntriesByType("resource").map((e) => new URL(e.name))
              .filter((u) => u.origin !== location.origin).map((u) => u.href);
            expect(!strays.length, `requested ${{strays}}`);
        """,
        # The tour no longer takes the press.
        sabotage_preload="""addEventListener("click", (e) => {
            if (e.target.closest?.("#inbox-mail a")) e.stopImmediatePropagation();
        }, true);""",
        receipt=_requests_stay_home,
    )


def _ch2_confirm_has_no_address() -> Check:
    """ADR-0098: every link of the waiting mail is drawn with mailView's words and no address, so
    neither a menu's Open in new tab nor a drag has anywhere to go; it is still a link to press."""
    return Check(
        id="ch2-confirm-link-has-no-address",
        fixture="en",
        path=_VERIFY,
        act=_AT_THE_MAIL,
        script="""
            const links = [...byId("inbox-mail").getElementsByTagName("a")];
            const kept = links.filter((a) => a.hasAttribute("href")).map((a) => a.href);
            expect(links.length && !kept.length, `links with an address: ${kept}`);
            const mail = JSON.parse(byId("tour-mail").textContent);
            expect(confirmLink().textContent === mail.confirm.url,
              `the link says ${confirmLink().textContent}`);
            expect(confirmLink().getAttribute("role") === "link"
              && confirmLink().tabIndex === 0, "the link is not one to press");
        """,
        sabotage_preload=KEEPS_HREF,
    )


def _ch2_confirm_middle_click() -> Check:
    """ADR-0098: a middle-click on the confirmation link opens no tab, and moves nothing on."""
    return Check(
        id="ch2-confirm-link-middle-click-opens-nothing",
        fixture="en",
        path=_VERIFY,
        preload=VIOLATIONS + OPENS,
        act=_AT_THE_MAIL,
        gestures=(
            {"press": "#inbox-mail [data-confirm] a", "pointer": "mouse", "button": "middle"},
            {"release": True},
            {"wait": 600},
        ),
        script="""
            expect(!window.__opened.length, `opened ${window.__opened}`);
            expect(gmailState() === "verify", `the step is ${location.search}`);
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
        """,
        sabotage_preload=KEEPS_HREF,
        receipt=_requests_stay_home,
    )


# Every chapter 2 step with a line, walked on both pages: the line at rest on each.
_EACH_LINE = """
    ctx.problems = [];
    await walkHere(async (step) => {
      await sleep(250);
      await waitFor(() => !pointerProblems(step).length, `${step}'s pointer`, 3000).catch(() => {});
      await still();
      await sleep(GLIDE);
      if (!shown(lineSvg())) return;
      ctx.lines = (ctx.lines ?? 0) + 1;
      await look(step);
    });
"""


def _ch2_line_left_margin(kind: str) -> Check:
    """On a phone every chapter 2 line climbs the window's left margin, left of the page's
    content, and runs over no word and no control on its way: the address and Copy, each of
    Gmail's guide steps, the waiting mail's link and the new source's mark."""
    return Check(
        id="ch2-line-left-margin-390" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=(SETTINGS_START, SOURCE_START),
        width=390,
        height=844,
        act="""
            const look = (step) => {
              const content = Math.min(...[...document.querySelectorAll(
                "main h1, main h2, main h3, main p, main li, main code")]
                .filter((el) => el.getClientRects().length && !coach().contains(el))
                .map((el) => el.getBoundingClientRect().left));
              const points = route();
              const vertical = points.slice(1).filter((p, i) => p.command === "L"
                && Math.abs(p.x - points[i].x) < 0.5 && Math.abs(p.y - points[i].y) > 1);
              if (!vertical.length) ctx.problems.push(`${step}: no vertical run`);
              const off = vertical.filter((p) => p.x >= content);
              if (off.length) ctx.problems.push(`${step}: a vertical run at x `
                + `${off.map((p) => Math.round(p.x))}, not left of the content at ${content}`);
              const hits = lineHits();
              if (hits.length) ctx.problems.push(`${step}: the line runs over ${hits.slice(0, 4)}`);
            };
"""
        + _EACH_LINE
        + """
            if (!ctx.lines) ctx.problems.push("no step drew a line");
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
        # The line moved in over the page's text.
        sabotage_preload=ruled(".tour-line-svg { translate: 40px 0 !important; }"),
    )


def _ch2_line_crosses_nothing(kind: str) -> Check:
    """At 1440 every chapter 2 line runs over no word and no control on its way: from the coach's
    column to the address's Copy, each of Gmail's guide steps and the waiting mail's link, and
    into the new source's mark from below, past its ↗ and its votes."""
    return Check(
        id="ch2-line-crosses-nothing-1440" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=(SETTINGS_START, SOURCE_START),
        width=1440,
        height=900,
        act="""
            const look = (step) => {
              const hits = lineHits();
              if (hits.length) ctx.problems.push(`${step}: the line runs over ${hits.slice(0, 4)}`);
            };
"""
        + _EACH_LINE
        + """
            if (!ctx.lines) ctx.problems.push("no step drew a line");
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
        # The line drawn 40px above where it was routed: the mark's run back on its meta row.
        sabotage_preload=ruled(".tour-line-svg { translate: 0 -40px !important; }"),
    )


def _ch2_reload_mid_gmail() -> Check:
    """A reload in the middle of Gmail's side resumes where the address says: the verification step,
    its window in that state, the mail back in Waiting mail and its link lit."""
    return Check(
        id="ch2-reload-mid-gmail-resumes",
        fixture="en",
        path=f"{SETTINGS_PAGE}?step=nl-gmail&gmail=verify&from=wait#inbox",
        reload=True,
        # The mail is drawn far down the Inbox and the step then scrolls its link into view,
        # smoothly: the link is lit only once it is in view, clear of the coach, which on a loaded
        # machine takes longer than any fixed pause. Waited for, not timed out on: the script says
        # what is lit when it never is.
        act="""
            await onStep(GMAIL);
            await waitFor(() => shown($(CONFIRM)), "the verification mail", 5000);
            await waitFor(() => $$('[data-tour="glow-control"]').filter(shown)
              .some((g) => g.tourTarget === confirmLink()), "the confirmation link lit", 5000)
              .catch(() => {});
        """,
        script="""
            expect(gmailState() === "verify", location.search);
            expect($('[data-tour="window"]', coach())?.dataset.state === "verify",
              "the window is not at the verification");
            const lit = $$('[data-tour="glow-control"]').filter(shown).map((g) => g.tourTarget);
            expect(lit.length === 1 && lit[0] === confirmLink(),
              "the confirmation link is not lit");
        """,
        # The tour reads no Gmail state from the address: it starts Gmail over.
        sabotage_preload="""{
const get = URLSearchParams.prototype.get;
URLSearchParams.prototype.get = function (name) {
  return name === "gmail" ? null : get.call(this, name);
};
}""",
    )


def _ch2_head_and_action(kind: str) -> Check:
    """At 390 wide each chapter 2 card on the settings page, the simulated window in it, keeps its
    head and actions in view inside the card, and the window's button is pressable; the sheet sits
    at the window's foot, --s-2 from it, for the settings page has no layer dock to stand on."""
    return Check(
        id="ch2-coach-fits-390" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=SETTINGS_START,
        width=390,
        height=844,
        act="""
            ctx.problems = [];
            await walkSettings(async (step) => {
              await sleep(500);
              const card = coachBox();
              if (card.top < 0 || card.bottom > innerHeight + 0.5)
                ctx.problems.push(`${step}: the coach is at ${card.top}-${card.bottom}`);
              const foot = parseFloat(getComputedStyle(document.documentElement)
                .getPropertyValue("--s-2"));
              if (Math.abs(innerHeight - card.bottom - foot) > 1)
                ctx.problems.push(`${step}: the sheet ends ${innerHeight - card.bottom}px above `
                  + `the window's foot, not ${foot}`);
              const page = overflow(step);
              if (page) ctx.problems.push(page);
              for (const part of [".tour-head", ".tour-actions"]) {
                const r = $(part, coach()).getBoundingClientRect();
                if (r.top < card.top - 0.5 || r.bottom > card.bottom + 0.5)
                  ctx.problems.push(`${step}: ${part} is cut by the coach`);
              }
              const button = windowPress();
              if (button) {
                button.scrollIntoView({ block: "nearest" });
                await sleep(100);
                if (!lands(button, centre(button).x, centre(button).y))
                  ctx.problems.push(`${step}: the window's button cannot be pressed`);
              }
            });
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
        # The sheet stands where the issue's dock would be, on a page that has none.
        sabotage_preload=ruled(
            'html[data-tour-page="settings"] .tour-coach '
            "{ bottom: calc(var(--s-12) + var(--s-2)) !important; }"
        ),
    )


def _ch3_connect_walk() -> Check:
    """Chapter 3's connecting walked by what each screen asks (spec §6 tour, §4 simulated window):
    the five tools in their order, each opening on its form with the line that its buttons connect
    and add nothing; then Claude's form, its Detected options, its Connect, Cyris's own sign-in and
    consent (where Deny only says to press Allow) and the two linked, each screen's frame carrying
    the Demo screen pill, then the one way on to the chat."""
    return Check(
        id="ch3-connect-walk",
        fixture="en",
        path=TOOL_START,
        preload=VIOLATIONS,
        act="""
            await onStep(PICK);
            const tiles = () => [...coach().getElementsByTagName("button")]
              .filter((b) => b.dataset.tool);
            ctx.tools = tiles().map((b) => b.dataset.tool);
            ctx.noted = [];
            for (const id of [...ctx.tools].reverse()) {
              if (stepInAddress() !== "ai-tool") $('[data-tour="change-tool"]', coach()).click();
              await onStep(PICK);
              tiles().find((b) => b.dataset.tool === id).click();
              await waitFor(() => windowState() === "form", `${id}'s form`);
              ctx.noted.push($('[data-tour="window-note"]', coach())?.textContent === CH3_NOTE);
            }
            ctx.screens = [];
            ctx.labelled = [];
            for (let seen = 0; seen < 6 && windowState() !== "linked"; seen++) {
              const state = windowState();
              ctx.screens.push(state);
              const pill = $('[data-tour="window-pill"]', coach());
              ctx.labelled.push(pill?.textContent === SIMULATED
                && pill.parentElement.classList.contains("tour-window-bar"));
              if (state === "consent") {
                $('[data-tour="window-deny"]', coach()).click();
                await sleep(100);
                ctx.denied = [windowState(), $('[data-tour="note"]', coach()).textContent];
              }
              cutShort();
              windowPress().click();
              await waitFor(() => windowState() !== state, `the screen after ${state}`);
            }
            ctx.screens.push(windowState());
            ctx.offered = actions();
        """,
        script="""
            expect(same(ctx.tools, ["claude", "chatgpt", "gemini", "grok", "other"]),
              `the tools are ${ctx.tools}`);
            expect(ctx.noted.every(Boolean) && ctx.noted.length === 5,
              `a form opened without the line that its buttons do nothing: ${ctx.noted}`);
            expect(same(ctx.screens, ["form", "detected", "connector", "consent", "linked"]),
              `Claude's screens were ${ctx.screens}`);
            expect(ctx.labelled.every(Boolean), `a screen without its pill: ${ctx.labelled}`);
            expect(ctx.denied?.[0] === "consent" && ctx.denied[1].includes(ALLOW),
              `Deny moved on or said nothing: ${ctx.denied}`);
            expect($('[data-tour="window-pill"]', coach())?.textContent === SIMULATED,
              "the linked screen has no pill");
            expect(same(ctx.offered, [LINKED_NEXT]), `the linked card offers ${ctx.offered}`);
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
        """,
        # The window's buttons are lost before the tour hears them.
        sabotage_preload="""addEventListener("click", (e) => {
            if (e.target.closest?.('[data-tour="window-press"]')) e.stopImmediatePropagation();
        }, true);""",
        receipt=_requests_stay_home,
    )


def _ch3_one_question() -> Check:
    """The chat asks one question at a time: the window's foot offers the next question alone,
    then, once the third is answered, `Yes, add them` and `Not now` alone; each answer names the MCP
    tool it used, and lights on the page the Topics cards it cites."""
    return Check(
        id="ch3-chat-one-question-at-a-time",
        fixture="en",
        path=CHAT_START,
        act="""
            ctx.offered = [];
            ctx.calls = [];
            ctx.lit = [];
            const litNow = () => $$('[data-tour="glow-explained"]').filter(shown)
              .map((g) => g.tourTarget?.closest(".news-cluster")?.id);
            await waitFor(() => windowState() === "chat", "the chat");
            for (let asked = 0; asked < 3; asked++) {
              await waitFor(() => footButtons().length, "a question");
              await sleep(200);
              ctx.offered.push(footButtons().map((b) => b.dataset.ask ?? b.dataset.tour));
              footButtons()[0].click();
              cutShort();
              await sleep(300);
              ctx.calls.push($$("[data-call]", coach()).map((c) => c.dataset.call).at(-1));
              ctx.lit.push(litNow().sort().join(","));
            }
            await sleep(200);
            ctx.offered.push(footButtons().map((b) => b.dataset.tour));
        """,
        script="""
            const wanted = [["digest"], ["history"], ["sources"], ["agree", "decline"]];
            expect(same(ctx.offered, wanted), `offered ${JSON.stringify(ctx.offered)}`);
            expect(same(ctx.calls, ["get_digest", "search_articles", "list_sources"]),
              `the answers used ${ctx.calls}`);
            expect(same(ctx.lit, ["topic-1,topic-3", "topic-2", "topic-2"]),
              `the answers lit ${JSON.stringify(ctx.lit)}`);
        """,
        # Every question offered at once.
        sabotage_preload="""new MutationObserver(() => {
            const ask = document.querySelector('[data-tour="ask"]');
            if (ask && !ask.parentElement.querySelector("[data-cloned]")) {
              for (const n of [1, 2]) {
                const copy = ask.cloneNode(true);
                copy.dataset.cloned = n;
                ask.parentElement.append(copy);
              }
            }
          }).observe(document, { subtree: true, childList: true });""",
    )


# Sabotages of chapter 3's panel: the coach's body held at its top, so a connecting screen stays
# under the window's foot; the chat's panel the prototype's full height; the chat's body held part
# way into its title's line, as a window shorter than the body left it; the window's name spaced
# out until the pill drops under it.
BODY_HELD_AT_TOP = """{
setInterval(() => {
  for (const body of document.getElementsByClassName("tour-body")) body.scrollTop = 0;
}, 20);
}"""
PANEL_SABOTAGES = {
    (390, "en"): BODY_HELD_AT_TOP,
    (390, "zh-Hant"): ruled(
        ".tour-coach[data-tall] { height: 92dvh !important; max-height: none !important; }"
    ),
    (1440, "en"): """{
setInterval(() => {
  for (const body of document.querySelectorAll('.tour-coach[data-tall="always"] .tour-body')) {
    body.scrollTop = 20;
  }
}, 20);
}""",
    (1440, "zh-Hant"): ruled(".tour-window-bar .label { letter-spacing: 3em !important; }"),
}


def _ch3_panel_fits(kind: str, width: int, height: int) -> Check:
    """Chapter 3's panel in every state from the tools to the end card, on a phone the coach's
    sheet at most 60% of the window high: its head on one line and its actions in view inside it;
    each simulated window's name and its Demo screen pill on one line; what the window asks to
    press in view inside the body and pressable; each connecting screen's own content, its first
    line and what it is for (the form's fields, the connector, Cyris's consent title, the two
    linked), in view above that foot; no line of the coach's cut at the top of its scrolled body;
    and nothing cut or wider than the panel. Walked from the tools, and the chat reopened from its
    address after its first answer, which draws that answer at once and scrolls to its end."""
    return Check(
        id=f"ch3-panel-fits-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=(TOOL_START, f"{PAGE}?step=ai-chat&tool=claude&asked=1&from=wait"),
        width=width,
        height=height,
        act="""
            ctx.problems = [];
            ctx.looked = 0;
            // The lines `el`'s own words take.
            const lines = (el) => {
              const range = document.createRange();
              range.selectNodeContents(el);
              return new Set([...range.getClientRects()].filter((r) => r.width > 0)
                .map((r) => Math.round(r.top))).size;
            };
            // Its children side by side, each on one line of its own.
            const oneLine = (box) => {
              const kids = [...box.children].filter(shown);
              const tops = kids.map((c) => c.getBoundingClientRect());
              return tops.every((r) => r.top < tops[0].bottom) && kids.every((c) => lines(c) <= 1);
            };
            // Until the coach's body has stopped scrolling to what was just added.
            const settled = async () => {
              const body = $(".tour-body", coach());
              for (let last = -1, i = 0; i < 40 && body.scrollTop !== last; i++) {
                last = body.scrollTop;
                await sleep(100);
              }
            };
            const KEY = { form: '[data-tour="window-field"]:last-of-type',
              detected: '[data-tour="detected"]', connector: ".tour-connector",
              consent: '[data-tour="consent-title"]', linked: '[data-tour="link"]' };
            const look = async (step) => {
              await sleep(300);
              await settled();
              ctx.looked++;
              const card = coachBox();
              if (innerWidth <= 720 && card.height > 0.6 * innerHeight + 1)
                ctx.problems.push(`${step}: the sheet is ${Math.round(card.height)}px high, `
                  + `over 60% of ${innerHeight}`);
              if (card.top < 0 || card.bottom > innerHeight + 0.5 || card.left < 0
                || card.right > viewport() + 0.5)
                ctx.problems.push(`${step}: the panel is at ${JSON.stringify(card)}`);
              const page = overflow(step);
              if (page) ctx.problems.push(page);
              for (const part of [".tour-head", ".tour-actions"]) {
                const r = $(part, coach()).getBoundingClientRect();
                if (r.top < card.top - 0.5 || r.bottom > card.bottom + 0.5)
                  ctx.problems.push(`${step}: ${part} is cut by the panel`);
              }
              if (!oneLine($(".tour-head", coach())))
                ctx.problems.push(`${step}: the coach's head breaks onto a second line`);
              const frame = $('[data-tour="window"]', coach());
              if (frame && !oneLine($(".tour-window-bar", frame)))
                ctx.problems.push(`${step}: the window's pill drops under its name`);
              const body = $(".tour-body", coach()).getBoundingClientRect();
              const foot = frame && [...frame.getElementsByClassName("tour-window-foot")]
                .find(shown);
              const floor = foot ? foot.getBoundingClientRect().top : body.bottom;
              if (foot) {
                const r = foot.getBoundingClientRect();
                if (r.top < body.top - 0.5 || r.bottom > body.bottom + 0.5)
                  ctx.problems.push(`${step}: what to press is out of the panel's view`);
                for (const b of foot.getElementsByTagName("button"))
                  if (!lands(b, centre(b).x, centre(b).y))
                    ctx.problems.push(`${step}: ${b.textContent} cannot be pressed`);
              }
              // A connecting screen's own content: its first line and what it is for.
              const state = frame?.dataset.state;
              if (frame && KEY[state]) {
                const content = frame.getElementsByClassName("tour-window-body")[0];
                for (const el of [content.firstElementChild, $(KEY[state], content)]) {
                  const r = el.getBoundingClientRect();
                  if (r.top < body.top - 0.5 || r.bottom > floor + 0.5)
                    ctx.problems.push(`${step}: ${named(el)} is out of view, `
                      + `${Math.round(r.top)}-${Math.round(r.bottom)} for `
                      + `${Math.round(body.top)}-${Math.round(floor)}`);
                }
              }
              // No line of the coach's own cut by the top of its scrolled body: under the
              // window's held bar the chat's lines go out of view as a chat's do.
              for (const el of $(".tour-body", coach()).querySelectorAll(
                ".tour-title-row, .tour-body > .tour-title, .tour-body > p, .tour-steps li")) {
                const r = el.getBoundingClientRect();
                if (shown(el) && r.top < body.top - 0.5 && r.bottom > body.top + 0.5)
                  ctx.problems.push(`${step}: ${named(el)} is cut at the top of the panel`);
              }
              for (const el of coach().querySelectorAll("*")) {
                const style = getComputedStyle(el);
                if (style.textOverflow === "ellipsis" || el.scrollWidth > el.clientWidth + 1
                  && style.overflowX !== "visible")
                  ctx.problems.push(`${step}: ${named(el)} is cut`);
              }
            };
            ctx.walked = stepInAddress() === "ai-tool";
            if (ctx.walked) await walkTool("agree", look);
            else {
              await waitFor(() => footButtons().length === 1, "the chat reopened");
              await look("ai-chat:reopened");
            }
        """,
        script="""
            expect(ctx.looked === (ctx.walked ? 12 : 1), `looked at ${ctx.looked} states`);
            expect(!ctx.problems.length, ctx.problems.slice(0, 6).join("; "));
        """,
        sabotage_preload=PANEL_SABOTAGES[(width, kind)],
    )


def _ch3_glow(kind: str, width: int, height: int) -> Check:
    """Override 1 of the tour's M7: every chapter 3 step that points lights exactly each element it
    names, never a container round one: each tool's button, each connecting screen's button, the
    question or the proposal's two answers the window's foot offers, each on itself and apart, and
    the title of each Topics card an answer cites; the linked card and the end light nothing."""
    return Check(
        id=f"ch3-glow-is-the-named-target-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=TOOL_START,
        width=width,
        height=height,
        sabotage_preload=GLOW_ON_CARD,
        act="""
            ctx.problems = [];
            await walkTool("agree", async (step) => {
              await sleep(250);
              await waitFor(() => !pointerProblems(step).length, `${step}'s pointer`, 3000)
                .catch(() => {});
              ctx.problems.push(...pointerProblems(step));
            });
        """,
        script="""expect(!ctx.problems.length, ctx.problems.join("; "));""",
    )


# Every chapter 3 step, the line at rest on each that draws one.
_EACH_CH3_LINE = _EACH_LINE.replace("walkHere(", 'walkTool("agree", ')


def _ch3_line_left_margin(kind: str) -> Check:
    """On a phone each chapter 3 line, to a Topics card an answer cites, climbs the window's left
    margin, left of the page's content, and runs over no word and no control on its way."""
    check = _ch2_line_left_margin(kind)
    return replace(
        check,
        id="ch3-line-left-margin-390" + ("" if kind == "en" else f"-{kind}"),
        path=TOOL_START,
        act=check.act.replace(_EACH_LINE, _EACH_CH3_LINE),
    )


def _ch3_line_crosses_nothing(kind: str) -> Check:
    """At 1440 each chapter 3 line, from the coach's column to a Topics card an answer cites, runs
    over no word and no control: it comes in over the card from above, through the cards' top
    space, never across the card beside it."""
    check = _ch2_line_crosses_nothing(kind)
    return replace(
        check,
        id="ch3-line-crosses-nothing-1440" + ("" if kind == "en" else f"-{kind}"),
        path=TOOL_START,
        act=check.act.replace(_EACH_LINE, _EACH_CH3_LINE),
        # The line drawn 40px lower: across the card beside the cited one.
        sabotage_preload=ruled(".tour-line-svg { translate: 0 40px !important; }"),
    )


def _ch3_no_request(decision: str) -> Check:
    """Override 3 of M7: chapter 3 is a simulation. Walked from the tools through connecting, the
    three questions and `decision` on the proposal to the end card, it sends no request but the
    page's own files, the policy refuses nothing, and nothing is written to the browser's stores,
    its cookie or its clipboard; the window says what the decision did, in the demo alone."""
    said = "ADDED" if decision == "agree" else "DECLINED"
    return Check(
        id=f"ch3-no-request-leaves-{decision.replace('decline', 'not-now')}",
        fixture="en",
        path=TOOL_START,
        preload=VIOLATIONS + WRITES,
        act=f"""
            await walkTool({json.dumps(decision)}, async (step) => {{
              if (step === "ai-chat:decided") ctx.said = $('[data-tour="window"]', coach())
                ?.textContent.includes({said});
            }});
            await sleep(300);
        """,
        script="""
            expect(ctx.said, "the window does not say what the decision did");
            expect(!window.__violations.length, `refused: ${window.__violations.join(", ")}`);
            const strays = performance.getEntriesByType("resource").map((e) => new URL(e.name))
              .filter((u) => u.origin !== location.origin
                || !(u.pathname.startsWith("/static/") || u.pathname === "/favicon.svg"))
              .map((u) => u.href);
            expect(!strays.length, `requested ${strays}`);
            expect(!window.__writes.length, `wrote ${window.__writes.join(", ")}`);
            expect(!window.__copied.length, "the clipboard was written");
            expect(window.__ownStorage.length === 0 && window.__ownSession.length === 0,
              "the browser's stores hold something");
            expect(document.cookie === "", `the page's cookie is ${document.cookie}`);
            const jar = window.cookieStore ? await cookieStore.getAll() : [];
            expect(!jar.length, `the cookie store holds ${jar.map((c) => c.name)}`);
        """,
        # The decision kept in a cookie, by the cookie store; or sent, as a request the stand-in
        # does not answer.
        sabotage=(
            """await cookieStore.set("tour", "agreed");"""
            if decision == "agree"
            else """navigator.sendBeacon("/api/sources", "{}"); await sleep(200);"""
        ),
        receipt=_requests_stay_home,
    )


def _end_primary(origin: str) -> Check:
    """Override 2 of M7: the end card's one primary goes back where the tour was opened, the
    waiting page (which offers the first issue once it is made, ADR-0096) or the settings page,
    and its secondary is `Connect my AI tool`."""
    back, where, mark = (
        ("END_BACK", WAITING_PAGE, WAITING_MARK + WAITING_STEP)
        if origin == "wait"
        else ("END_BACK_SETTINGS", OWN_SETTINGS, "")
    )
    return Check(
        id=f"end-primary-back-to-{origin}",
        fixture="en",
        path=f"{PAGE}?step=end&from={origin}",
        act=f"""
            await onStep(END);
            ctx.offered = [...$(".tour-actions", coach()).children]
              .map((b) => [b.classList.contains("primary") ? "primary" : "secondary",
                b.textContent]);
            expect(same(ctx.offered, [["primary", {back}], ["secondary", END_CONNECT]]),
              `the end offers ${{JSON.stringify(ctx.offered)}}`);
        """,
        gestures=(
            {"press": '[data-tour="back"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(where)}, "the page it came from");
            expect(location.search + location.hash === {json.dumps(mark)}, location.href);
        """,
        # The end's primary does nothing.
        sabotage="""document.addEventListener("click", (e) => {
            if (e.target.closest('[data-tour="back"]')) e.stopPropagation(); }, true);""",
        receipt=lambda fixture: (
            None if f"GET {where}" in fixture.requests else f"never reached {where}"
        ),
    )


# What each settings replay opens the tour from (static/tour.js `BACK`), and where the tour goes
# back to, as the settings page's entries (settings.html.j2) leave it: the whole tour to the
# page's top, a chapter to the category that replayed it.
REPLAY_STARTS = {
    "settings": (f"{PAGE}?step=welcome&from=settings", OWN_SETTINGS, ""),
    "settings-inbox": (
        f"{SETTINGS_PAGE}?step=nl-address&from=settings-inbox#inbox",
        OWN_SETTINGS,
        "#inbox",
    ),
    "settings-ai-tools": (f"{PAGE}?step=ai-tool&from=settings-ai-tools", OWN_SETTINGS, AI_TOOLS),
}


# What each replay's checks are named for: the whole tour, or the category that replayed a chapter.
REPLAY_NAMES = {"settings": "tour", "settings-inbox": "inbox", "settings-ai-tools": "ai-tools"}


def _leave_returns(how: str, origin: str) -> Check:
    """`Leave tour` and Esc go back to where the tour was opened: the settings category that
    replayed it (the Inbox's chapter 2, the AI tools' chapter 3), or the settings page's top when
    the whole tour was replayed; the reader's own page, which the demo never was."""
    leaving = (
        ({"press": '[data-tour="leave"]', "pointer": "mouse"}, {"release": True})
        if how == "leave"
        else ({"key": "Escape"},)
    )
    start, back, hash_ = REPLAY_STARTS[origin]
    return Check(
        id=f"{how}-returns-to-settings-category-{REPLAY_NAMES[origin]}",
        fixture="en",
        path=start,
        # The card has risen in, so the press lands where Leave tour is.
        act="""
            await waitFor(() => $('[data-tour="leave"]', coach()), "Leave tour");
            await sleep(900);
        """,
        gestures=(*leaving, {"wait": 800}),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(back)}, "the settings page");
            const reached = location.pathname + location.search + location.hash;
            expect(reached === {json.dumps(back + hash_)}, location.href);
        """,
        # Leaving goes to the waiting page, as a tour opened from it does.
        sabotage="""
            const leave = $('[data-tour="leave"]', coach());
            leave.replaceWith(leave.cloneNode(true));
            const quiet = "/onboarding?from=tour#first-issue";
            $('[data-tour="leave"]', coach())
              .addEventListener("click", () => location.assign(quiet));
            addEventListener("keydown", (e) => {
              if (e.key !== "Escape") return;
              e.stopImmediatePropagation();
              location.assign(quiet);
            }, true);
        """,
        receipt=lambda fixture: (
            None
            if "GET /onboarding" not in " ".join(fixture.requests)
            else "went to the waiting page"
        ),
    )


def _replay_ends(origin: str) -> Check:
    """A chapter replayed from settings stops at its end: chapter 2's done card and chapter 3's end
    card each offer the way back to their category and nothing that goes on."""
    chapter2 = origin == "settings-inbox"
    path = (
        f"{PAGE}?step=nl-done&decision=keep&from={origin}"
        if chapter2
        else f"{PAGE}?step=end&from={origin}"
    )
    return Check(
        id="ch2-replay-ends-on-its-done-card" if chapter2 else "ch3-replay-ends-on-the-end-card",
        fixture="en",
        path=path,
        act=f"""
            await onStep({"CH2_DONE" if chapter2 else "END"});
            ctx.offered = actions();
            expect(same(ctx.offered, [END_BACK_SETTINGS]),
              `offered ${{JSON.stringify(ctx.offered)}}`);
        """,
        gestures=(
            {"press": '[data-tour="back"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(OWN_SETTINGS)},
              "the settings page");
            expect(location.hash === {json.dumps(REPLAY_STARTS[origin][2])}, location.href);
        """,
        # The tour is opened as the whole tour, not as a replay, before tour.js reads its address:
        # chapter 2's done card then goes on to chapter 3, and the end card links the AI tools too.
        sabotage_preload=f"""
            history.replaceState(null, "",
              location.pathname + location.search.replace("from={origin}", "from=settings")
                + location.hash);
        """,
        receipt=lambda fixture: (
            None if f"GET {OWN_SETTINGS}" in fixture.requests else "never reached the settings page"
        ),
    )


def _demo_settings_has_no_replay() -> Check:
    """The demo settings page, built from the hosted page, has none of its replay entries
    (settings.html.j2's `data-replay`): a replay from inside the demo makes no sense."""
    return Check(
        id="demo-settings-has-no-replay-entries",
        fixture="en",
        path=SETTINGS_START,
        act="""await onStep(ADDRESS);""",
        script="""
            const found = $$("[data-replay]").map((el) => el.dataset.replay);
            expect(!found.length, `the demo page offers ${found}`);
            expect(!$('a[href*="from=settings"]'), "the demo page links a replay");
        """,
        # An entry of the hosted page left in.
        sabotage="""
            const link = document.createElement("a");
            link.dataset.replay = "inbox";
            link.href = "/tour/settings?step=nl-address&from=settings-inbox#inbox";
            $(".tab-head").append(link);
        """,
    )


def _end_connect() -> Check:
    """Override 2 of M7: the end card's `Connect my AI tool` opens the reader's own settings at its
    AI tools category, where a tool really connects."""
    return Check(
        id="end-connect-goes-to-ai-tools",
        fixture="en",
        path=f"{PAGE}?step=end&from=wait",
        act="""await onStep(END);""",
        gestures=(
            {"press": '[data-tour="connect"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(OWN_SETTINGS)},
              "the settings page");
            expect(location.hash === {json.dumps(AI_TOOLS)}, location.href);
        """,
        # The link goes nowhere.
        sabotage="""document.addEventListener("click", (e) => {
            if (e.target.closest('[data-tour="connect"]')) e.preventDefault(); }, true);""",
        receipt=lambda fixture: (
            None if f"GET {OWN_SETTINGS}" in fixture.requests else "never reached the settings page"
        ),
    )


# Recorded from before the page loads: every error the page's own scripts raise or log, and every
# file of the page that failed to load.
ERRORS = """{
window.__errors = [];
const real = console.error.bind(console);
console.error = (...args) => {
  window.__errors.push(`console.error: ${args.map(String).join(" ")}`);
  real(...args);
};
addEventListener("error", (e) => window.__errors.push(e.target instanceof Element
  ? `failed to load ${e.target.src || e.target.href}`
  : `${e.message} at ${e.filename}:${e.lineno}`), true);
addEventListener("unhandledrejection",
  (e) => window.__errors.push(`unhandled: ${e.reason?.message ?? e.reason}`));
}"""


# The steps of static/tour.js `STEPS`, read from the page's own script, so a step added there and
# not here is named by the probe rather than left unopened.
TOUR_STEPS = re.findall(
    r'^    "?([\w-]+)"?: \{$',
    re.search(r"const STEPS = \{\n(.*?)\n  \};", FILES["/static/tour.js"]["body"], re.DOTALL)[1],
    re.MULTILINE,
)


def _step_addresses(tag: str) -> dict[str, dict[str, tuple[str, str]]]:
    """Each chapter's steps by their direct address, on the page each is on, with the params a step
    needs; each address to what it settles on: the step in the address and the title shown, the
    coach's or, for `next`, the explainer's heading. Three settle elsewhere by design
    (static/tour.js): `dialog` with no dialog open moves to `vote`, `nl-dialog` with none back to
    `nl-source`, and `next` opens the explainer."""
    t = translator(tag)
    words = _words(tag)
    claude, chatgpt = t("onboarding.agent_tool_claude"), t("onboarding.agent_tool_chatgpt")
    on = lambda step, extra="": f"{PAGE}?step={step}{extra}&from=wait"  # noqa: E731
    inbox = lambda step, extra="": f"{SETTINGS_PAGE}?step={step}{extra}&from=wait#inbox"  # noqa: E731
    coach = lambda step, title: (step, "coach", title)  # noqa: E731
    chapters = {
        "ch1": {
            on("welcome"): coach("welcome", words["WELCOME"]),
            on("stories"): coach("stories", words["STORIES"]),
            on("topics"): coach("topics", words["TOPICS"]),
            on("glance"): coach("glance", words["GLANCE"]),
            on("open"): coach("open", words["OPEN"]),
            on("dialog"): coach("vote", words["VOTE"]),
            on("vote"): coach("vote", words["VOTE"]),
            on("next", "&vote=up"): ("next", "explainer", words["NEXT"]),
            on("next", "&vote=down"): ("next", "explainer", words["NEXT"]),
            on("done"): coach("done", words["DONE"]),
        },
        "ch2": {
            inbox("nl-address"): coach("nl-address", words["ADDRESS"]),
            **{
                inbox("nl-gmail", f"&gmail={state}"): coach("nl-gmail", words["GMAIL"])
                for state in ("forward", "verify", "filter", "forward-it")
            },
            inbox("nl-back"): coach("nl-back", words["TO_ISSUE"]),
            on("nl-source"): coach("nl-source", words["SOURCE"]),
            on("nl-dialog"): coach("nl-source", words["SOURCE"]),
            on("nl-done", "&decision=keep"): coach("nl-done", words["CH2_DONE"]),
            on("nl-done", "&decision=stop"): coach("nl-done", words["CH2_DONE"]),
        },
        "ch3": {
            on("ai-tool"): coach("ai-tool", words["PICK"]),
            **{
                on("ai-connect", f"&tool=claude&screen={screen}"): coach(
                    "ai-connect", t("tour.ch3_connect_title", tool=claude)
                )
                for screen in ("form", "detected", "connector", "consent", "linked")
            },
            on("ai-connect", "&tool=chatgpt&screen=consent"): coach(
                "ai-connect", t("tour.ch3_connect_title", tool=chatgpt)
            ),
            **{
                on("ai-chat", f"&tool=claude&asked={asked}"): coach(
                    "ai-chat", t("tour.ch3_chat_title", tool=claude)
                )
                for asked in (0, 3)
            },
            on("end"): coach("end", words["END"]),
        },
    }
    opened = {
        re.search(r"step=([\w-]+)", address)[1]
        for addresses in chapters.values()
        for address in addresses
    }
    if missing := sorted(set(TOUR_STEPS) - opened):
        raise ValueError(f"static/tour.js has steps the probe opens no address of: {missing}")
    return chapters


# Each address the check opens to what it settles on, read by the page from its own first address.
_SETTLED = """
    const first = new URL(performance.getEntriesByType("navigation")[0].name);
    const [step, where, title] = BY_ADDRESS[first.pathname + first.search + first.hash];
    const heading = () => where === "explainer" ? $("#tour-next-title")?.textContent
      : coachTitle();
    ctx.first = first.pathname + first.search;
    ctx.wanted = [step, title];
    ctx.shown = await waitFor(() => heading() === title && stepInAddress() === step
      && heading(), `${title}`).catch(() => heading());
    await sleep(300);
"""


def _by_step(kind: str, chapter: str) -> Check:
    """Every step of `chapter` opens by its direct address, on its page with the params it needs,
    shows its title and settles where the code says, and no script of the page logs or raises an
    error on the way."""
    addresses = _step_addresses(kind)[chapter]
    return Check(
        id=f"every-step-by-address-{chapter}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=tuple(addresses),
        preload=ERRORS,
        act=f"const BY_ADDRESS = {json.dumps(addresses)};" + _SETTLED,
        script="""
            expect(!window.__errors.length, `${ctx.first}: ${window.__errors.join("; ")}`);
            const [step, title] = ctx.wanted;
            expect(ctx.shown === title, `${ctx.first} shows ${ctx.shown}, not ${title}`);
            expect(stepInAddress() === step,
              `${ctx.first} settled on ${stepInAddress()}, not ${step}`);
        """,
        # The step's title, shown, refuses the focus the tour gives it and raises.
        sabotage_preload="""{
const focus = HTMLElement.prototype.focus;
HTMLElement.prototype.focus = function (...args) {
  focus.apply(this, args);
  if (this.classList.contains("tour-title")) throw new Error("the title took no focus");
};
}""",
        receipt=_requests_stay_home,
    )


def _nothing_cut(kind: str, chapter: str) -> Check:
    """At 390 by 844, on every step of `chapter` opened by its address: no text cut short by an
    ellipsis, nothing wider than the window, nothing clipped by a box that hides what overflows it;
    what does not fit the coach or the explainer scrolls inside it, with its action in view, and the
    coach's head too."""
    addresses = _step_addresses(kind)[chapter]
    return Check(
        id=f"tour-nothing-cut-390-{chapter}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=tuple(addresses),
        width=390,
        height=844,
        act=f"const BY_ADDRESS = {json.dumps(addresses)};"
        + _SETTLED
        + """
            await still();
            await sleep(400);
        """,
        script="""
            const problems = [];
            const where = ctx.first;
            const page = overflow(where);
            if (page) problems.push(page);
            const drawn = $$("body *").filter((el) => shown(el)
              && getComputedStyle(el).visibility === "visible");
            // Cut short: an ellipsis that is drawn.
            for (const el of drawn) {
              const style = getComputedStyle(el);
              if (style.textOverflow === "ellipsis" && el.scrollWidth > el.clientWidth + 1)
                problems.push(`${named(el)} is cut short by an ellipsis`);
            }
            // Wider than the window, but inside what scrolls sideways.
            const scrolls = (el) => ["auto", "scroll"].includes(getComputedStyle(el).overflowX);
            for (const el of drawn) {
              const r = el.getBoundingClientRect();
              if (r.width < 1 || r.height < 1) continue;
              let up = el.parentElement;
              while (up && up !== document.body && !scrolls(up)) up = up.parentElement;
              if ((!up || up === document.body) && (r.right > viewport() + 1 || r.left < -1))
                problems.push(`${named(el)} runs past the window, ${Math.round(r.left)}-`
                  + `${Math.round(r.right)}`);
            }
            // Clipped: text past the box of an ancestor that hides its overflow, short of one that
            // scrolls it.
            const owns = (el) => [...el.childNodes]
              .some((n) => n.nodeType === 3 && n.textContent.trim());
            for (const el of drawn.filter(owns)) {
              const r = el.getBoundingClientRect();
              if (r.width < 2 || r.height < 2) continue;
              for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
                const style = getComputedStyle(up);
                if (["auto", "scroll"].includes(style.overflowY)
                  || ["auto", "scroll"].includes(style.overflowX)) break;
                if (!["hidden", "clip"].includes(style.overflowX)
                  && !["hidden", "clip"].includes(style.overflowY)) continue;
                const b = up.getBoundingClientRect();
                const x = b.left + up.clientLeft, y = b.top + up.clientTop;
                if (r.left < x - 1 || r.right > x + up.clientWidth + 1 || r.top < y - 1
                  || r.bottom > y + up.clientHeight + 1) {
                  problems.push(`${named(el)} is clipped by ${named(up)}`);
                  break;
                }
              }
            }
            // A panel's head and action in view inside it; what does not fit scrolls between them.
            // The explainer's head is in its body, which scrolls to the case pressed.
            const panels = [
              [coach(), ".tour-head", ".tour-actions", ".tour-body"],
              [explainer(), null, ".tour-next-actions", ".tour-next-body"],
            ].filter(([panel]) => panel && shown(panel) && !panel.closest("[inert]"));
            for (const [panel, head, action, body] of panels) {
              const box = panel.getBoundingClientRect();
              if (box.top < -0.5 || box.bottom > innerHeight + 0.5)
                problems.push(`${named(panel)} runs past the window, ${Math.round(box.top)}-`
                  + `${Math.round(box.bottom)}`);
              for (const part of [head, action].filter(Boolean)) {
                const el = $(part, panel);
                if (!el || !shown(el)) continue;
                const r = el.getBoundingClientRect();
                if (r.top < Math.max(box.top, 0) - 0.5
                  || r.bottom > Math.min(box.bottom, innerHeight) + 0.5)
                  problems.push(`${named(panel)}'s ${part} is out of view`);
              }
              const scroller = $(body, panel);
              if (scroller && scroller.scrollHeight > scroller.clientHeight + 1
                && !["auto", "scroll"].includes(getComputedStyle(scroller).overflowY))
                problems.push(`${named(scroller)} holds more than it shows and does not scroll`);
            }
            expect(!problems.length, `${where}: ${problems.slice(0, 6).join("; ")}`);
        """,
        # The step's sentence on one line, cut short where it meets the coach's edge.
        sabotage=restyled(
            ".tour-text",
            {"white-space": "nowrap", "overflow": "hidden", "text-overflow": "ellipsis"},
        ),
    )


# Recorded from before each page of the walk loads, and kept across them in the window's name: after
# each key, what has focus and what is wrong with it. A control a key reached draws the page's ring;
# a step's title, which the tour focuses for a screen reader, draws none (spec §4 coach). Where
# focus rests, once the page has stopped scrolling to it, it is in the window. Only a Tab may take
# it off the page, past its last control, to the browser's own.
FOCUS_LOG = """{
const KEY = "probe-focus:";
const log = window.name.startsWith(KEY) ? JSON.parse(window.name.slice(KEY.length)) : [];
window.__focusLog = log;
const ringed = (el) => {
  const style = getComputedStyle(el);
  return (style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0)
    || style.boxShadow !== "none";
};
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const settled = async () => {
  for (let last = "", i = 0; i < 25; i++) {
    const now = `${scrollX},${scrollY}`;
    if (now === last) return;
    last = now;
    await wait(80);
  }
};
const look = async (key) => {
  const el = document.activeElement;
  const what = !el ? "nothing" : `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}`
    + [...el.classList].map((c) => "." + c).join("");
  const step = new URLSearchParams(location.search).get("step");
  let problem = "";
  // A Tab past the page's last control leaves the page for the browser's own, as it should.
  if (!el || el === document.body || el === document.documentElement) {
    problem = key === "Tab" ? "" : "focus is lost to the page's body";
  } else if (!el.getClientRects().length || getComputedStyle(el).visibility !== "visible") {
    problem = "focus is on something not drawn";
  } else if (el.matches(":focus-visible") && el.tabIndex >= 0 && !ringed(el)) {
    problem = "focus draws no ring";
  } else {
    await settled();
    const r = el.getBoundingClientRect();
    if (document.activeElement === el
      && (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth)) {
      problem = "focus rests out of the window";
    }
  }
  log.push({ step, key, what, problem });
  window.name = KEY + JSON.stringify(log);
};
addEventListener("keyup", (e) => setTimeout(() => look(e.key), 60), true);
}"""
# The walk starts its record afresh.
_FOCUS_LOG_FRESH = """
    window.__focusLog.length = 0;
    window.name = "";
"""
_FOCUS_HELD = """
    const lost = window.__focusLog.filter((entry) => entry.problem);
    expect(!lost.length, lost.slice(0, 4).map((e) => `${e.step}, after ${e.key}: ${e.problem} `
      + `(${e.what})`).join("; "));
"""


def _tab(selector: str) -> dict:
    return {"key": "Tab", "until": selector}


def _back_tab(selector: str) -> dict:
    return {"key": "Shift+Tab", "until": selector}


def _enter(ms: int = 900) -> tuple[dict, dict]:
    return ({"key": "Enter"}, {"wait": ms})


# A scroll-driven step moved on by its keys (the layers script, spec §4 Layers): at the layer's
# edge, a first fresh press arms it and a second switches.
# The page scrolls smoothly, so the first press is given time to reach the edge.
_TWICE = lambda key: ({"key": key}, {"wait": 1500}, {"key": key}, {"wait": 1200})  # noqa: E731
# Ring removed from what a key reaches.
NO_RING = ruled(":focus-visible { outline: none !important; box-shadow: none !important; }")


def _keyboard_walk(part: str) -> Check:
    """The whole tour walked by keys alone, in three parts that each end where the next opens (spec
    §6 tour): Tab, Shift-Tab and Enter for what a step asks to press, on the page or in the coach,
    and the layers' own End and Home at a layer's edge for the scroll-driven steps. After every key,
    focus is on something drawn in the window, never the page's body, and a control a key reached
    draws its ring."""
    window_press = '[data-tour="window-press"]'
    walks = {
        "ch1": (
            WAIT_LINK,
            (
                *(_tab('[data-tour="start"]'), *_enter()),
                *_TWICE("End"),
                *_TWICE("End"),
                *_TWICE("Home"),
                *(_back_tab("#topic-1 .topic-open"), *_enter()),
                *(_tab('#topic-1-dialog [data-tour="dialog-back"]'), *_enter()),
                *(_back_tab('#topic-3 [data-vote="up"]'), *_enter()),
                *(_tab('[data-tour="next-back"]'), *_enter()),
                *(_tab('[data-tour="next"]'), *_enter(1500)),
            ),
            f"""
            await waitFor(() => location.pathname === {json.dumps(SETTINGS_PAGE)},
              "the demo settings page");
            await onStep(ADDRESS);
            """,
        ),
        "ch2": (
            SETTINGS_START,
            (
                *(_back_tab("#inbox-copy"), *_enter()),
                *(_tab(window_press), *_enter(2500)),
                *(_back_tab(CONFIRM_LINK), *_enter()),
                *(_tab(window_press), *_enter()),
                *(_tab(window_press), *_enter()),
                *(_tab('[data-tour="next"]'), *_enter(1500)),
            ),
            f"""
            await waitFor(() => location.pathname === {json.dumps(PAGE)}, "the issue");
            await onStep(SOURCE);
            """,
        ),
        "ch3": (
            SOURCE_START,
            (
                *(_back_tab("button.source-mark"), *_enter()),
                *(_tab('#source-dialog [data-decision="keep"]'), *_enter()),
                *(_tab('[data-tour="next"]'), *_enter()),
                *(_tab('[data-tour="tool"][data-tool="claude"]'), *_enter()),
                *((_tab(window_press), *_enter()) * 4),
                *(_tab('[data-tour="next"]'), *_enter()),
                *((_tab('[data-tour="ask"]'), *_enter(600)) * 3),
                # The last answer's lines come in one by one before the proposal.
                {"wait": 7000},
                *(_tab('[data-tour="agree"]'), *_enter(2000)),
                *(_tab('[data-tour="next"]'), *_enter()),
            ),
            "await onStep(END);",
        ),
    }
    start, gestures, arrived = walks[part]
    return Check(
        id=f"keyboard-walk-{part}",
        fixture="en",
        path=start,
        focused=True,
        preload=FOCUS_LOG,
        act="""
            await waitFor(() => coachTitle(), "the first step");
            await sleep(900);
        """
        + _FOCUS_LOG_FRESH,
        gestures=gestures,
        script=_FOCUS_HELD + arrived,
        # Chapter 1: the step's title takes no focus, so the pressed button's goes with it. Then:
        # the page's ring gone from what a key reached.
        sabotage_preload=(
            """{
const focus = HTMLElement.prototype.focus;
HTMLElement.prototype.focus = function (...args) {
  if (!this.classList.contains("tour-title")) return focus.apply(this, args);
};
}"""
            if part == "ch1"
            else NO_RING
        ),
    )


# The tour's own surfaces: the coach, the pointer's glows and line, the scroll cue, the explainer,
# the bar in a dialog and a demo link's line.
_SURFACES = ".tour-coach, .tour-pointer, .tour-cue, .tour-scrim, .tour-dialog-bar, .tour-toast"


def _reduced_motion(width: int, height: int) -> Check:
    """Under reduced motion the coach, the glows, the guide line and the scroll cue hold still on
    every step of every chapter: no animation runs on them and none of them has a transition or a
    CSS animation of any length. Walked from the welcome card to the end card."""
    return Check(
        id=f"tour-reduced-motion-{width}",
        fixture="en",
        path=(WAIT_LINK, SETTINGS_START, SOURCE_START, TOOL_START),
        width=width,
        height=height,
        media=(("prefers-reduced-motion", "reduce"),),
        act=f"""
            const SURFACES = {json.dumps(_SURFACES)};
            ctx.problems = [];
            ctx.looked = 0;
            await walkHere(async (step) => {{
              await sleep(120);
              ctx.looked++;
              const moving = document.getAnimations().filter((a) => a.playState === "running"
                && a.effect?.target?.closest?.(SURFACES));
              for (const a of moving)
                ctx.problems.push(`${{step}}: ${{named(a.effect.target)}} animates`);
              for (const el of $$(SURFACES).flatMap((s) => [s, ...s.querySelectorAll("*")])) {{
                const style = getComputedStyle(el);
                const long = (list) => list.split(",").some((d) => parseFloat(d) > 0.01);
                if (style.transitionProperty !== "none" && long(style.transitionDuration))
                  ctx.problems.push(`${{step}}: ${{named(el)}} has a transition`);
                if (style.animationName !== "none" && long(style.animationDuration))
                  ctx.problems.push(`${{step}}: ${{named(el)}} has a CSS animation`);
              }}
            }});
        """,
        script="""
            expect(ctx.looked > 1, `looked at ${ctx.looked} steps`);
            expect(!ctx.problems.length, [...new Set(ctx.problems)].slice(0, 6).join("; "));
        """,
        # The glows ease in by a transition the page's own reduced-motion rule does not reach.
        sabotage_preload=ruled(".tour-glow, .tour-cue { transition: opacity 400ms !important; }"),
    )


# The most the first screen of a demo page may transfer, gzipped: the page, tour.css, the entry
# module and every module and catalog it loads up front, fonts excluded (a browser keeps them).
# grade A: a waiting reader's first look at the tour, on a phone's connection, within about a
# second; the pages weigh 80-100 kB today, which leaves room for words and a fix, not a second app.
FIRST_SCREEN_GZIP_BUDGET = 120_000


def _first_screen(fixture: TourFixture) -> tuple[int, list[str]]:
    """What the fixture served for the first screen, gzipped (level 9, as `--weight`), and each
    file's share; the fonts are not counted."""
    sizes = [
        (path, len(gzip.compress(body, 9)))
        for path, kind, body in fixture.served
        if not kind.startswith("font/")
    ]
    return sum(size for _, size in sizes), [f"{path} {size}" for path, size in sizes]


def _over_budget(fixture: TourFixture) -> str | None:
    total, parts = _first_screen(fixture)
    if total > FIRST_SCREEN_GZIP_BUDGET:
        return (
            f"the first screen is {total} bytes gzipped, over {FIRST_SCREEN_GZIP_BUDGET}: {parts}"
        )
    return None


def _transfer_budget(kind: str, page: str) -> Check:
    """The first screen of a demo page, as the browser asked for it and the Worker's stand-in served
    it: within FIRST_SCREEN_GZIP_BUDGET gzipped."""
    settings = page == SETTINGS_PAGE
    return Check(
        id=f"transfer-budget-{'tour-settings' if settings else 'tour'}"
        + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=SETTINGS_START if settings else WAIT_LINK,
        act=f"""
            await onStep({"ADDRESS" if settings else "WELCOME"});
            await sleep(600);
        """,
        script="expect(coachTitle(), 'no step shows');",
        # The page asks for five more copies of the largest script up front.
        sabotage="""
            for (let n = 0; n < 5; n++) document.head.append(Object.assign(
              document.createElement("link"),
              { rel: "preload", as: "script", href: `/static/onboarding.js?copy=${n}` }));
            await sleep(800);
        """,
        receipt=_over_budget,
    )


def _ch1_line_crosses_nothing(kind: str) -> Check:
    """At 1440 every chapter 1 line, from the coach's column to a layer's example, the card to open
    and the ↑ to vote with, runs over no word and no control on its way."""
    check = _ch2_line_crosses_nothing(kind)
    return replace(
        check,
        id="ch1-line-crosses-nothing-1440" + ("" if kind == "en" else f"-{kind}"),
        path=WAIT_LINK,
    )


def _ch1_line_left_margin(kind: str) -> Check:
    """On a phone every chapter 1 line climbs the window's left margin, left of the page's content,
    and runs over no word and no control on its way."""
    check = _ch2_line_left_margin(kind)
    return replace(
        check,
        id="ch1-line-left-margin-390" + ("" if kind == "en" else f"-{kind}"),
        path=WAIT_LINK,
    )


def _chapter_label_one_line(kind: str, width: int) -> Check:
    """On a phone each chapter's label in the coach's head is on one line of its own, beside `N / M`
    and `Leave tour`: a step of each chapter, and each chapter's done card."""
    return Check(
        id=f"tour-chapter-label-one-line-{width}" + ("" if kind == "en" else f"-{kind}"),
        fixture=kind,
        path=(
            f"{PAGE}?step=stories&from=wait",
            f"{PAGE}?step=done&from=wait",
            SETTINGS_START,
            SOURCE_START,
            f"{PAGE}?step=nl-done&decision=keep&from=wait",
            TOOL_START,
        ),
        width=width,
        height=844,
        act="""
            await waitFor(() => coachTitle(), "a step");
            await sleep(300);
        """,
        script="""
            const head = $(".tour-head", coach());
            const label = head.firstElementChild;
            const range = document.createRange();
            range.selectNodeContents(label);
            const lines = new Set([...range.getClientRects()].filter((r) => r.width > 0)
              .map((r) => Math.round(r.top))).size;
            expect(lines === 1, `"${label.textContent}" is on ${lines} lines`);
            expect(label.scrollWidth <= label.clientWidth + 1, `"${label.textContent}" is cut`);
            const kids = [...head.children].map((c) => c.getBoundingClientRect());
            expect(kids.every((r) => r.top < kids[0].bottom),
              "the coach's head breaks onto a second line");
        """,
        # The label held to the width of its first word.
        sabotage=restyled(".tour-head .label:first-child", {"max-width": "5em"}),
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
              ["open", []], ["vote", []], ["done", [DONE_NEXT]]];
            expect(same(ctx.offered, wanted), `offered ${JSON.stringify(ctx.offered)}`);
        """,
        # Chapter 1's end card's one button, to chapter 2 on the demo settings page.
        gestures=(
            {"press": '[data-tour="next"]', "pointer": "mouse"},
            {"release": True},
            {"wait": 800},
        ),
        script=f"""
            await waitFor(() => location.pathname === {json.dumps(SETTINGS_PAGE)},
              "the demo settings page");
            await onStep(ADDRESS);
            expect(stepInAddress() === "nl-address", location.href);
            expect(new URLSearchParams(location.search).get("from") === "wait", location.href);
            expect(location.hash === "#inbox", location.hash);
            expect(!inboxTab().hidden, "the Inbox is not shown");
        """,
        # The end card's one button does nothing.
        sabotage="""document.addEventListener("click", (e) => {
            if (e.target.closest('[data-tour="next"]')) e.stopPropagation(); }, true);""",
        receipt=lambda fixture: (
            None
            if f"GET {SETTINGS_PAGE}" in fixture.requests
            else "never reached the demo settings page"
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
    *(
        _ch2_glow(kind, width, height)
        for kind in KINDS
        for width, height in ((1440, 900), (390, 844))
    ),
    *(_ch2_walk(decision) for decision in ("keep", "stop")),
    _ch2_no_write_leaves(),
    _ch2_no_token(),
    _ch2_clipboard_own(),
    _ch2_clipboard(),
    _ch2_no_storage(),
    _ch2_confirm_opens_nothing(),
    _ch2_confirm_has_no_address(),
    _ch2_confirm_middle_click(),
    *(_ch2_line_left_margin(kind) for kind in KINDS),
    *(_ch2_line_crosses_nothing(kind) for kind in KINDS),
    _ch2_reload_mid_gmail(),
    *(_ch2_head_and_action(kind) for kind in KINDS),
    _ch3_connect_walk(),
    _ch3_one_question(),
    *(_ch3_panel_fits(kind, 390, 844) for kind in KINDS),
    *(_ch3_panel_fits(kind, 1440, 900) for kind in KINDS),
    *(
        _ch3_glow(kind, width, height)
        for kind in KINDS
        for width, height in ((1440, 900), (390, 844))
    ),
    *(_ch3_line_left_margin(kind) for kind in KINDS),
    *(_ch3_line_crosses_nothing(kind) for kind in KINDS),
    *(_ch3_no_request(decision) for decision in ("agree", "decline")),
    *(_end_primary(origin) for origin in ("wait", "settings")),
    _end_connect(),
    *(_leave_returns(how, origin) for how in ("leave", "esc") for origin in REPLAY_STARTS),
    _replay_ends("settings-inbox"),
    _replay_ends("settings-ai-tools"),
    _demo_settings_has_no_replay(),
    *(_by_step(kind, chapter) for kind in KINDS for chapter in ("ch1", "ch2", "ch3")),
    *(_nothing_cut(kind, chapter) for kind in KINDS for chapter in ("ch1", "ch2", "ch3")),
    *(_chapter_label_one_line(kind, width) for kind in KINDS for width in (375, 390)),
    *(_keyboard_walk(part) for part in ("ch1", "ch2", "ch3")),
    *(_reduced_motion(width, height) for width, height in ((1440, 900), (390, 844))),
    *(_transfer_budget(kind, page) for kind in KINDS for page in (PAGE, SETTINGS_PAGE)),
    *(_ch1_line_crosses_nothing(kind) for kind in KINDS),
    *(_ch1_line_left_margin(kind) for kind in KINDS),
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
    """What the first screen of each catalog's demo pages transfers but the fonts, the browser
    keeps: each file's path, its bytes, gzipped (level 9) and brotli'd (quality 11, by Node's
    zlib). The settings page's is as the Worker serves it, with its Gmail mail and a reader's own
    address."""
    rows = []
    served = [(PAGE, tag, page["html"]) for tag, page in TOUR["pages"].items()] + [
        (SETTINGS_PAGE, tag, page["html"].replace("</head>", f"{gmail_mail()}</head>", 1))
        for tag, page in TOUR["settings_pages"].items()
    ]
    for where, tag, html in served:
        loads = re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="(/static/[^"]+)"', html)
        catalog = re.search(r'<meta name="i18n-catalog" content="([^"]+)">', html)[1]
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
                    # `import ... from "./x.js"` and a bare `import "./x.js"`, both up front.
                    for name in re.findall(
                        r"""^\s*import\s+(?:[^;]*?\bfrom\s+)?["'](\./[^"']+)["']""",
                        FILES[path]["body"],
                        re.MULTILINE,
                    )
                ]
        # A font file is binary and not the first screen's: the browser keeps it.
        seen = [p for p in seen if FILES[p].get("encoding") != "base64"]
        bodies = [(f"{where} ({tag})", html)] + [(p, FILES[p]["body"]) for p in seen]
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
            if path.startswith((f"{PAGE} (", f"{SETTINGS_PAGE} (")):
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
        for name in FIXTURES:
            mine = [check for check in checks if check.fixture == name]
            if mine:
                tag = name.removesuffix(NOT_READY)
                good &= asyncio.run(
                    run_all(mine, socket_url, args.self_test, build_fixture, prelude(tag))
                )
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
