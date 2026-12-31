// The onboarding wizard: one step at a time, moved through with Back, Next and
// Skip, ending back on /settings. Three steps write settings, each through the
// route /settings saves that field with, so what lands in the store is what the
// settings form would have stored. The model step also checks a provider
// through POST /api/diagnostics/llm, which stores nothing, and opens each tuned
// setting the store lacks on its starting value, the one GET /api/settings
// answers for it, so a reader who only presses Next leaves no setting a run
// needs unset. The sources step shows the feed list's
// topics on one screen, then the chosen topics' feeds on the next, and writes
// each picked feed through POST /api/sources, the route the settings form adds
// a source with; a feed the list lacks is checked by its address first
// (POST /api/onboarding/feed-check) and then posted with the picks, and the feeds
// of an OPML file (opml.js) are posted with them too, unchecked until then. The
// votes step, which the hosted edition leaves off (ADR-0097), deals cards from
// those feeds (POST /api/onboarding/cards) and writes the marked ones as votes
// (POST /api/onboarding/votes).
// The first-issue step turns vote similarity on through
// /api/settings/vote-similarity, the Model form's route, and starts a run through
// the app Worker's POST /run?period=&date=, the route any manual run takes, with
// the key GET /api/onboarding/first-issue picks, and reads the run's outcome back
// from that same route.
import { t } from "./i18n.js";
import { agentImport, readSources } from "./onboarding_agent.js";
import { LATER, hostedFirstIssue } from "./onboarding_first_issue.js";
import { saveLanes, sourceRow } from "./onboarding_lanes.js";
import { addressKey, readFeeds } from "./opml.js";

const $ = (id) => document.getElementById(id);

// A list of names, joined as the language the page is worded in joins one.
const listOf = (items, type = "conjunction") =>
  new Intl.ListFormat(document.documentElement.lang, {type}).format(items);

// The steps the page lists, in order: the six, less any an edition leaves off, as the hosted
// one leaves notify and model (ADR-0064) and votes (ADR-0097). Each one's hash opens it, so a
// reload keeps the place.
const STEPS = [...document.querySelectorAll("#o-steps [data-step]")].map((item) => item.dataset.step);
// Every step's panel, a left-off step's too, in the order of the six. A left-off step's hash opens
// the listed step after it, so a reader the address keeps on a step that has since been left off
// goes on, not back to the start: the hosted wizard's #votes opens the first issue (ADR-0097).
const PANELS = [...document.querySelectorAll("section.step[data-step]")].map((panel) => panel.dataset.step);
const listedFrom = (step) => PANELS.slice(PANELS.indexOf(step)).find((name) => STEPS.includes(name));

// The hosted Worker puts its session's form token in the page and refuses a write without it
// (ADR-0060); the local server puts none in and reads none.
const FORM_TOKEN = document.querySelector('meta[name="cyris-form-token"]')?.content;

// The settings written through /api/settings/values, by the id of their control.
// Each key and its route are src/cyris/settings_fields.json's own.
const PLAIN = {
  "o-output-language": "digest.output_language",
  "o-timezone": "general.timezone",
};
// The publish hours, written through /api/settings/schedule as one list.
const HOURS = ["o-morning", "o-evening"];
// How many hours the deployment holds, as GET /api/settings' `limits` names them: two on a local
// install, and one on a hosted tenant unless its operator allows two. The ones past the most are
// not offered; the ones up to the fewest are needed.
let LIMITS = {digest_times_min: HOURS.length, digest_times_max: HOURS.length};
const offeredHours = () => HOURS.slice(0, LIMITS.digest_times_max);
const neededHours = () => HOURS.slice(0, Math.min(LIMITS.digest_times_min, LIMITS.digest_times_max));
// The Discord webhook, written through /api/settings/notify.
const WEBHOOK = "o-discord-webhook";
// The mail pair, written through /api/settings/email, recipient first.
const MAIL = {"o-email-to": "notify.email_to", "o-email-from": "notify.email_from"};

// The model step's tuned settings, one field each in its fold, named by the key
// it holds; the key's registry entry says which route saves it.
const TUNED = [...document.querySelectorAll("#o-advanced [data-key]")];
const keyOf = (field) => field.dataset.key;
// A field's one control: a choice list, or its input, select or textarea.
const controlOf = (field) => field.querySelector(".choices, input, select, textarea");

const FIELDS = [
  ...Object.keys(PLAIN), ...HOURS, WEBHOOK, ...Object.keys(MAIL),
  "o-providers", "o-model", ...TUNED.map((field) => controlOf(field).id),
];

// What each control was loaded with: a step sends only what the reader changed,
// as /settings does, so Next over an untouched step stores nothing.
const loaded = new Map(FIELDS.map((id) => [id, $(id).value]));

// The result of a save, shown on the step the reader moves to.
let pending = null;
// Set by a language save that changes the catalog the page is worded from: the
// next step opens in a reload, worded in the saved language (ADR-0027), and the
// save's line is carried over it under PENDING_KEY.
let relanguage = false;
const PENDING_KEY = "cyris-onboarding-pending";
// Why the stored settings could not be read: the opening may be showing when
// it fails, so each step shows it again until the page is reloaded.
let loadError = null;
// Each setting's registry entry, by key, from GET /api/settings: a notice names
// a field by the same label /settings gives it.
let REGISTRY = {};
// The stored values GET /api/settings answered; null until it has. The
// first-issue step turns vote similarity on with the embedder stored here.
let VALUES = null;

// The sources step's later screens have hashes of their own, so a
// reload keeps the screen as well as the step; so has the hosted import dialog, over its step.
const FEEDS_SCREEN = "sources/feeds";
const TOPICS_SCREEN = "sources/topics";
const CONFIRM_SCREEN = "sources/confirm";
const IMPORT_DIALOGS = ["sources/agent", "first-issue/agent", `${LATER}/agent`];
const SCREENS = [FEEDS_SCREEN, ...($("o-agent") ? [TOPICS_SCREEN, CONFIRM_SCREEN, LATER, ...IMPORT_DIALOGS] : [])];
const stepOf = () => {
  const hash = location.hash.slice(1);
  const step = SCREENS.includes(hash) ? hash.split("/")[0] : hash;
  if (STEPS.includes(step)) return step;
  return PANELS.includes(step) ? listedFrom(step) : STEPS[0];
};

// A busy notice waits this long before it shows, so a save that answers at once
// never flashes one.
// grade A: under the half second a reader notices as a wait.
const BUSY_DELAY_MS = 400;
let busyTimer = null;

const hideNotice = () => {
  clearTimeout(busyTimer);
  $("o-result").hidden = true;
};

// A "busy" notice says what a save is doing while it is out; its result replaces it.
function show(kind, text) {
  clearTimeout(busyTimer);
  const el = $("o-result");
  const draw = () => {
    el.className = kind === "err" ? "notice err" : "notice";
    if (kind === "busy") el.setAttribute("aria-busy", "true");
    else el.removeAttribute("aria-busy");
    el.textContent = text;
    el.hidden = false;
  };
  if (kind === "busy" && el.hidden) busyTimer = setTimeout(draw, BUSY_DELAY_MS);
  else draw();
}

// The opening (ui-language.md §6 onboarding) shows while the hash is empty: it
// is not a step, so a reload on a step keeps that step. Its stage runs three
// beats, overload (turbulence), calm (rise) and claim (unfold), whose first two
// lengths are the §2 tokens; the sub-timings inside a beat are the constants
// below. A frame only moves, turns and fades bitmaps drawn once: no canvas
// filter, and no text drawn per frame.
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)");
const onOpening = () => location.hash.slice(1) === "";

// The sample headlines, the server's grade-A pool. A failed read leaves the
// stage without headlines; the opening still ends on its sentence and button.
const HEADLINES = fetch("/api/onboarding/headlines")
  .then((r) => (r.ok ? r.json() : {headlines: []}))
  .then((data) => data.headlines || [])
  .catch(() => []);

