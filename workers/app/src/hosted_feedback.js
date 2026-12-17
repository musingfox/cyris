// The hosted edition's feedback link: a `mailto:` to the operator's support address, in the site bar
// of every page a reader sees (the owner, 2026-12-04), and on the help page. Its subject and body
// are a template in the reader's UI language, the catalog the tenant's interface language reaches (ADR-0102),
// with the signed-in member's address, the page the link is on and the time the page was served
// filled in; a document page read with no session leaves the address blank for them to fill, and
// words the template by the request's Accept-Language (hosted_legal.js). The time is the Worker's
// clock at the request, written in the tenant's time zone when the page knows it, else UTC, with
// the zone named beside it. The description of the problem comes last, with room under it to
// write. Every value is percent-encoded (RFC 6068), line breaks as %0D%0A.
// Hosted only: the address is hosted_legal.json's `support`, which no self-hosted page names, and
// the link is added here, by the hosted Worker, to the pages it serves, never by the template the
// self-hosted pages share.
// No workerd-only imports: vitest runs this under Node; HTMLRewriter is a global read when a page
// is rewritten.

import LEGAL from "./hosted_legal.json";
import { translator } from "./hosted_settings.js";

// The template's lines in order, with a blank line between each, and room under the last, which
// asks for a description.
const BREAK = "\r\n";

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// RFC 6068 percent-encoding of one header value: every byte but the unreserved ones, as UTF-8, so
// `&`, `?`, `#`, `=`, `+`, a space and any non-ASCII text cannot end the value or the URL.
// `encodeURIComponent` leaves `!'()*`, which an hfvalue may hold.
const encode = (value) => encodeURIComponent(String(value));

// The zone a time with no known zone is written in.
const DEFAULT_ZONE = "UTC";

// `at` as the template writes it, in `tag`'s language: the date and time in `timeZone`, the tenant's
// IANA zone, followed by that zone's name so the reader of the mail need not guess it. A missing
// zone, or one the runtime does not know, is UTC. Dates are formatted outside the message and
// passed in as a string (ADR-0027).
export function feedbackWhen(tag, at, timeZone) {
  const format = (zone) => new Intl.DateTimeFormat(tag, { timeZone: zone, dateStyle: "medium", timeStyle: "short" }).format(at);
  try {
    if (timeZone) return `${format(timeZone)} ${timeZone}`;
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
  }
  return `${format(DEFAULT_ZONE)} ${DEFAULT_ZONE}`;
}

// The template's subject and body in `t`'s language: `email`, the member's address or "" when the
// page does not know it, `url`, the page the link was on, and `when`, the time the page was served
// as `feedbackWhen` writes it.
export function feedbackTemplate(t, { email = "", url = "", when = "" } = {}) {
  return {
    subject: t("feedback.subject"),
    body: [
      t("feedback.body_email", { email }),
      "",
      t("feedback.body_page", { url }),
      "",
      t("feedback.body_when", { when }),
      "",
      t("feedback.body_problem"),
      "",
      "",
    ].join(BREAK),
  };
}

// The `mailto:` URL: the support address, then the subject and body, each encoded.
export function feedbackHref(t, { email = "", url = "", when = "" } = {}) {
  const { subject, body } = feedbackTemplate(t, { email, url, when });
  return `mailto:${LEGAL.contacts.support}?subject=${encode(subject)}&body=${encode(body)}`;
}

// The page's own address as the template names it: the origin and path, with no query or
// fragment, which hold nothing the support reader needs and may hold a token.
export function pageAddress(requestUrl) {
  const url = new URL(requestUrl);
  return `${url.origin}${url.pathname}`;
}

// The site bar link as markup, worded and addressed for `tag`'s catalog. The class is the bar's
// own link role.
export function feedbackLink(tag, { email = "", url = "", when = "" } = {}) {
  const t = translator(tag);
  return `<a class="label feedback-link" href="${escape(feedbackHref(t, { email, url, when }))}">${escape(t("site.feedback"))}</a>`;
}

// The link before each page's Sign out, which every page a signed-in reader gets holds (the site
// bar of the settings page, the wizard, the digest, raw and archive, and the pending page), so it
// sits last among the bar's links but Sign out, in the same place on all of them. `response` is
// returned as it is when it is no HTML page. `at` is the time the page was served and `timeZone` the
// tenant's, or none.
export function injectFeedback(response, { tag, email, url, at, timeZone }) {
  if (!String(response.headers.get("Content-Type") ?? "").toLowerCase().startsWith("text/html")) return response;
  const html = feedbackLink(tag, { email, url: pageAddress(url), when: feedbackWhen(tag, at, timeZone) });
  return new globalThis.HTMLRewriter()
    .on("a.signout-link", {
      element(link) {
        link.before(html, { html: true });
      },
    })
    .transform(response);
}
