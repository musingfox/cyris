"""Scoring the filter and the embedding preference against the blind labels."""

from types import SimpleNamespace

import pytest

from cyris.adapters.store.blind_labels import LabeledRow, Vote
from cyris.diagnostics.blind_labels import (
    Measures,
    auc,
    bootstrap_measures,
    filter_score,
    interval,
    mean_measures,
    measure,
    pooled_replicates,
    preference_scores,
    top_kept,
)
from cyris.domain.models import ArticleState
from cyris.domain.similarity import normalize

pytestmark = pytest.mark.unit

KEPT, REJECTED = ArticleState.ACCEPTED, ArticleState.REJECTED


def labeled(n_up: int, n_down: int, state: ArticleState, *, size: int, news=False, tag=""):
    return [
        LabeledRow(
            url=f"{tag}{state}-{i}",
            title="",
            news=news,
            pipeline_state=state,
            stratum_size=size,
            up=i < n_up,
        )
        for i in range(n_up + n_down)
    ]


class TestFilterScore:
    def test_a_sample_drawn_whole_is_plain_precision_and_recall(self) -> None:
        rows = labeled(3, 1, KEPT, size=4) + labeled(1, 3, REJECTED, size=4)

        score = filter_score(rows)

        assert (score.labeled, score.precision, score.recall) == (8, 0.75, 0.75)

    def test_each_stratum_counts_by_its_share_of_the_pool(self) -> None:
        # Each labeled rejected row stands for ten in the pool, each kept row for one.
        rows = labeled(3, 1, KEPT, size=4) + labeled(1, 3, REJECTED, size=40)

        score = filter_score(rows)

        assert score.precision == 0.75
        assert score.recall == pytest.approx(3 / 13)

    def test_strata_are_weighted_apart_by_news_as_well(self) -> None:
        rows = labeled(1, 1, KEPT, size=2, news=True, tag="n") + labeled(
            1, 1, KEPT, size=20, news=False, tag="o"
        )

        # Kept and up: 1 x 1 news, 1 x 10 non-news, out of 2 + 20 kept.
        assert filter_score(rows).precision == pytest.approx(11 / 22)

    def test_a_stratum_labeled_at_an_uneven_rate_still_counts_by_its_pool_share(self) -> None:
        # Kept: 5 labeled of a pool of 10, each standing for 2. Rejected: 2 of 7, each for 3.5.
        rows = labeled(3, 2, KEPT, size=10) + labeled(1, 1, REJECTED, size=7)

        score = filter_score(rows)

        kept_up = 3 * 10 / 5
        assert score.labeled == 7
        assert score.precision == pytest.approx(kept_up / 10)
        assert score.recall == pytest.approx(kept_up / (kept_up + 1 * 7 / 2))

    def test_a_pending_row_is_kept_like_an_accepted_one(self) -> None:
        rows = labeled(1, 0, ArticleState.PENDING, size=1) + labeled(1, 0, REJECTED, size=1)

        assert filter_score(rows).recall == 0.5

    def test_without_a_kept_row_or_an_upvote_the_ratio_is_undefined(self) -> None:
        assert filter_score(labeled(0, 2, REJECTED, size=2)).precision is None
        assert filter_score(labeled(0, 2, KEPT, size=2)).recall is None
        assert filter_score([]).labeled == 0


class TestAuc:
    def test_a_perfect_ranking_is_one_and_its_reverse_zero(self) -> None:
        assert auc([0.9, 0.8, 0.1], [True, True, False]) == 1.0
        assert auc([0.1, 0.2, 0.9], [True, True, False]) == 0.0

    def test_a_tie_between_classes_counts_half(self) -> None:
        assert auc([0.5, 0.5], [True, False]) == 0.5

    def test_a_tie_between_scores_computed_apart_counts_half(self) -> None:
        # Two equal scores that are not one object, as two items with the same title embed.
        assert auc([float("0.5"), float("0.5")], [True, False]) == 0.5

    def test_one_class_alone_has_no_auc(self) -> None:
        assert auc([0.1, 0.2], [True, True]) is None

    def test_a_weight_scales_each_pair_by_the_product_of_its_rows(self) -> None:
        # The 0.9 beats the 0.5 (weight 1 x 2); the 0.1 loses to it (weight 3 x 2): 2 of 8.
        assert auc([0.9, 0.1, 0.5], [True, True, False], [1, 3, 2]) == 0.25

    def test_equal_weights_are_the_plain_auc(self) -> None:
        scores, positives = [0.9, 0.1, 0.5, 0.5], [True, True, False, True]

        assert auc(scores, positives, [2, 2, 2, 2]) == auc(scores, positives)


