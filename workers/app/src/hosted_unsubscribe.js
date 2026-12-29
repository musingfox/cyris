// The unsubscribe route of a hosted issue's mail, on the reader host: the URL in the mail's
// `List-Unsubscribe` header and in its last line (hosted_issue_mail.js). Why a token in a URL, and why
// it needs nothing else: docs/decisions/0125-*.md.
// No workerd-only imports: vitest runs this under Node.
//
//   GET, HEAD /unsubscribe?token=T   a page that says what the button does, with one form that posts to
//                                    the same URL; it changes nothing, since a mail scanner opens links
//   POST      /unsubscribe?token=T   turns the issue mail of the member T names off, and answers a page
//                                    that says so and how to turn it back on. The mail provider's server
//                                    sends it (RFC 8058, body `List-Unsubscribe=One-Click`): no cookie,
//                                    session, Origin check or form token, and the body is ignored
//
// The answer never tells whether a token names anyone: a missing, malformed, unknown or revoked token
// gets the status and the page of a good one, and writes nothing (`registry.unsubscribe`). The pages
// are worded by the browser's Accept-Language alone, never a session, and look and answer as the
// legal pages do (hosted_legal.js) except `form-action 'self'`, which the button needs. Every string
// is a key of src/cyris/locales/en.json with its zh-Hant entry (ADR-0027). No log line is written
// that holds a token, and none an address.

import { BRAND, HELP_PATH, PRIVACY_PATH, STYLE as LEGAL_STYLE, TERMS_PATH, legalPolicy, paletteRules } from "./hosted_legal.js";
import LEGAL from "./hosted_legal.json";
import BUILT from "./shared_settings.build.json";
import { PRIVATE_HEADERS } from "./hosted_pages.js";
import { CATALOGS, translator } from "./hosted_settings.js";
import { acceptedCatalogTag } from "./hosted_settings_rules.js";

export const UNSUBSCRIBE_PATH = "/unsubscribe";

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The legal pages' sheet and one button, drawn as the spec's primary button is (docs/design/ui-language.md
// §6): the accent's fill, the page's ground for its text, the pill.
const STYLE =
  LEGAL_STYLE +
  paletteRules(["accent-hover"]) +
  `.doc form{margin-top:var(--s-6)}
.btn{display:inline-flex;align-items:center;height:46px;padding:0 var(--s-6);border:1px solid transparent;border-radius:var(--r-tag);background:var(--accent);color:var(--bg);font-family:var(--font-sans);font-size:calc(13px * var(--type-scale));font-weight:600;line-height:1;letter-spacing:0;cursor:pointer;transition:background var(--t-fast)}
.btn:hover{background:var(--accent-hover)}
.btn:active{opacity:.7}
`;

// The page: `title`, and `body`, the markup of what it says, in the catalog `tag`.
function page(tag, t, title, body) {
  return (
    `<!doctype html><html lang="${tag}"><head><meta charset="utf-8">` +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta name="color-scheme" content="light dark">' +
    BUILT.theme_script.html +
    `<title>${escape(`${title} · Cyris`)}</title><style>${STYLE}</style></head><body>` +
    '<header class="site-bar"><div class="site-bar-inner">' +
    `<a class="brand" href="/login">${BRAND}</a>` +
    `<nav class="site-nav" aria-label="${escape(t("legal.nav"))}">` +
    // The legal pages' bar for a reader with no session: Help, Privacy and Terms.
    `<a class="label" href="${HELP_PATH}">${escape(t("legal.help"))}</a>` +
    `<a class="label" href="${PRIVACY_PATH}">${escape(t("legal.privacy"))}</a>` +
    `<a class="label" href="${TERMS_PATH}">${escape(t("legal.terms"))}</a>` +
    "</nav></div></header>" +
    `<main class="page"><div class="page-head"><h1 class="display">${escape(title)}</h1></div>` +
    `<div class="doc">${body}</div></main></body></html>`
  );
}

// The sentence with the support address in it as a mail link.
const withSupport = (text) =>
  escape(text).replaceAll(LEGAL.contacts.support, `<a href="mailto:${LEGAL.contacts.support}">${LEGAL.contacts.support}</a>`);

const json = (body, status, headers = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...PRIVATE_HEADERS, ...headers },
  });

// Answers GET, HEAD or POST on UNSUBSCRIBE_PATH, any other method with 405. `off(token)` is the
// registry's `unsubscribe`, which the route never reads the answer of. The form has no `action`, so
// it posts to the address the page was opened at, token and all, and the page is the same for every
// token. A registry that cannot be reached is a 503 with no body of the page's, and says nothing of
// the token.
export async function handleUnsubscribe(request, { off }) {
  if (!["GET", "HEAD", "POST"].includes(request.method)) {
    return json({ error: `${UNSUBSCRIBE_PATH} takes GET, HEAD or POST` }, 405, { Allow: "GET, HEAD, POST" });
  }
  const tag = acceptedCatalogTag(request.headers.get("Accept-Language"), Object.keys(CATALOGS));
  const t = translator(tag);
  let html;
  if (request.method === "POST") {
    try {
      await off(new URL(request.url).searchParams.get("token"));
    } catch {
      console.error("unsubscribe: the registry was not reached");
      return json({ error: "try again later" }, 503);
    }
    html = page(
      tag,
      t,
      t("unsubscribe.done_title"),
      `<p>${escape(t("unsubscribe.done"))}</p><p>${withSupport(t("unsubscribe.back_on", { support: LEGAL.contacts.support }))}</p>`,
    );
  } else {
    html = page(
      tag,
      t,
      t("unsubscribe.title"),
      `<p>${escape(t("unsubscribe.what"))}</p><form method="post"><button class="btn" type="submit">${escape(t("unsubscribe.button"))}</button></form>`,
    );
  }
  return new Response(request.method === "HEAD" ? null : html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      Vary: "Accept-Language",
      "Content-Security-Policy": await legalPolicy({ style: STYLE, formAction: "'self'" }),
      ...PRIVATE_HEADERS,
    },
  });
}
