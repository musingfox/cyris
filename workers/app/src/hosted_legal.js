// The hosted service's privacy policy and terms of service, and its help page, readable by anyone,
// signed in or not. Every fact the pages state must stay true of the code and configuration: a
// change to what the hosted Worker stores, where, or who receives it changes these pages in the same
// commit. A number the Worker holds is read from where the Worker holds it, and the rest from
// hosted_legal.json. A recipient is named by its category, never by its provider, product or model:
// the provider within a category may change (product owner, 2026-12-02). Google and Claude are the
// exceptions: the sign-in's Continue with Google and Continue with Claude buttons name them, so the
// policy names Google (`privacy.recipient_google`, ADR-0103) and Anthropic, which runs Claude
// (`privacy.recipient_claude`, ADR-0105), as recipients of what a reader's use of each tells them.
// No workerd-only imports: vitest runs this under Node.
//
//   GET /help       how to add each kind of source, votes, publish times, how to connect an AI tool to
//                   the reader host's /mcp, whom to write to, and the feedback link (ADR-0062,
//                   hosted_feedback.js)
//   GET /privacy    the privacy policy
//   GET /terms      the terms of service
//
// Traditional Chinese is the authoritative text and English a translation (product owner,
// 2026-11-24). Each page shows both on the one URL, the Chinese first, each block tagged with its
// own `lang`, and says on both that the Chinese prevails. No language is chosen for the body: the
// page is read before any sign-in, and a body picked by Accept-Language would show some readers a
// translation without the text it defers to. The help page is laid out the same way, but is no
// legal text: it names no authoritative language and no date of change.
// The page's chrome, its site bar and the Feedback mail the bar opens, follows the reader (product
// owner, 2026-12-04): the interface language of the session's tenant when the request carries a live one,
// which the router reads (hosted_router.js) and hands in as `reader`, else the catalog the
// `Accept-Language` header reaches (ADR-0027), else English. The answer therefore varies by cookie
// and header, and is never stored by a cache.
// The site bar's links are decided by that session alone (product owner, 2026-12-04): a signed-in reader
// gets Archive, Settings, Feedback and Sign out, the settings page's links, after Help, Privacy and
// Terms, and no Sign in; a reader with none gets Help, Privacy, Terms, Feedback and Sign in.
// Every string is a key of src/cyris/locales/en.json with its zh-Hant entry (ADR-0027).

import PALETTES from "../../../src/cyris/adapters/output/palettes.json";
import BUILT from "./shared_settings.build.json";
import LANGUAGES from "../../../src/cyris/service_layer/languages.json";
import { AUDIT_KEPT_DAYS } from "./hosted_audit.js";
import { feedbackHref, feedbackWhen, pageAddress } from "./hosted_feedback.js";
import LEGAL from "./hosted_legal.json";
import { MCP_PATH } from "./hosted_mcp.js";
import { ARCHIVE_PAGE, PRIVATE_HEADERS } from "./hosted_pages.js";
import {
  CONSENT_TTL_MS,
  GOOGLE_FLOW_TTL_MS,
  INVITE_TTL_MS,
  RESUME_TTL_MS,
  SESSION_COOKIE,
  SESSION_TTL_MS,
  SIGN_IN_TTL_MS,
} from "./hosted_session.js";
import { CATALOGS, translator } from "./hosted_settings.js";
import { POLICY, acceptedCatalogTag } from "./hosted_settings_rules.js";

export const HELP_PATH = "/help";
export const PRIVACY_PATH = "/privacy";
export const TERMS_PATH = "/terms";
// The settings page and the sign-out the signed-in bar links, as the settings page's own bar has them
// (SHARED_PAGE in hosted_shared_settings.js, which imports this module's graph, so not imported here).
const SETTINGS_PATH = "/settings";
const SIGN_OUT_PATH = "/logout";
// Every page this module serves; the legal ones are the two whose text is a commitment.
export const DOCUMENT_PATHS = new Set([HELP_PATH, PRIVACY_PATH, TERMS_PATH]);

