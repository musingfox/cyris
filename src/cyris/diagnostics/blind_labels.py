"""Blind labels on the filter's candidates: draw the sample, then score the filter
and the embedding preference against what the reader answered, draw by draw and pooled.

Off the pipeline, like the rest of `diagnostics/`: nothing here changes a digest.
The sample is stratified by news versus non-news and by the pipeline's verdict,
kept versus rejected, so the rejected rows a reader never sees are labeled too.
"""

from __future__ import annotations

import random
import statistics
from collections import Counter
from dataclasses import dataclass

from cyris.adapters.store.blind_labels import LabeledRow, PoolRow, SampleRow, Vote
from cyris.domain.models import ArticleState
from cyris.domain.similarity import commonest_length, judge
from cyris.service_layer.ports import Embedder

# (news, pipeline-rejected), in the fixed order a shortfall is handed round.
STRATA = ((True, False), (True, True), (False, False), (False, True))


def stratum_of(news: bool, state: ArticleState) -> tuple[bool, bool]:
    return news, state == ArticleState.REJECTED


def draw_sample(pool: list[PoolRow], *, size: int, min_rejected: int, seed: int) -> list[SampleRow]:
    """Draw `size` rows, an equal share from each stratum, in a seeded order.

    A stratum with fewer rows than its share gives the rest to the others, one
    row at a time in `STRATA` order. The order the page shows them in is
    shuffled across strata, because an order grouped by stratum would tell the
    reader the verdict the page hides. The same pool and seed draw the same
    sample in the same order, whatever order the pool arrives in.
    """
    if not pool:
        raise ValueError("no filter candidate in the pool")
    cells: dict[tuple[bool, bool], list[PoolRow]] = {key: [] for key in STRATA}
    for row in sorted(pool, key=lambda r: r.url):
        cells[stratum_of(row.news, row.state)].append(row)

    quota = dict.fromkeys(STRATA, 0)
    remaining = min(size, len(pool))
    while remaining:
        for key in STRATA:
            if remaining and quota[key] < len(cells[key]):
                quota[key] += 1
                remaining -= 1

    rejected = sum(quota[key] for key in STRATA if key[1])
    if rejected < min_rejected:
        raise ValueError(
            f"the pool yields {rejected} pipeline-rejected rows, and the sample needs "
            f"at least {min_rejected}: widen the pool or lower the minimum"
        )

    rng = random.Random(seed)
    drawn = [(row, len(cells[key])) for key in STRATA for row in rng.sample(cells[key], quota[key])]
    rng.shuffle(drawn)
    return [
        SampleRow(
            url=row.url,
            position=position,
            news=row.news,
            pipeline_state=row.state,
            stratum_size=stratum_size,
        )
        for position, (row, stratum_size) in enumerate(drawn)
    ]


@dataclass(frozen=True)
class FilterScore:
    labeled: int
    precision: float | None
    recall: float | None


def _weights(rows: list[LabeledRow]) -> list[float]:
    """What each labeled row stands for in the pool: its stratum's pool size over the
    rows of that stratum labeled here, since each stratum was drawn at its own rate."""
    labeled_in = Counter(stratum_of(r.news, r.pipeline_state) for r in rows)
    return [r.stratum_size / labeled_in[stratum_of(r.news, r.pipeline_state)] for r in rows]


def precision_recall(rows: list[LabeledRow], kept: list[bool]) -> tuple[float | None, float | None]:
    """Weighted precision and recall of keeping the rows flagged in `kept`, an upvote
    being the positive. None where the ratio has nothing below it."""
    kept_weight = kept_up = up = 0.0
    for r, w, k in zip(rows, _weights(rows), kept, strict=True):
        kept_weight += w * k
        kept_up += w * k * r.up
        up += w * r.up
    return (kept_up / kept_weight if kept_weight else None, kept_up / up if up else None)


def filter_kept(rows: list[LabeledRow]) -> list[bool]:
    """Which rows the filter kept: those it did not reject."""
    return [not stratum_of(r.news, r.pipeline_state)[1] for r in rows]


def filter_score(rows: list[LabeledRow]) -> FilterScore:
    """The filter's keep against the labels, an upvote being the positive.

    Each stratum was drawn at its own rate, so each labeled row stands for its
    stratum's pool size over the rows of that stratum labeled here: the result
    estimates the pool, not the sample. None where the ratio has nothing below it.
    """
    precision, recall = precision_recall(rows, filter_kept(rows))
    return FilterScore(labeled=len(rows), precision=precision, recall=recall)


def top_kept(rows: list[LabeledRow], scores: dict[str, float], count: int) -> list[bool]:
    """Flag the `count` best-scored rows; one the embedder could not score ranks below
    every scored row, and equal scores keep the order the rows came in."""
    order = sorted(
        range(len(rows)),
        key=lambda i: (rows[i].url not in scores, -scores.get(rows[i].url, 0.0)),
    )
    chosen = set(order[:count])
    return [i in chosen for i in range(len(rows))]


def auc(
    scores: list[float], positives: list[bool], weights: list[float] | None = None
) -> float | None:
    """How often a positive outscores a negative, a tie counting half; None with one class.

    With `weights`, each pair counts the product of its two rows' weights.
    """
    w = weights if weights is not None else [1.0] * len(scores)
    pos = [(s, x) for s, p, x in zip(scores, positives, w, strict=True) if p]
    neg = [(s, x) for s, p, x in zip(scores, positives, w, strict=True) if not p]
    if not pos or not neg:
        return None
    wins = sum(wp * wn * ((p > n) + 0.5 * (p == n)) for p, wp in pos for n, wn in neg)
    total = sum(wp for _, wp in pos) * sum(wn for _, wn in neg)
    return wins / total if total else None


