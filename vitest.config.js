import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// wrangler bundles a `.sql` import as its text (a Text module rule it applies by default), so
// hosted.js imports schema.sql that way; this does the same under vitest, so a test can import
// the hosted Worker's entry itself.
const sqlAsText = {
  name: "sql-as-text",
  transform(code, id) {
    if (id.endsWith(".sql")) return { code: `export default ${JSON.stringify(code)};`, map: null };
  },
};

export default defineConfig({
  plugins: [sqlAsText],
  resolve: {
    alias: {
      "cloudflare:workers": fileURLToPath(new URL("workers/app/test/cloudflare_workers_stub.js", import.meta.url)),
    },
  },
  test: {
    environment: "node",
    // The Worker's config lives at the repo root (see wrangler.toml), so this
    // does too — but its tests do not. Naming them keeps the rss and promote
    // Workers' suites, which have their own runners, out of this run. The
    // newsletter Worker has none: the app's tests already import its record.js.
    include: ["workers/app/test/**/*.test.js", "workers/newsletter/test/**/*.test.js"],
    // The OAuth provider imports `cloudflare:workers` itself; Node loads a dependency as it is, so
    // it is bundled through vite instead, where the alias above reaches its import too.
    server: { deps: { inline: ["@cloudflare/workers-oauth-provider"] } },
    coverage: {
      enabled: true,
      provider: "v8",
      include: ["workers/app/src/**", "workers/newsletter/src/**"],
      reporter: ["text-summary", "json-summary", "lcov"],
    },
  },
});
