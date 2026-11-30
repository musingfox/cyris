// The hosted Worker's two hosts (ADR-0033), each a custom domain wrangler.hosted.toml routes and
// names in its vars. The reader host is where readers sign in and read, which a tenant's links and
// its sign-in mail point at (ADR-0029); every run container gets it under the same name. The
// operator host serves only the operator's /hosted/ routes, wholly behind Access, and is where
// `cyris --tenant` and scripts/hosted.sh reach them (ADR-0036); no container gets it. Not
// hosted_alerts.js's OPS_HOST, which is the alert gateway's host inside a container.
// No workerd-only imports: vitest runs this under Node.

export const READER_HOST = "CYRIS_STORE_HOSTED_READER_HOST";
export const OPERATOR_HOST = "CYRIS_STORE_HOSTED_OPERATOR_HOST";

const hostOf = (env, name) => (env[name] ? String(env[name]).toLowerCase() : null);

// This Worker's own host names, lower-cased, which no tenant's feed may name.
export const ownHosts = (env) => [hostOf(env, READER_HOST), hostOf(env, OPERATOR_HOST)].filter(Boolean);

// Which of the two hosts `url` came to: "reader", "operator", or null for any other host, and for
// every host when the Worker names neither.
export function hostRole(url, env) {
  const host = url.hostname.toLowerCase();
  if (host === hostOf(env, READER_HOST)) return "reader";
  if (host === hostOf(env, OPERATOR_HOST)) return "operator";
  return null;
}
