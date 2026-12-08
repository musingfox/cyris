"""Tests for vote-seeded similarity judging."""

import inspect
import math
import random
import statistics
import subprocess
import sys

import pytest

import cyris.domain.similarity as similarity
from cyris.domain.similarity import (
    MIN_OUTLIER_WINDOW,
    OUTLIER_MARGIN,
    cosine,
    judge,
    nearest_k,
    normalize,
)

pytestmark = pytest.mark.unit


def unit(*parts: float) -> list[float]:
    return normalize(list(parts))


def test_normalize_makes_a_unit_vector():
    v = normalize([3.0, 4.0])
    assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0)


def test_normalize_leaves_a_zero_vector_alone():
    """An all-zero embedding would otherwise divide by zero."""
    assert normalize([0.0, 0.0]) == [0.0, 0.0]


def test_cosine_of_identical_vectors_is_one():
    v = unit(1.0, 2.0, 3.0)
    assert math.isclose(cosine(v, v), 1.0, abs_tol=1e-9)


def test_judge_takes_the_nearest_seed_not_the_average():
    """Averaging two distant seeds lands between them, matching neither."""
    seeds = [unit(1.0, 0.0), unit(0.0, 1.0)]

    [verdict] = judge({"u": unit(1.0, 0.0)}, upvoted=seeds, downvoted=[])

    assert math.isclose(verdict.up_similarity, 1.0, abs_tol=1e-9)


def _window(cosines: list[float]) -> dict[str, list[float]]:
    """Candidates whose cosine to the seed [1, 0] is each value, and nothing else."""
    return {f"u{i}": [c, math.sqrt(1 - c * c)] for i, c in enumerate(cosines)}


_DOWN_BASE = [0.40, 0.41, 0.42, 0.43, 0.44, 0.45, 0.46, 0.47, 0.48]


def test_the_outlier_of_a_window_is_suppressed():
    verdicts = judge(_window([*_DOWN_BASE, 0.58]), [], [[1.0, 0.0]])

    assert [v.url for v in verdicts if v.suppressed] == ["u9"]
    [outlier] = [v for v in verdicts if v.url == "u9"]
    assert math.isclose(outlier.outlier_score, 0.6745 * (0.58 - 0.445) / 0.025, rel_tol=1e-6)


def test_a_value_just_under_the_margin_is_not_suppressed():
    verdicts = judge(_window([*_DOWN_BASE, 0.574]), [], [[1.0, 0.0]])

    assert not any(v.suppressed for v in verdicts)
    assert OUTLIER_MARGIN == 3.5


def test_the_same_outlier_is_suppressed_whatever_the_window_level():
    raised = [c + 0.15 for c in [*_DOWN_BASE, 0.58]]

    base = judge(_window([*_DOWN_BASE, 0.58]), [], [[1.0, 0.0]])
    shifted = judge(_window(raised), [], [[1.0, 0.0]])

    assert [v.url for v in base if v.suppressed] == ["u9"]
    assert [v.url for v in shifted if v.suppressed] == ["u9"]


def test_a_window_of_equal_similarities_suppresses_nothing():
    verdicts = judge(_window([0.9] * 20), [], [[1.0, 0.0]])

    assert not any(v.suppressed for v in verdicts)
    assert all(v.outlier_score is None for v in verdicts)


def test_an_outlier_with_an_upvote_at_least_as_close_is_kept():
    verdicts = judge(
        {**_window([*_DOWN_BASE, 0.58]), "up": [0.60, math.sqrt(1 - 0.36)]},
        upvoted=[[0.60, math.sqrt(1 - 0.36)]],
        downvoted=[[1.0, 0.0]],
    )

    assert not next(v for v in verdicts if v.url == "u9").suppressed


def test_an_outlier_closer_to_an_upvote_than_to_the_downvote_is_not_suppressed():
    window = _window([*_DOWN_BASE, 0.58])

    verdicts = judge(window, upvoted=[window["u9"]], downvoted=[[1.0, 0.0]])

    [outlier] = [v for v in verdicts if v.url == "u9"]
    assert outlier.outlier_score > OUTLIER_MARGIN
    assert outlier.up_similarity > outlier.down_similarity
    assert not outlier.suppressed


def test_an_outlier_as_close_to_an_upvote_as_to_the_downvote_is_not_suppressed():
    verdicts = judge(_window([*_DOWN_BASE, 0.58]), upvoted=[[1.0, 0.0]], downvoted=[[1.0, 0.0]])

    [outlier] = [v for v in verdicts if v.url == "u9"]
    assert outlier.outlier_score > OUTLIER_MARGIN
    assert outlier.up_similarity == outlier.down_similarity
    assert not outlier.suppressed


