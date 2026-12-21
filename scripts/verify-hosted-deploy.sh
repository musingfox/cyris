#!/usr/bin/env bash
# The release's look at the hosted Worker after its deploy (ADR-0119): it fails unless, within a
# few asks, production answers all three of
#   1. the operator host's GET /hosted/build names the deployed commit, GITHUB_SHA;
#   2. the same answer says the registry was reached and holds at least one tenant;
#   3. the reader host serves its sign-in page, GET /login, with 200.
# Nothing is rolled back: a red job tells the owner, who decides (docs/operations.md).
#
#   GITHUB_SHA=<sha> HOSTED_OPERATOR_URL=https://<operator host> HOSTED_READER_URL=https://<reader host> \
#     CYRIS_HOSTED_ACCESS_CLIENT_ID=... CYRIS_HOSTED_ACCESS_CLIENT_SECRET=... verify-hosted-deploy.sh
#
# The repository is public and anyone can read a run's log, so what is printed is the status codes,
# the commit and the tenant count, and never a host or a credential. The service token reaches curl
# in a config file on stdin, never on its command line. No -v, which would echo the headers, no -L,
# which would follow a redirect to another host with them attached, and no -S, whose error text
# names the host, which a secret's exact-match mask misses (ADR-0087); curl's exit code says what
# failed without it.
set -euo pipefail

# grade A: `wrangler deploy` puts the new version on all traffic as it returns
# (developers.cloudflare.com/workers/versions-and-deployments/), but a Durable Object, the
# registry's included, restarts on the new code, and a request caught in that restart is refused.
# Six asks 15 seconds apart, the first 15 seconds after the deploy, give that a minute and a half
# before the job turns red; a deploy that went right answers on the first.
ATTEMPTS=6
PAUSE_SECONDS=15
# grade A: one request's limit, far past the Worker's answer, so a host that never answers costs
# at most this much per ask.
REQUEST_SECONDS=20

for name in GITHUB_SHA HOSTED_OPERATOR_URL HOSTED_READER_URL CYRIS_HOSTED_ACCESS_CLIENT_ID CYRIS_HOSTED_ACCESS_CLIENT_SECRET; do
  if [ -z "${!name:-}" ]; then
    echo "$name is unset, so production cannot be asked" >&2
    exit 1
  fi
done
operator=${HOSTED_OPERATOR_URL%/}
reader=${HOSTED_READER_URL%/}
body=$(mktemp)
trap 'rm -f "$body"' EXIT

for attempt in $(seq 1 "$ATTEMPTS"); do
  sleep "$PAUSE_SECONDS"
  rc=0
  status=$(printf 'url = "%s/hosted/build"\nheader = "CF-Access-Client-Id: %s"\nheader = "CF-Access-Client-Secret: %s"\n' \
    "$operator" "$CYRIS_HOSTED_ACCESS_CLIENT_ID" "$CYRIS_HOSTED_ACCESS_CLIENT_SECRET" \
    | curl -s -m "$REQUEST_SECONDS" --config - -o "$body" -w '%{http_code}') || { rc=$?; status=000; }
  commit="" reached="" tenants=""
  case "$status" in
    200)
      commit=$(jq -r '.git_sha // empty' "$body" 2>/dev/null) || commit=""
      reached=$(jq -r '.registry_reached | tostring' "$body" 2>/dev/null) || reached=""
      tenants=$(jq -r '.tenants // empty' "$body" 2>/dev/null) || tenants=""
      build="HTTP 200"
      ;;
    302) build="HTTP 302, Cloudflare Access redirected to its login page: the service token was not accepted" ;;
    401) build="HTTP 401, Access refused the service token (expired, or no Service Auth policy allows it)" ;;
    403) build="HTTP 403, Access or the hosted Worker refused: does a policy of the operator host's Access application allow the token, is its Client ID in CYRIS_HOSTED_OPERATORS, and are CYRIS_ACCESS_TEAM_DOMAIN and CYRIS_ACCESS_AUD right?" ;;
    000) build="no HTTP answer, curl exit code $rc" ;;
    *) build="HTTP $status" ;;
  esac
  sign_in_rc=0
  sign_in=$(curl -s -m "$REQUEST_SECONDS" -o /dev/null -w '%{http_code}' "$reader/login") || { sign_in_rc=$?; sign_in=000; }

  failed=()
  [ "$commit" = "$GITHUB_SHA" ] || failed+=("the operator host reports commit ${commit:-nothing}, not the deployed $GITHUB_SHA")
  [ "$reached" = true ] || failed+=("the registry was not reached")
  if ! [[ "$tenants" =~ ^[0-9]+$ ]] || [ "$tenants" -lt 1 ]; then
    failed+=("the registry holds ${tenants:-no count of} tenants, not at least 1")
  fi
  if [ "$sign_in" != 200 ]; then
    if [ "$sign_in" = 000 ]; then
      failed+=("the reader host's sign-in page gave no HTTP answer, curl exit code $sign_in_rc")
    else
      failed+=("the reader host's sign-in page answers HTTP $sign_in, not 200")
    fi
  fi
  echo "attempt $attempt: /hosted/build $build: commit ${commit:-none}, registry reached: ${reached:-unknown}, tenants: ${tenants:-unknown}; sign-in page HTTP $sign_in"
  if [ ${#failed[@]} -eq 0 ]; then
    summary="cyris-hosted reports $GITHUB_SHA, the deployed commit; its registry holds $tenants tenants, and its sign-in page answers 200"
    echo "$summary"
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then echo "$summary" >>"$GITHUB_STEP_SUMMARY"; fi
    exit 0
  fi
done

echo "production does not answer as the deployed commit after $ATTEMPTS asks:" >&2
printf '  %s\n' "${failed[@]}" >&2
echo "Nothing was rolled back; docs/operations.md says what to do." >&2
exit 1