// The authoritative language first, then its translation.
const AUTHORITATIVE = "zh-Hant";
const TRANSLATION = "en";
const DAY_MS = 24 * 60 * 60 * 1000;
// The longest a deleted row stays in the backups: an export's lifetime, and the time R2 may take
// to remove it once expired, in whole days. The account pages and mails state it too
// (hosted_account.js), and the settings page's build (`account_terms` in
// scripts/build_shared_settings.py), which tests/test_build_shared_settings.py holds to this.
export const BACKUP_MOST_DAYS = LEGAL.backup_days + Math.ceil(LEGAL.backup_removal_hours / 24);

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// A sentence, escaped, with each contact address in it made a mail link. The addresses are
// hosted_legal.json's, which hold no character escape() changes.
function linked(text) {
  let html = escape(text);
  for (const address of Object.values(LEGAL.contacts)) {
    html = html.replaceAll(address, `<a href="mailto:${address}">${address}</a>`);
  }
  return html;
}

const paragraph = (text) => `<p>${linked(text)}</p>`;
const section = (heading, body) => `<section><h2 class="heading">${escape(heading)}</h2>${body}</section>`;
const list = (items) => `<ul>${items.map((item) => `<li>${linked(item)}</li>`).join("")}</ul>`;

const contacts = (t) =>
  section(
    t("legal.contact_heading"),
    "<dl>" +
      [
        [t("legal.contact_privacy"), LEGAL.contacts.privacy],
        [t("legal.contact_support"), LEGAL.contacts.support],
        [t("legal.contact_security"), LEGAL.contacts.security],
      ]
        .map(([label, address]) => `<dt>${escape(label)}</dt><dd>${linked(address)}</dd>`)
        .join("") +
      "</dl>",
  );

function privacyBody(t) {
  const sessionDays = String(SESSION_TTL_MS / DAY_MS);
  const deletion = String(LEGAL.deletion_days);
  const answer = { see: String(LEGAL.answer_days.see), change: String(LEGAL.answer_days.change) };
  return (
    paragraph(t("privacy.intro")) +
    section(
      t("privacy.kept_heading"),
      list([
        t("privacy.kept_account"),
        t("privacy.kept_sign_in", { minutes: String(SIGN_IN_TTL_MS / 60_000), inviteDays: String(INVITE_TTL_MS / (24 * 60 * 60 * 1000)), days: sessionDays }),
        t("privacy.kept_google"),
        t("privacy.kept_claude", { grace: String(LEGAL.deletion_grace_days) }),
        t("privacy.kept_denied"),
        t("privacy.kept_digest"),
        t("privacy.kept_newsletters", { days: String(LEGAL.newsletter_hold_days) }),
        t("privacy.kept_spend"),
        t("privacy.kept_logs", { days: String(LEGAL.log_days) }),
        t("privacy.kept_waitlist"),
      ]),
    ) +
    section(t("privacy.where_heading"), paragraph(t("privacy.where"))) +
    section(
      t("privacy.use_heading"),
      paragraph(t("privacy.use")) +
        paragraph(t("privacy.use_mailed", { support: LEGAL.contacts.support })) +
        paragraph(t("privacy.use_followed")) +
        paragraph(t("privacy.required")),
    ) +
    section(
      t("privacy.recipients_heading"),
      list([
        t("privacy.recipient_cloudflare"),
        t("privacy.recipient_anthropic"),
        t("privacy.recipient_embedding"),
        t("privacy.recipient_mcp"),
        t("privacy.recipient_google"),
        t("privacy.recipient_claude"),
        t("privacy.recipient_discord"),
        t("privacy.recipient_browser"),
      ]) + paragraph(t("privacy.recipient_outside")),
    ) +
    section(
      t("privacy.cookies_heading"),
      paragraph(
        t("privacy.cookies", {
          cookie: SESSION_COOKIE,
          days: sessionDays,
          minutes: String(GOOGLE_FLOW_TTL_MS / 60_000),
          toolMinutes: String(RESUME_TTL_MS / 60_000),
          consentMinutes: String(CONSENT_TTL_MS / 60_000),
        }),
      ),
    ) +
    section(t("privacy.operator_heading"), paragraph(t("privacy.operator")) + paragraph(t("privacy.operator_record", { days: String(AUDIT_KEPT_DAYS) }))) +
    section(
      t("privacy.retention_heading"),
      paragraph(
        t("privacy.retention", {
          deletion,
          months: String(LEGAL.inactive_months),
          reminder: String(LEGAL.inactive_reminder_days),
          end: String(LEGAL.end_notice_days),
          days: String(LEGAL.backup_days),
          hours: String(LEGAL.backup_removal_hours),
          most: String(BACKUP_MOST_DAYS),
        }),
      ),
    ) +
    section(
      t("privacy.safeguards_heading"),
      paragraph(t("privacy.safeguards")) + paragraph(t("privacy.security", { security: LEGAL.contacts.security })),
    ) +
    section(
      t("privacy.rights_heading"),
      paragraph(t("privacy.rights", { privacy: LEGAL.contacts.privacy, ...answer, deletion })) +
        paragraph(t("privacy.deletion", { days: deletion, grace: String(LEGAL.deletion_grace_days) })) +
        paragraph(t("privacy.deletion_left")) +
        list([
          t("privacy.deletion_left_backups"),
          t("privacy.deletion_left_logs"),
          t("privacy.deletion_left_outside"),
          t("privacy.deletion_left_runs"),
          t("privacy.deletion_left_deidentified"),
          t("privacy.deletion_left_access"),
        ]) +
        paragraph(t("privacy.deletion_copy")) +
        paragraph(t("privacy.deletion_waitlist", { days: deletion })),
    ) +
    paragraph(t("privacy.changes", { days: String(LEGAL.notice_days) })) +
    contacts(t)
  );
}

