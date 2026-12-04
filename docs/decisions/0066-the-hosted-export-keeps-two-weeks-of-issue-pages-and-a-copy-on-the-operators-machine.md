---
status: accepted
date: 2026-12-04
decision-makers: "the owner"
---

# The hosted export keeps two weeks of issue pages, and a second copy goes to the operator's machine

## Context and Problem Statement

[ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md) exports every hosted
tenant's database to R2 once a day as one gzip dump. The dump crosses one Durable Object RPC, so it
is refused above `MAX_DUMP_BYTES`, 32 MiB less 64 KiB (`workers/app/src/sqlite_dump.js`). ADR-0041
put that limit at roughly a year of pages and left a streamed export for later.

The owner measured the exports in R2 `cyris-hosted-backup` on 2026-12-04. A heavy tenant's gzip
dump grows linearly, about 0.37 to 0.46 MB a day: `alpha`'s was 5.44 MB and `bravo`'s 6.83 MB
that day. At those rates `bravo`'s daily backup is refused from about 2027-01-30 and `alpha`'s
from about 2027-02-17. In `alpha`'s dump the table `hosted_pages`, 46 rendered HTML pages of
about 227 KB each, is 42% of the uncompressed bytes and about 30% of the gzip. `digests`, each
issue's structured `DigestContent` at about 53 KB, is 6%.

A page is a render of its issue's `digests` row. Every run already renders again, with that run's
templates, each stored issue whose page the tenant's site does not hold (`_republish_missing` in
`src/cyris/service_layer/run_digest.py`), so a page left out of an export can be made again from
the row the export keeps.

[ADR-0045](0045-the-hosted-backup-is-r2-only.md) removed the Backblaze B2 copy and left where a
second copy goes, outside Cloudflare, to a separate decision.

## Decision Drivers

* A daily backup that is refused keeps nothing. Leaving out what can be rebuilt is better.
* A restore must give back everything a reader had, or a documented step that rebuilds it.
* A streamed export over RPC is a larger build than this problem needs today.
* A copy must exist outside the Cloudflare account (ADR-0041), and the Worker holds no credential
  for another provider (ADR-0045).
* Old data gets no compatibility code in this project.

## Considered Options

* Leave out the pages of issues older than a window, and keep their `digests` rows.
* Leave out every rendered page.
* Stream the export over RPC, as ADR-0041 left for later.
* For the second copy: a daily pull to the operator's own machine; another S3-compatible
  provider; no second copy.

## Decision Outcome

The owner decided four things on 2026-12-04:

1. Each export carries the rendered pages only of the issues of the last 14 days (UTC, relative to
   the export), and every page that is not an issue page. Older issue pages are left out, and their
   `digests` rows stay.
2. The exports in R2 are kept 30 days, as before.
3. A second copy lives on the operator's own machine. It is pulled daily and keeps 7 daily and 4
   weekly copies. Building the pull is not part of this record.
4. If `DigestContent`'s schema changes, an old issue's stored content may no longer validate, and
   that issue's page cannot be rebuilt after a restore. This loss is accepted.

### The window

`EXPORTED_ISSUE_DAYS` is 14, a grade-A constant in `workers/app/src/hosted_pages.js`.
`TenantDb.exportDump({now})` leaves out rows of `hosted_pages` (`oldIssuePages`). It leaves out
each issue's page, `/<YYYY-MM-DD>-<period>.html`, and its raw page, `-raw.html`, for the periods a
reader URL serves (`ISSUE_PERIODS`). The issue's date must be before the 14 UTC days that end on
`now`'s date, that date and the 13 before it. The backup passes its tick's `now`, so the window
ends on the date the export is keyed by. The issue's date is the one in its file name, which is
the date the issue was made in the tenant's own time zone.

Every other row is kept:

* the archive (`/index.html`), the icon, the interest map, and any page of another shape;
* an issue dated after the export's own UTC date, from a time zone ahead of UTC;
* every row of every other table, `digests` and `digest_inputs` included.

The tenant's own object still holds every page. The window applies to the export only.

