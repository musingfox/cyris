---
status: proposed
date: 2026-12-08
decision-makers: ""
---

# The production D1 moves to eastern North America, copied with bound parameters

## Context and Problem Statement

The production database, which holds the article store and the RSS buffer, was created without a
location hint. D1 then places the primary "close to where you issued the request"
([Cloudflare: Data location](https://developers.cloudflare.com/d1/configuration/data-location/)),
and from Taiwan that was Hong Kong. The run's container is held to `["WNAM", "ENAM"]` because
Gemini and OpenAI refuse requests from Hong Kong (`wrangler.toml`, `[containers.constraints]`).
So every D1 request from a run crossed the Pacific. A scheduled run on 2026-12-08 made 151 D1 REST
requests one after another, each about 0.31 s, about 47 s of a 325 s run, while the SQL itself took
milliseconds.

A location hint is given only when a database is created, and `PATCH` on a database changes only
its read replication mode, so the primary cannot be moved in place. Moving it means a new
database, with a new id and a new name, and copying the data across.

## Decision Drivers

* The run's D1 requests should not cross an ocean.
* The container's regions stay as they are: the LLM providers' egress rules set them.
* The copy must not block the live database, and it must carry every value with its type, including
  rows over 100 KB.
* The cutover fits in a window between the hourly RSS poll and the next, away from the issue runs.

## Considered Options

* Stay in Hong Kong
* New database with the hint `wnam`, container held to `WNAM`
* New database with the hint `enam`, container regions unchanged
* Move the container to Asia-Pacific instead
* Turn on read replication

## Decision Outcome

Chosen option: "New database with the hint `enam`, container regions unchanged", because the
container's egress was measured in eastern North America (7 days of `egress_probe` lines from the
container: 9 runs from EWR, 5 from ATL), and from a Worker placed near there an `enam` database
answered a `SELECT 1` in 28–33 ms at the median, against 42–45 ms for `wnam` and 174–182 ms for an
`apac` one (three throwaway databases and placed probe Workers, 2026-12-08).

The new database is `cyris-rss-enam`. `workers/rss/wrangler.toml` names it, and the app Worker's
secret `CYRIS_STORE_DATABASE_ID` holds its id. The data is copied table by table with bound
parameters, not with `d1 export`: an export blocks every other request to the database while it
runs, and a row over 100 KB cannot be written as an `INSERT` literal under the 100 KB statement
limit ([Cloudflare: Import and export](https://developers.cloudflare.com/d1/best-practices/import-export-data/)),
which 13 rows of `stored_articles` exceed. Bound values do not count toward that limit. The copy
rebuilds the schema from the source's `sqlite_master`, keeps each row's rowid, carries integers as
text and BLOBs as hex so no value changes type or loses precision, sets `sqlite_sequence`, and is
checked by comparing each table's row count and a hash of every value with its type.

The old database is kept, unwritten, for at least the 30 days of its Time Travel history.

### Consequences

* Good, because a run's D1 requests stay within eastern North America.
* Good, because the container's regions and the reasons for them are untouched.
* Bad, because a reader in Asia whose request lands on an Asia-Pacific Worker pays a longer round
  trip for the type-scale read and the vote probe. On the one network measured, requests from
  Taiwan entered at SJC, where `enam` answered in 57–61 ms against 114–119 ms for `apac`.
* Bad, because the database's id and name change, and the Worker secret, the rss Worker, and every
  local configuration that names the old database have to change together at cutover.
* Neutral, because the old database's Time Travel history does not move; the new one starts its own.

### Confirmation

* `cf d1 get` on the new database reports `running_in_region` `ENAM`, and a query's meta reports
  `served_by_primary: true`.
* The copy's verification reports every table's row count and content hash equal on both sides.
* After cutover, `cyris doctor` passes, the hourly RSS poll writes to the new database and not the
  old one, and the first scheduled run records its `digest_runs` row in the new database.

## Pros and Cons of the Options

### Stay in Hong Kong

* Good, because nothing changes.
* Bad, because every run keeps paying a trans-Pacific round trip per D1 request.

### New database with the hint `wnam`, container held to `WNAM`

* Good, because western North America is nearer to Taiwan for readers.
* Bad, because the container's egress was in eastern North America, so it would also need its
  regions narrowed, a change to placement the LLM providers' rules already constrain.

### Move the container to Asia-Pacific instead

* Bad, because container placement takes a region, not a city, so `APAC` cannot exclude Hong Kong,
  whose egress Gemini and OpenAI refuse
  ([Cloudflare: Container placement](https://developers.cloudflare.com/containers/platform-details/placement/)).

### Turn on read replication

* Bad, because the Sessions API that routes reads to replicas is available only to a Worker
  binding, not to the REST API that the container and the app Worker use
  ([Cloudflare: Read replication](https://developers.cloudflare.com/d1/best-practices/read-replication/#known-limitations)).

## More Information

* [ADR-0012](0012-the-app-deploys-from-the-repo-root.md) keeps the article store and the RSS buffer in
  one database; that still holds for the new database.
* The rss Worker deploys outside every workflow, so its change to the new database is live only
  after the owner deploys it, and the app Worker reads the id from its secret, not from this repo.
