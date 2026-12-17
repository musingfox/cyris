// One inbound message as a queue stores it: this Worker's KV value (index.js), and a hosted
// tenant's `newsletters` row (workers/app/src/hosted_inbound.js), which imports this rather than
// copying it, so both queues hand a run the same fields.
import PostalMime from "postal-mime";

// Email headers whose values we keep (all others are stored as key-only).
const VALUE_HEADERS = new Set([
  "archived-at",
  "list-id",
  "list-post",
  "list-archive",
  "list-help",
  "x-mc-user",
  "x-campaignid",
  "x-campaign",
  "feedback-id",
  "content-type",
  "x-mailer",
]);

export function safeHeaders(headers) {
  return (Array.isArray(headers) ? headers : [])
    .filter((header) => typeof header?.key === "string")
    .map((header) => {
      const record = { key: header.key };
      if (VALUE_HEADERS.has(header.key.toLowerCase()) && typeof header.value === "string") {
        record.value = header.value;
      }
      return record;
    });
}

export async function sha256(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const escapeHtml = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const ENTITIES = { nbsp: " ", amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" };

const HIDDEN_ELEMENTS = new Set(["head", "style", "script"]);
const LINE_ENDS = new Set(["br", "/p", "/div", "/tr", "/li"]);

// For an attached message with no text part: the run reads `text` as it is, so a stylesheet or an
// entity left in it would reach the digest. One pass over the tags, not a regex over the whole
// string: any sender's mail reaches this, and an unclosed "<" made that regex quadratic.
function plainText(html) {
  const [first, ...parts] = html.split("<");
  let out = first;
  let hidden = null;
  for (const part of parts) {
    const end = part.indexOf(">");
    const name = end < 0 ? "" : (/^\/?[a-z0-9]+/i.exec(part)?.[0].toLowerCase() ?? "");
    if (hidden) {
      if (name !== `/${hidden}`) continue;
      hidden = null;
    } else if (HIDDEN_ELEMENTS.has(name)) {
      hidden = name;
      continue;
    }
    out += end < 0 ? `<${part}` : (LINE_ENDS.has(name) ? "\n" : " ") + part.slice(end + 1);
  }
  return out.replace(/&(nbsp|amp|lt|gt|quot|#39);/g, (_, entity) => ENTITIES[entity]);
}

// A mail forwarded as an attachment carries the original as a message/rfc822 part, or as an
// application/octet-stream part named *.eml when no message/rfc822 part is there, and often an
// empty body. It is appended to the body as the quoted block an inline forward has, so a run reads
// it like any forward, and trusts the sender it names only when the outer From is the reader's
// (read_forward). One attached message, and nothing of any other attachment type: null when there
// is none, or it names no sender.
async function attachedMessage(parsed, body) {
  const attachments = parsed.attachments || [];
  const attachment =
    attachments.find((part) => part.mimeType === "message/rfc822") ||
    attachments.find((part) => part.mimeType === "application/octet-stream" && /\.eml$/i.test(part.filename || ""));
  if (!attachment) return null;
  // postal-mime throws past its nesting and header limits, which the outer parse never reached in
  // here: the mail is then stored without its attachment rather than lost.
  const inner = await PostalMime.parse(attachment.content).catch(() => null);
  if (!inner?.from?.address) return null;
  const block = [
    "---------- Forwarded message ---------",
    `From: <${inner.from.address}>`,
    `Subject: ${(inner.subject || "").replace(/\s+/g, " ")}`,
  ];
  const text = inner.text?.trim() ? inner.text : plainText(inner.html || "");
  return {
    html: `${body.html}<div>${block.map(escapeHtml).join("<br>")}</div>${inner.html || escapeHtml(text)}`,
    text: [body.text, block.join("\n"), text].join("\n\n"),
  };
}

// grade A: the hosted Inbox only tells whether a forward carried an attachment it could not read
// (hosted_inbox.js); a few distinct types say which, and a sender's thousand parts stay a few.
export const SKIPPED_TYPES_KEPT = 10;
// A media type's name as RFC 6838 restricts one, lower-cased as postal-mime gives it.
const MEDIA_TYPE = /^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}\/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$/;

// The media type of each part the mail carries as an attachment (Content-Disposition:
// attachment; an inline image its HTML shows by cid is none), for a mail none of whose parts was
// read as the original message: what the hosted Inbox tells a reader whose forward reached no
// digest. A type alone, never a part's name or content; one a sender wrote that is no type's name
// is application/octet-stream's.
function skippedTypes(parsed) {
  const types = new Set();
  for (const part of parsed.attachments ?? []) {
    if (part.disposition !== "attachment") continue;
    types.add(MEDIA_TYPE.test(part.mimeType ?? "") ? part.mimeType : "application/octet-stream");
  }
  return [...types].slice(0, SKIPPED_TYPES_KEPT);
}

// The message parsed: its id, the record a queue stores, and every header in the order the
// message carries them, which only the hosted handler reads (for Cloudflare's own
// Authentication-Results, the topmost one). `skipped_attachments`, the types `skippedTypes`
// lists, is there only when it lists one.
export async function newsletterRecord(message) {
  const parsed = await PostalMime.parse(message.raw);
  // Prefer the original sender's From header (survives Gmail auto-forward);
  // fall back to the envelope sender.
  const from = parsed.from?.address || message.from || "";
  const body = { html: parsed.html || "", text: parsed.text || "" };
  const attached = await attachedMessage(parsed, body);
  const skipped = attached ? [] : skippedTypes(parsed);
  const record = {
    from,
    subject: parsed.subject || "",
    ...(attached ?? body),
    ...(skipped.length ? { skipped_attachments: skipped } : {}),
    date: (parsed.date ? new Date(parsed.date) : new Date()).toISOString(),
    headers: safeHeaders(parsed.headers),
    raw_size: typeof message.rawSize === "number" ? message.rawSize : null,
  };
  // Dedup by sender+subject+date so a re-delivered copy overwrites, not duplicates.
  const id = `nl:${await sha256(`${from}|${record.subject}|${record.date}`)}`;
  return { id, record, headers: Array.isArray(parsed.headers) ? parsed.headers : [] };
}
