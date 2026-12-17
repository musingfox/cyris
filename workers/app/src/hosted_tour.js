// The tour's demo pages on the hosted Worker (ADR-0093): the digest page HtmlDigestWriter draws from
// an invented issue, and the settings page every edition shares, each with the tour added, built per
// catalog by scripts/build_shared_settings.py into tour.build.json. A waiting reader reaches the
// issue from the onboarding wizard's quiet page or from the reader's own settings page (its replay
// entries, static/tour.js `BACK`), and the demo settings page from the issue's chapter 1 or the
// Inbox's replay. Both are the same for every tenant but the catalog its interface language picks, and
// the demo settings page shows the reader's own newsletter address in place of the demo's
// (ADR-0100): nothing else of the tenant's is read. No workerd-only imports: vitest runs this under
// Node.
//
//   GET /tour?step=<id>&from=<where>           the demo issue, in the catalog the tenant's interface
//                                              language reaches (ADR-0102); the step and the way back are the
//                                              page's own, read by static/tour.js: from=wait (the
//                                              quiet page), settings (the whole tour replayed from
//                                              the settings page), settings-inbox and
//                                              settings-ai-tools (a chapter, from its category)
//   GET /tour/settings?step=<id>&from=...      the demo settings page, the same way, with the
//                                              invented Gmail verification mail its Inbox shows,
//                                              as this Worker's own mailView reads it (ADR-0098),
//                                              and the reader's own address, as their Inbox shows
//                                              it, in place of the demo's (ADR-0100)
//
// The router has checked the session (hosted_router.js). A page carries no vote token and no form
// token, so no route that writes would take a request from it, and its policy lets it fetch only the
// catalog files: every other route its own code calls is answered in the page by
// static/tour_stub.js, and anything else the browser refuses. Its /static/ files are served with the
// settings page's (hosted_shared_settings.js).

import TOUR from "./tour.build.json";
import { CATALOGS, translator } from "./hosted_settings.js";
import { interfaceCatalogTag } from "./hosted_settings_rules.js";
import { inboxAddress, mailView } from "./hosted_inbox.js";

// The demo issue's path at the reader site's root, which the quiet page's tour button names
// (src/cyris/entrypoints/templates/onboarding.html.j2).
export const TOUR_PAGE = "/tour";
// The demo settings page's, which chapter 1's end goes to (static/tour.js).
export const TOUR_SETTINGS_PAGE = "/tour/settings";
const STATIC = "/static/";
// The one place the page may fetch from: the catalog file static/i18n.js reads its words from.
const CATALOG_FILES = "/static/i18n/";
// The keys the tour's catalog follows: the interface language, else the output language (ADR-0102).
const LANGUAGE_KEYS = ["interface.language", "digest.output_language"];
// The elements the demo settings page's stand-in and tour read the Gmail mail and the reader's own
// address from (tour_pages.py MAIL_ID, ADDRESS_ID).
const MAIL_ID = "tour-mail";
const ADDRESS_ID = "tour-address";
// JSON a script element holds and nothing runs, so the page's policy needs no hash for it; a `<` is
// escaped so no text in it can close the element.
const island = (id, value) => `<script type="application/json" id="${id}">${JSON.stringify(value).replaceAll("<", "\\u003c")}</script>\n`;
// The invented Gmail verification mail as the tenant's Inbox would show it: this Worker's own
// mailView over the row the build wrote, so the page's Confirmation link is the one mailView finds.
// With the reader's own address, the mail names it where the build wrote the demo's (ADR-0100);
// with none, it is the build's.
const BUILT_MAIL = island(MAIL_ID, mailView(TOUR.gmail_mail));
const demoHead = (own) =>
  own
    ? island(MAIL_ID, mailView({ ...TOUR.gmail_mail, text: TOUR.gmail_mail.text.replaceAll(TOUR.inbox_placeholder, () => own) })) + island(ADDRESS_ID, own)
    : BUILT_MAIL;

const json = (body, status) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });

// The settings page's policy (hosted_shared_settings.js `sharedPagePolicy`), but for what the page
// may fetch: the catalog files alone, so a request the stand-in did not answer reaches no route.
export function tourPolicy(origin, page) {
  const hashes = (list) => list.map((hash) => `'${hash}'`).join(" ");
  return [
    "default-src 'none'",
    `script-src ${origin}${STATIC} ${hashes(page.script_hashes)}`,
    `style-src ${origin}${STATIC} ${hashes(page.style_hashes)}`,
    `font-src ${origin}${STATIC}`,
    "img-src 'self'",
    `connect-src ${origin}${CATALOG_FILES}`,
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// `deps`: `db`, the session's tenant's object, of which only `settings([interface language, output language])` is read;
// `inbox`, the `{address, domain}` the reader's own Inbox reads its address with (inboxAddress),
// asked for the demo settings page alone; and `pending`, whether the tenant's deletion is pending,
// which refuses the page (ADR-0061).
// A registry that cannot answer leaves the reader the demo's address, as a tenant with none has,
// rather than failing a page that only teaches (ADR-0100).
async function ownAddress(inbox) {
  try {
    return await inboxAddress(inbox);
  } catch (error) {
    console.error("tour: the reader's address could not be read; showing the demo's", error);
    return null;
  }
}

export async function handleTour(request, { db, inbox, pending = false }) {
  if (request.method !== "GET" && request.method !== "HEAD") return json({ ok: false, error: `${new URL(request.url).pathname} takes GET` }, 405);
  const tag = interfaceCatalogTag(await db.settings(LANGUAGE_KEYS), Object.keys(CATALOGS));
  if (pending) return json({ ok: false, error: translator(tag)("account.refused_pending"), reason: "deletion_pending" }, 409);
  const settings = new URL(request.url).pathname === TOUR_SETTINGS_PAGE;
  const pages = settings ? TOUR.settings_pages : TOUR.pages;
  const page = pages[tag] ?? pages.en;
  const head = settings ? demoHead(await ownAddress(inbox)) : "";
  const html = settings ? page.html.replace("</head>", () => `${head}</head>`) : page.html;
  return new Response(html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": tourPolicy(new URL(request.url).origin, page),
    },
  });
}
