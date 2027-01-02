# Architecture

> Three questions this document answers: **who calls whom**, **how articles get in**, and
> **where each piece of data lives**. The last one is what breaks during a migration.
>
> Source of truth: `bootstrap.py` (who injects what), `service_layer/ports.py` (boundary
> contracts), `adapters/store/schema.sql` (what D1 holds), `workers/*/src/index.js` (ingestion).
>
> This document gives the shape of the system and the constraints the code cannot state. Where a
> value, a list or a route lives in code, it names the file or the symbol and stops there. Open
> work is tracked outside this repository, why each hard-to-reverse choice was made is in
> [`docs/decisions/`](decisions/), and what changed when is the git log.

## 1. Layers

```
entrypoints  →  service_layer  →  domain
     ↓               ↑
diagnostics       adapters   (implement the service layer's Protocols)
```

`bootstrap.build_deps()` is the only place the three meet. The core (`service_layer` + `domain`)
imports nothing from `adapters` — it names Protocols, and the composition root supplies bodies.

`diagnostics/` is off the pipeline entirely (§2), so deleting the package would cost its commands
and not one digest.

Pipeline: **Fetch → Store → Score → Process → Output**, orchestrated end to end by
`service_layer/run_digest.py`. The CLI parses arguments and calls it; it holds no logic of its own.

## 2. Wiring
<!-- covers: src/cyris/bootstrap.py, src/cyris/service_layer/ports.py, src/cyris/adapters/store/d1.py -->

```mermaid
flowchart TB
    EP["Entrypoints · cli.py · triage_server.py"]
    ROOT["Composition root · bootstrap.build_deps → Deps"]
    CORE["Core · service_layer + domain"]

    subgraph PORTS["Ports · Protocols in ports.py (real IO boundaries)"]
        P1["LLMClient"]
        P2["ArticleRepository"]
        P3["FetchSource"]
        P4["Embedder"]
        P5["TopicRepository"]
        P6["ArticlePages"]
    end

    ADP["Adapters · each port's implementations, and the direct injections"]
    EXT["External · LLM APIs · publisher feeds · Cloudflare · Discord · a local install's files"]

    EP --> ROOT
    ROOT -. inject .-> CORE
    CORE -->|Protocol| PORTS
    CORE -->|direct inject| ADP
    PORTS -. impl .-> ADP
    ADP --> EXT

    classDef port fill:#0F6E7A,stroke:#5AC3CC,color:#fff;
    class P1,P2,P3,P4,P5,P6 port;
```

Which adapter implements each port, and every direct injection, is the fields of `bootstrap.Deps`
and what `build_deps` puts in them. Every D1 store reaches its tables through one seam,
`D1Queryable` (`adapters/store/d1.py`), and `bootstrap.build_d1_client` picks the client: Cloudflare
D1 over REST, a local SQLite file, a hosted tenant's Durable Object, or the operator's route to one.

### Local filesystem: a local install's home, never a cloud deployment's
<!-- covers: src/cyris/config.py, src/cyris/adapters/store/local_d1.py, docker-compose.yml -->

A cloud deployment has no local disk and writes nothing locally; publishing and embedding touch no
disk ([ADR-0004](decisions/0004-publish-over-pages-rest-without-r2.md),
[ADR-0005](decisions/0005-no-vector-index-and-no-embedding-cache.md)). A local install keeps its
state in one SQLite file, a supported home and not a defect
([ADR-0025](decisions/0025-a-local-install-keeps-its-state-in-sqlite.md)). `[store] backend` picks
one of two homes, `d1` or `sqlite` ([ADR-0003](decisions/0003-one-home-per-backend.md)); `sqlite`
is every D1 table in that file, opened through `LocalD1Client`, so every store runs unchanged, and
only Cloudflare's own edges stay behind `StoreConfig.is_cloudflare`.

**One file is never opened from both a host process and a container**: a bind mount between them
corrupts it, so the path may not sit inside `agent-vault/`, which compose bind-mounts
(`tests/test_config.py` holds the refusal).

The `--output PATH` that `cyris run --dry-run` and `cyris regenerate` take writes a preview for a
person to open and nothing else; it is not a store and needs no place in §4.

### Two wiring strengths
<!-- covers: src/cyris/service_layer/ports.py, src/cyris/bootstrap.py -->

A boundary **via Protocol** (`ports.py`) is cheap to swap: a new implementation never touches the
core. A **direct injection** is every other `Deps` field: the core calls it directly, so a second
backend needs a Protocol first. `ports.py`'s rule: *only genuine IO boundaries get a Protocol;
single-implementation components are injected directly.*

Why spend has a different shape in each provider port is in `ports.py`'s module docstring; a hosted
tenant's run meters both, and Clef, in `adapters/hosted_spend.py`
([ADR-0038](decisions/0038-a-hosted-tenants-ai-spend-is-metered-in-the-registry.md)). It holds no
key for either: `build_deps` builds its Anthropic client and Workers AI embedder against its model
gateway, which adds the hosted Worker's key (`bootstrap.is_tenant_run`,
[ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)).

