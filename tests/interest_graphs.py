"""Synthetic interest graphs for the interest map's tests, each drawn from a seed.

Tags are `t00` to `t59`, or generic technical words as long as a reader's real tags run; no
graph holds a reader's data. `GRAPHS` maps each name to its tags in page order, each tag's
group, and its edges as (a, b) pairs.
"""

import random
from itertools import combinations

# Generic technical words, as long as a reader's real tags run, for the graphs of long labels.
WORDS = [
    "durable-objects",
    "web-performance",
    "observability",
    "fine-tuning",
    "transformers",
    "benchmarks",
    "inference",
    "safety",
    "prompting",
    "postgres",
    "d1",
    "kubernetes",
    "webassembly",
    "rust",
    "typescript",
    "distributed-systems",
    "compilers",
    "garbage-collection",
    "databases",
    "sqlite",
    "edge-computing",
    "caching",
    "cdn",
    "http3",
    "quic",
    "tls",
    "cryptography",
    "open-source",
    "licensing",
    "accessibility",
    "css",
    "browsers",
    "javascript",
    "python",
    "machine-learning",
    "embeddings",
    "vector-search",
    "retrieval",
    "agents",
    "evaluation",
    "interpretability",
    "alignment",
    "gpus",
    "hardware",
    "networking",
    "linux",
    "containers",
    "serverless",
    "queues",
    "streaming",
    "kafka",
    "observability-tools",
    "tracing",
    "logging",
    "incident-response",
    "security",
    "supply-chain",
    "package-managers",
    "testing",
    "data-pipelines",
]


def cooccurring(n: int, groups: int, seed: int, *, hub: bool = False, mixed: float = 0.1):
    """Articles of 2 to 4 tags, each from one group but a `mixed` share from any, until every tag
    has been seen and there are at least 2n articles; with `hub`, half of them also carry t00."""
    rng = random.Random(seed)
    tags = [f"t{i:02d}" for i in range(n)]
    # Tag order interleaves the groups, so no group starts out together.
    group = {tag: i % groups for i, tag in enumerate(tags)}
    members = {g: [tag for tag in tags if group[tag] == g] for g in range(groups)}
    pairs: set[tuple[str, str]] = set()
    covered: set[str] = set()
    articles = 0
    while len(covered) < n or articles < 2 * n:
        articles += 1
        k = rng.randint(2, 4)
        if rng.random() < mixed:
            chosen = set(rng.sample(tags, k))
        else:
            g = rng.randrange(groups)
            chosen = set(rng.sample(members[g], min(k, len(members[g]))))
        if hub and rng.random() < 0.5:
            chosen.add("t00")
        covered |= chosen
        pairs |= set(combinations(sorted(chosen), 2))
    return {"tags": tags, "group": group, "edges": sorted(pairs)}


def sparse(n: int) -> dict[str, dict]:
    """Two random trees, one per group; disjoint pairs; the trees with their last third alone."""
    rng = random.Random(500 + n)
    tags = [f"t{i:02d}" for i in range(n)]
    group = {tag: i % 2 for i, tag in enumerate(tags)}
    edges: set[tuple[str, str]] = set()
    for g in (0, 1):
        m = [tag for tag in tags if group[tag] == g]
        for i in range(1, len(m)):
            edges.add(tuple(sorted((m[i], m[rng.randrange(i)]))))
    half = n // 2
    alone = f"t{2 * n // 3:02d}"
    return {
        f"trees-{n}": {"tags": tags, "group": group, "edges": sorted(edges)},
        f"pairs-{n}": {
            "tags": tags,
            "group": {tag: i % half for i, tag in enumerate(tags)},
            "edges": [(tags[i], tags[i + half]) for i in range(half)],
        },
        f"isolated-{n}": {
            "tags": tags,
            "group": group,
            "edges": sorted(e for e in edges if e[0] < alone and e[1] < alone),
        },
    }


def worded(graph: dict) -> dict:
    """`graph` with each `tNN` tag renamed to the NNth word."""
    word = {tag: WORDS[int(tag[1:])] for tag in graph["tags"]}
    return {
        "tags": [word[tag] for tag in graph["tags"]],
        "group": {word[tag]: g for tag, g in graph["group"].items()},
        "edges": [(word[a], word[b]) for a, b in graph["edges"]],
    }


def long_tagged(n: int, seed: int, *, shortest: int = 15, longest: int = 26, share: float = 0.08):
    """`n` tags of `shortest` to `longest` characters, two words joined and cut to length, with
    each pair of tags co-occurring at random with probability `share`, in one group."""
    rng = random.Random(seed)
    tags = []
    for i in range(n):
        joined = "-".join(WORDS[(k * i + j) % len(WORDS)] for k, j in ((1, 0), (7, 3), (11, 5)))
        tags.append(joined[: rng.randint(shortest, longest)].rstrip("-"))
    tags = [tag if len(tag) >= shortest else tag + "x" * (shortest - len(tag)) for tag in tags]
    edges = [(a, b) for a, b in combinations(tags, 2) if rng.random() < share]
    return {"tags": tags, "group": dict.fromkeys(tags, 0), "edges": edges}


def _graphs() -> dict[str, dict]:
    graphs = {}
    for n in (10, 15, 30, 45, 60):
        graphs[f"two-{n}"] = cooccurring(n, 2, n)
        graphs[f"three-{n}"] = cooccurring(n, 3, 100 + n)
        graphs[f"hub-{n}"] = cooccurring(n, 1, 200 + n, hub=True, mixed=1.0)
    for n in (15, 30, 45, 60):
        graphs.update(sparse(n))
    graphs["words-36"] = worded(cooccurring(36, 3, 900))
    graphs["words-60"] = worded(cooccurring(60, 3, 960))
    graphs["long-60"] = long_tagged(60, 1060)
    graphs["one-overlong"] = {
        "tags": ["t" * 85, "t01", "t02"],
        "group": {"t" * 85: 0, "t01": 0, "t02": 0},
        "edges": [("t" * 85, "t01")],
    }
    return graphs


GRAPHS = _graphs()
# The graphs whose labels are as long as real tags, or longer.
WORDED = ["words-36", "words-60", "long-60", "one-overlong"]
