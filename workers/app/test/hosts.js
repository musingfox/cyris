// The hosted Worker's two hosts as the suites bind them (hosted_hosts.js, ADR-0033): readers sign
// in and read on the first, and only the operator's /hosted/ routes are served on the second.
export const READER = "app.cyris.example";
export const OPERATOR = "ops.cyris.example";

// The vars the hosted deploy sets, under the names the Worker reads: wrangler.hosted.toml the reader
// host's, and the deploy's --var the operator host's (ADR-0087).
export const HOSTS = { CYRIS_STORE_HOSTED_READER_HOST: READER, CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR };

// The origin a request for `path` goes to: the operator host for a /hosted/ route, the reader host
// for any other.
export const originFor = (path) => `https://${path.startsWith("/hosted/") ? OPERATOR : READER}`;
