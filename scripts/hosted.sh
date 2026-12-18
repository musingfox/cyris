#!/usr/bin/env bash
# Deploys and drives the hosted Worker `cyris-hosted` (wrangler.hosted.toml) on the trial
# account. docs/hosted-tenants.md says which step runs which subcommand.
#
# deploy ships only what git holds at origin/main, whatever this checkout's branch, edits or
# untracked files. After the account is confirmed it fetches origin main (a failed fetch refuses),
# checks that commit out into a detached worktree in a temp directory, which it removes however it
# ends, and runs scripts/check.sh there, refusing if it fails. It then refuses if that worktree has
# a tracked change or an untracked path the repo's .gitignore files do not cover (it lists up to
# 10; .git/info/exclude and a global excludes file do not count, since the image build copies those
# files), or if its HEAD moved, since check.sh may have changed either. Only then does it run
# wrangler deploy there, with the commit's full sha in --message and its first 12 characters in
# --tag, which `wrangler deployments list` shows. wrangler.hosted.toml is a template (ADR-0087): the
# deploy renders wrangler.hosted.deploy.toml there with scripts/render-hosted-config.sh from
# .env.hosted's CYRIS_STORE_HOSTED_OPERATOR_HOST, CYRIS_HOSTED_BACKUP_BUCKET and
# CYRIS_HOSTED_READING_BUCKET, refusing before anything else when one is missing, and passes the
# operator host, and CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT when that is set, with --var. The
# Flagship app id, CYRIS_HOSTED_FLAGSHIP_APP_ID, is rendered as the FLAGS binding when .env.hosted
# holds it, and without it the deploy has no binding and every feature flag is off (ADR-0109). There is no
# flag, variable or switch that skips any of it.
#
# The account is the CLOUDFLARE_ACCOUNT_ID line of the repo's .env, parsed out alone: the file is
# never sourced, and no other key of it, above all production's CLOUDFLARE_API_TOKEN, reaches
# wrangler or cf. Without that line it is asked for. A wrong account would put the hosted Worker's
# secrets on another one, so deploy, secrets and delete still print the account's name and do
# nothing until you type "yes".
#
# Every operator route is called on the operator host, CYRIS_STORE_HOSTED_OPERATOR_HOST in
# .env.hosted, the custom domain Access covers whole (ADR-0033); the readers' host
# serves none of them, and the Worker has no workers.dev URL.
#
# .env.hosted (gitignored, mode 600) is the one state file: the values secrets and the route
# commands offer back, each read by name, never sourced. A line
# is KEY=VALUE split at its first "="; a trailing CR and the whitespace round key and value are
# dropped, and so is one pair of matching quotes round the value, nothing else. secrets
# lists the Worker's set secret names, then asks for each in turn: it says whether the name is
# already set, offers the saved value (or, for the team domain, AUD and operators, what `cf` reads
# from Cloudflare), and Enter takes that, or keeps a name already set. What was typed can be saved
# there once, afterwards. The secrets are read without echo, shown only as their first four
# characters, and reach wrangler and curl on stdin, never in argv, where `ps` would show them.
set -euo pipefail
cd "$(dirname "$0")/.."

CONFIG=wrangler.hosted.toml
STATE=.env.hosted
# The repo's own wrangler (package.json), so the deploy is the version the tests dry-ran.
WRANGLER=(bun x wrangler)
# .env holds production's secrets; wrangler must not read it into a hosted deploy.
NO_DOTENV=(--env-file /dev/null)

# Every wrangler call goes through here, whoami included: the hosted config, and never .env,
# whose CLOUDFLARE_API_TOKEN would make one call act as another credential than the next, so
# the account a confirmation names could differ from the one deploy acts on.
run_wrangler() {
  "${WRANGLER[@]}" "$@" --config "$CONFIG" "${NO_DOTENV[@]}"
}

unset ACCOUNT_ID CLOUDFLARE_ACCOUNT_ID OPERATOR_HOST OPERATOR_URL ACCESS_ID ACCESS_SECRET
touch "$STATE"
chmod 600 "$STATE"
# Only these keys are read back, each by name, never sourced; anything else in the file is ignored.
STATE_KEYS=(
  CYRIS_ACCESS_TEAM_DOMAIN CYRIS_ACCESS_AUD CYRIS_HOSTED_OPERATORS ANTHROPIC_API_KEY
  CLOUDFLARE_EMBEDDING_API_TOKEN CYRIS_HOSTED_OPERATOR_WEBHOOK CYRIS_HOSTED_MAIL_FROM
  CLOUDFLARE_AIG_TOKEN CLOUDFLARE_ANALYTICS_TOKEN CYRIS_ACCESS_CLIENT_ID CYRIS_ACCESS_CLIENT_SECRET
  CYRIS_STORE_HOSTED_OPERATOR_HOST CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT CYRIS_HOSTED_BACKUP_BUCKET
  CYRIS_HOSTED_READING_BUCKET CYRIS_HOSTED_GOOGLE_CLIENT_ID CYRIS_HOSTED_GOOGLE_CLIENT_SECRET
  CYRIS_HOSTED_CLAUDE_CLIENT_ID CYRIS_HOSTED_CLAUDE_CLIENT_SECRET CYRIS_HOSTED_FLAGSHIP_APP_ID
  CYRIS_LOGIN_TURNSTILE_SITEKEY CYRIS_LOGIN_TURNSTILE_SECRET
)

