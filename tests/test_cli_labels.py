"""`cyris labels draw|report`: the blind-label sample, drawn from D1 and scored back."""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import SqliteD1, seed_d1_settings
from typer.testing import CliRunner

from cyris.domain.similarity import normalize
from cyris.entrypoints.cli import app

pytestmark = pytest.mark.integration

SINCE = "2026-09-18T10:00:00+00:00"
AFTER = "2026-09-19T00:00:00.000000+00:00"


def put(db, url, *, state="accepted", tags=(), reason=None, triaged_at=None, title=""):
    db.query(
        "INSERT INTO stored_articles (url, title, content, published_at, source_name, "
        "source_lane, source_tags, state, first_seen_at, rejection_reason, triaged_at) "
        "VALUES (?, ?, '', ?, 'Source', 'skim', ?, ?, ?, ?, ?)",
        [url, title or url, AFTER, json.dumps(list(tags)), state, AFTER, reason, triaged_at],
    )


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    (tmp_path / "cyris.toml").write_text(
        f'[agent_vault]\npath = "{tmp_path / "vault"}"\n', encoding="utf-8"
    )
    (tmp_path / "sources.yaml").write_text("sources: []")
    db = SqliteD1()
    seed_d1_settings(db)
    for i in range(6):
        put(db, f"news-kept-{i}", tags=("news",))
        put(db, f"news-cut-{i}", tags=("news",), state="rejected", reason="filtered")
        put(db, f"blog-kept-{i}", state="pending")
        put(db, f"blog-cut-{i}", state="rejected", reason="filtered")
    monkeypatch.setattr("cyris.bootstrap.build_d1_client", lambda cfg: db)
    return tmp_path, db


def run(tmp_path, *args):
    return CliRunner().invoke(
        app,
        [
            "labels",
            *args,
            "--config",
            str(tmp_path / "cyris.toml"),
            "--sources",
            str(tmp_path / "sources.yaml"),
        ],
    )


def draw(tmp_path, *extra, min_rejected="4", size="8"):
    return run(
        tmp_path,
        "draw",
        *("--since", SINCE, "--seed", "3", "--size", size, "--min-rejected", min_rejected),
        *extra,
    )


def sample(db) -> list[tuple]:
    return [
        tuple(r.values())
        for r in db.query(
            "SELECT url, position, news, pipeline_state FROM blind_labels "
            "ORDER BY drawn_at, position"
        ).rows
    ]


class TestDraw:
    def test_draws_two_from_each_stratum_and_says_how_many(self, deployment) -> None:
        tmp_path, db = deployment

        result = draw(tmp_path)

        assert result.exit_code == 0, result.output
        rows = db.query("SELECT news, pipeline_state FROM blind_labels").rows
        assert len(rows) == 8
        assert sum(r["pipeline_state"] == "rejected" for r in rows) == 4
        assert sum(r["news"] for r in rows) == 4
        assert "Drew 8 of 24 filter candidates" in result.output
        assert "/labels" in result.output

    def test_a_finished_draw_is_followed_by_another_that_takes_none_of_its_urls(
        self, deployment
    ) -> None:
        tmp_path, db = deployment
        draw(tmp_path)
        first = sample(db)
        # A skip stamps nothing on the article, so only the pool's own exclusion keeps it out.
        db.query("UPDATE blind_labels SET label = 'skip'")

        result = draw(tmp_path)

        assert result.exit_code == 0, result.output
        assert sample(db)[:8] == first
        urls = [row[0] for row in sample(db)]
        assert len(urls) == 16 and len(set(urls)) == 16
        assert "Drew 8 of 16 filter candidates" in result.output

    def test_an_unfinished_draw_is_not_followed_by_another_without_asking(self, deployment) -> None:
        tmp_path, db = deployment
        draw(tmp_path)
        db.query("UPDATE blind_labels SET label = 'up' WHERE position = 0")
        before = sample(db)

        result = draw(tmp_path)

        assert result.exit_code == 1
        assert "unfinished: 8 items, 1 answered" in result.output
        assert "--replace" in result.output
        assert sample(db) == before

    def test_replace_draws_again_over_an_unfinished_draw_and_deletes_nothing(
        self, deployment
    ) -> None:
        tmp_path, db = deployment
        draw(tmp_path)
        db.query("UPDATE blind_labels SET label = 'up' WHERE position = 0")
        before = sample(db)

        result = draw(tmp_path, "--replace")

        assert result.exit_code == 0, result.output
        assert sample(db)[:8] == before
        assert len(sample(db)) == 16
        assert db.query("SELECT COUNT(label) AS n FROM blind_labels").rows == [{"n": 1}]

    def test_a_draw_freezes_the_text_of_what_it_took(self, deployment) -> None:
        tmp_path, db = deployment

        draw(tmp_path)

        rows = db.query("SELECT url, title, source_name, content FROM blind_labels").rows
        assert all(r["title"] == r["url"] and r["source_name"] == "Source" for r in rows)

    def test_a_cutoff_without_an_offset_is_refused(self, deployment) -> None:
        tmp_path, db = deployment

        result = run(tmp_path, "draw", "--since", "2026-09-18T10:00", "--seed", "3")

        assert result.exit_code == 1
        assert "UTC offset" in result.output
        assert sample(db) == []

    def test_a_pool_short_of_rejected_rows_draws_nothing(self, deployment) -> None:
        tmp_path, db = deployment

        result = draw(tmp_path, min_rejected="30")

        assert result.exit_code == 1
        assert "at least 30" in result.output
        assert sample(db) == []

    def test_a_config_still_naming_json_is_told_so(self, deployment) -> None:
        tmp_path, _ = deployment
        (tmp_path / "cyris.toml").write_text('[store]\nbackend = "json"\n', encoding="utf-8")

        result = draw(tmp_path)

        assert result.exit_code == 1
        assert "backend" in result.output


