---
status: accepted
date: 2026-12-04
decision-makers: "the owner"
---

# The hosted export leaves out what can be rebuilt, and its retention numbers live in one file

## Context and Problem Statement

[ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md) exports every hosted
tenant's database to R2 once a day as one gzip dump. The dump crosses one Durable Object RPC, so it
is refused above `MAX_DUMP_BYTES`, 32 MiB less 64 KiB (`workers/app/src/sqlite_dump.js`). ADR-0041
put that limit at roughly a year of pages and left a streamed export for later.

The owner measured the exports in R2 `cyris-hosted-backup` on 2026-12-04. A heavy tenant's gzip
dump grows linearly, about 0.37 to 0.46 MB a day: `alpha`'s was 5.44 MB and `bravo`'s 6.83 MB
that day. At those rates `bravo`'s daily backup is refused from about 2027-01-30 and `alpha`'s
from about 2027-02-17. In `alpha`'s dump:

* `hosted_pages`, 46 rendered HTML pages of about 227 KB each, is 42% of the uncompressed bytes
  and about 30% of the gzip;
* `digests`, each issue's structured `DigestContent` at about 53 KB, is 6%;
* the RSS buffer, `articles`, eight days of what the hourly poll found, is about 4 to 5 MB per
  heavy tenant;
* `stored_articles` grows about 0.5 MB a day per heavy tenant, and nothing prunes it.

A page is a render of its issue's `digests` row. Every run already renders again, with that run's
templates, each stored issue whose page the tenant's site does not hold (`_republish_missing` in
`src/cyris/service_layer/run_digest.py`), so a page left out of an export can be made again from
the row the export keeps. The buffer is refilled by the next poll from the tenant's own feeds, and
what a run took from it is already in `stored_articles`.

[ADR-0045](0045-the-hosted-backup-is-r2-only.md) removed the Backblaze B2 copy and left where a
second copy goes, outside Cloudflare, to a separate decision.

## Decision Drivers

* A daily backup that is refused keeps nothing. Leaving out what can be rebuilt is better.
* A restore must give back everything a reader had, or a documented step that rebuilds it.
* A streamed export over RPC is a larger build than this problem needs today.
* A copy must exist outside the Cloudflare account (ADR-0041), and the Worker holds no credential
  for another provider (ADR-0045).
* The owner changes a retention number without a code edit.
* Old data gets no compatibility code in this project.

## Considered Options

* Leave out the pages of issues older than a window, and keep their `digests` rows.
* Leave out every rendered page.
* Stream the export over RPC, as ADR-0041 left for later.
* For the second copy: a daily pull to the operator's own machine; another S3-compatible
  provider; no second copy.
* For the retention numbers: the privacy policy's file, `hosted_legal.json`; a sibling retention
  file; constants in code.

## Decision Outcome

The owner decided these on 2026-12-04:

1. Each export carries the rendered pages only of the issues of the last 14 days (UTC, relative to
   the export), and every page that is not an issue page. Older issue pages are left out, and their
   `digests` rows stay.
2. The exports in R2 are kept 30 days, as before.
3. A second copy lives on the operator's own machine. It is pulled daily and keeps 7 daily and 4
   weekly copies. Building the pull is not part of this record.
4. If `DigestContent`'s schema changes, an old issue's stored content may no longer validate, and
   that issue's page cannot be rebuilt after a restore. This loss is accepted.
5. The hourly poll empties the text of an archived article no person triaged, 30 days after it was
   first seen, at most 500 rows a poll.
6. The daily dump leaves out the RSS buffer's rows.
7. The export and archive retention numbers are in one operator data file, not in code, and take
   effect on redeploy. The other periods (the 8-day RSS buffer, sign-in and session lifetimes, the
   audit log) stay constants in code.
   A per-plan override is for when paid plans arrive.

### The window

`TenantDb.exportDump({now})` leaves out rows of `hosted_pages` (`oldIssuePages` in
`workers/app/src/hosted_pages.js`). It leaves out each issue's page,
`/<YYYY-MM-DD>-<period>.html`, and its raw page, `-raw.html`, for the periods a reader URL serves
(`ISSUE_PERIODS`). The issue's date must be before the `exported_issue_days` (14) UTC days that end
on `now`'s date, that date and the 13 before it. The backup passes its tick's `now`, so the window
ends on the date the export is keyed by. The issue's date is the one in its file name, which is
the date the issue was made in the tenant's own time zone.

Every other page is kept:

* the archive (`/index.html`), the icon, the interest map, and any page of another shape;
* an issue dated after the export's own UTC date, from a time zone ahead of UTC.

Every row of every other table is kept too, `digests` and `digest_inputs` included, except the
buffer's (below). The tenant's own object still holds every page. The window applies to the export
only.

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

### The RSS buffer is left out

`TenantDb.exportDump` also leaves out every row of `articles`, the tenant's RSS buffer
(`hosted_schema.sql`). It carries the table's `CREATE` line and its index, so a restore makes the
table empty and the next poll fills it. `left_out.articles` counts the rows, and the restore answers
them as `buffer_rows_left_out`. The buffer is disposable:

* every row in it is an item one of the tenant's feeds published in the last eight days, which the
  feed lists again at the next poll while it still carries the item;
* a run has already copied what it took into `stored_articles`, which the export carries.

An item a feed no longer lists, and no run took, is lost. So is an onboarding vote queued on a
buffered card before any run stored it: the run acknowledges it like any URL the store lacks
([ADR-0065](0065-an-onboarding-vote-is-queued-on-a-buffered-article.md)), as it does when the
buffer's own eight days prune the card first.

### What the reader's Export data leaves out

The reader's own export (`POST /account/export`, `hosted_account.js`) calls the same
`TenantDb.exportDump`. It gets the same window, dated by when it is made, and leaves out the same
buffer rows. Three reasons:

* It crosses the same 32 MiB RPC limit. A heavy reader's export that leaves out less would fail
  outright sooner. A failed export also spends the reader's single-use link and gives them nothing.
* What it leaves out is either a render of a `digests` row it carries, or a feed's own item that no
  run has read yet and that the feed still publishes. None of it is something the reader made or
  chose. Every issue's content, the stored articles, the sources, the settings and the votes are
  all in it.
* The reader's copy stays the daily backup's format and content, which the settings page and the
  privacy policy describe as one thing.

The settings page's two lines that called the export "a full copy" now say what it holds
(`account.export_help`, `account.download_what`, in `en` and `zh-Hant`). Its list, "its sources,
settings, articles, every issue and your votes", is still true without the buffer: the articles it
names are the stored ones. The privacy policy says "A copy we send you is an export of your
digest's database, in the format the daily backup uses". That is still true, so the policy is
unchanged.

### Restoring, and rebuilding the pages left out

`restoreExport` answers `issue_pages_left_out` and `buffer_rows_left_out`, from the export's end
line. The archive is in the export, so it lists the left-out issues, and their links answer 404
until the pages are rebuilt.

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

### An archived article's text is kept 30 days

The hourly poll of a tenant's feeds also empties `stored_articles.content`, to `''` since the
column is `NOT NULL` (`clearArchivedContent` in `workers/app/src/tenant_buffer.js`). It does this
for a row whose `triaged_at` is NULL and whose `first_seen_at` is over `content_kept_days` (30)
days old. It empties at most `content_clear_batch` (500) rows a poll, the oldest first. Every other
column stays, the title and url among them.

* Why: `stored_articles` grows about 0.5 MB a day per heavy tenant, and nothing pruned it. Most of
  that is the text of articles nobody acted on, kept in the live object and in every export for
  good.
* A row a person triaged, by a vote or `articles accept|reject`, is never touched. Its text is what
  vote similarity and a later look may need, and a human decision is not the pipeline's to undo.
* 30 days is `backup_days`, so an archived text is not kept live past the oldest copy the operator
  could restore it from. A run reads at most `digest_window_hours` (seven days) back, so it never
  meets an emptied row.
* The batch bounds one poll's work, so the first pass over a long archive is a few hundred small
  updates an hour, about 12,000 rows a day.
* A rerun of an issue older than 30 days reads its articles with their text emptied, so it would
  have to fetch those pages again. A raw page rebuilt after a restore shows such articles without
  their text.

A self-hosted D1 and a local install do not do this.

### The export and archive retention numbers live in `hosted_legal.json`

The hosted Worker's retention numbers are keys of `workers/app/src/hosted_legal.json`:

* `backup_days` (30), which was already there;
* `exported_issue_days` (14);
* `content_kept_days` (30);
* `content_clear_batch` (500).

Each module that applies one reads it from the file at the moment it applies it, and no module
holds a constant of its own for it. The reason for each is in the file's `_comment`. Changing one is
an edit of the file and a redeploy, because the Worker bundles the file when it is deployed.

They go into `hosted_legal.json` itself rather than a sibling file, for two reasons:

* `/privacy` states `backup_days`, so that number has to stay in this file. One file for every
  retention number can only be this one. A sibling file would put the backup's period in one place
  and the others in another.
* `exported_issue_days` and `content_kept_days` are periods applied to a reader's own data, which is
  what this file already gathers beside the policy's numbers. A change to one is then reviewed where
  the policy's periods are. If the policy ever states one, it is already where `/privacy` reads it.

`content_clear_batch` is a rate, not a period, and no page states it. It sits beside the period it
paces. The file's `updated` date stays tied to the pages' text, so changing a number no page states
does not change it.

The second copy's 7 daily and 4 weekly copies are recorded in this record only. Nothing reads them
yet. They go into the file when the pull that applies them is built.

### R2 retention

R2 keeps each export `backup_days`, 30 days, as before, applied by the bucket's lifecycle rule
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
issues that were older than `exported_issue_days` at the export's date. The other issues still
come back, and the unreadable ones are named in `republish_unreadable`.

### Consequences