# trim TEXT: TEXT without the whitespace around it.
trim() {
  local text=$1
  text=${text#"${text%%[![:space:]]*}"}
  text=${text%"${text##*[![:space:]]}"}
  printf '%s' "$text"
}

for k in "${STATE_KEYS[@]}"; do printf -v "STATE_$k" '%s' ''; done
# A line is KEY=VALUE split at its first "=", so a value keeps every "=" after it, a base64 one's
# padding included. A hand-edited file is read as a dotenv one is: a CR at the end of the line, and
# the whitespace around the key and the value, go, and so does one pair of matching quotes round the
# value. Nothing else is unescaped.
while IFS= read -r line || [[ -n "$line" ]]; do
  line=${line%$'\r'}
  [[ "$line" == *=* ]] || continue
  key=$(trim "${line%%=*}")
  value=$(trim "${line#*=}")
  if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then value=${BASH_REMATCH[1]}; fi
  for k in "${STATE_KEYS[@]}"; do
    [[ "$key" == "$k" ]] && printf -v "STATE_$k" '%s' "$value"
  done
done <"$STATE"

# The operator host, CYRIS_STORE_HOSTED_OPERATOR_HOST in .env.hosted: the one host every operator
# route is on. wrangler.hosted.toml holds only a placeholder for it (ADR-0087). Empty when the file
# names none, which need_operator_host refuses.
OPERATOR_HOST=$STATE_CYRIS_STORE_HOSTED_OPERATOR_HOST
OPERATOR_URL=https://$OPERATOR_HOST

# need_operator_host: exits 1 unless .env.hosted names the operator host.
need_operator_host() {
  [[ -n "$OPERATOR_HOST" ]] || {
    echo "no CYRIS_STORE_HOSTED_OPERATOR_HOST in $STATE; the operator routes are on that host" >&2
    exit 1
  }
}

# need_deploy_values: exits 1, naming the first one missing, unless .env.hosted holds the values a
# deploy renders wrangler.hosted.toml's placeholders with. The pilot tenant may be missing: then no
# tenant's readers are mailed (ADR-0081). So may the Flagship app id: then every flag is off (ADR-0109).
need_deploy_values() {
  local key
  for key in CYRIS_STORE_HOSTED_OPERATOR_HOST CYRIS_HOSTED_BACKUP_BUCKET CYRIS_HOSTED_READING_BUCKET; do
    [[ -n "$(state_get "$key")" ]] || {
      echo "refusing to deploy: no $key in $STATE; the deploy fills wrangler.hosted.toml's placeholder with it" >&2
      exit 1
    }
  done
}

# state_get KEY: the value .env.hosted holds for KEY, empty when it holds none.
state_get() {
  local var=STATE_$1
  printf '%s' "${!var}"
}

# set_state KEY VALUE: rewrite the file with KEY=VALUE through a temp file, so a failed write
# leaves the old one. The temp file holds every saved secret, so it is made mode 600 from the first
# byte (a stale one is removed first, or it would keep its own mode), not chmod-ed after the copy.
set_state() {
  local key=$1 value=$2
  (
    umask 077
    rm -f "$STATE.new"
    grep -v "^$key=" "$STATE" >"$STATE.new" || true
    printf '%s=%s\n' "$key" "$value" >>"$STATE.new"
  )
  mv "$STATE.new" "$STATE"
  printf -v "STATE_$key" '%s' "$value"
}

# The runbook's tenants are the ones the seed names sources for. The Worker's own list is its
# registry (ADR-0030), which `register` writes them into before anything else addresses them.
# `check` is the one command that does not use this list: it reads the registry's (GET /hosted/spend),
# so a tenant a reader's first sign-in made is judged too.
SEED=workers/app/src/hosted_seed.json
TENANTS=$(python3 -c 'import json, sys; print(" ".join(json.load(open(sys.argv[1]))["sources"]))' "$SEED")

# ask NAME PROMPT [secret]: read a value typed now; a secret is read without echo.
ask() {
  local name=$1 prompt=$2 kind=${3:-} value
  if [[ "$kind" == secret ]]; then
    read -rsp "$prompt: " value
    echo >&2
  else
    read -rp "$prompt: " value
  fi
  [[ -n "$value" ]] || { echo "$name is required" >&2; exit 1; }
  printf -v "$name" '%s' "$value"
}

# env_account: the value of the CLOUDFLARE_ACCOUNT_ID line of .env, empty when there is none.
# The one line is parsed out; the file is never sourced and no other key leaves it.
env_account() {
  [[ -f .env ]] || return 0
  local key value
  while IFS='=' read -r key value || [[ -n "$key" ]]; do
    key=${key//[[:space:]]/}
    [[ "${key#export}" == CLOUDFLARE_ACCOUNT_ID ]] || continue
    value=${value%$'\r'}
    value=${value%% \#*}
    value=${value#"${value%%[![:space:]]*}"}
    value=${value%"${value##*[![:space:]]}"}
    if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then value=${BASH_REMATCH[1]}; fi
    printf '%s' "$value"
    return 0
  done <.env
}

ask_account() {
  ACCOUNT_ID=$(env_account)
  if [[ -n "$ACCOUNT_ID" ]]; then
    [[ "$ACCOUNT_ID" =~ ^[0-9a-f]{32}$ ]] || { echo "CLOUDFLARE_ACCOUNT_ID in .env must be 32 hex characters" >&2; exit 1; }
    echo "ACCOUNT_ID $ACCOUNT_ID (CLOUDFLARE_ACCOUNT_ID in .env)"
  else
    ask ACCOUNT_ID "ACCOUNT_ID of the trial Cloudflare account (dashboard > Account home > Account ID)"
    [[ "$ACCOUNT_ID" =~ ^[0-9a-f]{32}$ ]] || { echo "ACCOUNT_ID must be 32 hex characters" >&2; exit 1; }
  fi
  export CLOUDFLARE_ACCOUNT_ID=$ACCOUNT_ID
}

# confirm_account ACTION: name the account wrangler will act on, then require "yes".
confirm_account() {
  local action=$1 name answer
  # </dev/null: whoami must not take the answer you type next.
  name=$(run_wrangler whoami --json </dev/null 2>/dev/null | python3 -c '
import json, sys
text = sys.stdin.read()
whoami, _ = json.JSONDecoder().raw_decode(text[text.find("{"):])
names = [a.get("name") or "(unnamed)" for a in whoami.get("accounts") or [] if a.get("id") == sys.argv[1]]
print(names[0]) if names else sys.exit(1)
' "$ACCOUNT_ID") || {
    echo "the user logged in to wrangler cannot see account $ACCOUNT_ID; run: bun x wrangler login" >&2
    exit 1
  }
  echo "About to $action cyris-hosted on:"
  echo "  account id:   $ACCOUNT_ID"
  echo "  account name: $name (from wrangler whoami)"
  read -rp "Type yes to go on with this account: " answer
  [[ "$answer" == yes ]] || { echo "not confirmed; nothing was done" >&2; exit 1; }
}

# put_secret NAME VALUE: VALUE reaches wrangler on stdin.
put_secret() {
  printf '%s' "$2" | run_wrangler secret put "$1"
}

# mask VALUE: the first four characters of a secret, enough to tell it from another and no more.
mask() {
  if ((${#1} > 8)); then printf '%s***' "${1:0:4}"; else printf '****'; fi
}

# SET_NAMES: the secret names the Worker has set, space-padded, or empty when it could not be asked.
# WHY wrangler and not `cf workers secrets list`: the secrets are put through run_wrangler, so the
# list is read as the same logged-in user, with the same config, as the account confirmed above;
# cf may be logged in as someone else, and a name it could not see would read as "not set".
list_set_secrets() {
  SET_NAMES=
  local names
  # </dev/null: the list must not take the answer you type next.
  if names=$(run_wrangler secret list </dev/null 2>/dev/null | python3 -c '
import json, sys
text = sys.stdin.read()
listed, _ = json.JSONDecoder().raw_decode(text[text.find("["):])
print(" ".join(s["name"] for s in listed))
'); then
    SET_NAMES=" $names "
  else
    echo "could not list the Worker's secrets (run: bun x wrangler login); every name is treated as not set" >&2
  fi
}

# cf_json OUTFILE ARGS...: one `cf` call, run where no .env is, so cf takes no CLOUDFLARE_API_TOKEN
# from it (production's narrow deploy token), and with none from the shell either: it acts as the
# user cf is logged in as, on ACCOUNT_ID. Its answer lands in OUTFILE; on failure CF_REASON says why.
cf_json() {
  local out=$1 err rc=0
  shift
  err=$(mktemp "${TMPDIR:-/tmp}/cyris-hosted-cf.XXXXXX")
  (cd workers && env -u CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID="$ACCOUNT_ID" cf "$@" </dev/null >"$out" 2>"$err") || rc=$?
  CF_REASON=$(head -c 300 "$err" | tr '\n' ' ')
  rm -f "$err"
  [[ -n "$CF_REASON" ]] || CF_REASON="cf exited $rc"
  return "$rc"
}

# cf_pick MODE FILE...: what the cf answers say, as the python below reads them. team: the
# organization's auth_domain. app: the Access application covering HOST's /hosted/* (its AUD), HOST
# the operator host, which the application covers whole, and
# the one service token its policies allow (its Client ID), as "AUD<tab>CLIENT_ID", each empty when
# it cannot be told; the reason goes to stderr.
cf_pick() {
  python3 -c '
import fnmatch, json, sys


def load(path):
    text = open(path).read()
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    data, _ = json.JSONDecoder().raw_decode(text[min(starts):])
    return data["result"] if isinstance(data, dict) and "result" in data else data


def say(message):
    print("cf: " + message, file=sys.stderr)


def covers(app, host):
    domains = [app.get("domain") or ""] + list(app.get("self_hosted_domains") or [])
    domains += [d.get("uri", "") for d in app.get("destinations") or [] if isinstance(d, dict)]
    for domain in domains:
        domain = domain.split("://", 1)[-1]
        name, slash, rest = domain.partition("/")
        path = slash + rest
        if fnmatch.fnmatch(host, name) and (
            path in ("", "/") or fnmatch.fnmatch("/hosted/x", path) or path.rstrip("/") == "/hosted"
        ):
            return True
    return False


def describe(items, key):
    return ", ".join("%s (%s)" % (i.get("name") or "unnamed", i.get(key)) for i in items)


try:
    mode = sys.argv[1]
    if mode == "team":
        domain = (load(sys.argv[2]) or {}).get("auth_domain") or ""
        if not domain:
            say("the Zero Trust organization has no auth_domain")
        print(domain.split("://", 1)[-1])
        sys.exit(0)
    apps, tokens_file, host = load(sys.argv[2]), sys.argv[3], sys.argv[4]
    found = [a for a in apps or [] if covers(a, host)]
    if not found:
        say("no Access application covers %s/hosted/*" % host)
        print("\t")
        sys.exit(0)
    if len(found) > 1:
        say("several Access applications cover %s/hosted/*: %s" % (host, describe(found, "aud")))
        print("\t")
        sys.exit(0)
    app = found[0]
    ids, any_token = [], False
    for policy in app.get("policies") or []:
        if not isinstance(policy, dict) or policy.get("decision") not in ("allow", "non_identity"):
            continue
        for rule in policy.get("include") or []:
            any_token = any_token or "any_valid_service_token" in rule
            if rule.get("service_token"):
                ids.append(rule["service_token"].get("token_id"))
    if tokens_file == "-":
        say("the service tokens could not be read, so no Client ID is offered")
        print((app.get("aud") or "") + "\t")
        sys.exit(0)
    tokens = load(tokens_file) or []
    by_id = {t.get("id"): t for t in tokens}
    allowed = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
    client = ""
    if len(allowed) == 1:
        client = allowed[0].get("client_id") or ""
    elif allowed:
        say("%s allows several service tokens: %s" % (app.get("name"), describe(allowed, "client_id")))
    elif any_token:
        say("%s allows any valid service token; the account has: %s" % (app.get("name"), describe(tokens, "client_id")))
    else:
        say("no service token is named by the policies of %s" % app.get("name"))
    print((app.get("aud") or "") + "\t" + client)
except Exception as error:
    print("cf: could not read the answer: %s" % error, file=sys.stderr)
    sys.exit(1)
' "$@"
}

# The lookups below set CF_DEFAULT (and CF_AUD, CF_CLIENT_ID); a failure prints why and leaves it
# empty, so the name is asked. Each cf call is made at most once, and only for a name that needs it.
lookup_team_domain() {
  CF_DEFAULT=
  local out=$CF_DIR/org.json
  if ! cf_json "$out" zero-trust organization get; then
    echo "cf could not read the team domain: $CF_REASON" >&2
    return 0
  fi
  CF_DEFAULT=$(cf_pick team "$out") || true
}

lookup_app() {
  CF_DEFAULT=
  [[ -z "${CF_APP_LOOKED:-}" ]] || return 0
  CF_APP_LOOKED=1 CF_AUD= CF_CLIENT_ID=
  local apps=$CF_DIR/apps.json tokens=$CF_DIR/tokens.json host=$OPERATOR_HOST picked
  if ! cf_json "$apps" zero-trust access applications list --domain "$host"; then
    echo "cf could not read the Access applications: $CF_REASON" >&2
    return 0
  fi
  if ! cf_json "$tokens" zero-trust access service-tokens list; then
    echo "cf could not read the service tokens: $CF_REASON" >&2
    tokens=-
  fi
  picked=$(cf_pick app "$apps" "$tokens" "$host") || return 0
  CF_AUD=${picked%%$'\t'*} CF_CLIENT_ID=${picked#*$'\t'}
}

default_team_domain() { lookup_team_domain; }
default_aud() { lookup_app; CF_DEFAULT=$CF_AUD; }
default_operators() { lookup_app; CF_DEFAULT=$CF_CLIENT_ID; }

# secret_step VAR KEY PROMPT KIND [DEFAULT_FN]: say whether the Worker already has KEY, then read
# its value into VAR. A name not yet set is offered .env.hosted's value, else DEFAULT_FN's (a cf
# lookup), and Enter takes it; a name already set is offered nothing and Enter keeps it (VAR is
# left empty, so no put). A secret KIND is read without echo and a default for it shown masked; an
# optional_secret is one too, and Enter with nothing to offer skips it.
secret_step() {
  local var=$1 key=$2 prompt=$3 kind=$4 provider=${5:-} value default= source= shown hint=
  if [[ "$SET_NAMES" == *" $key "* ]]; then
    echo "$key: already set on the Worker"
    hint="Enter keeps it"
  else
    echo "$key: not set on the Worker yet"
    default=$(state_get "$key")
    source=$STATE
    if [[ -z "$default" && -n "$provider" ]]; then
      CF_DEFAULT=
      "$provider"
      default=$CF_DEFAULT source="cf"
    fi
    if [[ -n "$default" ]]; then
      shown=$default
      [[ "$kind" == *secret ]] && shown=$(mask "$default")
      hint="Enter uses $shown from $source"
    fi
  fi
  [[ -z "${hint:-}" ]] || echo "  $hint"
  if [[ "$kind" == *secret ]]; then
    read -rsp "$prompt: " value || true
    echo >&2
  else
    read -rp "$prompt: " value || true
  fi
  if [[ -z "$value" ]]; then
    if [[ -n "$default" ]]; then
      value=$default
    elif [[ "$SET_NAMES" == *" $key "* || "$kind" == optional_secret ]]; then
      printf -v "$var" '%s' ''
      return 0
    else
      echo "$key is required" >&2
      exit 1
    fi
  elif [[ "$value" != "$(state_get "$key")" ]]; then
    TYPED_KEYS+=("$key")
    TYPED_VARS+=("$var")
  fi
  printf -v "$var" '%s' "$value"
}

# put_unless_kept NAME VAR: put VAR's value as secret NAME, unless the Worker's own was kept.
put_unless_kept() {
  if [[ -n "${!2}" ]]; then put_secret "$1" "${!2}"; else echo "$1: kept as set"; fi
}

# offer_save: once, after everything was asked, offer to keep what was typed in .env.hosted.
offer_save() {
  ((${#TYPED_KEYS[@]})) || return 0
  local answer i
  echo "Typed this time: ${TYPED_KEYS[*]}"
  read -rp "Save ${#TYPED_KEYS[@]} value(s) to $STATE, mode 600, for next time? [y/N] " answer || answer=
  [[ "$answer" == y || "$answer" == yes ]] || return 0
  for i in "${!TYPED_KEYS[@]}"; do
    set_state "${TYPED_KEYS[$i]}" "${!TYPED_VARS[$i]}"
  done
  echo "saved to $STATE"
}

ask_access() {
  need_operator_host
  # A token already in the environment, as `aac run` puts it there, is used without asking, so
  # one approval covers every call; these are the names `cyris --tenant` reads too.
  if [[ -n "${CYRIS_ACCESS_CLIENT_ID:-}" && -n "${CYRIS_ACCESS_CLIENT_SECRET:-}" ]]; then
    ACCESS_ID=$CYRIS_ACCESS_CLIENT_ID ACCESS_SECRET=$CYRIS_ACCESS_CLIENT_SECRET
    return
  fi
  # Then the pair .env.hosted holds, both or neither, so one call never signs in as a mix.
  if [[ -n "$STATE_CYRIS_ACCESS_CLIENT_ID" && -n "$STATE_CYRIS_ACCESS_CLIENT_SECRET" ]]; then
    ACCESS_ID=$STATE_CYRIS_ACCESS_CLIENT_ID ACCESS_SECRET=$STATE_CYRIS_ACCESS_CLIENT_SECRET
    return
  fi
  ask ACCESS_ID "CF-Access-Client-Id of a service token the cyris-hosted Access application allows"
  ask ACCESS_SECRET "CF-Access-Client-Secret of that service token" secret
}

# call TENANT METHOD PATH OUTFILE [BODY]: one operator route on the operator host, signed in with
# the service token.
# The headers, and BODY when given (JSON), go in as curl config on stdin; printf is a builtin, so
# the secret is in no process's argv, and an address in a body is in no URL. Never ends the
# script: a route that answered neither 200 nor 202 (a run the registry queued), or never
# answered (HTTP 000, no file written), is reported for TENANT and returns non-zero, so the caller
# goes on to the next.
call() {
  local tenant=$1 method=$2 path=$3 out=$4 body=${5:-} status
  status=$(
    {
      printf 'header = "CF-Access-Client-Id: %s"\nheader = "CF-Access-Client-Secret: %s"\n' \
        "$ACCESS_ID" "$ACCESS_SECRET"
      if [[ -n "$body" ]]; then
        # Quoted as curl's config takes a value: a backslash and a double quote are escaped.
        body=${body//\\/\\\\}
        printf 'header = "Content-Type: application/json"\ndata = "%s"\n' "${body//\"/\\\"}"
      fi
    } | curl -sS --config - --max-time 300 -X "$method" -o "$out" -w '%{http_code}' "$OPERATOR_URL$path"
  ) || status=000
  echo "$method $path -> HTTP $status" >&2
  if [[ -s "$out" ]]; then
    python3 -m json.tool "$out" 2>/dev/null || cat "$out"
    echo
  fi
  if [[ "$status" != 200 && "$status" != 202 ]]; then
    echo "FAILED $tenant: $method $path answered HTTP $status" >&2
    return 1
  fi
}

# fetch_page TENANT OUTFILE: the tenant's latest page, the one / serves its readers, read through
# the operator's GET /hosted/tenants/TENANT/page and signed in as call() is: the reader site takes
# a tenant session, which the operator never holds (ADR-0033). The page is kept for hosted_check.py
# only when it answered 200; it is not printed. Returns 0 when it answered 200, 2 when it answered
# 404 ("no issue yet": hosted_check.py judges that against the report), and 1 for anything else,
# never ending the script.
fetch_page() {
  local tenant=$1 out=$2 status
  status=$(
    printf 'header = "CF-Access-Client-Id: %s"\nheader = "CF-Access-Client-Secret: %s"\n' \
      "$ACCESS_ID" "$ACCESS_SECRET" |
      curl -sS --config - --max-time 60 -o "$out" -w '%{http_code}' "$OPERATOR_URL/hosted/tenants/$tenant/page"
  ) || status=000
  echo "GET /hosted/tenants/$tenant/page -> HTTP $status" >&2
  if [[ "$status" != 200 ]]; then
    rm -f "$out"
    [[ "$status" == 404 ]] && return 2
    echo "FAILED $tenant: its latest page answered HTTP $status" >&2
    return 1
  fi
}

# make_out NAME: sets `out` to a fresh private directory for the operator routes' answers, and has
# the script delete it however it ends. An answer names readers' addresses (invite, members,
# waitlist) or a tenant's content, so none stays on this machine once the script is done.
make_out() {
  out=$(mktemp -d "${TMPDIR:-/tmp}/cyris-hosted-$1.XXXXXX")
  trap 'rm -rf "$out"' EXIT
}

# email_body EMAIL: the JSON body the invite and revoke routes take.
email_body() {
  python3 -c 'import json, sys; print(json.dumps({"email": sys.argv[1]}))' "$1"
}

# finish FAILED_TENANT...: say which tenants failed, if any, and exit 1 when one did.
finish() {
  if (($#)); then
    echo "failed for: $*" >&2
    exit 1
  fi
}

# require_clean_tree: exits 1, naming up to 10 paths, unless nothing in the current checkout
# differs from HEAD, and nothing is untracked that the repo's own .gitignore files do not cover.
# wrangler builds the container image from the checkout as it is. .git/info/exclude and a global
# core.excludesFile are left out on purpose: they hide a file from git, not from the image, so
# --exclude-standard would let such a file in. --others lists each file, where status names only
# an untracked directory.
require_clean_tree() {
  local tracked untracked dirty count
  tracked=$(git status --porcelain --untracked-files=no) || {
    echo "refusing to deploy: git status failed" >&2
    exit 1
  }
  untracked=$(git ls-files --others --exclude-per-directory=.gitignore) || {
    echo "refusing to deploy: git ls-files failed" >&2
    exit 1
  }
  dirty=$tracked
  if [[ -n "$untracked" ]]; then
    dirty=${dirty:+$dirty$'\n'}$(printf '%s\n' "$untracked" | sed 's/^/?? /')
  fi
  if [[ -n "$dirty" ]]; then
    count=$(printf '%s\n' "$dirty" | wc -l | tr -d ' ')
    echo "refusing to deploy: the working tree is not clean after scripts/check.sh ($count path(s)):" >&2
    printf '%s\n' "$dirty" | sed -n '1,10p' | sed 's/^/  /' >&2
    [[ "$count" -le 10 ]] || echo "  ... and $((count - 10)) more" >&2
    echo "commit the change, or a .gitignore rule for it, to main, then deploy again" >&2
    exit 1
  fi
}

# remove_build_tree: the deploy's checkout goes, and git forgets it. Run on exit, so it never
# fails: under set -e a failing command here would turn a deploy that succeeded into exit 1. It
# leaves the checkout first: git started in a directory it has just deleted cannot run.
remove_build_tree() {
  cd "$checkout" || return 0
  git worktree remove --force "$build_tree" || rm -rf "$build_tree"
  git worktree prune || true
}

case "${1:-}" in
  deploy)
    need_deploy_values
    ask_account
    confirm_account deploy
    git fetch origin main || { echo "refusing to deploy: git fetch origin main failed" >&2; exit 1; }
    # FETCH_HEAD, not origin/main: it is what this fetch brought, whatever refspec the remote has.
    sha=$(git rev-parse FETCH_HEAD)
    # wrangler builds the container image from the checkout it runs in, so it runs in one of that
    # commit alone, made in a temp directory and removed however the script ends. Nothing of this
    # checkout, its branch, edits and untracked or ignored files, reaches the image. The account
    # was read above from this checkout's .env; nothing is copied there.
    checkout=$PWD
    build_tree=$(mktemp -d "${TMPDIR:-/tmp}/cyris-hosted-deploy.XXXXXX")
    trap remove_build_tree EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    git worktree add --detach "$build_tree" "$sha" || {
      echo "refusing to deploy: git worktree add of $sha failed" >&2
      exit 1
    }
    cd "$build_tree"
    scripts/check.sh || { echo "refusing to deploy: scripts/check.sh failed" >&2; exit 1; }
    # check.sh installs dependencies and may rewrite files, such as a stale uv.lock. What wrangler
    # builds from is what it leaves.
    require_clean_tree
    if [[ "$(git rev-parse HEAD)" != "$sha" ]]; then
      echo "refusing to deploy: HEAD moved from $sha during scripts/check.sh" >&2
      exit 1
    fi
    # The commit's own render script fills the commit's template; the file it writes is gitignored.
    CYRIS_STORE_HOSTED_OPERATOR_HOST=$OPERATOR_HOST \
      CYRIS_HOSTED_BACKUP_BUCKET=$(state_get CYRIS_HOSTED_BACKUP_BUCKET) \
      CYRIS_HOSTED_READING_BUCKET=$(state_get CYRIS_HOSTED_READING_BUCKET) \
      CYRIS_HOSTED_FLAGSHIP_APP_ID=$(state_get CYRIS_HOSTED_FLAGSHIP_APP_ID) \
      scripts/render-hosted-config.sh >/dev/null
    vars=(--var "CYRIS_STORE_HOSTED_OPERATOR_HOST:$OPERATOR_HOST")
    pilot=$(state_get CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT)
    [[ -z "$pilot" ]] || vars+=(--var "CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT:$pilot")
    # --message and --tag are wrangler's own: the message is what `wrangler deployments list` shows
    # under the deployment, the tag under its version. Both carry the commit that was deployed.
    "${WRANGLER[@]}" deploy --tag "${sha:0:12}" --message "cyris-hosted $sha" "${vars[@]}" \
      --config wrangler.hosted.deploy.toml "${NO_DOTENV[@]}"
    ;;
  secrets)
    # The Access application looked up below is the one covering the operator host.
    need_operator_host
    ask_account
    confirm_account "set the secrets of"
    list_set_secrets
    CF_DIR=$(mktemp -d "${TMPDIR:-/tmp}/cyris-hosted-cf.XXXXXX")
    trap 'rm -rf "$CF_DIR"' EXIT
    TYPED_KEYS=() TYPED_VARS=()
    secret_step TEAM_DOMAIN CYRIS_ACCESS_TEAM_DOMAIN "CYRIS_ACCESS_TEAM_DOMAIN, the Access team domain without a scheme (yourteam.cloudflareaccess.com)" plain default_team_domain
    secret_step AUD CYRIS_ACCESS_AUD "CYRIS_ACCESS_AUD, the Application Audience (AUD) tag of the cyris-hosted Access application" plain default_aud
    # Who the operator routes admit, of whoever Access signs in (ADR-0037): the service token's
    # Client ID, which Access signs in as its common_name, and an operator's Access email if one
    # signs in with a browser. Not a secret; set as one so wrangler.hosted.toml names no one.
    secret_step OPERATORS CYRIS_HOSTED_OPERATORS "CYRIS_HOSTED_OPERATORS, comma separated: the service token's Client ID (xxxx.access), and your Access email if you sign in with a browser" plain default_operators
    # Only a Worker that names no AI Gateway sends it (ADR-0078), so it may be skipped; the check
    # after the gateway's token refuses a Worker left with neither.
    secret_step ANTHROPIC ANTHROPIC_API_KEY "ANTHROPIC_API_KEY for the tenants' runs (Enter skips it if you use an AI Gateway)" optional_secret
    # The tenants' vote similarity embeds on this account's Workers AI, metered as each tenant's
    # embedding spend (ADR-0049). The run reads it with the account id, which is ACCOUNT_ID.
    secret_step EMBEDDING CLOUDFLARE_EMBEDDING_API_TOKEN "CLOUDFLARE_EMBEDDING_API_TOKEN for the tenants' vote similarity, a token of this account with Workers AI Read" secret
    # Where every tenant's failed run is reported, with its tenant id (ADR-0035). Its URL is its
    # credential, so it is read as a secret, and only the Worker's alert gateway holds it.
    secret_step OPERATOR_WEBHOOK CYRIS_HOSTED_OPERATOR_WEBHOOK "CYRIS_HOSTED_OPERATOR_WEBHOOK, the operator's Discord webhook URL" secret
    [[ -z "$OPERATOR_WEBHOOK" || "$OPERATOR_WEBHOOK" == https://* ]] || { echo "CYRIS_HOSTED_OPERATOR_WEBHOOK must be an https:// URL" >&2; exit 1; }
    secret_step MAIL_FROM CYRIS_HOSTED_MAIL_FROM "CYRIS_HOSTED_MAIL_FROM, the sign-in mail's sender, on a domain onboarded to Email Sending (cyris@yourdomain.com)" plain
    # Only a Worker that names an AI Gateway sends it (ADR-0078), so it may be skipped.
    secret_step AIG CLOUDFLARE_AIG_TOKEN "CLOUDFLARE_AIG_TOKEN, an AI Gateway Run token of this account (Enter skips it if you use no gateway)" optional_secret
    # Every Messages call is sent with one of the two, so a Worker with neither would refuse every run.
    if [[ -z "$ANTHROPIC$AIG" && "$SET_NAMES" != *" ANTHROPIC_API_KEY "* && "$SET_NAMES" != *" CLOUDFLARE_AIG_TOKEN "* ]]; then
      echo "ANTHROPIC_API_KEY is required unless the Worker has CLOUDFLARE_AIG_TOKEN for an AI Gateway" >&2
      exit 1
    fi
    # Only the operator dashboard's traffic panel reads it (ADR-0082), so it may be skipped.
    secret_step ANALYTICS CLOUDFLARE_ANALYTICS_TOKEN "CLOUDFLARE_ANALYTICS_TOKEN, an Account Analytics Read token of this account (Enter skips it if you want no traffic panel)" optional_secret
    # Only a reader's Continue with Google reads them (ADR-0103), and only with both set, so either
    # may be skipped; docs/hosted-tenants.md has the Google Cloud client they come from.
    secret_step GOOGLE_ID CYRIS_HOSTED_GOOGLE_CLIENT_ID "CYRIS_HOSTED_GOOGLE_CLIENT_ID, the Google OAuth client's ID (Enter skips it if readers sign in by mail alone)" optional_secret
    secret_step GOOGLE_SECRET CYRIS_HOSTED_GOOGLE_CLIENT_SECRET "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET, the same client's secret (Enter skips it if readers sign in by mail alone)" optional_secret
    # Only a reader's Continue with Claude reads them (ADR-0105), and only with both set, so either
    # may be skipped; docs/hosted-tenants.md has the Claude Console OAuth app they come from. The
    # app's client authenticates with a client secret, which the Console shows once.
    secret_step CLAUDE_ID CYRIS_HOSTED_CLAUDE_CLIENT_ID "CYRIS_HOSTED_CLAUDE_CLIENT_ID, the Claude OAuth app's client ID (Enter skips it if readers sign in without Claude)" optional_secret
    secret_step CLAUDE_SECRET CYRIS_HOSTED_CLAUDE_CLIENT_SECRET "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET, the same app's client secret (Enter skips it if readers sign in without Claude)" optional_secret
    # Only the email sign-in form's bot check reads them, and only with both set, so either may be
    # skipped; docs/hosted-tenants.md has the Turnstile widget they come from. The site key is public
    # and the secret is the widget's, which the Worker sends to Siteverify.
    secret_step LOGIN_SITEKEY CYRIS_LOGIN_TURNSTILE_SITEKEY "CYRIS_LOGIN_TURNSTILE_SITEKEY, the sign-in Turnstile widget's site key (Enter skips it if the sign-in form needs no bot check)" optional_secret
    secret_step LOGIN_TURNSTILE_SECRET CYRIS_LOGIN_TURNSTILE_SECRET "CYRIS_LOGIN_TURNSTILE_SECRET, the same widget's secret (Enter skips it if the sign-in form needs no bot check)" optional_secret
    offer_save
    put_unless_kept CYRIS_ACCESS_TEAM_DOMAIN TEAM_DOMAIN
    put_unless_kept CYRIS_ACCESS_AUD AUD
    put_unless_kept CYRIS_HOSTED_OPERATORS OPERATORS
    if [[ -n "$ANTHROPIC" ]]; then
      put_secret ANTHROPIC_API_KEY "$ANTHROPIC"
    fi
    put_unless_kept CLOUDFLARE_EMBEDDING_API_TOKEN EMBEDDING
    # Not a secret; the account the embedding token runs on, the one confirmed above.
    put_secret CLOUDFLARE_ACCOUNT_ID "$ACCOUNT_ID"
    put_unless_kept CYRIS_HOSTED_OPERATOR_WEBHOOK OPERATOR_WEBHOOK
    # Not a secret either; set the same way, so wrangler.hosted.toml names no one's address.
    put_unless_kept CYRIS_HOSTED_MAIL_FROM MAIL_FROM
    if [[ -n "$AIG" ]]; then
      put_secret CLOUDFLARE_AIG_TOKEN "$AIG"
    fi
    if [[ -n "$ANALYTICS" ]]; then
      put_secret CLOUDFLARE_ANALYTICS_TOKEN "$ANALYTICS"
    fi
    if [[ -n "$GOOGLE_ID" ]]; then
      put_secret CYRIS_HOSTED_GOOGLE_CLIENT_ID "$GOOGLE_ID"
    fi
    if [[ -n "$GOOGLE_SECRET" ]]; then
      put_secret CYRIS_HOSTED_GOOGLE_CLIENT_SECRET "$GOOGLE_SECRET"
    fi
    if [[ -n "$CLAUDE_ID" ]]; then
      put_secret CYRIS_HOSTED_CLAUDE_CLIENT_ID "$CLAUDE_ID"
    fi
    if [[ -n "$CLAUDE_SECRET" ]]; then
      put_secret CYRIS_HOSTED_CLAUDE_CLIENT_SECRET "$CLAUDE_SECRET"
    fi
    if [[ -n "$LOGIN_SITEKEY" ]]; then
      put_secret CYRIS_LOGIN_TURNSTILE_SITEKEY "$LOGIN_SITEKEY"
    fi
    if [[ -n "$LOGIN_TURNSTILE_SECRET" ]]; then
      put_secret CYRIS_LOGIN_TURNSTILE_SECRET "$LOGIN_TURNSTILE_SECRET"
    fi
    # The reader and operator hosts are no secret: wrangler.hosted.toml's vars and the deploy's --var
    # set them, beside the routes that attach them (ADR-0033, ADR-0087).
    ;;
  waitlist-secrets)
    ask_account
    confirm_account "set the waitlist secrets of"
    ask TURNSTILE_SECRET "CYRIS_WAITLIST_TURNSTILE_SECRET, the Turnstile widget secret for the waitlist form" secret
    ask WAITLIST_ORIGINS "CYRIS_WAITLIST_ORIGINS, comma-separated allowed origins (e.g. https://readcyris.com)"
    put_secret CYRIS_WAITLIST_TURNSTILE_SECRET "$TURNSTILE_SECRET"
    put_secret CYRIS_WAITLIST_ORIGINS "$WAITLIST_ORIGINS"
    ;;
  waitlist)
    # waitlist: list every address on the hosted waitlist in signup order.
    # waitlist remove EMAIL: take EMAIL off the hosted waitlist (e.g. on invite or deletion request).
    sub=${2:-list}
    if [[ "$sub" == list ]]; then
      ask_access
      make_out waitlist
      call waitlist GET /hosted/waitlist "$out/waitlist.json" || finish waitlist
    elif [[ "$sub" == remove ]]; then
      email=${3:-}
      [[ -n "$email" ]] || { echo "usage: $0 waitlist remove EMAIL" >&2; exit 2; }
      ask_access
      make_out waitlist
      call waitlist POST /hosted/waitlist/remove "$out/remove.json" "$(email_body "$email")" || finish waitlist
    else
      echo "usage: $0 waitlist [remove EMAIL]" >&2
      exit 2
    fi
    ;;
  containers)
    ask_account
    run_wrangler containers list
    ;;
  register)
    # register [TENANT [STATUS]]: the seed's tenants, or only TENANT, with STATUS when named
    # (a restored tenant registered paused is read and checked, and neither polled nor run).
    one=${2:-} status=${3:-}
    if [[ -n "$one" && ! "$one" =~ ^[a-z0-9-]{1,40}$ ]] || [[ -n "$status" && "$status" != active && "$status" != paused ]]; then
      echo "usage: $0 register [TENANT [active|paused]]" >&2
      exit 2
    fi
    ask_access
    make_out register
    failed=()
    for tenant in ${one:-$TENANTS}; do
      call "$tenant" POST "/hosted/tenants/$tenant/register${status:+?status=$status}" "$out/$tenant.json" || failed+=("$tenant")
    done
    finish ${failed[@]+"${failed[@]}"}
    ;;
  schedule)
    # schedule TENANT TIMES TIMEZONE [DAILY_RUN_CAP [MAX_DIGEST_TIMES]]: the registry's schedule
    # for one tenant, which is what the hourly tick wakes it by (ADR-0032), e.g. alpha 07:00
    # Asia/Taipei. One time a day unless the tenant may have two (ADR-0042): then name both
    # times, a cap and the maximum, e.g. alpha 07:00,19:00 Asia/Taipei 6 2.
    tenant=${2:-} times=${3:-} zone=${4:-} cap=${5:-} most=${6:-}
    [[ -n "$tenant" && -n "$times" && -n "$zone" ]] || {
      echo "usage: $0 schedule TENANT HH:00[,HH:00] TIMEZONE [DAILY_RUN_CAP [MAX_DIGEST_TIMES]]" >&2
      exit 2
    }
    # Encoded, so a zone such as Etc/GMT+8 keeps its "+".
    query=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlencode([tuple(a.split("=", 1)) for a in sys.argv[1:] if not a.endswith("=")]))' \
      "times=$times" "timezone=$zone" "daily_run_cap=$cap" "max_digest_times=$most")
    ask_access
    make_out schedule
    call "$tenant" POST "/hosted/tenants/$tenant/schedule?$query" "$out/$tenant.json" || finish "$tenant"
    ;;
  seed)
    ask_access
    make_out seed
    failed=()
    for tenant in $TENANTS; do
      call "$tenant" POST "/hosted/tenants/$tenant/seed" "$out/$tenant.json" || failed+=("$tenant")
    done
    finish ${failed[@]+"${failed[@]}"}
    ;;
  run)
    period=${2:-morning}
    [[ "$period" == morning || "$period" == evening ]] || { echo "period is morning or evening" >&2; exit 2; }
    ask_access
    make_out run
    failed=()
    for tenant in $TENANTS; do
      call "$tenant" POST "/hosted/tenants/$tenant/run?period=$period" "$out/$tenant.json" || failed+=("$tenant")
    done
    finish ${failed[@]+"${failed[@]}"}
    ;;
  poll)
    # The hourly tick's RSS poll of each tenant, now: what it fetched and wrote into the
    # tenant's own buffer, which the tick's "hosted tick" log line sums.
    ask_access
    make_out poll
    failed=()
    for tenant in $TENANTS; do
      call "$tenant" POST "/hosted/tenants/$tenant/poll" "$out/$tenant.json" || failed+=("$tenant")
    done
    finish ${failed[@]+"${failed[@]}"}
    ;;
  address)
    # Each tenant's newsletter address (ADR-0034): a tenant is given one when the registry creates
    # it (ADR-0101), so this reads it, or rotates it for a leak (a new address, every old one
    # revoked at once), or revokes it. The answers name the addresses, so their files
    # are deleted once printed.
    case "${2:-show}" in
      show) method=GET route=address ;;
      rotate) method=POST route=rotate-address ;;
      revoke) method=POST route=revoke-address ;;
      *) echo "address takes show, rotate or revoke" >&2; exit 2 ;;
    esac
    ask_access
    make_out address
    failed=()
    for tenant in $TENANTS; do
      call "$tenant" "$method" "/hosted/tenants/$tenant/$route" "$out/$tenant.json" || failed+=("$tenant")
    done
    rm -rf "$out"
    finish ${failed[@]+"${failed[@]}"}
    ;;
  newsletter-source)
    # A newsletter source for one tenant, so its runs ingest the issues its address receives from
    # that sender; a run takes an issue only for a source whose email_match names its sender.
    tenant=${2:-} name=${3:-} from=${4:-} homepage=${5:-}
    if [[ -z "$tenant" || -z "$name" || -z "$from" ]]; then
      echo "newsletter-source takes TENANT NAME FROM [HOMEPAGE]" >&2
      exit 2
    fi
    query=$(python3 -c 'import sys, urllib.parse; n, f, h = sys.argv[1:]; print(urllib.parse.urlencode({"name": n, "from": f, **({"homepage": h} if h else {})}))' "$name" "$from" "$homepage")
    ask_access
    make_out source
    failed=()
    call "$tenant" POST "/hosted/tenants/$tenant/newsletter-source?$query" "$out/$tenant.json" || failed+=("$tenant")
    finish ${failed[@]+"${failed[@]}"}
    ;;
  check)
    # check: every registered tenant, as GET /hosted/spend lists them (ADR-0038), not the seed's.
    # Only an active tenant is judged; any other status is listed as SKIP, such as a restore
    # drill's paused copy, which holds the same rows as its source.
    ask_access
    make_out report
    call spend GET /hosted/spend "$out/spend.json" || finish spend
    listing=$(python3 -c '
import json, sys
for row in json.load(open(sys.argv[1]))["tenants"]:
    print(row["tenant"], row["status"])
' "$out/spend.json") || { echo "FAILED spend: its answer is not a list of tenants" >&2; exit 1; }
    # A registry with no tenant at all is a wiped one, or the wrong host: not a pass.
    [[ -n "$listing" ]] || { echo "FAILED spend: the registry lists no tenant" >&2; exit 1; }
    # The reports and pages are tenants' content, so none is left on this machine: the directory
    # goes when the script ends, however it ends (make_out). Each page's SHA-256 is what is kept, printed.
    files=()
    failed=()
    active=0
    while read -r tenant status; do
      # An empty registry leaves the listing empty, which the here-string still reads as one line.
      [[ -n "$tenant" ]] || continue
      if [[ ! "$tenant" =~ ^[a-z0-9-]{1,40}$ ]]; then
        echo "FAILED $tenant: not a tenant id" >&2
        failed+=("$tenant")
      elif [[ "$status" != active ]]; then
        echo "SKIP $tenant: $status"
      else
        active=$((active + 1))
        if call "$tenant" GET "/hosted/tenants/$tenant/report" "$out/$tenant.json"; then
          files+=("$out/$tenant.json")
          # Beside its report, where hosted_check.py looks for it. A page that is not there is
          # judged against the report; any answer but 200 and 404 fails the tenant here.
          fetch_page "$tenant" "$out/$tenant.html" || (($? == 2)) || failed+=("$tenant")
        else
          failed+=("$tenant")
        fi
      fi
    done <<<"$listing"
    # The reports that came back are still judged; a tenant without one fails the check.
    verdict=0
    if ((${#files[@]})); then
      python3 scripts/hosted_check.py "${files[@]}" || verdict=$?
    elif ((active == 0)); then
      # Only when the registry lists tenants and none is active: a tenant whose report failed to
      # come is in `failed`, and a registry with no tenant at all has failed above.
      echo "no active tenant to check"
    fi
    for page in "$out"/*.html; do
      [[ -e "$page" ]] || continue
      python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest(), sys.argv[2])' \
        "$page" "$(basename "$page" .html)"
    done
    echo "reports and pages deleted; each page's SHA-256 is above" >&2
    finish ${failed[@]+"${failed[@]}"}
    exit "$verdict"
    ;;
  invite | revoke)
    # invite EMAIL: invite a new reader by address alone and mail them their first sign-in link;
    # their first sign-in makes their tenant, of a random id (ADR-0064).
    # invite TENANT EMAIL: put EMAIL on TENANT's invite list and mail it its first sign-in link.
    # revoke TENANT EMAIL: take EMAIL off the list, which ends its sessions at once (ADR-0033).
    action=$1
    if [[ "$action" == invite && $# -eq 2 && "$2" == *@* ]]; then
      email=$2
      ask_access
      make_out invite
      call invite POST /hosted/invite "$out/invite.json" "$(email_body "$email")" || finish invite
    else
      tenant=${2:-} email=${3:-}
      usage="$action TENANT EMAIL"
      [[ "$action" == invite ]] && usage="invite EMAIL, or invite TENANT EMAIL"
      [[ -n "$tenant" && -n "$email" ]] || { echo "usage: $0 $usage" >&2; exit 2; }
      ask_access
      make_out "$action"
      call "$tenant" POST "/hosted/tenants/$tenant/$action" "$out/$tenant.json" "$(email_body "$email")" ||
        finish "$tenant"
    fi
    ;;
  invites)
    # invites: the addresses invited by address alone that have not signed in yet.
    ask_access
    make_out invites
    call invites GET /hosted/invites "$out/invites.json" || finish invites
    ;;
  inactive)
    # inactive: the addresses whose last sign-in is more than inactive_months ago, and those within
    # inactive_reminder_days of it (hosted_legal.json), each with its tenant and date. It only
    # lists: the reminder mail and the deletion stay the operator's by hand.
    ask_access
    make_out inactive
    call inactive GET /hosted/inactive "$out/inactive.json" || finish inactive
    ;;
  revoke-invite)
    # revoke-invite EMAIL: take an address invited by address alone off the list before it signs
    # in, with every link mailed to it. Once it has signed in, revoke it from its tenant instead.
    email=${2:-}
    [[ -n "$email" ]] || { echo "usage: $0 revoke-invite EMAIL" >&2; exit 2; }
    ask_access
    make_out revoke-invite
    call revoke-invite POST /hosted/invite/revoke "$out/revoke-invite.json" "$(email_body "$email")" ||
      finish revoke-invite
    ;;
  sign-up)
    # sign-up [CAP]: the sign-up cap, how many tenants count against it, and whether sign-up is open
    # and full; with CAP, sets it first. Below the cap, an address on no list that asks at /login is
    # mailed a link whose first sign-in makes its tenant; 0 closes sign-up, and only an invited
    # address signs in. Every tenant not deleted counts, however it was made (ADR-0111).
    cap=${2:-}
    [[ -z "$cap" || "$cap" =~ ^[0-9]{1,9}$ ]] || { echo "usage: $0 sign-up [CAP]" >&2; exit 2; }
    ask_access
    make_out sign-up
    if [[ -n "$cap" ]]; then
      call sign-up POST "/hosted/sign-up?cap=$cap" "$out/sign-up.json" || finish sign-up
    else
      call sign-up GET /hosted/sign-up "$out/sign-up.json" || finish sign-up
    fi
    ;;
  sign-up-denied)
    # sign-up-denied: the addresses revoke and revoke-invite took off, which may not sign themselves
    # up while sign-up is open (ADR-0111). Inviting one again lifts its denial.
    # sign-up-denied remove EMAIL: take EMAIL off that list without inviting it.
    sub=${2:-list}
    if [[ "$sub" == list ]]; then
      ask_access
      make_out sign-up-denied
      call sign-up-denied GET /hosted/sign-up/denied "$out/denied.json" || finish sign-up-denied
    elif [[ "$sub" == remove && -n "${3:-}" ]]; then
      ask_access
      make_out sign-up-denied
      call sign-up-denied POST /hosted/sign-up/denied/remove "$out/remove.json" "$(email_body "$3")" ||
        finish sign-up-denied
    else
      echo "usage: $0 sign-up-denied [remove EMAIL]" >&2
      exit 2
    fi
    ;;
  members)
    tenant=${2:-}
    [[ -n "$tenant" ]] || { echo "usage: $0 members TENANT" >&2; exit 2; }
    ask_access
    make_out members
    call "$tenant" GET "/hosted/tenants/$tenant/members" "$out/$tenant.json" || finish "$tenant"
    ;;
  mcp-token | mcp-revoke)
    # mcp-token TENANT: a new MCP token for TENANT, which its reader's own AI tool reads the digest
    # with at the reader host's /mcp (ADR-0067), and manages its sources (ADR-0076). The Worker keeps only its hash, so this answer is
    # the one place the token is ever shown: hand it to the reader, and keep no copy. A tenant has
    # one token; a new one stops the old at once. The answer's file is deleted as the script ends.
    # mcp-revoke TENANT: TENANT's token revoked; it opens nothing from its next request.
    action=$1 tenant=${2:-}
    [[ "$tenant" =~ ^[a-z0-9-]{1,40}$ ]] || { echo "usage: $0 $action TENANT" >&2; exit 2; }
    ask_access
    make_out "$action"
    call "$tenant" POST "/hosted/tenants/$tenant/$action" "$out/$tenant.json" || finish "$tenant"
    if [[ "$action" == mcp-token ]]; then
      python3 -c '
import json, sys
issued = json.load(open(sys.argv[1]))
print("The reader connects Claude Code with:")
print("  claude mcp add --transport http cyris %s --header \"Authorization: Bearer %s\"" % (issued["endpoint"], issued["token"]))
' "$out/$tenant.json"
    fi
    ;;
  audit)
    # audit TENANT: the audit log's records for TENANT, oldest first, and those of the routes that
    # reach every tenant (ADR-0056). Read-only; this read is recorded too.
    tenant=${2:-}
    [[ "$tenant" =~ ^[a-z0-9-]{1,40}$ ]] || { echo "usage: $0 audit TENANT" >&2; exit 2; }
    ask_access
    make_out audit
    call "$tenant" GET "/hosted/tenants/$tenant/audit" "$out/$tenant.json" || finish "$tenant"
    ;;
  spend)
    # spend [YYYY-MM]: every tenant's AI spend in a UTC month against its allowance, this
    # month unless one is named (ADR-0038).
    month=${2:-}
    [[ -z "$month" || "$month" =~ ^[0-9]{4}-(0[1-9]|1[0-2])$ ]] || { echo "usage: $0 spend [YYYY-MM]" >&2; exit 2; }
    ask_access
    make_out spend
    call spend GET "/hosted/spend${month:+?month=$month}" "$out/spend.json" || finish spend
    ;;
  budget)
    # budget TENANT USD: the tenant's monthly AI allowance, from its next run on (ADR-0038).
    tenant=${2:-} usd=${3:-}
    [[ -n "$tenant" && "$usd" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "usage: $0 budget TENANT USD" >&2; exit 2; }
    ask_access
    make_out budget
    call "$tenant" POST "/hosted/tenants/$tenant/budget?usd=$usd" "$out/$tenant.json" || finish "$tenant"
    ;;
  backup)
    # Today's daily backup now, as the tick runs it at its hour (ADR-0041): what it exported and
    # which copies failed, each of which the operator's webhook was also told.
    ask_access
    make_out backup
    call backup POST /hosted/backup "$out/backup.json" || finish backup
    ;;
  restore)
    # restore DATE TENANT NEW_TENANT: TENANT's export of the UTC day DATE, from the backup's R2
    # bucket, into NEW_TENANT, an id the registry does not hold and whose database holds no table
    # (ADR-0041). Register NEW_TENANT afterwards to read or run it: register NEW_TENANT paused.
    date=${2:-} tenant=${3:-} new=${4:-}
    if [[ ! "$date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ || ! "$tenant" =~ ^[a-z0-9-]{1,40}$ || ! "$new" =~ ^[a-z0-9-]{1,40}$ ]]; then
      echo "usage: $0 restore DATE TENANT NEW_TENANT (DATE is YYYY-MM-DD, UTC)" >&2
      exit 2
    fi
    ask_access
    make_out restore
    call "$new" POST "/hosted/tenants/$new/restore?date=$date&from=$tenant" "$out/$new.json" || finish "$new"
    ;;
  delete-tenant)
    # delete-tenant TENANT: delete one tenant's data for good (ADR-0059); `delete` is the whole
    # Worker's. It prints what will go, the registry's rows of TENANT and its database's tables, and
    # deletes only once TENANT is typed again. TENANT stays registered as deleted, and its id is
    # never taken again; its runs, spend and audit records stay. R2 is not touched: its exports
    # expire by the bucket's lifecycle, and the date its last one expires is printed, with the day
    # R2 has removed it by, `backup_removal_hours` (hosted_legal.json) later.
    tenant=${2:-}
    [[ "$tenant" =~ ^[a-z0-9-]{1,40}$ ]] || { echo "usage: $0 delete-tenant TENANT" >&2; exit 2; }
    ask_access
    make_out delete-tenant
    call "$tenant" GET "/hosted/tenants/$tenant/deletion" "$out/deletion.json" || finish "$tenant"
    python3 -c '
import json, sys
shown = json.load(open(sys.argv[1]))
tables = shown["tables"]
print("Deleting %s (now %s) deletes:" % (shown["tenant"]["id"], shown["tenant"]["status"]))
print("  in the registry: " + ", ".join("%s %d" % row for row in shown["rows"].items()))
print("  in its database: %d table(s), %d row(s)" % (len(tables), sum(tables.values())))
print("and keeps its registry row, as deleted, its runs, its spend and its audit records.")
' "$out/deletion.json"
    read -rp "Type $tenant again to delete its data: " answer || answer=
    [[ "$answer" == "$tenant" ]] || { echo "not confirmed; nothing was deleted" >&2; exit 1; }
    call "$tenant" POST "/hosted/tenants/$tenant/delete" "$out/delete.json" || finish "$tenant"
    python3 -c '
import json, math, sys
from datetime import date, timedelta
tenant, last = sys.argv[2], json.load(open(sys.argv[1])).get("last_export")
hours = json.load(open(sys.argv[3]))["backup_removal_hours"]
print("%s is deleted. R2 was not touched." % tenant)
if last is None:
    print("R2 holds no export of %s within its lifecycle." % tenant)
elif "unread" in last:
    print("Its last export could not be dated: %s" % last["unread"])
else:
    removed = date.fromisoformat(last["purge_by"]) + timedelta(days=math.ceil(hours / 24))
    print("Its last export, %s, expires by the bucket lifecycle on %s; R2 typically removes it within %d hours, by about %s."
          % (last["key"], last["purge_by"], hours, removed))
' "$out/delete.json" "$tenant" workers/app/src/hosted_legal.json
    ;;
  tail)
    ask_account
    run_wrangler tail
    ;;
  delete)
    ask_account
    confirm_account delete
    run_wrangler delete
    ;;
  *)
    echo "usage: $0 deploy|secrets|waitlist-secrets|waitlist [remove EMAIL]|containers|register [TENANT [STATUS]]|schedule TENANT TIMES TIMEZONE [CAP [MOST]]|seed|run [morning|evening]|poll|address [show|rotate|revoke]|newsletter-source TENANT NAME FROM [HOMEPAGE]|check|invite TENANT EMAIL|invite EMAIL|invites|inactive|revoke-invite EMAIL|sign-up [CAP]|sign-up-denied [remove EMAIL]|revoke TENANT EMAIL|members TENANT|audit TENANT|spend [YYYY-MM]|budget TENANT USD|backup|restore DATE TENANT NEW_TENANT|delete-tenant TENANT|mcp-token TENANT|mcp-revoke TENANT|tail|delete" >&2
    exit 2
    ;;
esac
