// Feed parsing, kept separate from index.js so it is testable without the
// Workers runtime (index.js needs the D1 binding).
import { XMLParser } from "fast-xml-parser";

const parser = new XMLParser({
  ignoreAttributes: false,
  attributeNamePrefix: "@_",
  trimValues: true,
  // On by default: turns `1.10` into 1.1, `007` into 7 and `1e3` into 1000, which
  // rewrites a version-number title. feedparser keeps every value as text.
  parseTagValue: false,
  // Off by default, which leaves `&#8217;` in a title as literal text; feedparser,
  // the direct-polling path, decodes it.
  htmlEntities: true,
});

// Reads only an Atom entry's text constructs, and only when one is xhtml. Their nested elements
// are kept as the raw string the feed wrote, in order; the parser above would turn them into
// objects, losing the order of mixed content. Not used for any other type, so those keep the
// trimmed, entity-decoded, CDATA-unwrapped text `parser` gives them.
const ATOM_TEXT = ["title", "content", "summary"];
const rawParser = new XMLParser({
  ignoreAttributes: false,
  attributeNamePrefix: "@_",
  trimValues: true,
  parseTagValue: false,
  htmlEntities: true,
  stopNodes: ATOM_TEXT.map((key) => `feed.entry.${key}`),
});

// Mirror of cyris's strip_tracking_params (adapters/fetch/email_parser.py).
// The URL is D1's primary key, so an unstripped ?utm_source= would store the
// same article twice and mismatch what the ArticleStore already holds.
// Kept separate so the Worker bundles without reaching into the Python package:
// it must equal `base_tracking_params` in src/cyris/adapters/fetch/keywords.json,
// and tests/test_email_parser.py fails if the two drift.
const TRACKING_KEYS = new Set(["e", "c", "fbclid", "gclid", "mc_cid", "mc_eid"]);

export function stripTrackingParams(url) {
  if (!url) return url;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return url;
  }
  for (const key of [...parsed.searchParams.keys()]) {
    if (key.startsWith("utm_") || TRACKING_KEYS.has(key)) parsed.searchParams.delete(key);
  }
  return parsed.toString().replace(/\?$/, "");
}

// Whether `url` is an http(s) address: the only article link the buffer takes. A feed's link
// is its publisher's to write, and a `javascript:` or `data:` one would run on the page that
// links it. `is_web_url` in src/cyris/adapters/fetch/email_parser.py is the same rule.
export function isWebUrl(url) {
  try {
    const { protocol, host } = new URL(url);
    return (protocol === "http:" || protocol === "https:") && host !== "";
  } catch {
    return false;
  }
}

function asArray(value) {
  if (value === undefined || value === null) return [];
  return Array.isArray(value) ? value : [value];
}

function text(value) {
  if (value === undefined || value === null) return "";
  if (typeof value === "object") return String(value["#text"] ?? "");
  return String(value);
}

// The markup inside the one <div> an xhtml construct is wrapped in.
function xhtmlInner(raw) {
  const match = /^\s*<(?:\w+:)?div\b[^>]*?(\/)?>([\s\S]*)<\/(?:\w+:)?div>\s*$/.exec(raw);
  if (match) return match[1] ? "" : match[2].trim();
  return /^\s*<(?:\w+:)?div\b[^>]*\/>\s*$/.test(raw) ? "" : raw.trim();
}

// An xhtml title is plain text: the tags go, and the entities left are decoded by the parser.
function xhtmlText(raw) {
  const bare = xhtmlInner(raw).replace(/<[^>]*>/g, "");
  return text(parser.parse(`<t>${bare}</t>`).t);
}

// Replaces each xhtml title, content and summary of `entries` with its text, or its markup,
// read from `xml` again with the nested elements kept raw. `entries` and the raw ones are the
// same feed's, so they pair by position.
function readXhtml(entries, xml) {
  if (!/xhtml/i.test(xml)) return;
  const raws = asArray(rawParser.parse(xml)?.feed?.entry);
  entries.forEach((entry, i) => {
    for (const key of ATOM_TEXT) {
      if (text(entry[key]?.["@_type"]) !== "xhtml") continue;
      const raw = text(raws[i]?.[key]);
      entry[key] = key === "title" ? xhtmlText(raw) : xhtmlInner(raw);
    }
  });
}

// Atom puts the URL in <link href>, RSS in <link>text</link>; Atom feeds often
// carry several links and only rel="alternate" is the article. With no link, the id, then the guid.
function entryLink(entry) {
  const links = asArray(entry.link);
  for (const link of links) {
    if (typeof link === "object" && link["@_href"]) {
      const rel = link["@_rel"];
      if (!rel || rel === "alternate") return link["@_href"];
    }
  }
  for (const link of links) {
    if (typeof link === "string" && link) return link;
  }
  const id = text(entry.id);
  if (id) return id;
  // An RSS item may carry its permalink only as <guid>. It must itself be an http(s) address,
  // never resolved against the feed, and isPermaLink="false" says it is not an address at all.
  const guid = entry.guid;
  const permaLink = typeof guid === "object" && guid !== null ? guid["@_isPermaLink"] : undefined;
  if (String(permaLink).toLowerCase() === "false") return "";
  const value = text(guid);
  return isWebUrl(value) ? value : "";
}

// Zone abbreviations Date cannot read, as numeric offsets. Only these four: each means one
// zone, while IST is India, Israel and Ireland, so it and any other abbreviation stay unread.
const ZONE_OFFSETS = { JST: "+0900", CET: "+0100", CEST: "+0200", BST: "+0100" };

