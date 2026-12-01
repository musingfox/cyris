// Its own module, not hosted_session.js: the self-hosted Worker (router.js) checks writes with it
// too, and tests/test_hosted_config.py keeps every hosted module out of that Worker's bundle.

// Whether a browser sent this request from another site: an `Origin` that is not this one, or a
// `Sec-Fetch-Site` that says so. A request with neither, such as curl, is no browser's, so no
// page can have forged it. As the local server's check (docs/architecture.md §6, *The local
// server checks Host and Origin*).
export function crossSite(request) {
  const origin = request.headers.get("Origin");
  if (origin !== null && origin !== new URL(request.url).origin) return true;
  return ["cross-site", "same-site"].includes(request.headers.get("Sec-Fetch-Site"));
}
