// The operator's dashboard, GET /hosted/dashboard on the operator host: one read-only page of what
// the registry holds (tenant_registry.js `overview`): first, how many issues came out on time in the
// last 7 and 30 days and which were late or missing; then the last 30 days' run health, the reader
// counts and the AI cost by month as inline SVG, this month's totals, each tenant, the
// invitations not signed in to yet and the waitlist; and of the hosted Worker's own traffic as
// Cloudflare's GraphQL Analytics counts it (cf_analytics.js, ADR-0082), the one thing on it read
// over the network, which says why when it cannot be. No tenant's database is read. In English
// alone, as only the operator reads it, with no script, form or write. Every value is escaped: the waitlist's are outsiders' own.
// No workerd-only imports: vitest runs this under Node.

import TEXT from "./hosted_dashboard.json";
import { FAILED, registrySchedule } from "./run_queue.js";
import { DAILY_DAYS } from "./dashboard_window.js";
import { MISSES_SHOWN } from "./ops_overview.js";
import BUILT from "./shared_settings.build.json";

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The built style.css, as the account pages carry it, with the table of docs/design/ui-language.md
// §4 after it. No web font: the operator host serves none.
const STYLE =
  BUILT.files["/static/style.css"].body +
  "\nbody { font-size: calc(14px * var(--type-scale)); line-height: 1.5; min-height: 100vh; }" +
  "\n.page { max-width: 1240px; margin: 0 auto; padding: var(--s-12) var(--s-4) var(--s-20); }" +
  "\nsection { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s-3); margin-top: var(--s-12); }" +
  "\n.panel { overflow-x: auto; }" +
  "\ntable { width: 100%; border-collapse: collapse; }" +
  "\nth, td { padding: var(--s-3) var(--s-5); text-align: left; vertical-align: top; border-bottom: 1px solid var(--border); }" +
  "\nth { background: color-mix(in srgb, var(--surface) 70%, transparent); white-space: nowrap; }" +
  "\ntbody tr:last-child td { border-bottom: 0; }" +
  "\ntbody tr:hover { background: var(--surface); }" +
  "\ntd { white-space: nowrap; }" +
  "\ntd.wrap { white-space: normal; overflow-wrap: anywhere; min-width: 24ch; }" +
  "\n.totals { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: var(--s-5); padding: var(--s-5); }" +
  "\n.kpi { font-variant-numeric: tabular-nums; }" +
  "\n.chart { padding: var(--s-5); }" +
  "\n.chart svg { display: block; width: 100%; min-width: 560px; height: auto; }" +
  "\n.chart .axis { stroke: var(--border); stroke-width: 1; }" +
  "\n.chart .tick { fill: var(--text-dim); font-family: var(--font-mono); font-size: 11px; }" +
  "\n.chart .bar-ok { fill: var(--accent); }" +
  "\n.chart .bar-fail { fill: var(--warn); }" +
  "\n.chart .bar-cost { fill: var(--text-dim); }" +
  "\n.chart .line { fill: none; stroke: var(--text-dim); stroke-width: 2; }" +
  "\n.chart .dot { fill: var(--text-dim); }" +
  "\n.swatch { display: inline-block; width: var(--s-3); height: var(--s-3); margin: 0 var(--s-2) 0 var(--s-4); border-radius: 2px; }" +
  "\n.swatch.bar-ok { background: var(--accent); }" +
  "\n.swatch.bar-fail { background: var(--warn); }\n";

const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
let styleHash;

// A registry stamp, `YYYY-MM-DDTHH:MM:SS+00:00`, to the minute.
const minute = (stamp) => stamp.slice(0, 16).replace("T", " ");

const usd = (amount) => `$${amount.toFixed(3)}`;
const count = (number) => number.toLocaleString("en-US");

// Seconds as h:mm:ss.
const clock = (seconds) =>
  `${Math.floor(seconds / 3600)}:${[Math.floor(seconds / 60) % 60, seconds % 60].map((part) => String(part).padStart(2, "0")).join(":")}`;

// Memory and disk as allocated to one instance, per second of a run.
// grade A: Cloudflare's published rates for the instance type wrangler.hosted.toml names, with the
// source and the day they were read beside them in hosted_dashboard.json.
const RATES = TEXT.container_rates;
const CONTAINER_USD_PER_SECOND =
  RATES.memory_gib * RATES.memory_usd_per_gib_second + RATES.disk_gb * RATES.disk_usd_per_gb_second;