function termsBody(t) {
  return (
    paragraph(t("terms.intro")) +
    section(t("terms.beta_heading"), paragraph(t("terms.beta")) + paragraph(t("terms.age"))) +
    section(
      t("terms.availability_heading"),
      paragraph(t("terms.availability")) +
        paragraph(t("terms.end", { days: String(LEGAL.end_notice_days) })) +
        paragraph(t("terms.leave", { privacy: LEGAL.contacts.privacy })),
    ) +
    section(t("terms.use_heading"), paragraph(t("terms.use")) + paragraph(t("terms.content"))) +
    section(t("terms.liability_heading"), paragraph(t("terms.liability"))) +
    section(
      t("terms.law_heading"),
      paragraph(t("terms.law")) +
        paragraph(t("terms.forum", { support: LEGAL.contacts.support })) +
        paragraph(t("terms.severability")),
    ) +
    paragraph(t("terms.changes", { days: String(LEGAL.notice_days) })) +
    contacts(t)
  );
}

// The help page: what a reader does to give their digest each kind of source, with the numbers the
// Worker holds (the hosted policy's source cap, the hold of mail no source takes), then votes,
// publish times and the support address, and a feedback link in the block's own language, which
// holds the member's address when the reader is signed in and leaves it for them to fill when not
// (hosted_feedback.js).
function helpBody(t, here, mcp) {
  return (
    paragraph(t("help.intro")) +
    section(
      t("help.newsletter_heading"),
      paragraph(t("help.newsletter_address")) +
        paragraph(t("help.newsletter_subscribe")) +
        paragraph(t("help.newsletter_source")),
    ) +
    section(
      t("help.gmail_heading"),
      paragraph(t("help.gmail_intro")) +
        paragraph(t("help.gmail_add")) +
        paragraph(t("help.gmail_code")) +
        paragraph(t("help.gmail_held", { days: String(LEGAL.newsletter_hold_days) })) +
        paragraph(t("help.gmail_filter")),
    ) +
    section(t("help.rss_heading"), paragraph(t("help.rss", { max: String(POLICY.max_sources) }))) +
    section(t("help.votes_heading"), paragraph(t("help.votes"))) +
    section(t("help.schedule_heading"), paragraph(t("help.schedule"))) +
    section(
      t("help.ai_heading"),
      paragraph(t("help.ai_intro")) +
        paragraph(t("help.ai_add", { url: mcp })) +
        paragraph(t("help.ai_tools")) +
        list([
          t("help.ai_tool_get_digest"),
          t("help.ai_tool_search_articles"),
          t("help.ai_tool_list_sources"),
          t("help.ai_tool_add_sources"),
          t("help.ai_tool_remove_sources"),
          t("help.ai_tool_get_forwarding_setup"),
        ]),
    ) +
    section(t("help.contact_heading"), paragraph(t("help.contact", { support: LEGAL.contacts.support }))) +
    section(
      t("help.feedback_heading"),
      paragraph(t("help.feedback")) +
        `<p><a class="inline" href="${escape(feedbackHref(t, here))}">${escape(t("site.feedback"))}</a></p>`,
    )
  );
}

