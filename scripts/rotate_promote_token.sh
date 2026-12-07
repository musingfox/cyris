#!/usr/bin/env bash
# Rotates the promote tokens (ADR-0072): two new values, each set on the promote Worker and on
# the app Worker. The vote bearer is PROMOTE_VOTE_TOKEN there and CYRIS_PROMOTE_VOTE_TOKEN here;
# the sync bearer is PROMOTE_SYNC_TOKEN and CYRIS_PROMOTE_SYNC_TOKEN. The owner runs it from a
# terminal; it asks first.
#
# Each value is made here and reaches wrangler on stdin, never in argv, where `ps` would show it.
# It is printed nowhere and kept nowhere, because nobody needs it afterwards: the app attaches the
# vote bearer server-side and the container is started with the app's sync secret. --env-file
# /dev/null keeps wrangler off .env, whose CLOUDFLARE_API_TOKEN is the narrow deploy token; this
# script reads and writes no .env either.
#
#   scripts/rotate_promote_token.sh            rotate
#   scripts/rotate_promote_token.sh check-old  ask for the promote Worker's URL and the old single
#                                              value, and pass only when the URL answers as the promote
#                                              Worker and all three routes answer the value 401
set -euo pipefail
cd "$(dirname "$0")/.."

WRANGLER=(bun x wrangler)
NO_DOTENV=(--env-file /dev/null)

# put_secret CONFIG NAME VALUE: VALUE reaches wrangler on stdin.
put_secret() {
  printf '%s' "$3" | "${WRANGLER[@]}" secret put "$2" --config "$1" "${NO_DOTENV[@]}"
}

# rotate_one PROMOTE_NAME APP_NAME: one new value for both Workers.
rotate_one() {
  local token
  token=$(openssl rand -hex 32)
  put_secret workers/promote/wrangler.toml "$1" "$token"
  if ! put_secret wrangler.toml "$2" "$token"; then
    echo "cyris-promote has the new $1 and cyris-app does not have $2, so that bearer is refused. Run this again." >&2
    exit 1
  fi
}

rotate() {
  echo "This sets new promote tokens on cyris-promote (PROMOTE_VOTE_TOKEN, PROMOTE_SYNC_TOKEN)"
  echo "and cyris-app (CYRIS_PROMOTE_VOTE_TOKEN, CYRIS_PROMOTE_SYNC_TOKEN)."
  echo "Votes and the vote pull are refused between the puts, and pages published before 2026-09-01 lose their vote buttons."
  local answer
  read -r -p 'Type "yes" to rotate: ' answer
  if [[ "$answer" != yes ]]; then
    echo "Nothing changed."
    exit 1
  fi
  rotate_one PROMOTE_VOTE_TOKEN CYRIS_PROMOTE_VOTE_TOKEN
  rotate_one PROMOTE_SYNC_TOKEN CYRIS_PROMOTE_SYNC_TOKEN
  cat <<'EOF'
Rotated. To check it:
1. Run scripts/rotate_promote_token.sh check-old with the old single value, from .env's
   CYRIS_PROMOTE_TOKEN or a page published before 2026-09-01. It passes on the promote Worker's 401 from each route.
2. Vote on the latest digest: the button is accepted, and the next digest run's
   promote-sync logs "Synced N vote(s)".
3. Neither Worker reads the old names any more. Delete the stale secrets, each with a
   confirmation prompt:
     bun x wrangler secret delete PROMOTE_TOKEN --config workers/promote/wrangler.toml --env-file /dev/null
     bun x wrangler secret delete CYRIS_PROMOTE_TOKEN --config wrangler.toml --env-file /dev/null
4. A CYRIS_PROMOTE_TOKEN line in .env still holds the old value. Delete it; this
   script leaves .env alone.
EOF
}

# ask METHOD URL: the answer's body, then its status on a line of its own. Further headers come on
# stdin (-H @-), so the token is not in curl's argv and nothing in it or in the URL needs quoting.
# The body sent is empty JSON, so a route that wrongly accepted a token answers 400 and changes
# nothing.
ask() {
  curl -sS -g -X "$1" -H @- -H 'Content-Type: application/json' --data '{}' -w '\n%{http_code}' --url "$2"
}

check_old() {
  local url old route answer failed=0
  read -r -p "The promote Worker's URL (https://cyris-promote.<subdomain>.workers.dev): " url
  read -r -s -p "The old token (not shown): " old
  echo
  # A 401 alone could come from any server. Only the promote Worker answers an unknown route 404
  # without a token (rss and newsletter ask for one first), so that is asked before OLD is sent.
  answer=$(ask GET "${url%/}/not-a-route" </dev/null)
  if [[ "$answer" != '{"error":"not found"}'$'\n404' ]]; then
    echo "FAIL: this URL does not answer as the promote Worker (status ${answer##*$'\n'} on an unknown route)." >&2
    echo "Check the URL, and that cyris-promote has been deployed with the two-bearer code. The old token was not sent." >&2
    exit 1
  fi
  for route in "GET /promotions" "POST /promote" "POST /ack"; do
    answer=$(printf 'Authorization: Bearer %s\n' "$old" | ask "${route% *}" "${url%/}${route#* }")
    if [[ "$answer" == '{"error":"unauthorized"}'$'\n401' ]]; then
      echo "ok: $route refuses the old token (401)."
    else
      echo "FAIL: $route answered ${answer##*$'\n'} to the old token." >&2
      failed=1
    fi
  done
  unset old
  if [[ "$failed" == 0 ]]; then
    echo "PASS: the promote Worker refuses the old token on every route."
  else
    exit 1
  fi
}

case "${1:-rotate}" in
  rotate) rotate ;;
  check-old) check_old ;;
  *)
    echo "usage: scripts/rotate_promote_token.sh [check-old]" >&2
    exit 2
    ;;
esac
