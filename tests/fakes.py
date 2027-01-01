"""Test doubles for cross-boundary Protocols."""

import json
from collections.abc import Iterable
from typing import Any

import httpx

from cyris.config import GRADE_D_KEYS
from cyris.service_layer.ports import LLMResponse

_TEST_VALUES: dict[str, Any] = {
    "general.digest_schedule": ["08:00", "20:00"],
    "general.timezone": "Asia/Taipei",
    "general.digest_window_hours": 24,
    "general.ingest_window_days": 8,
    "llm_provider.provider": "none",
    "llm_provider.model": "",
    "llm_provider.reasoning_effort": "default",
    # Off: a test that runs the pipeline must never reach a real Discord channel.
    "notify.discord_webhook_url": "",
    "notify.email_to": "",
    "notify.email_from": "",
    "notify.own_addresses": "",
    "digest.max_articles_per_digest": 200,
    "digest.scoring_snippet_length": 1000,
    "digest.summarize_snippet_length": 1000,
    "digest.filter_snippet_length": 500,
    "digest.output_language": "en",
    "digest.style_prompt": "",
    "digest.type_scale": 1,
    # Off: the model's order, which every test not about the vote order asserts.
    "digest.rank_by_preference": False,
    # Off: follow articles keep their excerpt, which every test not about the switch asserts.
    "digest.summarize_follow": False,
    "digest.preference_source": "cosine",
    "digest.vote_half_life_days": 7,
    "digest.topic_lifetime_days": 7,
    "interface.language": "",
    "interface.theme": "system",
    "routing.score_threshold": 70,
    "vote_similarity.enabled": False,
    "vote_similarity.provider": "workers_ai",
    "vote_similarity.model": "",
    "vote_similarity.max_seeds": 200,
}
# One explicit value for every grade-D key, in the registry's order: a key added
# there without a value here fails at import. Tests build their settings from
# this, never from a code default, so a test states every value it runs on.
TEST_SETTINGS: dict[str, Any] = {key: _TEST_VALUES[key] for key in GRADE_D_KEYS}


def pipeline_settings(**overrides: Any) -> dict[str, Any]:
    """DigestPipeline's setting keywords, taken from TEST_SETTINGS."""
    return {
        "summarize_snippet_length": TEST_SETTINGS["digest.summarize_snippet_length"],
        "filter_snippet_length": TEST_SETTINGS["digest.filter_snippet_length"],
        "featured_threshold": TEST_SETTINGS["routing.score_threshold"],
        "output_language": TEST_SETTINGS["digest.output_language"],
        "style_prompt": TEST_SETTINGS["digest.style_prompt"],
        "summarize_follow": TEST_SETTINGS["digest.summarize_follow"],
        **overrides,
    }


def _test_settings(omit: Iterable[str], overrides: dict[str, Any]) -> dict[str, Any]:
    omitted = set(omit)
    unknown = sorted((omitted | set(overrides)) - set(TEST_SETTINGS))
    assert not unknown, f"not a grade-D key: {unknown}"
    values = {**TEST_SETTINGS, **overrides}
    return {key: value for key, value in values.items() if key not in omitted}


def stored_settings(*, omit: Iterable[str] = (), **overrides: Any) -> dict[str, Any]:
    """Every grade-D key but `omit`, keyed `table.field`, as the store's rows hold them."""
    return _test_settings(omit, overrides)


def load_files(config_path: Any, sources_path: Any, settings: dict[str, Any] | None = None):
    """The Config the two files describe, its store holding `settings` and nothing else.

    What `load_effective_config` builds, for a test about the files with no store to open.
    """
    from cyris.config import read_config_files, resolve_config

    return resolve_config(read_config_files(config_path, sources_path), d1_settings=settings or {})