// Each page: its path, its title and description, its body, by catalog, and whether it is a legal
// text, whose head names the date it last changed and the language that prevails.
const PAGES = {
  [HELP_PATH]: {
    title: (t) => t("help.title"),
    description: (t) => t("help.description"),
    body: helpBody,
    legal: false,
  },
  [PRIVACY_PATH]: {
    title: (t) => t("privacy.title"),
    description: (t) => t("privacy.description"),
    body: privacyBody,
    legal: true,
  },
  [TERMS_PATH]: {
    title: (t) => t("terms.title"),
    description: (t) => t("terms.description"),
    body: termsBody,
    legal: true,
  },
};

// docs/design/ui-language.md §2's four palettes, each cut to the colour tokens `names` a sheet uses, as
// _tokens.css.j2 declares them: dark-1 on `:root`, each other on its `<html data-theme>`, and light-1
// where the system asks for light and the reader chose none.
export const paletteRules = (names) => {
  const block = (palette, scheme) =>
    `color-scheme:${scheme};` + names.map((name) => `--${name}:${PALETTES[palette][name]}`).join(";");
  return (
    `:root{${block("dark-1", "dark")}}` +
    `:root[data-theme="dark-2"]{${block("dark-2", "dark")}}` +
    `:root[data-theme="light-1"]{${block("light-1", "light")}}` +
    `:root[data-theme="light-2"]{${block("light-2", "light")}}` +
    `@media (prefers-color-scheme: light){:root:not([data-theme]){${block("light-1", "light")}}}`
  );
};