function createStage() {
  const opening = $("o-opening");
  const canvas = $("o-canvas");
  const slot = $("o-slot");
  const deck = $("o-deck");
  const cards = [...deck.children];
  const claim = $("o-claim");
  const skip = $("o-skip-intro");
  const show = $("o-show");
  const cx = canvas.getContext("2d");
  const root = getComputedStyle(document.documentElement);
  const token = (name) => root.getPropertyValue(name).trim();
  const seconds = (name) => {
    const value = token(name);
    return value.endsWith("ms") ? parseFloat(value) / 1000 : parseFloat(value);
  };
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const C = {accent: rgb(token("--accent")), text: rgb(token("--text")), dim: rgb(token("--text-dim"))};
  const rgba = (c, a) => "rgba(" + c[0] + "," + c[1] + "," + c[2] + "," + Math.max(0, Math.min(1, a)) + ")";
  const SANS = '"Geist", "PingFang TC", "Noto Sans TC", system-ui, sans-serif';
  const MONO = '"Geist Mono", ui-monospace, monospace';

  // Sub-timings, in seconds. Those after a beat's name are from that beat's start.
  // grade A: a stage narrower than this is a phone's, which holds half the headlines.
  const NARROW_PX = 600;
  // grade A: twelve headlines read as turbulence on a wide stage; a phone's width holds six.
  const HEADLINES_WIDE = 12, HEADLINES_NARROW = 6;
  // grade A: about thirty threads, fewer on a phone, where they would blur into one.
  const THREADS_WIDE = 32, THREADS_NARROW = 18;
  // grade A: forty points make a smooth curve at three strokes a thread.
  const POINTS = 40;
  // grade A: the owner-approved share of the turbulent flow that keeps running behind the cards.
  const FLOW_REST = 0.28;
  // grade A: the logo fades in at once and the first headline follows, so the stage is never empty.
  const LOGO_IN = 0.6, FIRST_HEADLINE = 0.15;
  // calm: the threads' sources start swinging as the beat starts, each late by up to this much.
  // grade A: a stagger the eye reads as a gradual turn, not a sweep.
  const SWING_STAGGER = 0.6;
  // calm: the logo waits this long into the swing, then eases up over LIFT_LEN.
  // grade A: the flow bends before the logo moves, so the logo seems to lift the flow.
  const LIFT_AFTER = 0.5, LIFT_LEN = 1.6;
  // calm: the last headline is thrown this long into the beat; its flight lasts up to HEADLINE_LIFE.
  // grade A: headlines still in flight bend with the swing, which ends with the beat.
  const SPAWN_PAST = 1.8, HEADLINE_FLIGHT = 1.4;
  // claim: the flow dims, then the beam runs, then each card drops a beat after the last.
  // grade A: each step starts as the one before it is half done, so the unfold has no gaps.
  const DIM_LEN = 0.6, BEAM_AFTER = 0.2, BEAM_LEN = 0.7, CARDS_AFTER = 0.5, CARD_STAGGER = 0.22;
  // claim: the sentence, then Show me how, then the stage is at rest.
  // grade A: the reader finishes the cards before the sentence moves.
  const CLAIM_AFTER = 1.6, BUTTON_AFTER = 2.3, END_AFTER = 2.8;
  // claim: how long each of those takes to arrive, and how far above its place it starts, in px.
  // grade A: the owner-approved drop; each arrives before END_AFTER, so the end is a rested frame.
  const CARD_DROP = 0.8, CARD_RISE = 18, CLAIM_FADE = 1, CLAIM_RISE = 12, BUTTON_FADE = 0.5, BUTTON_RISE = 8;
  // grade A: the end frame drawn under reduced motion, a little past the end so the dimmed flow is settled.
  const STILL_PAST = 4;
  // grade A: the swept angle the sources fan out over once they pour in from above.
  const FAN = 2.3;
  const UP = -Math.PI / 2;

  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
  const easeOut = (x) => 1 - Math.pow(1 - x, 3);
  const easeIn = (x) => x * x * (1.6 - 0.6 * x);
  const lerp = (a, b, x) => a + (b - a) * x;
  const hash = (i, k) => {
    const v = Math.sin(i * 12.9898 + k * 78.233) * 43758.5453;
    return v - Math.floor(v);
  };
  const wrap = (d) => Math.atan2(Math.sin(d), Math.cos(d));

  let W = 0, H = 0, dpr = 1, raf = 0, start = 0, started = false, handFocus = false;
  let home = {x: 0, y: 0, r: 30}, deckBottom = 0;
  let T = null, pool = [], items = [], threads = [], beatName = "";

  const timeline = (over, calm) => {
    const rise = over, unfold = over + calm;
    return {
      over, rise, unfold,
      lift: [rise + LIFT_AFTER, rise + LIFT_AFTER + LIFT_LEN],
      spawnEnd: rise + SPAWN_PAST,
      dim: [unfold, unfold + DIM_LEN],
      beam: [unfold + BEAM_AFTER, unfold + BEAM_AFTER + BEAM_LEN],
      cards: unfold + CARDS_AFTER, claim: unfold + CLAIM_AFTER,
      button: unfold + BUTTON_AFTER, end: unfold + END_AFTER,
    };
  };
  const setBeat = (name) => {
    if (name === beatName) return;
    beatName = name;
    opening.dataset.beat = name;
  };

  // A headline's bitmap, drawn once: its topic label over its title.
  function sprite(h, fs) {
    const c = document.createElement("canvas");
    const g = c.getContext("2d");
    g.font = "500 " + fs + "px " + SANS;
    const w = Math.ceil(Math.max(g.measureText(h.title).width, fs * 0.62 * 0.7 * h.label.length)) + 4;
    const hh = Math.ceil(fs * 2.4);
    c.width = Math.ceil(w * dpr);
    c.height = Math.ceil(hh * dpr);
    g.scale(dpr, dpr);
    g.textBaseline = "alphabetic";
    g.font = "500 " + (fs * 0.62).toFixed(1) + "px " + MONO;
    g.fillStyle = rgba(C.dim, 1);
    g.fillText(h.label.toUpperCase(), 1, fs * 0.9);
    g.font = "500 " + fs + "px " + SANS;
    g.fillStyle = rgba(C.text, 1);
    g.fillText(h.title, 1, fs * 2.05);
    return {c, w, h: hh};
  }

  // Where a ray from the logo at angle a leaves the stage grown by mx, my on each side.
  function exit(lc, a, mx, my) {
    const dx = Math.cos(a), dy = Math.sin(a);
    const tx = dx > 1e-6 ? (W + mx - lc.x) / dx : dx < -1e-6 ? (-mx - lc.x) / dx : 1e9;
    const ty = dy > 1e-6 ? (H + my - lc.y) / dy : dy < -1e-6 ? (-my - lc.y) / dy : 1e9;
    const k = Math.max(0, Math.min(tx, ty));
    return [lc.x + dx * k, lc.y + dy * k];
  }
  // How far the flow has swung round to come from above, at time t, for a source late by lag.
  const swungAt = (t, lag = 0) => ease(clamp((t - T.rise - lag) / (T.unfold - T.rise - SWING_STAGGER)));
  // A source's angle: anywhere round the logo at first, a slot in the fan above it at the end.
  const swing = (a0, a1, f) => a0 + wrap(a1 - a0) * f;

  function buildItems() {
    if (!T || !W) return;
    const small = W < NARROW_PX;
    const scale = parseFloat(token("--type-scale")) || 1;
    const maxW = W - 40;
    const picked = pool.map((h, i) => [hash(i, 40), h]).sort((a, b) => a[0] - b[0])
      .slice(0, small ? HEADLINES_NARROW : HEADLINES_WIDE).map(([, h]) => h);
    const n = picked.length;
    items = picked.map((h, i) => {
      const fs = (small ? 17 + hash(i, 6) * 5 : 22 + hash(i, 6) * 12) * scale;
      let s = sprite(h, fs);
      if (s.w > maxW) s = sprite(h, fs * maxW / s.w);
      return {
        s, a0: i * 2.39996 + (hash(i, 3) - 0.5) * 0.3, a1: UP + FAN * (hash(i, 4) - 0.5),
        t0: lerp(FIRST_HEADLINE, T.spawnEnd - HEADLINE_FLIGHT, n > 1 ? i / (n - 1) : 0) + (hash(i, 1) - 0.5) * 0.2,
        life: 1.7 + hash(i, 2) * 0.5, swirl: (hash(i, 5) - 0.5) * 1.2,
        rot: (hash(i, 9) - 0.5) * 0.3, tone: 0.65 + 0.35 * hash(i, 7),
      };
    });
  }

  function layout(r) {
    const s = slot.getBoundingClientRect();
    const d = deck.getBoundingClientRect();
    home = {x: s.left - r.left + s.width / 2, y: s.top - r.top + s.height / 2, r: Math.min(s.width, s.height) * 0.42};
    deckBottom = d.bottom - r.top;
    const nt = W < NARROW_PX ? THREADS_NARROW : THREADS_WIDE;
    threads = Array.from({length: nt}, (_, i) => ({
      a0: (i / nt) * 6.283 + hash(i, 11) * 0.3, a1: UP + FAN * ((i + 0.5) / nt - 0.5),
      lag: hash(i, 20) * SWING_STAGGER, swirl: (hash(i, 12) - 0.5) * 2.2, f: 0.7 + hash(i, 13) * 1.3,
      w1: 1.5 + hash(i, 14) * 3, amp: 0.06 + hash(i, 15) * 0.14, ph: hash(i, 16) * 6.28,
      w: 0.6 + hash(i, 17) * 1.1, tone: hash(i, 18), sp: 0.4 + hash(i, 19) * 0.5,
    }));
    buildItems();
  }
  function size() {
    const r = canvas.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const ratio = Math.min(2, devicePixelRatio || 1);
    if (W !== r.width || H !== r.height || dpr !== ratio) {
      W = r.width;
      H = r.height;
      dpr = ratio;
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      layout(r);
    }
    return true;
  }

  // The logo: big in the middle of the stage, then up into its slot above the cards.
  function center(t) {
    const k = ease(clamp((t - T.lift[0]) / (T.lift[1] - T.lift[0])));
    return {x: lerp(W / 2, home.x, k), y: lerp(H * 0.46, home.y, k), r: lerp(home.r * 1.35, home.r, k)};
  }
  // Polar about the logo: the radius shrinks to nothing while the angle swirls and shakes.
  function spiral(from, lc, s, swirl, wob, t, ph) {
    const dx = from[0] - lc.x, dy = from[1] - lc.y, r0 = Math.hypot(dx, dy);
    const r = r0 * (1 - s);
    const a = Math.atan2(dy, dx) + swirl * s * s + wob * Math.sin(s * 9 + t * 5 + ph) * (1 - s);
    return [lc.x + r * Math.cos(a), lc.y + r * Math.sin(a)];
  }

  function drawThread(th, t, lc, a) {
    const f = swungAt(t, th.lag), from = exit(lc, swing(th.a0, th.a1, f), 14, 14);
    const swirl = th.swirl * (1 - f), amp = th.amp * (1 - 0.75 * f);
    const col = th.tone < 0.5 ? C.dim : C.text, pts = [];
    for (let i = 0; i <= POINTS; i++) {
      pts.push(spiral(from, lc, i / POINTS * 0.97, swirl, amp * Math.sin(i / POINTS * th.f * 6.28 + t * th.w1), 0, th.ph));
    }
    cx.beginPath();
    cx.moveTo(pts[0][0], pts[0][1]);
    for (const p of pts) cx.lineTo(p[0], p[1]);
    cx.strokeStyle = rgba(col, a * 0.07);
    cx.lineWidth = th.w * 4;
    cx.stroke();
    cx.strokeStyle = rgba(col, a * 0.5);
    cx.lineWidth = th.w;
    cx.stroke();
    const h = (t * th.sp + th.ph) % 1;
    const i0 = Math.floor(clamp(h - 0.14) * POINTS), i1 = Math.ceil(h * POINTS);
    if (i1 - i0 < 1) return;
    cx.beginPath();
    cx.moveTo(pts[i0][0], pts[i0][1]);
    for (let i = i0 + 1; i <= i1; i++) cx.lineTo(pts[i][0], pts[i][1]);
    cx.strokeStyle = rgba(f > 0.5 && th.tone > 0.7 ? C.accent : col, a * 0.95);
    cx.lineWidth = th.w * 1.7;
    cx.stroke();
  }

  // A headline starts whole on screen, on the side its source faces when it is thrown, and flies in.
  function drawItem(it, t, lc, settled) {
    let p = (t - it.t0) / it.life;
    if (p <= 0) return;
    p += settled * (1 - p) * 0.9;
    if (p >= 1) return;
    // Halfway between its start and now: a headline already in flight bends with the flow as it turns.
    const s = it.s, f = swungAt(lerp(it.t0, t, 0.5));
    const from = exit(lc, swing(it.a0, it.a1, f), -(s.w / 2 + 20), -(s.h / 2 + 20));
    const k = easeIn(clamp((p - 0.15) / 0.85));
    const pos = spiral(from, lc, k, it.swirl * (1 - f), 0.05 * (1 - f), t, it.rot * 10);
    const sc = 1 - 0.88 * k;
    const a = easeOut(clamp(p / 0.25)) * (1 - ease(clamp((p - 0.75) / 0.25))) * it.tone;
    if (a < 0.02) return;
    cx.globalAlpha = a;
    cx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cx.translate(pos[0], pos[1]);
    cx.rotate(it.rot * (1 - k));
    cx.scale(sc, sc);
    cx.drawImage(s.c, -s.w / 2, -s.h / 2, s.w, s.h);
  }

  // The brand mark (favicon.svg), three petals round a dot.
  const PETAL = new Path2D("M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z");
  function drawLogo(lc, a, pulse) {
    if (a <= 0.01) return;
    const s = lc.r / 54 * (0.9 + 0.1 * a) * (1 + 0.06 * pulse);
    cx.save();
    cx.translate(lc.x, lc.y);
    cx.scale(s, s);
    cx.translate(-64, -64);
    cx.fillStyle = rgba(C.accent, a);
    for (let k = 0; k < 3; k++) {
      cx.fill(PETAL);
      cx.translate(64, 64);
      cx.rotate(Math.PI * 2 / 3);
      cx.translate(-64, -64);
    }
    cx.beginPath();
    cx.arc(64, 64, 12, 0, 6.29);
    cx.fill();
    cx.restore();
  }

  // The output: a beam from the logo down through the cards.
  function drawBeam(t, lc, reach) {
    if (reach <= 0) return;
    const y0 = lc.y + lc.r * 1.1, y1 = lerp(y0, deckBottom, reach);
    cx.beginPath();
    cx.moveTo(lc.x, y0);
    cx.lineTo(lc.x, y1);
    cx.strokeStyle = rgba(C.accent, 0.7);
    cx.lineWidth = 1.4;
    cx.stroke();
    for (let k = 0; k < 2; k++) {
      const h = (t * 0.5 + k / 2) % 1;
      cx.beginPath();
      cx.moveTo(lc.x, lerp(y0, y1, clamp(h - 0.15)));
      cx.lineTo(lc.x, lerp(y0, y1, h));
      cx.strokeStyle = rgba(C.text, 0.8);
      cx.lineWidth = 2;
      cx.stroke();
    }
  }

  function draw(t) {
    cx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cx.globalAlpha = 1;
    cx.clearRect(0, 0, W, H);
    const lc = center(t);
    const settled = ease(clamp((t - T.dim[0]) / (T.dim[1] - T.dim[0])));
    const logoA = ease(clamp(t / LOGO_IN));
    cx.globalCompositeOperation = "lighter";
    // The flow from above never stops; once the cards are out it only dims.
    const strength = (1 - (1 - FLOW_REST) * settled) * Math.min(1, 0.3 + t / 1.2);
    for (const th of threads) drawThread(th, t, lc, strength * (0.22 + 0.3 * th.tone));
    drawBeam(t, lc, ease(clamp((t - T.beam[0]) / (T.beam[1] - T.beam[0]))));
    cx.globalCompositeOperation = "source-over";
    let pulse = 0;
    for (const it of items) {
      drawItem(it, t, lc, settled);
      const since = t - (it.t0 + it.life);
      if (since > 0 && since < 0.5) pulse += Math.exp(-since * 8) * 0.25;
    }
    cx.globalAlpha = 1;
    cx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawLogo(lc, logoA, clamp(pulse));
  }

  // What the page around the canvas shows at time t: each step is shown once its time has come.
  // An element arrives over `length` seconds from `from`, dropping from `rise` px above its place.
  function arrive(el, t, from, length, rise) {
    const k = easeOut(clamp((t - from) / length));
    el.style.opacity = String(k);
    el.style.transform = k < 1 ? "translateY(" + -(1 - k) * rise + "px)" : "none";
  }

  function reveal(t) {
    cards.forEach((card, i) => arrive(card, t, T.cards + i * CARD_STAGGER, CARD_DROP, CARD_RISE));
    arrive(claim, t, T.claim, CLAIM_FADE, CLAIM_RISE);
    arrive(show, t, T.button, BUTTON_FADE, BUTTON_RISE);
    if (t >= T.claim) claim.removeAttribute("data-held");
    // Skip intro serves the first two beats; a keyboard reader on it is handed to Show me how.
    if (t >= T.unfold && !skip.hidden) {
      handFocus = handFocus || document.activeElement === skip;
      skip.hidden = true;
    }
    if (t >= T.button && show.hidden) {
      show.hidden = false;
      if (handFocus) show.focus();
      handFocus = false;
    }
    setBeat(t < T.rise ? "overload" : t < T.unfold ? "calm" : "claim");
  }

  function frame(ts) {
    if (size()) {
      const t = Math.max(0, (ts - start) / 1000);
      draw(t);
      reveal(t);
    }
    raf = requestAnimationFrame(frame);
  }
  function run() {
    if (!raf && !REDUCED.matches) raf = requestAnimationFrame(frame);
  }
  // The end, drawn once and still: the logo, the dimmed flow, the beam, the cards, the sentence, Show me how.
  function still() {
    if (!size()) return;
    draw(T.end + STILL_PAST);
    reveal(T.end + STILL_PAST);
  }

  return {
    play() {
      T = timeline(seconds("--t-opening-overload"), seconds("--t-opening-calm"));
      started = true;
      handFocus = false;
      beatName = "";
      W = 0;
      setBeat("overload");
      if (REDUCED.matches) {
        still();
      } else {
        reveal(0);
        start = performance.now();
        run();
      }
    },
    // Skip intro: the clock jumps to the end, and the flow keeps running behind it.
    finish() {
      if (!started) return;
      if (REDUCED.matches) return still();
      start = performance.now() - T.end * 1000;
      if (size()) {
        draw(T.end);
        reveal(T.end);
      }
      run();
    },
    stop() {
      cancelAnimationFrame(raf);
      raf = 0;
      started = false;
    },
    // The canvas or the fonts changed under a stage that is not moving.
    redraw() {
      W = 0;
      if (started && REDUCED.matches) still();
    },
    // The pool arrives whenever its request answers: the stage draws from it at once.
    supply(headlines) {
      pool = headlines;
      buildItems();
    },
    // The reader changed the preference mid-page: turned on, the running loop
    // stops and the end is drawn still, whichever beat it was in; turned off,
    // the flow moves again.
    motionChanged() {
      if (!started) return;
      if (REDUCED.matches) {
        cancelAnimationFrame(raf);
        raf = 0;
        still();
      } else {
        start = performance.now() - (T.end + STILL_PAST) * 1000;
        run();
      }
    },
  };
}