def settings_toml(*, omit: Iterable[str] = (), **overrides: Any) -> str:
    """A cyris.toml body holding every grade-D key but `omit`, keyed `table.field`."""
    tables: dict[str, list[str]] = {}
    for key, value in _test_settings(omit, overrides).items():
        table, field = key.split(".", 1)
        # JSON strings, numbers, booleans and string arrays are valid TOML values.
        tables.setdefault(table, []).append(f"{field} = {json.dumps(value)}")
    return "".join(f"[{table}]\n" + "\n".join(lines) + "\n\n" for table, lines in tables.items())


def make_config(*, sources: dict | None = None, **table_overrides: Any):
    """A complete Config built from TEST_SETTINGS.

    A dict override is merged into that table (`digest={"max_articles_per_digest": 3}`); a
    model instance replaces it (`store=StoreConfig(...)`).
    """
    from cyris.config import AppConfig, Config

    tables: dict[str, Any] = {}
    for key, value in TEST_SETTINGS.items():
        table, field = key.split(".", 1)
        tables.setdefault(table, {})[field] = value
    for table, override in table_overrides.items():
        if isinstance(override, dict) and isinstance(tables.get(table), dict):
            tables[table] = {**tables[table], **override}
        else:
            tables[table] = override
    app = AppConfig.model_validate(tables)
    values = {}
    for key in TEST_SETTINGS:
        table, field = key.split(".", 1)
        values[key] = getattr(getattr(app, table), field)
    return Config(app=app, sources=sources or {}, settings_values=values)


def keep_sources(cfg: Any, *names: str) -> None:
    """Put RSS sources of these names in `cfg`, as a run leaves out a stored row of any other."""
    from cyris.domain.models import SourceConfig

    for name in names:
        cfg.sources[name] = SourceConfig(name=name, url="https://feeds.test/feed")


def seeded_sqlite(path: Any, *, omit: Iterable[str] = (), **overrides: Any) -> Any:
    """A local install's SQLite file with its tables and settings, as the wizard leaves it."""
    from cyris.adapters.store.d1 import apply_schema
    from cyris.adapters.store.local_d1 import LocalD1Client

    client = LocalD1Client(path)
    apply_schema(client)
    seed_d1_settings(client, omit=omit, **overrides)
    return client


def insert_stored(d1, articles: Iterable[Any]) -> None:
    """Rows exactly as given, state and stamps included, for a test that starts mid-life."""
    from cyris.adapters.store.d1_store import COLUMNS, _to_row

    marks = ", ".join("?" * len(COLUMNS))
    sql = f"INSERT INTO stored_articles ({', '.join(COLUMNS)}) VALUES ({marks})"
    for article in articles:
        d1.query(sql, _to_row(article))


def seed_d1_settings(d1, *, omit: Iterable[str] = (), **overrides: Any) -> None:
    """Store every grade-D key but `omit` in D1 `settings`, keyed `table.field`."""
    from cyris.adapters.store.settings import D1Settings

    D1Settings(d1).set(_test_settings(omit, overrides))


class FakeLLM:
    """In-memory LLMClient: returns queued response texts, records every call.

    Responses are consumed in order; the last one repeats for extra calls. An item is the reply
    text, or an `LLMResponse` to hand back as it is (a reply that was truncated or refused).
    """

    def __init__(
        self,
        responses: str | LLMResponse | list[str | LLMResponse] = "{}",
        model: str = "test-model",
        input_tokens: int = 500,
        output_tokens: int = 100,
        error: Exception | None = None,
    ) -> None:
        self.model = model
        self._responses = list(responses) if isinstance(responses, list) else [responses]
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._error = error
        self.calls: list[dict] = []

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "prompt": prompt,
                "system": system,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "cache_prefix": cache_prefix,
            }
        )
        if self._error is not None:
            raise self._error
        text = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(text, LLMResponse):
            return text
        return LLMResponse(
            text=text,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
        )


