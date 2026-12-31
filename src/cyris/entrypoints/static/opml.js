// The reading of an OPML file and of a feed's address, as Settings' Sources (settings.js) and the
// onboarding wizard's sources step (onboarding.js) both import one.

// One address as a key two spellings of it share, as `addressKey` in hosted_settings_rules.js and
// `_same_address` in feed_check.py read it. What does not parse as a URL is its own key: the
// local server stores it as written.
export function addressKey(raw) {
  try {
    const url = new URL(raw);
    return `${url.protocol}//${url.host.toLowerCase()}${url.pathname.replace(/\/$/, "")}${url.search}`;
  } catch {
    return raw;
  }
}

const BYTE_ORDER_MARKS = [["utf-8", [0xef, 0xbb, 0xbf]], ["utf-16le", [0xff, 0xfe]], ["utf-16be", [0xfe, 0xff]]];
const XML_ENCODING = /^<\?xml\s[^>]*?\sencoding\s*=\s*["']([^"']*)["']/;

// The text of an XML file, decoded as its byte order mark or else its declaration says, as UTF-8
// when neither does. Throws for an encoding TextDecoder does not know, and for bytes not in it.
async function xmlText(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const marked = BYTE_ORDER_MARKS.find(([, mark]) => mark.every((byte, i) => bytes[i] === byte));
  const declaration = new TextDecoder("latin1").decode(bytes.subarray(0, bytes.indexOf(0x3e) + 1));
  const encoding = marked?.[0] ?? declaration.match(XML_ENCODING)?.[1] ?? "utf-8";
  return new TextDecoder(encoding, {fatal: true}).decode(bytes);
}

// The feeds of an OPML file in file order, its folders flattened; null for a file that is not XML.
// An outline whose address is empty is not a feed.
function opmlFeeds(text) {
  const doc = new DOMParser().parseFromString(text, "text/xml");
  if (doc.getElementsByTagName("parsererror").length) return null;
  return [...doc.getElementsByTagName("outline")]
    .filter((outline) => outline.getAttribute("xmlUrl")?.trim())
    .map((outline) => {
      const url = outline.getAttribute("xmlUrl").trim();
      const name = ["title", "text"].map((key) => outline.getAttribute(key)?.trim()).find(Boolean) || url;
      return {name, url};
    });
}

// The feeds of the picked file; null for one that cannot be read as XML.
export const readFeeds = (file) => xmlText(file).then(opmlFeeds).catch(() => null);
