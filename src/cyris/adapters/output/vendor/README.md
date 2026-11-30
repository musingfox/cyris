# Vendored browser code

Kept as `src/cyris/entrypoints/static/vendor/` keeps its own: the built file, its licence and how
it was built. This copy sits beside the templates because `HtmlDigestWriter` inlines it into the
interest page (§6 *interest* of `docs/design/ui-language.md`): the hosted page's policy runs inline
script only, and an adapter reads nothing from `entrypoints/`.

## `d3-force.js`

The interest map's layout engine: the `d3-force` package, version **3.0.1** (npm, integrity
`sha512-kAaaHLFebBYwgi5cYBXAI8vKrQFMCD2MEswj2QuPKKbdU1wYLc8WXtS7O8F/b6POCIe3gJjY6hkDstHi1yMETQ==`),
bundled into one classic script that sets `globalThis.d3` to the five functions the map uses:
`forceCenter`, `forceCollide`, `forceLink`, `forceManyBody` and `forceSimulation`. Its
dependencies come in with it as far as those five reach them: `d3-dispatch` 3.0.2
(`sha512-sAzH4Y4nsLo8eSqw5jKiZt+LU2wZmL/qS+OkxQGjhwazB/D7TY34R/QK1eshfGr7cZEKymKZ/Haem7m+lu98Sg==`),
`d3-quadtree` 3.0.2
(`sha512-9Lu9mqJKRbIk0d6mKDjpvPURaPdwHVK5CYbcdd0/4vBgz4ldz/7TIOse3kNERsByGNfld58KEco507AztJWyTQ==`)
and `d3-timer` 3.0.2
(`sha512-1Il1aliroVSErrv5aulRBxAY+7+DnaoLIWGd1C6SsBTWDeobWiP/V69vwb8vT6abR1kKwaNe1196pmaQ1fK90A==`).

Licence: ISC, copyright Mike Bostock; the full text is `d3-force.LICENSE` beside it. The three
dependencies ship the same text word for word, so the one file covers all four. None ships a
NOTICE file.

Built with bun 1.4.4 in an empty directory outside the repo:

```sh
bun init -y
bun add d3-force@3.0.1
cat > entry.js <<'EOF'
import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation } from "d3-force";
globalThis.d3 = { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation };
EOF
bun build entry.js --minify --target=browser --format=iife --outfile d3-force.js
cp node_modules/d3-force/LICENSE d3-force.LICENSE
```

The output is 14,131 bytes (5,532 gzipped at gzip's default level, 5,530 at `-9`), SHA-256
`63d6ed0afa5bf4c0f7c2c085dd777fad7a0ceb73a54890949c7f6420dae5c6e5`; a second build gives the same
bytes. Replace the file only by rerunning these steps at a new pinned version, and update the
versions, hashes and sizes here.