// A test tenant is listed and marked, and is in no total, as it is in no figure (ADR-0129).
const tenantName = ({ id, test }) => (test ? TEXT.test_tenant.replace("{tenant}", id) : id);

function totals(listed) {
  const tenants = listed.filter((tenant) => !tenant.test);
  const sum = (value) => tenants.reduce((total, tenant) => total + value(tenant), 0);
  const seconds = sum((tenant) => tenant.month_runs.seconds);
  // In the order of TEXT.totals.labels.
  const values = [
    ...["cost_usd", "llm_usd", "embedding_usd", "clef_usd"].map((key) => usd(sum((tenant) => tenant.spend[key]))),
    ...["input_tokens", "output_tokens", "unpriced_tokens"].map((key) => count(sum((tenant) => tenant.spend[key]))),
    count(sum((tenant) => tenant.month_runs.runs)),
    (seconds / 3600).toFixed(2),
    usd(seconds * CONTAINER_USD_PER_SECOND),
  ];
  return (
    `<section><h2 class="heading">${TEXT.totals.name}</h2><dl class="panel totals">` +
    values.map((value, i) => `<div><dt class="label">${TEXT.totals.labels[i]}</dt><dd class="heading">${escape(value)}</dd></div>`).join("") +
    `</dl><p class="small">${TEXT.totals.note}</p></section>`
  );
}

// A cell is its text, or `{failure}`, text set apart as a failed run's.
const cell = (value) =>
  value.failure === undefined
    ? escape(value)
    : `<div class="notice err">${TEXT.failure_mark} ${escape(value.failure)}</div>`;

// `wrap` is the one column of free text, which breaks onto lines; the others do not, and the panel
// scrolls sideways. `counted` is the number its heading gives, the rows unless the caller counts fewer.
function table({ name, columns }, rows, wrap, counted = rows.length) {
  const td = (value, i) => `<td${i === wrap ? ' class="wrap"' : ""}>${cell(value)}</td>`;
  const body = rows.length
    ? rows.map((row) => `<tr>${row.map(td).join("")}</tr>`).join("")
    : `<tr><td colspan="${columns.length}">${TEXT.none}</td></tr>`;
  return (
    `<section><h2 class="heading">${name} (${counted})</h2><div class="panel"><table>` +
    `<thead><tr>${columns.map((column) => `<th class="label" scope="col">${column}</th>`).join("")}</tr></thead>` +
    `<tbody>${body}</tbody></table></div></section>`
  );
}

function result(run) {
  const text = [run.state, run.outcome].filter(Boolean).join(": ");
  return run.state === FAILED ? { failure: text } : text;
}

function tenantRow({ id, test, status, run, reader_emails, ...row }) {
  const schedule = registrySchedule(row);
  return [
    tenantName({ id, test }),
    reader_emails.length ? reader_emails.join(", ") : "—",
    status,
    schedule ? schedule.times.join(", ") : "—",
    schedule?.timeZone ?? "—",
    run ? `${run.date} ${run.period}` : "—",
    run ? result(run) : "—",
    run?.started_at && run.ended_at ? clock((Date.parse(run.ended_at) - Date.parse(run.started_at)) / 1000) : "—",
  ];
}

function usageRow({ id, test, spend, month_runs }) {
  return [
    tenantName({ id, test }),
    `${usd(spend.cost_usd)} / $${spend.budget_usd.toFixed(2)}`,
    [spend.llm_usd, spend.embedding_usd, spend.clef_usd].map(usd).join(" / "),
    [spend.input_tokens, spend.output_tokens, spend.unpriced_tokens].map(count).join(" / "),
    count(month_runs.runs),
    clock(month_runs.seconds),
  ];
}

// A template of hosted_dashboard.json with each `{name}` filled by an escaped value.
const say = (template, values) => template.replace(/\{(\w+)\}/g, (_, name) => escape(values[name]));

