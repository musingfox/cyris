// How the hosted Worker answers a tenant's page: which tenant's Durable Object it is read from,
// that tenant's own type size and theme, and what is injected into the page. Kept out of hosted.js,
// which imports `cloudflare:workers` and the schema files only workerd can load, so a test can build
// the real factory. No workerd-only imports at module top: vitest runs this under Node, and
// HTMLRewriter is a global read when a page is rewritten.

import { serveTenantPage } from "./hosted_pages.js";
import { tenantDb, tenantRows } from "./tenant_db.js";
import { createTheme } from "./theme.js";
import { createTypeScale } from "./type_scale.js";

// As index.js's: the style goes at the end of <head>.
export const injectStyle = (response, html) =>
  new globalThis.HTMLRewriter()
    .on("head", {
      element(head) {
        head.append(html, { html: true });
      },
    })
    .transform(response);

// The reader's saved theme on the page's <html>, where its head script reads it (ADR-0114).
export const markTheme = (response, theme) =>
  new globalThis.HTMLRewriter()
    .on("html", {
      element(html) {
        html.setAttribute("data-theme-saved", theme);
      },
    })
    .transform(response);

// `page(request, tenant, path, voteToken)` for `handleHostedRequest`. Each tenant's type size and
// theme are read from its own object and held in one memo per factory call and tenant, as index.js
// holds one for the deployment (ADR-0013); hosted.js calls this once at module scope, so that is one
// per isolate.
export function createSitePage(env) {
  const reads = new Map();
  const readsOf = (tenant) => {
    if (!reads.has(tenant)) {
      const read = tenantRows(env, tenant);
      reads.set(tenant, { typeScale: createTypeScale({ env, read }), theme: createTheme({ env, read }) });
    }
    return reads.get(tenant);
  };
  return (request, tenant, path, voteToken) =>
    serveTenantPage(request, {
      tenant,
      rest: path,
      db: tenantDb(env, tenant),
      deps: { ...readsOf(tenant), injectStyle, markTheme },
      voteToken,
    });
}