const STAGE = createStage();
new ResizeObserver(() => STAGE.redraw()).observe($("o-canvas"));
REDUCED.addEventListener("change", () => STAGE.motionChanged());
// Sprites drawn before the web fonts arrived are drawn again with them.
document.fonts.ready.then(() => STAGE.redraw());

// The opening never waits on its headlines: they are optional samples, and a
// request stalled behind a waking container must not keep a reader out of the
// wizard. The beats start at once and draw from the pool once it arrives.
function openOpening() {
  $("o-claim").setAttribute("data-held", "");
  $("o-show").hidden = true;
  $("o-skip-intro").hidden = REDUCED.matches;
  STAGE.play();
}

HEADLINES.then((pool) => STAGE.supply(pool));

$("o-skip-intro").addEventListener("click", () => STAGE.finish());

// Show me how saves nothing; it opens the first step and hands focus to its
// heading, so the reader is not left on a button that has gone.
let focusStep = false;
$("o-show").addEventListener("click", () => {
  focusStep = true;
  location.hash = STEPS[0];
});

function focusHeading(step) {
  const heading = document.querySelector(`.step[data-step="${step}"] h2`);
  heading.tabIndex = -1;
  heading.focus();
}

const STEP_CHROME = [".page-head", "#o-steps", ".step-nav"];

// The hash of what the page shows under the import dialog: opening or closing that dialog changes
// only itself, so it never redraws a step whose run is out.
const underDialog = () => location.hash.replace(/\/agent$/, "");
let routed = null;

function route() {
  // A left-off step's hash is replaced by the step it opens, which the rest of the page reads.
  const named = location.hash.slice(1);
  if (PANELS.includes(named) && !STEPS.includes(named)) history.replaceState(null, "", `#${stepOf()}`);
  routed = underDialog();
  FIRST?.leave();
  const opening = onOpening();
  $("o-opening").hidden = !opening;
  STEP_CHROME.forEach((selector) => { document.querySelector(selector).hidden = opening; });
  if (opening) {
    document.querySelectorAll(".step").forEach((panel) => { panel.hidden = true; });
    openOpening();
    return;
  }
  STAGE.stop();
  const step = stepOf();
  const index = STEPS.indexOf(step);
  document.querySelectorAll(".step").forEach((panel) => {
    panel.hidden = panel.dataset.step !== step;
  });
  document.querySelectorAll("#o-steps li").forEach((item, position) => {
    if (item.dataset.step === step) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
    item.classList.toggle("done", position < index);
  });
  $("o-progress").textContent = t("onboarding.progress", {step: index + 1, steps: STEPS.length});
  const last = index === STEPS.length - 1;
  $("o-back").hidden = index === 0;
  $("o-skip").hidden = false;
  // Nothing is left to save on the last step: its own button starts the run,
  // and Finish, the link out of the wizard, takes Next's place.
  $("o-next").hidden = last;
  $("o-next").disabled = false;
  $("o-start").hidden = true;
  $("o-finish").hidden = !last;
  hideNotice();
  if (pending) show("ok", pending);
  else if (loadError) show("err", loadError);
  pending = null;
  window.scrollTo(0, 0);
  drawScreen();
  if (focusStep) {
    focusStep = false;
    focusHeading(step);
  }
  if (step === "votes") loadCards();
  if (onConfirm()) loadLanes();
  if (last) FIRST ? FIRST.enter() : loadIssue();
}

addEventListener("hashchange", () => {
  if (underDialog() !== routed) route();
  AGENT?.sync();
});

// A refusal pinned to a field is marked there until it is edited; the reason
// itself goes in the notice beside the buttons.
const mark = (ids) => ids.forEach((id) => {
  $(id).classList.add("invalid");
  $(id).setAttribute("aria-invalid", "true");
});

const unmark = (ids) => ids.forEach((id) => {
  $(id).classList.remove("invalid");
  $(id).removeAttribute("aria-invalid");
});

// The app Worker answers 401 once the session cookie has expired. Reloading
// /onboarding then serves the sign-in form, which returns here.
const SESSION_EXPIRED = new Error(t("onboarding.session_expired"));

// Rejects with what the reader needs: the server's own explanation when it
// gives one, otherwise what happened and what to do next.
async function post(url, body, method = "POST") {
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: {"Content-Type": "application/json", ...(FORM_TOKEN ? {"X-Cyris-Form-Token": FORM_TOKEN} : {})},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    throw new Error(t("onboarding.unreachable", {reason: err.message}));
  }
  if (res.status === 401) throw SESSION_EXPIRED;
  const data = await res.json().catch(() => ({}));
  if (data.ok) return data;
  const err = new Error(data.error || t("onboarding.no_reason", {status: String(res.status)}));
  // The setting the refusal is about, for the page to mark its field.
  err.field = data.field;
  err.data = data;
  throw err;
}

const changed = (ids) => ids.filter((id) => $(id).value !== loaded.get(id));
const keep = (ids) => ids.forEach((id) => loaded.set(id, $(id).value));
const fieldOf = (ids, keys, field) => ids.filter((id) => keys[id] === field);

// Each save answers the line to show when it stored something, "" when the step
// was left as it was loaded, or throws with what to tell the reader.
async function saveLanguage() {
  const ids = changed(Object.keys(PLAIN));
  if (!ids.length) return "";
  // Trimmed, as the settings form's own plain fields are.
  const values = Object.fromEntries(ids.map((id) => [PLAIN[id], $(id).value.trim()]));
  try {
    const data = await post("/api/settings/values", {values});
    keep(ids);
    relanguage = data.ui_lang != null && data.ui_lang !== document.documentElement.lang;
    // Stored now, so no longer only detected, and never offered over again in this tab.
    for (const id of ids) $(DETECTED[id]).hidden = true;
    rememberSaved();
    return "";
  } catch (err) {
    mark(err.field ? fieldOf(ids, PLAIN, err.field) : ids);
    throw err;
  }
}

async function saveSchedule() {
  const offered = offeredHours();
  // An hour left as stored is as much the reader's as a sent one: a reload suggests none over it.
  if (!changed(offered).length) {
    rememberSaved(HOUR_SAVED_KEY);
    return "";
  }
  const sent = offered.filter((id) => $(id).value !== "");
  const times = sent.map((id) => `${String($(id).value).padStart(2, "0")}:00`);
  try {
    const data = await post("/api/settings/schedule", {times});
    keep(offered);
    $(DETECTED["o-morning"]).hidden = true;
    HOUR_CHOSEN = true;
    rememberSaved(HOUR_SAVED_KEY);
    return "";
  } catch (err) {
    mark(sent);
    throw err;
  }
}

// Both parts are checked before either route is sent, so a refusal never leaves one saved
// beside an unsent other. The language part goes first and the hours after it; a retry sends
// only the part still unsaved, and the reload into a new language waits for both.
async function saveBasics() {
  // Left unset, a language would pass this step and fail the first issue's run on the last. An
  // empty hour the deployment needs is refused even one left as loaded: padded, it would reach
  // the server as 00:00, and unsent it fails that run. One it may leave out is not sent.
  const noLanguage = $("o-output-language").value === "";
  const emptyHours = neededHours().filter((id) => $(id).value === "");
  if (noLanguage || emptyHours.length) {
    mark([...(noLanguage ? ["o-output-language"] : []), ...emptyHours]);
    if (noLanguage) throw new Error(t("onboarding.language_needed"));
    const which = emptyHours.length > 1 ? "both" : emptyHours[0] === "o-morning" ? "morning" : "evening";
    throw new Error(t("onboarding.hour_needed", {which}));
  }
  await saveLanguage();
  return saveSchedule();
}

// Two routes, as the settings form's Notifications has: the webhook and the
// mail pair, each tried on its own. An empty field saves nothing over a stored
// value; what this deployment has never set is turned off instead, as Skip does.
async function saveNotify() {
  const problems = [];
  if (changed([WEBHOOK]).length && $(WEBHOOK).value.trim()) {
    show("busy", t("settings.checking_discord"));
    try {
      // Sent as typed, as the settings form sends it; the server trims it.
      const data = await post("/api/settings/notify", {discord_webhook_url: $(WEBHOOK).value});
      keep([WEBHOOK]);
      if (VALUES) VALUES["notify.discord_webhook_url"] = data.discord_webhook_url;
    } catch (err) {
      mark([WEBHOOK]);
      problems.push(err.message);
    }
  }
  const mail = Object.keys(MAIL);
  const [to, from] = mail.map((id) => $(id).value);
  if (changed(mail).length && !to.trim() && from.trim()) {
    // The mirror of the server's own refusal of a recipient without a sender:
    // with nowhere to send it, the pair is not a setting yet.
    mark([mail[0]]);
    problems.push(t("onboarding.email_to_needed"));
  } else if (changed(mail).length && to.trim()) {
    show("busy", t("onboarding.sending_test"));
    try {
      const data = await post("/api/settings/email", {email_to: to, email_from: from});
      keep(mail);
      if (VALUES) Object.assign(VALUES, {"notify.email_to": to.trim(), "notify.email_from": from.trim()});
    } catch (err) {
      mark(err.field ? fieldOf(mail, MAIL, err.field) : mail);
      problems.push(err.message);
    }
  }
  if (problems.length) throw new Error(problems.join("\n"));
  await notifyOffWhereUnset();
  return "";
}

