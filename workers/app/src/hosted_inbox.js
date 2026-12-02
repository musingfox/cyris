// A hosted reader's inbox, the settings page's Inbox category: the tenant's newsletter address and
// the newest mail its queue holds that no run has read yet (tenant_inbound.js), so a reader can
// confirm a subscription or a Gmail forward themselves, before the run that reads the mail.
// docs/decisions/0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md.
// No workerd-only imports: vitest runs this under Node.
//
//   GET /api/inbox    {address, messages: [{sender, subject, received_at, text, cut, links, codes}]}
//
// The router has checked the session, and the tenant is the session's (hosted_shared_settings.js):
// nothing in the request names one. Nothing of a mail's markup reaches the page: its HTML is read
// here for its text and its links, and the page sets each as text, and each link as an http(s)
// href it checks again (src/cyris/entrypoints/static/inbox.js). Nothing is kept beyond what the
// queue already holds, for as long as it holds it (privacy.kept_newsletters).

export const INBOX_API = "/api/inbox";

// grade A: a page of mail, more than a reader confirming a few subscriptions has waiting at once,
// and few enough that the answer stays small; the queue holds up to MAX_QUEUED (tenant_inbound.js).
export const INBOX_SHOWN = 20;
// grade A: a confirmation mail's text whole, and the first screens of an issue, which the digest,
// not this page, is for.
export const TEXT_SHOWN = 4000;
// grade A: every link of a confirmation mail; an issue's dozens past it are the digest's to show.
export const LINKS_SHOWN = 20;
// grade A: a confirmation mail carries one code, and this leaves room for a stray number or two.
export const CODES_SHOWN = 5;

// A confirmation code as mailers send one: 6 to 10 digits standing alone, so a year, a time or
// a date's parts are none. Read from the subject and the text with every link taken out.
const CODE = /(?<![\p{L}\p{N}])\p{Nd}{6,10}(?![\p{L}\p{N}])/gu;
// A link written out in a mail's text, up to the first space or bracket; its trailing
// punctuation is the sentence's.
const TEXT_LINK = /https?:\/\/[^\s<>"'()[\]{}]+/gi;
const TRAILING = /[.,;:!?]+$/;
// The blocks of an HTML part that hold no text a reader sees.
const HIDDEN = /<(head|script|style|template|noscript)\b[^>]*>[\s\S]*?<\/\1\s*>/gi;
const COMMENT = /<!--[\s\S]*?-->/g;
// The tags that end a line.
const LINE_END = /<(?:br|\/p|\/div|\/tr|\/li|\/h[1-6]|\/blockquote|\/table)\b[^>]*>/gi;
const TAG = /<[^>]*>/g;
const ANCHOR = /<a\b[^>]*?\shref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>([\s\S]*?)<\/a\s*>/gi;
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

const decode = (text) =>
  text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, name) => {
    if (name[0] !== "#") return ENTITIES[name.toLowerCase()] ?? whole;
    const point = name[1] === "x" || name[1] === "X" ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
    return point > 0 && point <= 0x10ffff ? String.fromCodePoint(point) : whole;
  });

// Spaces run together, and blank lines at most one.
const tidy = (text) =>
  text
    .replace(/[^\S\n]+/g, " ")
    .replace(/ *\n */g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

// An HTML part's text: what a reader of the mail sees, its lines kept, every tag and what the
// hidden blocks hold dropped.
export function htmlText(html) {
  return tidy(decode(String(html).replace(HIDDEN, " ").replace(COMMENT, " ").replace(LINE_END, "\n").replace(TAG, " ")));
}

// `url` as an http(s) URL the page may link, or null: any other scheme, a mailto:, a javascript:
// or a relative one, is none.
export function webLink(url) {
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

// The mail's links, its HTML part's anchors first, with their text, then those its text writes
// out; each once, the first time it is seen.
function linksOf(html, text) {
  const found = [];
  for (const [, double, single, bare, inner] of String(html).matchAll(ANCHOR)) {
    found.push({ url: decode(double ?? single ?? bare), text: htmlText(inner) });
  }
  for (const [written] of text.matchAll(TEXT_LINK)) found.push({ url: written.replace(TRAILING, ""), text: "" });
  const links = new Map();
  for (const { url, text: words } of found) {
    const href = webLink(url);
    if (href && !links.has(href)) links.set(href, { url: href, text: words });
  }
  return [...links.values()].slice(0, LINKS_SHOWN);
}

function codesOf(...texts) {
  const codes = new Set();
  for (const text of texts) for (const [code] of text.replace(TEXT_LINK, " ").matchAll(CODE)) codes.add(code);
  return [...codes].slice(0, CODES_SHOWN);
}

// One `newsletters` row as the inbox shows it: its text part, or its HTML part's text when it has
// none, cut at TEXT_SHOWN; its links and its codes, read from the whole mail.
export function mailView({ sender, subject, text, html, received_at }) {
  const plain = tidy(String(text ?? ""));
  const whole = plain || htmlText(html ?? "");
  return {
    sender,
    subject,
    received_at,
    text: whole.slice(0, TEXT_SHOWN),
    cut: whole.length > TEXT_SHOWN,
    links: linksOf(html ?? "", whole),
    codes: codesOf(String(subject ?? ""), whole),
  };
}

// A domain the address can be written on: two or more labels, and nothing else.
const DOMAIN = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;

// `GET /api/inbox`, for the session's tenant: `address()`, the registry's `{address}` for it or
// null, `domain`, the inbound domain the operator routes to this Worker, and `mail(limit)`, the
// newest `newsletters` rows of its own object (TenantDb.inbox). With no address, or no domain to
// write it on, the address is null and the page says it is not ready.
export async function inboxAnswer({ address, domain, mail }) {
  const held = await address();
  const shown = held && typeof domain === "string" && DOMAIN.test(domain) ? `${held.address}@${domain.toLowerCase()}` : null;
  return { address: shown, messages: (await mail(INBOX_SHOWN)).map(mailView) };
}