SEEDS = {"Liked": [1.0, 0.0], "Disliked": [0.0, 1.0]}


class FakeEmbedder:
    """Titles of items labeled up sit near the liked seed, the rest near the disliked one."""

    def __init__(self, ups: set[str]) -> None:
        self.ups = ups
        self.payloads: list[list[str]] = []
        self.usage = SimpleNamespace(as_dict=lambda: {"texts": 10})

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.payloads.append(list(texts))
        return [
            normalize(SEEDS.get(t) or ([1.0, 0.2] if t in self.ups else [0.2, 1.0])) for t in texts
        ]


@pytest.fixture
def labeled(deployment, monkeypatch):
    """A drawn sample of eight, each stratum answered once up and once down, and one
    human vote either way outside the sample."""
    tmp_path, db = deployment
    assert draw(tmp_path).exit_code == 0
    rows = db.query("SELECT url, news, pipeline_state FROM blind_labels ORDER BY position").rows
    seen: set[tuple] = set()
    ups = set()
    for r in rows:
        key = (r["news"], r["pipeline_state"])
        label = "down" if key in seen else "up"
        seen.add(key)
        if label == "up":
            ups.add(r["url"])
        db.query("UPDATE blind_labels SET label = ? WHERE url = ?", [label, r["url"]])
        # The label's own vote, which must never seed its score.
        db.query(
            "UPDATE stored_articles SET triaged_at = ?, state = ? WHERE url = ?",
            [AFTER, "accepted" if label == "up" else "rejected", r["url"]],
        )
    put(db, "seed-up", title="Liked", triaged_at=AFTER)
    put(db, "seed-down", title="Disliked", state="rejected", triaged_at=AFTER)
    embedder = FakeEmbedder(ups)
    monkeypatch.setattr("cyris.bootstrap.make_embedder", lambda provider, model: embedder)
    return tmp_path, db, embedder


def group_lines(out: str, name: str) -> list[list[str]]:
    """The filter table's rows named `name`: a name, then a count, which no stratum line has."""
    rows = [line.split() for line in out.splitlines()]
    return [r for r in rows if r[:1] == [name] and len(r) > 1 and r[1].isdigit()]


def metric(section: str, name: str) -> tuple[str, str]:
    """A metric table row's value and its interval text."""
    [line] = [line for line in section.splitlines() if line.strip().startswith(name + " ")]
    value, *interval = line.strip()[len(name) :].split()
    return value, " ".join(interval)