// The tokens of docs/design/ui-language.md §2 the page uses, as _tokens.css.j2 has them
// (tests/test_hosted_settings_policy.py), its colours from the palettes above, and its components as _components.css.j2 draws them: the
// site bar, the label, display, heading, body and small roles, the notice and the section marker
// (§6 *document*). No web font: the page loads nothing from another site.
export const STYLE = `
:root{--iris:#bfe47a;--iris-plate:#11111a;--iris-rim:#2a2a40;
--s-1:4px;--s-2:8px;--s-3:12px;--s-4:16px;--s-5:20px;--s-6:24px;--s-8:32px;--s-12:48px;--s-16:64px;--s-20:80px;
--font-sans:'Geist', system-ui, -apple-system, sans-serif;--font-mono:'Geist Mono', ui-monospace, monospace;
--type-scale:1;--r-tag:999px;--r-field:12px;--t-fast:150ms ease-out;--bar-h:60px;--measure:640px}
${paletteRules(["bg", "bg-elev", "surface-2", "border", "border-strong", "text", "text-dim", "accent", "accent-tint"])}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--bg);color:var(--text);font-family:var(--font-sans)}
.site-bar{position:sticky;top:0;z-index:10;height:var(--bar-h);background:color-mix(in srgb, var(--bg) 88%, transparent);backdrop-filter:blur(24px) saturate(180%);-webkit-backdrop-filter:blur(24px) saturate(180%);border-bottom:1px solid color-mix(in srgb, var(--border-strong) 55%, transparent)}
.site-bar-inner{height:100%;max-width:960px;margin:0 auto;padding:0 var(--s-4);display:flex;align-items:center;justify-content:space-between;gap:var(--s-4)}
.brand{display:flex;align-items:center;gap:var(--s-3);text-decoration:none;color:var(--text)}
.brand-mark{width:20px;height:20px;flex:0 0 auto;fill:var(--iris)}
.brand-mark .plate{fill:var(--iris-plate);stroke:var(--iris-rim)}
.brand-mark .iris{transform-box:fill-box;transform-origin:center;transition:transform .5s cubic-bezier(.2, .7, .2, 1)}
.brand:hover .brand-mark .iris{transform:rotate(30deg)}
.brand-name{font-family:var(--font-sans);font-size:calc(14px * var(--type-scale));font-weight:600;letter-spacing:-.01em;line-height:1}
.site-nav{display:flex;gap:var(--s-5)}
.site-nav a{font-family:var(--font-sans);font-size:calc(13px * var(--type-scale));font-weight:500;letter-spacing:0;line-height:1.5;text-transform:none;text-decoration:none;padding:var(--s-1) 0;transition:color var(--t-fast)}
.site-nav a:hover{color:var(--text)}
.site-nav a[aria-current="page"]{color:var(--text);font-weight:600}
.brand,.site-nav a{position:relative}
.brand::after,.site-nav a::after{content:"";position:absolute;inset:min(0px, calc((100% - 44px) / 2))}
.label{font-family:var(--font-sans);font-weight:500;font-size:calc(12px * var(--type-scale));color:var(--text-dim)}
.page{max-width:960px;margin:0 auto;padding:var(--s-12) var(--s-4) var(--s-20)}
.page-head{display:grid;gap:var(--s-4);margin-bottom:var(--s-12)}
.display{font-weight:600;font-size:calc(clamp(36px, 5.2vw, 56px) * var(--type-scale));line-height:1.06;letter-spacing:-.035em;text-wrap:balance}
html[lang^="zh"] .display{line-height:1.18;letter-spacing:-.015em}
.heading{font-weight:600;font-size:calc(24px * var(--type-scale));letter-spacing:-.025em;line-height:1.3;color:var(--text)}
html[lang^="zh"] .heading{letter-spacing:-.01em}
.small{font-size:calc(14px * var(--type-scale));line-height:1.5;color:var(--text-dim)}
.notice{max-width:var(--measure);padding:var(--s-3) var(--s-4);border-radius:var(--r-field);background:var(--accent-tint);font-size:calc(14px * var(--type-scale));line-height:1.5;display:grid;gap:var(--s-2)}
.versions{display:flex;flex-wrap:wrap;gap:var(--s-5)}
.versions a{padding:var(--s-1) var(--s-3);border:1px solid var(--border-strong);border-radius:var(--r-tag);background:color-mix(in srgb, var(--surface-2) 75%, transparent);font-family:var(--font-sans);font-size:calc(13px * var(--type-scale));letter-spacing:0;text-transform:none;text-decoration:none}
.versions a:hover{color:var(--text)}
.section-marker{display:flex;align-items:center;gap:var(--s-3)}
.section-marker::before{content:"";width:24px;height:1px;background:var(--accent)}
.doc{max-width:var(--measure);font-size:calc(18px * var(--type-scale));line-height:1.65;color:var(--text-dim)}
.doc + .doc{margin-top:var(--s-16);padding-top:var(--s-12);border-top:1px solid color-mix(in srgb, var(--border) 65%, transparent)}
.doc > * + *{margin-top:var(--s-6)}
.doc section > * + *{margin-top:var(--s-3)}
.doc ul{padding-left:var(--s-6);display:grid;gap:var(--s-3)}
.doc dl{display:grid;grid-template-columns:auto 1fr;gap:var(--s-2) var(--s-6)}
.doc dt{color:var(--text)}
.doc a{color:var(--text);overflow-wrap:anywhere;transition:color var(--t-fast)}
.doc a:hover{color:var(--accent)}
:focus-visible{outline:1px solid var(--accent);outline-offset:2px}
@media (max-width:720px){.site-nav{gap:var(--s-3);min-width:0;align-self:stretch;align-items:center;overflow-x:auto;scrollbar-width:none}.site-nav a{flex:none;white-space:nowrap}.page{padding-top:var(--s-8)}.doc dl{grid-template-columns:1fr}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition:none !important;animation:none !important}}
`;

