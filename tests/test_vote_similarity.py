"""Tests for the vote-similarity use case."""

from datetime import UTC, datetime, timedelta

import pytest

from cyris.domain.models import ArticleState, Lane, StoredArticle
from cyris.domain.similarity import normalize
from cyris.service_layer.ports import EmbeddingRejectedError
from cyris.service_layer.vote_similarity import VoteSimilarityReport, judge_by_votes

pytestmark = pytest.mark.unit


def article(url: str, title: str, state=ArticleState.PENDING, triaged=False) -> StoredArticle:
    return StoredArticle(
        url=url,
        original_id=url,
        title=title,
        content="c",
        source_name="Src",
        source_lane=Lane.SKIM,
        published_at=datetime(2026, 8, 9, tzinfo=UTC),
        first_seen_at=datetime(2026, 8, 9, tzinfo=UTC),
        state=state,
        triaged_at=datetime(2026, 8, 9, tzinfo=UTC) if triaged else None,
    )


class FakeStore:
    def __init__(self, rows: list[StoredArticle]) -> None:
        self._rows = rows

    def list_stamped(self, state) -> list[StoredArticle]:
        rows = [a for a in self._rows if a.state == state and a.triaged_at]
        return sorted(rows, key=lambda a: a.triaged_at, reverse=True)


class FakeEmbedder:
    """Maps a title to a vector by its first character, so tests can control distance."""

    # P shares half its length with L, so a threshold sweep crosses it.
    AXES = {
        "L": [1.0, 0.0, 0.0],
        "T": [0.0, 1.0, 0.0],
        "X": [0.0, 0.0, 1.0],
        "P": [0.5, 0.0, 0.866],
    }

    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [normalize(self.AXES.get(t[0], [1.0, 1.0, 1.0])) for t in texts]


async def test_pipeline_verdicts_are_not_seeds():
    """48 of 50 lottery rows were pipeline-accepted; seeding on those inverts the filter."""
    store = FakeStore([article("d", "Lottery draw", ArticleState.REJECTED, triaged=False)])

    report = await judge_by_votes(
        store, FakeEmbedder(), [article("c1", "Lottery again")], max_seeds=200
    )

    assert not report.ran
    assert report.skipped_reason == "no human-voted articles yet"


async def test_an_upvoted_neighbour_is_not_suppressed():
    store = FakeStore(
        [
            article("d", "Lottery draw", ArticleState.REJECTED, triaged=True),
            article("u", "Lottery analysis", ArticleState.ACCEPTED, triaged=True),
        ]
    )

    report = await judge_by_votes(
        store, FakeEmbedder(), [article("c1", "Lottery again")], max_seeds=200
    )

    assert report.suppressed_urls == []
    assert report.upvote_seeds == 1


async def test_embedding_failure_lets_the_digest_through():
    class Broken:
        async def embed(self, texts):
            raise RuntimeError("429 forever")

    store = FakeStore([article("d", "Lottery", ArticleState.REJECTED, triaged=True)])

    report = await judge_by_votes(store, Broken(), [article("c1", "Lottery")], max_seeds=200)

    assert not report.ran
    assert report.suppressed_urls == []
    assert "embedding failed" in report.skipped_reason


async def test_a_refusing_4xx_is_carried_on_the_report_and_a_transient_error_is_not():
    store = FakeStore([article("d", "Lottery", ArticleState.REJECTED, triaged=True)])

    def failing(failure: Exception):
        class Broken:
            async def embed(self, texts):
                raise failure

        return Broken()

    rejected = EmbeddingRejectedError(401, "Unauthorized")
    refused = await judge_by_votes(
        store, failing(rejected), [article("c1", "Lottery")], max_seeds=200
    )
    busy = await judge_by_votes(
        store, failing(RuntimeError("503")), [article("c1", "Lottery")], max_seeds=200
    )

    assert not refused.ran
    assert refused.rejection is rejected
    assert not busy.ran
    assert busy.rejection is None


async def test_a_short_embedding_answer_lets_the_digest_through():
    """An embedder that answers fewer vectors than texts cannot be paired back to URLs."""

    class Short:
        async def embed(self, texts):
            return [normalize([1.0, 0.0])] * (len(texts) - 1)

    store = FakeStore([article("d", "Lottery", ArticleState.REJECTED, triaged=True)])

    report = await judge_by_votes(store, Short(), [article("c1", "Lottery")], max_seeds=200)

    assert not report.ran
    assert "embedding failed" in report.skipped_reason


