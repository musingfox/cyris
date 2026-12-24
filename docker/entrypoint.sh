#!/bin/sh
# One image, four roles. The Container runtime picks one with CYRIS_ROLE; a
# local docker compose install picks none and gets the default.
set -eu

CONF="--config /app/cyris.toml --sources /app/sources.yaml"

case "${CYRIS_ROLE:-cron}" in
  # Cloudflare Workers Cron fires the hourly tick, so the container's own job is
  # one pass and exit — the instance stops and stops billing.
  run)
    export CYRIS_STORE_BACKEND=${CYRIS_STORE_BACKEND:-d1}
    export CYRIS_HTML_OUTPUT_ENABLED=${CYRIS_HTML_OUTPUT_ENABLED:-true}
    export CYRIS_PROMOTE_PUBLISH_ENABLED=${CYRIS_PROMOTE_PUBLISH_ENABLED:-true}
    # This shell is PID 1, and the platform stops a container with one SIGTERM
    # to it. A shell runs a trap only after its foreground command returns, so
    # each step runs in the background and the shell waits on it, which a
    # trapped signal ends.
    # The signal goes on to the running step, and the pass ends when that step
    # does, so `cyris run` gets to finish its own shutdown instead of being
    # orphaned.
    child=
    on_term() {
      trap '' TERM
      # A TERM between `"$@" &` and `child=$!` finds `child` still empty;
      # `$!` is unset until the first step starts.
      child=${child:-${!:-}}
      if [ -n "$child" ]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" || true
      fi
      # A hosted tenant's lines share one Workers Logs stream, so this names its tenant as
      # every line of `cyris` does (src/cyris/adapters/hosted.py).
      echo "${CYRIS_STORE_TENANT_ID:+tenant=$CYRIS_STORE_TENANT_ID }entrypoint: SIGTERM, stopping" >&2
      # A run that already failed keeps its status; 143 would hide it.
      if [ "${status:-0}" -ne 0 ]; then
        exit "$status"
      fi
      exit 143
    }
    trap on_term TERM
    step() {
      "$@" &
      child=$!
      rc=0
      wait "$child" || rc=$?
      child=
      return "$rc"
    }
    # The probe stays in the foreground, so a SIGTERM during it ends the pass
    # when the probe returns, before `cyris run` starts.
    # LLM providers refuse by egress location, and placement can move between
    # runs, so each run logs where it left from. Never fatal. A hosted tenant's
    # line carries its tenant as a field, so the line stays JSON. A hosted run
    # the Worker started with no internet of its own sends none: its model calls
    # leave from the Worker, and it could reach no address (ADR-0118).
    if [ -z "${CYRIS_RUN_NO_INTERNET:-}" ]; then
      python - <<'PY' || true
import json
import os
from urllib.request import urlopen

tenant = {"tenant": t} if (t := os.environ.get("CYRIS_STORE_TENANT_ID")) else {}
try:
    body = urlopen("https://cloudflare.com/cdn-cgi/trace", timeout=5).read().decode()
    trace = dict(line.split("=", 1) for line in body.splitlines() if "=" in line)
    print(json.dumps({"event": "egress_probe", **tenant, "colo": trace.get("colo"), "loc": trace.get("loc")}))
except Exception as e:
    print(json.dumps({"event": "egress_probe", **tenant, "error": str(e)[:200]}))
PY
    fi
    # Votes sync even when the run stops (say, on incomplete settings); the
    # pass still exits with the run's failure.
    status=0
    # A manual POST /run sets the period, and may name the issue's date (the
    # onboarding's first issue); the tick sets neither and lets --if-due decide.
    # The Worker's catch-up of a digest hour with no ok run names both and sets
    # CYRIS_RUN_CATCH_UP, so an issue a cut run saved is finished, not made again.
    catch_up=
    if [ -n "${CYRIS_RUN_CATCH_UP:-}" ]; then
      catch_up=--catch-up
    fi
    if [ -n "${CYRIS_RUN_PERIOD:-}" ] && [ -n "${CYRIS_RUN_DATE:-}" ]; then
      step cyris run --period "$CYRIS_RUN_PERIOD" --date "$CYRIS_RUN_DATE" $catch_up $CONF || status=$?
    elif [ -n "${CYRIS_RUN_PERIOD:-}" ]; then
      step cyris run --period "$CYRIS_RUN_PERIOD" $CONF || status=$?
    else
      step cyris run --if-due $CONF || status=$?
    fi
    step cyris promote-sync $CONF
    exit "$status"
    ;;
  # The app Worker's early pass, an hour before an issue: its verdicts and nothing else. `exec`
  # makes `cyris` PID 1, which keeps on a SIGTERM what its finished batches answered.
  prefilter)
    export CYRIS_STORE_BACKEND=${CYRIS_STORE_BACKEND:-d1}
    exec cyris prefilter --period "$CYRIS_RUN_PERIOD" --date "$CYRIS_RUN_DATE" $CONF
    ;;
  ui)
    export CYRIS_STORE_BACKEND=${CYRIS_STORE_BACKEND:-d1}
    # Compose's `ui` service passes --no-schedule here: supercronic owns its schedule.
    exec cyris triage-ui --host 0.0.0.0 --port 8766 $CONF "$@"
    ;;
  # The local scheduler for a docker compose install, which has no Workers Cron
  # to fire the tick; the default so compose needs no CYRIS_ROLE.
  cron)
    exec supercronic /app/crontab
    ;;
  *)
    echo "unknown CYRIS_ROLE: $CYRIS_ROLE" >&2
    exit 2
    ;;
esac
