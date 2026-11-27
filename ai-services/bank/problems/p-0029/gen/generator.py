"""Generator of p-0029: inputs = [setpoints, cap].

Constraints: 1 <= n = len(setpoints) <= 2*10^5, 1 <= setpoints[i] <= 10^9, 1 <= cap <= 10^15.
Edge tests target: n = 1, cap at / just below the sum, cap = 10^15, all-equal and duplicated minimum, sorted inputs,
results that must go negative, floor division of a negative numerator (truncation toward zero is off by one), sums and caps
beyond 32 bits, copy-only / lower-only / mixed optima, and the largest answers.
Large tests: four at n = 2*10^5 (full-range random, all 10^9 with cap 1, all 1 with cap 1, a narrow band near 10^9 whose
optimum mixes Syncs and Lowers) and two "export-size" tests (n = 85 000 / 90 000, full-range values: team stdin about
0.84 / 0.89 MB < 1 MiB, stdout one integer); an O(n^2) solution needs ~3.6*10^9 inner steps or more on those, far over 1 s.
stress_small keeps the answer <= 7 (n <= 5, tiny values) so an exhaustive search over the actions stays fast.
"""
import random

MAX_N = 200_000
MAX_A = 10**9
MAX_K = 10**15


def _arr(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def _below(rng: random.Random, a: list[int]) -> int:
    """A random cap strictly below the sum when possible (cap >= 1)."""
    s = sum(a)
    return rng.randint(1, s - 1) if s > 1 else 1


def _t(a: list[int], k: int, covers: str) -> dict:
    return {"inputs": [a, k], "covers": covers}


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        a = _arr(rng, rng.randint(1, 10), 1, 20)
        tests.append(_t(a, rng.randint(1, sum(a) + 5), "random small: n <= 10, values <= 20, cap up to just above the sum"))
    a = _arr(rng, 15, 1, 100)
    tests.append(_t(a, rng.randint(1, sum(a) // 3), "n=15, cap well below the sum"))
    a = _arr(rng, 20, 1, MAX_A)
    tests.append(_t(a, rng.randint(1, sum(a)), "n=20, values up to 10^9"))
    a = _arr(rng, 30, 1, 50)
    tests.append(_t(a, max(1, sum(a) - rng.randint(1, 10)), "n=30, cap slightly below the sum (few actions)"))
    a = _arr(rng, 60, 1, 1000)
    tests.append(_t(a, rng.randint(1, 60), "n=60, cap below n: most setpoints must end at <= 0"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    a_eq = _arr(rng, 7, 1, 30)
    a_m1 = _arr(rng, 9, 1, 30)
    asc = sorted(_arr(rng, 12, 1, 40))
    desc = sorted(_arr(rng, 12, 1, 40), reverse=True)
    wide = _arr(rng, 1000, 1, MAX_A)
    dup = _arr(rng, 1000, 1, 5)
    return [
        _t([1], 1, "minimum: n=1, value 1, cap 1 (already within the cap)"),
        _t([MAX_A], 1, "n=1, value 10^9, cap 1: only Lowers, answer 10^9 - 1"),
        _t([rng.randint(1, MAX_A)], MAX_K, "cap = 10^15 (maximum, beyond 32 bits): answer 0"),
        _t(a_eq, sum(a_eq), "cap exactly equals the sum (the bound is <=): answer 0"),
        _t(a_m1, sum(a_m1) - 1, "cap = sum - 1: a single Lower"),
        _t([6] * 8, 20, "all equal: a Sync alone changes nothing"),
        _t([3, 12, 12, 5, 8, 3, 12], 4, "minimum duplicated; optimum mixes 3 Lowers and 5 Syncs; negative floor division"),
        _t(asc, rng.randint(1, sum(asc) // 2), "input sorted ascending"),
        _t(desc, rng.randint(1, sum(desc) // 2), "input sorted descending"),
        _t([1] * 6, 1, "all ones, cap 1: setpoints must go negative"),
        _t([3, 8, 4, 9], 2, "floor of a negative quotient: truncation toward zero gives 5 instead of 6"),
        _t([3, 11, 15, 13, 7, 2], 11, "optimum in the middle: 4 Syncs + 1 Lower (neither all nor no Syncs)"),
        _t([1, 50, 60, 70], 10, "Sync-only optimum (minimum * n <= cap)"),
        _t([100, 100, 100], 299, "Lower-only optimum with n > 1"),
        _t([1] + [MAX_A] * 9, 10, "one tiny setpoint, the rest 10^9: copy it everywhere"),
        _t([MAX_A, MAX_A], 1, "n=2, both 10^9, cap 1: answer 10^9 + 1"),
        _t([MAX_A] * 8, 3 * 10**9, "sum 8*10^9 and cap 3*10^9 exceed 32 bits"),
        _t(wide, 1, "n=1000, full-range values, cap 1 (large answer)"),
        _t(dup, rng.randint(1, 500), "n=1000, values 1..5 (heavy duplicates), cap below n"),
    ]


def _large(rng: random.Random) -> list[dict]:
    full = _arr(rng, MAX_N, 1, MAX_A)
    band = _arr(rng, MAX_N, MAX_A - 2_000_000, MAX_A)  # narrow band near 10^9: Syncs and Lowers both pay off
    exp1 = _arr(rng, 85_000, 1, MAX_A)
    exp2 = _arr(rng, 90_000, 1, MAX_A)
    return [
        _t(full, _below(rng, full), "n=2*10^5 (maximum), full-range random values, random cap below the sum"),
        _t([MAX_A] * MAX_N, 1, "n=2*10^5, every value 10^9, cap 1: sum 2*10^14"),
        _t([1] * MAX_N, 1, "n=2*10^5, every value 1, cap 1: optimum near sqrt(n) Syncs"),
        _t(band, sum(band) - sum(band) // 1000, "n=2*10^5, values in [10^9 - 2*10^6, 10^9], cap 0.1 % below the sum: optimum mixes many Syncs and Lowers"),
        _t(exp1, rng.randint(1, sum(exp1) // 2), "export-size: n=85000, full-range values, cap below half the sum"),
        _t(exp2, rng.randint(1, 10**6), "export-size: n=90000, full-range values, small cap"),
    ]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


_SMALL_HI = {1: 8, 2: 6, 3: 5, 4: 4, 5: 3}


def stress_small(rng: random.Random) -> list:
    n = rng.randint(1, 5)
    a = _arr(rng, n, 1, _SMALL_HI[n])
    return [a, rng.randint(1, sum(a) + 1)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 20_000, MAX_N)
    kind = rng.randrange(5)
    if kind == 0:
        a = _arr(rng, n, 1, MAX_A)
        return [a, rng.randint(1, sum(a))]
    if kind == 1:
        a = [rng.choice((MAX_A, MAX_A - 1)) for _ in range(n)]
        return [a, rng.randint(1, 10**6)]
    if kind == 2:
        a = _arr(rng, n, 1, 10)
        return [a, rng.randint(1, sum(a))]
    if kind == 3:
        a = _arr(rng, n, 1, MAX_A)
        return [a, min(MAX_K, max(1, int(10 ** rng.uniform(0, 15))))]
    a = _arr(rng, n - 1, MAX_A // 2, MAX_A) + [rng.randint(1, 1000)]
    rng.shuffle(a)
    return [a, rng.randint(n, 10 * n)]