async def test_an_already_voted_article_is_not_re_judged():
    """It would match its own seed at 1.0 and report a decision already made."""
    voted = article("d", "Lottery draw", ArticleState.REJECTED, triaged=True)
    store = FakeStore([voted])

    report = await judge_by_votes(store, FakeEmbedder(), [voted], max_seeds=200)

    assert not report.ran
    assert report.skipped_reason == "every candidate was already voted on"


async def test_no_candidates_short_circuits_before_any_api_call():
    embedder = FakeEmbedder()

    report = await judge_by_votes(FakeStore([]), embedder, [], max_seeds=200)

    assert not report.ran
    assert embedder.calls == 0


class _OutlierEmbedder:
    """Three downvotes on [1, 0]; each candidate's cosine to them is written in its title."""

    def __init__(self, cosines: dict[str, float]) -> None:
        self._cosines = cosines
        self.usage = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            if text.startswith("S"):
                out.append([1.0, 0.0])
            else:
                c = self._cosines[text]
                out.append([c, (1 - c * c) ** 0.5])
        return out


async def test_the_outlier_among_the_candidates_is_the_only_one_suppressed():
    cosines = {f"C{i}": 0.40 + 0.01 * i for i in range(11)}
    cosines["Out"] = 0.95
    store = FakeStore(
        [article(f"s{i}", f"S{i}", ArticleState.REJECTED, triaged=True) for i in range(3)]
    )
    candidates = [article(title, title) for title in cosines]

    report = await judge_by_votes(store, _OutlierEmbedder(cosines), candidates, max_seeds=200)

    assert report.suppressed_urls == ["Out"]
    assert report.downvote_seeds == 3


async def test_a_threshold_argument_is_refused():
    with pytest.raises(TypeError):
        await judge_by_votes(FakeStore([]), FakeEmbedder(), [], threshold=0.5, max_seeds=5)


def test_max_seeds_has_no_default():
    import inspect

    assert (
        inspect.signature(judge_by_votes).parameters["max_seeds"].default is inspect.Parameter.empty
    )


