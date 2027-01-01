// A hosted issue's mail: once a tenant's run is done, the hosted Worker mails the tenant's readers
// the mail that run laid out and stored in the tenant's own database. The container lays it out
// with the self-hosted mail's code and holds nothing that sends; the recipients are the registry's
// members alone, never anything the container can write, and the sender, the reply address and the
// headers are this Worker's.
// docs/decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md.
//
// Each message carries its reader's own unsubscribe link (ADR-0125): the `List-Unsubscribe` header
// with its one-click `List-Unsubscribe-Post` (RFC 8058), and one line with the same URL at the end of
// the HTML, before the last `</body>`, and of the text. Apart from that line the stored subject, text
// and HTML are sent byte for byte. The URL is on this Worker's reader host, the var
// CYRIS_STORE_HOSTED_READER_HOST, never a request's Host, and its token is the registry's
// (`issueMailReaders`): the key never leaves the registry. A member who posted to it is not sent to
// (hosted_unsubscribe.js). The line is worded in the language of the tenant's issues, its
// `digest.output_language` alone, and not in the interface language, which does not change an issue
// (ADR-0104).
// No workerd-only imports: vitest runs this under Node.
//
// An issue is mailed once (ADR-0099): the registry's `issue_mails` row for the tenant, date and
// period is claimed before the first send, so a later run of the same issue, whatever mail it
// stored, sends nothing once the issue is `sent` or its send may still be in progress or was cut
// off (`claimed`). Only an issue whose every send failed is mailed by a later run; nothing retries
// it by itself. An issue mailed before the record existed has none, so a rerun mails it once more.
//
// A test reader's tenant is mailed no issue, whatever the flag says: its address takes no mail
// (ADR-0129). Else whose issues are mailed is the Flagship flag `issue-mail` for the tenant's id (ADR-0126), so the
// operator changes it with no deploy; a flag that cannot be read, or a Worker with no binding, mails no
// one, and nothing retries an issue it was unread for. Stand-ins that stay for the closed beta, each
// named in ADR-0125 and ADR-0126: a reader cannot turn the mail back on by themselves: the operator
// does, by revoking the address and inviting it again, which makes a new members row with the mail on
// (docs/hosted-tenants.md); a failed send is not retried, and no cap or alert bounds the sends.

import LEGAL from "./hosted_legal.json";
import { HOSTED_ISSUE_MAIL_FROM, HOSTED_ISSUE_MAIL_FROM_NAME } from "./router.js";
import { ISSUE_MAIL_FLAG, flagOn } from "./hosted_flags.js";
import { READER_HOST } from "./hosted_hosts.js";
import { UNSUBSCRIBE_PATH } from "./hosted_unsubscribe.js";
import { CATALOGS, translator } from "./hosted_settings.js";
import { catalogTag } from "./hosted_settings_rules.js";
import { loggableCode } from "./issue_mail_record.js";
import { tenantDb, tenantRegistry } from "./tenant_db.js";

// The one-click header value RFC 8058 names.
export const ONE_CLICK = "List-Unsubscribe=One-Click";

// The one read of the tenant's database (hosted_schema.sql `digest_mails`), by the date and period
// of the run the registry ended. The table has no column a recipient, a sender or a header could
// come from.
export const ISSUE_MAIL_SQL = "SELECT subject, text, html FROM digest_mails WHERE date = ? AND period = ?";

const bytes = (text) => new TextEncoder().encode(text).length;

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The words of the unsubscribe line, in the catalog of the tenant's issues: `digest.output_language`
// alone, else English. A tenant whose settings cannot be read is worded in English.
async function lineLabel(env, tenant) {
  const stored = await Promise.resolve()
    .then(() => tenantDb(env, tenant).settings(["digest.output_language"]))
    .catch(() => null);
  const t = translator(catalogTag(stored?.["digest.output_language"], Object.keys(CATALOGS)));
  return t("issue_mail.unsubscribe");
}

// `mail`'s text and HTML with the unsubscribe line, `label` linking `url`: the HTML's before its last
// `</body>`, or at its end when it has none, the text's after a blank line. Nothing else changes. The
// line is the mail template's `.wrap` holding a `.meta` paragraph (hosted_unsubscribe.test.js reads both
// out of the template).
export function withUnsubscribeLine({ text, html }, label, url) {
  // In the classes of the real mail's own sheet (email.html.j2), so it has the mail's column width, padding
  // and font, and the label role's small dim type and link colour in light and in dark, with no rule of its own.
  const line = `<div class="wrap"><p class="meta"><a href="${escape(url)}">${escape(label)}</a></p></div>`;
  // Found in `html` itself: the index of a lower-cased copy is wrong after a character whose lower-case form has another length (İ).
  const at = [...html.matchAll(/<\/body\s*>/gi)].at(-1)?.index ?? -1;
  return {
    text: `${text}\n\n${label}: ${url}`,
    html: at === -1 ? html + line : html.slice(0, at) + line + html.slice(at),
  };
}

