// The words and the look of the mail that carries a sign-in link: the reader's own ask, from /login,
// and the operator's invitation, the address's first link (hosted_login.js `createSignIn`); and of the
// notice that a Google or a Claude account was linked to an address (`createLinkedMail`, ADR-0103,
// ADR-0105). Each is a plain-text part that says everything alone and an HTML part that says the
// same, which the Email Service binding sends together (`text` and `html`,
// https://developers.cloudflare.com/email-service/api/send-emails/workers-api/).
// No workerd-only imports: vitest runs this under Node.
//
// The HTML follows docs/design/ui-language.md §6 *email*: light by default from the §2 light palette,
// the §2 dark tokens under `prefers-color-scheme: dark`, one column at `--measure` with no breakpoint.
// Its layout is in inline styles alone; the one <style> only recolours, so a client that drops it shows
// the light mail whole. It loads nothing: no image, font, script or stylesheet, and its only links are
// on the reader host. Every string is a key of src/cyris/locales/en.json with its zh-Hant entry
// (ADR-0027); the caller picks the catalog.

import LIGHT from "../../../src/cyris/adapters/output/email_palette.json";
import { HELP_PATH, PRIVACY_PATH, TERMS_PATH } from "./hosted_legal.js";
import { INVITE_TTL_MS, SIGN_IN_TTL_MS } from "./hosted_session.js";
import { translator } from "./hosted_settings.js";

const MINUTES = String(SIGN_IN_TTL_MS / 60_000);
const INVITE_DAYS = String(INVITE_TTL_MS / (24 * 60 * 60 * 1000));

// The §2 tokens the mail uses, as _tokens.css.j2 has them (tests/test_hosted_settings_policy.py): the
// dark colours, and the spacing, radius and measure every theme shares.
const TOKENS = {
  bg: "#07070a",
  border: "#1f1f2e",
  text: "#ebebf2",
  "text-dim": "#8a8aa0",
  accent: "#c6ff3d",
  "accent-tint": "rgba(198, 255, 61, 0.07)",
  "s-1": "4px",
  "s-2": "8px",
  "s-3": "12px",
  "s-4": "16px",
  "s-5": "20px",
  "s-6": "24px",
  "s-8": "32px",
  "s-12": "48px",
  "r-control": "6px",
  measure: "640px",
};
// `--font-sans` and `--font-mono` with mail-safe faces before the generic family: no web font is
// loaded, so Geist shows only where it is installed, and a client without `system-ui` (Outlook on
// Windows) gets Segoe UI or Arial rather than its serif default.
const SANS = "'Geist', system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif";
const MONO = "'Geist Mono', ui-monospace, Menlo, Consolas, monospace";

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The colours each class takes, from a palette: inline from the light one, and again from the dark
// tokens under the media query.
const colours = (c) => ({
  "m-page": `background-color:${c.bg};color:${c.text}`,
  "m-text": `color:${c.text}`,
  "m-dim": `color:${c["text-dim"]}`,
  "m-link": `color:${c.accent}`,
  "m-mark": `border-color:${c.accent};color:${c.accent}`,
  "m-button": `background-color:${c.accent};border-color:${c.accent};color:${c.bg}`,
  "m-notice": `background-color:${c["accent-tint"]};border-left-color:${c.accent};color:${c.text}`,
  "m-rule": `border-top-color:${c.border}`,
});
const LIGHT_COLOURS = colours(LIGHT.light);
const DARK_STYLE =
  "@media (prefers-color-scheme: dark){" +
  Object.entries(colours(TOKENS))
    .map(([name, rules]) => `.${name}{${rules.replaceAll(";", " !important;")} !important}`)
    .join("") +
  "}";

// An element with its layout and its light colours inline, and the class the dark rules recolour.
const styled = (tag, name, layout, body, attributes = "") =>
  `<${tag}${attributes} class="${name}" style="${[layout, LIGHT_COLOURS[name]].filter(Boolean).join(";")}">${body}</${tag}>`;