// Tiles in the markup of `totals`, with `kpi` on each value so the page's two kinds stay apart.
const kpiRow = (heading, labels, values, note = "") =>
  `<section><h2 class="heading">${heading}</h2><dl class="panel totals">` +
  values.map((value, i) => `<div><dt class="label kpi">${labels[i]}</dt><dd class="heading kpi">${escape(value)}</dd></div>`).join("") +
  `</dl>${note}</section>`;

const seconds = (value) => (value === null ? "—" : clock(value));

function health({ runs, failed, seconds_p50, seconds_p95, wait_p50 }, days) {
  const values = [runs ? `${((100 * (runs - failed)) / runs).toFixed(1)}%` : "—", count(failed), seconds(seconds_p50), seconds(seconds_p95), seconds(wait_p50)];
  return kpiRow(say(TEXT.health.name, { days }), TEXT.health.labels, values, `<p class="small">${TEXT.health.note}</p>`);
}

// The delay of an issue: negative when its run finished before its hour.
const delay = (value) => (value === null ? "—" : value < 0 ? `-${clock(-value)}` : clock(value));

// An instant on the wall clock of `timeZone`, as 2026-12-08 07:00.
const local = (instant, timeZone) =>
  new Intl.DateTimeFormat("sv-SE", { timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(instant);

// The share of issues on time with the counts it is of, "—" when none was due.
const share = ({ expected, on_time, rate }) => (rate === null ? "—" : say(TEXT.publishing.share, { percent: (100 * rate).toFixed(1), on_time, expected }));

// The first section: how many issues came out on time, and the late or missing ones.
function publishing({ tolerance_minutes, last_7, last_30, delay_p50_s, delay_p95_s, misses }, tenants) {
  const text = TEXT.publishing;
  const zones = new Map(tenants.map((tenant) => [tenant.id, registrySchedule(tenant)?.timeZone]));
  const values = [share(last_7), share(last_30), delay(delay_p50_s), delay(delay_p95_s), count(last_30.missing)];
  const note = `<p class="small">${say(text.note, { minutes: tolerance_minutes, shown: MISSES_SHOWN })}</p>`;
  return (
    kpiRow(text.name, text.labels, values, note) +
    table(
      text.misses,
      misses.map((miss) => [
        miss.tenant,
        `${local(new Date(miss.scheduled_at), zones.get(miss.tenant))} ${zones.get(miss.tenant)}`,
        miss.period,
        miss.state === "missing" ? { failure: text.misses.missing } : text.misses.late,
        delay(miss.delay_s),
      ]),
    )
  );
}

function users({ tenants_by_status, readers, live_sessions, pending_invites, waitlist }) {
  const labels = TEXT.users.labels;
  const byStatus = Object.entries(tenants_by_status);
  return kpiRow(
    TEXT.users.name,
    [...byStatus.map(([status]) => say(labels.tenants, { status })), labels.readers, labels.live_sessions, labels.pending_invites, labels.waitlist],
    [...byStatus.map(([, n]) => count(n)), readers, live_sessions, pending_invites, waitlist].map((n) => (typeof n === "number" ? count(n) : n)),
  );
}

// The drawing of a chart, in SVG user units: the SVG scales to its panel, which scrolls sideways
// below the width its text stays legible at. Geometry, not UI spacing (ui-language.md §4).
const FRAME = { width: 960, height: 220, left: 64, right: 8, top: 12, bottom: 28 };
const PLOT = { width: FRAME.width - FRAME.left - FRAME.right, height: FRAME.height - FRAME.top - FRAME.bottom };
const round = (n) => Math.round(n * 10) / 10;

// `max` up to 1, 2 or 5 times a power of ten, so the top gridline reads as a round number; 1 for
// a chart with nothing in it.
function niceMax(max) {
  if (!(max > 0)) return 1;
  const unit = 10 ** Math.floor(Math.log10(max));
  return [1, 2, 5, 10].find((step) => step * unit >= max) * unit;
}

// One chart: a plot with its zero line and top gridline labelled by `format`, `marks(slot, x, y)`
// drawing slot `i`'s marks (`slot`, its left `x` and `width`, `y` of a value, `i`), and the x labels of the slots `labelled`, each `[slot, anchor]`.
function chart({ label, top, format, slots, labelled, marks }) {
  const width = PLOT.width / slots.length;
  const x = (i) => round(FRAME.left + width * i);
  const y = (value) => round(FRAME.top + PLOT.height * (1 - value / top));
  const grid = [0, top]
    .map(
      (value) =>
        `<line class="axis" x1="${FRAME.left}" x2="${FRAME.left + PLOT.width}" y1="${y(value)}" y2="${y(value)}"/>` +
        `<text class="tick" x="${FRAME.left - 8}" y="${y(value) + 4}" text-anchor="end">${escape(format(value))}</text>`,
    )
    .join("");
  const names = labelled
    .map(([i, anchor]) => {
      const at = anchor === "start" ? x(i) : anchor === "end" ? x(i + 1) : round(x(i) + width / 2);
      return `<text class="tick" x="${at}" y="${FRAME.height - 8}" text-anchor="${anchor}">${escape(slots[i].name)}</text>`;
    })
    .join("");
  return (
    `<div class="panel chart"><svg viewBox="0 0 ${FRAME.width} ${FRAME.height}" role="img" aria-label="${escape(label)}">` +
    grid +
    names +
    slots.map((slot, i) => marks(slot, x(i), width, y, i)).join("") +
    "</svg></div>"
  );
}

const chartSection = (name, body, legend = "") => `<section><h2 class="heading">${name}</h2>${body}${legend}</section>`;
const ENDS = (n) => [[0, "start"], [n - 1, "end"]];

// A bar's x and width in a slot `width` wide from `x`.
const bar = (x, width) => ({ x: round(x + width * 0.15), width: round(width * 0.7) });

// A day-by-day bar chart of one count split in two, `slots` each { name, ok, failed }, drawn in
// the words of `text` (hosted_dashboard.json `charts`).
function stackedChart(text, slots, days) {
  const svg = chart({
    label: say(text.label, { days }),
    top: niceMax(Math.max(...slots.map((slot) => slot.ok + slot.failed))),
    format: count,
    slots,
    labelled: ENDS(slots.length),
    marks: (slot, x0, width, y) => {
      if (!slot.ok && !slot.failed) return "";
      const { x, width: w } = bar(x0, width);
      const rect = (cls, from, to) => (to > from ? `<rect class="${cls}" x="${x}" y="${y(to)}" width="${w}" height="${round(y(from) - y(to))}"/>` : "");
      return `<g><title>${say(text.title, { date: slot.name, ok: slot.ok, failed: slot.failed })}</title>${rect("bar-ok", 0, slot.ok)}${rect("bar-fail", slot.ok, slot.ok + slot.failed)}</g>`;
    },
  });
  const legend = `<p class="small"><span class="swatch bar-ok"></span>${text.ok}<span class="swatch bar-fail"></span>${text.failed}</p>`;
  return chartSection(text.name, svg, legend);
}

const runsChart = (daily, days) =>
  stackedChart(TEXT.charts.runs, daily.map((day) => ({ name: day.date, ok: day.runs - day.failed, failed: day.failed })), days);

// A day-by-day line of one value, `slots` each { name, value } with a null value for a day with
// none, its ticks and titles written by `format`.
function lineChart(text, slots, days, format) {
  const svg = chart({
    label: say(text.label, { days }),
    top: niceMax(Math.max(0, ...slots.map((slot) => slot.value ?? 0))),
    format,
    slots,
    labelled: ENDS(slots.length),
    marks: (slot, x0, width, y, i) => {
      if (slot.value === null) return "";
      const before = slots[i - 1]?.value ?? null;
      const joint = before === null ? "" : `<line class="line" x1="${round(x0 - width / 2)}" y1="${y(before)}" x2="${round(x0 + width / 2)}" y2="${y(slot.value)}"/>`;
      return joint + `<circle class="dot" cx="${round(x0 + width / 2)}" cy="${y(slot.value)}" r="3"><title>${say(text.title, { date: slot.name, value: format(slot.value) })}</title></circle>`;
    },
  });
  return chartSection(text.name, svg);
}

const lengthChart = (daily, days) =>
  lineChart(TEXT.charts.length, daily.map((day) => ({ name: day.date, value: day.seconds_p95 })), days, clock);

// Wall time as whole milliseconds, with a decimal below ten.
const wall = (value) => say(TEXT.traffic.milliseconds, { value: value < 10 ? value.toFixed(1) : Math.round(value) });

// The Worker's traffic (cf_analytics.js): a tile row and two charts, or the reason there are none.
function traffic(result) {
  if (result.unavailable !== undefined) {
    const name = say(TEXT.traffic.name, { days: DAILY_DAYS });
    return `<section><h2 class="heading">${name}</h2><div class="panel"><p class="notice">${say(TEXT.traffic.unavailable, { reason: result.unavailable })}</p></div></section>`;
  }
  const { daily, cron, window: whole } = result;
  const days = daily.length;
  const total = (key) => daily.reduce((sum, day) => sum + day[key], 0);
  const { requests } = whole;
  const values = [
    count(requests),
    requests ? `${((100 * total("errors_5xx")) / requests).toFixed(1)}%` : "—",
    count(total("exceptions")),
    ...[whole.p50_ms, whole.p95_ms, whole.p99_ms].map((value) => (value === null ? "—" : wall(value))),
    count(cron.runs),
    count(cron.failed),
  ];
  const requestsText = TEXT.charts.requests;
  const requestSlots = daily.map((day) => ({ name: day.date, ok: Math.max(0, day.requests - day.errors_5xx), failed: day.errors_5xx }));
  return (
    kpiRow(say(TEXT.traffic.name, { days }), TEXT.traffic.labels, values, `<p class="small">${TEXT.traffic.note}</p>`) +
    stackedChart(requestsText, requestSlots, days) +
    lineChart(TEXT.charts.latency, daily.map((day) => ({ name: day.date, value: day.p95_ms })), days, wall)
  );
}

function costChart(months, count_) {
  const text = TEXT.charts.cost;
  const slots = months.map((row) => ({ ...row, name: row.month }));
  const svg = chart({
    label: say(text.label, { months: count_ }),
    top: niceMax(Math.max(...slots.map((slot) => slot.cost_usd))),
    format: usd,
    slots,
    labelled: slots.map((_, i) => [i, "middle"]),
    marks: (slot, x0, width, y) => {
      if (!slot.cost_usd) return "";
      const { x, width: w } = bar(x0, width);
      const title = say(text.title, { month: slot.month, cost: usd(slot.cost_usd), llm: usd(slot.llm_usd), embedding: usd(slot.embedding_usd), clef: usd(slot.clef_usd) });
      return `<rect class="bar-cost" x="${x}" y="${y(slot.cost_usd)}" width="${w}" height="${round(y(0) - y(slot.cost_usd))}"><title>${title}</title></rect>`;
    },
  });
  return chartSection(text.name, svg);
}

export async function dashboardPage({ month, tenants, invites, waitlist, users: userCounts, daily, window, months, on_time, traffic: workerTraffic }) {
  styleHash ??= sha256Base64(STYLE);
  // A table of tenants lists the test ones and counts none of them, as the totals do (ADR-0129).
  const readerTenants = tenants.filter((tenant) => !tenant.test).length;
  const html =
    '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">' +
    BUILT.theme_script.html +
    `<title>${TEXT.title}</title><style>${STYLE}</style></head><body><main class="page">` +
    `<div class="page-head"><h1 class="display">${TEXT.heading}</h1>` +
    `<p class="small">${TEXT.intro.replace("{month}", escape(month))}</p></div>` +
    publishing(on_time, tenants) +
    health(window, daily.length) +
    users(userCounts) +
    traffic(workerTraffic) +
    runsChart(daily, daily.length) +
    lengthChart(daily, daily.length) +
    costChart(months, months.length) +
    totals(tenants) +
    table(TEXT.usage, tenants.map(usageRow), undefined, readerTenants) +
    table(TEXT.tenants, tenants.map(tenantRow), 6, readerTenants) +
    table(
      TEXT.invites,
      invites.map((invite) => [invite.email, minute(invite.created_at)]),
    ) +
    table(
      TEXT.waitlist,
      waitlist.map((entry) => [entry.email, entry.note, entry.language, minute(entry.created_at)]),
      1,
    ) +
    "</main></body></html>";
  const policy = [
    "default-src 'none'",
    `script-src '${BUILT.theme_script.hash}'`,
    `style-src 'sha256-${await styleHash}'`,
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
  return new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Content-Security-Policy": policy },
  });
}