// Whether `tenant`'s issues are mailed: what sendIssueMail checks first, and what the wizard's
// first-issue route tells its quiet page (hosted_onboarding.js), so the page promises a mail only
// to a tenant that gets one. The answer of the flag `issue-mail` for the tenant's id, which is the
// context's only content, and then no for a test tenant (ADR-0129); false for no tenant, without
// asking. Like flagOn it fails closed and never throws: an unread flag is not mailed (ADR-0126), and
// neither is a tenant the registry cannot say is a reader's.
export async function receivesIssueMail(env, tenant) {
  if (!tenant || !(await flagOn(env, ISSUE_MAIL_FLAG, { tenantId: tenant }))) return false;
  try {
    return !(await tenantRegistry(env).isTestTenant(tenant));
  } catch (error) {
    console.log("issue mail: the registry did not say whether it is a test tenant", { tenant, error: loggableCode(error?.code ?? error?.name) });
    return false;
  }
}

// Mails `tenant`'s issue `{ date, period }`, a run the registry recorded as done, to each of its
// members, one message an address. Answers what it logs, `{ outcome, ... }`: `sent`, `skipped`
// with why (`no_sender`, `no_reader_host`, `no_mail_body`, `no_reader`, `reader_off`,
// `deletion_pending`, `already_mailed`), or `failed` with each
// send's error code. Nothing for a tenant the flag is not on for. The claim comes after the mail
// and a reader are found and before the first send, so the skips before it, `reader_off` included,
// leave no record. `reader_off` is every member having turned the mail off.
// Never throws, and logs one line, which names the tenant and the issue and no address: an error's
// message or code can quote one, so only a code shaped like one is kept, and `other` stands for
// the rest.
export async function sendIssueMail(env, tenant, { date, period }, { now = Date.now } = {}) {
  if (!(await receivesIssueMail(env, tenant))) return null;
  const report = (result) => {
    console.log("issue mail", { tenant, date, period, ...result });
    return result;
  };
  try {
    const address = env[HOSTED_ISSUE_MAIL_FROM];
    if (!env.ISSUE_MAIL || !address) return report({ outcome: "skipped", reason: "no_sender" });
    // The unsubscribe URL is on the reader host, which no request names here: without the var there is
    // no link to put in the mail, and a mail with none is not sent.
    const host = env[READER_HOST];
    if (!host) return report({ outcome: "skipped", reason: "no_reader_host" });
    // The binding takes a display name only with its address, as an object.
    const name = env[HOSTED_ISSUE_MAIL_FROM_NAME];
    const from = name ? { email: address, name } : address;
    const readAt = now();
    const [mail] = (await tenantDb(env, tenant).query(ISSUE_MAIL_SQL, [date, period])).rows ?? [];
    const read_ms = now() - readAt;
    if (!mail) return report({ outcome: "skipped", reason: "no_mail_body", read_ms });
    const registry = tenantRegistry(env);
    const { on: readers, off, deletionPending } = await registry.issueMailReaders(tenant);
    if (deletionPending) return report({ outcome: "skipped", reason: "deletion_pending", read_ms });
    if (!readers.length) return report({ outcome: "skipped", reason: off ? "reader_off" : "no_reader", read_ms });
    const issue = { date, period };
    if (!(await registry.claimIssueMail(tenant, issue))) {
      return report({ outcome: "skipped", reason: "already_mailed", read_ms });
    }
    const sized = { read_ms, text_bytes: bytes(mail.text), html_bytes: bytes(mail.html) };
    const label = await lineLabel(env, tenant);
    const send_ms = [];
    const errors = [];
    for (const { email: to, unsubscribe_token } of readers) {
      const sentAt = now();
      try {
        const url = `https://${host}${UNSUBSCRIBE_PATH}?token=${unsubscribe_token}`;
        await env.ISSUE_MAIL.send({
          to,
          from,
          replyTo: LEGAL.contacts.support,
          subject: mail.subject,
          ...withUnsubscribeLine(mail, label, url),
          headers: { "List-Unsubscribe": `<${url}>`, "List-Unsubscribe-Post": ONE_CLICK },
        });
      } catch (error) {
        errors.push(loggableCode(error?.code ?? error?.name));
      }
      send_ms.push(now() - sentAt);
    }
    // The send is over; a record that cannot be written leaves the row `claimed`, which no run
    // sends again, and does not change what the sends were.
    try {
      await registry.endIssueMail(tenant, issue, { accepted: readers.length - errors.length, reason: errors[0] ?? null });
    } catch {
      // Nothing to tell: the row stays claimed.
    }
    const outcome = errors.length ? { outcome: "failed", errors } : { outcome: "sent" };
    return report({ ...outcome, sent: readers.length - errors.length, ...sized, send_ms });
  } catch (error) {
    return report({ outcome: "failed", errors: [loggableCode(error?.code ?? error?.name)] });
  }
}