function parseDate(raw) {
  const zone = /\s([A-Za-z]+)\s*$/.exec(raw)?.[1];
  const offset = zone && ZONE_OFFSETS[zone.toUpperCase()];
  return new Date(offset ? raw.replace(/[A-Za-z]+\s*$/, offset) : raw);
}

// The ISO form keeps the insert filter against the retention cutoff a string compare.
function entryPublished(entry) {
  for (const key of ["pubDate", "published", "updated", "dc:date"]) {
    const raw = text(entry[key]);
    if (!raw) continue;
    const date = parseDate(raw);
    if (!Number.isNaN(date.getTime())) return date.toISOString();
  }
  return null;
}

// The four fields a feed's own text lives in come first. Only when all are empty does it read
// what feedparser also files as the summary: the entry's `media:description`, the one inside
// its `media:group` (YouTube) and a podcast's `itunes:summary`. Without them a video's
// description is lost, as the article page is never fetched for it.
function entryContent(entry) {
  const fallbacks = [
    entry["media:description"],
    ...asArray(entry["media:group"]).map((group) => group?.["media:description"]),
    entry["itunes:summary"],
  ];
  const values = ["content:encoded", "content", "summary", "description"].map((k) => entry[k]);
  for (const raw of [...values, ...fallbacks.flatMap(asArray)]) {
    const value = text(raw);
    if (value) return value;
  }
  return "";
}

function entryAuthor(entry) {
  const author = entry.author;
  if (author && typeof author === "object" && author.name) return text(author.name);
  return text(author) || text(entry["dc:creator"]) || null;
}

// An http(s) URL resolved against the entry's own link, else null: a relative
// `src` names a file on the article's host, and a `data:` image is no address.
// A link that is itself relative is no base, and must not cost an absolute image.
function imageAddress(raw, base) {
  if (!raw) return null;
  try {
    const url = new URL(raw.replace(/&amp;/g, "&"), URL.canParse(base) ? base : undefined);
    return url.protocol === "http:" || url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function isImage(node) {
  const medium = node?.["@_medium"];
  const type = node?.["@_type"] ?? "";
  return medium === "image" || type.startsWith("image/");
}

// The picture the feed names for its entry, in the order `_entry_image` in
// src/cyris/adapters/fetch/rss_source.py reads the places (tests/test_feed_image_parity.py). Only the feed: the article page is never fetched for one.
// A `media:content` or `enclosure` counts only when it says it is an image, since
// either may as well be the episode's audio or video. YouTube's feed puts its media
// elements inside `media:group`, so that is read the same as the entry. A thumbnail
// nested in a `media:content` is the entry's too, as feedparser lists it, and so is
// an Atom `<link rel="enclosure">`, which feedparser lists among the enclosures.
function entryImage(entry, link) {
  const scopes = [entry, ...asArray(entry["media:group"])];
  const contents = scopes.flatMap((s) => asArray(s["media:content"]));
  const enclosures = [
    ...asArray(entry.enclosure),
    ...asArray(entry.link).filter((l) => l?.["@_rel"] === "enclosure"),
  ];
  const first = (nodes) =>
    nodes.map((n) => imageAddress(n?.["@_url"] ?? n?.["@_href"], link)).find(Boolean);
  const found =
    first([...scopes, ...contents].flatMap((s) => asArray(s?.["media:thumbnail"]))) ||
    first(contents.filter(isImage)) ||
    first(enclosures.filter(isImage));
  if (found) return found;
  const img = /<img\b[^>]*?\ssrc\s*=\s*["']([^"']+)["']/i.exec(entryContent(entry));
  return img ? imageAddress(img[1], link) : null;
}

// `link` resolved against `base`, the feed's own URL, when it is relative; an absolute link is
// returned as it is, so no URL already in a buffer changes. Without this, a feed that writes
// its links relative would lose every entry to the http(s) rule below.
function absoluteLink(link, base) {
  if (!link || URL.canParse(link) || !URL.canParse(base)) return link;
  try {
    return new URL(link, base).toString();
  } catch {
    return link;
  }
}

// `base`, the feed's URL, resolves an entry's relative link; an entry whose link is still no
// http(s) address is not buffered at all. A body with none of the three roots, such as a web page,
// throws, so its poll fails rather than finding nothing for ever; a feed with no entry is no error.
export function parseFeed(xml, sourceName, base) {
  const unreadable = () => new Error("not a readable RSS or Atom feed");
  let doc;
  try {
    doc = parser.parse(xml);
  } catch {
    // The parser's own message quotes the body, which a reader's agent would be shown.
    throw unreadable();
  }
  if ([doc?.rss, doc?.feed, doc?.["rdf:RDF"]].every((root) => root === undefined)) throw unreadable();
  const atomEntries = asArray(doc?.feed?.entry);
  try {
    readXhtml(atomEntries, xml);
  } catch {
    // The parser read the feed once already; an entry it cannot read again keeps what it had.
  }
  const entries = [
    ...asArray(doc?.rss?.channel?.item),
    ...atomEntries,
    ...asArray(doc?.["rdf:RDF"]?.item), // RSS 1.0
  ];

  const rows = [];
  for (const entry of entries) {
    const link = absoluteLink(entryLink(entry), base);
    const url = stripTrackingParams(link);
    const publishedAt = entryPublished(entry);
    if (!isWebUrl(url) || !publishedAt) continue;
    rows.push({
      url,
      guid: text(entry.guid) || text(entry.id) || null,
      title: text(entry.title),
      content: entryContent(entry),
      author: entryAuthor(entry),
      published_at: publishedAt,
      source_name: sourceName,
      image_url: entryImage(entry, link),
    });
  }
  return rows;
}