def stratified(kept_down_score: float | None = 0.85):
    """Two strata drawn at different rates, two rows labeled in each: weights 2 and 3.

    The rejected-up row is the best scored. The kept-down row's score is the knob.
    """
    rows = [
        *labeled(1, 1, KEPT, size=4, tag="k"),  # k-0 up, k-1 down: each stands for 2
        *labeled(1, 1, REJECTED, size=6, tag="r"),  # r-0 up, r-1 down: each stands for 3
    ]
    names = [f"{KEPT}-0", f"{KEPT}-1", f"{REJECTED}-0", f"{REJECTED}-1"]
    scores = {"k" + names[0]: 0.8, "r" + names[2]: 0.9, "r" + names[3]: 0.1}
    if kept_down_score is not None:
        scores["k" + names[1]] = kept_down_score
    return rows, scores


class TestTopKept:
    def test_the_best_scored_rows_are_kept(self) -> None:
        rows = labeled(1, 2, KEPT, size=3)

        flags = top_kept(rows, {rows[0].url: 0.2, rows[1].url: 0.9, rows[2].url: 0.5}, 2)

        assert flags == [False, True, True]

    def test_an_unscored_row_ranks_below_even_the_worst_score(self) -> None:
        rows = labeled(1, 2, KEPT, size=3)

        flags = top_kept(rows, {rows[1].url: -5.0}, 1)

        assert flags == [False, True, False]

    def test_equal_scores_keep_the_order_the_rows_came_in(self) -> None:
        rows = labeled(2, 1, KEPT, size=3)

        assert top_kept(rows, dict.fromkeys((r.url for r in rows), 0.5), 2) == [True, True, False]

    def test_a_count_of_zero_keeps_nothing(self) -> None:
        rows = labeled(1, 1, KEPT, size=2)

        assert top_kept(rows, {rows[0].url: 1.0}, 0) == [False, False]


class TestMeasure:
    def test_the_preference_is_held_to_the_count_the_filter_kept(self) -> None:
        rows, scores = stratified(kept_down_score=0.2)

        m = measure(rows, scores)

        # The filter keeps the two kept rows: precision 2 of 4, recall 2 of 2 + 3.
        assert (m.labeled, m.kept) == (4, 2)
        assert (m.filter_precision, m.filter_recall) == (0.5, 0.4)
        # Top two by score are the two upvotes: precision 5 of 5, recall 5 of 5.
        assert (m.pref_precision, m.pref_recall) == (1.0, 1.0)
        assert m.precision_diff == pytest.approx(0.5)
        assert m.recall_diff == pytest.approx(0.6)
        assert m.auc == 1.0

    def test_the_auc_weighs_each_pair_by_stratum_share(self) -> None:
        rows, scores = stratified(kept_down_score=0.85)

        m = measure(rows, scores)

        # Positives 0.9 (3) and 0.8 (2); negatives 0.85 (2) and 0.1 (3): 21 of 25.
        assert m.auc == pytest.approx(0.84)
        # The top two are the rejected up (weight 3) and the kept down (weight 2).
        assert m.pref_precision == pytest.approx(0.6)
        assert m.pref_recall == pytest.approx(0.6)

    def test_a_row_the_embedder_could_not_score_ranks_last_but_is_still_weighed(self) -> None:
        rows, scores = stratified(kept_down_score=None)

        m = measure(rows, scores)

        # Top two are the 0.9 and the 0.8, both upvotes; the unscored down row is not kept.
        assert (m.pref_precision, m.pref_recall) == (1.0, 1.0)
        # Over the three scored rows the kept stratum has one row, standing for 4.
        assert m.auc == 1.0

    def test_a_difference_is_undefined_where_either_side_is(self) -> None:
        rows = labeled(0, 2, KEPT, size=2)

        m = measure(rows, {})

        assert m.filter_recall is None
        assert m.recall_diff is None
        assert m.auc is None


class TestBootstrapMeasures:
    def test_it_is_seeded(self) -> None:
        rows, scores = stratified()

        again = bootstrap_measures(rows, scores, resamples=20, seed=4)

        assert bootstrap_measures(rows, scores, resamples=20, seed=4) == again
        assert bootstrap_measures(rows, scores, resamples=20, seed=5) != again

    def test_every_resample_keeps_the_strata_counts_and_so_the_kept_count(self) -> None:
        rows, scores = stratified()

        resamples = bootstrap_measures(rows, scores, resamples=30, seed=1)

        assert len(resamples) == 30
        assert {(m.labeled, m.kept) for m in resamples} == {(4, 2)}

    def test_the_filter_and_the_preference_share_each_resample(self) -> None:
        # Scores that rank the kept rows first: the preference keeps what the filter keeps,
        # so a resample that moves one moves the other and their difference is exactly zero.
        rows = labeled(2, 2, KEPT, size=8, tag="k") + labeled(2, 2, REJECTED, size=8, tag="r")
        scores = {r.url: 1.0 if r.pipeline_state == KEPT else 0.0 for r in rows}

        resamples = bootstrap_measures(rows, scores, resamples=25, seed=3)

        assert {m.precision_diff for m in resamples} == {0.0}
        assert {m.recall_diff for m in resamples} == {0.0}
        assert len({m.filter_precision for m in resamples}) > 1