// A run stops on a notification setting that was never set, so leaving the step,
// by Skip or by Next with its fields empty, turns off what is still unset, through
// the settings form's own Turn off and empty mail pair. A stored value, off or
// not, is left as it is.
async function notifyOffWhereUnset() {
  await SETTINGS_LOADED;
  if (!VALUES) return "";
  if (VALUES["notify.discord_webhook_url"] == null) {
    await post("/api/settings/notify", {off: true});
    VALUES["notify.discord_webhook_url"] = "";
  }
  if (VALUES["notify.email_to"] == null || VALUES["notify.email_from"] == null) {
    await post("/api/settings/email", {email_to: "", email_from: ""});
    Object.assign(VALUES, {"notify.email_to": "", "notify.email_from": ""});
  }
  return "";
}

// The model step. The providers and embedders are GET /api/settings' own lists,
// each saying whether this machine has its key; the step opens on the stored
// provider, or with none stored on the first whose key is present, None last.
let PROVIDERS = [];
let EMBEDDERS = [];
// The starting value of each setting the store lacked when the page loaded, from
// GET /api/settings; a stored setting has none, so its field stays hidden.
let STARTING = {};
// The settings still unset, which Next sends as their fields stand.
const UNSET = new Set();
// The provider and model the step was loaded with: Next sends them only changed,
// or while no provider is stored.
let llmLoaded = {provider: null, model: ""};
// Each tuned field's value as loaded or last saved.
const tunedLoaded = new Map();

const chosenProvider = () => {
  const el = document.querySelector("input[name=o-provider]:checked");
  return el && PROVIDERS.find((p) => p.name === el.value);
};

function updateModelHint() {
  const p = chosenProvider();
  const none = p && p.name === "none";
  $("o-model").disabled = !!none;
  if (none) $("o-model").value = "";
  $("o-model").placeholder = p && !none ? p.default_model : "";
  $("o-model-hint").textContent = !p ? t("onboarding.model_hint_pick")
    : none ? t("onboarding.model_hint_none")
    : t("onboarding.model_hint_check");
  $("o-check").hidden = !p || none;
  $("o-check-result").hidden = true;
}

// Each provider as a choice, as the settings form lists them: one without its key
// is shown with the variable it needs and cannot be picked.
function drawProviders(stored) {
  const ready = PROVIDERS.filter((p) => p.configured);
  const opened = ready.find((p) => p.name === stored)
    ?? (stored == null ? ready.find((p) => p.name !== "none") ?? ready[0] : null);
  $("o-providers").replaceChildren(...PROVIDERS.map((p) => choice("o-provider", p, {
    checked: p === opened,
    disabled: !p.configured,
    name: p.name === "none" ? t("provider.none") : p.name,
    side: p.name === "none" ? t("onboarding.no_key_needed") : keySide(p),
    missing: !p.configured && p.name !== "none",
  })));
  // With no key present, None is the one choice, and the line says what to set.
  const keyed = PROVIDERS.filter((p) => p.env_var);
  $("o-no-key").hidden = keyed.some((p) => p.configured);
  $("o-no-key").textContent = t("onboarding.no_key",
    {variables: listOf(keyed.map((p) => p.env_var), "disjunction")});
}

// Whether a provider's key is here, or the variable it needs.
const keySide = (p) => p.configured
  ? t("onboarding.key_ready") : t("onboarding.key_missing", {variable: p.env_var});

function choice(group, option, {checked, disabled = false, name, side, missing = false}) {
  const label = document.createElement("label");
  label.className = disabled ? "choice unavailable" : "choice";
  const input = Object.assign(document.createElement("input"), {
    type: "radio", name: group, value: option.name, checked, disabled,
  });
  const shown = Object.assign(document.createElement("span"), {className: "name", textContent: name});
  const note = Object.assign(document.createElement("span"), {className: "label", textContent: side});
  if (missing) note.classList.add("key-missing");
  label.append(input, shown, note);
  return label;
}

// A tuned field's value as its route stores it: a number, a switch, the reader's
// own words as typed, or a trimmed name.
function tunedValue(field) {
  const el = controlOf(field);
  if (el.classList.contains("choices")) return el.querySelector("input:checked")?.value ?? null;
  if (el.dataset.kind === "number") return el.value === "" ? null : Number(el.value);
  if (el.dataset.kind === "bool") return {true: true, false: false}[el.value] ?? null;
  return el.dataset.kind === "prose" ? el.value : el.value.trim();
}

const tunedKey = (field) => JSON.stringify(tunedValue(field));
const tunedDue = (field) => UNSET.has(keyOf(field)) || tunedKey(field) !== tunedLoaded.get(field);
const shownTuned = () => TUNED.filter((field) => !field.hidden);

// Only a setting the store lacks is shown, opened on its starting value; with
// none to show, the fold goes too.
function drawTuned(state) {
  EMBEDDERS = state.embedding_providers;
  $("o-embedding-providers").replaceChildren(...EMBEDDERS.map((p) => choice("o-embedder", p, {
    checked: p.name === STARTING["vote_similarity.provider"],
    name: p.name,
    side: keySide(p),
    missing: !p.configured,
  })));
  for (const field of TUNED) {
    const key = keyOf(field);
    field.hidden = !(key in STARTING);
    const el = controlOf(field);
    if (!field.hidden && !el.classList.contains("choices")) el.value = String(STARTING[key]);
    tunedLoaded.set(field, tunedKey(field));
  }
  $("o-advanced").hidden = !shownTuned().length;
  $("o-preference-source").querySelector('option[value="clef"]').disabled = !state.clef_ready;
  $("o-clef-needs").hidden = !!state.clef_ready;
}

// A vote-similarity setting as the vote route takes it: the shown field, else the
// stored value, else its starting value (the switch has no field of its own).
function voteValue(key) {
  const field = shownTuned().find((f) => keyOf(f) === key);
  return field ? tunedValue(field) : VALUES?.[key] ?? STARTING[key];
}

// Marks the field a refusal names and opens the fold, so the reader sees it.
function markTuned(key) {
  const field = TUNED.find((f) => keyOf(f) === key);
  if (!field) return;
  $("o-advanced").open = true;
  mark([controlOf(field).id]);
}

function markSaved(keys, values) {
  for (const key of keys) {
    UNSET.delete(key);
    if (VALUES) VALUES[key] = values[key];
  }
  for (const field of TUNED) if (keys.includes(keyOf(field))) tunedLoaded.set(field, tunedKey(field));
}

// Three parts, each through its own route and tried on its own, as the settings
// form's Model, Digest and Pipeline categories save them: the provider and model,
// then the embedder with its switch, then the plain settings.
async function saveModel() {
  const problems = [];
  const p = chosenProvider();
  const model = $("o-model").value.trim();
  // A stored provider whose key has gone opens unpicked, which is no change.
  const llmDue = llmLoaded.provider == null
    || (!!p && (p.name !== llmLoaded.provider || model !== llmLoaded.model));
  if (llmDue && !p) {
    mark(["o-providers"]);
    problems.push(t("onboarding.pick_provider"));
  } else if (llmDue) {
    show("busy", p.name === "none" ? t("onboarding.saving") : t("onboarding.checking_provider"));
    try {
      const data = await post("/api/settings", {provider: p.name, model});
      llmLoaded = {provider: data.provider, model: data.model};
      markSaved(["llm_provider.provider", "llm_provider.model"],
        {"llm_provider.provider": data.provider, "llm_provider.model": data.model});
    } catch (err) {
      mark(err.field === "llm_provider.provider" ? ["o-providers"] : ["o-model"]);
      problems.push(err.message);
    }
  }
  const voteKeys = Object.keys(REGISTRY).filter((key) => REGISTRY[key].route === "vote");
  const voteDue = voteKeys.some((key) => UNSET.has(key))
    || shownTuned().some((field) => voteKeys.includes(keyOf(field)) && tunedDue(field));
  if (voteDue) {
    show("busy", t("onboarding.saving"));
    try {
      const data = await post("/api/settings/vote-similarity", {
        enabled: voteValue("vote_similarity.enabled"),
        provider: voteValue("vote_similarity.provider"),
        model: voteValue("vote_similarity.model"),
        max_seeds: voteValue("vote_similarity.max_seeds"),
      });
      markSaved(voteKeys, data.values);
    } catch (err) {
      markTuned(err.field);
      problems.push(err.message);
    }
  }
  const plain = shownTuned()
    .filter((field) => REGISTRY[keyOf(field)]?.route === "plain" && tunedDue(field));
  if (plain.length) {
    show("busy", t("onboarding.saving"));
    const values = Object.fromEntries(plain.map((field) => [keyOf(field), tunedValue(field)]));
    try {
      const data = await post("/api/settings/values", {values});
      markSaved(Object.keys(data.values), data.values);
    } catch (err) {
      markTuned(err.field);
      problems.push(err.message);
    }
  }
  if (problems.length) throw new Error(problems.join("\n"));
  return "";
}

// Asks the provider with one real call from this deployment and stores nothing;
// Next asks again before it saves.
async function checkModel() {
  const p = chosenProvider();
  if (!p || p.name === "none") return;
  const result = $("o-check-result");
  const say = (kind, text) => {
    result.className = kind === "err" ? "notice err" : "notice";
    if (kind === "busy") result.setAttribute("aria-busy", "true");
    else result.removeAttribute("aria-busy");
    result.textContent = text;
    result.hidden = false;
  };
  $("o-check").disabled = true;
  say("busy", t("onboarding.checking_provider"));
  try {
    const data = await post("/api/diagnostics/llm", {provider: p.name, model: $("o-model").value.trim()});
    say("ok", data.detail);
  } catch (err) {
    say("err", err.data?.detail || err.message);
  } finally {
    $("o-check").disabled = false;
  }
}

$("o-check").addEventListener("click", checkModel);
$("o-providers").addEventListener("change", updateModelHint);
$("o-model").addEventListener("input", () => { $("o-check-result").hidden = true; });

// The topic tiles, one per topic GET /api/onboarding/feeds sent, in its order,
// and the feed list's rows, one per entry, in its order; both empty when the
// server offered none.
let TOPICS = [];
let FEEDS = [];
// The feeds the reader added by address, in the order added, rows like the
// list's: each one's entry is the checked feed, with no tags and no topics.
let OWN = [];
const OWN_LEGEND = t("onboarding.your_feeds");

// The topics chosen, kept for this tab so a reload opens the step on the same
// feeds. A feed's own pick is not kept: a reload starts it unchecked, as before.
const TOPICS_KEY = "cyris-onboarding-topics";

// Past this many picked feeds the Votes step waits more than a minute before it
// deals cards: its poll fetches four feeds at a time, each given 20 seconds
// (`POLL_CONCURRENCY` and `POLL_FEED_TIMEOUT_SECONDS` in
// adapters/fetch/rss_worker_source.py), so 12 is three batches.
// grade A: the feeds screen warns, without stopping the reader, once more feeds are picked than one
// minute of polling fetches.
const SLOW_PICKS = 12;

const chosenTopics = () => TOPICS.filter((row) => row.chosen).map((row) => row.topic.id);
const pickedFeeds = () => [...FEEDS, ...OWN].filter((row) => row.box.checked);
// A row Next posts: checked, and not added already.
const isPick = (row) => row.box.checked && !row.box.disabled;

function storedTopics() {
  try {
    const ids = JSON.parse(sessionStorage.getItem(TOPICS_KEY) || "[]");
    return new Set(Array.isArray(ids) ? ids : []);
  } catch {
    return new Set();
  }
}

// A checklist row, as the feed list's rows all are: a checkbox, the name, and
// the label role on the right.
function checklistRow(name) {
  const label = document.createElement("label");
  label.className = "choice";
  const box = document.createElement("input");
  box.type = "checkbox";
  const title = document.createElement("span");
  title.className = "name";
  title.textContent = name;
  const side = document.createElement("span");
  side.className = "label";
  label.append(box, title, side);
  return {label, box, side};
}

function checklist(legend, rows) {
  const set = document.createElement("fieldset");
  set.className = "sources-check";
  const head = document.createElement("legend");
  head.className = "label";
  head.textContent = legend;
  set.append(head, ...rows.map((row) => row.label));
  return set;
}

// A topic's toggle tile: one press chooses it, the next unchooses it.
function topicTile(topic, count) {
  const tile = document.createElement("button");
  tile.type = "button";
  tile.className = "tile";
  const name = document.createElement("span");
  name.className = "name";
  name.textContent = topic.label;
  const side = document.createElement("span");
  side.className = "label";
  side.textContent = t("onboarding.feed_count", {count});
  tile.append(name, side);
  return tile;
}

