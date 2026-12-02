// One waiting mail's card on the hosted settings page's Inbox (ADR-0062), filled from the page's
// `#mail-tpl`. The Worker answers a mail as text, links and codes (workers/app/src/hosted_inbox.js);
// every one of them is set here as text, and a link only as an http(s) href, checked again, so
// nothing of the mail runs in the page. Imports nothing, so a test can run it without a browser
// (workers/app/test/inbox_card.test.js).

// `url` as an http(s) URL, or null: a javascript:, a data:, a mailto: or a relative one is none.
export function webLink(url) {
  try {
    const parsed = new URL(String(url).trim());
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

// `words`: `from(sender, when)`, the line under the subject; `noSubject`; and `lang`, the page's
// language, which the arrival is written in.
export function mailCard(doc, template, mail, words) {
  const card = template.content.firstElementChild.cloneNode(true);
  // Each slot by its literal selector, which tests/test_build_shared_settings.py finds in the template.
  const slot = (selector) => card.querySelector(selector);
  const when = new Intl.DateTimeFormat(words.lang, { dateStyle: "medium", timeStyle: "short" }).format(new Date(mail.received_at));
  slot("[data-subject]").textContent = mail.subject || words.noSubject;
  slot("[data-from]").textContent = words.from(mail.sender, when);
  slot("[data-text]").textContent = mail.text;
  slot("[data-cut]").hidden = !mail.cut;

  const codes = slot("[data-codes]");
  for (const code of mail.codes) {
    const item = doc.createElement("li");
    const value = doc.createElement("code");
    value.textContent = code;
    item.append(value);
    codes.append(item);
  }
  slot("[data-codes-block]").hidden = mail.codes.length === 0;

  const links = slot("[data-links]");
  let linked = 0;
  for (const link of mail.links) {
    const href = webLink(link.url);
    if (!href) continue;
    const item = doc.createElement("li");
    const anchor = doc.createElement("a");
    anchor.setAttribute("class", "inline");
    anchor.setAttribute("href", href);
    anchor.setAttribute("target", "_blank");
    anchor.setAttribute("rel", "noopener noreferrer");
    anchor.setAttribute("referrerpolicy", "no-referrer");
    anchor.textContent = link.text || href;
    item.append(anchor);
    // A link's own words may say anything: its host goes beside them, so the reader sees where
    // it leads before they open it.
    if (link.text) {
      const host = doc.createElement("span");
      host.setAttribute("class", "inbox-host");
      host.textContent = new URL(href).host;
      item.append(" ", host);
    }
    links.append(item);
    linked += 1;
  }
  slot("[data-links-block]").hidden = linked === 0;
  return card;
}
