// A hosted reader's inbox, the settings page's Inbox category: the tenant's newsletter address and
// the newest mail its queue holds that no run has read yet (tenant_inbound.js), so a reader can
// confirm a subscription or a Gmail forward themselves, before the run that reads the mail; and
// beside a forward of theirs a run held for want of its original sender, a notice saying how to
// forward it again (`noticeOf`). Nothing is mailed or posted about it: the Inbox alone shows it.
// docs/decisions/0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md.
// No workerd-only imports: vitest runs this under Node.
//
//   GET /api/inbox    {address, messages: [{sender, subject, received_at, text, cut, links, codes, confirm, notice}]}
//
// The router has checked the session, and the tenant is the session's (hosted_shared_settings.js):
// nothing in the request names one. Nothing of a mail's markup reaches the page: its HTML is read
// here for its text and its links, and the page sets each as text, and each link as an http(s)
// href it checks again (src/cyris/entrypoints/static/inbox.js). Nothing is kept beyond what the
// queue already holds, for as long as it holds it (privacy.kept_newsletters).

import HINTS from "./hosted_inbox_hints.json" with { type: "json" };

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

// grade A: as much of a part as is read, a few times a confirmation mail's HTML and far under a
// stored record's MAX_RECORD_BYTES (hosted_inbound.js), so reading a page of mail stays a few
// milliseconds of the Worker's CPU whatever a sender put in it.
export const MAIL_READ = 200_000;

// A confirmation code as mailers send one: 6 to 10 digits standing alone, so a year, a time or
// a date's parts are none. Read from the subject and the text with every link taken out.
const CODE = /(?<![\p{L}\p{N}])\p{Nd}{6,10}(?![\p{L}\p{N}])/gu;
// The marks a CJK sentence ends with and a URL never holds unescaped: a full stop, comma,
// enumeration comma, semicolon, exclamation and question mark. Chinese and Japanese put no space
// after one, so a link written in the text ends at the first of them, and not only at the last
// character. The colon `：` is none of them: it ends no link, and only a trailing one is trimmed.
const FULLWIDTH_STOPS = "。，、；！？";
// Full-width brackets and quotes, which end a link as the ASCII ones do (the class below holds
// `()[]{}` and both quotes), so the same text cuts at the same place in either width.
const FULLWIDTH_BRACKETS = "（）［］｛｝「」『』【】《》〈〉";
// A link written out in a mail's text, up to the first space, bracket or full-width stop; its
// trailing ASCII punctuation is the sentence's (`trimStops`).
const TEXT_LINK = new RegExp(`https?://[^\\s<>"'()[\\]{}${FULLWIDTH_STOPS}${FULLWIDTH_BRACKETS}]+`, "gi");
// A link and whatever is written against it without a space, which is the cut-off tail of a URL
// when a stop or bracket ended the match; none of it is read for a code.
const LINK_TOKEN = /https?:\/\/\S+/gi;
const STOPS = ".,;:!?：";
// The blocks of an HTML part that hold no text a reader sees: dropped up to their closing tag.
const HIDDEN = new Set(["head", "script", "style", "template", "noscript"]);
// The tags that end a line, by name, `/` first for a closing one.
const LINE_END = new Set(["br", "/p", "/div", "/tr", "/li", "/h1", "/h2", "/h3", "/h4", "/h5", "/h6", "/blockquote", "/table"]);
// A tag's name, read from inside its `<` and `>`; anything else after a `<` is text.
const TAG_NAME = /^(\/?)([a-z][a-z0-9]{0,15})(?![a-z0-9])/;
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

// No pattern here backtracks over more than a bounded run, and the HTML is scanned once with
// indexOf: a sender's unclosed tag, comment or quote costs a single pass, never one per position.
const decode = (text) =>
  text.replace(/&(#x[0-9a-f]{1,6}|#\d{1,7}|[a-z]{1,8});/gi, (whole, name) => {
    if (name[0] !== "#") return ENTITIES[name.toLowerCase()] ?? whole;
    const point = name[1] === "x" || name[1] === "X" ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
    return point > 0 && point <= 0x10ffff ? String.fromCodePoint(point) : whole;
  });