function setChosen(row, chosen) {
  row.chosen = chosen;
  row.tile.setAttribute("aria-pressed", String(chosen));
}

// Where a picked feed goes once none of its topics is chosen: it stays checked
// and shown, so Next never sends a feed the reader can no longer see.
const KEPT = t("onboarding.kept");

// The chosen topics' feeds, one checklist per topic in the topic list's order.
// A feed goes under the first of its own topics that is chosen, so one in two
// chosen topics shows once; a picked feed in none of them goes under KEPT,
// first, rather than vanish with its pick.
function drawFeeds() {
  const chosen = chosenTopics();
  const groups = new Map(chosen.map((id) => [id, []]));
  const kept = [];
  for (const row of FEEDS) {
    const home = row.entry.topics.find((id) => groups.has(id));
    if (home) groups.get(home).push(row);
    else if (row.box.checked) kept.push(row);
  }
  const sets = kept.length ? [checklist(KEPT, kept)] : [];
  for (const row of TOPICS) {
    const rows = groups.get(row.topic.id);
    if (rows && rows.length) sets.push(checklist(row.topic.label, rows));
  }
  $("o-feeds").replaceChildren(...sets);
  $("o-feeds").hidden = !sets.length;
  $("o-feeds-hint").hidden = chosen.length > 0;
  drawPicked();
  drawScreen();
}

// The most RSS feeds the deployment reads, as GET /api/onboarding/feeds answers
// on the hosted edition; no cap elsewhere.
let MAX_SOURCES = Infinity;

// The feeds that count toward the cap before Next: those held, a stopped one and the
// newsletters left out, and those this page added since it read them.
function heldCount() {
  const held = (heldList ?? []).filter((source) => source.type === "rss" && source.review !== "declined");
  const urls = new Set(held.map((source) => addressKey(source.url)));
  const added = [...FEEDS, ...OWN].filter((row) =>
    row.state === "added" && !urls.has(addressKey(row.entry.url))
      && !held.some((source) => source.name === row.entry.name));
  return held.length + added.length;
}

const atCap = () => heldCount() + pickedFeeds().filter((row) => row.state !== "added").length >= MAX_SOURCES;

// How many feeds Next sends, and past SLOW_PICKS on an edition with the Votes step, how long that
// step waits for them, which only warns. At the cap, every other feed's checkbox is disabled.
function drawPicked() {
  const full = atCap();
  for (const row of [...FEEDS, ...OWN]) {
    row.box.disabled = row.state === "added" || (full && !row.box.checked);
    row.label.classList.toggle("unavailable", row.box.disabled);
  }
  const count = pickedFeeds().filter((row) => !(AGENT && row.box.disabled)).length;
  const lines = [t("onboarding.picked", {count})];
  if (STEPS.includes("votes") && count > SLOW_PICKS) lines.push(t("onboarding.picked_slow", {slow: SLOW_PICKS}));
  if (full) lines.push(t("onboarding.picked_full", {max: MAX_SOURCES}));
  $("o-picked").textContent = lines.join(" ");
}

// The sources step's two screens, by the hash: its topics, then their feeds; on the hosted
// edition, the choice of ways before them and the sources held, to confirm, after.
const onWays = () => !!AGENT && ["sources", IMPORT_DIALOGS[0]].includes(location.hash.slice(1));
const onFeeds = () => location.hash.slice(1) === FEEDS_SCREEN;
const onConfirm = () => !!AGENT && location.hash.slice(1) === CONFIRM_SCREEN;

// Shows the screen the hash names, once the list is drawn. Next on the topics
// screen never waits for a topic: the feeds screen also holds the reader's own
// feed, which needs none.
function drawScreen() {
  if (stepOf() !== "sources" || !(AGENT || TOPICS.length)) return;
  const ways = onWays();
  const confirming = onConfirm();
  const screen = ways ? "ways" : confirming ? "confirm" : onFeeds() ? "feeds" : "topics";
  document.querySelectorAll('.step[data-step="sources"] [data-screen]').forEach((el) => {
    el.hidden = el.dataset.screen !== screen || !(ways || confirming || TOPICS.length);
  });
  if (!AGENT) return;
  $("o-sources-heading").textContent = confirming ? t("onboarding.agent_confirm_heading") : t("onboarding.sources_heading");
  $("o-next").hidden = ways;
  if ($("o-feeds-loading")) $("o-feeds-loading").hidden = ways || confirming;
  $("o-feeds-had").hidden = ways || confirming || !listClosed;
}

// The confirm screen's rows, by source name; a choice not saved yet stays through a Back and Next.
let LANES = new Map();
let lanesRead = 0;

function saveConfirmed() {
  // A read still out would undo the choices being saved.
  lanesRead += 1;
  return saveLanes([...LANES.values()], {post, expired: SESSION_EXPIRED, dropped(name) {
    LANES.get(name)?.row.remove();
    LANES.delete(name);
  }});
}

// With no feed held there is nothing to confirm.
async function loadLanes() {
  const mine = (lanesRead += 1);
  const current = () => mine === lanesRead && onConfirm();
  $("o-lanes-loading").hidden = !$("o-lanes").hidden;
  try {
    const feeds = (await readSources(SESSION_EXPIRED)).filter((source) => source.type === "rss");
    if (!current()) return;
    if (!feeds.length) {
      location.replace(`#${STEPS[STEPS.indexOf("sources") + 1]}`);
      return;
    }
    LANES = new Map(feeds.map((source) => {
      const row = LANES.get(source.name) ?? sourceRow(source);
      row.held(source.lane);
      return [source.name, row];
    }));
    $("o-lanes").replaceChildren(...[...LANES.values()].map(({row}) => row));
    $("o-lanes").hidden = false;
  } catch (err) {
    if (current()) show("err", err === SESSION_EXPIRED ? err.message : t("onboarding.lanes_unread"));
  } finally {
    if (mine === lanesRead) $("o-lanes-loading").hidden = true;
  }
}

// The names the sources table held when last read, on the hosted edition; null until it is.
let HELD = null;
let heldList = null;
// Whether a read found the table changed since the page drew what it made of it.
let heldChanged = false;

// Each listed feed the table holds shows as added, so Next never posts it again, and one no longer
// held may be picked again.
function showHeld(listed) {
  const names = new Set(listed.map((source) => source.name));
  const urls = new Set(listed.map((source) => source.url));
  if (HELD && (HELD.size !== names.size || [...names].some((name) => !HELD.has(name)))) {
    heldChanged = true;
    dealAgain();
  }
  HELD = names;
  heldList = listed;
  const moved = FEEDS.filter((row) =>
    (names.has(row.entry.name) || urls.has(row.entry.url)) !== (row.state === "added"));
  for (const row of moved) {
    row.box.checked = row.state !== "added";
    setState(row, row.box.checked ? "added" : "");
  }
  if (moved.length) drawFeeds();
  else drawPicked();
}

// A row's state, "added", "not_added" or "", shown by its name on its right before
// its tags. An added feed's checkbox is disabled, and that is what keeps a retry
// from sending it again.
const STATE_NAMES = {added: t("onboarding.state_added"), not_added: t("onboarding.state_not_added")};

function setState(row, state) {
  row.state = state;
  row.side.textContent = [STATE_NAMES[state], ...row.entry.tags].filter(Boolean).join(" · ");
  const added = state === "added";
  row.box.disabled = added;
  row.label.classList.toggle("unavailable", added);
  if (state === "not_added") row.box.setAttribute("aria-invalid", "true");
  else row.box.removeAttribute("aria-invalid");
}

// Whether the server offered no list.
let listClosed = false;

// The loading line goes only once the step is drawn, so a list that fails to
// draw leaves it in place for the reason.
function renderFeeds(data) {
  if (!data.feeds.length) {
    $("o-feeds-loading").remove();
    document.querySelectorAll('.step[data-step="sources"] [data-screen]').forEach((el) => {
      el.hidden = true;
    });
    $("o-feeds-had").hidden = false;
    listClosed = true;
    drawScreen();
    return;
  }
  MAX_SOURCES = data.max_sources ?? Infinity;
  FEEDS = data.feeds.map((entry) => {
    // The list's own grouping is not a source's field: the body posted is the rest.
    const {topics, ...source} = entry;
    // The entry's own name and tags, as the list holds them.
    const row = {entry, source, ...checklistRow(entry.name)};
    row.box.addEventListener("change", () => {
      if (row.state === "not_added") setState(row, "");
      // An unchecked feed none of whose topics is chosen leaves the list.
      if (!row.box.checked && !topics.some((id) => chosenTopics().includes(id))) drawFeeds();
      else drawPicked();
    });
    setState(row, "");
    return row;
  });
  const stored = storedTopics();
  TOPICS = data.topics.map((topic) => {
    const count = FEEDS.filter((row) => row.entry.topics.includes(topic.id)).length;
    const row = {topic, tile: topicTile(topic, count)};
    setChosen(row, stored.has(topic.id));
    row.tile.addEventListener("click", () => {
      setChosen(row, !row.chosen);
      // Kept only for a reload: storage the browser refuses must not stop the redraw.
      try {
        sessionStorage.setItem(TOPICS_KEY, JSON.stringify(chosenTopics()));
      } catch {}
      drawFeeds();
    });
    return row;
  });
  $("o-topics").append(...TOPICS.map((row) => row.tile));
  drawFeeds();
  $("o-feeds-loading").remove();
  // Only now are the cap and the listed feeds known, which an import is planned against.
  $("o-own-import").disabled = false;
  if (AGENT) $("o-way-import").hidden = false;
}

// The reader's own feeds, under the list's: none until one is added.
function drawOwn() {
  $("o-own").replaceChildren(...(OWN.length ? [checklist(OWN_LEGEND, OWN)] : []));
  drawPicked();
  drawScreen();
}

// The add field's own notice, beside its button, as the step's is beside Next.
function showOwn(kind, text) {
  const el = $("o-own-result");
  el.className = kind === "err" ? "notice err" : "notice";
  if (kind === "busy") el.setAttribute("aria-busy", "true");
  else el.removeAttribute("aria-busy");
  el.textContent = text;
  el.hidden = false;
}

// A checked feed, as a row of the list: checked, since the reader asked for it,
// and posted as a source with its name and address, no tags and the default lane.
function ownRow({name, url}) {
  const entry = {name, url, tags: [], topics: []};
  const row = {entry, source: {name, url, tags: []}, ...checklistRow(name)};
  row.box.checked = true;
  row.box.addEventListener("change", () => {
    if (row.state === "not_added") setState(row, "");
    drawPicked();
  });
  setState(row, "");
  return row;
}

// The two ways to add a feed of one's own are shut while either is out, so Next waits for one
// promise, and neither plans against rows the other is still adding.
function lockOwn(on) {
  $("o-own-add").disabled = on;
  $("o-own-import").disabled = on || !FEEDS.length;
  // The hosted ways' third way imports too.
  if (AGENT) $("o-way-import").disabled = on;
}

// Checks the address, then lists the feed under Your feeds. A feed already
// listed is not added twice: a row of the list is checked instead, under its
// topic or with the picks kept outside them.
async function addOwnFeed() {
  const input = $("o-own-url");
  const url = input.value.trim();
  unmark(["o-own-url"]);
  if (!url) {
    mark(["o-own-url"]);
    showOwn("err", t("onboarding.paste_first"));
    return;
  }
  if (atCap()) {
    showOwn("err", t("onboarding.picked_full", {max: MAX_SOURCES}));
    return;
  }
  const rows = [...FEEDS, ...OWN];
  lockOwn(true);
  showOwn("busy", t("onboarding.checking_url", {url}));
  try {
    const data = await post("/api/onboarding/feed-check", {
      url,
      taken: rows.map((row) => ({name: row.entry.name, url: row.entry.url ?? ""})),
    });
    OWN.push(ownRow(data));
    drawOwn();
    input.value = "";
    showOwn("ok", t("onboarding.own_added", {name: data.name}));
  } catch (err) {
    const listed = rows.find((row) => row.entry.name === err.data?.name);
    if (listed) {
      listed.box.checked = true;
      drawFeeds();
      drawOwn();
      input.value = "";
      showOwn("ok", t("onboarding.own_listed", {name: listed.entry.name}));
      return;
    }
    mark(["o-own-url"]);
    showOwn("err", err.message);
  } finally {
    lockOwn(false);
  }
}