// The §3 roles the mail draws, at the baseline (§6 *email*: no type scale reaches a mail).
const LABEL = `font-family:${MONO};font-weight:500;font-size:12px;line-height:18px;text-transform:uppercase;letter-spacing:.1em`;
const HEADING = `font-family:${SANS};font-weight:600;font-size:24px;line-height:1.3;letter-spacing:-.015em;margin:0 0 ${TOKENS["s-5"]}`;
const BODY = `font-family:${SANS};font-weight:400;font-size:18px;line-height:1.65;margin:0 0 ${TOKENS["s-5"]}`;
const SMALL = `font-family:${SANS};font-weight:400;font-size:14px;line-height:1.5;margin:0 0 ${TOKENS["s-5"]}`;

// A sentence, escaped, with `url` in it made a link.
const linked = (sentence, url) =>
  escape(sentence).replaceAll(escape(url), styled("a", "m-link", "text-decoration:underline;word-break:break-all", escape(url), ` href="${escape(url)}"`));

const paragraph = (role, name, html) => styled("p", name, role, html);

// The primary button (§4), a real link, then the link itself for a client that draws no button.
const button = (t, link) =>
  `<p style="margin:0 0 ${TOKENS["s-3"]}">` +
  styled(
    "a",
    "m-button",
    `${LABEL};display:inline-block;padding:${TOKENS["s-3"]} ${TOKENS["s-5"]};border:1px solid;border-radius:${TOKENS["r-control"]};text-decoration:none`,
    escape(t("sign_in.mail_button")),
    ` href="${escape(link)}"`,
  ) +
  "</p>" +
  paragraph(SMALL, "m-dim", `${escape(t("sign_in.mail_paste"))}<br>${linked(link, link)}`);

// The footer (§4): the reader host's help, privacy policy and terms, in the label role.
const footer = (links) =>
  styled(
    "p",
    "m-rule",
    `${LABEL};margin:${TOKENS["s-12"]} 0 0;padding:${TOKENS["s-5"]} 0 0;border-top:1px solid`,
    links
      .map(([label, url]) => styled("a", "m-dim", "text-decoration:underline", escape(label), ` href="${escape(url)}"`))
      .join(styled("span", "m-dim", "", " · ")),
  );

function mailDocument(tag, title, body) {
  return (
    `<!doctype html><html lang="${escape(tag)}"><head><meta charset="utf-8">` +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">' +
    `<title>${escape(title)}</title><style>:root{color-scheme:light dark}${DARK_STYLE}</style></head>` +
    styled(
      "body",
      "m-page",
      "margin:0;padding:0",
      '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>' +
        styled(
          "td",
          "m-page",
          `padding:${TOKENS["s-8"]} ${TOKENS["s-4"]} ${TOKENS["s-12"]}`,
          `<div style="max-width:${TOKENS.measure};margin:0 auto;font-family:${SANS}">` +
            styled(
              "p",
              "m-dim",
              `${LABEL};margin:0 0 ${TOKENS["s-5"]}`,
              styled("span", "m-mark", `display:inline-block;width:8px;height:8px;border:4px solid;border-radius:50%;background-image:radial-gradient(circle,currentColor 2px,transparent 2.5px);vertical-align:-4px;margin-right:${TOKENS["s-2"]}`, "") + "Cyris",
            ) +
            body +
            "</div>",
        ) +
        "</tr></table>",
    ) +
    "</html>"
  );
}