### `diagnostics/` — the tools that inspect the deployment
<!-- covers: src/cyris/diagnostics/** -->

`src/cyris/diagnostics/` holds the tools whose subject is the deployment rather than the digest.
`tests/test_core_imports.py` fails if `service_layer/` or `domain/` imports `cyris.adapters` or
`cyris.bootstrap` at runtime, and again if anything below `diagnostics/` imports it back. Why a
layer of its own: [ADR-0007](decisions/0007-diagnostics-is-its-own-layer.md).

One constraint shapes the store: **`ArticleRepository` is synchronous**, so `D1ArticleStore` uses a
blocking HTTP client ([ADR-0002](decisions/0002-article-repository-stays-synchronous.md)).

## 3. How a digest is made

### 3.1 Two ingestion paths
<!-- covers: workers/rss/**, workers/newsletter/**, src/cyris/adapters/fetch/**, src/cyris/service_layer/ingest.py, docker/crontab -->

```mermaid
flowchart LR
    subgraph RSSPATH["RSS · buffer"]
        FEEDS[("Publisher feeds")]
        WRSS["Worker: cyris-rss<br/>hourly cron"]
        DB1[("D1 articles<br/>retention from buffer entry")]
        FEEDS -->|fetch| WRSS
        WRSS -->|insert once by URL| DB1
    end

    subgraph MAILPATH["Email · queue"]
        SENDER[("Newsletter senders")]
        ROUTE["Cloudflare Email Routing<br/>needs your own domain"]
        WNL["Worker: cyris-newsletter<br/>email() handler"]
        KV[("KV nl:&lt;sha256&gt;")]
        SENDER --> ROUTE --> WNL
        WNL -->|PostalMime parse| KV
    end

    RUN["cyris run<br/>digest hours"]
    DB1 -->|"GET /articles?after&before"| RUN
    KV -->|GET /newsletters| RUN
    RUN -->|POST /ack · deletes| KV

    STORE[("D1 stored_articles")]
    RUN -->|"dedup by URL (newsletters: URL + subject)"| STORE

    classDef cloud fill:#1F4E63,stroke:#7FB6CC,color:#fff;
    classDef ext fill:#4A4A4A,stroke:#9E9E9E,color:#fff;
    class WRSS,DB1,WNL,KV,ROUTE,STORE cloud;
    class FEEDS,SENDER ext;
```

**RSS — a buffer, read idempotently.** `workers/rss` polls every feed hourly into D1 `articles`
once by URL, so re-seeing an entry is free, and drops an entry its feed dates past the
retention *before* the write: blogs ship months of history, which would otherwise reach the next
digest as new. `cyris` reads a window by when an entry *entered the buffer*
(`GET /articles?after=&before=`), not by the date its feed gave it, so an entry a feed lists late
still reaches the next run, and leaves out what it held of a feed the reader has since removed. **Each run's window must reach back past the previous run by more than
one poll's duration**, because a poll stamps its rows when it starts and a row can land after a run
has read past its stamp. **There is no ack**, so a crashed digest reads the window again
([ADR-0001](decisions/0001-rss-arrives-through-an-hourly-buffer.md)). The poll's rules are
`workers/rss/src/buffer.js`, and which links are buffered is `isWebUrl` in
`workers/rss/src/parse.js`, which `RssSource` mirrors (`is_web_url`). Each poll also records every
feed's outcome in `feed_health` (a body that is no feed fails its poll in both parsers), after the articles and never at their expense. `RssSource` (direct
polling) remains the no-Worker fallback and is correct only for slow feeds.

The onboarding wizard's vote cards (`bootstrap.build_onboarding_articles`) read this edge too,
through the edge `bootstrap.build_rss_source` picks for a run, so a card's URL is the URL the
first run reads: a vote lands on its row by URL, and a second parser would spell some URLs
differently.

**A hosted tenant buffers in its own Durable Object**, polled by the hosted Worker by
`workers/rss`'s own rules, because one shared buffer would hand each tenant's run every tenant's
rows ([ADR-0031](decisions/0031-a-hosted-tenants-rss-is-polled-by-the-hosted-worker.md)). The
hosted onboarding wizard has no votes step
([ADR-0097](decisions/0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md));
a vote it queued on a card from that buffer before then is still stored from the buffer by the run
before it applies the vote
([ADR-0065](decisions/0065-an-onboarding-vote-is-queued-on-a-buffered-article.md)).

**A local install buffers in its own store.** Without the Worker, `cyris ingest`
(`service_layer/ingest.py`) polls through `RssSource` every hour and saves what it gets, with no
LLM and no output, taking what a feed still holds up to `general.ingest_window_days` (8) back, the
Worker's own retention ([ADR-0071](decisions/0071-a-local-ingest-takes-what-a-feed-held-eight-days-back-as-an-optional-setting.md));
the run reads its window by `first_seen_at`, so an entry an earlier hour stored
reaches the digest after its feed has dropped it. The Worker needs Workers Paid, and a machine
that is already on loses nothing by polling from the cyris process. `docker/crontab` runs `ingest`
and `run --if-due` on one line so the digest reads what this hour's poll just stored, and a uv
install's `cyris triage-ui` starts the same line (§6). `ingest` does nothing where the Worker is
configured, and adds no state: its rows are ordinary rows of the article store.

**Email — a queue, drained with an ack.** Cloudflare Email Routing delivers to the `email()`
handler in `workers/newsletter`, which stores each message in KV under a key derived from its
sender, subject and date, so a re-delivered copy overwrites instead of duplicating. `cyris` pulls
with `GET /newsletters`, matches each message to a source, and then `POST /ack` **deletes** what it
processed. **The ack waits for the store:** `run_digest` calls `Deps.ack_newsletters` only after
`store.save` has stored the run's articles, or when the run found none, so a run whose save fails
deletes nothing and the next run reads the same issues again
([ADR-0083](decisions/0083-a-newsletter-issue-is-acked-only-after-its-article-is-stored.md)).
A mail forwarded as an attachment has its attached message quoted into the
body by `workers/newsletter/src/record.js`, so a run reads it as an inline forward. The message is a
`message/rfc822` part or, failing that, the first `application/octet-stream` part named `*.eml`; no
other attachment is read. A forward's article is titled by the quoted block's Subject line (labels in `keywords.json`'s `forwarded_subject_labels`) when it has a non-blank one, else by the outer subject. **No mail is filtered by its subject.** How a sender is matched, forwards from the
reader's own addresses, the source made for an unknown sender, how long unfiled mail stays queued
and the paging are `adapters/fetch/newsletter_worker_source.py` and
`workers/newsletter/src/index.js`; why an unknown sender becomes a source the reader keeps or stops
is [ADR-0050](decisions/0050-mail-from-an-unknown-sender-becomes-a-source-the-reader-keeps-or-stops.md).
A system sender's mail and a stopped source's mail are acked without ingesting, so they cannot pile
up; a stopped source's mail is gone for good.

**A hosted tenant's newsletters queue in its own Durable Object**, at a random address whose only
map to the tenant is the registry, given to the tenant when the registry creates it
([ADR-0101](decisions/0101-a-hosted-tenant-is-given-its-newsletter-address-when-the-registry-creates-it.md)),
because one KV queue would key two tenants' copies of an issue
alike and hand one tenant's run every tenant's mail
([ADR-0034](decisions/0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md)).

**No newsletter source takes a link that can name its reader**, a hosted tenant's or a self-hosted
one's, unless the self-hosted owner sets `newsletter.recipient_links`
([ADR-0073](decisions/0073-a-self-hosted-issue-takes-no-link-that-can-name-its-reader.md)).

**A preview must not drain a queue.** This edge and the vote sync consume rather than read, and
skipping the writes downstream does not undo an upstream delete, so `--dry-run` is decided in
`bootstrap.build_deps`, not inside `run_digest`
([ADR-0052](decisions/0052-a-preview-is-wired-not-to-drain-a-queue.md)). A rerun never pulls the
vote queue, whatever it was built with, because it replays a period that already ran and must not
consume clicks meant for the next one.

| | RSS | Email |
|---|---|---|
| Shape | buffer | queue |
| Read | idempotent time window | pull + ack |
| Crash mid-run | reread, nothing lost | unacked before the save, reread, nothing lost |
| Retention | from buffer entry, pruned by the Worker | until ACKed, after its articles are stored |
| Needs your own domain | no | **yes** — Email Routing cannot run on `*.workers.dev` |

Each newsletter issue also needs a canonical article link. That extraction is structural, not a
hostname allowlist, and has its own rule set — see
[the newsletter link section in CLAUDE.md](../CLAUDE.md) before touching
`adapters/fetch/newsletter.py`.

### 3.2 From articles to a digest
<!-- covers: src/cyris/service_layer/**, src/cyris/domain/**, src/cyris/adapters/clef.py, src/cyris/adapters/store/suppressions.py, src/cyris/adapters/store/digests.py, src/cyris/adapters/store/newsletter_dedup.py -->

`fetch_all_articles` merges every `FetchSource`, **deduplicating by URL — last source wins**. A
source that throws is logged and skipped; the run continues degraded rather than failing. The
store's `url` PRIMARY KEY is the second dedup: an article seen in a previous window is not
processed again. A newsletter issue is deduplicated by URL plus subject without changing the key
(`adapters/store/newsletter_dedup.py`), so the extractor's `Article.url` may repeat across issues
and the stored URL cannot.

The run cap, `[digest] max_articles_per_digest`, is applied once, at the pending load in
`run_digest`, never by a source: one that cut first would drop articles before the store saw them.
The RSS Worker read has a bound of its own, `WORKER_ROW_CEILING`
(`adapters/fetch/rss_worker_source.py`), a memory bound and not the run cap.

An issue is keyed by `(date, period)`, and a run stores its issue over any other with its key
(`adapters/store/digests.py`); how a tick and a manual run name the date and the period is
`service_layer/schedule.py`.

**On a `sqlite` store, one `cyris run` at a time.** A non-dry `cyris run` takes the digest-run
lock (`take_digest_run_lock` in `adapters/store/local_d1.py`, whose module docstring says why it is
taken there and not in the server). On `d1` none of this applies: the Worker decides when to start
a run (§5), and `Lifecycle.start` holds one `run` instance.

Each source carries a **lane**, which decides how much attention it gets:

| Lane | Treatment |
|---|---|
| `skim` | Batched headline extraction, aggressively discarded; the filter gives each article it keeps a topic. |
| `read` | Scored by the LLM, then every one summarized; the score orders them, and each is a pebble on the page. |
| `follow` | Passthrough: never scored or discarded, each a pebble on the page. |

Before the pipeline one optional filter runs. **Vote similarity** suppresses
candidates sitting close to a downvoted article. It runs over *every* candidate, not just scored
ones, because the scorer skips news. A candidate is flagged when its cosine to its nearest downvote
is an outlier among this run's candidates, so the cut is relative to the window and more votes do
not suppress more articles by themselves
([ADR-0017](decisions/0017-suppression-is-a-relative-outlier-with-a-reason-and-a-clock.md); the
constants are in `domain/similarity.py` and `domain/suppression.py`). A hold never stamps
`triaged_at` or rejects: the article stays pending, and a human action on it since ends the hold's
effect. That rule lives once, as the live-hold query in `adapters/store/suppressions.py`.

**A similarity failure is graded, and the digest always continues.** When the embedder fails, the
pass is skipped and the run publishes unfiltered, `ok` and not degraded. An HTTP 4xx that retrying
cannot fix is raised as `ports.EmbeddingRejectedError`, and the run then warns each configured
channel; a transient error is only recorded. The split is decided by the exception's type, never
by its message. The reason for the warning: on 2026-11-04 the Gemini key went invalid and downvotes
did nothing for 8 days unnoticed.

No vector is stored: each run embeds its seeds' and its candidates' titles with one embedder and
one model, so a vector of another length than the rest is a malformed answer from the provider. The
adapter refuses a batch whose rows disagree in length, or with the answer's `shape`, as an
embedding failure, so no vector of that batch is used. A length that differs between batches is
left out, not compared: the length is the one most of the run's vectors share, seeds and candidates
together, and the pass judges with the rest. The run summary's `vote_similarity_length_mismatch`
counts what it left out, with the lengths and the first few URLs; with no seed left the pass is
skipped. On 2026-12-02 one such vector ended a hosted run.

**Scoring and summarize run beside the filter.** Neither reads the filter's answer: scoring
starts after the holds and its scores are first read once the filter has answered, and summarize
reads the read lane alone. An item takes its score as those answers arrive, so the issue is the one
a sequential run makes from the same answers (`tests/test_run_overlap.py`).

After the holds a run reads each **teaser's page** (`adapters/fetch/article_page.py`) for this run
only; the page's text is never stored, and scoring, which started on the feed's text, never sees
it. A link with a `#fragment` is not read: it points into a page of many items, so the feed's text
stays. Which addresses it refuses, and why it resolves no name:
[ADR-0053](decisions/0053-a-teasers-page-read-does-not-resolve-names.md). A hosted tenant's run that
the Worker started with no internet of its own asks the Worker's page gateway for each page instead
(`workers/app/src/hosted_article_pages.js`), which holds every hop to a feed address's rules and
hands back the page's bytes; whether they are a page, and their charset, are still judged in the run
([ADR-0118](decisions/0118-a-hosted-runs-container-has-no-internet-of-its-own.md)).

**The pages are read beside the filter, and each article has one text for the run.**
`Deps.read_pages` starts reading the pages in the filter's order (`digest_pipeline.filter_order`)
on a thread with its own event loop, so a synchronous store call on the run's loop cannot time a
page out. The pipeline asks for an article's text where it first reads it: each filter batch waits
on its own articles, summarize on the read lane, and every step after the filter on the whole issue.
An article is settled once, by its page or by its feed text, and every reader gets that one
version, so the issue is the one `Deps.lengthen_articles` makes by reading every page before the
filter (`tests/test_run_digest.py`), which the run still does when `read_pages` is None. An article
an early pass rejected has no page read, since the issue shows nothing of it. A page's
download has its own timeout, and its extraction runs one page at a time under another. A wait
gives up only when no page anywhere in the run has finished for 60 seconds; every article not read
by then keeps its feed text, and the run summary counts them as `article_pages_gave_up`.

**Topic tracking** (`service_layer/tracking.py`) lists, in the issue's Tracking section, the
candidate titles within each tracked topic's threshold, with no LLM call. A topic set for another
embedding model than the run's is skipped, never judged, and its hits live only in the issue's
`DigestContent`. A candidate whose vector differs in length from the commonest one is left out
with a warning, and a topic whose description does, a second skip reason, is skipped alone.

**The filter assigns the topics** (`service_layer/filtering.py`, `domain/topics.py`, ADR-0023).
Every article the run keeps goes through the filter's batches, and each prompt numbers the topics
on offer, the recent list first, so a number names the same topic in every batch: the list only
grows at its end. That is what lets the Anthropic provider cache the filter's start. A run of two
batches or more with topics on offer at its start sends `LLMClient.complete` a `cache_prefix`, the
heading and opening topic lines of the user prompt, the same text in every batch; the Anthropic
adapter splits the user turn there in two text blocks, with a cache breakpoint ending the first
(the system prompt before it is cached with it), and every other provider ignores it. `usage.input_tokens`
stays all the input; `cache_write_tokens` and `cache_read_tokens` say how much of it the cache
wrote (1.25 times the input rate) and read (0.1 times), and `estimated_cost` bills them so
(`CACHE_*_INPUT_MULTIPLIER` in `domain/models.py`). **Assignment is
the LLM's alone**: it is handed no embedding candidates and no call merges topics after the last
batch, since both lost in the feasibility rounds (ADR-0023, *Known weakness*), which
`tests/test_topic_assignment_guard.py` holds. A topic name is made one line before it is stored or
offered, so a stored title cannot put a line that reads as an article into a later prompt. An
article with no answer is a topic of its own, which a later run may continue. A topic's tags go to
`topic_tags` and never to `article_tags`.

**A run may stand on an early pass** (`service_layer/prefilter.py`). `cyris prefilter` has the
filter judge what has arrived for a coming issue and keeps the verdicts alone, in
`early_verdicts`. That issue's run places those articles as the batch before its first and asks
only about the rest. It needs none of it: no pass, one it cannot read, or one taken under other
settings leaves the run judging every article, and is not degraded. Votes, holds and scoring stay
the run's. The self-hosted Worker starts the pass an hour before each issue (§5); a local install's
runs only when a person starts it, and a hosted tenant has none
([ADR-0121](decisions/0121-an-issues-articles-are-judged-an-hour-before-it.md)).

**There is no output cap**
([ADR-0023](decisions/0023-votes-go-on-topics-and-the-digest-has-three-layers.md)): every article
the run kept is in the issue and on the page, and only the intake cap above bounds an issue.

**The page draws three layers** (`layer_by_lane` in `domain/layers.py`, ADR-0023), decided by lane
and by member count in this issue alone, never by a score: every `read` or `follow` article is a
**pebble**, its own card; a topic's `skim` articles in this issue are **sand** at two or more, one
block whose members stay folded, and **water** at one, a row. Each item carries exactly one vote
group, and the vote sync turns its posts into one vote on the item's topic.

**The sand line** (`service_layer/sand_lines.py`) is one or two sentences of what happened, written
for each sand topic. A topic it leaves without a line keeps its first member's excerpt, and falling
back to it does not make the run degraded, since the stand-in is what the page showed before the
line was written.
A reply that will not parse raises `UnusableReplyError` from `complete_json`
(`service_layer/ports.py`) for every step that reads JSON, and the error names the cause. An
empty or malformed reply is asked for again, three calls at most. One the provider reports as cut
off at the output limit or as refused is not, since the same prompt gives the same result. Every
adapter reports a cut-off reply (a Workers AI reply in the flat `response` shape carries no
finish reason and reports none); only the Anthropic adapter reports a refusal. Only after that does a step fall back.

**The vote order** (`[digest] rank_by_preference`) scores each item as its topic, from the topic's
own decayed votes and its entity tags' (`domain/topic_rank.py`, `service_layer/topic_order.py`,
ADR-0023). It rejects nothing and stamps no `triaged_at`: it changes only where an item stands. A
failed read of the topic store costs the order, never the run. Which topics the filter is offered
is the recent list (`recent_topic_list`,
[ADR-0026](decisions/0026-an-upvote-slows-a-topics-decay-under-a-ceiling.md)). With
`digest.preference_source = "clef"`, Clef scores the kept items instead (`adapters/clef.py`,
`service_layer/vote_order.py`); one failed question drops the whole Clef order back to the topic
order, because a half-Clef order would mix two scales.

A publishing run saves the URLs it fed the pipeline to `digest_inputs`, which is what
`cyris regenerate` reruns from; why a rerun publishes only the newest issue:
[ADR-0014](decisions/0014-regeneration-records-urls-and-publishes-only-the-newest-issue.md).
`cyris run --dry-run --output PATH` is the silent preview of a period: it sends nothing, writes no
`usage_log` row and changes no table but `digest_runs`.

Output is the HTML digest and its raw companion page on Cloudflare Pages, then a notification to
Discord and, when a recipient is set, by mail. **A lost notification does not fail the run**;
`run_summary` records each channel's outcome. A hosted run sends no notification itself: it lays
its issue's mail out with the same code, without the run's cost, and stores it in the tenant's own
database, and the hosted Worker mails it to the tenant's members once the run is recorded done,
once for each issue (ADR-0099), to a tenant the Flagship flag `issue-mail` is on for
(`receivesIssueMail`, ADR-0126; with no flag, no binding or an answer that cannot be read, no tenant is
mailed, and nothing retries it); the container holds nothing that sends and names no recipient
([ADR-0081](decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md)). Each such mail carries the
member's own one-click unsubscribe link, and a member who used it is not mailed
([ADR-0125](decisions/0125-a-hosted-issue-mails-unsubscribe-token-rides-in-a-url-and-only-turns-the-mail-off.md)). **An issue whose publish failed is not digested
again**: every non-dry run first publishes each stored issue the site lacks, which is also how a
restored hosted tenant gets back the older pages its export left out (ADR-0066). A run stores its
issue and its `digest_inputs` row before it changes any article's state, so a run killed between
the two leaves its articles pending and a later run digests them again: an article may repeat, but
none is lost accepted with no issue. The Worker's catch-up decides from `digest_runs` whether to
run, and a catch-up run whose issue is already saved finishes it rather than making it again
(*The schedule and its catch-up*, below). A local install's tick skips a slot whose issue is
already stored (`entrypoints/cli.py`), so there the next period's run takes those articles. An issue whose
stored content no longer validates is skipped and named, and the rest still go. A failed run alerts
the channels the reader configured; a hosted tenant's run also tells the operator, with the raw
error the reader is not shown
([ADR-0035](decisions/0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md)).

Votes cast on the published digest go to the promote Worker's KV and are drained at each digest
run, which is what turns a click into a `triaged_at` stamp; a local install applies each vote as
it is cast ([ADR-0044](decisions/0044-a-local-install-takes-votes.md)). The promote Worker refuses a
vote whose `url` is not an http, https or `newsletter:` URL, and a sync that still finds an entry it
cannot read applies the rest, logs why and acknowledges that entry by its `url`
(`sync_promotions`), so one bad entry cannot stop later votes. Each vote is its own KV key
(`promote:<sha256(url)>:<ts>-<random>`), the list returns it as `key`, and the ack names the
keys it consumed (`{urls, keys}`, an unreadable entry with a `url` included), so a vote cast
while a sync ran stays queued for the next one; an older client sends `urls` only and the Worker
then deletes everything under each url. A vote on a grouped item
posts once for every URL in the group, so rows stamped at one instant may be one judgment.
**`record_votes` writes each verdict and its stamp in one statement**, because a run landing
between a verdict and its stamp would replace the verdict, and the stamp would then freeze the
wrong state as a human decision; every human-verdict writer goes through it.

A run whose scoring, filter or summarize step went on without the LLM's answer is *degraded*
(`is_degraded_run` in `domain/models.py`), and its notification, page and mail say so.
A hosted run whose tenant's AI allowance is spent or 0 is not: the issue stores why
(`DigestContent.ai_paused`) and says the allowance did it, on every re-render too.

## 4. Data residency
<!-- covers: src/cyris/adapters/store/schema.sql, src/cyris/adapters/store/hosted_schema.sql, src/cyris/adapters/store/migrations.py, src/cyris/adapters/store/migrations.json, workers/app/src/tenant_migrations.js, workers/app/src/tenant_buffer.js, workers/app/src/tenant_registry.js, workers/app/src/hosted_audit.js, workers/app/src/hosted_container.js, workers/app/src/hosted_reading_export.js, workers/app/src/tenant_reads.js, workers/app/src/hosted_oauth.js, workers/app/src/hosted_flags.js, scripts/r2_backup_lifecycle.sh, scripts/pull_hosted_backup.py -->

Every persistent datum has one home. **Do not introduce a new place for state without adding it
here**: scattering data across new homes to finish a feature is the failure this section exists to
prevent. It covers state the pipeline keeps — anything a later run or a reader depends on — and not
a diagnostic command's output, which is the shell's to land. `tests/test_local_writes.py` holds the
set of files allowed to touch local disk, so a new local writer fails it before it can become a
home nobody added.

**The SQL tables are their own record.** What each table holds is in the file that creates it:

- `src/cyris/adapters/store/schema.sql`: every D1 table. The same tables are a `sqlite` install's
  file (§2) and a hosted tenant's Durable Object
  ([ADR-0028](decisions/0028-one-sqlite-durable-object-per-hosted-tenant.md)).
- `src/cyris/adapters/store/hosted_schema.sql`: the tables only a hosted tenant's object holds,
  its pages, RSS buffer, votes, newsletter queue, reading record (`reading_views`; it lives and
  dies with the tenant, and apart from the tenant's own backup only the de-identified daily copy below leaves it,
  [ADR-0077](decisions/0077-a-hosted-tenant-keeps-a-record-of-how-its-reader-reads.md)) and issue
  mail (`digest_mails`, which the run writes and the hosted Worker mails to the tenants the flag `issue-mail` names,
  [ADR-0081](decisions/0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md)).
- `src/cyris/adapters/store/migrations.json`: the versioned steps that change a table that already
  exists (§6), which `migrations.py` applies at every boot and a hosted tenant's object as it wakes
  (`workers/app/src/tenant_migrations.js`,
  [ADR-0063](decisions/0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md)).

The RSS buffer's table is created by `workers/rss` itself, and the hosted operator's registry has
its own schema, `REGISTRY_SCHEMA` in `workers/app/src/tenant_registry.js`
([ADR-0030](decisions/0030-the-operator-registry-is-one-sqlite-durable-object.md)). The
operator's audit log is a table of that registry, `audit_log`, created by `AUDIT_SCHEMA` in
`workers/app/src/hosted_audit.js`: one row for each operator request that reached tenant data,
written before the route acts, kept `AUDIT_KEPT_DAYS` days and exported with the registry in the
daily backup; no route changes a row, and `/query` reaches only a tenant's own object
([ADR-0056](decisions/0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)).
Workers Logs below is not that record. The registry's `sign_up` row is the operator's sign-up cap,
and `sign_up_denied` each address the operator revoked, which may not sign itself up again until
it is invited again or removed; a reader's own deletion adds none
([ADR-0111](decisions/0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md)). The
registry's `test_accounts` marks each test reader the Worker made, with its tenant once one signs in,
and outlives that tenant's deletion
([ADR-0128](decisions/0128-the-operator-is-handed-a-test-readers-sign-in-link.md)). A tenant that table
names takes no place under the cap, is in no dashboard figure, is not ticked or mailed its issues,
and the tick deletes it after a day
([ADR-0129](decisions/0129-a-test-tenant-is-left-out-of-the-counts-and-the-schedule-and-expires.md)). Each issue's mail has a delivery row in the registry's
`issue_mails`, claimed before the first send, which holds no address and outlives the tenant's
deletion
([ADR-0099](decisions/0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)).
Each tenant's MCP token is a row of the registry's
`mcp_tokens`, the token's SHA-256 and whether it manages sources (ADR-0076) alone: the token itself is in no table, log or export, and the
tenant's deletion removes the row
([ADR-0067](decisions/0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)).
Each Google or Claude account a reader signs in with is a row of the registry's `identities`: the
provider, its subject (the provider's `sub`) and the address that bound it, by a mailed link or from a
session's settings page, never the address the provider names. It goes when the reader unlinks it on
the settings page, or when that address's member row goes, at a revoke or the tenant's deletion
([ADR-0103](decisions/0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md)). A
Google row is exported with the registry and goes with the tenant when its deletion is done, after the
grace period. A Claude row is the exception on both counts, by the owner's decision of 2026-12-17: the
registry's daily export leaves it out, and it is deleted at once when the reader confirms a deletion,
which cancelling does not undo; Claude is not bound while a deletion is pending
(`SHORT_RETENTION` in `workers/app/src/hosted_identity.js`,
[ADR-0105](decisions/0105-a-hosted-reader-may-also-sign-in-with-claude.md)). Each reader's row in
the registry's `members` holds the UTC date of its last sign-in, `last_sign_in_on`, null until one:
every path that opens a session writes it (`#openSession`) and nothing else does, and
`GET /hosted/inactive` (`hosted.sh inactive`) lists the readers past the privacy policy's
`inactive_months` and those within `inactive_reminder_days` of it, mailing and deleting no one. The same row holds
`issue_mail_off_at`, when the reader turned the issue mail off from the mail's own unsubscribe link, null while it is
on: it is in the registry because the tenant's own database is one its container can write, a revoke deletes it
with the row, and the link's token, an HMAC under the registry's `vote_key`, is stored nowhere
([ADR-0125](decisions/0125-a-hosted-issue-mails-unsubscribe-token-rides-in-a-url-and-only-turns-the-mail-off.md)). The
article store and the RSS buffer share one database on purpose, with different lifecycles
([ADR-0012](decisions/0012-the-app-deploys-from-the-repo-root.md)).

A hosted tenant's `stored_articles` keeps a row for good but not its text: the hourly poll that
prunes the buffer also empties `content` of every row no human acted on once it is older than
`content_kept_days` (`clearArchivedContent`, `workers/app/src/tenant_buffer.js`; the numbers are
`workers/app/src/hosted_legal.json`'s, ADR-0066). Every other column is kept. A run reads at most `digest_window_hours`
back, and that setting's maximum (168 hours, `config.py`) is far inside `content_kept_days`, so a run
never meets an emptied row.
A self-hosted D1 or a local install does not do this: nothing there prunes content.

**The homes that are not a SQL table:**

- **KV**: the promote Worker's vote queue and the newsletter Worker's mail queue, both transient
  and drained by the runs. A hosted tenant has neither, and a local install has no vote queue.
  The hosted Worker's `OAUTH_KV` holds what `@cloudflare/workers-oauth-provider` keeps for OAuth to
  `/mcp` (`workers/app/src/hosted_oauth.js`): consent handles and codes (ten minutes), access
  tokens (an hour) and grants with their refresh tokens (90 days from each refresh), each
  expiring by its KV TTL; no copy of a client's metadata document is kept. Tokens, codes and secrets
  are kept as hashes; a grant's user is a random value, and its tenant and connection stamp are
  encrypted under its token, so it holds no address. No backup or export reads it. A tenant's
  deletion leaves its grants to expire: the deletion removes the tenant's stamp from the registry's
  `connection_stamps`, which every request and refresh with a grant is held to, so they open nothing
  ([ADR-0084](decisions/0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md),
  [ADR-0088](decisions/0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md)). It also holds
  one record per client registered at `/oauth/register`: the metadata the client sent, its
  registration date, and a confidential client's secret as a hash, written before any reader is
  involved, so it names no reader. Each expires 180 days after it was written, and the first
  successful token request past half that writes it again for 180 days more
  ([ADR-0085](decisions/0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md)).
- **R2 `<backup bucket>`**: the hosted daily export of every tenant not deleted and of the
  registry, the copy of a hosted tenant's data that outlives its object
  ([ADR-0045](decisions/0045-the-hosted-backup-is-r2-only.md)). A tenant's export carries the
  rendered pages of its last `exported_issue_days` of issues only, every `digests` row, and
  its RSS buffer's table with none of its rows. A restored tenant's first run renders the older
  pages again from those rows, and its next poll refills the buffer
  ([ADR-0066](decisions/0066-the-hosted-export-leaves-out-what-can-be-rebuilt-and-retention-lives-in-one-file.md)).
  How long it is kept, `backup_days`, is the bucket's lifecycle rule, which
  `scripts/r2_backup_lifecycle.sh` sets.
- **R2 `<reading bucket>`**: the hosted daily copy of readings, apart from the backup and kept
  with no expiry, de-identified so that no object can be traced to a tenant; what a row carries and
  how a row is copied once are `workers/app/src/hosted_reading_export.js` and
  `docs/hosted-tenants.md` §11.6.
- **The operator's own machine**: the second copy of R2 `<backup bucket>`, outside the
  Cloudflare account (ADR-0066), pulled daily by `scripts/pull_hosted_backup.py`, whose docstring
  and `docs/hosted-tenants.md` §11.5 give the rotation. Two constraints hold whatever the
  rotation: no set outlives R2's own `backup_days`, even when a run fails, and the disk encrypts
  it at rest, which the script checks before it writes, with no snapshot keeping a deleted set.
- **A hosted tenant object's own keys** (`TenantDb`, `workers/app/src/tenant_db.js`), not its SQL and
  in no export: that the tenant was erased (ADR-0059), and a reader's start of their first issue
  until its run is queued.
- **A hosted run object's storage** (`TenantContainer`, `workers/app/src/hosted_container.js`):
  the keys recording how a start's run ended, not its SQL (ADR-0032, ADR-0035).
- **A lock file** beside a local install's SQLite file: the digest-run lock (§3.2), whose state is
  the kernel's lock and not the file's contents.
- **AI Gateway's log**, only while the hosted Worker names a gateway: each Messages call's tenant id,
  model, tokens and cost, and no prompt or answer
  ([ADR-0078](decisions/0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md)).
- **Workers Logs**: the container's stdout for 7 days, an operational window and not a record; a
  run's durable summary is its `digest_runs` row.
- **Published pages**: a Pages project, uploaded from memory, whose file list is the
  `pages_manifest` table; a hosted tenant's are rows of its own object's `hosted_pages`, keyed by
  file name and served at the reader site's URLs (§6), and a local install's are files under
  `agent-vault/html/`.
- **Hosted feature flags**, on Cloudflare Flagship: each flag's value and the rules that choose who
  gets it (tenant ids, everyone), held in the Flagship app the operator creates in
  the dashboard, bound as `FLAGS` when the deploy has the app's id, and in no export or backup of
  ours. The Worker sends it only a tenant id, so it
  holds no reader's data; a deleted tenant's id stays in a rule that names it until the operator takes it out. A flag is asked where its
  feature is used: `run-no-internet` as a run starts, `mcp-forwarding-setup` on `/mcp` and the consent
  page, and `issue-mail` when a done run's issue is to be mailed and when the wizard's first-issue answer
  says whether a mail will come. Only
  `workers/app/src/hosted_flags.js` reads it, and without the app every flag is off, so no issue is mailed
  ([ADR-0109](decisions/0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)).
- **The marketing website**: `website/` in its own Pages project, `cyris-site`, and the launch film
  in R2 `musingfox-media`, outside the pipeline (§6).

## 5. Configuration: four grades
<!-- covers: src/cyris/config.py, src/cyris/settings_fields.json -->

Every setting belongs to exactly one grade. Mixing them is what makes a deployment un-portable.
What each of these choices costs to host is `docs/hosting-and-cost.md`.

| Grade | Home | Changing it costs | Who sets it |
|---|---|---|---|
| **A · Baked defaults** | code | a release | nobody at runtime |
| **B · Deployment identity** | `cyris.toml`; the environment (`CYRIS_<TABLE>_<KEY>`) fills a key the file leaves absent or empty | an env change or a redeploy | the deploy flow |
| **C · Secrets** | environment / `.env` / Worker secrets | an env change | the operator, once |
| **D · Runtime-mutable** | **D1 `settings`**, or the same table in a `sqlite` install's file | a write, effective next run (the type size and the theme: within a minute) | the reader, in the UI |

### Where each grade is listed
<!-- covers: src/cyris/config.py, workers/app/src/index.js, workers/app/src/router.js, src/cyris/settings_fields.json, .env.example, src/cyris/diagnostics/config_show.py, src/cyris/diagnostics/doctor.py -->

No table here lists the settings; each grade's own home is the list.

- **A**: a constant in code with a `# grade A: <reason>` comment above it (`// grade A:` in a
  Worker). A tuned constant without one is not graded. The hosted Worker's export and archive
  retention numbers (`backup_days`, `exported_issue_days`, `content_kept_days`,
  `content_clear_batch`) are the exception: they are keys of `workers/app/src/hosted_legal.json`, each with its reason in the
  file's `_comment`, beside the periods the privacy policy states. Changing one is an edit of that
  file and a redeploy, and no module holds a constant of its own for one. The local copies' counts,
  `local_daily_copies` and `local_weekly_copies`, are keys of the same file, read by
  `scripts/pull_hosted_backup.py` at its next run, with no redeploy
  ([ADR-0066](decisions/0066-the-hosted-export-leaves-out-what-can-be-rebuilt-and-retention-lives-in-one-file.md)).
  The hosted tenant's caps on the seeds and the three snippet lengths are `max_values` in
  `workers/app/src/hosted_settings_policy.json`, with their reason in its `_comment`
  ([ADR-0069](decisions/0069-a-hosted-tenants-seed-count-and-snippet-lengths-have-an-upper-bound.md)).
  A number a binding takes in a wrangler file carries `# grade A:` there: `wrangler.hosted.toml`'s
  cron, container count and region, and the MCP endpoint's call limit (ADR-0067).
- **B**: `B_GRADE_ENV_VARS`, `LOCAL_B_GRADE_ENV_VARS` and `HOSTED_B_GRADE_ENV_VARS` in
  `src/cyris/config.py`; a name only a Worker reads carries `// grade B:` beside it
  (`workers/app/src/router.js`). A name both read is graded once, in the Python list: the hosted
  Worker's two hosts, `CYRIS_STORE_HOSTED_READER_HOST` (the readers' sign-in and every link a
  tenant is sent) and `CYRIS_STORE_HOSTED_OPERATOR_HOST` (the operator's routes, `cyris --tenant`
  and `scripts/hosted.sh`), are in `HOSTED_B_GRADE_ENV_VARS`, and are set on the Worker beside the
  custom-domain routes that attach them
  ([ADR-0033](decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md)). Neither stands in
  for the other. The reader host is a var of `wrangler.hosted.toml`. The operator host
  and the two R2 buckets are the owner's, so that file holds only placeholders
  for them, which `tests/test_hosted_config.py` holds
  ([ADR-0087](decisions/0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)):
  their home is the `production` environment's secrets for the release workflow, under the same
  names, and `.env.hosted` keeps only the operator host, which `scripts/hosted.sh` calls. Each deploy renders the route and the buckets
  into a gitignored `wrangler.hosted.deploy.toml` with `scripts/render-hosted-config.sh`, and
  passes the operator host and the deployed commit (`CYRIS_HOSTED_GIT_SHA`, which
  `/hosted/build` answers, ADR-0119) with wrangler's `--var`. The Flagship app's id is
  one more, optional: the render makes the template's commented `[[flagship]]` block the `FLAGS`
  binding only when it is set (ADR-0109).
- **C**: `SECRETS` in `workers/app/src/index.js` and `.env.example`, which
  `tests/test_deploy_inputs.py` holds in step. Which bearers share one value, why the promote Worker takes
  one per route, and why a published one is rotated:
  [ADR-0072](decisions/0072-a-published-promote-token-is-rotated.md). The hosted
  Worker's secrets stay in that Worker, and a tenant's run container is handed none of them: the
  model keys and the AI Gateway token its model gateway adds to a run's calls are `MODEL_SECRETS` in
  `workers/app/src/hosted_model.js`, which `scripts/hosted.sh secrets` sets, as it sets the Google
  sign-in's client, `GOOGLE_SECRETS` in `workers/app/src/hosted_login.js`
  ([ADR-0103](decisions/0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md)),
  and the Claude sign-in's, `CLAUDE_SECRETS` beside it
  ([ADR-0105](decisions/0105-a-hosted-reader-may-also-sign-in-with-claude.md)), and the email
  sign-in form's Turnstile pair, `LOGIN_TURNSTILE_SECRETS` beside them (its site key is public, its
  secret grade C; both set, the form draws the widget and `POST /login` verifies the token before it
  issues a link, and either missing leaves every page as it was). The Claude button is drawn to everyone while both secrets are set; the Flagship flag that
  once gated it is deleted (§4,
  [ADR-0109](decisions/0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)).
  The Flagship app's id, `CYRIS_HOSTED_FLAGSHIP_APP_ID`, is an owner value as the buckets' names are
  (grade B, [ADR-0087](decisions/0087-the-code-stays-public-under-the-agpl-and-operations-move-to-a-private-repo.md)),
  rendered into the binding by `scripts/render-hosted-config.sh` and never committed.
  `tests/test_hosted_config.py` holds that `hostedContainerEnv` names none of `SECRETS`, spreads
  nothing and reads no value of the Worker's env but the reader host
  ([ADR-0055](decisions/0055-a-hosted-runs-model-keys-stay-in-the-worker.md)).
- **D**: `src/cyris/settings_fields.json`, from which every grade-D key list and the settings page
  derive.

`cyris config show` prints every setting's effective value and where it came from
(`diagnostics/config_show.py`); judging them is `cyris doctor`'s job (`diagnostics/doctor.py`).

### Provider defaults, and why these values
<!-- covers: src/cyris/provider_defaults.json, src/cyris/reasoning_effort_defaults.json -->

`src/cyris/provider_defaults.json` holds what a provider runs with when the config names a
provider but no model, and the embedding model each provider defaults to.
`src/cyris/reasoning_effort_defaults.json` holds each provider's default reasoning level, and the
thinking budgets a Gemini 2.5 model takes instead of a level. The files hold values; the reasons
are here, so that changing a number means reading why it is that number.

**`workers_ai` defaults to `@cf/openai/gpt-oss-120b`, not `llama-3.3-70b`.** The main reason is
output cost: gpt-oss is about 3x cheaper on output (68,182 against 204,805 neurons per M output
tokens). Its 128k context against llama's 24k was the other reason, while one call clustered a
whole window's news; the filter's prompt no longer grows with the window, because its batches and
its list of recent topics are capped (grade A in `service_layer/filtering.py` and
`domain/topics.py`).

**`anthropic` defaults to `claude-haiku-5-5`, `gemini` to `gemini-3.5-flash-lite` and `openai` to
`gpt-6-luna` (2026-11-12).** Each is the provider's cheapest current tier, which is what
summarising and classifying news takes: the Anthropic models page describes Haiku 5.5 as "For
high-volume, latency-sensitive tasks such as classification, extraction, and routing", and
production already runs it; the OpenAI models page calls Luna "Our most efficient model for
focused, high-volume tasks" and its deprecations page lists no retirement for it. Both were chosen
from the docs, not from the Lm evaluation ([`docs/milestones/digest-by-topic-and-area.md`](https://github.com/musingfox/cyris/blob/d5101627c2e2fc36c06adea8cc83c1c78ecc26c6/docs/milestones/digest-by-topic-and-area.md)), which has not
run; its MVP found `gpt-6-luna` writing paragraphs too fragmented unless the prompt sets a target
size. The Gemini pages say `gemini-2.5-flash` shuts down on
2026-12-01 with `gemini-3.5-flash-lite` as its replacement, which has no shutdown date;
`gemini-3.1-flash-lite` was passed over because it shuts down on 2027-05-07, inside six months.

**`ai_gateway` defaults to `google/gemini-3.8-flash`.** It was the model production ran through
`gemini`, under the name the gateway catalog gives it, so switching providers changed the path and
not the model. It was in the catalog when measured on 2026-09-21: the gateway answered 402 for a
missing key, where a model it lacks answers 404.

**`openai` defaults to `low` reasoning effort and the `workers_ai` client is fixed at `low`; the
other providers send none.** Every cyris call is
extract-and-summarise rather than a problem to solve, so reasoning is overhead. On Workers AI,
leaving it unbounded was not merely wasteful: gpt-oss-120b spent a whole output budget thinking
and returned an empty message. `gemini`, `ai_gateway` and `anthropic` send nothing, which is what
they did before the setting existed.

**There is no per-model cutoff.** Suppression is relative to each run's window, so no number is
measured per embedding model
([ADR-0017](decisions/0017-suppression-is-a-relative-outlier-with-a-reason-and-a-clock.md)).

### Where a Preview's settings live
<!-- covers: wrangler.toml -->

A Preview of `cyris-app` (`[previews]` in `wrangler.toml`, such as `staging`, reached as
[ADR-0021](decisions/0021-previews-answer-only-on-a-preview-only-custom-domain.md) records)
inherits none of production's Worker secrets or `[vars]`
([Configuration](https://developers.cloudflare.com/workers/previews/configuration/)). Its grade-B
and grade-C values are that Preview's own secrets, which every later deployment of the same
Preview keeps; a plain variable passed with `--var` lasts only the deployment it came with.

Its sign-in is among them. The Worker's JWT check runs on a Preview as on production
([ADR-0015](decisions/0015-cloudflare-access-is-the-only-sign-in-and-the-worker-checks-its-jwt.md)),
so a Preview needs its own `CYRIS_ACCESS_TEAM_DOMAIN` and `CYRIS_ACCESS_AUD`, and the Access
application needs `*.<host>` among its destinations; without them it answers `403` on every
protected path. These two may hold production's values when one Access application covers both:
they name who signs in, not where a write lands, so the next rule does not forbid them.

Cloudflare's Previews Base is a second store. Its secrets are copied into every Preview when that
Preview is created, a branch-named one included, and a later Base change reaches only Previews
created after it.

**A Preview is never given production's values.** That rules out four kinds:

* production's `CYRIS_STORE_DATABASE_ID`;
* production's Pages project (`CYRIS_PROMOTE_PAGES_PROJECT`, `DIGEST_ORIGIN`);
* production's promote, newsletter or rss Worker URLs, or the bearers that open them;
* production's Discord webhook or mail addresses in the `settings` of the D1 the Preview reads.

**The Previews Base is never filled by importing production's settings**, which the dashboard
offers as one step, because every Preview created after it would start with them.

The failure would be silent, because every write lands somewhere real. Suppose a staging
`POST /run` reads production's D1:

* It takes the window's pending articles, so production's own run for that window finds them
  stored and no longer pending, and ends `no_pending` or publishes a thinner issue.
* It stores its own `digests` row for the issue and publishes its pages to production's Pages
  project.
* It writes an `ok` row to `digest_runs`, which the catch-up (*The schedule and its catch-up*,
  below) reads as the period done, so a production run lost that hour is not retried.
* With production's Worker URLs it drains and acknowledges production's vote and newsletter
  queues, which hand over each item once.
* With production's notification targets, the production reader gets a digest that is not
  theirs.

A Preview's durable state takes a place in §4 like any other.

### Where grade D lives
<!-- covers: src/cyris/settings_fields.json, src/cyris/settings_starting_values.json, settings.example.toml, src/cyris/bootstrap.py -->

D1 `settings` is a key/value table of dotted paths into `AppConfig`, JSON-encoded.
`bootstrap.load_effective_config` is the **single seam** every entrypoint resolves through. Why
each backend has exactly one home, with nothing overlaid:
[ADR-0003](decisions/0003-one-home-per-backend.md). The rules:

- **One home per backend.** A `d1` deployment reads grade D from D1 `settings` alone and its
  sources from D1 `sources` alone; a `sqlite` install reads the same two tables in its own file.
  Nothing is overlaid, the environment supplies no grade-D value, and no grade-D value lives in
  code. The exceptions are the keys `settings_fields.json` marks `"optional": true`
  (`OPTIONAL_SETTINGS` in `config.py`): an absent one runs on its field's own default, a value
  the home could store ([ADR-0018](decisions/0018-reasoning-effort-is-an-optional-grade-d-key.md),
  [ADR-0071](decisions/0071-a-local-ingest-takes-what-a-feed-held-eight-days-back-as-an-optional-setting.md)).
- **Starting values are written once, never read.** `src/cyris/settings_starting_values.json`
  holds a starting value for each required key no wizard step asks for by name, equal to
  `settings.example.toml`'s (`tests/test_settings_starting_values.py`). The wizard writes them into
  the home; no loader, run or command reads the file, so a key still missing on a running
  deployment stops the run ([ADR-0025](decisions/0025-a-local-install-keeps-its-state-in-sqlite.md)).
- **A missing key is an error, where it is read,** except an optional one. Every
  command that does work stops before any work and names every missing key. The load itself never
  raises on completeness, so the commands that fill an empty store still start.
- **A D1 read error propagates.** Nothing falls back to the file.
- **One key list.** `src/cyris/settings_fields.json` names every key with its `/settings` field,
  and every key list and the page derive from it (`tests/test_settings_fields.py` holds the page
  to it). One validator checks a key for the page, `cyris settings push` and the loader alike.
- **An edition locks a key.** Every write route refuses a change to a locked key, before any probe
  or store call ([ADR-0047](decisions/0047-a-route-refuses-a-change-to-a-locked-key.md)), and the
  hosted Worker answers the same contract over a tenant's own object
  ([ADR-0043](decisions/0043-one-settings-page-an-edition-locks-a-key.md)).

Two keys are also read outside a run, and there a missing or invalid row, or any failed read, means
the default rather than an error — a page view is not a run and must never fail on a setting. The
app Worker reads `digest.type_scale` to size every page it serves (1 by default). `interface.theme`,
the reader's palette ([ADR-0114](decisions/0114-the-reader-picks-a-theme-kept-with-the-settings-and-cached-per-browser.md)),
is answered by `GET /api/vote` (`TriageServer` locally, `workers/app/src/theme.js` on the app
Worker) and by `GET /api/settings`, and marked on a hosted tenant's page as `data-theme-saved`
(`workers/app/src/hosted_site.js`); "system" by default.

`cyris sources push` replaces the `sources` table with the file, except the reader's decisions: a
row that holds a newsletter source's review stays
([ADR-0050](decisions/0050-mail-from-an-unknown-sender-becomes-a-source-the-reader-keeps-or-stops.md)).
A file that names two sources alike is refused before D1 is touched; the config loader still accepts it.

### The schedule and its catch-up
<!-- covers: workers/app/src/schedule.js, src/cyris/service_layer/schedule.py, workers/app/test/schedule_cases.json, wrangler.toml -->

The tick is an hourly Workers Cron Trigger (the repo-root `wrangler.toml`) running
`cyris run --if-due`. **The Worker asks the schedule first and wakes the container only on a
digest hour**, because every other tick would cost a container wake for nothing. The two answers
are one function written twice, `workers/app/src/schedule.js` and `service_layer/schedule.py`,
held together by `workers/app/test/schedule_cases.json`, which the vitest suite and
`tests/test_schedule_gate.py` both run. When the Worker cannot read the schedule it starts the
container anyway: a woken container costs one idle tick, a skipped digest hour costs an issue
([ADR-0054](decisions/0054-the-worker-decides-the-tick-and-a-failed-read-never-starts-a-catch-up.md)).

**The tick an hour before a digest hour starts an early pass** for that hour's issue
(`cyris prefilter`, §3.2) on its own container instance, `prefilter`, so a pass still going at the
digest hour cannot hold the `run` instance the issue starts on. A digest hour and a catch-up come
first: the tick that starts either starts no early pass, and that issue is judged whole
([ADR-0121](decisions/0121-an-issues-articles-are-judged-an-hour-before-it.md)).

**A tick off the hour catches up a recent digest hour whose run never finished** (`planTick`,
`CATCH_UP_HOURS`), because Cloudflare sometimes replaces the `run` container's Durable Object
mid-run and the replacement kills it: 3 of 14 production issues in one week were lost that way.
A catch-up whose read of the schedule or of `digest_runs` fails starts nothing, unlike a digest
hour, because a missed catch-up loses nothing the lost run had not already lost (ADR-0054). A local
install's unconditional tick makes the same catch-up in `cyris run --if-due` itself, and cannot
recover a feed's entries that dropped while the machine slept (`docs/install-local.md`).

**A digest hour never replaces an earlier hour's issue** (`issuePeriod`, `issue_period`). Its issue
takes the schedule's period, or the one after the last that date holds, whichever is later, so a reader who
moves their hour to later the same day gets another issue beside the first
([ADR-0131](decisions/0131-a-publish-hour-moved-to-later-the-same-day-makes-another-issue.md)). The
Worker names the period of a hosted run, a catch-up and an early pass; `cyris run --if-due` names
it on a Cloudflare digest hour and on a local install.

**A catch-up whose issue is already saved finishes it, and makes it again only when none is**
([ADR-0089](decisions/0089-a-catch-up-finishes-an-issue-a-cut-run-saved.md)). A run cut after its
save has no `ok` row, but its articles may already be accepted. Made again, the issue would hold
only what arrived since and replace the saved one. The app Worker's catch-up, and a hosted run
queued with origin `catch-up` (`CATCH_UP` in `run_queue.js`) or queued again in place of a lost
one (`retry_of`, set by `expireLeases`; any origin), start the container with
`CYRIS_RUN_CATCH_UP`, which the entrypoint passes as `cyris run --catch-up`. That run marks the saved
issue's listed URLs accepted and leaves every other input as it is. It publishes the issue with its
raw page rebuilt from `digest_inputs`, notifies again, and records `ok`, with no LLM call
(`run_digest._finish_saved_issue`). It skips the republish and the vote sync, which the next run
does. Every other run, `POST /run` and a manual `cyris run` included, makes its issue again. A
local install's `--if-due` tick never passes the flag: it skips an hour whose issue is stored. The
app Worker retries no run that died; only its catch-up starts one again.

Votes therefore sync at the digest runs and their catch-ups only, not hourly. **Hour granularity is
the contract, not a rounding**: the write surface refuses `08:30` rather than firing at 08:00 and
leaving the reader to work out why.

Credentials never live in `cyris.toml`. Each config model injects its own from the environment in a
`model_validator`, so what the settings page reports as *configured* is what a run would actually
find.

## 6. Deployment, and how it fails
<!-- covers: wrangler.toml, wrangler.hosted.toml, .github/workflows/**, docker/entrypoint.sh, workers/app/src/index.js, workers/app/src/hosted.js, src/cyris/entrypoints/**, src/cyris/adapters/output/publish.py, src/cyris/adapters/output/pages_deploy.py, src/cyris/adapters/store/migrations.py, scripts/prune_archive.py, scripts/backfill_pages_manifest.py -->

```
Cloudflare
├── Worker: rss        → D1 articles
├── Worker: newsletter → KV
├── Worker: promote    → KV
├── Worker: app        → Container ─┬─ hourly cron  →  CYRIS_ROLE=run  (one pass, then exits)
│                                 ├─ an hour before an issue  →  CYRIS_ROLE=prefilter  (its early pass, then exits)
│     <your custom domain>         └─ any request  →  CYRIS_ROLE=ui   (/settings, /onboarding, /labels, /interest when on; sleeps when idle)
│     Preview: staging → its own container application and Durable Object namespace; no cron
├── D1: every table in src/cyris/adapters/store/schema.sql (§4)
├── Pages: cyris-digest, and cyris-site (website/, outside the pipeline)
└── Workers Logs: the container's stdout, 7 days
```

**The release image is built by CI, not by a workstation.** `.github/workflows/release-image.yml`
builds and pushes it, and `.github/workflows/deploy.yml` deploys it through a config derived from
the fork-neutral `wrangler.toml` (`docs/spec/wrangler-toml-stays-fork-neutral.md`). A person starts
the release; merging to `main` deploys nothing
([ADR-0094](decisions/0094-a-release-is-dispatched-by-hand.md)). A deploy
names the digest the release recorded in its `image/<short-sha>` git tag and never reads
`:release`, which the registry has answered stale after a push. Going back is a reference to an
image already in the registry, never a rebuild of the old commit
(`docs/spec/revert-carries-the-image.md`; the procedure is `docs/operations.md` *Going back*).
Which image production runs, production answers itself at `/api/build`, which
`cyris doctor --deployment <url>` reads.

**The `staging` Preview builds its image from the checkout, with the commit rendered in.** The
tracked `wrangler.toml` cannot carry the commit, because it would name the wrong one from the next
commit on, so a deploy renders a gitignored copy that passes it (`tests/test_preview_config.py`
keeps it out of the tracked file); the steps are `docs/operations.md`, *Deploying the `staging`
Preview*.

**The container's stdout is the only log, and it is kept for seven days.** `[observability]` in
`wrangler.toml` sends it to Workers Logs; without that block a finished run's output exists
nowhere. `run_digest` emits one `run_summary` JSON line per run on every path, the exception one
included, so "what happened last night" is one query rather than an inference. Its timings
(`service_layer/stage_clock.py`, `adapters/llm_timing.py`) let a run's seconds be read against the run
role's inactivity limit (`RUN_INACTIVITY_TIMEOUT_MS`, `workers/app/src/index.js`), stage by stage; stages run side by side, so their seconds add up to more than `wall_seconds`, and
`stage_waits` is what the wall paid: `stage_seconds.lengthen` is how long the pages took to read,
and `stage_waits.lengthen` how long the filter waited on them. A longer retention
can read this stream later without changing what writes it. Every hosted tenant's line names its
tenant, since all of them share one stream (ADR-0035). The `run` role prints one `egress_probe`
line before every tick because placement moves between runs: from 2026-09-08 every Gemini call
from the Container was refused by location while the same key answered from the Worker, and this
line is how a later run shows `[containers.constraints]` held. A hosted run started with no internet
of its own prints none: its model calls leave from the Worker (ADR-0118).

**Publishing is Pages direct upload over REST, and every deploy is a full snapshot**
(`adapters/output/pages_deploy.py`, [ADR-0004](decisions/0004-publish-over-pages-rest-without-r2.md)).
Whether a digest counts as published is `_page_is_live`, or for a publishing rerun `page_serves`.

- **The time budget.** The whole publish starts no Pages request whose defined worst case could run
  past its budget, inside the `run` instance's inactivity timeout; `tests/test_publish.py` pins
  that arithmetic against `workers/app/src/index.js` (`adapters/output/publish.py` holds the
  budgets).
- **A wrong or empty manifest cannot wipe the site.** An empty `pages_manifest` against a project
  that already has deployments and no `pages_deploy_receipt` stops the publish, and a wrong one is
  caught by comparing it with the live archive index. An unreadable index fails closed. A
  deliberate prune goes through `scripts/prune_archive.py` (docs/operations.md).
- **Recovery reads the live site.** The live `index.html` lists every digest, so fetching each
  page and re-running `asset_hash` rebuilds path → hash exactly; that is what
  `scripts/backfill_pages_manifest.py` does. Losing the site itself is not self-healing:
  `deploy_manifest` raises rather than deploying a truncated archive.

**A first boot creates its own tables, and a versioned step changes the ones that already exist.**
Every statement in `schema.sql` is `CREATE ... IF NOT EXISTS`, so a new table reaches an existing
deployment on its next boot and a column does not: a column reaches it only as a step in
`adapters/store/migrations.json`. **`schema.sql` must not index a column a step adds**, since it runs
first ([ADR-0016](decisions/0016-version-table-schema-migrations.md) gives the rules). A hosted
tenant's object applies the same steps as it wakes, before any entry reads it, so the hosted
Worker never meets an older shape than its own
([ADR-0063](decisions/0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md)). A first boot
then stops every run, naming what is missing, until the settings and a source are in the store
(§5).

**The image carries four roles, and `CYRIS_ROLE` picks one** (`docker/entrypoint.sh`): `run`
makes one pass and exits, so the instance stops billing without waiting for a sleep timer, and its
inactivity timeout is only a cap on a hung run; `prefilter` makes an issue's early pass and exits
the same way; `ui` serves the container's pages; the default is
the scheduler loop of a `docker compose` install. **Anything that becomes PID 1 in this image must
handle SIGTERM**, because Linux drops signals PID 1 has no handler for and the platform stops an
instance with one SIGTERM; `tests/test_entrypoint.py` and `tests/test_cli_sigterm.py` hold it.

**Cloudflare Access is the only sign-in** of every self-hosted deployment and of the hosted
operator; the Worker checks the Access JWT itself and answers `403` before a byte reaches the
container
([ADR-0015](decisions/0015-cloudflare-access-is-the-only-sign-in-and-the-worker-checks-its-jwt.md)).
Previews answer only on a custom domain attached for Preview traffic, each Preview with its own
Access secrets (*Where a Preview's settings live*, §5;
[ADR-0021](decisions/0021-previews-answer-only-on-a-preview-only-custom-domain.md)).
`wrangler.toml` ships with `workers_dev = true` and no `routes`, so a clone deploys unmodified.

**Hosted mode is a separate Worker, deployed by its own release input.** `wrangler.hosted.toml`
deploys `cyris-hosted` (`workers/app/src/hosted.js`), its own file and not an environment of
`wrangler.toml`; `tests/test_hosted_config.py` holds the two apart. Only the release's `hosted`
job, dispatched with that input, deploys it, and it then asks the operator host's `/hosted/build`
for the commit it runs (ADR-0095, ADR-0119). It is
a template with placeholders for the owner's values, which each deploy renders (§5, ADR-0087). Each
tenant has a SQLite Durable Object for its tables and one for its run container (ADR-0028), and the
operator's registry is one more (§4, ADR-0030). A reader's tenant is made at their first sign-in,
from an address the operator invited with no tenant: a random id, its database set up for
onboarding, and no run while it has no source
([ADR-0064](decisions/0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)). **Hosted
sign-up is capped, not invite-only**: while the operator's sign-up cap, a row of the registry set by
`POST /hosted/sign-up?cap=N` and never a §5 grade, is above the count of tenants not deleted, test
readers' aside (ADR-0129), an address on no list that asks at `/login` is mailed a link marked a self sign-up, and its first
sign-in makes its tenant the same way, the cap checked again then; 0 or unset closes sign-up, and
the operator's invitations ignore it
([ADR-0111](decisions/0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md)). The landing page's form is a second way to ask, answering the same whatever the address and falling back to the waitlist when there is no room
([ADR-0112](decisions/0112-the-landing-form-signs-a-visitor-up-while-there-is-room.md)). **The registry, never a tenant's own `settings`, is
the truth for who is active and when each tenant runs**, because a tenant's run container can
rewrite its own `settings` (ADR-0032). Every hosted run waits in the registry's run queue, which
names its period and date when it is queued (ADR-0032). The Worker answers on two custom domains and
no `workers.dev` hostname, and matches the host before the path (`workers/app/src/hosted_hosts.js`,
ADR-0033): the operator host, wholly behind Access, serves `/hosted/` alone, and the reader host
serves everything else; a path no route on its host matches, `/hosted/` on the reader host included,
and every path on any other host, is a 404. The Worker has separate doors, each with its own
credential, and none opens another: the operator's routes take the Access JWT of an identity
`CYRIS_HOSTED_OPERATORS` names (ADR-0037); the reader site takes a mailed-link session, for the
one reader a tenant has, and a settings write also the form token its page was served with
(ADR-0033, ADR-0060), a session that Continue with Google or Claude opens too once a mailed link has bound that
account to the reader's address (ADR-0103, ADR-0105); the routes below marked "no cookie" or "no session" each take the one
credential they name (ADR-0039, ADR-0061, ADR-0067, ADR-0068, ADR-0076, ADR-0084, ADR-0085); and the help page,
the privacy policy, the terms and the waitlist signup take none. **The reader site is at the reader host's root, and no URL names a
tenant**: the tenant is the one the session names (ADR-0029). A path of a page's shape is the
site's, and every other path is one of the Worker's routes or the 404:

```
/                          the session's tenant's latest issue; with none yet, 302 to /onboarding;
                           with no session, 302 to /login
/issues                    its archive (stored as /index.html)
/<YYYYMMDD>-<n>            one issue: n is the period's fixed number, 1 to 4 (ADR-0131)
/<YYYYMMDD>-<n>-raw        its raw page; rows stay /<YYYY-MM-DD>-<period>[-raw].html
/favicon.svg               the site's icon
/settings · /api/settings* · /api/sources* · /api/topics · /api/account/* · /api/inbox · /static/*
                           the shared settings page and its JSON and files (ADR-0043); the
                           hosted page's Inbox and Account categories are its alone: the
                           tenant's newsletter address and waiting mail (ADR-0062), the account
                           (ADR-0061) with the tenant's MCP token (ADR-0067) and, with the
                           Google client set, /api/account/google{,/link,/unlink}, the Google
                           account the session's address signs in with (ADR-0103), and with the
                           Claude client set, /api/account/claude{,/link,/unlink}, its Claude
                           account (ADR-0105); /settings
                           sends a tenant with no source to /onboarding; the fonts,
                           /static/fonts/*.woff2, and the Google button's G,
                           /static/google-g{,-light}.png, need no session
/onboarding · /api/onboarding/* · POST /run?period=&date=
                           the shared onboarding wizard, without notify and model, its JSON, and
                           its start of the first issue, queued in the registry (ADR-0064)
/tour?step=&from=          the tour's demo issue, the same for every tenant but its catalog, built
                           by scripts/build_shared_settings.py into tour.build.json; no token, and
                           it may fetch only /static/i18n/ (ADR-0093); its files are /static/*
/tour/settings?step=&from= the tour's demo settings page, chapter 2's, built the same way from the
                           settings page with TriageServer's answers over invented data; the
                           Worker adds Gmail's invented verification mail as its own mailView
                           reads it (ADR-0098) and the reader's own newsletter address, as
                           /api/inbox reads it, in place of the demo's (ADR-0100); no token, the
                           same policy, every write refused in the page
POST /api/vote             a page's vote, by its vote token, no cookie (ADR-0039)
POST /api/read             an issue page's reading report, by the vote token in its body, no cookie;
                           raises the `reading_views` row the page's own `cyris-view` names
                           (visible time and clicks the larger, layers the union)
POST /mcp                  the tenant's issues and a search of their articles, and for a marked token
                           its sources, for the reader's own AI tool, by the tenant's MCP token, no
                           cookie; stateless Streamable HTTP; an issue answered leaves a
                           `reading_views` row, a search none (ADR-0067, ADR-0076, ADR-0077,
                           ADR-0086); the same by an OAuth grant's token (ADR-0084); and, while
                           the `mcp-forwarding-setup` flag is on for the tenant, a marked token's
                           newsletter address and forwarding steps (ADR-0124)
/authorize · /oauth/token · POST /oauth/register · /.well-known/oauth-authorization-server
/.well-known/oauth-protected-resource[/mcp]
                           OAuth for /mcp, only with the `OAUTH_KV` binding, else the 404: the
                           consent page, to a live session of an active tenant, and the library's
                           token and registration endpoints and discovery documents; /authorize,
                           /oauth/token and /oauth/register limited per client address (ADR-0084,
                           ADR-0085)
/account/confirm · POST /account/{delete,export}
                           a mailed account link, no session needed (ADR-0061)
POST /account/cancel       the end of a pending deletion, from the page that shows it
/login* · /logout · /help · /privacy · /terms · POST /waitlist
                           the sign-in, by mailed link or, with the Google client set,
                           /login/google, its callback, which also binds an account a
                           settings page sent to Google to that session's address, and the
                           confirm that links an account to a link's address (ADR-0103), and
                           the same under /login/claude with the Claude client set, where
                           /login/claude/stopped is the page a callback that stopped before its
                           code was exchanged redirects to (ADR-0105); with the Turnstile pair
                           set, the email form's widget and the verification `POST /login`
                           makes before it mails a link; /login says so while sign-up is full
                           and links the landing page's waitlist (ADR-0111); POST /waitlist,
                           behind its own widget, signs the visitor up while sign-up has room
                           and joins the waitlist otherwise (ADR-0112); the help and legal
                           pages (their site bar in the session's or `Accept-Language`'s
                           language, with Archive, Settings and Sign out for a live
                           session) and the waitlist
```

A page asked for with no session sends the reader to `/login?next=<page>`, and the sign-in returns
there; any `next` that is not a page of the site returns to `/` (ADR-0060). `/authorize` counts as
one only while the Worker has OAuth, and its request waits in a cookie of its own, never in the
mailed link (ADR-0084). While a tenant's reader
has its deletion pending, every page above is the one page that cancels it, every settings route
answers 409, and the tenant is neither polled nor run and takes no mail or vote; the hourly tick
deletes it, as the operator's deletion does, once its grace period is up (ADR-0061). A page answers
`Cache-Control: no-store`, since one URL serves every tenant's reader. The run
links these URLs (`ReaderSiteLinks` in `adapters/output/hosted_pages.py`, the URL builder
`HtmlDigestWriter` and the mail take as `links`), and `tests/test_hosted_config.py` holds the two
sides to one shape. A run container holds no credential, no model key or
Cloudflare token among them: it reaches its own tenant's object, the operator's alert webhook, its
spend ledger and its model and embedder only through gateways its run object binds to that tenant
(ADR-0028, ADR-0035, ADR-0038, ADR-0055). Where the Flagship flag `run-no-internet` is on for its
tenant, the run object also binds a page gateway (`workers/app/src/hosted_article_pages.js`) and
starts the container with no internet of its own, so these gateways are all it reaches; with the flag
off it reaches article pages and the egress probe's address directly
([ADR-0118](decisions/0118-a-hosted-runs-container-has-no-internet-of-its-own.md)). The model gateway (`workers/app/src/hosted_model.js`)
sends each call to Anthropic's or Cloudflare's own API with the Worker's key, for the policy's model
alone, follows no redirect, and answers every call 402 when the tenant's month was already spent as
the run started; a run is not started without the model's key. When the operator names an AI Gateway,
a Messages call goes through it, with the key stored there, and its token takes the key's place
([ADR-0078](decisions/0078-a-hosted-messages-call-can-go-through-the-operators-ai-gateway.md)). When
the policy names Gemini, the gateway answers Gemini's `generateContent` in place of Messages and sends
it only through that AI Gateway, whose stored key calls Google; with no gateway named no run starts
([ADR-0123](decisions/0123-a-hosted-runs-model-can-be-switched-to-gemini-through-the-ai-gateway.md)). The operator reaches one tenant with
`cyris --tenant <id>` (ADR-0036). What the Worker refuses, and the procedure, are
`docs/hosted-tenants.md`.

**The local server checks Host and Origin.** Every request to `cyris triage-ui` passes
`_refuse_foreign_requests` (`entrypoints/triage_server.py`) ahead of all routes: a Host that names
neither a loopback name nor the address given to `--host` is refused on any method, which stops DNS
rebinding, and a write from another site's page is refused. **This is no sign-in**: it stops
another page in the reader's browser, and anything that can open a socket to the port and send its
own headers still gets in. Behind the app Worker the check is off, because
`CYRIS_BEHIND_APP_WORKER` says so and only the Worker's code sets it; a deployment that sets
nothing keeps the check. The Worker takes it over: the self-hosted app Worker refuses a write (any method
but GET, HEAD and OPTIONS) to a protected path whose `Origin` or `Sec-Fetch-Site` names another
site (`crossSite` in `workers/app/src/cross_site.js`, which `router.js` and the hosted Worker share,
ADR-0040 D5), so a request
with neither, such as curl with a service token, still passes.

**A local server stands in for the Worker.** Where no app Worker is in front, `cyris triage-ui`
serves the archive, takes `POST /run` and `/api/vote` with the Worker's answers
(`workers/app/test/vote_cases.json`), and on a `sqlite` store runs the hourly tick
(`_tick_on_the_hour` in `entrypoints/cli.py`). The tick is one `sh -c` line of `ingest`,
`run --if-due` and `promote-sync`, not a thread waiting on each step, because a server stopped
between the poll and the digest would otherwise lose that hour's issue; stopping the server stops
no step, only the ticks to come.

**The reader-facing surfaces share one hostname, split by path.** The Worker proxies
`DIGEST_ORIGIN` for anything not on the protected list; why the digest stays static is
[ADR-0010](decisions/0010-the-digest-stays-static-behind-the-app-worker.md), and why the Pages
origin may sit behind Access with a service token is
[ADR-0051](decisions/0051-the-pages-origin-may-sit-behind-access-with-a-service-token.md). The
proxied request never carries the reader's Access JWT or cookie.

```
/                         digest index  ─┐ public unless CYRIS_PRIVATE_ARCHIVE is "true"
/2026-08-30-evening.html  one digest    ─┘ (then the same check): the Worker proxies Pages
/triage*                                   404
/settings · /onboarding · /labels          Access JWT, else 403 JSON
/interest · /login · /api/* · /static/*
POST /run?period=[&date=]                  same lock; the Worker starts the `run` role
                                           itself (a date: today or yesterday)
```

The interest map is off for now (`INTEREST_MAP_ENABLED` in `adapters/output/html_digest.py`, and
its twin in `workers/app/src/hosted_pages.js` for the hosted Worker): the container answers
`/interest` with 404, no archive links it, the hosted Worker answers `/interest` as a path no
route serves, and a hosted run deletes the page an earlier run wrote. Turned back on, the interest map at
`/interest` needs sign-in whatever `CYRIS_PRIVATE_ARCHIVE` is, because it
shows the reader's own votes and the holds they set, and it is a container page, never a Pages
asset, so `<project>.pages.dev` has no copy of it.

`/settings` and `/onboarding` are two views of one deployment's state: an empty `sources` table is
the waiting-for-onboarding state, so `/settings` sends such a deployment to the guided setup; the
routes are `entrypoints/triage_server.py`'s, and the first issue's key is `first_issue_key` in
`service_layer/schedule.py`. Votes go through the Worker's same-origin `POST /api/vote`, which
attaches the promote Worker's vote bearer server-side, so no page carries it
([ADR-0072](decisions/0072-a-published-promote-token-is-rotated.md)). How the reader's
type size reaches every page:
[ADR-0013](decisions/0013-reader-type-size-is-injected-by-the-worker.md); how the reader's theme does:
[ADR-0114](decisions/0114-the-reader-picks-a-theme-kept-with-the-settings-and-cached-per-browser.md).

**The marketing website is a second Pages project, outside the pipeline.** `website/` is published
to `cyris-site` by hand and shares nothing with the digest project, because either publisher would
replace the other's files in a shared project. The launch film is served from R2, not the
repository, because a Pages deploy is a full snapshot of `website/` and an untracked file there
would vanish on the next deploy from a checkout without it.

## 8. Where the core never changes

Across local, container, and cloud, `service_layer/` and `domain/` are untouched. Every difference
lives in `adapters/` and in `bootstrap.build_deps()`. That is the payoff of the Protocol +
composition-root design, and the reason the D1 store landed without a single line changing in the
pipeline. The exception is an optional `Deps` callable that `run_digest` calls, its IO in
`adapters/` and None leaving the run unchanged: each such field of `bootstrap.Deps` carries an
`# optional callable:` comment, and a new one takes the same comment. One of them does no IO:
`issue_path`, the path a hosted tenant's digest link takes (`/<YYYYMMDD>-<n>`, ADR-0029), which an
edition's composition root decides, as it decides the link's host.