def sections(out: str) -> list[str]:
    """The report cut at each `Draw ` heading and at the pooled heading."""
    cuts = [m.start() for m in re.finditer(r"^(Draw |Pooled )", out, re.MULTILINE)]
    return [out[a:b] for a, b in zip(cuts, [*cuts[1:], len(out)], strict=True)]


class TestReport:
    def test_scores_the_filter_and_the_preference_over_the_labels(self, labeled) -> None:
        tmp_path, _, _ = labeled

        result = run(tmp_path, "report")

        assert result.exit_code == 0, result.output
        out = result.output
        assert "8 labeled (4 up, 4 down), 0 skipped, 0 unanswered of 8" in out
        assert "seed 3" in out and "2026-09-18T10:00:00" in out
        for name in ("news", "non-news", "overall"):
            [line] = group_lines(out, name)
            assert line[-2:] == ["0.500", "0.500"], line
        assert "Kept at draw: 2 accepted, 2 pending" in out
        assert "Seeds: 1 up, 1 down" in out
        assert 'Embedding spend: {"texts": 10}' in out

    def test_a_draw_reports_the_filter_the_preference_at_its_count_and_their_difference(
        self, labeled
    ) -> None:
        tmp_path, _, _ = labeled

        result = run(tmp_path, "report")

        [draw_section, pooled] = sections(result.output)
        assert "keeps its top 4 items" in draw_section
        # The filter keeps four of eight, half of them liked; the preference's four are all up.
        assert metric(draw_section, "filter precision")[0] == "0.500"
        assert metric(draw_section, "filter recall")[0] == "0.500"
        assert metric(draw_section, "preference precision")[0] == "1.000"
        assert metric(draw_section, "preference recall")[0] == "1.000"
        assert metric(draw_section, "preference AUC")[0] == "1.000"
        assert metric(draw_section, "precision, pref - filter")[0] == "0.500"
        assert metric(draw_section, "recall, pref - filter")[0] == "0.500"
        assert pooled.startswith("Pooled over 1 draw(s), 8 labeled items")
        assert metric(pooled, "preference AUC")[0] == "1.000"

    def test_an_auc_without_an_interval_says_why(self, labeled) -> None:
        tmp_path, _, _ = labeled

        result = run(tmp_path, "report", "--resamples", "1")

        assert result.exit_code == 0, result.output
        assert metric(sections(result.output)[0], "preference AUC") == ("1.000", "no interval")

    def test_every_metric_carries_an_interval_with_its_low_end_first(self, labeled) -> None:
        tmp_path, _, _ = labeled

        result = run(tmp_path, "report", "--resamples", "200")

        for name in ("filter precision", "preference precision", "recall, pref - filter"):
            _, interval = metric(sections(result.output)[0], name)
            low, high = (float(x) for x in interval.split(" to "))
            assert low <= high

    def test_no_label_seeds_its_own_score(self, labeled) -> None:
        tmp_path, db, embedder = labeled

        run(tmp_path, "report")

        sampled = {r["url"] for r in db.query("SELECT url FROM blind_labels").rows}
        assert len(embedder.payloads) == 2
        assert sorted(embedder.payloads[0]) == ["Disliked", "Liked"]
        assert sorted(embedder.payloads[1]) == sorted(sampled)

    def test_skips_are_counted_and_left_out(self, labeled) -> None:
        tmp_path, db, embedder = labeled
        db.query("UPDATE blind_labels SET label = 'skip' WHERE position = 0")

        result = run(tmp_path, "report")

        assert "7 labeled" in result.output
        assert "1 skipped" in result.output
        assert len(embedder.payloads[1]) == 7

    def test_nothing_labeled_yet_is_said_and_embeds_nothing(self, deployment, monkeypatch) -> None:
        tmp_path, _ = deployment
        draw(tmp_path)
        embedder = FakeEmbedder(set())
        monkeypatch.setattr("cyris.bootstrap.make_embedder", lambda provider, model: embedder)

        result = run(tmp_path, "report")

        assert result.exit_code == 1
        assert "No item is labeled up or down yet" in result.output
        assert embedder.payloads == []

    def test_skipped_and_unanswered_items_are_counted_apart(self, deployment, monkeypatch) -> None:
        tmp_path, db = deployment
        assert draw(tmp_path).exit_code == 0
        rows = db.query("SELECT url FROM blind_labels ORDER BY position").rows
        for row, label in zip(rows, ["up", "skip", "skip"], strict=False):
            db.query("UPDATE blind_labels SET label = ? WHERE url = ?", [label, row["url"]])
        monkeypatch.setattr("cyris.bootstrap.make_embedder", lambda p, m: FakeEmbedder(set()))

        result = run(tmp_path, "report")

        assert result.exit_code == 0, result.output
        unanswered = len(rows) - 3
        assert f"1 labeled (1 up, 0 down), 2 skipped, {unanswered} unanswered of {len(rows)}." in (
            result.output
        )

    def test_each_stratum_and_each_group_is_tallied_from_its_own_items(
        self, deployment, monkeypatch
    ) -> None:
        from cyris.diagnostics.blind_labels import STRATA

        # Each stratum's three items, in STRATA's order: four different tallies, one with a skip.
        patterns = [
            ["up", "down", "down"],
            ["up", "up", "down"],
            ["up", "skip", "down"],
            ["up"] * 3,
        ]
        tmp_path, db = deployment
        assert draw(tmp_path, size=str(sum(map(len, patterns)))).exit_code == 0
        rows = db.query(
            "SELECT url, news, pipeline_state, stratum_size FROM blind_labels ORDER BY position"
        ).rows
        by_stratum: dict = {}
        for r in rows:
            by_stratum.setdefault((bool(r["news"]), r["pipeline_state"] == "rejected"), []).append(
                r
            )
        expected = {}
        ups: set[str] = set()
        for (news, rejected), pattern in zip(STRATA, patterns, strict=True):
            cell = by_stratum[(news, rejected)]
            assert len(cell) == len(pattern)
            for r, label in zip(cell, pattern, strict=True):
                db.query("UPDATE blind_labels SET label = ? WHERE url = ?", [label, r["url"]])
                db.query(
                    "UPDATE stored_articles SET triaged_at = ? WHERE url = ?", [AFTER, r["url"]]
                )
                if label == "up":
                    ups.add(r["url"])
            name = f"{'news' if news else 'non-news'} · {'rejected' if rejected else 'kept'}"
            labeled = sum(label != "skip" for label in pattern)
            up = pattern.count("up")
            expected[name] = [
                str(cell[0]["stratum_size"]),
                str(labeled),
                str(up),
                str(labeled - up),
            ]
        # One up item reads as disliked and one down item as liked, so the AUC has an interval.
        up_urls = sorted(ups)
        down_urls = sorted({r["url"] for r in rows} - ups)
        embedder = FakeEmbedder((ups - {up_urls[0]}) | {down_urls[0]})
        put(db, "seed-up", title="Liked", triaged_at=AFTER)
        put(db, "seed-down", title="Disliked", state="rejected", triaged_at=AFTER)
        put(db, "seed-down-2", title="Disliked too", state="rejected", triaged_at=AFTER)
        monkeypatch.setattr("cyris.bootstrap.make_embedder", lambda p, m: embedder)

        result = run(tmp_path, "report")

        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        for name, values in expected.items():
            found = [line for line in lines if line.strip().startswith(name + " ")]
            assert len(found) == 1, (name, result.output)
            assert found[0].split()[-4:] == values, found[0]
        labeled_in = {
            group: sum(
                sum(label != "skip" for label in pattern)
                for (news, _), pattern in zip(STRATA, patterns, strict=True)
                if news == (group == "news")
            )
            for group in ("news", "non-news")
        }
        for group, count in labeled_in.items():
            found = group_lines(result.output, group)
            assert len(found) == 1, (group, result.output)
            assert found[0][1] == str(count), found[0]
        assert "Seeds: 1 up, 2 down human votes" in result.output
        _, interval = metric(sections(result.output)[0], "preference AUC")
        low, high = (float(x) for x in interval.split(" to "))
        assert low < high, interval