// Spaces run together, and blank lines at most one.
const tidy = (text) =>
  text
    .replace(/[^\S\n]+/g, " ")
    .replace(/ ?\n ?/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

// `text` with ASCII letters lower-cased and nothing else changed, so an index into one is an index
// into the other (`toLowerCase` can change a string's length).
const asciiLower = (text) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase());

// The value of the first `href` attribute of a tag's inside, or null.
function hrefOf(tag, lower) {
  for (let at = lower.indexOf("href"); at >= 0; at = lower.indexOf("href", at + 4)) {
    if (at === 0 || !/\s/.test(tag[at - 1])) continue;
    let i = at + 4;
    while (i < tag.length && /\s/.test(tag[i])) i++;
    if (tag[i] !== "=") continue;
    i++;
    while (i < tag.length && /\s/.test(tag[i])) i++;
    const quote = tag[i] === '"' || tag[i] === "'" ? tag[i] : null;
    if (quote) {
      const close = tag.indexOf(quote, i + 1);
      return tag.slice(i + 1, close < 0 ? tag.length : close);
    }
    let end = i;
    while (end < tag.length && !/\s/.test(tag[end])) end++;
    return tag.slice(i, end);
  }
  return null;
}

// An HTML part read once, front to back: the text a reader of the mail sees, its lines kept, every
// tag and what the hidden blocks and comments hold dropped; and its anchors, each with its text. An
// unclosed comment, hidden block or tag ends the part where it opens.
export function readHtml(html) {
  const source = String(html).slice(0, MAIL_READ);
  const lower = asciiLower(source);
  const anchors = [];
  let out = "";
  let open = null;
  let i = 0;
  while (i < source.length) {
    const lt = source.indexOf("<", i);
    if (lt < 0) {
      out += source.slice(i);
      break;
    }
    out += source.slice(i, lt);
    if (lower.startsWith("<!--", lt)) {
      const end = source.indexOf("-->", lt + 4);
      if (end < 0) break;
      out += " ";
      i = end + 3;
      continue;
    }
    const name = TAG_NAME.exec(lower.slice(lt + 1, lt + 18));
    if (!name) {
      out += "<";
      i = lt + 1;
      continue;
    }
    const gt = source.indexOf(">", lt + 1);
    if (gt < 0) break;
    const [, slash, tagName] = name;
    if (!slash && HIDDEN.has(tagName)) {
      const close = lower.indexOf(`</${tagName}`, gt + 1);
      const end = close < 0 ? -1 : source.indexOf(">", close);
      if (end < 0) break;
      out += " ";
      i = end + 1;
      continue;
    }
    if (tagName === "a" && !slash) {
      const href = hrefOf(source.slice(lt + 1, gt), lower.slice(lt + 1, gt));
      open = href === null ? null : { href, from: out.length };
    } else if (tagName === "a" && open) {
      anchors.push({ url: decode(open.href), text: tidy(decode(out.slice(open.from))) });
      open = null;
    }
    out += LINE_END.has(slash + tagName) ? "\n" : " ";
    i = gt + 1;
  }
  return { text: tidy(decode(out)), anchors };
}

