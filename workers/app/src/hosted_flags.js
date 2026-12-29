// The hosted Worker's feature flags, on Cloudflare Flagship (ADR-0109): `flagOn` is the one function
// that touches the binding `env.FLAGS`, and no other module reads it. A flag is a boolean the operator
// switches in the Flagship dashboard, its audience given by the dashboard's rules, so a feature's
// reach changes with no deploy.
//
// It fails closed. A Worker with no binding (the deploy renders one only when the operator named a
// Flagship app, scripts/render-hosted-config.sh), a flag the app does not hold, and an evaluation
// that throws, rejects or takes longer than `FLAG_TIMEOUT_MS` all answer false, and it never throws:
// a flag must not fail a request, nor hold a sign-in page. The
// binding's own typed method already answers its default for a missing flag, a mistyped one and
// an invalid context, and may still throw for anything unexpected (Cloudflare's docs, Flagship
// binding methods), which the catch below covers.
//
// `context` is what the dashboard's rules match against, and it holds only what a caller passes
// here: the tenant id, when a tenant's run starts, its reader's AI tool asks, its issue is to be mailed,
// or the wizard's first-issue answer tells whether a mail will come. Never an address, a subject or an IP:
// a rule naming one would keep reader data in Cloudflare's dashboard, outside the tenant's deletion and
// backup (ADR-0109). A failure is logged by its error's name alone, never its message or the context, which an error might echo.

// grade A: the key of the flag that starts a tenant's run container with no internet of its own, its
// article pages read through the Worker (ADR-0118). Asked per tenant as each run starts; a key the
// dashboard does not hold evaluates false, which is the container as it was.
export const RUN_NO_INTERNET_FLAG = "run-no-internet";

// grade A: the key of the flag that opens the MCP tool get_forwarding_setup, which gives a reader's
// AI tool their newsletter address and the steps to forward to it, and adds its line to the OAuth
// consent card (ADR-0124). Asked per tenant on /mcp's tools/list and tools/call and on the consent
// page; a key the dashboard does not hold evaluates false, which is the endpoint and the card as they were.
export const MCP_FORWARDING_FLAG = "mcp-forwarding-setup";

// grade A: the key of the flag that decides whose hosted issues are mailed (ADR-0126). Asked per tenant
// when a done run's issue is to be mailed (hosted_issue_mail.js) and when the wizard's first-issue answer
// tells the quiet page whether a mail will come; a key the dashboard does not hold evaluates false, which
// mails no one, and so does a flag that could not be read.
export const ISSUE_MAIL_FLAG = "issue-mail";

// grade A: how long a caller waits for Flagship before the flag counts as off. An evaluation
// is one call inside Cloudflare's network and answers in a few milliseconds; a half second is far past
// that and short enough that a hung call costs a reader less than a slow sign-in page (ADR-0109).
export const FLAG_TIMEOUT_MS = 500;

const TIMED_OUT = Symbol("timed out");

export async function flagOn(env, key, context = {}) {
  const flags = env?.FLAGS;
  if (!flags || typeof flags.getBooleanValue !== "function") return false;
  let timer;
  try {
    // The call starts inside an async function, so a synchronous throw is a rejection like any other.
    // The race holds a handler on it, so one that rejects after the limit is handled, not unhandled.
    const evaluation = (async () => flags.getBooleanValue(key, false, context))();
    const limit = new Promise((resolve) => {
      timer = setTimeout(resolve, FLAG_TIMEOUT_MS, TIMED_OUT);
    });
    const answer = await Promise.race([evaluation, limit]);
    if (answer === TIMED_OUT) {
      console.error("flag evaluation timed out:", key);
      return false;
    }
    return answer === true;
  } catch (error) {
    console.error("flag evaluation failed:", key, error?.name ?? "Error");
    return false;
  } finally {
    clearTimeout(timer);
  }
}