FIRST_DRAWN, SECOND_DRAWN = "2026-10-01T00:00:00.000000+00:00", "2026-10-10T00:00:00.000000+00:00"
BETWEEN = "2026-10-05T00:00:00.000000+00:00"


def label_open(db, drawn_at: str, *, ups_per_stratum: int) -> set[str]:
    """Answer every open row of one draw, `ups_per_stratum` up in each stratum and the rest down."""
    ups: set[str] = set()
    taken: Counter = Counter()
    rows = db.query(
        "SELECT url, news, pipeline_state FROM blind_labels WHERE drawn_at = ? ORDER BY position",
        [drawn_at],
    ).rows
    for r in rows:
        key = (r["news"], r["pipeline_state"])
        up = taken[key] < ups_per_stratum
        taken[key] += 1
        ups.add(r["url"]) if up else None
        db.query(
            "UPDATE blind_labels SET label = ? WHERE url = ?", ["up" if up else "down", r["url"]]
        )
        db.query(
            "UPDATE stored_articles SET triaged_at = ?, state = ? WHERE url = ?",
            [AFTER, "accepted" if up else "rejected", r["url"]],
        )
    return ups


@pytest.fixture
def two_draws(deployment, monkeypatch):
    """Two labeled draws of eight, the first with one up a stratum, the second with two of
    the four a stratum; one human vote either way before both, and one up between them."""
    tmp_path, db = deployment
    assert draw(tmp_path).exit_code == 0
    db.query("UPDATE blind_labels SET drawn_at = ?", [FIRST_DRAWN])
    first = label_open(db, FIRST_DRAWN, ups_per_stratum=1)
    assert draw(tmp_path).exit_code == 0
    db.query(
        "UPDATE blind_labels SET drawn_at = ? WHERE drawn_at <> ?", [SECOND_DRAWN, FIRST_DRAWN]
    )
    second = label_open(db, SECOND_DRAWN, ups_per_stratum=1)
    put(db, "seed-up", title="Liked", triaged_at=AFTER)
    put(db, "seed-down", title="Disliked", state="rejected", triaged_at=AFTER)
    put(db, "seed-between", title="Liked between", triaged_at=BETWEEN)
    embedder = FakeEmbedder(first | second)
    monkeypatch.setattr("cyris.bootstrap.make_embedder", lambda provider, model: embedder)
    return tmp_path, db, embedder, first, second