@dataclass(frozen=True)
class Measures:
    """One draw's result, or a resample's, or the pooled mean of several.

    `filter_*` is the filter's keep; `pref_*` is the embedding preference keeping the
    same number of rows (`kept`, raw) its best scores pick; `*_diff` is preference
    minus filter. `auc` is the preference's, over the scored rows.
    """

    labeled: int
    kept: int
    filter_precision: float | None
    filter_recall: float | None
    pref_precision: float | None
    pref_recall: float | None
    auc: float | None
    precision_diff: float | None
    recall_diff: float | None


# The fields a pooled mean and an interval cover, in the order the report prints them.
METRICS = (
    "filter_precision",
    "filter_recall",
    "pref_precision",
    "pref_recall",
    "auc",
    "precision_diff",
    "recall_diff",
)


def _minus(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def measure(rows: list[LabeledRow], scores: dict[str, float]) -> Measures:
    """Score one draw's labeled rows: the filter, and the preference at the filter's count.

    The AUC weights each scored row by its stratum's share among the scored rows.
    """
    flags = filter_kept(rows)
    filter_p, filter_r = precision_recall(rows, flags)
    kept = sum(flags)
    pref_p, pref_r = precision_recall(rows, top_kept(rows, scores, kept))
    scored = [r for r in rows if r.url in scores]
    return Measures(
        labeled=len(rows),
        kept=kept,
        filter_precision=filter_p,
        filter_recall=filter_r,
        pref_precision=pref_p,
        pref_recall=pref_r,
        auc=auc([scores[r.url] for r in scored], [r.up for r in scored], _weights(scored)),
        precision_diff=_minus(pref_p, filter_p),
        recall_diff=_minus(pref_r, filter_r),
    )


def bootstrap_measures(
    rows: list[LabeledRow], scores: dict[str, float], *, resamples: int, seed: int
) -> list[Measures]:
    """`measure` over `resamples` resamples of one draw, drawn with `seed`.

    Stratified: each stratum is resampled within itself, at the size it was labeled, so
    every resample keeps the draw's weights and the filter's kept count. The filter and
    the preference are measured on the same resample, which is what pairs their difference.
    """
    rng = random.Random(seed)
    cells: dict[tuple[bool, bool], list[LabeledRow]] = {}
    for r in rows:
        cells.setdefault(stratum_of(r.news, r.pipeline_state), []).append(r)
    out = []
    for _ in range(resamples):
        picked = [rng.choice(cell) for cell in cells.values() for _ in cell]
        out.append(measure(picked, scores))
    return out


def mean_measures(parts: list[Measures]) -> Measures:
    """The equal-weight mean over draws of each metric, over the draws where it is defined.

    `labeled` and `kept` are sums, which is what the pooled section counts.
    """

    def mean(name: str) -> float | None:
        values = [v for p in parts if (v := getattr(p, name)) is not None]
        return statistics.fmean(values) if values else None

    return Measures(
        labeled=sum(p.labeled for p in parts),
        kept=sum(p.kept for p in parts),
        **{name: mean(name) for name in METRICS},
    )


def interval(values: list[float | None]) -> tuple[float, float] | None:
    """The 2.5th and 97.5th percentiles of the resamples where the metric is defined;
    fewer than two of those mean no interval."""
    defined = [v for v in values if v is not None]
    if len(defined) < 2:
        return None
    low, *_, high = statistics.quantiles(defined, n=40, method="inclusive")
    return low, high


def intervals(replicates: list[Measures]) -> dict[str, tuple[float, float] | None]:
    return {name: interval([getattr(m, name) for m in replicates]) for name in METRICS}


def pooled_replicates(per_draw: list[list[Measures]]) -> list[Measures]:
    """Resample k of the pool is resample k of every draw, each drawn within itself, averaged."""
    return [mean_measures(list(group)) for group in zip(*per_draw, strict=True)]


async def preference_scores(
    embedder: Embedder, items: dict[str, str], votes: list[Vote]
) -> dict[str, float]:
    """Each item's cosine to its nearest upvote minus its nearest downvote, by title.

    `items` maps URL to title; `votes` are the seeds, which the caller has already
    stripped of every sampled URL so no label scores itself. Titles only, as every
    measurement in ADR-0006 embedded. An item or vote the embedder answers empty
    for, or at another length than most items and votes, is left out.
    """
    seed_vectors = await embedder.embed([v.title for v in votes])
    item_vectors = await embedder.embed(list(items.values()))
    candidates = {url: vec for url, vec in zip(items, item_vectors, strict=True) if vec}
    # Over items and votes together, as `judge_by_votes` counts it; a tie goes to the items.
    length = commonest_length([*candidates.values(), *(vec for vec in seed_vectors if vec)])
    candidates = {url: vec for url, vec in candidates.items() if len(vec) == length}
    paired = [(v, vec) for v, vec in zip(votes, seed_vectors, strict=True) if len(vec) == length]
    up = {v.url: vec for v, vec in paired if vec and v.up}
    down = {v.url: vec for v, vec in paired if vec and not v.up}
    verdicts = judge(
        candidates,
        list(up.values()),
        list(down.values()),
        upvoted_urls=list(up),
        downvoted_urls=list(down),
    )
    return {v.url: v.net for v in verdicts}
