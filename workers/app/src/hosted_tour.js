// The tour's demo issue on the hosted Worker (ADR-0093): the digest page HtmlDigestWriter draws from
// an invented issue, with the tour added, built per catalog by scripts/build_shared_settings.py into
// tour.build.json. A waiting reader reaches it from the onboarding wizard's quiet page; it is the
// same for every tenant, and reads nothing of the tenant's but the output language its catalog is
// picked by. No workerd-only imports: vitest runs this under Node.
//
//   GET /tour?step=<id>&from=wait|settings     the demo issue, in the catalog the tenant's output
//                                              language reaches; the step and the way back are the
//                                              page's own, read by static/tour.js
//
// The router has checked the session (hosted_router.js). The page carries no vote token and no form
// token, so no route that writes would take a request from it, and its policy lets it fetch only the
// catalog files: every other route its own code calls is answered in the page by
// static/tour_stub.js, and anything else the browser refuses. Its /static/ files are served with the
// settings page's (hosted_shared_settings.js).

import TOUR from "./tour.build.json";
import { CATALOGS, translator } from "./hosted_settings.js";
import { catalogTag } from "./hosted_settings_rules.js";

// The demo issue's path at the reader site's root, which the quiet page's tour button names
// (src/cyris/entrypoints/templates/onboarding.html.j2).
export const TOUR_PAGE = "/tour";
const STATIC = "/static/";
// The one place the page may fetch from: the catalog file static/i18n.js reads its words from.
const CATALOG_FILES = "/static/i18n/";
const OUTPUT_LANGUAGE = "digest.output_language";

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

// `deps`: `db`, the session's tenant's object, of which only `settings([output language])` is read;
// and `pending`, whether the tenant's deletion is pending, which refuses the page (ADR-0061).
export async function handleTour(request, { db, pending = false }) {
  if (request.method !== "GET" && request.method !== "HEAD") return json({ ok: false, error: `${TOUR_PAGE} takes GET` }, 405);
  const stored = await db.settings([OUTPUT_LANGUAGE]);
  const tag = catalogTag(stored?.[OUTPUT_LANGUAGE], Object.keys(CATALOGS));
  if (pending) return json({ ok: false, error: translator(tag)("account.refused_pending"), reason: "deletion_pending" }, 409);
  const page = TOUR.pages[tag] ?? TOUR.pages.en;
  return new Response(page.html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": tourPolicy(new URL(request.url).origin, page),
    },
  });
}
