// The operator's dashboard, GET /hosted/dashboard on the operator host: one read-only page of what
// the registry holds (tenant_registry.js `overview`): this month's totals, each tenant, the
// invitations not signed in to yet and the waitlist. No tenant's database is read. In English alone, as only the operator reads
// it, with no script, form or write. Every value is escaped: the waitlist's are outsiders' own.
// No workerd-only imports: vitest runs this under Node.

import TEXT from "./hosted_dashboard.json";
import { FAILED, registrySchedule } from "./run_queue.js";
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
  "\n.totals { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: var(--s-5); padding: var(--s-5); }\n";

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

function totals(tenants) {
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
// scrolls sideways.
function table({ name, columns }, rows, wrap) {
  const td = (value, i) => `<td${i === wrap ? ' class="wrap"' : ""}>${cell(value)}</td>`;
  const body = rows.length
    ? rows.map((row) => `<tr>${row.map(td).join("")}</tr>`).join("")
    : `<tr><td colspan="${columns.length}">${TEXT.none}</td></tr>`;
  return (
    `<section><h2 class="heading">${name} (${rows.length})</h2><div class="panel"><table>` +
    `<thead><tr>${columns.map((column) => `<th class="label" scope="col">${column}</th>`).join("")}</tr></thead>` +
    `<tbody>${body}</tbody></table></div></section>`
  );
}

function result(run) {
  const text = [run.state, run.outcome].filter(Boolean).join(": ");
  return run.state === FAILED ? { failure: text } : text;
}

function tenantRow({ id, status, run, ...row }) {
  const schedule = registrySchedule(row);
  return [
    id,
    status,
    schedule ? schedule.times.join(", ") : "—",
    schedule?.timeZone ?? "—",
    run ? `${run.date} ${run.period}` : "—",
    run ? result(run) : "—",
    run?.started_at && run.ended_at ? clock((Date.parse(run.ended_at) - Date.parse(run.started_at)) / 1000) : "—",
  ];
}

function usageRow({ id, spend, month_runs }) {
  return [
    id,
    `${usd(spend.cost_usd)} / $${spend.budget_usd.toFixed(2)}`,
    [spend.llm_usd, spend.embedding_usd, spend.clef_usd].map(usd).join(" / "),
    [spend.input_tokens, spend.output_tokens, spend.unpriced_tokens].map(count).join(" / "),
    count(month_runs.runs),
    clock(month_runs.seconds),
  ];
}

export async function dashboardPage({ month, tenants, invites, waitlist }) {
  styleHash ??= sha256Base64(STYLE);
  const html =
    '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark">' +
    `<title>${TEXT.title}</title><style>${STYLE}</style></head><body><main class="page">` +
    `<div class="page-head"><h1 class="display">${TEXT.heading}</h1>` +
    `<p class="small">${TEXT.intro.replace("{month}", escape(month))}</p></div>` +
    totals(tenants) +
    table(TEXT.usage, tenants.map(usageRow)) +
    table(TEXT.tenants, tenants.map(tenantRow), 5) +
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
    `style-src 'sha256-${await styleHash}'`,
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
  return new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Content-Security-Policy": policy },
  });
}
