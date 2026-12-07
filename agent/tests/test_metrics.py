"""Metric functions on tiny hand-made cases."""

import pytest

from copilot.evals.metrics import (
    bootstrap_ci,
    hit_at_k,
    mean,
    percentile,
    ranked_pages,
    reciprocal_rank,
)

A, B, C, D = "a.md", "b.md", "c.md", "d.md"


def test_ranked_pages_keeps_first_position_of_each_page():
    assert ranked_pages([A, A, B, A, C, B]) == [A, B, C]
    assert ranked_pages([]) == []


def test_hit_at_k_looks_only_at_the_top_k_chunks():
    chunks = [A, A, B, C]
    assert hit_at_k(chunks, {A}, 1)
    assert not hit_at_k(chunks, {B}, 1)
    assert not hit_at_k(chunks, {B}, 2)
    assert hit_at_k(chunks, {B}, 3)
    assert not hit_at_k(chunks, {D}, 4)


def test_hit_at_k_accepts_any_expected_page():
    assert hit_at_k([A, B], {D, B}, 2)
    assert not hit_at_k([], {A}, 5)


def test_reciprocal_rank_counts_pages_not_chunks():
    # B is the third chunk but the second page
    assert reciprocal_rank([A, A, B], {B}) == 0.5
    assert reciprocal_rank([A, B, C], {A}) == 1.0
    assert reciprocal_rank([A, B, C], {C}) == pytest.approx(1 / 3)


def test_reciprocal_rank_uses_the_first_expected_page():
    assert reciprocal_rank([A, B, C], {C, B}) == 0.5


def test_reciprocal_rank_is_zero_when_missed_or_past_k():
    assert reciprocal_rank([A, B], {D}) == 0.0
    assert reciprocal_rank([A, B, C], {C}, k=2) == 0.0


def test_mean():
    assert mean([1.0, 0.0, 0.5]) == 0.5
    assert mean([]) == 0.0


def test_percentile_interpolates():
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert percentile(values, 0) == 10.0
    assert percentile(values, 50) == 30.0
    assert percentile(values, 100) == 50.0
    assert percentile(values, 95) == pytest.approx(48.0)
    assert percentile([40.0, 10.0], 50) == 25.0
    assert percentile([7.0], 95) == 7.0
    assert percentile([], 50) == 0.0


def test_bootstrap_of_identical_values_has_no_width():
    assert bootstrap_ci([1.0] * 10) == (1.0, 1.0)
    assert bootstrap_ci([0.0] * 10) == (0.0, 0.0)


def test_bootstrap_is_repeatable_and_brackets_the_mean():
    values = [1.0] * 12 + [0.0] * 8
    low, high = bootstrap_ci(values)
    assert (low, high) == bootstrap_ci(values)
    assert 0.0 <= low < 0.6 < high <= 1.0


def test_bootstrap_interval_narrows_with_more_data():
    small = bootstrap_ci([1.0, 0.0] * 10)
    large = bootstrap_ci([1.0, 0.0] * 200)
    assert (large[1] - large[0]) < (small[1] - small[0])


def test_bootstrap_of_nothing():
    assert bootstrap_ci([]) == (0.0, 0.0)
