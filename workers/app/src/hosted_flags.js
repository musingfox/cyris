// The hosted Worker's feature flags, on Cloudflare Flagship (ADR-0109): `flagOn` is the one function
// that touches the binding `env.FLAGS`, and no other module reads it. A flag is a boolean the operator
// switches in the Flagship dashboard, its audience given by the dashboard's rules, so a feature's
// reach changes with no deploy.
//
// It fails closed. A Worker with no binding (the deploy renders one only when the operator named a
// Flagship app, scripts/render-hosted-config.sh), a flag the app does not hold, and an evaluation
// that throws or rejects all answer false, and it never throws: a flag must not fail a request. The
// binding's own typed method already answers its default for a missing flag, a mistyped one and
// an invalid context, and may still throw for anything unexpected (Cloudflare's docs, Flagship
// binding methods), which the catch below covers.
//
// `context` is what the dashboard's rules match against, and it holds only what a caller passes
// here: the tenant id, when the request is signed in, and `preview`, whether the browser holds the
// preview cookie. Never an address, a subject or an IP: a rule naming one would keep reader data in
// Cloudflare's dashboard, outside the tenant's deletion and backup (ADR-0109). A failure is logged
// by its error's name alone, never its message or the context, which an error might echo.

// grade A: the key of the first flag, the one the Flagship dashboard holds it under; a key the
// dashboard does not hold evaluates false (ADR-0109).
export const CLAUDE_LOGIN_FLAG = "claude-login";

export async function flagOn(env, key, context = {}) {
  const flags = env?.FLAGS;
  if (!flags || typeof flags.getBooleanValue !== "function") return false;
  try {
    return (await flags.getBooleanValue(key, false, context)) === true;
  } catch (error) {
    console.error("flag evaluation failed:", key, error?.name ?? "Error");
    return false;
  }
}
