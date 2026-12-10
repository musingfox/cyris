"""Judge the hosted tenants' reports and pages: each tenant's runs, issues and page are its own.

Usage: python3 scripts/hosted_check.py REPORT.json [REPORT.json ...]

Each file is one tenant's answer to the hosted Worker's `GET /hosted/tenants/<tenant>/report` on
its operator host (docs/hosted-tenants.md). Beside it, the same name with `.html` is the page the
Worker serves that tenant's readers at `/` on its reader host, as the operator's
`GET /hosted/tenants/<tenant>/page` answers it; `scripts/hosted.sh check` fetches both from the
operator host and writes the page only when it answered 200. This script makes no request itself.
`scripts/hosted.sh check` hands this script every active tenant the registry lists (GET
/hosted/spend), not only the seed's; a tenant of another status is skipped before it gets here.
A tenant passes when its database holds at least one finished, non-dry `ok` run and at least one
issue, none of its stored articles came from a current source of another tenant in the same
invocation, and its page is its own newest issue. Tenants may have sources in common, since
readers pick their own; sharing a source is not a failure.

A tenant with no issue yet (with or without sources) and no finished run, whose page the Worker
did not serve (404, "no issue yet"), is `NOT YET CHECKABLE`: a tenant just made by an invitation
has nothing to judge, and the check does not fail for it. A run still queued or running is not a
finished one (a `digest_runs` row exists only once a run has ended); a run that ended in any
status but `ok` fails the tenant instead, as `no finished ok run (runs: error)`. Its stored
articles are still compared with the other tenants' sources, so a cross-tenant finding fails it
all the same. A page it was served is judged as any other, and a tenant that kept an issue but
got no page fails, whatever its sources. A report that lacks `digest_runs` or `digests` is
truncated, not empty: it fails as malformed, whatever its page.

The source rule compares against the other reports' current sources, not only the tenant's own,
because a tenant may add a source and later remove it, and its stored articles keep that source's
name. A stored article whose source is the tenant's own current source is never a leak, even when
another tenant also has that source. Articles from a source that no report currently lists are
not a failure: the tenant gets one `NOTE` line naming them ("articles from sources it no longer
has") and keeps its verdict.
With a single report there is no other tenant to compare with, so every source the tenant no
longer has is a note, never a failure. The blind spot: an article leaked from a source that
another tenant has since removed looks like a removed source of the tenant that holds it, so it
is only noted. Run the check with every tenant's report, and soon after the first runs, to keep
it narrow. A second blind spot: an article leaked through a source both tenants have cannot be
told apart by source name; the page receipt and page hash checks still apply.

The page is the tenant's when its receipt (`<meta name="cyris-issue">`) names the issue the
tenant saved last, and its SHA-256 is the one the tenant's own database reports for that page
and no other tenant's. The reader's type size, which the Worker may add to `<head>` (ADR-0013),
is left out of the hash.

Standard library only, so the runbook can call it with `python3`. Prints one line per tenant and
exits 1 when any tenant fails.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

# The issue a digest page names, and the type size the Worker may add (`typeScaleStyle`).
RECEIPT = re.compile(rb'<meta name="cyris-issue" content="([^"]*)">')
TYPE_SIZE = re.compile(rb"<style>html:root\{--type-scale:[0-9.]+\}</style>")


def stored_elsewhere(report: dict, others: list[dict]) -> tuple[list[str], list[str]]:
    """The stored articles' sources that are not the tenant's own: (another tenant's, no one's).

    The first are a leak; the second are sources the tenant once had, noted but not failed.
    """
    own = set(report.get("sources", []))
    theirs = {name for other in others for name in other.get("sources", [])}
    stored = {row.get("source_name") for row in report.get("stored_articles", [])} - own
    leaked = sorted(str(name) for name in stored & theirs)
    gone = sorted(str(name) for name in stored - theirs)
    return leaked, gone


def problems(report: dict, others: list[dict]) -> list[str]:
    """What keeps `report`'s tenant from passing; empty when it passes."""
    found: list[str] = []
    own = set(report.get("sources", []))
    if not own:
        found.append("it has no sources: seed it first")
    runs = report.get("digest_runs", [])
    if not any(r.get("status") == "ok" and not r.get("dry_run") for r in runs):
        statuses = ", ".join(str(r.get("status")) for r in runs) or "none"
        found.append(f"no finished ok run (runs: {statuses})")
    if not report.get("digests"):
        found.append("no issue in digests")
    if foreign := stored_elsewhere(report, others)[0]:
        found.append(f"articles from sources it was never given: {', '.join(foreign)}")
    return found


