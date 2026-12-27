"""The pure E rule (design §3, tests 1–8 of §11): exact arithmetic, boundaries, exact p-values."""

from __future__ import annotations

import math
from fractions import Fraction
from itertools import combinations, product
from math import comb, erfc, sqrt

import pytest
from orange_core.points.evidence import (
    EVIDENCE_RULE_VERSION,
    Observation,
    assess_arms,
)


def obs(pairs: list[tuple[int | None, float]], run_id: str = "R0001") -> list[Observation]:
    return [
        Observation(run_id=run_id, entry_id=f"led_{i}", seed=seed, value=value)
        for i, (seed, value) in enumerate(pairs)
    ]


def arm(values: list[float], *, start: int = 1, run_id: str = "R0001") -> list[Observation]:
    return obs([(start + i, v) for i, v in enumerate(values)], run_id)


def midranks(values: list[Fraction]) -> list[Fraction]:
    """Independent midrank implementation for the brute-force comparisons."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [Fraction(0)] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        middle = Fraction((i + 1) + (j + 1), 2)
        for k in range(i, j + 1):
            ranks[order[k]] = middle
        i = j + 1
    return ranks


def two_sided(observed: Fraction, dist: dict[Fraction, int], total: int) -> float:
    le = Fraction(sum(c for t, c in dist.items() if t <= observed), total)
    ge = Fraction(sum(c for t, c in dist.items() if t >= observed), total)
    return float(min(Fraction(1), 2 * min(le, ge)))


def brute_paired(differences: list[float]) -> float:
    nonzero = [Fraction(repr(d)) for d in differences if d != 0]
    ranks = midranks([abs(d) for d in nonzero])
    dist: dict[Fraction, int] = {}
    for signs in product((0, 1), repeat=len(nonzero)):
        t = sum((r for r, s in zip(ranks, signs, strict=True) if s), Fraction(0))
        dist[t] = dist.get(t, 0) + 1
    observed = sum((r for d, r in zip(nonzero, ranks, strict=True) if d > 0), Fraction(0))
    return two_sided(observed, dist, 2 ** len(nonzero))


def brute_unpaired(method: list[float], baseline: list[float]) -> float:
    combined = [Fraction(repr(v)) for v in method + baseline]
    ranks = midranks(combined)
    dist: dict[Fraction, int] = {}
    for idx in combinations(range(len(combined)), len(method)):
        t = sum((ranks[i] for i in idx), Fraction(0))
        dist[t] = dist.get(t, 0) + 1
    return two_sided(sum(ranks[: len(method)], Fraction(0)), dist, comb(len(combined), len(method)))


# --- 1. the E table, one case per row, higher and lower -----------------------------------------

TABLE = [
    ("no_usable_run", [], [0.5, 0.6, 0.7], 0, 1),
    ("no_usable_run", [0.5, 0.6, 0.7], [], 0, 1),
    ("refuted", [0.50, 0.51, 0.52], [0.90, 0.91, 0.92], 0, 0),
    ("significant", [0.6, 0.7, 0.8, 0.9, 1.0, 1.1], [0.5, 0.6, 0.7, 0.8, 0.9, 1.0], 1, 5),
    ("stable_checked", [0.6, 0.7, 0.8], [0.5, 0.6, 0.7], 1, 4),
    ("stable", [0.6, 0.7, 0.8], [0.5, 0.6, 0.7], 0, 3),
    ("too_few_seeds", [0.9, 1.0], [0.1, 0.2, 0.3], 0, 2),
    ("not_stable", [0.9, 0.9, 0.1], [0.5, 0.5, 0.5], 0, 2),
    ("no_advantage", [0.5, 0.5, 0.1], [0.5, 0.5, 0.5], 0, 1),
    ("no_advantage", [0.5, 0.6, 0.4], [0.5, 0.6, 0.4], 0, 1),
]


@pytest.mark.parametrize("better", ["higher", "lower"])
@pytest.mark.parametrize(("reason", "method", "baseline", "ablation", "e"), TABLE)
def test_e_table(better: str, reason: str, method: list[float], baseline: list[float], ablation: int, e: int):
    if better == "lower":
        method, baseline = baseline, method
    result = assess_arms(arm(method), arm(baseline, start=1), better=better, ablation_runs=ablation)
    assert result.e_score == e
    assert result.reason == reason
    assert result.rule_version == EVIDENCE_RULE_VERSION == "experiment-evidence-2"
    assert result.seeds == min(len(method), len(baseline))


# --- 2. boundaries never round up ---------------------------------------------------------------


def test_mean_exactly_one_std_is_not_stable() -> None:
    baseline = arm([0.5, 0.6, 0.7, 0.8])
    boundary = assess_arms(arm([0.6, 0.7, 0.8, 1.3]), baseline, better="higher", ablation_runs=0)
    assert boundary.e_score == 2 and boundary.reason == "not_stable" and not boundary.stable
    inside = assess_arms(arm([0.6, 0.7, 0.8, 1.2]), baseline, better="higher", ablation_runs=0)
    assert inside.e_score == 3 and inside.stable


def test_unpaired_mean_exactly_one_std_is_not_stable() -> None:
    result = assess_arms(
        arm([0.0, 0.0, 0.0, 4.0]), arm([-1.0, -1.0, -1.0, -1.0], start=5), better="higher", ablation_runs=0
    )
    assert result.difference == 2.0
    assert result.e_score == 2 and result.reason == "not_stable"


def test_a_tie_among_three_pairs_is_not_stable() -> None:
    result = assess_arms(arm([1.0, 2.0, 3.0]), arm([1.0, 1.0, 2.0]), better="higher", ablation_runs=0)
    assert result.e_score == 2 and not result.stable


def test_one_loss_in_ten_pairs_is_allowed_two_are_not() -> None:
    baseline = arm([0.0] * 10)
    one = assess_arms(arm([1.0] * 9 + [-1.0]), baseline, better="higher", ablation_runs=0)
    assert one.e_score == 3 and one.stable
    two = assess_arms(arm([1.0] * 8 + [-1.0] * 2), baseline, better="higher", ablation_runs=0)
    assert two.e_score == 2 and not two.stable


# --- 3. two seeds -------------------------------------------------------------------------------


def test_two_seeds_give_2_even_with_a_huge_gap() -> None:
    result = assess_arms(arm([100.0, 101.0]), arm([0.0, 1.0]), better="higher", ablation_runs=1)
    assert result.e_score == 2 and result.reason == "too_few_seeds"


def test_two_worse_seeds_give_1_not_0() -> None:
    result = assess_arms(arm([0.0, 1.0]), arm([100.0, 101.0]), better="higher", ablation_runs=0)
    assert result.e_score == 1 and result.reason == "no_advantage"


# --- 4. unpaired --------------------------------------------------------------------------------


def test_unpaired_overlap_gives_2() -> None:
    result = assess_arms(
        arm([0.6, 0.7, 0.8]), arm([0.5, 0.6, 0.7], start=2), better="higher", ablation_runs=0
    )
    assert not result.paired and "seeds_differ" in result.notes
    assert result.e_score == 2 and result.reason == "not_stable"


def test_partly_shared_seeds_are_compared_unpaired() -> None:
    result = assess_arms(
        arm([0.9, 1.0, 1.1]), arm([0.1, 0.2, 0.3], start=3), better="higher", ablation_runs=0
    )
    assert not result.paired and result.stable and result.e_score == 3
    assert result.seeds == 3


# --- 5. repeated and unknown seeds --------------------------------------------------------------


def test_seed_used_twice_in_one_arm_counts_once() -> None:
    method = obs([(1, 0.8), (1, 1.0), (2, 0.9), (3, 0.9)])
    result = assess_arms(method, arm([0.5, 0.5, 0.5]), better="higher", ablation_runs=0)
    assert result.method.seeds == [1, 2, 3] and result.method.n == 3
    assert "seed_repeated" in result.notes
    assert result.method.mean == pytest.approx(0.9)
    assert result.stable and result.e_score == 3


def test_unknown_seeds_never_reach_3() -> None:
    method = obs([(1, 0.9), (2, 0.9)] + [(None, 0.9)] * 5)
    result = assess_arms(method, arm([0.5, 0.5, 0.5]), better="higher", ablation_runs=1)
    assert result.e_score == 2 and result.reason == "too_few_seeds"
    assert "seed_unknown" in result.notes
    assert result.method.n == 7 and result.method.seeds == [1, 2]
    assert result.seeds == 2


# --- 6. zero variance ---------------------------------------------------------------------------


def test_zero_variance_is_stable_but_capped_at_4() -> None:
    method, baseline = arm([0.9, 0.9, 0.9]), arm([0.5, 0.5, 0.5])
    with_ablation = assess_arms(method, baseline, better="higher", ablation_runs=1)
    assert with_ablation.stable and with_ablation.e_score == 4
    assert with_ablation.reason == "stable_checked"
    assert with_ablation.p_value is None and "zero_variance" in with_ablation.notes
    without = assess_arms(method, baseline, better="higher", ablation_runs=0)
    assert without.e_score == 3 and without.p_value is None


# --- 7. exact p ---------------------------------------------------------------------------------


def test_six_paired_wins_give_2_over_64() -> None:
    baseline = arm([0.5, 0.6, 0.7, 0.8, 0.9, 1.0])
    result = assess_arms(
        arm([0.6, 0.7, 0.8, 0.9, 1.0, 1.1]), baseline, better="higher", ablation_runs=1
    )
    assert result.p_value == pytest.approx(2 / 64)
    assert result.e_score == 5 and result.reason == "significant"
    assert "too_few_seeds_for_test" not in result.notes


def test_five_paired_wins_give_2_over_32_with_the_note() -> None:
    baseline = arm([0.5, 0.6, 0.7, 0.8, 0.9])
    result = assess_arms(arm([0.6, 0.7, 0.8, 0.9, 1.0]), baseline, better="higher", ablation_runs=1)
    assert result.p_value == pytest.approx(2 / 32)
    assert "too_few_seeds_for_test" in result.notes
    assert result.e_score == 4 and result.reason == "stable_checked"


def test_four_plus_four_separated_give_2_over_70() -> None:
    result = assess_arms(
        arm([10.0, 11.0, 12.0, 13.0]), arm([0.0, 1.0, 2.0, 3.0], start=5), better="higher", ablation_runs=1
    )
    assert result.p_value == pytest.approx(2 / 70)
    assert result.e_score == 5 and not result.paired


def test_paired_ties_match_brute_force() -> None:
    differences = [0.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0, 2.0, 2.0, 2.0]
    baseline = arm([0.5] * 10)
    method = arm([0.5 + d for d in differences])
    result = assess_arms(method, baseline, better="higher", ablation_runs=1)
    assert result.stable
    assert result.p_value == pytest.approx(brute_paired(differences), abs=1e-12)


def test_unpaired_ties_match_brute_force() -> None:
    method, baseline = [3.0, 3.0, 5.0, 5.0], [1.0, 2.0, 2.0, 2.5]
    result = assess_arms(arm(method), arm(baseline, start=5), better="higher", ablation_runs=1)
    assert result.stable and not result.paired
    assert result.p_value == pytest.approx(brute_unpaired(method, baseline), abs=1e-12)


# --- 8. exact decimal arithmetic ----------------------------------------------------------------


def test_decimal_values_do_not_change_a_comparison() -> None:
    baseline = arm([0.5, 0.6, 0.7, 0.8])
    boundary = assess_arms(arm([0.6, 0.7, 0.8, 1.3]), baseline, better="higher", ablation_runs=0)
    assert boundary.e_score == 2 and boundary.reason == "not_stable"
    inside = assess_arms(arm([0.6, 0.7, 0.8, 1.2]), baseline, better="higher", ablation_runs=0)
    assert inside.e_score == 3 and inside.stable


def test_float_noise_is_kept_exact_by_repr() -> None:
    method = obs([(1, 0.1 + 0.2), (2, 0.5), (3, 0.5)])
    baseline = obs([(1, 0.3), (2, 0.5), (3, 0.5)])
    result = assess_arms(method, baseline, better="higher", ablation_runs=0)
    assert result.difference is not None and result.difference > 0.0
    assert result.e_score == 2


@pytest.mark.parametrize("scale", [1e160, 1e-170])
def test_representable_std_at_extreme_scales(scale: float) -> None:
    method = arm([scale, 1.1 * scale, 1.2 * scale])
    result = assess_arms(method, arm([0.0] * 3), better="higher", ablation_runs=0)
    assert result.method.std == pytest.approx(scale / 10, rel=1e-12)


def test_three_plus_five_can_be_significant() -> None:
    result = assess_arms(
        arm([0.90, 0.91, 0.92]), arm([0.50, 0.51, 0.52, 0.53, 0.54], start=4),
        better="higher", ablation_runs=1,
    )
    assert result.e_score == 5 and result.p_value == pytest.approx(2 / 56)


@pytest.mark.parametrize("paired", [False, True])
def test_exact_limits_and_large_sample_fallback(paired: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.points import evidence

    def compare(n: int):
        return assess_arms(
            arm([1000 + i for i in range(n)]), arm(list(range(n)), start=1 if paired else n + 1),
            better="higher", ablation_runs=1,
        )

    limit = 200 if paired else 50
    exact = compare(limit)
    assert "p_approximate" not in exact.notes
    assert exact.p_value == pytest.approx(2 / (2**200 if paired else comb(100, 50)), rel=1e-12)

    def forbid_exact(*args):
        pytest.fail("large input entered the exact rank distribution")

    monkeypatch.setattr(evidence, "_rank_sum_distribution", forbid_exact)
    monkeypatch.setattr(evidence, "_sign_flip_distribution", forbid_exact)
    result = compare(201 if paired else 200)
    assert result.e_score == 5 and "p_approximate" in result.notes
    # Every paired difference is identical. In the unpaired case there are no ties.
    if paired:
        z = (201 - 2 / 202) / sqrt(201)
    else:
        z = (200 * 200 / 2 - 0.5) / sqrt(200 * 200 * 401 / 12)
    assert result.p_value == pytest.approx(erfc(z / sqrt(2)), rel=1e-9)


def test_unpaired_approximation_counts_ties_and_corrects_continuity() -> None:
    # 101 observations, one block of 98 equal ranks, three separated wins.
    result = assess_arms(
        arm([1, 2, 3]), arm([0] * 98, start=4), better="higher", ablation_runs=1
    )
    variance = 3 * 98 / 12 * (102 - (98**3 - 98) / (101 * 100))
    assert result.p_value == pytest.approx(erfc((147 - 0.5) / sqrt(2 * variance)), rel=1e-9)
    assert "p_approximate" in result.notes and result.e_score == 5


@pytest.mark.parametrize("paired", [False, True])
def test_thousands_of_seeds_stay_fast(paired: bool) -> None:
    from time import perf_counter

    n = 5000
    noise = [((i * 7919) % 1000) / 1000 for i in range(n)]
    start = perf_counter()
    result = assess_arms(
        arm([2.0 + v for v in noise]), arm([0.5 + v for v in reversed(noise)], start=1 if paired else n + 1),
        better="higher", ablation_runs=1,
    )
    elapsed = perf_counter() - start
    assert result.e_score == 5 and result.p_value is not None and 0 < result.p_value < 1e-100
    assert elapsed < 5, elapsed  # about half a second; the pairwise count needed minutes


@pytest.mark.parametrize("paired", [False, True])
def test_loss_count_matches_the_definition(paired: bool) -> None:
    from random import Random

    rng = Random(5)
    for _ in range(200):
        m = [rng.randint(0, 6) for _ in range(rng.randint(3, 9))]
        b = [rng.randint(0, 5) for _ in range(len(m) if paired else rng.randint(3, 9))]
        result = assess_arms(arm(m), arm(b, start=1 if paired else 100), better="higher", ablation_runs=0)
        fm, fb = [Fraction(v) for v in m], [Fraction(v) for v in b]

        def var(values: list[Fraction]) -> Fraction:
            center = sum(values, Fraction(0)) / len(values)
            return sum(((v - center) ** 2 for v in values), Fraction(0)) / (len(values) - 1)

        gap = sum(fm) / len(fm) - sum(fb) / len(fb)
        if paired:
            d = [x - y for x, y in zip(fm, fb, strict=True)]
            expected = gap > 0 and gap**2 > var(d) and 10 * sum(v <= 0 for v in d) <= len(d)
        else:
            losses = sum(x <= y for x in fm for y in fb)
            expected = gap > 0 and gap**2 > var(fm) + var(fb) and 10 * losses <= len(fm) * len(fb)
        assert result.stable is expected, (m, b)


@pytest.mark.parametrize(
    ("method", "baseline", "sign"),
    [
        ([1.7e308, 1.6e308, 1.5e308], [-1.7e308, -1.6e308, -1.5e308], 1),
        ([-1.7e308, -1.6e308, -1.5e308], [1.7e308, 1.6e308, 1.5e308], -1),
        ([1.7e308, -1.7e308, 1.7e308], [0.0, 0.0, 0.0], 1),
    ],
)
def test_a_result_beyond_the_float_range_is_clamped(method: list[float], baseline: list[float], sign: int) -> None:
    result = assess_arms(arm(method), arm(baseline), better="higher", ablation_runs=0)
    assert result.difference is not None and math.isfinite(result.difference)
    assert math.copysign(1, result.difference) == sign
    assert result.method.std is not None and math.isfinite(result.method.std)
