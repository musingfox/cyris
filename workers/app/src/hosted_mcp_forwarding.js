// The forwarding tool of the MCP endpoint, get_forwarding_setup (hosted_mcp.js, ADR-0124): for a token
// that manages sources, while the forwarding flag is on for its tenant, the tenant's own newsletter
// address and the steps to forward newsletters to it from Gmail, Outlook and iCloud Mail, in the
// order hosted_forwarding.json lists them, which also names each service's help page the steps were
// written from. It reads the registry's address and nothing else: no mail, so no verification link
// or code, and it writes nothing. The address is never logged. No workerd-only imports: vitest runs
// this under Node.

import FORWARDING from "./hosted_forwarding.json";
import LEGAL from "./hosted_legal.json";

export const FORWARDING_TOOL = "get_forwarding_setup";

// The most characters of a bad argument's name an error repeats back.
// grade A: far over any key a tool takes, far under the body cap (ADR-0076).
const MAX_ECHO = 64;

const reply = (text, isError = false) => ({ content: [{ type: "text", text }], isError });

// The tool, worded in `t`'s language.
export function forwardingTool(t) {
  return {
    name: FORWARDING_TOOL,
    title: t("mcp.forwarding_title"),
    description: t("mcp.forwarding_description"),
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  };
}

// Each service's words: its heading, what the reminder calls its address, and its steps. Each key is
// named whole, so the catalog's check reads it.
const SERVICES = {
  gmail: (t) => ({
    heading: t("mcp.forwarding_gmail_heading"),
    mailbox: t("mcp.forwarding_gmail_mailbox"),
    steps: [t("mcp.forwarding_gmail_add"), t("mcp.forwarding_gmail_verify"), t("mcp.forwarding_gmail_filter"), t("mcp.forwarding_gmail_notice")],
  }),
  outlook: (t) => ({
    heading: t("mcp.forwarding_outlook_heading"),
    mailbox: t("mcp.forwarding_outlook_mailbox"),
    steps: [t("mcp.forwarding_outlook_rule"), t("mcp.forwarding_outlook_redirect"), t("mcp.forwarding_outlook_work")],
  }),
  icloud: (t) => ({
    heading: t("mcp.forwarding_icloud_heading"),
    mailbox: t("mcp.forwarding_icloud_mailbox"),
    steps: [t("mcp.forwarding_icloud_rule"), t("mcp.forwarding_icloud_limits")],
  }),
};

// One service's lines: its heading, the reminder to subscribe with the reader's own address, its
// numbered steps, and its help page.
function serviceLines(t, { id, help }) {
  const { heading, mailbox, steps } = SERVICES[id](t);
  return ["", heading, t("mcp.forwarding_subscribe", { mailbox }), ...steps.map((step, index) => `${index + 1}. ${step}`), t("mcp.forwarding_help", { url: help })];
}

// get_forwarding_setup's answer, `{content, isError}`. `deps.address(tenant)`: the tenant's newsletter
// address as its Inbox shows it (hosted_inbox.js `inboxAddress`), or null.
export async function callForwardingTool(args, { tenant, t, deps }) {
  const extra = Object.keys(args)[0];
  if (extra !== undefined) return reply(t("mcp.forwarding_refused_argument", { name: extra.slice(0, MAX_ECHO) }), true);
  const address = await deps.address(tenant);
  deps.log("mcp get_forwarding_setup", { tenant, address: address !== null });
  if (address === null) return reply(t("mcp.forwarding_no_address", { support: LEGAL.contacts.support }), true);
  const lines = [
    t("mcp.forwarding_address", { address }),
    t("mcp.forwarding_private"),
    t("mcp.forwarding_later"),
    ...FORWARDING.providers.flatMap((provider) => serviceLines(t, provider)),
  ];
  return reply(lines.join("\n"));
}