class TestPooling:
    def test_the_pool_is_the_equal_weight_mean_whatever_each_draws_size(self) -> None:
        a = Measures(100, 40, 0.5, 0.2, 0.6, 0.3, 0.8, 0.1, 0.1)
        b = Measures(10, 4, 0.7, 0.4, 0.8, 0.5, 0.6, 0.1, 0.1)

        pooled = mean_measures([a, b])

        assert (pooled.labeled, pooled.kept) == (110, 44)
        assert pooled.filter_precision == pytest.approx(0.6)
        assert pooled.auc == pytest.approx(0.7)

    def test_a_metric_undefined_in_one_draw_is_the_mean_of_the_others(self) -> None:
        a = Measures(5, 2, 0.5, None, 0.6, None, None, 0.1, None)
        b = Measures(5, 2, 0.7, 0.4, 0.8, 0.5, 0.6, 0.1, 0.1)

        pooled = mean_measures([a, b])

        assert pooled.filter_precision == pytest.approx(0.6)
        assert pooled.filter_recall == 0.4
        assert pooled.auc == 0.6

    def test_resample_k_of_the_pool_averages_resample_k_of_each_draw(self) -> None:
        def at(value: float) -> Measures:
            return Measures(1, 1, value, value, value, value, value, value, value)

        pooled = pooled_replicates([[at(0.8), at(0.6)], [at(1.0), at(0.4)]])

        assert [round(m.auc, 6) for m in pooled] == [0.9, 0.5]

    def test_the_interval_is_the_2_5th_and_97_5th_percentile(self) -> None:
        assert interval([float(i) for i in range(41)]) == (1.0, 39.0)

    def test_an_undefined_resample_is_left_out_of_the_interval(self) -> None:
        values: list[float | None] = [None, *map(float, range(41)), None]

        assert interval(values) == (1.0, 39.0)

    @pytest.mark.parametrize("values", [[], [0.5], [None, 0.5, None]])
    def test_fewer_than_two_defined_resamples_have_no_interval(self, values) -> None:
        assert interval(values) is None


VECTORS = {
    "liked": [1.0, 0.0],
    "disliked": [0.0, 1.0],
    "near liked": [0.9, 0.1],
    "near disliked": [0.2, 0.9],
}


class FakeEmbedder:
    def __init__(self) -> None:
        self.payloads: list[list[str]] = []
        self.usage = SimpleNamespace(as_dict=dict)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.payloads.append(list(texts))
        return [normalize(VECTORS[t]) for t in texts]


async def test_preference_is_the_nearest_upvote_minus_the_nearest_downvote() -> None:
    embedder = FakeEmbedder()
    items = {"a": "near liked", "b": "near disliked"}
    votes = [Vote("u", "liked", up=True), Vote("d", "disliked", up=False)]

    scores = await preference_scores(embedder, items, votes)

    assert scores["a"] > 0 > scores["b"]
    up, down = normalize([1.0, 0.0]), normalize([0.0, 1.0])
    a = normalize(VECTORS["near liked"])
    assert scores["a"] == pytest.approx(
        sum(x * y for x, y in zip(a, up, strict=True))
        - sum(x * y for x, y in zip(a, down, strict=True))
    )
    assert embedder.payloads == [["liked", "disliked"], ["near liked", "near disliked"]]


class WideEmbedder(FakeEmbedder):
    """Embeds a text starting with "wide" one dimension longer than the rest."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.payloads.append(list(texts))
        return [
            normalize([1.0, 0.0, 1.0]) if t.startswith("wide") else normalize(VECTORS[t])
            for t in texts
        ]


async def test_a_vote_and_an_item_embedded_to_another_length_are_both_left_out() -> None:
    items = {"a": "near liked", "b": "near disliked", "w": "wide item"}
    votes = [
        Vote("u", "liked", up=True),
        Vote("d", "disliked", up=False),
        Vote("x", "wide liked", up=True),
    ]

    scores = await preference_scores(WideEmbedder(), items, votes)

    assert set(scores) == {"a", "b"}
    assert scores["a"] > 0 > scores["b"]


async def test_an_odd_item_first_of_two_does_not_set_the_length() -> None:
    """A tie among the items is settled by the votes, which share the good length."""
    items = {"w": "wide item", "a": "near liked"}
    votes = [Vote("u", "liked", up=True), Vote("d", "disliked", up=False)]

    scores = await preference_scores(WideEmbedder(), items, votes)

    assert set(scores) == {"a"}
    assert scores["a"] > 0