def test_a_score_of_exactly_the_margin_does_not_suppress():
    # cosine with [1, 0] is the first component: nine ordinary values at 0 and ±s give a
    # median of 0 and a spread of s, so an outlier at 3.5 / 8 scores 0.6745 * 3.5 / 0.6745.
    s = 0.6745 / 8
    window = {f"u{i}": [x, 0.0] for i, x in enumerate([0.0] * 3 + [s] * 3 + [-s] * 3)}
    window["out"] = [OUTLIER_MARGIN / 8, 0.0]

    verdicts = judge(window, [], [[1.0, 0.0]])

    [outlier] = [v for v in verdicts if v.url == "out"]
    assert outlier.outlier_score == OUTLIER_MARGIN
    assert not outlier.suppressed


def test_a_window_below_the_minimum_suppresses_nothing():
    verdicts = judge(_window([*_DOWN_BASE[:8], 0.70]), [], [[1.0, 0.0]])

    assert len(verdicts) == MIN_OUTLIER_WINDOW - 1
    assert not any(v.suppressed for v in verdicts)
    assert all(v.outlier_score is None for v in verdicts)


def test_the_same_shape_at_the_minimum_window_suppresses_the_outlier():
    verdicts = judge(_window([*_DOWN_BASE, 0.70]), [], [[1.0, 0.0]])

    assert len(verdicts) == MIN_OUTLIER_WINDOW == 10
    assert [v.url for v in verdicts if v.suppressed] == ["u9"]


def test_no_downvote_seed_names_no_neighbour_and_suppresses_nothing():
    verdicts = judge(_window([0.5, 0.6]), [], [])

    assert not any(v.suppressed for v in verdicts)
    assert all(v.nearest_down_url is None for v in verdicts)


def test_judge_takes_no_cutoff_parameter():
    assert "threshold" not in inspect.signature(judge).parameters
    assert not hasattr(similarity, "DEFAULT_THRESHOLD")


def test_a_distant_article_survives():
    [verdict] = judge({"u": unit(0.0, 1.0)}, upvoted=[], downvoted=[unit(1.0, 0.0)])

    assert not verdict.suppressed


def test_a_stronger_upvote_match_rescues_an_article():
    """The upvote is the more specific signal; it must not lose to a broader reject."""
    candidate = unit(1.0, 0.05, 0.0)
    [verdict] = judge({"u": candidate}, upvoted=[candidate], downvoted=[unit(1.0, 0.0, 0.0)])

    assert not verdict.suppressed


def test_verdicts_are_ordered_by_net_preference():
    liked, disliked = unit(1.0, 0.0), unit(0.0, 1.0)
    verdicts = judge({"bad": disliked, "good": liked}, upvoted=[liked], downvoted=[disliked])

    assert [v.url for v in verdicts] == ["good", "bad"]


def test_a_verdict_built_without_seed_urls_names_none():
    [verdict] = judge({"u": unit(1.0, 0.0)}, upvoted=[unit(1.0, 0.0)], downvoted=[])

    assert (verdict.nearest_up_url, verdict.nearest_down_url) == (None, None)


def test_seed_urls_name_each_side_s_nearest_without_changing_the_verdict():
    candidate = unit(1.0, 0.3, 0.1)
    up = [unit(0.0, 0.0, 1.0), unit(1.0, 0.2, 0.0)]
    down = [unit(1.0, 0.3, 0.0), unit(0.0, 1.0, 0.0)]

    [plain] = judge({"c": candidate}, up, down)
    [named] = judge(
        {"c": candidate},
        up,
        down,
        upvoted_urls=["up-far", "up-near"],
        downvoted_urls=["down-near", "down-far"],
    )

    assert (named.nearest_up_url, named.nearest_down_url) == ("up-near", "down-near")
    assert (named.up_similarity, named.down_similarity, named.suppressed) == (
        plain.up_similarity,
        plain.down_similarity,
        plain.suppressed,
    )


def _random_units(rng: random.Random, count: int, dims: int = 768) -> list[list[float]]:
    return [normalize([rng.gauss(0.0, 1.0) for _ in range(dims)]) for _ in range(count)]


def _by_hand(candidates, up: dict, down: dict) -> list[tuple]:
    """`judge` in plain loops: (url, up url, up, down url, down, suppressed), ordered."""

    def closest(vector, seeds):
        best_url, best = None, None
        for url, seed in seeds.items():
            score = math.fsum(x * y for x, y in zip(vector, seed, strict=True))
            if best is None or score > best:
                best_url, best = url, score
        return best_url, 0.0 if best is None else best

    rows = [(url, *closest(v, up), *closest(v, down)) for url, v in candidates.items()]
    middle = statistics.median(row[4] for row in rows)
    spread = statistics.median(abs(row[4] - middle) for row in rows)
    judged = [
        (*row, bool(spread) and 0.6745 * (row[4] - middle) / spread > 3.5 and row[2] < row[4])
        for row in rows
    ]
    return sorted(judged, key=lambda row: row[2] - row[4], reverse=True)


