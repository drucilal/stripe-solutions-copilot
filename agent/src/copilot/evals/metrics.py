"""Retrieval metrics, scored at page level."""

import random


def ranked_pages(chunk_pages: list[str]) -> list[str]:
    """The pages behind a ranked list of chunks, each page kept at its first position."""
    return list(dict.fromkeys(chunk_pages))


def hit_at_k(chunk_pages: list[str], expected: set[str], k: int) -> bool:
    """True if any expected page is among the pages of the top k chunks."""
    return any(page in expected for page in chunk_pages[:k])


def reciprocal_rank(chunk_pages: list[str], expected: set[str], k: int = 10) -> float:
    """1 / rank of the first expected page among the pages of the top k chunks, else 0."""
    for rank, page in enumerate(ranked_pages(chunk_pages[:k]), start=1):
        if page in expected:
            return 1.0 / rank
    return 0.0


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def bootstrap_ci(
    values: list[float], *, resamples: int = 1000, seed: int = 0, confidence: float = 0.95
) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean of `values`."""
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(resamples))
    tail = (1.0 - confidence) / 2.0
    low = means[int(tail * resamples)]
    high = means[min(resamples - 1, int((1.0 - tail) * resamples))]
    return (low, high)


def percentile(values: list[float], p: float) -> float:
    """The p-th percentile (0-100), interpolating between the two nearest values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * p / 100.0
    below = int(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)