// A link written in text without the sentence's stops after it.
function trimStops(link) {
  let end = link.length;
  while (end > 0 && STOPS.includes(link[end - 1])) end--;
  return link.slice(0, end);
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
function linksOf(anchors, text) {
  const found = [...anchors];
  for (const [written] of text.matchAll(TEXT_LINK)) found.push({ url: trimStops(written), text: "" });
  const links = new Map();
  for (const { url, text: words } of found) {
    const href = webLink(url);
    if (href && !links.has(href)) links.set(href, { url: href, text: words });
  }
  return [...links.values()].slice(0, LINKS_SHOWN);
}

// Gmail's forwarding verification, whose sender, link host and link path are data
// (hosted_inbox_hints.json): the one mail whose link the Inbox puts first, under its own label.
const GMAIL = HINTS.gmail_forwarding;

// The confirmation link of Gmail's forwarding verification, or null. Only a mail from Gmail's
// verification sender, and only an https link on Gmail's own domain with the verification path,
// so a stranger's "Verify your account" link or a newsletter's own confirm link is never put under
// the page's label. A message in some languages may hold this link and no code.
function confirmLink(sender, links) {
  if (String(sender ?? "").trim().toLowerCase() !== GMAIL.sender) return null;
  return (
    links.find((link) => {
      const url = new URL(link.url);
      const host = url.hostname.toLowerCase();
      return (
        url.protocol === "https:" &&
        (host === GMAIL.host || host.endsWith(`.${GMAIL.host}`)) &&
        url.pathname.toLowerCase().includes(GMAIL.path_hint)
      );
    }) ?? null
  );
}

function codesOf(...texts) {
  const codes = new Set();
  for (const text of texts) for (const [code] of text.replace(LINK_TOKEN, " ").matchAll(CODE)) codes.add(code);
  return [...codes].slice(0, CODES_SHOWN);
}

// The `held_reason` a run writes with `held_at` for the reader's own forward whose original sender
// it could not read (HOLD_UNREAD_FORWARD in src/cyris/adapters/fetch/newsletter_worker_source.py):
// the one hold the reader can mend by forwarding again.
export const UNREAD_FORWARD = "unread_forward";

// Whether a row's `skipped_attachments`, the JSON list record.js keeps, names any type.
function skippedAny(listed) {
  try {
    const types = JSON.parse(listed ?? "null");
    return Array.isArray(types) && types.length > 0;
  } catch {
    return false;
  }
}

// The one notice a mail's card shows, or null: for a forward a run held as UNREAD_FORWARD,
// `attachment` when the mail carried an attachment record.js could not read as the original
// message, else `sender`. A mail no run has held, or one held for any other reason, has none.
export function noticeOf({ held_reason, skipped_attachments }) {
  if (held_reason !== UNREAD_FORWARD) return null;
  return skippedAny(skipped_attachments) ? "attachment" : "sender";
}

// One `newsletters` row as the inbox shows it: its text part, or its HTML part's text when it has
// none, cut at TEXT_SHOWN; its links and its codes, read from the first MAIL_READ characters of
// each part; and its `noticeOf`.
export function mailView({ sender, subject, text, html, received_at, held_reason, skipped_attachments }) {
  const read = readHtml(html ?? "");
  const plain = tidy(String(text ?? "").slice(0, MAIL_READ));
  const whole = plain || read.text;
  const links = linksOf(read.anchors, whole);
  return {
    sender,
    subject,
    received_at,
    text: whole.slice(0, TEXT_SHOWN),
    cut: whole.length > TEXT_SHOWN || String((plain ? text : html) ?? "").length > MAIL_READ,
    links,
    codes: codesOf(String(subject ?? "").slice(0, MAIL_READ), whole),
    confirm: confirmLink(sender, links),
    notice: noticeOf({ held_reason, skipped_attachments }),
  };
}

// A domain the address can be written on: two or more labels, and nothing else.
const DOMAIN = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;

// The session's tenant's newsletter address as its Inbox shows it: `address()`, the registry's
// `{address}` for it or null, written on `domain`, the inbound domain the operator routes to this
// Worker. With no address, or no domain to write it on, null: the page says it is not ready. The
// tour's demo Inbox shows the same (hosted_tour.js, ADR-0100).
export async function inboxAddress({ address, domain }) {
  const held = await address();
  return held && typeof domain === "string" && DOMAIN.test(domain) ? `${held.address}@${domain.toLowerCase()}` : null;
}

// `GET /api/inbox`, for the session's tenant: its address (`inboxAddress`), and `mail(limit)`, the
// newest `newsletters` rows of its own object (TenantDb.inbox).
export async function inboxAnswer({ address, domain, mail }) {
  return { address: await inboxAddress({ address, domain }), messages: (await mail(INBOX_SHOWN)).map(mailView) };
}