The mechanism is generic. `dumpObject` takes `leaveOut`, `{table: {where, params}}`, and does not
read the rows whose condition is true. The format is still `cyris-sqlite-dump` version 1. Its end
line carries `left_out`, `{table: rows}`, when a table it carries had rows left out, a count of 0
included. `rows` counts only the rows the export carries. The restore and
`scripts/backup_to_sqlite.py` refuse a `left_out` that is not a row count per carried table. A dump
without `left_out` reads as before: the registry's, an unseeded tenant's, and every export made
before this change. The version is not raised. Raising it would make the Worker refuse the 30 days
of exports already in R2, or carry a reader for two versions. An older `backup_to_sqlite.py`
refuses the new end line with an error and does not misread it. The same data, exported on the
same UTC date, is the same bytes. ADR-0041 said the same data is always the same bytes, and that
is no longer true across dates.

### The reader's Export data uses the same window

The reader's own export (`POST /account/export`, `hosted_account.js`) calls the same
`TenantDb.exportDump`, and it gets the same window, dated by when it is made. Three reasons:

* It crosses the same 32 MiB RPC limit. Without the window, a heavy reader's export would fail
  outright about when the backup used to. A failed export also spends the reader's single-use link
  and gives them nothing.
* What it leaves out are renders of the `digests` rows it carries. Every issue's content, the
  articles, sources, settings and votes are all in it, so none of the reader's data is missing.
  Only the older issues' HTML pages are.
* The reader's copy stays the daily backup's format and content, which the settings page and the
  privacy policy describe as one thing.

The settings page's two lines that called the export "a full copy" now say what it holds
(`account.export_help`, `account.download_what`, in `en` and `zh-Hant`). The privacy policy says
"A copy we send you is an export of your digest's database, in the format the daily backup uses".
That is still true, so the policy is unchanged.

### Restoring, and rebuilding the pages left out

`restoreExport` answers `issue_pages_left_out`, the `hosted_pages` rows the export's end line
counts as left out. The archive is in the export, so it lists those issues, and their links answer
404 until the pages are rebuilt.

The rebuild is the restored tenant's first run, through existing code. A run that is not a preview
and not a rerun calls `_republish_missing` before anything that can end it early. That function
renders, from `digests` with that run's templates, every stored issue whose page the site lacks. It
rebuilds each issue's raw page from `digest_inputs` and the stored articles as they are then. It
writes the archive again. The operator's step is in `docs/hosted-tenants.md` §11.3:

* register the tenant `active`;
* give it a schedule;
* invite its reader, since the tick queues no run for a tenant without one. The run route,
  `POST /hosted/tenants/NEW/run`, also starts a run for an `active` tenant with a schedule.

That run also makes its own issue and spends the tenant's model budget for it.

`cyris --tenant NEW regenerate --mode rerender --publish` was not used, for two reasons.
`regenerate` is refused with `--tenant`, because the operator never runs a tenant's pipeline from
their own machine ([ADR-0036](0036-the-operator-reaches-a-tenant-through-an-access-checked-query-route.md)).
`--publish` also takes only `--mode rerun`, and a rerun refuses any issue older than the latest.
A route that only re-renders, without a run, would be a new build, and the first run already does
the work.

`_republish_missing` now skips an issue whose stored content does not validate. It names that
issue in the run summary's `republish_unreadable` and publishes the rest. Before this change, one
such issue stopped every republish in that run.

### R2 retention

R2 keeps each export 30 days, as before. The period is still `backup_days` in
`workers/app/src/hosted_legal.json`, applied by the bucket's lifecycle rule
(`scripts/r2_backup_lifecycle.sh`).

### The second copy

The operator's own machine pulls each day's exports from R2 once a day. It keeps the last 7
daily copies and 4 weekly ones. This replaces the B2 copy that ADR-0041 decided and ADR-0045
removed. No script or schedule for the pull exists yet. Until one does, R2 is the only copy, and
ADR-0045's consequence still holds: losing the Cloudflare account loses every copy.

The pull will read R2 with the operator's own credentials, outside the Worker, so the Worker gets
no new credential. Before the pull is turned on, the privacy policy has to change, with
`notice_days` of notice to every reader. Today it says each export goes to the cloud host's
storage and expires `backup_days` after upload. A copy on the operator's machine is a new place.
A weekly copy kept four weeks can also be older than `backup_days`.

### The accepted risk

`DigestContent` may change so that an older issue's stored content no longer validates. Then that
issue's page cannot be rendered after a restore. Its `digests` row is restored, but nothing in this
build reads it. Old data gets no compatibility code, so this loss is accepted. It reaches only
issues that were older than 14 days at the export's date. The other issues still come back, and
the unreadable ones are named in `republish_unreadable`.

### Consequences

