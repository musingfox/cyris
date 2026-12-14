// A hosted issue's mail: once a tenant's run is done, the hosted Worker mails the tenant's readers
// the mail that run laid out and stored in the tenant's own database. The container lays it out
// with the self-hosted mail's code and holds nothing that sends; the recipients are the registry's
// members alone, never anything the container can write, and the sender, the reply address and the
// headers are this Worker's.
// docs/decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md.
// No workerd-only imports: vitest runs this under Node.
//
// Stand-ins while it is tried on one tenant, each named in the ADR: only the tenant
// HOSTED_ISSUE_MAIL_PILOT_TENANT names is mailed; the mail has no unsubscribe line or header; no
// record of a send is kept, so a rerun of a done issue mails it again; a failed send is not
// retried.

import LEGAL from "./hosted_legal.json";
import { HOSTED_ISSUE_MAIL_FROM, HOSTED_ISSUE_MAIL_FROM_NAME, HOSTED_ISSUE_MAIL_PILOT_TENANT } from "./router.js";
import { tenantDb, tenantRegistry } from "./tenant_db.js";

// The one read of the tenant's database (hosted_schema.sql `digest_mails`), by the date and period
// of the run the registry ended. The table has no column a recipient, a sender or a header could
// come from.
export const ISSUE_MAIL_SQL = "SELECT subject, text, html FROM digest_mails WHERE date = ? AND period = ?";

const bytes = (text) => new TextEncoder().encode(text).length;

// Whether `tenant`'s issues are mailed: what sendIssueMail checks first, and what the wizard's
// first-issue route tells its quiet page (hosted_onboarding.js), so the page promises a mail only
// to a tenant that gets one. Only the pilot's tenant, while the pilot lasts.
export const receivesIssueMail = (env, tenant) => Boolean(tenant) && env[HOSTED_ISSUE_MAIL_PILOT_TENANT] === tenant;

// Mails `tenant`'s issue `{ date, period }`, a run the registry recorded as done, to each of its
// members, one message an address. Answers what it logs, `{ outcome, ... }`: `sent`, `skipped`
// with why (`no_sender`, `no_mail_body`, `no_reader`), or `failed` with each send's error
// code. Nothing for a tenant the pilot does not name. Never throws, and logs one line, which
// names the tenant and the issue and no address: an error's message can quote one, so only its
// code is kept.
export async function sendIssueMail(env, tenant, { date, period }, { now = Date.now } = {}) {
  if (!receivesIssueMail(env, tenant)) return null;
  const report = (result) => {
    console.log("issue mail", { tenant, date, period, ...result });
    return result;
  };
  try {
    const address = env[HOSTED_ISSUE_MAIL_FROM];
    if (!env.ISSUE_MAIL || !address) return report({ outcome: "skipped", reason: "no_sender" });
    // The binding takes a display name only with its address, as an object.
    const name = env[HOSTED_ISSUE_MAIL_FROM_NAME];
    const from = name ? { email: address, name } : address;
    const readAt = now();
    const [mail] = (await tenantDb(env, tenant).query(ISSUE_MAIL_SQL, [date, period])).rows ?? [];
    const read_ms = now() - readAt;
    if (!mail) return report({ outcome: "skipped", reason: "no_mail_body", read_ms });
    const readers = (await tenantRegistry(env).members(tenant)).map((member) => member.email);
    if (!readers.length) return report({ outcome: "skipped", reason: "no_reader", read_ms });
    const sized = { read_ms, text_bytes: bytes(mail.text), html_bytes: bytes(mail.html) };
    const send_ms = [];
    const errors = [];
    for (const to of readers) {
      const sentAt = now();
      try {
        await env.ISSUE_MAIL.send({
          to,
          from,
          replyTo: LEGAL.contacts.support,
          subject: mail.subject,
          text: mail.text,
          html: mail.html,
        });
      } catch (error) {
        errors.push(String(error?.code ?? error?.name ?? "unknown error"));
      }
      send_ms.push(now() - sentAt);
    }
    const outcome = errors.length ? { outcome: "failed", errors } : { outcome: "sent" };
    return report({ ...outcome, sent: readers.length - errors.length, ...sized, send_ms });
  } catch (error) {
    return report({ outcome: "failed", errors: [String(error?.code ?? error?.name ?? "unknown error")] });
  }
}
