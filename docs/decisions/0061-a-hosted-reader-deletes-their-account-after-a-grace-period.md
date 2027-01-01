---
status: accepted
date: 2026-12-02
decision-makers: "the owner"
---

# A hosted reader exports their data, signs out everywhere and deletes their account, after a grace period

> Amended by [ADR-0088](0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md) (2026-12-11): *Sign out of all devices* also ends the MCP token and every AI tool's OAuth connection.

> Amended by [ADR-0091](0091-a-hosted-reader-disconnects-their-ai-tools-apart-from-signing-out.md) (2026-12-12): *Sign out of all devices* ends the sessions alone again; *Disconnect all AI tools*, in Settings > AI tools, ends the MCP token and every OAuth connection.

> Amended by [ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md) (2026-12-17): a linked Claude account is deleted when the deletion is confirmed, and a cancel does not bring it back.

## Context and Problem Statement

The privacy policy said "There is no page for this yet": a reader who wanted a copy of their data or
its deletion wrote to the privacy address, and the operator answered by hand, reading the tenant's
latest export from R2 or running `scripts/hosted.sh delete-tenant`
([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)). A reader could not
end a session on a lost device either: `/logout` ends the one it is sent from.

The owner approved a design on 2026-12-02: an Account category on the settings page with three
actions, an export, a sign-out of every device and a deletion that waits 14 days before it is done.
This record fixes what the grace period is, what pauses during it, how a mailed link confirms an
export or a deletion, how the tick ends it, and the mails that go with it.

## Decision Drivers

* A reader exports and deletes their own data, from the settings page (the owner's rule: the flow
  lives there), without writing to anyone.
* A deletion is confirmed by control of the reader's mailbox, as a sign-in is
  ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), not only by the session that
  asks. The link works in a browser with no session, such as a phone's mail app, and a mail scanner
  that opens it spends nothing.
* A deletion can be taken back for a while, and nothing the tenant does in that while adds data or
  spends the operator's money: no run, no poll, no mail kept, no vote, no settings write.
* The deletion at the end is the operator's own (ADR-0059), so what goes and what stays is the
  policy's either way; a run cannot be left writing into an emptied database.
* The commitments are the operator's, so they are data in `workers/app/src/hosted_legal.json`, and
  the policy, the pages and the mails state the same values.
* No new external service, no new Durable Object and no change to the self-hosted edition.

## Considered Options

How a mailed link reaches the panel that spends it:

* The link opens `/account/confirm#<purpose>.<token>`, which takes no session; a browser that holds
  one is redirected to `/settings`, where the settings page shows the panel
* The link opens `/settings#...` directly
* The link opens a session, as a sign-in link does, and then the panel

How the grace period is held:

* A new status, `pending_deletion`, with the deletion's dates and the status before it in four
  columns of `tenants`
* A flag beside the status, which every check reads as well
* A table of pending deletions

## Decision Outcome

Chosen: "`/account/confirm`, redirected to `/settings` for a browser with a session", and "a new
status, `pending_deletion`". The owner decided, on 2026-12-02, the Account category on the hosted
settings page alone; the export by a mailed link, downloaded once in the backup's format; the
sign-out of every device; the mailed link and destructive confirm before the grace period; the
link's rules; that the grace period pauses everything and a cancel gives everything back; the
tick's deletion at its end; the mails; their copy; and the privacy policy's text. The route design,
the status and how the tick's deletion is made safe against a cancel and a failed erase are this
record's.

### The link

* **Asking.** The settings page's Account category posts `{purpose}` to `/api/account/link`, with the
  session and its form token ([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md)).
  The registry records a link (`issueAccountLink`, `workers/app/src/tenant_registry.js`) for the
  session's own address and tenant, and the Worker mails it from the sign-in's sender, its reply to
  `contacts.support`, in the tenant's catalog. A link is a sign-in link's sibling: 32 random bytes,
  only their SHA-256 kept, in `account_links`, `SIGN_IN_TTL_MS` (15 minutes) to live, spent once. It
  is bound to its purpose, `delete` or `export` (`ACCOUNT_PURPOSES`, `hosted_session.js`), its tenant
  and its address. Asks are held to the sign-in's gap, one unspent link of a purpose a minute, and
  to `SIGN_IN_TENANT_DAILY_CAP` links a tenant in a day, so a session can mail at most ten a day.
* **The route.** The link is
  `https://<reader host>/account/confirm?lang=<catalog>#<purpose>.<token>`. A browser never sends a
  fragment, so the token is in no request URL or log. `GET /account/confirm` takes no session: with
  none it answers a page of its own, in the catalog the link names, whose one script moves the
  fragment's purpose and token into a panel and drops them from the address bar. With a live session
  it answers `302 Location: /settings`. A redirect whose `Location` has no fragment keeps the
  request's own (Fetch, "HTTP-redirect fetch"), so the browser lands on `/settings#<purpose>.<token>`,
  and `settings.js` opens the Account category with the same panel and rewrites the address to
  `/settings#account`.
