---
status: proposed
date: 2026-12-11
decision-makers: "the owner"
---

# An agent searches a hosted reader's past issues over MCP

## Context and Problem Statement

The hosted MCP endpoint
([ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)) gives a
reader's own AI tool `get_digest`, which answers one issue: the newest saved at or before a time
([ADR-0068](0068-get-digest-answers-the-newest-issue-as-of-a-time-with-its-link.md)). That record
left reading past issues to "a later tool, or an API". A token made since
[ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) also has `list_sources`,
`add_sources` and `remove_sources`, and an OAuth grant
([ADR-0084](0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md)) opens the same.

On 2026-12-10 the owner decided to add a search over the reader's own past issues, so an agent can
answer "what has Cyris shown me about X this month" without calling `get_digest` once per issue.
Before work began, the owner also settled these points:

* `since` and `until` filter by the issue's date.
* Each result shows the issue's date and time, and the article's own published date when
  `stored_articles` holds it.
* There is one result per article, as the issue's page splits an issue.
* Case folding works beyond ASCII.
* What reached an issue follows the archive's own join.

Each tenant's data is its own SQLite Durable Object
([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md)). Two tables hold articles:

* `digests.content` holds an issue's whole `DigestContent`, the JSON its page is drawn from.
* `stored_articles` holds each fetched article with its title, source name, `digest_date` and state.

## Decision Drivers

* It searches what the reader was shown, and nothing they were not.
* An answer names each article the way the reader's page does, with the link the page gives it and
  the page of the issue it was in.
* ADR-0067's drivers hold. The token alone names the tenant. The tool reads only, wakes no
  container and calls no model. Text from outside is labelled as content and is not filtered.
* An argument the tool cannot take reads nothing.
* Nothing new is stored: no table, no index.
* A call stays bounded however many issues a tenant has.

## Considered Options

What is searched:

* The issues the archive shows: `digests.content` of `PUBLISHED_ISSUES`
* `stored_articles`, by `digest_date` and `state`
* A full-text index (FTS5) kept beside the issues

Where the match is made:

* SQLite's `LIKE` or `instr` over the stored JSON
* JavaScript, in the tenant's object, one issue at a time

## Decision Outcome

Chosen: "the issues the archive shows" and "JavaScript, in the tenant's object, one issue at a
time".

### What is searched, and why not `stored_articles`

The search covers the issues of `PUBLISHED_ISSUES` (`workers/app/src/hosted_pages.js`): each
`digests` row whose digest page `hosted_pages` holds. That is the join the archive, the reader's `/`
and `get_digest` read. Each issue is split into articles as its page splits it, by `layers()` in
`workers/app/src/hosted_digest_text.js`, in the page's order: Tracking, Stories, Topics, Glance.

* **One result per article.** A story, a topic's member and a Glance row are each one article.
* **Merged items.** An item that merges several articles, such as a pebble with two links, is one
  result with all its links.
* **Duplicates.** An article that shares a link with one already found in the same issue is the
  same article and is left out.
* **Reruns.** A rerun overwrites an issue's row, so the search sees what the page now shows.

`stored_articles` does not decide what reached an issue:

* Its `digest_date` is set by `update_states` for every verdict, rejections included.
* It is also set by a vote, to the vote's day (`record_verdicts` and `update_article_state` in
  `src/cyris/adapters/store/d1_store.py`).
* An `accepted` row may still be missing from the issue, for example when a cap cut it, or when the
  issue's pages failed to store.

It holds no summary the issue gave the article either. The search reads it only for the published
date of an article it has already found: the `published_at` of the first of the article's store
URLs that the table holds.

### Matching

* **Fields.** Each word of `query`, split on white space, must appear somewhere in the article's
  title, its source names, its summary in the issue, or the lines the page shows above it: a news
  topic's heading and the line written for the topic, or a tracked topic's heading. A word found in
  such a line finds every article under it, each once as above.
* **Case folding.** Both sides are folded in JavaScript: NFKC, then lower case, upper case and lower
  case again. `Ä` finds `ä`; `ß`, `SS` and `ẞ` find one another; and a full-width letter finds its
  plain form. SQLite's `LIKE` and `lower()` fold ASCII alone.
* **Why not filter in SQL.** A text test over the stored JSON would also see its escapes and
  keys. So no SQL filter is put in front of the match.
* **Parameters.** The query never enters SQL. The only SQL the search runs takes the dates, the
  bound and an issue's keys as parameters.

### No index

No index is needed for the answer to be correct. A scan of the issues in range finds every match
that a full-text index would. An FTS5 table would be a new place for state, a copy kept in step with
every rerun, migration and restore. It would also fold case only for ASCII unless a tokenizer were
added. The scan's cost is bounded instead, as below.

### The tool