class SqliteD1:
    """A D1 stand-in that runs the real SQL against stdlib sqlite3.

    D1 *is* SQLite, so the store's queries can be exercised for real without a
    network: a broken statement fails here exactly as it would in production.
    The schema is loaded from the file that ships to D1, so a schema mistake
    fails here too.
    """

    def __init__(self, *, with_schema: bool = True) -> None:
        import sqlite3
        from pathlib import Path

        schema = Path(__file__).parent.parent / "src/cyris/adapters/store/schema.sql"
        # A run's vote pull is one `asyncio.to_thread` call; a D1 over REST has no thread to be
        # bound to, so the stand-in has none either. Only one caller uses it at a time.
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # `with_schema=False` is what a clean Cloudflare account hands the first
        # boot: a reachable database with no tables in it.
        if with_schema:
            self._conn.executescript(schema.read_text(encoding="utf-8"))

    def query(self, sql, params=None):
        import sqlite3

        from cyris.adapters.store.d1 import QueryResult

        # The REST endpoint runs several statements in one POST (measured
        # 2026-09-04); sqlite3.execute takes exactly one, so fall back rather
        # than let the fake reject what production accepts. Only for *that*
        # ProgrammingError: the other one it raises is a bound-parameter count
        # mismatch, which D1 answers with HTTP 400, and executescript would
        # quietly run it with NULLs — turning a real bug into a passing test.
        before = self._conn.total_changes
        try:
            cursor = self._conn.execute(sql, params or [])
        except sqlite3.ProgrammingError as e:
            if "one statement at a time" not in str(e):
                raise
            # executescript takes no bindings and returns no rows, so this branch
            # can only serve a params-free script whose result nobody reads —
            # `apply_schema` today. Anything else would read as empty here and
            # return data in production.
            assert not params, "multi-statement fallback cannot bind parameters"
            self._conn.executescript(sql)
            self._conn.commit()
            return QueryResult(rows=[], changes=0)
        rows = [dict(row) for row in cursor.fetchall()]
        self._conn.commit()
        # Not `cursor.rowcount`: sqlite3 leaves it at -1 for a statement that opens with
        # `WITH`, where D1 counts the rows `update_scores` wrote.
        return QueryResult(rows=rows, changes=self._conn.total_changes - before)

    def batch(self, statements):
        # One `query` each, so a subclass's limits and records see every statement. Not one
        # transaction, as D1's is: `D1Rest` is the stand-in that holds that.
        return [self.query(sql, params) for sql, params in statements]