* **Spending.** Only a press spends a link. `POST /account/delete` and `POST /account/export` take
  `{token}`, from this origin (`sameOrigin`), and no session or form token: the link is the
  credential. The registry spends it only for its own purpose (`redeemAccountLink`), acts on the
  tenant it was issued for and on no tenant the request names, and refuses one whose address has
  left the list. An unknown, spent, expired or other-purpose link is one answer, 400. Deleting takes
  the spec's destructive confirm (first press arms `Confirm deletion` for 3 seconds).
* **Why this design.** It is the smallest that satisfies both rules: one page route that takes no
  credential and two POSTs, while a signed-in reader still reads the panel on `/settings#account`.
  `/settings` itself cannot take the link: with no session it redirects to `/login`, and the token
  would be lost to a sign-in. A link that opened a session would make the deletion mail a second
  sign-in door.

### The grace period

* **The status.** Spending a delete link sets the tenant `pending_deletion` (`PENDING_DELETION`,
  `workers/app/src/tenant_status.js`), in the registry's one synchronous turn, with
  `deletion_requested_at`, `deletion_due_at` (`deletion_grace_days`, 14, later),
  `status_before_deletion` and `deletion_reminded_at`. `register` takes neither the status nor a
  status for a pending tenant: only the reader's cancel or the tick ends it.
* **What pauses.** Everything a tenant does but its backup. The tick polls and queues only active
  tenants, and a run object starts only an active one, so no run and no poll. The registry answers a
  pending tenant's address as no tenant's (`inboundTenant`), so its mail takes the unknown address's
  silent drop ([ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md)); the
  address is kept, so a cancel gives it back. `/api/vote` answers a vote or a source decision 409,
  `deletion_pending`. Every page of the reader site, `/settings` among them, answers the pending
  page, and every JSON route and file of the settings page answers 409: no settings write, no export
  asked for, no export link spent. The daily backup keeps exporting it, as it exports every tenant
  not deleted ([ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-b2.md)). The
  operator's routes keep working, as for a paused tenant.
* **The pending page.** One page, in the tenant's catalog: the day it was asked for and the day it is
  due, what is paused, a primary `Cancel deletion` and a secondary `Sign out`. Its days are dates in
  the tenant's schedule zone, never hours, which the tick decides.
* **Cancel.** `POST /account/cancel`, a form on that page, takes the session, this origin and the
  page's form token. It gives back `status_before_deletion`, so a paused tenant stays paused, clears
  the four columns and redirects to `/settings#cancelled`, where the settings page says what came
  back and that mail sent during the pause was not kept.
* **The tick's deletion.** After each hourly tick, every pending tenant is settled
  (`settleDeletion`, `workers/app/src/hosted_account.js`). Once its row says it is due, the registry
  decides and deletes in one synchronous turn (`deleteDueTenant`, `tenant_registry.js`): only if the
  tenant is still `pending_deletion` and due at that moment, it records the deletion in the audit
  log ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)), under
  the identity `system:hourly-tick` (`TICK_IDENTITY`), which no Access identity can take, method
  `TICK` and the path of the operator's delete route, and then does the operator's own registry
  deletion, `deleteTenant`; the tick then empties the object with `TenantDb.erase`. The tick's list
  of pending tenants is read before it acts, and a cancel can land between the two; deciding in the
  registry's turn means a cancel the registry accepted is a cancel honoured, and a tenant cancelled
  and confirmed again in that window waits for its new due date. A pending tenant gets no run, so no
  held run should refuse it; one that does (409), or a failed audit record, leaves it pending for
  the next tick. The reminder is likewise mailed only while the registry still holds the same
  deletion pending, read just before the send.
* **An erase that fails is tried again.** The registry marks a tenant deleted before its object is
  erased, so an erase that throws, or a Worker stopped between the two, would leave the reader's
  data in an object the registry calls deleted. Once an erase finishes, the registry stamps
  `tenants.erased_at` (`tenantErased`); at each tick, before the pending tenants, every deleted
  tenant without it is erased again (`finishErase`), and `TenantDb.erase` empties nothing more on an
  object already emptied. This holds for the operator's deletions too
  ([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)), which are still
  finished by deleting again as well. Each try is recorded in the audit log before it acts, as one
  more record under `system:hourly-tick`, method `TICK`, at the delete route's path, so the log shows
  how many tries the erase took; a try whose record fails is held for the next tick. A tenant deleted
  before `erased_at` existed has none, so the first tick after this change erases it once more and
  records that.

### The mails