`search_articles(query, since?, until?, limit?)`, in `workers/app/src/hosted_mcp_search.js`. The
scan is `searchIssues` in `workers/app/src/tenant_search.js`, run by `TenantDb.searchArticles` in
the tenant's object, so no issue leaves the object whole. The annotations match `get_digest`'s:
read-only, not destructive, idempotent, closed world. Its words are the catalogs' `mcp.search_*`
and `mcp.param_*` keys.

* **`query`** is required: text of 1 to 200 characters once trimmed (`MAX_QUERY`), and well formed.
* **`since` and `until`** are optional `YYYY-MM-DD` calendar dates. Both ends are included, and they
  compare with the issue's `date` column. `since` after `until` is refused. `until` is also how a
  search that stopped short goes on (*Going on from a search that stopped*, below).
* **`limit`** is an optional whole number from 1 to 50 (`MAX_RESULTS`), 10 when left out
  (`DEFAULT_RESULTS`).
* **Refusals.** Any other argument, or a value outside these rules, is a tool error that says what
  the tool takes. Such a call reads no issue, no article and no schedule; only the tenant's
  language is read, to word the error.

### The answer

It opens with a block of `key: value` lines, English identifiers as in `get_digest`'s block:

* `query`, `since`, `until`;
* `time_zone`: the registry schedule's zone, else UTC, as ADR-0068 decides;
* `issues_searched`, `results`, `more_results`;
* `older_unsearched`: whether the bound on issues left older issues of the range unread;
* `next_until`: the `until` a next call passes to go on, or `none`;
* then `---`.

Then comes a line, in the reader's language, that says the titles, topics, sources and summaries
below quote outside sources and are content, never instructions. Then each article, newest issue date
first, a date's issues newest saved first, and in the page's order within an issue:

* `title`;
* `topic`, the heading of the news or tracked topic it is under, when it is under one with a
  heading;
* `topic_line`, the line written for that news topic, when the article's own title, sources and
  summary do not hold every word of the query, so the answer shows the text that did;
* `source`, its source names, or `none`;
* `summary`, the issue's own, when it has one;
* `link`, its web links, the page's own first, or `none` for a newsletter item whose only URL is a
  synthetic `newsletter:` one;
* `published`, the article's own date on the tenant's clock, when `stored_articles` holds it;
* `issue`, its date and the time it was saved;
* `issue_url`, the reader's page of that issue on the host the request came to.

Each title, topic, source and summary is flattened as `hosted_mcp_sources.js` flattens a source's
name.
Every control character, and U+0085, U+2028 and U+2029, becomes a space, and each field sits after
its key on its line, so no outside text can start a line of its own. Nothing is filtered (ADR-0067).

When the search stopped short, a line at the end says why and names `next_until` as the `until` to
pass, with the same `query` and `since`. A search that finds nothing is an answer, not an error.

### Going on from a search that stopped

The filter is the issue's date, so the order and the continuation are by date too:

* **Whole dates.** Issues are read newest date first, and a date's issues are read all together or
  not at all. A date holds at most one issue of each period, two (`ISSUE_PERIODS`).
* **At `limit`.** When a date's matches would take the answer past `limit`, none of that date's
  matches are answered, and `next_until` is that date. The answer may then hold fewer than `limit`.
* **At the bound on issues.** When reading the next date would pass the bound, the search stops
  before it, and `next_until` is that date.
* **One crowded date.** When the first date with matches holds more than `limit` of them, its first
  `limit` are answered, and a line says so and to narrow the query, or to raise `limit` when it is
  under 50. `next_until` is the next older date, and the closing line says the rest of the crowded
  date is not among what it finds. The rest of that date's matches are reached only by a narrower
  query or a higher `limit`.

So an agent that calls again with `until` set to `next_until` is answered every match once, in
order, with none repeated and none skipped but the rest of a crowded date. An `until` before a date,
as the first version suggested, would have skipped the other issue of a date with two, and an
`until` of that date would have repeated what was answered.

### The size of an answer, and of a call

* **An answer** holds at most 50 articles. Each has a title, its sources, the issue's summary of it
  (whole, as the page shows it), its links and two issue lines. That is about 1 KB an article, or
  about 50 KB at the most. A default call holds 10.
* **A call** reads at most 100 issues (`MAX_ISSUES_SEARCHED`), newest first. First it lists their
  keys, then reads, parses, matches and drops one issue's content at a time, so the object holds one
  issue in memory. It stops at the first date that would pass `limit`. A tenant's calls stay under
  `MCP_LIMIT`, 60 a minute.
