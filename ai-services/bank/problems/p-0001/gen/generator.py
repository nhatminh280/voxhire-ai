"""Generator of p-0001: inputs = [weights], 3 <= n <= 2*10^5, 0 <= weights[i] <= 10^9.

Distributions are left natural (no shaping of 2*sum mod n). Two edge tests are deliberately adversarial for a
floating-point mean comparison ("float-mean precision"): 2*sum = n*m +- 1 with m odd, so the true answer is 0, while many
pairs sum to m; any double-precision mean / target computation that rounds 2*sum/n to the integer m reports them.
"""
import random

MIN_N = 3
MAX_N = 200_000
MAX_V = 10**9


def _bump(a: list[int], rng: random.Random, deltas: list[int]) -> None:
    """Add the first feasible delta (in order) to one element, keeping it in [0, MAX_V]."""
    n = len(a)
    for d in deltas:
        start = rng.randrange(n)
        for k in range(n):
            i = (start + k) % n
            if 0 <= a[i] + d <= MAX_V:
                a[i] += d
                return
    raise RuntimeError("no element can absorb the adjustment")


def _shift_residue(a: list[int], rng: random.Random, want: int) -> None:
    """Change one element so that (2*sum) mod n == want (want must have the parity of n's class: even when n is even)."""
    n = len(a)
    r = (2 * sum(a)) % n
    if r == want:
        return
    if n % 2:  # 2 is invertible mod n
        period = n
        d0 = ((want - r) * ((n + 1) // 2)) % n
    else:  # 2*sum and n are even, so r and want are even
        period = n // 2
        d0 = ((want - r) // 2) % period
    _bump(a, rng, [d0, d0 - period, d0 + period, d0 - 2 * period])
    assert (2 * sum(a)) % n == want


def _make_divisible(a: list[int], rng: random.Random) -> list[int]:
    _shift_residue(a, rng, 0)
    return a


def _rand(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def _pairs_around(rng: random.Random, n: int, total: int, hot: int) -> list[int]:
    """n (even) values grouped in pairs (lo, hi) with lo + hi == total; about half of the pairs reuse `hot` distances."""
    half = total // 2
    dmax = min(half, MAX_V - (total - half))
    hot_d = [rng.randint(0, dmax) for _ in range(hot)]
    out = []
    for k in range(n // 2):
        d = rng.choice(hot_d) if k % 2 == 0 else rng.randint(0, dmax)
        out.append(half - d)
        out.append(total - half + d)
    rng.shuffle(out)
    return out


def _float_trap(rng: random.Random, n: int, side: str) -> list[int]:
    """n (odd) values: (n-1)/2 pairs summing to an odd m (values ~5*10^8..10^9) plus one extra value making
    2*sum = n*m + 1 (side "floor") or n*m - 1 (side "ceil"). True answer 0; 2*sum/n is within 1/n of the integer m."""
    m = 2 * rng.randint(7 * 10**8, 8 * 10**8) + 1
    out = _pairs_around(rng, n - 1, m, 4)
    out.append(m // 2 + 1 if side == "floor" else m // 2)
    rng.shuffle(out)
    assert (2 * sum(out)) % n == (1 if side == "floor" else n - 1)
    return out


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        a = _make_divisible(_rand(rng, rng.randint(3, 15), 0, 20), rng)
        tests.append({"inputs": [a], "covers": "random small, 2*sum divisible by n"})
    a = _rand(rng, rng.randint(6, 15), 0, 20)
    if (2 * sum(a)) % len(a) == 0:
        a[0] += 1 if a[0] < 20 else -1
        if (2 * sum(a)) % len(a) == 0:
            a[1] += 1 if a[1] < 20 else -1
    tests.append({"inputs": [a], "covers": "random small, 2*sum not divisible by n"})
    a = _pairs_around(rng, 2 * rng.randint(3, 5), 2 * MAX_V - 7, 2)
    tests.append({"inputs": [a], "covers": "small, values near 10^9, half-integer mean"})
    a = _make_divisible(_rand(rng, 200, 0, 50), rng)
    tests.append({"inputs": [a], "covers": "random n=200, many duplicates"})
    a = _make_divisible(_rand(rng, 2000, 0, 1000), rng)
    tests.append({"inputs": [a], "covers": "random n=2000"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    asc = sorted(_pairs_around(rng, 12, 30, 2) + [15])
    desc = sorted(_pairs_around(rng, 12, 31, 2), reverse=True)
    dups = _make_divisible(_rand(rng, 20, 0, 3), rng)
    trap_big = _float_trap(rng, MAX_N - 1, "floor")
    trap_mid = _float_trap(rng, 20_001, "ceil")
    return [
        {"inputs": [[7, 7, 7]], "covers": "n=3 (minimum), all equal"},
        {"inputs": [[1, 2, 3]], "covers": "n=3 (minimum), exactly one valid pair"},
        {"inputs": [[0, 0, 1]], "covers": "n=3, 2*sum not divisible by n although a pair sums to floor(2*sum/n)"},
        {"inputs": [[0, 4, 4, 4]], "covers": "2*sum divisible, no valid pair; equal leftover values that do not match"},
        {"inputs": [[1, 1, 3, 3]], "covers": "n=4, duplicates counted by position"},
        {"inputs": [[1, 2, 1, 2, 1, 2]], "covers": "half-integer mean (2*sum divisible by n, sum not)"},
        {"inputs": [[0, 1, 1, 0, 1]], "covers": "2*sum not divisible; pairs summing to floor and to ceil of 2*sum/n exist"},
        {"inputs": [[0] * 10], "covers": "all zeros (sum 0)"},
        {"inputs": [[MAX_V] * 3], "covers": "maximum values, n=3 (value*n exceeds 32-bit)"},
        {"inputs": [[MAX_V, MAX_V - 1, MAX_V, MAX_V - 1]], "covers": "maximum values with half-integer mean"},
        {"inputs": [[0, MAX_V] * 3], "covers": "extremes 0 and 10^9 alternating"},
        {"inputs": [[8, 8, 8, 13, 13, 12, 7, 11]], "covers": "duplicates with unequal multiplicities"},
        {"inputs": [asc], "covers": "sorted ascending"},
        {"inputs": [desc], "covers": "sorted descending"},
        {"inputs": [dups], "covers": "many duplicates, few distinct values"},
        {"inputs": [trap_big], "covers": "float-mean precision: n=2*10^5-1, 2*sum = n*m + 1 (m odd), many pairs sum to m, answer 0"},
        {"inputs": [trap_mid], "covers": "float-mean precision: n=20001, 2*sum = n*m - 1 (m odd), many pairs sum to m, answer 0"},
    ]


def _large(rng: random.Random) -> list[dict]:
    c = rng.randint(4 * 10**8, 6 * 10**8)
    mixed = _make_divisible(_rand(rng, MAX_N - 1, 0, 3000), rng)
    return [
        {"inputs": [_pairs_around(rng, MAX_N, 2 * c + 1, 4)], "covers": "n=2*10^5, half-integer mean, many symmetric pairs, values ~5*10^8"},
        {"inputs": [[MAX_V] * MAX_N], "covers": "n=2*10^5, all values 10^9 (answer n(n-1)/2 > 2^31)"},
        {"inputs": [rng.sample([0] * (MAX_N // 2) + [MAX_V] * (MAX_N // 2), MAX_N)], "covers": "n=2*10^5, half 0 and half 10^9 (answer 10^10)"},
        {"inputs": [mixed], "covers": "n=2*10^5-1 (odd), random values in [0, 3000], integer target"},
    ]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        tests = _basic(rng)
    elif group == "edge":
        tests = _edge(rng)
    elif group == "large":
        tests = _large(rng)
    else:
        raise ValueError(f"unknown group {group!r}")
    return tests


def stress_small(rng: random.Random) -> list:
    n = rng.randint(MIN_N, 8)
    kind = rng.random()
    if kind < 0.6:
        a = _rand(rng, n, 0, 6)
    elif kind < 0.8:
        a = _rand(rng, n, MAX_V - 4, MAX_V)
    else:
        a = [rng.choice((0, 1, MAX_V // 2, MAX_V - 1, MAX_V)) for _ in range(n)]
    if rng.random() < 0.5:
        _make_divisible(a, rng)
    return [a]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 50_000, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:
        total = rng.choice((2 * MAX_V, 2 * MAX_V - 1, rng.randint(0, 2 * MAX_V)))
        a = _pairs_around(rng, n - n % 2, total, rng.randint(1, 6))
        if n % 2 and total % 2 == 0:
            a.append(total // 2)
    elif kind == 1:
        a = [rng.choice((0, MAX_V, rng.randint(0, MAX_V))) for _ in range(n)]
        if rng.random() < 0.75:
            _make_divisible(a, rng)
    elif kind == 2:
        a = [rng.choice((0, MAX_V)) for _ in range(n)]
        if rng.random() < 0.75:
            _make_divisible(a, rng)
    else:
        a = [MAX_V - rng.randint(0, 3) for _ in range(n)]
        _make_divisible(a, rng)
    return [a]
