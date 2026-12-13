"""The steps that let a blind-label draw hold its own title, source and content (ADR-0092)."""

import pytest
from fakes import SqliteD1
from legacy_schema import old_db

from cyris.adapters.store.d1 import apply_schema
from cyris.adapters.store.migrations import MIGRATIONS

pytestmark = pytest.mark.integration

DRAWN = "2026-10-08T12:00:00.000000+00:00"
FROZEN = ("title", "source_name", "content")


def _drawn_before_the_columns(urls: tuple[str, ...], *, stored: tuple[str, ...]) -> SqliteD1:
    """A database an earlier build drew into: `urls` sampled, only `stored` still articles."""
    db = old_db()
    for url in stored:
        db.query(
            "INSERT INTO stored_articles (url, title, content, published_at, source_name, "
            "source_tier, first_seen_at) VALUES (?, ?, ?, ?, 'Wire', 'filter', ?)",  # legacy-tier
            [url, f"Title of {url}", f"Body of {url}", DRAWN, DRAWN],
        )
    for position, url in enumerate(urls):
        db.query(
            "INSERT INTO blind_labels (url, position, news, pipeline_state, stratum_size, seed, "
            "pool_since, drawn_at, label) VALUES (?, ?, 0, 'accepted', 5, 1, ?, ?, 'up')",
            [url, position, DRAWN, DRAWN],
        )
    return db


def _frozen(db: SqliteD1) -> dict[str, tuple]:
    rows = db.query("SELECT url, title, source_name, content FROM blind_labels").rows
    return {r["url"]: tuple(r[c] for c in FROZEN) for r in rows}


def test_an_old_draw_gains_the_columns_and_is_frozen_from_the_articles_still_stored() -> None:
    db = _drawn_before_the_columns(("kept", "pruned"), stored=("kept",))

    apply_schema(db)

    assert _frozen(db) == {
        "kept": ("Title of kept", "Wire", "Body of kept"),
        "pruned": (None, None, None),
    }


def test_a_second_boot_freezes_nothing_again() -> None:
    db = _drawn_before_the_columns(("kept",), stored=("kept",))
    apply_schema(db)
    db.query("UPDATE stored_articles SET title = 'Retitled' WHERE url = 'kept'")

    apply_schema(db)

    assert _frozen(db)["kept"][0] == "Title of kept"


def test_an_old_database_and_a_new_one_agree_on_the_table() -> None:
    old = _drawn_before_the_columns((), stored=())
    apply_schema(old)
    new = SqliteD1(with_schema=False)
    apply_schema(new)

    def shape(db: SqliteD1) -> list[tuple]:
        rows = db.query("PRAGMA table_info('blind_labels')").rows
        return sorted((r["name"], r["type"], r["notnull"], r["pk"]) for r in rows)

    assert shape(old) == shape(new)


@pytest.mark.parametrize("done", range(4))
def test_a_boot_cut_short_between_the_steps_is_finished_by_the_next(done: int) -> None:
    db = _drawn_before_the_columns(("kept",), stored=("kept",))
    steps = [s for s in MIGRATIONS if "blind_labels" in s.id]
    assert len(steps) == 4
    apply_schema(db, steps=MIGRATIONS[: MIGRATIONS.index(steps[0])])
    apply_schema(db, steps=MIGRATIONS[: MIGRATIONS.index(steps[0]) + done])

    apply_schema(db)

    assert _frozen(db) == {"kept": ("Title of kept", "Wire", "Body of kept")}