const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
const styleHashes = new Map();

// Stricter than the sign-in pages' policy: no script but the head script every page carries
// (ADR-0114), and the one style block, each by its hash. Nothing may load, post or frame it. A page
// of the same look with a button, the unsubscribe page, names its own sheet, `style`, and
// `formAction` 'self', which its one form needs (hosted_unsubscribe.js, ADR-0125).
export async function legalPolicy({ style = STYLE, formAction = "'none'" } = {}) {
  if (!styleHashes.has(style)) styleHashes.set(style, sha256Base64(style));
  return [
    "default-src 'none'",
    `script-src '${BUILT.theme_script.hash}'`,
    `style-src 'sha256-${await styleHashes.get(style)}'`,
    `form-action ${formAction}`,
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// What the site bar's brand link holds, the mark and the name, which every page of this look draws the same.
export const BRAND = `<svg class="brand-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false"><rect class="plate" x="2" y="2" width="124" height="124" rx="28" stroke-width="4"/><g transform="matrix(.72 0 0 .72 17.92 17.92)"><g class="iris"><path d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(120 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(240 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><circle cx="64" cy="64" r="12"/></g></g></svg><span class="brand-name">Cyris</span>`;

// The site bar's words and the page head's lines, by catalog.
const labels = (t) => ({
  nav: t("legal.nav"),
  help: t("legal.help"),
  feedback: t("site.feedback"),
  privacy: t("legal.privacy"),
  terms: t("legal.terms"),
  signIn: t("legal.sign_in"),
  archive: t("site.archive"),
  settings: t("site.settings"),
  signOut: t("site.sign_out"),
  versions: t("legal.versions"),
});
const headLines = (t) => ({ updated: t("legal.updated", { date: LEGAL.updated }), prevails: t("legal.prevails") });

// `chromeTag`, the catalog the chrome is worded from, `signedIn`, whether the request had a live session,
// the member's `email` for the Feedback mail ("" for a reader with no session), `address`, the page's own,
// `when`, the time it was served for the Feedback mail, and `mcp`, the address of this host's MCP server.
function render(path, { chromeTag, signedIn, email, address, when, mcp }) {
  const page = PAGES[path];
  const chrome = translator(chromeTag);
  const words = labels(chrome);
  const [original, translation] = [translator(AUTHORITATIVE), translator(TRANSLATION)];
  const [originalHead, translationHead] = [headLines(original), headLines(translation)];
  const nav = (href, text) =>
    `<a class="label" href="${href}"${href === path ? ' aria-current="page"' : ""}>${escape(text)}</a>`;
  const here = { url: address, email, when };
  const version = (tag, t) =>
    `<article class="doc" id="${tag}" lang="${tag}">` +
    `<p class="label section-marker" lang="${TRANSLATION}">${escape(LANGUAGES[tag])}</p>` +
    `<h2 class="heading">${escape(page.title(t))}</h2>${page.body(t, here, mcp)}</article>`;
  return (
    `<!doctype html><html lang="${chromeTag}"><head><meta charset="utf-8">` +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta name="color-scheme" content="light dark">' +
    BUILT.theme_script.html +
    `<meta name="description" content="${escape(page.description(chrome))}">` +
    `<title>${escape(`${page.title(original)} · ${page.title(translation)}`)}</title><style>${STYLE}</style></head><body>` +
    '<header class="site-bar"><div class="site-bar-inner">' +
    `<a class="brand" href="${signedIn ? ARCHIVE_PAGE : "/login"}">${BRAND}</a>` +
    `<nav class="site-nav" aria-label="${escape(words.nav)}">` +
    nav(HELP_PATH, words.help) +
    nav(PRIVACY_PATH, words.privacy) +
    nav(TERMS_PATH, words.terms) +
    // A signed-in reader gets the settings page's links in its order, Archive, Settings, Feedback, Sign out,
    // after the document links; an anonymous one, Feedback and Sign in. The page runs no script, so none is hidden.
    (signedIn ? nav(ARCHIVE_PAGE, words.archive) + nav(SETTINGS_PATH, words.settings) : "") +
    `<a class="label feedback-link" href="${escape(feedbackHref(chrome, here))}">${escape(words.feedback)}</a>` +
    (signedIn
      ? `<a class="label signout-link" href="${SIGN_OUT_PATH}">${escape(words.signOut)}</a>`
      : nav("/login", words.signIn)) +
    "</nav></div></header>" +
    '<main class="page"><div class="page-head">' +
    `<h1 class="display" lang="${AUTHORITATIVE}">${escape(page.title(original))}</h1>` +
    `<p class="heading" lang="${TRANSLATION}">${escape(page.title(translation))}</p>` +
    (page.legal
      ? `<p class="small"><span lang="${AUTHORITATIVE}">${escape(originalHead.updated)}</span> · ` +
        `<span lang="${TRANSLATION}">${escape(translationHead.updated)}</span></p>` +
        `<div class="notice"><p lang="${AUTHORITATIVE}">${escape(originalHead.prevails)}</p>` +
        `<p lang="${TRANSLATION}">${escape(translationHead.prevails)}</p></div>`
      : "") +
    `<nav class="versions" aria-label="${escape(words.versions)}">` +
    [AUTHORITATIVE, TRANSLATION].map((tag) => `<a class="label" href="#${tag}" lang="${tag}">${escape(LANGUAGES[tag])}</a>`).join("") +
    "</nav></div>" +
    version(AUTHORITATIVE, original) +
    version(TRANSLATION, translation) +
    "</main></body></html>"
  );
}

// Answers GET or HEAD on one of DOCUMENT_PATHS with its page, and any other method with 405.
// `reader` is `{tag, email, timeZone}` of a live session, which the router read, `tag` being the
// catalog its tenant's interface language reaches and `timeZone` the tenant's schedule zone, or none; with no
// reader the chrome is worded from the `Accept-Language` header and the time is UTC. `now` is the
// clock the Feedback mail's time is read from, injected so a test fixes it. The
// pages are no one's but this reader's to see: `no-store` keeps every cache from holding one, and
// `Vary` names what it was chosen by, for a cache that ignores that. The router adds nothing a
// page needs; the private headers are set here as well, so the page carries them whoever serves it.
const VARY = "Cookie, Accept-Language";

export async function handleLegal(request, reader = null, now = () => new Date()) {
  const path = new URL(request.url).pathname;
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response(JSON.stringify({ error: `${path} takes GET or HEAD` }), {
      status: 405,
      headers: { "Content-Type": "application/json", Allow: "GET, HEAD", "Cache-Control": "no-store", ...PRIVATE_HEADERS },
    });
  }
  const chromeTag = reader?.tag ?? acceptedCatalogTag(request.headers.get("Accept-Language"), Object.keys(CATALOGS));
  const when = feedbackWhen(chromeTag, now(), reader?.timeZone);
  const page = render(path, { chromeTag, signedIn: reader !== null, email: reader?.email ?? "", address: pageAddress(request.url), when, mcp: `${new URL(request.url).origin}${MCP_PATH}` });
  return new Response(request.method === "HEAD" ? null : page, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      Vary: VARY,
      "Content-Security-Policy": await legalPolicy(),
      ...PRIVATE_HEADERS,
    },
  });
}