class SeedGapEmbedder(FakeEmbedder):
    """Embeds a title starting with E to nothing, as a provider does for a text it cannot read."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = await super().embed(texts)
        return [[] if t.startswith("E") else v for t, v in zip(texts, vectors, strict=True)]


async def test_each_verdict_names_the_seed_its_cosine_came_from_past_an_empty_vector():
    store = FakeStore(
        [
            article("u-tech", "Tech upvoted", ArticleState.ACCEPTED, triaged=True),
            article("d-empty", "Empty title", ArticleState.REJECTED, triaged=True),
            article("d-lottery", "Lottery draw", ArticleState.REJECTED, triaged=True),
        ]
    )

    report = await judge_by_votes(
        store, SeedGapEmbedder(), [article("c1", "Lottery again")], max_seeds=200
    )

    verdict = report.verdicts["c1"]
    assert (verdict.nearest_up_url, verdict.nearest_down_url) == ("u-tech", "d-lottery")
    assert report.downvote_seeds == 1


async def test_the_report_keeps_each_side_s_seed_vectors_and_titles():
    store = FakeStore(
        [
            article("u", "Liked title", ArticleState.ACCEPTED, triaged=True),
            article("d", "Disliked title", ArticleState.REJECTED, triaged=True),
        ]
    )
    embedder = FakeEmbedder()

    report = await judge_by_votes(store, embedder, [article("c", "Tech thing")], max_seeds=200)

    assert list(report.up_seed_vectors) == ["u"]
    assert list(report.down_seed_vectors) == ["d"]
    assert report.seed_titles == {"u": "Liked title", "d": "Disliked title"}
    assert embedder.calls == 2


async def test_a_pass_that_did_not_run_keeps_no_seeds():
    report = await judge_by_votes(
        FakeStore([]), FakeEmbedder(), [article("c", "Tech")], max_seeds=5
    )

    assert report.skipped_reason == "no human-voted articles yet"
    assert report.up_seed_vectors == {}
    assert report.seed_titles == {}


async def test_a_seed_with_an_empty_vector_is_kept_nowhere():
    store = FakeStore([article("u-empty", "Empty title", ArticleState.ACCEPTED, triaged=True)])

    report = await judge_by_votes(store, SeedGapEmbedder(), [article("c", "Tech")], max_seeds=5)

    assert "u-empty" not in report.up_seed_vectors
    assert "u-empty" not in report.seed_titles


def test_nearest_titles_names_the_closest_votes_each_way_closest_first():
    report = VoteSimilarityReport(
        candidate_vectors={"c": [1.0, 0.0]},
        up_seed_vectors={"u1": [0.0, 1.0], "u2": [1.0, 0.1], "u3": [1.0, 1.0]},
        down_seed_vectors={"d1": [1.0, 0.5], "d2": [0.0, 1.0]},
        seed_titles={"u1": "U1", "u2": "U2", "u3": "U3", "d1": "D1", "d2": "D2"},
    )

    assert report.nearest_titles("c", 2) == (["U2", "U3"], ["D1", "D2"])


class FakeTopics:
    def __init__(self, topic_of: dict[str, str]) -> None:
        self._topic_of = topic_of

    def topics_of_urls(self, urls: list[str]) -> dict[str, str]:
        return {u: self._topic_of[u] for u in urls if u in self._topic_of}


async def test_a_voted_topic_is_one_seed_however_many_articles_it_holds():
    sand = [
        article(f"s{i}", f"Lottery {i}", ArticleState.REJECTED, triaged=True) for i in range(15)
    ]
    singles = [
        article(f"x{i}", f"Tariff {i}", ArticleState.REJECTED, triaged=True) for i in range(2)
    ]
    store = FakeStore(sand + singles)
    topics = FakeTopics({a.url: "sand" for a in sand})

    report = await judge_by_votes(
        store, FakeEmbedder(), [article("c1", "Lottery again")], max_seeds=3, topics=topics
    )

    assert report.downvote_seeds == 3
    seeds = set(report.down_seed_vectors)
    assert len(seeds & {a.url for a in sand}) == 1
    assert {"x0", "x1"} <= seeds


class BrokenTopics:
    def topics_of_urls(self, urls: list[str]) -> dict[str, str]:
        raise ValueError("topics.json is not JSON")


async def test_an_unreadable_topic_store_seeds_each_voted_url_and_names_why():
    sand = [article(f"s{i}", f"Lottery {i}", ArticleState.REJECTED, triaged=True) for i in range(3)]

    report = await judge_by_votes(
        FakeStore(sand),
        FakeEmbedder(),
        [article("c1", "Lottery again")],
        max_seeds=3,
        topics=BrokenTopics(),
    )

    assert report.ran
    assert report.downvote_seeds == 3
    assert report.topic_dedup_skipped == "topic store failed: ValueError: topics.json is not JSON"


async def test_a_voted_topic_s_other_members_are_not_candidates():
    sand = [article(f"s{i}", f"Lottery {i}", ArticleState.REJECTED, triaged=True) for i in range(3)]
    report = await judge_by_votes(
        FakeStore(sand),
        FakeEmbedder(),
        [*sand, article("c1", "Lottery again")],
        max_seeds=3,
        topics=FakeTopics({a.url: "sand" for a in sand}),
    )

    assert report.downvote_seeds == 1
    assert set(report.candidate_vectors) == {"c1"}


R, A = ArticleState.REJECTED, ArticleState.ACCEPTED


@pytest.mark.parametrize(
    ("rows", "candidates"),
    [
        ([], [article("c", "Lottery again")]),
        ([article("d", "Lottery", R, triaged=True)], []),
    ],
    ids=["no-votes", "no-candidates"],
)
async def test_a_skipped_pass_counts_no_seeds(rows, candidates):
    report = await judge_by_votes(FakeStore(rows), FakeEmbedder(), candidates, max_seeds=5)

    assert not report.ran
    assert (report.upvote_seeds, report.downvote_seeds) == (0, 0)


async def test_the_seeds_are_the_newest_votes():
    at = datetime(2026, 8, 9, tzinfo=UTC)
    old = article("old", "Lottery old", R, triaged=True)
    new = article("new", "Tariff new", R, triaged=True).model_copy(
        update={"triaged_at": at + timedelta(hours=1)}
    )

    report = await judge_by_votes(
        FakeStore([old, new]), FakeEmbedder(), [article("c", "Lottery again")], max_seeds=1
    )

    assert list(report.down_seed_vectors) == ["new"]


async def test_seeds_past_the_first_page_of_one_topics_votes_are_found():
    sand = [article(f"s{i}", f"Lottery {i}", R, triaged=True) for i in range(90)]
    singles = [article(f"x{i}", f"Tariff {i}", R, triaged=True) for i in range(10)]

    report = await judge_by_votes(
        FakeStore(sand + singles),
        FakeEmbedder(),
        [article("c", "Lottery again")],
        max_seeds=5,
        topics=FakeTopics({a.url: "sand" for a in sand}),
    )

    assert report.downvote_seeds == 5


async def test_hundreds_of_seeds_and_candidates_are_judged_with_the_cap_held():
    # Past 256, len() hands back a fresh int each call: counts compare by value, not identity.
    downs = [article(f"d{i}", f"Lottery {i}", R, triaged=True) for i in range(300)]
    candidates = [article(f"c{i}", f"Tariff {i}") for i in range(300)]

    report = await judge_by_votes(
        FakeStore(downs), FakeEmbedder(), candidates, max_seeds=257, topics=FakeTopics({})
    )

    assert report.ran, report.skipped_reason
    assert (report.downvote_seeds, len(report.candidate_vectors)) == (257, 300)


class OffByOneEmbedder(FakeEmbedder):
    """Answers one vector too few or too many on the given call."""

    def __init__(self, call: int, delta: int) -> None:
        super().__init__()
        self.call, self.delta = call, delta

    async def embed(self, texts):
        vectors = await super().embed(texts)
        if self.calls != self.call:
            return vectors
        return vectors[:-1] if self.delta < 0 else [*vectors, normalize([1.0, 0.0, 0.0])]


@pytest.mark.parametrize(
    ("call", "delta"),
    [(1, -1), (1, 1), (2, -1), (2, 1)],
    ids=["seeds-short", "seeds-long", "candidates-short", "candidates-long"],
)
async def test_an_embedder_answering_a_different_count_degrades(call, delta):
    store = FakeStore(
        [article("d", "Lottery draw", R, triaged=True), article("u", "Tariff up", A, triaged=True)]
    )

    report = await judge_by_votes(
        store,
        OffByOneEmbedder(call, delta),
        [article("c1", "Lottery a"), article("c2", "Tariff b")],
        max_seeds=5,
    )

    assert not report.ran
    assert report.skipped_reason.startswith("embedding failed")


class LongerEmbedder(FakeEmbedder):
    """Embeds a title starting with W one dimension longer than the rest.

    Every vector judge_by_votes compares comes from one embedder in one run, so a vector of
    another length is the provider's answer, not a stored seed of another model.
    """

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = await super().embed(texts)
        return [
            normalize([*v, 1.0]) if t.startswith("W") else v
            for t, v in zip(texts, vectors, strict=True)
        ]


@pytest.mark.parametrize("state", [R, A], ids=["downvote", "upvote"])
async def test_a_seed_of_another_length_is_left_out_and_counted(state, caplog):
    store = FakeStore(
        [
            article("w", "Wide seed", state, triaged=True),
            article("d", "Lottery draw", R, triaged=True),
            article("u", "Tariff up", A, triaged=True),
        ]
    )

    with caplog.at_level("WARNING", logger="cyris.service_layer.vote_similarity"):
        report = await judge_by_votes(
            store,
            LongerEmbedder(),
            [article("c1", "Lottery again"), article("c2", "Tariff again")],
            max_seeds=5,
        )

    assert report.ran, report.skipped_reason
    assert "w" not in report.up_seed_vectors | report.down_seed_vectors
    assert "w" not in report.seed_titles
    assert (report.upvote_seeds, report.downvote_seeds) == (1, 1)
    assert (report.mismatched_seeds, report.mismatched_candidates) == (1, 0)
    assert report.mismatched_lengths == [4]
    assert report.mismatched_urls == {"w": 4}
    assert report.verdicts["c1"].nearest_down_url == "d"
    assert (
        "left out 1 seed(s) and 0 candidate(s) not of length 3, which most vectors share: w (4)"
    ) in caplog.text


async def test_a_candidate_of_another_length_than_the_others_is_not_judged():
    store = FakeStore([article("d", "Lottery draw", R, triaged=True)])
    candidates = [article("c1", "Lottery again"), article("c2", "Tariff b"), article("w", "Wide")]

    report = await judge_by_votes(store, LongerEmbedder(), candidates, max_seeds=5)

    assert set(report.verdicts) == set(report.candidate_vectors) == {"c1", "c2"}
    assert (report.mismatched_seeds, report.mismatched_candidates) == (0, 1)
    assert report.mismatched_urls == {"w": 4}
    assert report.suppressed_urls == []


async def test_an_odd_candidate_first_of_two_does_not_set_the_length():
    """A tie among the candidates is settled by the seeds, which share the good length."""
    store = FakeStore(
        [article("d", "Lottery draw", R, triaged=True), article("u", "Tariff up", A, triaged=True)]
    )
    candidates = [article("w", "Wide first"), article("c1", "Lottery again")]

    report = await judge_by_votes(store, LongerEmbedder(), candidates, max_seeds=5)

    assert report.ran, report.skipped_reason
    assert set(report.verdicts) == {"c1"}
    assert (report.upvote_seeds, report.downvote_seeds) == (1, 1)
    assert (report.mismatched_seeds, report.mismatched_candidates) == (0, 1)
    assert report.mismatched_lengths == [4]


async def test_odd_candidates_in_the_majority_of_a_few_are_still_the_ones_left_out():
    store = FakeStore(
        [
            article("d", "Lottery draw", R, triaged=True),
            article("d2", "Lottery result", R, triaged=True),
            article("u", "Tariff up", A, triaged=True),
        ]
    )
    candidates = [article("w1", "Wide a"), article("w2", "Wide b"), article("c1", "Lottery again")]

    report = await judge_by_votes(store, LongerEmbedder(), candidates, max_seeds=5)

    assert report.ran, report.skipped_reason
    assert set(report.verdicts) == {"c1"}
    assert (report.mismatched_seeds, report.mismatched_candidates) == (0, 2)
    assert report.mismatched_urls == {"w1": 4, "w2": 4}


async def test_a_seed_and_a_candidate_both_odd_in_one_run_are_both_left_out():
    store = FakeStore(
        [
            article("w", "Wide seed", R, triaged=True),
            article("d", "Lottery draw", R, triaged=True),
            article("u", "Tariff up", A, triaged=True),
        ]
    )
    candidates = [article("c1", "Lottery again"), article("c2", "Tariff b"), article("wc", "Wide")]

    report = await judge_by_votes(store, LongerEmbedder(), candidates, max_seeds=5)

    assert report.ran, report.skipped_reason
    assert set(report.verdicts) == {"c1", "c2"}
    assert (report.upvote_seeds, report.downvote_seeds) == (1, 1)
    assert (report.mismatched_seeds, report.mismatched_candidates) == (1, 1)
    assert report.mismatched_urls == {"w": 4, "wc": 4}


async def test_the_left_out_urls_named_are_capped():
    store = FakeStore(
        [article(f"w{i}", f"Wide seed {i}", R, triaged=True) for i in range(7)]
        + [article("d", "Lottery draw", R, triaged=True)]
    )
    candidates = [article(f"c{i}", f"Lottery {i}") for i in range(9)]

    report = await judge_by_votes(store, LongerEmbedder(), candidates, max_seeds=20)

    assert report.mismatched_seeds == 7
    assert len(report.mismatched_urls) == 5


async def test_no_seed_of_the_common_length_skips_the_pass():
    """One seed against one candidate is a tie, which the candidates' length wins."""
    store = FakeStore([article("w", "Wide seed", R, triaged=True)])

    report = await judge_by_votes(
        store, LongerEmbedder(), [article("c1", "Lottery again")], max_seeds=5
    )

    assert not report.ran
    assert report.skipped_reason == "no seed embedded to the length most vectors share"
    assert report.verdicts == {}
    assert report.mismatched_seeds == 1
    assert report.mismatched_urls == {"w": 4}
