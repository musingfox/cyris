#!/usr/bin/env bash
# Render the deployable copy of wrangler.hosted.toml, with the owner's operator host and buckets in
# place of its placeholders.
#
# The tracked file holds placeholders where the owner's values were, so neither the public tree nor
# a release log carries them (ADR-0087). The deploy supplies them here, from the environment, and the
# result is a build artifact: generated, used, never committed. The owner's vars are not written
# into it: the deploy passes CYRIS_STORE_HOSTED_OPERATOR_HOST, and the issue mail's pilot tenant
# when it is set, with wrangler's --var, which wrangler prints as "(hidden)".
#
# Usage: CYRIS_STORE_HOSTED_OPERATOR_HOST=... CYRIS_HOSTED_BACKUP_BUCKET=... \
#   CYRIS_HOSTED_READING_BUCKET=... render-hosted-config.sh [out_path]
# out_path defaults to wrangler.hosted.deploy.toml at the repo root, beside the template: wrangler
# reads `main` and the Dockerfile relative to the config file.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
src=$root/wrangler.hosted.toml
out=${1:-$root/wrangler.hosted.deploy.toml}

# The placeholders the template carries, each on exactly one line.
operator_line='pattern = "operator.example.com"'
backup_line='bucket_name = "example-hosted-backup"'
reading_line='bucket_name = "example-hosted-reading"'

# need NAME PLACEHOLDER: exits 1 unless NAME is set to something other than its placeholder.
need() {
  local name=$1 placeholder=$2 value=${!1:-}
  if [ -z "$value" ]; then
    echo "$name is empty; set it to the deployment's own value (ADR-0087)" >&2
    exit 1
  fi
  if [ "$value" = "$placeholder" ]; then
    echo "$name is still the placeholder $placeholder; set it to the deployment's own value" >&2
    exit 1
  fi
  # A hostname or an R2 bucket name: lowercase letters, digits, dots and hyphens only. The value goes
  # into the TOML unescaped, so anything else, such as a quote or a newline, is refused, not written.
  if ! [[ "$value" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]]; then
    echo "$name must be a lowercase hostname or bucket name (letters, digits, dots, hyphens)" >&2
    exit 1
  fi
}
need CYRIS_STORE_HOSTED_OPERATOR_HOST operator.example.com
need CYRIS_HOSTED_BACKUP_BUCKET example-hosted-backup
need CYRIS_HOSTED_READING_BUCKET example-hosted-reading

# Anchored on the exact lines the tracked file carries: a near-miss must fail loudly rather than
# deploy a placeholder.
for line in "$operator_line" "$backup_line" "$reading_line"; do
  matches=$(grep -cxF "$line" "$src" || true)
  if [ "$matches" != "1" ]; then
    echo "wrangler.hosted.toml has $matches lines reading '$line', expected exactly 1" >&2
    exit 1
  fi
done

awk -v operator_line="$operator_line" -v backup_line="$backup_line" -v reading_line="$reading_line" \
  -v operator="$CYRIS_STORE_HOSTED_OPERATOR_HOST" -v backup="$CYRIS_HOSTED_BACKUP_BUCKET" \
  -v reading="$CYRIS_HOSTED_READING_BUCKET" '
  $0 == operator_line { print "pattern = \"" operator "\""; next }
  $0 == backup_line { print "bucket_name = \"" backup "\""; next }
  $0 == reading_line { print "bucket_name = \"" reading "\""; next }
  { print }
' "$src" >"$out"

echo "$out"