// `name`, or with the first number that makes it none of `taken`, which it then joins: names are
// compared without case.
function freeName(name, taken) {
  let free = name;
  for (let n = 2; taken.has(free.toLowerCase()); n++) free = `${name} (${n})`;
  taken.add(free.toLowerCase());
  return free;
}

// Each feed of an OPML file becomes one of the reader's own, but one whose address the sources
// table or a row of the page already has: an unchecked listed row is checked instead, and an own
// row is left as it is. No feed is fetched here; Next posts them with the picks. A name a row or a
// held source has takes a number, since a save under a held name would rewrite that source.
function addFeeds(feeds) {
  const held = heldList ?? [];
  const seen = new Set([...held.filter((source) => source.url).map((source) => source.url),
    ...OWN.map((row) => row.entry.url)].map(addressKey));
  const listedRows = new Map(FEEDS.map((row) => [addressKey(row.entry.url), row]));
  const names = new Set([...[...FEEDS, ...OWN].map((row) => row.entry.name), ...held.map((source) => source.name)]
    .map((name) => name.toLowerCase()));
  // Addresses the cap left out: one the file names again is still not on the page.
  const out = new Set();
  let added = 0, listed = 0, left = 0;
  for (const {name, url} of feeds) {
    const address = addressKey(url);
    const row = listedRows.get(address);
    if (out.has(address)) {
      left += 1;
    } else if (seen.has(address) || row?.box.checked) {
      listed += 1;
    } else if (atCap()) {
      left += 1;
      out.add(address);
    } else if (row) {
      row.box.checked = true;
      listed += 1;
    } else {
      OWN.push(ownRow({name: freeName(name, names), url}));
      added += 1;
    }
    seen.add(address);
  }
  drawFeeds();
  drawOwn();
  const lines = [t("onboarding.import_added", {count: added})];
  if (listed) lines.push(t("onboarding.import_listed", {count: listed}));
  if (left) lines.push(t("onboarding.import_left_out", {count: left, max: MAX_SOURCES}));
  showOwn("ok", lines.join("\n"));
}

async function importOpml(file) {
  unmark(["o-own-url"]);
  lockOwn(true);
  showOwn("busy", t("settings.import_reading"));
  // A disabled button drops its focus to the body.
  $("o-own-result").focus();
  try {
    const feeds = await readFeeds(file);
    if (!feeds?.length) {
      showOwn("err", feeds ? t("settings.import_no_feeds") : t("settings.import_not_xml"));
      return;
    }
    // A hosted page whose first read of the table failed reads it now: without it, a feed could
    // be saved under a held source's name and overwrite it.
    if (AGENT && !heldList) {
      try {
        showHeld(await readSources(SESSION_EXPIRED));
      } catch (err) {
        showOwn("err", err === SESSION_EXPIRED ? err.message
          : t("settings.load_sources_failed", {error: String(err)}));
        return;
      }
    }
    addFeeds(feeds);
  } finally {
    lockOwn(false);
    if (document.activeElement === $("o-own-result")) $("o-own-import").focus();
  }
}

// Next waits for a check or a file still out, so what it adds is among the picks it saves.
let checking = Promise.resolve();
function startCheck() {
  checking = addOwnFeed();
}

$("o-own-import").addEventListener("click", () => $("o-own-file").click());
$("o-own-file").addEventListener("change", () => {
  const [file] = $("o-own-file").files;
  // The same file picked again is a change again.
  $("o-own-file").value = "";
  if (!file) return;
  // Picked from the hosted ways: the import runs on the feeds screen, drawn before it takes
  // the focus.
  if (onWays()) {
    location.hash = FEEDS_SCREEN;
    route();
  }
  checking = importOpml(file);
});

$("o-own-add").addEventListener("click", startCheck);
$("o-own-url").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !$("o-own-add").disabled) startCheck();
});
$("o-own-url").addEventListener("input", () => unmark(["o-own-url"]));

// The table as it is now; a read that gets no answer is worded as `post` words one.
async function tableNow() {
  try {
    return await readSources(SESSION_EXPIRED);
  } catch (err) {
    if (err.name === "Error") throw err;
    throw new Error(t("onboarding.unreachable", {reason: err.message}));
  }
}

// Holds the reader's own picks against the table: one whose address it has is there already, and
// one whose name it has takes a number, since the save would rewrite that source.
function settleOwn(table) {
  const addresses = new Set(table.filter((source) => source.url).map((source) => addressKey(source.url)));
  const held = new Set(table.map((source) => source.name.toLowerCase()));
  const names = new Set([...held, ...[...FEEDS, ...OWN].map((row) => row.entry.name.toLowerCase())]);
  for (const row of OWN.filter(isPick)) {
    if (addresses.has(addressKey(row.entry.url))) {
      setState(row, "added");
    } else if (held.has(row.entry.name.toLowerCase())) {
      const name = freeName(row.entry.name, names);
      row.entry.name = row.source.name = name;
      row.label.querySelector(".name").textContent = name;
    }
  }
  drawPicked();
}

// One POST /api/sources per picked feed, each body the entry as listed less its
// topics, so the source stored is the list's own, tags and lane included; an own
// feed's body is its name and address. A feed
// already added is not sent again: Next after a partial failure retries only the
// ones that failed. Every picked feed is on the page, so none is sent unseen.
// The table is read again before any is sent: the reader's AI tool, or any other request, may
// have added to it since the page last read it.
async function saveSources() {
  await checking;
  if (![...FEEDS, ...OWN].some(isPick)) return "";
  const table = await tableNow();
  showHeld(table);
  settleOwn(table);
  const picked = [...FEEDS, ...OWN].filter(isPick);
  const added = [], failed = [];
  for (const [index, row] of picked.entries()) {
    show("busy", t("onboarding.adding", {name: row.entry.name, index: index + 1, total: picked.length}));
    try {
      await post("/api/sources", row.source);
      setState(row, "added");
      added.push(row.entry.name);
      HELD?.add(row.source.name);
      AGENT?.addedByHand(row.source.name);
    } catch (err) {
      setState(row, "not_added");
      failed.push(t("onboarding.feed_refused", {name: row.entry.name, reason: err.message}));
      // A lapsed sign-in fails every feed after it the same way.
      if (err === SESSION_EXPIRED) break;
    }
  }
  if (failed.length) {
    throw new Error([
      t("onboarding.added_some", {added: added.length, picked: picked.length, failed: failed.length}),
      ...failed,
      t("onboarding.added_some_next"),
    ].join("\n"));
  }
  // The cards were dealt from the feeds there were; these are new.
  if (added.length) dealAgain();
  return "";
}

// The vote cards, one per card POST /api/onboarding/cards dealt, in its order.
// A card's `vote` is "up", "down" or null, the untouched card; `recorded` is
// set once the server has written its vote, and the card no longer changes.
let CARDS = [];
// Whether the cards on the page are dealt from the feeds the table holds now;
// a sources save that adds a feed clears it, and the next visit deals again.
let cardsDealt = false;
let dealing = false;
// Whether the feeds changed while a deal was out, which then answers for the old ones.
let dealStale = false;

function dealAgain() {
  cardsDealt = false;
  dealStale = dealing;
}

const VOTE_WORDS = {up: t("onboarding.vote_up"), down: t("onboarding.vote_down")};

function setVote(card, vote) {
  card.vote = vote;
  for (const [value, button] of Object.entries(card.buttons)) {
    button.setAttribute("aria-pressed", String(value === vote));
  }
}

// A recorded card shows what was written in place of its buttons, which would
// otherwise offer to change a vote that is already stamped as the reader's.
function setRecorded(card) {
  card.recorded = true;
  card.seg.hidden = true;
  card.state.textContent = t("onboarding.recorded", {vote: VOTE_WORDS[card.vote]});
  card.state.hidden = false;
}

// A card whose article left its feed before Next: nothing to record it on, so
// it is not sent again.
function setGone(card) {
  card.gone = true;
  card.seg.hidden = true;
  card.state.textContent = t("onboarding.gone");
  card.state.hidden = false;
}

function cardRow(card) {
  const row = document.createElement("div");
  row.className = "list-row vote-card";
  const source = document.createElement("span");
  source.className = "label";
  source.textContent = card.source;
  // The feed's own words, in the feed's own language.
  const title = document.createElement("a");
  title.className = "title";
  title.lang = "";
  title.textContent = card.title || card.url;
  // A feed decides this URL, so only a web address becomes a link.
  if (/^https?:\/\//i.test(card.url)) {
    title.href = card.url;
    title.target = "_blank";
    title.rel = "noopener";
  }
  row.append(source, title);
  if (card.excerpt) {
    const text = document.createElement("p");
    text.className = "small";
    text.lang = "";
    text.textContent = card.excerpt;
    row.append(text);
  }
  const seg = document.createElement("div");
  seg.className = "seg";
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-label", t("onboarding.vote_on", {title: card.title || card.url}));
  const state = document.createElement("span");
  state.className = "label";
  state.hidden = true;
  const entry = {card, row, seg, state, buttons: {}, vote: null, recorded: false};
  for (const [vote, word] of Object.entries(VOTE_WORDS)) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.vote = vote;
    button.textContent = word;
    // A second press on the pressed answer takes it back: the card is untouched again.
    button.addEventListener("click", () => setVote(entry, entry.vote === vote ? null : vote));
    entry.buttons[vote] = button;
    seg.append(button);
  }
  setVote(entry, null);
  row.append(seg, state);
  return entry;
}

// Each source the read found nothing for, named, and why the poll before it
// failed when it did: both say why a feed the reader picked shows no card.
function renderCards(data) {
  CARDS = data.cards.map(cardRow);
  $("o-cards").replaceChildren(...CARDS.map((card) => card.row));
  $("o-cards").hidden = !CARDS.length;
  const problems = [];
  if (data.empty.length) {
    problems.push(t("onboarding.cards_empty",
      {count: data.empty.length, names: listOf(data.empty)}));
  }
  if (data.poll_error) {
    problems.push(t("onboarding.cards_poll_failed", {reason: data.poll_error}));
  }
  $("o-cards-empty").textContent = problems.join("\n");
  $("o-cards-empty").hidden = !problems.length;
  let none = "";
  if (!data.sources) {
    none = t("onboarding.cards_no_sources");
  } else if (!CARDS.length) {
    none = t("onboarding.cards_none");
  }
  $("o-cards-none").textContent = none;
  $("o-cards-none").hidden = !none;
}

// Deals once per set of feeds: a reload or a visit after new feeds deals
// again, a Back and Next over the same feeds keeps the marks made.
async function loadCards() {
  if (cardsDealt || dealing) return;
  dealing = true;
  const loading = $("o-cards-loading");
  loading.textContent = t("onboarding.fetching_cards");
  loading.setAttribute("aria-busy", "true");
  loading.hidden = false;
  try {
    renderCards(await post("/api/onboarding/cards", {}));
    cardsDealt = true;
    loading.hidden = true;
  } catch (err) {
    loading.removeAttribute("aria-busy");
    loading.textContent = t("onboarding.cards_failed", {reason: err.message});
  } finally {
    dealing = false;
    if (dealStale) {
      dealStale = cardsDealt = false;
      if (stepOf() === "votes") loadCards();
    }
  }
}

// The marked cards not yet written. A card left alone is not sent, and nothing
// marked is a Next that writes nothing, as a Skip is.
async function saveVotes() {
  const marked = CARDS.filter((card) => card.vote && !card.recorded && !card.gone);
  if (!marked.length) return "";
  show("busy", t("onboarding.recording", {count: marked.length}));
  const data = await post("/api/onboarding/votes", {
    votes: marked.map((card) => ({url: card.card.url, vote: card.vote})),
  });
  const gone = new Set(data.missing);
  marked.forEach((card) => (gone.has(card.card.url) ? setGone : setRecorded)(card));
  // Only what went wrong is reported: a recorded vote shows on its own card.
  return gone.size ? t("onboarding.votes_gone", {count: gone.size}) : "";
}

// The first-issue step's state: "loading" while the route is read, "ready" with
// a run to start, "closed" with none to start, then "running", "done" or "failed".
let issueState = "loading";
// The route's last answer, and the run this page started while it is out.
let ISSUE = null;
let running = null;
// Redraws the step's notice, which a step change clears. A state with no notice
// of its own leaves the one shown, such as the result of the step before.
let issueNotice = () => {};