* Good, because the pages in a heavy tenant's export stop growing with every issue. They hold at
  about 14 days' worth: about 1.5 MB of `alpha`'s gzip and 1.9 MB of `bravo`'s at the measured
  rates.
* Good, because a restored tenant gets back every issue. The last two weeks come back as they
  were, and the older ones are rendered with that day's templates.
* Bad, because the export still grows. About 70% of a heavy tenant's gzip growth is outside
  `hosted_pages`. This assumes the pages' share of the daily growth equals their 30% share of
  `alpha`'s gzip, and the same share for `bravo`, whose breakdown was not measured. On that
  assumption:
  * `alpha` grows about 0.26 MB a day and reaches the limit about 2027-03-22, against 2027-02-17
    before.
  * `bravo` grows about 0.32 MB a day and reaches it about 2027-02-25, against 2027-01-30 before.
  * At the measured top rate of 0.46 MB a day, `alpha` reaches it about 2027-03-01.

  That is four to five weeks gained. A streamed export, or a window on another table, is still
  needed before then. Neither is decided here.
* Bad, because a restored tenant's older pages answer 404 until its first run. An older issue's
  raw page comes back from its articles as they are at that run. An issue whose articles are gone
  comes back with no raw page, and its page links none.
* Bad, because the first run renders every older issue in one publish. For a tenant restored after
  months, that is hundreds of pages in the run's memory at once. This was not measured against the
  container's memory.
* Bad, because the second copy is decided but not built. Losing the account still loses every
  copy until the pull runs.
* Neutral, because the format keeps its version. Only an older checkout of `backup_to_sqlite.py`
  refuses an export with the new end line.

### Confirmation

* `workers/app/test/sqlite_dump.test.js`:
  * `leaveOut` leaves out exactly the named rows, both for a table paged by rowid and for one
    paged by key, and counts them in the end line.
  * A tenant's export leaves out exactly the issue pages older than the window, on both edges of
    it. It keeps every other page, every issue's `digests` row, and an issue dated ahead of UTC,
    and it loads into an empty object.
  * The window moves with the clock.
  * A malformed `left_out` writes nothing.
* `workers/app/test/hosted_backup.test.js`: the backup's export, restored, holds every table but
  the old issue pages, and the restore answers `issue_pages_left_out`.
* `workers/app/test/hosted_account.test.js`: the reader's export leaves out the same pages and
  keeps every issue.
* `tests/test_run_digest.py`: an issue whose content does not validate holds back no other
  republish.
* `tests/test_hosted_run_wiring.py`: a hosted run renders an issue its site lacks.
* `tests/test_backup_to_sqlite.py`: reads and prints `left_out`, and refuses a malformed one.

## Pros and Cons of the Options

### Leave out older issue pages and keep their `digests` rows

* Good, because it removes the part of the export that is derived data and grows with every issue.
* Good, because no new build is needed to rebuild the pages: the next run does it.
* Bad, because it only slows the growth. The other tables still grow.

### Leave out every rendered page

* Good, because it removes all of `hosted_pages`' growth and size.
* Bad, because a restored tenant would serve no page until its first run, and every page would
  change templates at once.

### Stream the export over RPC

* Good, because it removes the 32 MiB limit itself, for every table.
* Bad, because it changes how the dump is read, carried and written in R2. That is a larger build,
  which ADR-0041 left for later, and it is not needed before the cap is near.

### A daily pull to the operator's machine

* Good, because the copy is outside Cloudflare, and the Worker gets no credential and no new
  provider.
* Bad, because it depends on one machine, and the privacy policy must change before it runs.

### Another S3-compatible provider

* Bad, because it adds an account, a credential in the Worker and a bill. ADR-0045 already turned
  this down without an evaluation.

## More Information

* This record supersedes parts of
  [ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md):
  * the export as every row of every table;
  * the end line as `{tables, rows}` only;
  * the same data always dumping to the same bytes;
  * the second copy, which ADR-0045 had already taken out of B2.
* It also supersedes the part of [ADR-0045](0045-the-hosted-backup-is-r2-only.md) that left the
  second copy to a separate evaluation.
* `docs/architecture.md` §4 has the backup's row, and `docs/hosted-tenants.md` §11 the runbook and
  the rebuild step.
* The measurements are the owner's, from R2 `cyris-hosted-backup` on 2026-12-04. The projected
  dates divide the room left under `MAX_DUMP_BYTES` (33.49 MB) by the growth that remains. If the
  measured sizes are MiB rather than MB, each date is four to six days earlier.