@pytest.mark.parametrize("empty_side", [None, "up", "down"])
def test_judge_matches_a_plain_loop_over_every_pair(empty_side):
    rng = random.Random(20261208)
    up = {f"up{i}": v for i, v in enumerate(_random_units(rng, 23))}
    down = {f"down{i}": v for i, v in enumerate(_random_units(rng, 31))}
    candidates = {f"c{i}": v for i, v in enumerate(_random_units(rng, 40))}
    # Two seeds with one vector tie for every candidate, and these three sit near them.
    down["down-again"] = down["down4"]
    for i, noise in enumerate(_random_units(rng, 3)):
        near = [x + 0.5 * y for x, y in zip(down["down4"], noise, strict=True)]
        candidates[f"near{i}"] = normalize(near)
    # Two candidates with one vector tie on net, so they keep their order.
    candidates["c7-again"] = candidates["c7"]
    up = {} if empty_side == "up" else up
    down = {} if empty_side == "down" else down

    verdicts = judge(
        candidates,
        list(up.values()),
        list(down.values()),
        upvoted_urls=list(up),
        downvoted_urls=list(down),
    )

    expected = _by_hand(candidates, up, down)
    assert [(v.url, v.nearest_up_url, v.nearest_down_url, v.suppressed) for v in verdicts] == [
        (url, up_url, down_url, suppressed) for url, up_url, _, down_url, _, suppressed in expected
    ]
    assert [s for v in verdicts for s in (v.up_similarity, v.down_similarity)] == pytest.approx(
        [s for row in expected for s in (row[2], row[4])], rel=0, abs=1e-12
    )
    if empty_side != "down":
        assert {v.url for v in verdicts if v.suppressed} >= {"near0", "near1", "near2"}
        assert {v.nearest_down_url for v in verdicts if v.url.startswith("near")} == {"down4"}


def test_judge_makes_no_per_pair_cosine_call(monkeypatch):
    """A `cosine` per candidate and seed took 84 s in production."""
    monkeypatch.setattr(similarity, "cosine", None)

    [verdict] = judge({"c": [1.0, 0.0]}, [[1.0, 0.0]], [[0.0, 1.0]])

    assert (verdict.up_similarity, verdict.down_similarity) == (1.0, 0.0)


def test_equal_vectors_get_one_cosine_wherever_they_sit():
    """A BLAS product can part two equal vectors by an ulp, which would break each tie."""
    rng = random.Random(2)
    shared, *others = _random_units(rng, 9)
    candidates = {f"c{i}": list(shared) for i in range(13)}
    down = [shared, *others, shared]
    up = [*others[:2], shared]

    verdicts = judge(
        candidates,
        up,
        down,
        upvoted_urls=["a", "b", "up-shared"],
        downvoted_urls=["first", *(f"d{i}" for i in range(8)), "last"],
    )

    assert [v.url for v in verdicts] == list(candidates)
    assert len({s for v in verdicts for s in (v.up_similarity, v.down_similarity)}) == 1
    assert {v.nearest_down_url for v in verdicts} == {"first"}


def test_numpy_is_imported_by_judging_and_not_by_importing_the_module():
    script = (
        "import sys\n"
        "from cyris.domain.similarity import judge\n"
        "assert 'numpy' not in sys.modules\n"
        "judge({'c': [1.0]}, [[1.0]], [])\n"
        "assert 'numpy' in sys.modules\n"
    )

    subprocess.run([sys.executable, "-c", script], check=True)


@pytest.mark.parametrize("seeds", [[[1.0]], [[1.0, 0.0], [1.0]]])
def test_judge_rejects_a_vector_of_another_length(seeds):
    with pytest.raises(ValueError):
        judge({"c": [1.0, 0.0]}, seeds, [])


def test_judge_without_candidates_is_empty():
    assert judge({}, [[1.0]], [], upvoted_urls=["u"], downvoted_urls=[]) == []


_K_SEEDS = {"a": [1.0, 0.0], "b": [0.0, 1.0], "c": [0.8, 0.6]}


def test_nearest_k_names_the_k_closest_seeds_closest_first():
    assert nearest_k([1.0, 0.0], _K_SEEDS, 2) == ["a", "c"]


def test_nearest_k_returns_every_seed_when_fewer_than_k():
    assert nearest_k([1.0, 0.0], _K_SEEDS, 5) == ["a", "c", "b"]


def test_nearest_k_without_seeds_is_empty():
    assert nearest_k([1.0, 0.0], {}, 5) == []


def test_nearest_k_ties_keep_the_seeds_insertion_order():
    seeds = {"x": [0.6, 0.8], "y": [0.6, 0.8]}
    assert nearest_k([1.0, 0.0], seeds, 1) == ["x"]


def test_nearest_k_rejects_a_seed_of_another_length():
    with pytest.raises(ValueError):
        nearest_k([1.0, 0.0], {"a": [1.0]}, 1)