// One read every few seconds while a run is out: the run takes minutes.
const POLL_MS = 5000;
// The run container's own cap (RUN_SLEEP_AFTER in workers/app/src/index.js):
// a run with no row by then is not coming.
const RUN_WAIT_MS = 15 * 60 * 1000;
// The run this tab started, kept so a reload goes on waiting for it rather than
// offering to start a second one.
const RUNNING_KEY = "cyris-onboarding-first-issue";

// What each way a run can end, other than with its issue published, tells the reader.
const RUN_ENDS = {
  publish_failed: t("onboarding.run_publish_failed"),
  no_articles: t("onboarding.run_no_articles"),
  no_pending: t("onboarding.run_no_pending"),
  error: t("onboarding.run_error"),
};

function drawIssueNav() {
  if (stepOf() !== STEPS[STEPS.length - 1]) return;
  const open = ["loading", "ready"].includes(issueState);
  $("o-back").hidden = issueState === "running";
  $("o-skip").hidden = !open;
  $("o-start").hidden = !["ready", "failed"].includes(issueState);
  $("o-start").textContent = issueState === "failed" ? t("onboarding.try_again") : t("onboarding.start");
  $("o-finish").hidden = open;
}

function setIssue(state, notice = () => {}) {
  issueState = state;
  issueNotice = notice;
  drawIssueNav();
  if (stepOf() === STEPS[STEPS.length - 1]) issueNotice();
}

function plan(text) {
  $("o-issue-plan").textContent = text;
  $("o-issue-plan").hidden = !text;
}

// A link the run's own answer names, so only a web address becomes one; its text
// is the message's.
function link(href) {
  const a = document.createElement("a");
  if (/^https?:\/\//i.test(href)) a.href = href;
  return a;
}

async function getJson(url) {
  let res;
  try {
    res = await fetch(url);
  } catch (err) {
    throw new Error(t("onboarding.unreachable", {reason: err.message}));
  }
  if (res.status === 401) throw SESSION_EXPIRED;
  const data = await res.json().catch(() => ({}));
  if (data.ok) return data;
  throw new Error(data.code ? t(`first_issue_error.${data.code}`)
    : data.error || t("onboarding.no_reason_reload", {status: String(res.status)}));
}

// Says what Start would do with the route's answer, and whether there is a run
// to start. A retry may replace the issue its own failed run stored.
function planIssue(data, retry) {
  if (!data.sources) {
    plan(t("onboarding.plan_no_sources"));
    return false;
  }
  if (data.published && !retry) {
    plan(t("onboarding.plan_published", {date: data.date}));
    return false;
  }
  if (data.date !== data.today) {
    // Today's two hours are both still to come, and each would replace an
    // issue dated today, so the first one is dated yesterday.
    plan(t("onboarding.plan_yesterday", {hours: listOf(data.hours), timezone: data.timezone}));
    return true;
  }
  plan(t("onboarding.plan_today"));
  return true;
}

// Vote similarity, without which no vote changes an issue, is turned on once
// there is a source to build from, whether or not a card was voted on: the votes
// cast on the issues to come count only with it on. It is not the reader's
// choice (docs/milestones/cold-start-onboarding.md at d5101627), so no Skip keeps it off,
// and a refusal leaves Start in reach. A refused save is tried again by the
// next visit or Start.
let voteSimilarity = null;

async function turnOnVoteSimilarity() {
  await SETTINGS_LOADED;
  if (!VALUES) throw new Error(t("onboarding.settings_not_loaded"));
  if (VALUES["vote_similarity.enabled"] === true) return;
  // The embedder this deployment already names, else the one the model step
  // opens on: which model it embeds with is the deployer's choice, under Model
  // in Settings or the model step's fold, and this step leaves it.
  const stored = (key) => VALUES[key] ?? STARTING[key];
  const data = await post("/api/settings/vote-similarity", {
    enabled: true,
    provider: stored("vote_similarity.provider"),
    model: stored("vote_similarity.model") ?? "",
    max_seeds: stored("vote_similarity.max_seeds"),
  });
  Object.assign(VALUES, data.values);
}

function voteSimilarityOn() {
  const line = $("o-vote-similarity");
  voteSimilarity ??= turnOnVoteSimilarity().then(
    () => { line.hidden = true; },
    (err) => {
      voteSimilarity = null;
      line.textContent = t("onboarding.vote_similarity_off", {reason: err.message});
      line.hidden = false;
    });
  return voteSimilarity;
}

// Read on every visit to the step, so the plan is the one for the time it is
// started at; a run already out is waited on instead.
async function loadIssue() {
  if (["running", "done", "failed"].includes(issueState)) return setIssue(issueState, issueNotice);
  setIssue("loading");
  $("o-issue-loading").hidden = false;
  let data;
  try {
    data = await getJson("/api/onboarding/first-issue");
  } catch (err) {
    plan("");
    return setIssue("closed", () => show("err", err.message));
  } finally {
    $("o-issue-loading").hidden = true;
  }
  ISSUE = data;
  if (data.sources) voteSimilarityOn();
  const saved = JSON.parse(sessionStorage.getItem(RUNNING_KEY) || "null");
  if (saved && Date.now() - saved.started < RUN_WAIT_MS) {
    plan(t("onboarding.plan_started"));
    return waitForRun(saved);
  }
  setIssue(planIssue(data, false) ? "ready" : "closed");
}

// The app Worker's own manual run: it answers once the run container is starting.
// The date goes with it, so a run that ends after midnight keeps its key.
async function startRun(period, date) {
  let res;
  try {
    const query = `period=${encodeURIComponent(period)}&date=${encodeURIComponent(date)}`;
    res = await fetch(`/run?${query}`, {
      method: "POST",
      headers: {...(FORM_TOKEN ? {"X-Cyris-Form-Token": FORM_TOKEN} : {})},
    });
  } catch (err) {
    throw new Error(t("onboarding.unreachable", {reason: err.message}));
  }
  if (res.status === 401) throw SESSION_EXPIRED;
  const data = await res.json().catch(() => ({}));
  if (res.ok && data.started) return data;
  if (data.code) throw new Error(t(`first_issue_error.${data.code}`));
  const reason = data.error || t("onboarding.answered", {status: String(res.status)});
  throw Object.assign(new Error(t("onboarding.run_not_started", {reason})), {reason});
}

function failIssue(text) {
  sessionStorage.removeItem(RUNNING_KEY);
  running = null;
  setIssue("failed", () => show("err", [
    text,
    t("onboarding.run_failed_next"),
  ].join("\n")));
}

// The plan is read again first: the period is the one for the time the run
// starts at, and the run is told from earlier ones by its row's id, which only grows.
async function startIssue() {
  const retry = issueState === "failed";
  $("o-start").disabled = true;
  show("busy", t("onboarding.starting_run"));
  try {
    ISSUE = await getJson("/api/onboarding/first-issue");
    if (!planIssue(ISSUE, retry)) {
      hideNotice();
      setIssue("closed");
      return;
    }
    await voteSimilarityOn();
    await startRun(ISSUE.period, ISSUE.date);
  } catch (err) {
    failIssue(err.message);
    return;
  } finally {
    $("o-start").disabled = false;
  }
  const run = {
    date: ISSUE.date, period: ISSUE.period, after: ISSUE.run?.id ?? 0, started: Date.now(),
  };
  sessionStorage.setItem(RUNNING_KEY, JSON.stringify(run));
  waitForRun(run);
}

function elapsed(since) {
  const seconds = Math.floor((Date.now() - since) / 1000);
  return t("onboarding.elapsed",
    {minutes: Math.floor(seconds / 60), seconds: String(seconds % 60).padStart(2, "0")});
}

async function waitForRun(run) {
  running = run;
  const busy = () => show("busy", t("onboarding.building", {elapsed: elapsed(run.started)}));
  setIssue("running", busy);
  while (running === run) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    if (running !== run) return;
    let data;
    try {
      data = await getJson("/api/onboarding/first-issue");
    } catch (err) {
      // A missed read is read again; the run goes on regardless.
      if (err !== SESSION_EXPIRED) continue;
      return failIssue(err.message);
    }
    const row = data.run;
    if (row && row.id > run.after && row.period === run.period) return endIssue(row, run);
    if (Date.now() - run.started > RUN_WAIT_MS) {
      return failIssue(t("onboarding.run_timed_out", {minutes: RUN_WAIT_MS / 60000}));
    }
    if (stepOf() === STEPS[STEPS.length - 1]) busy();
  }
}

function endIssue(row, run) {
  sessionStorage.removeItem(RUNNING_KEY);
  running = null;
  if (row.status !== "ok") {
    const why = [RUN_ENDS[row.status] || t("onboarding.run_ended_as", {status: row.status})];
    if (row.error) why.push(row.error);
    if (row.failed_sources.length) {
      why.push(t("onboarding.fetch_failed_for", {sources: listOf(row.failed_sources)}));
    }
    return failIssue(why.join(" "));
  }
  setIssue("done", () => {
    if (!row.digest_url) {
      show("ok", t("onboarding.issue_built"));
      return;
    }
    show("ok", "");
    $("o-result").replaceChildren(t("onboarding.issue_published", {}, {
      read: link(row.digest_url),
      archive: link(new URL("/", row.digest_url).href),
    }));
  });
}

const SAVES = {
  basics: saveBasics,
  sources: saveSources,
  votes: saveVotes,
  notify: saveNotify,
  model: saveModel,
};

// What Skip saves on a step: nothing, except that leaving Notifications turns
// off what was never set, so the run is not stopped by it.
const SKIPS = {
  notify: notifyOffWhereUnset,
};

// Only ever called from a step that has one after it: the last step shows
// its own Start and Finish in Next's place, and its Skip leaves.
function advance() {
  const index = STEPS.indexOf(stepOf());
  if (relanguage) return reloadOn(STEPS[index + 1]);
  location.hash = STEPS[index + 1];
}

// The page again, opened on `step`: the server words it in the language just saved.
function reloadOn(step) {
  try {
    if (pending) sessionStorage.setItem(PENDING_KEY, pending);
  } catch {}
  history.pushState(null, "", `#${step}`);
  location.reload();
}

const moving = (on) => {
  ["o-back", "o-skip", "o-next"].forEach((id) => { $(id).disabled = on; });
};

$("o-next").addEventListener("click", async () => {
  const confirming = onConfirm();
  // The topics screen saves nothing: its Next opens the chosen topics' feeds.
  if (stepOf() === "sources" && TOPICS.length && !onFeeds() && !confirming) {
    location.hash = FEEDS_SCREEN;
    return;
  }
  // The confirm screen's Next, on a list not read yet, reads it.
  if (confirming && $("o-lanes").hidden) {
    hideNotice();
    loadLanes();
    return;
  }
  const save = confirming ? saveConfirmed : SAVES[stepOf()];
  if (!save) return advance();
  moving(true);
  unmark(FIELDS);
  show("busy", t("onboarding.saving"));
  try {
    pending = await save();
    moving(false);
    hideNotice();
    if (AGENT && TOPICS.length && onFeeds()) {
      focusStep = true;
      location.hash = CONFIRM_SCREEN;
    } else {
      advance();
    }
  } catch (err) {
    moving(false);
    drawScreen();
    show("err", err.message);
  }
});

$("o-skip").addEventListener("click", async () => {
  unmark(FIELDS);
  // Skipping the last step leaves through Finish itself, starting nothing; on the hosted edition,
  // to the page that says when the first issue comes.
  if (stepOf() === STEPS[STEPS.length - 1]) {
    if (FIRST) location.hash = LATER;
    else $("o-finish").click();
    return;
  }
  const skip = SKIPS[stepOf()];
  if (skip) {
    moving(true);
    show("busy", t("onboarding.saving"));
    try {
      pending = await skip();
    } catch (err) {
      moving(false);
      show("err", err.message);
      return;
    }
    moving(false);
    hideNotice();
  }
  advance();
});

if (!$("o-wait")) $("o-start").addEventListener("click", startIssue);

$("o-back").addEventListener("click", () => {
  unmark(FIELDS);
  if (onConfirm()) {
    location.hash = FEEDS_SCREEN;
    return;
  }
  // The feeds screen's Back returns to the topics, every check kept, and the hosted topics
  // screen's to the choice of ways.
  if (onFeeds()) {
    location.hash = AGENT ? TOPICS_SCREEN : "sources";
    return;
  }
  if (location.hash.slice(1) === TOPICS_SCREEN && AGENT) {
    location.hash = "sources";
    return;
  }
  const index = STEPS.indexOf(stepOf());
  if (index > 0) location.hash = STEPS[index - 1];
});