class D1Rest(SqliteD1):
    """D1's REST query endpoint over the stand-in's SQL, as an httpx transport.

    It answers as a throwaway database did on 2026-12-08: a `batch` is one transaction, so a
    statement that fails undoes the ones before it and the POST answers 400 with only the error;
    the 100 bound parameters and the five compound-SELECT terms are each statement's own.
    `lose_next_answer()` makes the next POST commit and then fail in transit, as an answer lost
    on the way back does, so the client's retry sends it again. Each POST's body is in `posts`.
    """

    def __init__(self) -> None:
        super().__init__()
        self._conn.isolation_level = None
        self.posts: list[dict] = []
        self._lose_next = False

    def client(self):
        from cyris.adapters.store.d1 import D1Client

        client = D1Client(account_id="a", database_id="b", api_token="c")
        client._http = httpx.Client(transport=httpx.MockTransport(self.handle))
        return client

    def lose_next_answer(self) -> None:
        self._lose_next = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        self.posts.append(payload)
        try:
            results = self.execute(payload)
        except Exception as e:  # noqa: BLE001 - D1 answers any refused statement with 400
            return httpx.Response(400, json={"success": False, "errors": [{"message": str(e)}]})
        if self._lose_next:
            self._lose_next = False
            raise httpx.ReadError("the answer was lost on its way back", request=request)
        answer = [
            {"results": r.rows, "success": True, "meta": {"changes": r.changes}} for r in results
        ]
        return httpx.Response(200, json={"success": True, "errors": [], "result": answer})

    def execute(self, payload: dict):
        """Run one POST's body, all of it or none of it."""
        from cyris.adapters.store.d1 import MAX_BOUND_PARAMS, QueryResult

        statements = payload.get("batch") or [payload]
        self._conn.execute("BEGIN")
        try:
            results = []
            for statement in statements:
                sql, params = statement["sql"], statement.get("params") or []
                if len(params) > MAX_BOUND_PARAMS:
                    raise ValueError(f"too many SQL variables ({len(params)}): SQLITE_ERROR")
                CompoundSelectLimitedD1.refuse_compound(sql)
                # Not `SqliteD1.query`: its commit would end this transaction part-way.
                before = self._conn.total_changes
                rows = [dict(row) for row in self._conn.execute(sql, params).fetchall()]
                results.append(QueryResult(rows=rows, changes=self._conn.total_changes - before))
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
        return results

    def dump(self) -> dict[str, list[tuple]]:
        """Every table's rows, sorted, to compare two databases by what they hold."""
        names = [
            r["name"]
            for r in self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        return {
            n: sorted(tuple(r) for r in self._conn.execute(f"SELECT * FROM {n}")) for n in names
        }


class RecordingD1(SqliteD1):
    """SqliteD1 that keeps every statement it ran, in order, for write-set assertions."""

    def __init__(self, *, with_schema: bool = True) -> None:
        super().__init__(with_schema=with_schema)
        self.statements: list[str] = []

    def query(self, sql, params=None):
        self.statements.append(sql)
        return super().query(sql, params)

    def written_tables(self) -> set[str]:
        import re

        writes = r"^\s*(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM)\s+(\w+)"
        return {m.group(1) for sql in self.statements if (m := re.match(writes, sql, re.I))}


class CountingD1(SqliteD1):
    """SqliteD1 that counts queries, so a per-row-write regression fails a test."""

    def __init__(self) -> None:
        super().__init__()
        self.query_count = 0

    def query(self, sql, params=None):
        self.query_count += 1
        return super().query(sql, params)


class ModuleStandIn:
    """`module`, except the names given: a stand-in for one module's global of that name.

    `monkeypatch.setattr(pages_deploy, "httpx", ModuleStandIn(httpx, Client=Routed))` changes
    what pages_deploy reads and nothing any other module reads.
    """

    def __init__(self, module, **names):
        self._module = module
        self.__dict__.update(names)

    def __getattr__(self, name):
        return getattr(self._module, name)


class BoundParamsLimitedD1(SqliteD1):
    """SqliteD1 that also enforces D1's bound-parameter ceiling.

    stdlib sqlite3 binds thousands of parameters, so a statement D1 refuses passes here.
    The ceiling is read from `MAX_BOUND_PARAMS` by name, the number every writer chunks by.
    """

    def query(self, sql, params=None):
        from cyris.adapters.store.d1 import MAX_BOUND_PARAMS, D1Error

        if len(params or []) > MAX_BOUND_PARAMS:
            raise D1Error(f"HTTP 400: too many SQL variables ({len(params)}): SQLITE_ERROR")
        return super().query(sql, params)


class CompoundSelectLimitedD1(SqliteD1):
    """SqliteD1 that also enforces D1's compound-SELECT ceiling.

    stdlib sqlite3 allows 500 `UNION ALL` terms, so a statement that D1 rejects
    passes silently here. The real limit, measured against the live database on
    2026-08-29, is **5** — which is how `update_scores` shipped a statement that
    every scoring run past five articles died on, with the whole batch's scores
    and tags lost to the caller's `except`.
    """

    LIMIT = 5

    @classmethod
    def refuse_compound(cls, sql: str) -> None:
        """Raise as D1 does for a statement past the ceiling; also used by the wrangler fakes."""
        from cyris.adapters.store.d1 import D1Error

        if sql.upper().count(" UNION ALL ") >= cls.LIMIT:
            raise D1Error("HTTP 400: too many terms in compound SELECT: SQLITE_ERROR")

    def query(self, sql, params=None):
        self.refuse_compound(sql)
        return super().query(sql, params)
