// The operator's dashboard, GET /hosted/dashboard on the operator host: one read-only page of what
// the registry holds (tenant_registry.js `overview`): each tenant, the invitations not signed in to
// yet and the waitlist. No tenant's database is read. In English alone, as only the operator reads
// it, with no script, form or write. Every value is escaped: the waitlist's are outsiders' own.
// No workerd-only imports: vitest runs this under Node.

import { registrySchedule } from "./run_queue.js";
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
  "\ntd { overflow-wrap: anywhere; min-width: 8ch; }\n";

const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
let styleHash;

// A registry stamp, `YYYY-MM-DDTHH:MM:SS+00:00`, to the minute.
const minute = (stamp) => stamp.slice(0, 16).replace("T", " ");

function table(name, columns, rows) {
  const body = rows.length
    ? rows.map((row) => `<tr>${row.map((value) => `<td>${escape(value)}</td>`).join("")}</tr>`).join("")
    : `<tr><td colspan="${columns.length}">None.</td></tr>`;
  return (
    `<section><h2 class="heading">${name} (${rows.length})</h2><div class="panel"><table>` +
    `<thead><tr>${columns.map((column) => `<th class="label" scope="col">${column}</th>`).join("")}</tr></thead>` +
    `<tbody>${body}</tbody></table></div></section>`
  );
}

function tenantRow({ id, status, spend, run, ...row }) {
  const schedule = registrySchedule(row);
  return [
    id,
    status,
    schedule ? schedule.times.join(", ") : "—",
    schedule?.timeZone ?? "—",
    run ? `${run.date} ${run.period}` : "—",
    run ? [run.state, run.outcome].filter(Boolean).join(": ") : "—",
    `$${spend.cost_usd.toFixed(3)} / $${spend.budget_usd.toFixed(2)}`,
  ];
}

export async function dashboardPage({ month, tenants, invites, waitlist }) {
  styleHash ??= sha256Base64(STYLE);
  const html =
    '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark">' +
    `<title>Operator dashboard · Cyris</title><style>${STYLE}</style></head><body><main class="page">` +
    '<div class="page-head"><h1 class="display">Operator dashboard</h1>' +
    `<p class="small">AI spend and allowance of ${escape(month)}, a UTC month. Digest times are in each tenant's own zone; invitation and waitlist times are UTC.</p></div>` +
    table(
      "Tenants",
      ["Tenant", "Status", "Digest times", "Time zone", "Last run", "Result", "AI spend / allowance"],
      tenants.map(tenantRow),
    ) +
    table(
      "Pending invitations",
      ["Email", "Invited"],
      invites.map((invite) => [invite.email, minute(invite.created_at)]),
    ) +
    table(
      "Waitlist",
      ["Email", "Note", "Language", "Joined"],
      waitlist.map((entry) => [entry.email, entry.note, entry.language, minute(entry.created_at)]),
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