def page_problems(report: dict, others: list[dict], page: bytes | None) -> list[str]:
    """What keeps the page the tenant's readers get at `/` from being its newest issue."""
    if page is None:
        return ["its latest page did not answer 200"]
    found: list[str] = []
    issues = sorted(report.get("digests", []), key=lambda d: str(d.get("saved_at", "")))
    receipt = RECEIPT.search(page)
    served = receipt.group(1).decode("utf-8") if receipt else ""
    if issues:
        newest = f"{issues[-1].get('date')}-{issues[-1].get('period')}"
        if served != newest:
            found.append(f"its latest page is issue {served or 'none'}, not its newest {newest}")
    digest = hashlib.sha256(TYPE_SIZE.sub(b"", page)).hexdigest()
    own = (report.get("latest_page") or {}).get("sha256")
    if digest != own:
        found.append("its latest page is not the one its own database holds")
    for other in others:
        if digest == (other.get("latest_page") or {}).get("sha256"):
            found.append(f"its latest page is {other.get('tenant')}'s")
    return found


# What a report must hold for "nothing yet" to be read from it: a truncated report that lacks
# either is not an empty tenant.
REQUIRED_KEYS = ("digest_runs", "digests")


def malformed(report: dict) -> list[str]:
    """The keys `report` lacks that say what its tenant has run and kept; empty when it has both."""
    return [key for key in REQUIRED_KEYS if key not in report]


def not_yet_checkable(report: dict, page: bytes | None) -> str:
    """Why a tenant that was served no page has nothing to judge yet; empty when it has.

    No issue, no page and no finished run: the state of a tenant before its first digest, with or
    without a source yet. A `digest_runs` row exists only once a run has ended, so a run still
    queued or running is none; a run that ended in any status but `ok` is a failure the tenant
    does not get excused from, and `problems` names its status. Any page it was served, and any
    issue it kept, are judged by `problems` and `page_problems` too: a tenant that kept an issue
    and got no page fails, sources or not.
    """
    if malformed(report) or page is not None or report["digests"]:
        return ""
    if any(not run.get("dry_run") for run in report["digest_runs"]):
        return ""
    return "it has no issue yet" if report.get("sources") else "it has no sources yet"


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    reports = [json.loads(Path(path).read_text(encoding="utf-8")) for path in paths]
    pages = [Path(path).with_suffix(".html") for path in paths]
    failed = False
    for report, page in zip(reports, pages, strict=True):
        others = [r for r in reports if r is not report]
        tenant = report.get("tenant", "?")
        served = page.read_bytes() if page.exists() else None
        waiting = not_yet_checkable(report, served)
        if lacking := malformed(report):
            found = [f"its report is malformed: it has no {', no '.join(lacking)}"]
        elif waiting:
            # Nothing to judge but what no one can excuse: another tenant's articles.
            leaked = stored_elsewhere(report, others)[0]
            found = (
                [f"articles from sources it was never given: {', '.join(leaked)}"] if leaked else []
            )
        else:
            found = problems(report, others) + page_problems(report, others, served)
        runs = len(report.get("digest_runs", []))
        issues = len(report.get("digests", []))
        if found:
            failed = True
            print(f"FAIL {tenant}: " + "; ".join(found))
        elif waiting:
            print(f"NOT YET CHECKABLE {tenant}: {waiting}")
        else:
            print(
                f"PASS {tenant}: {runs} run(s), {issues} issue(s), only its own sources, "
                "and its latest page is its own newest issue"
            )
        if gone := stored_elsewhere(report, others)[1]:
            print(f"NOTE {tenant}: articles from sources it no longer has: {', '.join(gone)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