for (const id of FIELDS) {
  $(id).addEventListener("input", () => unmark([id]));
}

// The output languages, each stored as its BCP 47 tag and shown by the name
// languages.json gives it, in that file's order. A stored tag the list lacks is
// still a language the model is told to write in, so it stays an option of its
// own, shown as the tag, and Next over the untouched field stores nothing.
function fillLanguages(select, languages, stored) {
  const options = languages.map(({tag, name}) => new Option(name, tag));
  if (stored != null && !languages.some(({tag}) => tag === stored)) {
    options.push(new Option(stored, stored));
  }
  select.replaceChildren(...options);
}

// The zone this browser reads its own clock in, or "" when it will not say.
function browserZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

// Every zone this browser knows, UTC, which some leave out, and the stored zone
// and this browser's own when the list lacks them.
function fillTimezones(select, stored) {
  const known = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  const zones = new Set([...known, "UTC", stored, browserZone()].filter(Boolean));
  select.replaceChildren(...[...zones].sort().map((zone) => new Option(zone, zone)));
}

// A setting with no stored value opens on "Not set", which a select would
// otherwise show as its first option.
function openOn(select, stored) {
  if (stored != null) select.value = stored;
  else select.prepend(new Option(t("onboarding.not_set"), "", true, true));
}


function render(state) {
  const values = state.values;
  VALUES = values;
  REGISTRY = state.fields;
  // The reader's saved theme, kept for the next page this browser opens (_theme_script.html.j2).
  cyrisTheme(values["interface.theme"] ?? "system");
  fillLanguages($("o-output-language"), state.languages, values["digest.output_language"]);
  openOn($("o-output-language"), values["digest.output_language"]);
  fillTimezones($("o-timezone"), values["general.timezone"]);
  openOn($("o-timezone"), values["general.timezone"]);
  const [morning, evening] = values["general.digest_schedule"] || [];
  if (morning) $("o-morning").value = parseInt(morning, 10);
  if (evening) $("o-evening").value = parseInt(evening, 10);
  // An hour the deployment does not hold is not offered.
  if (state.limits) LIMITS = state.limits;
  for (const id of HOURS) $(id).closest(".field").hidden = !offeredHours().includes(id);
  // The stored webhook comes back masked, and a masked URL is not one Discord
  // would confirm, so that field opens empty; the mail pair is shown in full.
  // On the cloud edition the signed-in reader's email is offered as the recipient while none
  // is stored. It is loaded as the field's baseline, so it is a suggestion: Next saves it only
  // beside a sender the reader typed, and over an untouched step it saves nothing.
  $("o-email-to").value = values["notify.email_to"] ?? state.reader_email ?? "";
  $("o-email-from").value = values["notify.email_from"] ?? "";
  keep(FIELDS);
  STARTING = state.starting || {};
  Object.keys(STARTING).forEach((key) => UNSET.add(key));
  PROVIDERS = state.providers;
  const provider = values["llm_provider.provider"];
  llmLoaded = {provider, model: values["llm_provider.model"] ?? ""};
  drawProviders(provider);
  $("o-model").value = values["llm_provider.model"] ?? "";
  updateModelHint();
  drawTuned(state);
  LANGUAGES = state.languages;
}

// Each basics-step field, and the line that marks it as read from this browser, or for the hour
// as suggested.
const DETECTED = {
  "o-output-language": "o-language-detected",
  "o-timezone": "o-timezone-detected",
  "o-morning": "o-hour-suggested",
};
// Set in this tab once the reader has saved the basics step, so a reload
// never offers the browser's values over what the reader just chose.
const LANGUAGE_SAVED_KEY = "cyris-onboarding-language-saved";
// Set in this tab once the hours save has succeeded, apart from the language's, which a refused
// hours save must not set: the hour would then never be suggested after a reload.
const HOUR_SAVED_KEY = "cyris-onboarding-hour-saved";
function rememberSaved(key = LANGUAGE_SAVED_KEY) {
  try {
    sessionStorage.setItem(key, "1");
  } catch {}
}
const wasSaved = (key) => {
  try {
    return sessionStorage.getItem(key) === "1";
  } catch {
    return false;
  }
};
let LANGUAGES = [];

// A value the reader picked is no longer the detected one.
for (const [id, line] of Object.entries(DETECTED)) {
  $(id).addEventListener("change", () => { $(line).hidden = true; });
}

// The offered output language this browser's preference list reaches first,
// matched by language and script once each tag is maximized (BCP 47 likely
// subtags), so zh-TW reaches zh-Hant and en-GB reaches en; "" for none.
function browserLanguage(languages) {
  const key = (tag) => {
    try {
      const locale = new Intl.Locale(tag).maximize();
      return `${locale.language}-${locale.script}`;
    } catch {
      return "";
    }
  };
  const offered = languages.map(({tag}) => [key(tag), tag]);
  for (const wanted of navigator.languages?.length ? navigator.languages : [navigator.language]) {
    const hit = offered.find(([offeredKey]) => offeredKey && offeredKey === key(wanted));
    if (hit) return hit[1];
  }
  return "";
}

// Each basics-step field opens on this browser's own value, marked as detected
// rather than stored, where the setting is unset, or where the deployment still
// waits for onboarding (`fresh`: no source yet), since a hosted tenant starts on
// its operator's defaults rather than a choice of the reader's. It differs from
// what was loaded, so Next saves it and Skip leaves the setting as it was. A
// field the reader has already changed is left alone.
function detectFromBrowser(fresh) {
  const saved = wasSaved(LANGUAGE_SAVED_KEY);
  const browser = {"o-output-language": browserLanguage(LANGUAGES), "o-timezone": browserZone()};
  for (const [id, value] of Object.entries(browser)) {
    const stored = VALUES[PLAIN[id]];
    if (!value || value === stored || $(id).value !== loaded.get(id)) continue;
    if (stored != null && (!fresh || saved)) continue;
    $(id).value = value;
    $(DETECTED[id]).hidden = false;
  }
  if (fresh && !wasSaved(HOUR_SAVED_KEY) && LIMITS.digest_times_max === 1) {
    SUGGESTING = true;
    suggestHour();
  }
}

// A hosted tenant's one hour opens on a local-morning one, not the stored hour the seed spread
// over all the day's UTC hours, so a reader who changes nothing gets a digest at breakfast.
let SUGGESTING = false;
// Set once the reader types an hour or an hours save succeeds: the field is then theirs, whatever
// it equals, and no zone change moves it.
let HOUR_CHOSEN = false;
$("o-morning").addEventListener("input", () => { HOUR_CHOSEN = true; });
// grade A: the three hours before most readers' work starts; the stored hour picks one of them
// (stored % 3), so tenants stay spread without new state. The later three are the fallback when
// the operator's backup window rules out all of the first.
const MORNING_HOURS = [6, 7, 8];
const LATE_MORNING_HOURS = [9, 10, 11];

// The zone's offset from UTC in minutes, now; UTC when the zone is not one the browser knows.
function offsetMinutes(zone) {
  try {
    const now = new Date();
    now.setSeconds(0, 0);
    const part = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
      hour: "numeric", minute: "numeric",
    }).formatToParts(now).map(({type, value}) => [type, value]));
    return Math.round((Date.UTC(part.year, part.month - 1, part.day, part.hour, part.minute) - now.getTime()) / 60000);
  } catch {
    return 0;
  }
}

// The hour a reader who has not chosen one opens on, marked as a suggestion; kept in step
// with the zone until the reader chooses. Nothing is marked when it is the stored hour.
function suggestHour() {
  const field = $("o-morning");
  const line = $(DETECTED["o-morning"]);
  if (HOUR_CHOSEN) return;
  const offset = offsetMinutes($("o-timezone").value);
  const backup = LIMITS.backup_hours_utc || [];
  // A run starts at the first UTC hour tick at or after the hour: a half-hour zone's 07:00 is
  // 03:30 UTC and runs at 04:00.
  const clear = (hour) => !backup.includes(Math.ceil((((hour * 60 - offset) % 1440) + 1440) % 1440 / 60) % 24);
  const start = (parseInt(loaded.get("o-morning"), 10) || 0) % 3;
  const pick = [MORNING_HOURS, LATE_MORNING_HOURS]
    .map((hours) => [...hours.slice(start), ...hours.slice(0, start)].find(clear))
    .find((hour) => hour != null);
  if (pick == null || String(pick) === loaded.get("o-morning")) {
    field.value = loaded.get("o-morning");
    line.hidden = true;
    return;
  }
  field.value = pick;
  line.hidden = false;
}

$("o-timezone").addEventListener("change", () => { if (SUGGESTING) suggestHour(); });

// A save's line a reload carried over (reloadOn), shown on the step it opened.
try {
  pending = sessionStorage.getItem(PENDING_KEY);
  sessionStorage.removeItem(PENDING_KEY);
} catch {}

const AGENT = agentImport({
  post,
  expired: SESSION_EXPIRED,
  held: () => HELD,
  onSources: showHeld,
  onShut({entry, opener, confirmed}) {
    if (confirmed && entry === "sources") {
      dealAgain();
      focusStep = true;
      location.hash = STEPS[STEPS.indexOf("sources") + 1];
      return;
    }
    if (entry === "first-issue" && (confirmed || heldChanged)) FIRST.enter();
    heldChanged = false;
    if (!confirmed && opener?.matches("main button") && opener.offsetParent) opener.focus();
    else if (FIRST.quiet()) $("o-wait-heading").focus();
    else focusHeading(entry);
  },
});

const FIRST = hostedFirstIssue({
  expired: SESSION_EXPIRED,
  startRun,
  beforeRun: voteSimilarityOn,
  ends: RUN_ENDS,
  show,
  chrome: STEP_CHROME.join(),
});

if (AGENT) {
  const pickMyself = () => {
    focusStep = true;
    location.hash = TOPICS_SCREEN;
  };
  $("o-way-self").addEventListener("click", pickMyself);
  $("o-way-agent").addEventListener("click", () => { location.hash = IMPORT_DIALOGS[0]; });
  // The picker opens in the press itself: a browser refuses it any later.
  $("o-way-import").addEventListener("click", () => $("o-own-file").click());
  $("o-wait-agent").addEventListener("click", () => { location.hash = `${underDialog()}/agent`; });
  // A first issue with no source to make it from goes back to the sources step as it stands.
  $("o-more-back").addEventListener("click", () => {
    focusStep = true;
    location.hash = "sources";
  });
}

route();
AGENT?.sync();
const openedOn = location.hash;
FIRST?.find(() => {
  // A dialog the reader opened meanwhile stays; one the address opened does not.
  if (location.hash.endsWith("/agent") && location.hash !== openedOn) return;
  history.replaceState(null, "", `#${STEPS[STEPS.length - 1]}`);
  route();
  AGENT.sync();
});

const SOURCES_READ = AGENT ? readSources(SESSION_EXPIRED).then((listed) => {
  HELD ??= new Set(listed.map((source) => source.name));
  return listed;
}).catch(() => null) : null;
const SETTINGS_LOADED = fetch("/api/settings")
  .then((r) => (r.status === 401 ? Promise.reject(SESSION_EXPIRED) : r.json()))
  .then(render)
  .catch((e) => {
    loadError = e === SESSION_EXPIRED ? e.message
      : t("onboarding.settings_load_failed", {reason: String(e)});
    show("err", loadError);
  })
  .finally(() => document.querySelectorAll(".step [data-loading]").forEach((el) => el.remove()));

fetch("/api/onboarding/feeds")
  .then(async (r) => {
    if (r.status === 401) throw SESSION_EXPIRED;
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.error || t("onboarding.answered", {status: String(r.status)}));
    }
    return r.json();
  })
  .then(async (data) => {
    const listed = await SOURCES_READ;
    renderFeeds(data);
    // The dialog may have read them since.
    if (heldList ?? listed) showHeld(heldList ?? listed);
    return data.awaiting;
  })
  .catch((e) => {
    $("o-feeds-loading").textContent = e === SESSION_EXPIRED ? e.message
      : t("onboarding.feeds_load_failed", {reason: String(e)});
    return false;
  })
  .then((fresh) => SETTINGS_LOADED.then(() => {
    if (VALUES) detectFromBrowser(fresh);
  }));