// The mail for `link`, the confirm page's URL with the token in its fragment, on the reader host
// `domain`, worded in the catalog `tag`: `{subject, text, html}`. An invitation says who it is from,
// what cyris does and what the beta is, and has no line for a mail the reader did not ask for: the
// operator asked. The reader's own ask keeps the words it always had.
export function signInMessage({ link, domain, invitation = false, tag }) {
  const t = translator(tag);
  const login = `https://${domain}/login`;
  const help = `https://${domain}${HELP_PATH}`;
  const privacy = `https://${domain}${PRIVACY_PATH}`;
  const terms = `https://${domain}${TERMS_PATH}`;

  if (!invitation) {
    const subject = t("sign_in.mail_subject");
    const [open, once, later] = [
      t("sign_in.mail_open"),
      t("sign_in.mail_once", { minutes: MINUTES }),
      t("sign_in.mail_later", { login }),
    ];
    const text = [
      open,
      link,
      once,
      later,
      [t("sign_in.mail_privacy", { url: privacy }), t("sign_in.mail_terms", { url: terms })].join("\n"),
    ].join("\n\n");
    const body =
      styled("h1", "m-text", HEADING, escape(subject)) +
      paragraph(BODY, "m-dim", escape(open)) +
      button(t, link) +
      paragraph(BODY, "m-dim", escape(once)) +
      paragraph(BODY, "m-dim", linked(later, login)) +
      footer([
        [t("sign_in.mail_privacy_link"), privacy],
        [t("sign_in.mail_terms_link"), terms],
      ]);
    return { subject, text, html: mailDocument(tag, subject, body) };
  }

  const subject = t("sign_in.invite_subject");
  const [heading, what, beta, open, once] = [
    t("sign_in.invite_heading"),
    t("sign_in.invite_what"),
    t("sign_in.invite_beta"),
    t("sign_in.invite_open"),
    t("sign_in.invite_once", { days: INVITE_DAYS, login }),
  ];
  const text = [
    heading,
    what,
    beta,
    open,
    link,
    once,
    [t("sign_in.mail_help", { url: help }), t("sign_in.mail_privacy", { url: privacy }), t("sign_in.mail_terms", { url: terms })].join("\n"),
  ].join("\n\n");
  const body =
    styled("h1", "m-text", HEADING, escape(heading)) +
    paragraph(BODY, "m-dim", escape(what)) +
    // The notice (§4): a 2px edge and a tint, the accent's, since the beta is news and no error.
    paragraph(
      `${SMALL};margin:0 0 ${TOKENS["s-6"]};padding:${TOKENS["s-2"]} ${TOKENS["s-3"]};border-left:2px solid`,
      "m-notice",
      escape(beta),
    ) +
    paragraph(BODY, "m-dim", escape(open)) +
    button(t, link) +
    paragraph(BODY, "m-dim", linked(once, login)) +
    footer([
      [t("sign_in.mail_help_link"), help],
      [t("sign_in.mail_privacy_link"), privacy],
      [t("sign_in.mail_terms_link"), terms],
    ]);
  return { subject, text, html: mailDocument(tag, subject, body) };
}

// The mail that tells an address a Google account was linked to its sign-in (ADR-0103), sent each
// time an account is newly bound to it, by a mailed link's confirm step or from the settings page:
// when, in UTC, and, for a reader who did not do it, the settings page to unlink it on and the
// support address to write to, each an absolute link. `{subject, text, html}`, worded in `tag`.
export function googleLinkedMessage({ domain, at, support, tag }) {
  return linkedMessage({ domain, at, support, tag }, (t, time, settings) => [
    t("sign_in.google_mail_subject"),
    t("sign_in.google_mail_linked", { time }),
    t("sign_in.google_mail_not_you", { settings, support }),
  ]);
}

// The same for a Claude account (ADR-0105).
export function claudeLinkedMessage({ domain, at, support, tag }) {
  return linkedMessage({ domain, at, support, tag }, (t, time, settings) => [
    t("sign_in.claude_mail_subject"),
    t("sign_in.claude_mail_linked", { time }),
    t("sign_in.claude_mail_not_you", { settings, support }),
  ]);
}

// A linked notice: `words(t, time, settings)` answers its subject, what happened and what to do if
// it was not the reader, each a literal key of the catalog, so every string stays one the catalog
// tests read.
function linkedMessage({ domain, at, support, tag }, words) {
  const t = translator(tag);
  const settings = `https://${domain}/settings#account`;
  const privacy = `https://${domain}${PRIVACY_PATH}`;
  const terms = `https://${domain}${TERMS_PATH}`;
  const [subject, linkedAt, notYou] = words(t, at.toISOString().slice(0, 16).replace("T", " "), settings);
  const text = [linkedAt, notYou, [t("sign_in.mail_privacy", { url: privacy }), t("sign_in.mail_terms", { url: terms })].join("\n")].join("\n\n");
  const mailto = styled("a", "m-link", "text-decoration:underline", escape(support), ` href="mailto:${escape(support)}"`);
  const body =
    styled("h1", "m-text", HEADING, escape(subject)) +
    paragraph(BODY, "m-dim", escape(linkedAt)) +
    paragraph(BODY, "m-dim", linked(notYou, settings).replace(escape(support), mailto)) +
    footer([
      [t("sign_in.mail_privacy_link"), privacy],
      [t("sign_in.mail_terms_link"), terms],
    ]);
  return { subject, text, html: mailDocument(tag, subject, body) };
}
