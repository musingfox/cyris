#!/usr/bin/env bash
# Sets the retention rule of the hosted Worker's R2 backup bucket (docs/hosted-tenants.md §11.1):
# every object is deleted `backup_days` after upload, `backup_days` being the value of
# workers/app/src/hosted_legal.json, the same one the privacy policy tells readers. The number is
# written nowhere else, so the policy and the rule cannot name different periods.
#
# Needs CYRIS_HOSTED_BACKUP_BUCKET, the backup bucket's name (wrangler.hosted.toml holds only a
# placeholder, ADR-0087), CLOUDFLARE_ACCOUNT_ID, the trial account's id, and a wrangler login that
# can edit the bucket. `--dry-run` prints the command and runs nothing, so it needs only the first. Wrangler reads no
# .env here (--env-file /dev/null): production's token must not act on the trial account.
set -euo pipefail
cd "$(dirname "$0")/.."

LEGAL=workers/app/src/hosted_legal.json
RULE=expire-exports

DRY_RUN=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  *) echo "usage: scripts/r2_backup_lifecycle.sh [--dry-run]" >&2; exit 2 ;;
esac

BUCKET=${CYRIS_HOSTED_BACKUP_BUCKET:?set CYRIS_HOSTED_BACKUP_BUCKET to the backup bucket\'s name}

days=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["backup_days"])' "$LEGAL")
case "$days" in
  "" | *[!0-9]* | 0) echo "backup_days in $LEGAL is not a positive whole number: $days" >&2; exit 1 ;;
esac

cmd=(bun x wrangler r2 bucket lifecycle add "$BUCKET" "$RULE" --expire-days "$days"
  --config wrangler.hosted.toml --env-file /dev/null)

if ((DRY_RUN)); then
  printf '%q ' "${cmd[@]}"
  printf '\n'
  exit 0
fi

: "${CLOUDFLARE_ACCOUNT_ID:?set CLOUDFLARE_ACCOUNT_ID to the trial account id}"
"${cmd[@]}"
