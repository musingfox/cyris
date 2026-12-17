// The hosted Worker's email() handler: every message one catch-all Email Routing rule sends it,
// for any address of the operator's inbound domain. The envelope recipient, `message.to`, names
// the tenant through the registry (inbound_address.js, tenant_registry.js); the From header,
// which any sender can write, never does. A message is stored only in that tenant's own Durable
// Object (tenant_inbound.js), with the record the newsletter Worker stores
// (workers/newsletter/src/record.js, imported, not copied).
//
// The recipient's domain is not checked. Only a rule on a zone of the operator's own account can
// route mail here, and the address alone carries the 128 bits that make it unguessable. The domain
// is `readcyris.com` (the owner, 2026-11-23), `CYRIS_HOSTED_INBOUND_DOMAIN`, which only a reader's
// inbox reads yet, to write the address with (hosted_inbox.js, ADR-0062); checking it here is a
// change of its own.
// docs/decisions/0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md.
// No workerd-only imports: vitest runs this under Node.

import { newsletterRecord } from "../../newsletter/src/record.js";
import { recipientAddress } from "./inbound_address.js";

// The largest message parsed, under Cloudflare's 25 MiB: a newsletter links its images, and a
// message far over this is not one, so it is dropped before any parse spends the CPU.
// grade A: under Cloudflare's 25 MiB message; a newsletter links its images, so a far larger
// message is not one (ADR-0034).
export const MAX_RAW_BYTES = 5 * 1024 * 1024;

// The largest record stored, under a Durable Object's 2 MB row: a newsletter's text and HTML
// together are rarely past 300 KB. A record over it is stored without its HTML when the text alone
// fits: a run reads the text, and only the issue's links, which the HTML alone carries, are lost.
// grade A: under a Durable Object's 2 MB row; a newsletter's text and HTML are rarely past 300 KB
// (ADR-0034).
export const MAX_RECORD_BYTES = 1024 * 1024;

// Cloudflare's own verdicts, from the topmost Authentication-Results, which Cloudflare prepends
// and alone may be trusted: only when its authserv-id is mx.cloudflare.net. Any lower one was
// written by whoever handled the message before, the sender included.
// https://developers.cloudflare.com/email-service/api/route-emails/email-handler/
export function authResults(headers) {
  const first = headers.find((header) => header?.key?.toLowerCase() === "authentication-results");
  const value = typeof first?.value === "string" ? first.value.trim() : "";
  if (!/^mx\.cloudflare\.net\s*;/i.test(value)) return null;
  const verdict = (method) => value.match(new RegExp(`\\b${method}=([a-z]+)`, "i"))?.[1].toLowerCase() ?? null;
  return { spf: verdict("spf"), dkim: verdict("dkim"), dmarc: verdict("dmarc") };
}

const recordBytes = (record) => new TextEncoder().encode(JSON.stringify(record)).length;

// Takes one message, and answers what became of it: `{tenant, id}` when it is stored, `{dropped}`
// when it is not. A dropped message is accepted and discarded, never rejected, whatever dropped
// it: an address no tenant holds, a revoked one, a subaddress or a malformed recipient, a message
// too large (a record whose text alone is over the cap, or is empty once the HTML is cleared), a
// full queue. The product owner decided this on 2026-11-20, so the answer a sender
// gets says nothing about whether an address exists. `setReject` is never called and nothing is
// forwarded. `deps`: `tenantFor(address)`, the registry's tenant for an address or null, and
// `store(tenant, id, record)`, the tenant's object's answer. The log names no address and holds
// no content: a drop for an address no tenant holds names nothing else.
export async function receiveInbound(message, deps) {
  const drop = (why, tenant) => {
    console.log("inbound dropped", tenant ? { tenant, why } : { why });
    return { dropped: why };
  };
  const address = recipientAddress(message.to);
  const tenant = address ? await deps.tenantFor(address) : null;
  if (!tenant) return drop("no such address");
  if (typeof message.rawSize === "number" && message.rawSize > MAX_RAW_BYTES) return drop("too large", tenant);
  const { id, record, headers } = await newsletterRecord(message);
  if (recordBytes(record) > MAX_RECORD_BYTES) {
    // The HTML is the part given up: a run reads the text.
    if (!record.text?.trim()) return drop("too large", tenant);
    record.html = "";
    if (recordBytes(record) > MAX_RECORD_BYTES) return drop("too large", tenant);
    console.log("inbound stored without html", { tenant });
  }
  const stored = await deps.store(tenant, id, record);
  if (stored.refused) return drop(stored.refused, tenant);
  if (stored.duplicate) {
    console.log("inbound duplicate", { tenant });
    return { tenant, id, duplicate: true };
  }
  // The verdicts are logged, not acted on: the operator reads what a forwarded issue gets here
  // (docs/hosted-tenants.md) before any rule is written against them.
  // Not `auth`: Workers Logs stored the three verdicts under that key as "****" (seen 2026-12-05),
  // and a verdict is no secret.
  console.log("inbound stored", { tenant, verdicts: authResults(headers) });
  return { tenant, id };
}