class TestReportOverEveryDraw:
    def test_each_draw_is_reported_and_then_the_pool_of_them(self, two_draws) -> None:
        tmp_path, _, _, _, _ = two_draws

        result = run(tmp_path, "report")

        assert result.exit_code == 0, result.output
        first, second, pooled = sections(result.output)
        assert first.startswith(f"Draw {FIRST_DRAWN}: seed 3")
        assert second.startswith(f"Draw {SECOND_DRAWN}: seed 3")
        assert "8 labeled (4 up, 4 down), 0 skipped, 0 unanswered of 8" in first
        assert "2026-09-18T10:00:00" in first
        assert pooled.startswith("Pooled over 2 draw(s), 16 labeled items")

    def test_the_pool_is_the_equal_weight_mean_of_the_draws(self, two_draws) -> None:
        tmp_path, _, _, _, _ = two_draws

        first, second, pooled = sections(run(tmp_path, "report").output)

        for name in ("filter precision", "preference AUC", "precision, pref - filter"):
            a, b, both = (float(metric(sec, name)[0]) for sec in (first, second, pooled))
            assert both == pytest.approx((a + b) / 2, abs=0.001), name
        assert "no interval" not in pooled

    def test_a_vote_stamped_after_a_draw_seeds_only_the_later_draws(self, two_draws) -> None:
        tmp_path, _, _, _, _ = two_draws

        first, second, _ = sections(run(tmp_path, "report").output)

        assert "Seeds: 1 up, 1 down human votes stamped before the draw" in first
        assert "Seeds: 2 up, 1 down human votes stamped before the draw" in second

    def test_no_url_of_any_draw_seeds_a_score(self, two_draws) -> None:
        tmp_path, db, embedder, _, _ = two_draws

        run(tmp_path, "report")

        drawn = {r["url"] for r in db.query("SELECT url FROM blind_labels").rows}
        assert len(embedder.payloads) == 4
        for seeds in embedder.payloads[::2]:
            assert not drawn & set(seeds)
            assert "Liked" in seeds
        assert sorted(embedder.payloads[1]) != sorted(embedder.payloads[3])

    def test_a_draw_whose_articles_were_pruned_is_still_scored(self, two_draws) -> None:
        tmp_path, db, embedder, _, _ = two_draws
        before = run(tmp_path, "report").output
        in_first = sorted(
            r["url"]
            for r in db.query("SELECT url FROM blind_labels WHERE drawn_at = ?", [FIRST_DRAWN]).rows
        )
        embedder.payloads.clear()
        db.query(
            "DELETE FROM stored_articles WHERE url IN (SELECT url FROM blind_labels "
            "WHERE drawn_at = ?)",
            [FIRST_DRAWN],
        )

        result = run(tmp_path, "report")

        assert result.exit_code == 0, result.output
        assert sorted(embedder.payloads[1]) == in_first
        assert result.output == before

    def test_a_labeled_row_with_no_frozen_title_is_left_out_and_counted(self, two_draws) -> None:
        tmp_path, db, _, _, _ = two_draws
        db.query(
            "UPDATE blind_labels SET title = NULL WHERE url = ("
            "SELECT url FROM blind_labels WHERE drawn_at = ? ORDER BY position LIMIT 1)",
            [FIRST_DRAWN],
        )

        first, second, pooled = sections(run(tmp_path, "report").output)

        assert "7 labeled" in first
        assert "1 labeled left out: their article was gone" in first
        assert "labeled left out" not in second
        assert pooled.startswith("Pooled over 2 draw(s), 15 labeled items")

    def test_one_draw_can_be_asked_for(self, two_draws) -> None:
        tmp_path, _, embedder, _, _ = two_draws

        result = run(tmp_path, "report", "--draw", SECOND_DRAWN)

        assert result.exit_code == 0, result.output
        assert FIRST_DRAWN not in result.output
        assert result.output.count("Draw 2026") == 1
        assert "Pooled over 1 draw(s), 8 labeled items" in result.output
        assert len(embedder.payloads) == 2

    def test_a_draw_that_does_not_exist_is_refused_naming_the_draws(self, two_draws) -> None:
        tmp_path, _, embedder, _, _ = two_draws

        result = run(tmp_path, "report", "--draw", "2026-10-02T00:00:00+00:00")

        assert result.exit_code == 1
        assert "No draw was made at 2026-10-02T00:00:00.000000+00:00" in result.output
        assert FIRST_DRAWN in result.output
        assert embedder.payloads == []

    def test_a_draw_that_is_no_time_is_refused(self, two_draws) -> None:
        tmp_path, _, embedder, _, _ = two_draws

        result = run(tmp_path, "report", "--draw", "last week")

        assert result.exit_code == 1
        assert "--draw last week is not an ISO 8601 time" in result.output
        assert embedder.payloads == []

    def test_a_draw_with_nothing_labeled_is_named_and_left_out_of_the_pool(self, two_draws) -> None:
        tmp_path, db, _, _, _ = two_draws
        db.query("UPDATE blind_labels SET label = NULL WHERE drawn_at = ?", [SECOND_DRAWN])

        first, second, pooled = sections(run(tmp_path, "report").output)

        assert "0 labeled (0 up, 0 down), 0 skipped, 8 unanswered of 8" in second
        assert "left out of the pool" in second
        assert pooled.startswith("Pooled over 1 draw(s), 8 labeled items")

    def test_the_report_writes_nothing(self, two_draws) -> None:
        tmp_path, db, _, _, _ = two_draws
        tables = ("blind_labels", "stored_articles", "settings", "usage_log")

        def snapshot():
            return [db.query(f"SELECT * FROM {t} ORDER BY rowid").rows for t in tables]

        before = snapshot()

        assert run(tmp_path, "report").exit_code == 0

        assert snapshot() == before

    def test_the_same_bootstrap_seed_reports_the_same_numbers(self, two_draws) -> None:
        tmp_path, _, _, _, _ = two_draws

        a = run(tmp_path, "report", "--bootstrap-seed", "7").output
        b = run(tmp_path, "report", "--bootstrap-seed", "7").output

        assert a == b


def test_the_labels_probe_verdict_words_name_a_lane_not_a_tier() -> None:
    scripts = str(Path(__file__).resolve().parent.parent / "scripts")
    sys.path.insert(0, scripts)
    import labels_probe

    assert "lane" in labels_probe.VERDICT_WORDS
    assert "tier" not in labels_probe.VERDICT_WORDS