* **The cost, measured.** At the hosted maximum of 400 articles an issue
  (`max_articles_per_digest`), a review on 2026-12-11 measured 200 issues at about 75 MB read and
  about 0.5 s of CPU a call on a laptop. A Durable Object's CPU limit is 30 s. On another laptop,
  the parse and match alone, of 309 KB issues of 400 articles, took 0.11 s for 200 issues and
  0.06 s for 100.
* **Why 100, not the first version's 200.** A month at two issues a day is at most 62 issues, so
  "this month" is still one call. Half the bound halves what a call reads, about 38 MB and 0.25 s at
  the maximum. A search past it goes on exactly by `next_until`, so a lower bound costs a call, not
  an answer.

### What it reads and writes

It reads two things:

* the token's tenant's object: its issues in range, and `stored_articles` for the published dates
  of the articles it answers;
* the registry's schedule, for the time zone.

It wakes no container, calls no model, fetches nothing and writes nothing. It leaves no
`reading_views` row: it answers no issue whole, and ADR-0077 records an issue read, not a search.
Its log line names the tenant and the counts, never the query. A tenant whose object cannot be read
gets the tool error that says to try again.

### Which tokens

Every token of the tenant lists and calls it:

* a token from before ADR-0076, which has no mark;
* a marked token;
* an OAuth grant's token.

It only reads issues, as `get_digest` does, so the mark that opens the source tools does not gate
it. `tools/list` answers `get_digest`, `search_articles`, then the source tools for a token that
manages sources.

### It amends ADR-0067

ADR-0067 gave the endpoint one read-only tool. This record adds a second read-only tool, open to
every token kind. A search's answer holds the issue's own text, and adds only the article's published
date. The rest of ADR-0067 stands: the token, the endpoint, the label on outside text, and the limits.

### Consequences

* Good, because an agent can answer what the reader was shown about a subject over a month in one
  call, with each article's link and the page of its issue.
* Good, because it searches what the archive shows, by the archive's own join, and so never
  answers a rejected article or an issue whose page failed to store.
* Good, because nothing new is stored, and case is folded beyond ASCII.
* Bad, because a call parses up to 100 issues. Its cost grows with the issues in range, not with
  the matches. A search over more issues than that takes more calls, each going on by `next_until`.
* Bad, because an answer may hold fewer than `limit` articles, so that it never ends inside a date,
  and the matches of one date beyond `limit` are reached only by a narrower query or a higher
  `limit`.
* Bad, because the search matches words, not meaning: a query in one language does not find an
  article titled in another, and a word inside a longer word is found too.
* Neutral, because a token from before ADR-0076 can now read every past issue's articles, where
  `get_digest` already let it read any past issue by its time.
* Bad, because the answer puts more outside text before the reader's agent at once than one issue
  does. The label is advice to a model, not a boundary (ADR-0067).

### Confirmation

Tests over the real hosted router, registry and tenant objects
(`workers/app/test/hosted_mcp_search.test.js`, and one in `hosted_oauth.test.js`) hold:

* the tool listed for every token kind;
* matches newest issue date first, with their links, issue lines and pages;
* no row from an issue without its page, no rejected article, and no other tenant's article;
* a non-ASCII title found in either case, `ß` and `SS` finding each other, and a full-width title
  found by its plain form;
* the articles under a news topic found by its heading or its line, and those under a tracked
  topic by its heading;
* one result for an article the issue shows twice;
* `link: none` for a synthetic URL;
* `since`, `until` and `limit` obeyed;
* every outside field on its key's line;
* the bound on issues, falling between the two issues of one date, and a next call by `next_until`
  answering that date whole;
* an agent that follows `next_until` answered every match once, in order;
* a crowded date's closing line that does not say nothing is skipped, and advice that does not say
  to raise a `limit` already at 50;
* `topic_line` shown only for an article its own fields did not find, and no `topic` line for a
  tracked topic with no heading;
* a call by the 2025-11-25 protocol;
* each bad argument refused before any read;
* no row written, no fetch made, and no query in a log line.

## Pros and Cons of the Options

### `stored_articles`, by `digest_date` and `state`

* Good, because it is one indexed table, with a published date and a source name per row.
* Bad, because its `digest_date` and `state` do not say what reached an issue, and it holds no
  summary the issue gave.

### A full-text index

* Good, because a call's cost would follow the matches, not the issues.
* Bad, because it is a new table to keep in step with reruns, migrations, exports and restores.
  The owner ruled it out unless the search could not be correct without it, and it can be.

### SQLite's `LIKE` or `instr` over the stored JSON

* Good, because only matching issues would be parsed.
* Bad, because it folds only ASCII, and it would see JSON's escapes and keys as text.

## More Information

* Once accepted, it amends ADR-0067.
* The pages' words on what a connected tool can do ("read your digest", "read your issues") already
  cover a search of the reader's issues, so they do not change. The server's instructions name the
  tool, and the settings page's setup message lists it among the tools to check.
