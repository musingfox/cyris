import { existsSync } from "node:fs";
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

// The hosted Worker imports these, and git does not hold them (ADR-0115): name the command that
// builds them rather than fail on an unresolved import.
for (const name of ["shared_settings", "shared_fonts", "tour"]) {
  if (!existsSync(new URL(`workers/app/src/${name}.build.json`, import.meta.url))) {
    throw new Error(`workers/app/src/${name}.build.json is missing: run scripts/check.sh build first`);
  }
}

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
    // does too — but its tests do not. Naming them keeps the rss Worker's suite, which has its
    // own runner, out of this run. The promote Worker has none: its tests live in
    // workers/app/test and match the first pattern. The newsletter Worker has none either: the
    // app's tests already import its record.js.
    include: ["workers/app/test/**/*.test.js", "workers/newsletter/test/**/*.test.js"],
    // The OAuth provider imports `cloudflare:workers` itself; Node loads a dependency as it is, so
    // it is bundled through vite instead, where the alias above reaches its import too.
    server: { deps: { inline: ["@cloudflare/workers-oauth-provider"] } },
    coverage: {
      // Off unless asked for (`--coverage`, as tests/test_worker_js_suite.py asks): the thresholds
      // below are for the whole suite, and a run of one test file would fail them.
      provider: "v8",
      include: ["workers/app/src/**", "workers/newsletter/src/**", "workers/promote/src/**"],
      // Cobertura, as coverage.xml is: diff-cover reads several XML reports at once but no mix of
      // XML and lcov.
      reporter: ["text-summary", "json-summary", "cobertura"],
      // grade A: about 1.5 points under what origin/main measured on 2026-12-11 (lines 97.99,
      // branches 92.36), so ordinary drift passes and a large loss does not.
      thresholds: { lines: 96, branches: 91 },
    },
  },
});