From the sign-in's sender, the reply to `contacts.support`, in the tenant's catalog, each naming the
privacy policy and terms, and none naming a provider: the delete link; the export link; at the
start of the grace period, to the address that confirmed it, the day the deletion is due and how
to cancel; and `deletion_reminder_days` (3) before it is due, one reminder to each member, marked
sent only once every one is, so a failed send is tried again at the next tick.

### Export, and signing out everywhere

* **Export.** The spent link answers the tenant's `exportDump`, the daily backup's own gzip JSON
  lines, as one download. A pending tenant exports nothing.
* **Sign out of all devices.** `POST /api/account/sign-out`, with the session and its form token,
  deletes every session of the tenant (`endTenantSessions`) and clears the cookie; the page goes to
  `/login`.

### Consequences

* Good, because a reader exports and deletes their own data, and the policy no longer sends them to
  the privacy address for either.
* Good, because the deletion at the end is ADR-0059's, so what goes, what stays and how a held run
  is met are the operator's deletion's.
* Good, because a link mailed to the reader confirms the deletion, as a sign-in does, and still works
  in a mail app's browser with no session.
* Good, because a pending tenant costs nothing but its daily export.
* Bad, because a link opened in a browser signed in to another tenant shows that tenant's settings
  page the panel; the press still acts on the link's tenant alone, and the page shows its answer
  rather than reloading into the other tenant.
* Bad, because the panel on the settings page depends on a browser keeping the fragment across the
  redirect, which no test here can show.
* Bad, because mail sent during the grace period is lost for good, as the pages say.
* Neutral, because a deletion asked for in writing is still the operator's `delete-tenant`, within
  `deletion_days`.

### Confirmation

* `workers/app/test/hosted_account.test.js` drives `hosted.js`: the export link mailed to the
  session's own address in the tenant's catalog, opened with no session and downloading the
  backup's dump once; the redirect of a signed-in browser; links refused past 15 minutes, spent, or
  of the other purpose; a link acting on its own tenant alone; the cap on asking; the grace period
  started from a browser with no session and its mail; the pending page on every page and every
  settings route refused; no vote, decision, mail or export while pending; no poll or run, still
  backed up, the operator's report still served and `register` refused; the cancel giving back a
  paused status; the reminder mailed once; the tick's deletion recorded under `TICK_IDENTITY`; a held
  run waited for; a cancel that lands after the tick listed the tenant kept, and no reminder mailed
  for it; an erase that failed, the tick's or the operator's, done at a later tick and recorded
  each time; and the sign-out of every device.
* `workers/app/test/tenant_registry.test.js` holds the registry's links, its pending status, the
  cancel, the deletion only of a tenant still pending and due, `erased_at`, and the sign-out of one
  tenant's sessions; `workers/app/test/hosted_legal.test.js` the
  policy's settings-page flow and grace period.
* `tests/test_build_shared_settings.py` holds that only the hosted page has the Account category and
  that its terms are `hosted_legal.json`'s; `tests/test_ui_spec.py` the categories' order;
  `tests/test_catalog_coverage.py` every new key in English and Traditional Chinese.
* Unverified here: a real browser keeping the fragment across the redirect, the download from the
  settings page and the link page, and the mails' delivery.

## Pros and Cons of the Options

### `/account/confirm`, redirected to `/settings` for a browser with a session

* Good, because a browser with no session confirms, and a signed-in one sees the settings page.
* Bad, because it is a second page that shows the same panel.

### The link opens `/settings#...` directly

* Good, because it is one page.
* Bad, because `/settings` with no session redirects to the sign-in, which loses the token.

### The link opens a session

* Good, because the panel would be the settings page's alone.
* Bad, because the deletion mail would become a second sign-in link, with none of the sign-in's caps.

### A new status, `pending_deletion`

* Good, because the tick, the run queue and the run object already pass by any tenant that is not
  active, and the session read carries the status.
* Bad, because a check that admits a registered tenant by its status must name one more.

### A flag beside the status

* Bad, because every check that reads the status would have to read the flag too, and one that
  forgets it lets a pending tenant run.

### A table of pending deletions

* Bad, because the tick and the session read would join one more table for four values of one row.

## More Information

* The owner's decisions of 2026-12-02 include the 14 days and the 3-day reminder as new commitments of `hosted_legal.json` (`deletion_grace_days`,
  `deletion_reminder_days`), and the change of `privacy.rights` and `privacy.deletion` to the
  settings flow; the policy's `updated` is 2026-12-02. The notice the policy promises readers
  (`notice_days`) is the operator's step in `docs/hosted-tenants.md`.
* ADR-0029, ADR-0033, ADR-0034, ADR-0039, ADR-0040, ADR-0043 and ADR-0059 carry a banner pointing
  here.
