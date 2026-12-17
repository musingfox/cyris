-- A hosted tenant's tables beyond schema.sql. Only a tenant's own Durable Object gets them, so a
-- self-hosted D1 and a local install's file never hold a table they do not use. Three paths apply
-- this file, as they apply schema.sql: the hosted Worker's seed (workers/app/src/hosted_seed.js),
-- a hosted container's first load (`bootstrap.load_effective_config`), and the tenant's object as
-- it wakes (workers/app/src/tenant_migrations.js, ADR-0063). Every statement is
-- `CREATE ... IF NOT EXISTS` and seeds no row, so applying it again changes nothing. The hosted
-- Worker's hourly poll applies it too, before it writes the buffer, so a tenant seeded before the
-- buffer existed gets its table at its next tick.
-- docs/decisions/0029-a-hosted-tenants-pages-live-in-its-durable-object.md

-- The tenant's site: every page and asset its runs published, keyed by its file name
-- ("/2026-11-18-morning.html", "/index.html", "/favicon.svg"). The hosted Worker serves each one
-- at the root of its reader host, by a reader URL that names no tenant ("/20261118-1",
-- "/issues"), to the tenant the reader's session names. A run writes the body as a bound parameter: a raw
-- page is about 105 KB, over a Durable Object statement's 100 KB and far under a value's 8 MiB.
CREATE TABLE IF NOT EXISTS hosted_pages (
    path TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    content_type TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- The tenant's RSS buffer: what the hosted Worker's hourly poll of the tenant's own `sources` found
-- (workers/app/src/tenant_buffer.js), kept 8 days from buffer entry and read by a hosted run's
-- `TenantRssSource` by `fetched_at`. The shape `workers/rss` creates for a self-hosted D1 (`SCHEMA`
-- in workers/rss/src/index.js; tests/test_store_parity.py holds the two equal), so one row
-- mapping reads both. Not in schema.sql: a self-hosted D1 gets its `articles` from that Worker.
-- docs/decisions/0001-rss-arrives-through-an-hourly-buffer.md
CREATE TABLE IF NOT EXISTS articles (url TEXT PRIMARY KEY, guid TEXT, title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', author TEXT, published_at TEXT NOT NULL, source_name TEXT NOT NULL, fetched_at TEXT NOT NULL, image_url TEXT);
CREATE INDEX IF NOT EXISTS idx_articles_published_at ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_fetched_at ON articles(fetched_at);

-- The tenant's newsletter queue: each message the hosted Worker's email() handler took at the
-- tenant's own address (workers/app/src/hosted_inbound.js), as the newsletter Worker's KV holds
-- one (workers/newsletter/src/record.js), keyed by the same `nl:<sha256(from|subject|date)>` so a
-- re-delivered copy replaces its row. A hosted run pulls it with `TenantNewsletterSource` through
-- its own gateway and deletes what it processed, its ack. The address it came to is not kept: the
-- map from addresses to tenants is the operator's registry alone. `headers` is the JSON list
-- `record.js` keeps, values only for the list headers it names. `received_at` orders the pull.
-- `held_at` is when a run found no source for the message and left it queued
-- (`TenantNewsletterSource`); the email() handler evicts the oldest such message when the queue is
-- full, so held mail never crowds out new mail. NULL until a run holds it. `held_reason` is why,
-- written with it: `unread_forward` for the reader's own forward whose original sender the run
-- could not read, `source_not_made` for a sender a cap or a failed write left without its source,
-- `unmatched` for mail no source matches and none is made for, a system sender's. The reader's
-- Inbox shows a notice beside an `unread_forward` alone (workers/app/src/hosted_inbox.js).
-- `skipped_attachments` is the JSON list of media types `record.js` keeps for a mail none of whose
-- attachments it read as the original message, NULL for any other; never a part's name or content.
-- Both columns came with migration steps (migrations.json), so a tenant whose earlier step failed
-- may lack them: the email() handler then stores the mail without its list (tenant_inbound.js).
CREATE TABLE IF NOT EXISTS newsletters (
    id TEXT PRIMARY KEY,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    html TEXT NOT NULL,
    text TEXT NOT NULL,
    date TEXT NOT NULL,
    headers TEXT NOT NULL,
    raw_size INTEGER,
    received_at TEXT NOT NULL,
    held_at TEXT,
    held_reason TEXT,
    skipped_attachments TEXT
);

-- The tenant's vote queue: each vote a signed-in reader cast on one of the tenant's own articles
-- (workers/app/src/hosted_vote.js), or on a card the onboarding wizard dealt from the RSS buffer
-- above, which the run stores first (ADR-0065); a hosted run applies it at its start and deletes it
-- (`sync_hosted_votes`), as `promote-sync` does for the promote Worker's KV queue. `vote` is "up"
-- or "down"; `ts` is the Worker's clock, never the page's. `url` is not unique: a reader who
-- changes their mind queues both votes, and the run applies them in order. A row here is a human
-- action and the only thing a hosted run stamps `triaged_at` from.
-- docs/decisions/0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md
CREATE TABLE IF NOT EXISTS hosted_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    vote TEXT NOT NULL,
    ts TEXT NOT NULL
);

-- The tenant's reading record: one row for each time its reader opened one of its issue pages, which
-- the hosted Worker writes as it serves the page (workers/app/src/hosted_pages.js), and for each
-- time its AI tool was answered an issue by get_digest over MCP (tenant_reads.js
-- `recordMcpReading`, which keeps `visible_ms`, `clicks` and `layers` at their defaults). A page's row is updated when
-- the page reports back (workers/app/src/hosted_read.js, POST /api/read). `id` is a random value the
-- page carries in its <meta name="cyris-view">, so a report names its own row and no other.
-- `channel` is where the issue was read ('page' or 'mcp'). `issue_date`, `issue_period` and `issue_saved_at`
-- are copied from the issue's `digests` row as the page was served: a rerun overwrites that row's
-- `saved_at`, so a row that only pointed at it would lose which save the reader saw. `opened_at` and
-- `updated_at` are the Worker's clock (UTC ISO), never the page's. `visible_ms` is the time the
-- page was on screen with its reader not idle for five minutes; `clicks` is how many distinct
-- external links the reader opened from it, a count that holds no address. Both only grow: a report
-- resent keeps the larger value. `layers` is a JSON object, `{}` until the page reports one, keyed
-- by the digest's three layers (`stories`, `topics`, `glance`), each `{"reached": bool,
-- "finished": bool}`: shown at all, and read to its bottom. A flag set true stays true, as the
-- Worker keeps the union of its reports. A Worker writes at most 50 rows of channel 'page' for a
-- tenant in a UTC day (hosted_pages.js), and at most one row of channel 'mcp' for the same tenant,
-- issue and UTC day (tenant_reads.js). `copied_at` is when the daily copy to R2 took the row
-- (tenant_reads.js `takeReadings`), NULL until then; it is set before the copy is written, so in
-- normal running, and when the tick is run again, a row is copied once and a failed write loses it
-- rather than repeating it. A restore of a backup into a tenant brings back the `copied_at` the
-- backup held, so a row the backup took before it was marked is copied again. Only a hosted tenant's
-- object holds it.
CREATE TABLE IF NOT EXISTS reading_views (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    issue_date TEXT NOT NULL,
    issue_period TEXT NOT NULL,
    issue_saved_at TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    visible_ms INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    layers TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    copied_at TEXT
);

-- The tenant's issue mail: the subject, plain text and HTML a hosted run lays out for each issue it
-- makes, with the self-hosted mail's own code (`adapters/hosted.py` `keep_digest_mail`), keyed by the
-- issue's date and period. The hosted Worker reads the row of the issue the registry's run names once
-- that run is done and mails it to the tenant's readers (workers/app/src/hosted_issue_mail.js). It
-- has no column for a recipient, a sender or a header, so nothing the container writes can name
-- one: the Worker takes the recipients from the registry's members alone. A rerun of the issue
-- overwrites its row.
-- docs/decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md
CREATE TABLE IF NOT EXISTS digest_mails (
    date TEXT NOT NULL,
    period TEXT NOT NULL,
    subject TEXT NOT NULL,
    text TEXT NOT NULL,
    html TEXT NOT NULL,
    PRIMARY KEY (date, period)
);