* Good, because the pages in a heavy tenant's export stop growing with every issue. They hold at
  about 14 days' worth: about 1.5 MB of `alpha`'s gzip and 1.9 MB of `bravo`'s at the measured
  rates.
* Good, because the buffer's 4 to 5 MB leaves every heavy tenant's export, and the archive's text
  stops growing after 30 days.
* Good, because a restored tenant gets back every issue. The last two weeks come back as they
  were, and the older ones are rendered with that day's templates.
* Good, because the owner changes any retention number in one file, with no code edit.
* Bad, because the export still grows. What still grows without bound is `digests`, the archived
  rows without their text, triaged rows' text, `digest_inputs` and the logs.
  * The window alone left about 70% of the gzip growth, about 0.26 MB a day for `alpha`, which
    would reach the limit about 2027-03-22.
  * With the buffer left out and the text cleared, a rough estimate is this: a heavy tenant's
    export levels at about 4 to 7 MB of gzip, then grows about 0.05 to 0.14 MB a day. That reaches
    the limit between mid-2027 for `bravo` at worst and 2028 for `alpha`.
  * The estimate rests on four assumptions. The owner's buffer and `stored_articles` figures are
    uncompressed. 60% to 95% of `stored_articles`' bytes are article text. What remains of
    `alpha`'s composition grew evenly over its first 15 days. The non-page data compresses as
    `alpha`'s does, about 3.8 times.
  * The per-table sizes of one export after deploy would replace the estimate.
  * A streamed export is still needed before the limit. It is not decided here.
* Bad, because a restored tenant's older pages answer 404 until its first run. An older issue's
  raw page comes back from its articles as they are at that run, so an article older than 30 days
  shows no text. An issue whose articles are gone comes back with no raw page, and its page links
  none.
* Bad, because the first run renders every older issue in one publish. For a tenant restored after
  months, that is hundreds of pages in the run's memory at once. This was not measured against the
  container's memory.
* Bad, because a rerun of an issue older than 30 days has no text for its untriaged articles.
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
  * The window moves with the clock, and follows `exported_issue_days` when the file's value
    changes.
  * A tenant's export carries the buffer's table with none of its rows. It restores with that table
    empty and every other table and schema entry as they were, and a trigger on it fires on the
    next row.
  * A malformed `left_out` writes nothing.
* `workers/app/test/hosted_backup.test.js`: the backup's export, restored, holds every table but
  the old issue pages and the buffer's rows. The restore answers `issue_pages_left_out` and
  `buffer_rows_left_out`.
* `workers/app/test/hosted_account.test.js`: the reader's export leaves out the same pages and
  buffer rows, and keeps every issue.
* `workers/app/test/tenant_buffer.test.js`: the poll clears an untriaged row's text after 30 days,
  never a triaged one's, one batch a poll. It follows `content_kept_days` and `content_clear_batch`
  when the file's values change.
* `tests/test_hosted_config.py`:
  * each retention number is a key of `hosted_legal.json`, read there by the module that applies
    it;
  * no Worker module keeps one as a constant;
  * the lifecycle script follows `backup_days`.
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
  which ADR-0041 left for later, and it is not needed before the limit is near.

### A daily pull to the operator's machine

* Good, because the copy is outside Cloudflare, and the Worker gets no credential and no new
  provider.
* Bad, because it depends on one machine, and the privacy policy must change before it runs.

### Another S3-compatible provider

* Bad, because it adds an account, a credential in the Worker and a bill. ADR-0045 already turned
  this down without an evaluation.

### The retention numbers in `hosted_legal.json`

* Good, because it is the one file that can hold these retention numbers, `backup_days` included,
  and the Worker, the scripts and the tests already read it.
* Bad, because it puts operational numbers, such as a batch size, in the file named for the legal
  pages.

### A sibling retention file

* Good, because the legal file would hold only what the pages state.
* Bad, because `backup_days` would stay in the legal file, so there would be two files, not one.

### Constants in code

* Bad, because changing one would be a code edit, which the owner ruled out.

## More Information

* This record supersedes parts of
  [ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md):
  * the export as every row of every table;
  * the end line as `{tables, rows}` only;
  * the same data always dumping to the same bytes;
  * the second copy, which ADR-0045 had already taken out of B2.
* It also supersedes the part of [ADR-0045](0045-the-hosted-backup-is-r2-only.md) that left the
  second copy to a separate evaluation.
* The content clearing's numbers live in `hosted_legal.json`, from the same change as this
  record.
* `docs/architecture.md` §4 has the backup's row and the content clearing, and §5 says where the
  retention numbers live. `docs/hosted-tenants.md` §11 is the runbook and the rebuild step, and
  step 6 has the poll's `contentCleared`.
* The measurements are the owner's, from R2 `cyris-hosted-backup` on 2026-12-04. The projected
  dates divide the room left under `MAX_DUMP_BYTES` (33.49 MB) by the growth that remains. If the
  measured sizes are MiB rather than MB, each date is a few days earlier.
