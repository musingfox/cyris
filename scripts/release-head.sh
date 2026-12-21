#!/usr/bin/env bash
# Whether this run's commit is still the head of the ref it ran for, read from the remote now.
# Writes current=true or current=false to $GITHUB_OUTPUT.
#
# A deploying job runs this as its first step, once the owner has approved it, since approval can
# wait long enough for the ref to move on: an answer read before then is stale, and an older commit
# could replace a newer one (ADR-0119). The release's `current` job runs it too, before anything
# waits for approval. A stale commit is a notice, in the log and the step summary, and exit 0: the
# run stays green and deploys nothing, and the newer head deploys from its own release. A head
# that cannot be read fails: red, not a quiet skip that looks like a newer push.
#
# The test is equality with the head as read now, not ancestry: an older commit is always an
# ancestor of the head. An annotated tag lists its tag object under its name and the commit it
# points at under `<ref>^{}`; ls-remote matches a pattern against a ref's tail, so the name is
# compared exactly. checkout leaves the job's token on `origin`, so ls-remote can read a private
# repository's refs.
set -euo pipefail

refs=$(git ls-remote origin "$GITHUB_REF" "$GITHUB_REF^{}")
head=$(printf '%s\n' "$refs" | awk -v ref="$GITHUB_REF" '
  $2 == ref { head = $1 }
  $2 == ref "^{}" { peeled = $1 }
  END { print (peeled != "" ? peeled : head) }')
if [ "$head" = "$GITHUB_SHA" ]; then
  echo "current=true" >>"$GITHUB_OUTPUT"
  echo "$GITHUB_SHA is the head of $GITHUB_REF; deploying it"
else
  echo "current=false" >>"$GITHUB_OUTPUT"
  message="not deploying $GITHUB_SHA: $GITHUB_REF is now at ${head:-nothing}. Only the head of a ref deploys from a release; release the head instead."
  echo "::notice::$message"
  echo "$message" >>"$GITHUB_STEP_SUMMARY"
fi
