"""Generator of p-0012: inputs = [stamps], 1 <= n = len(stamps) <= 2*10^5, -10^9 <= stamps[i] <= 10^9.

Distributions are left natural. Edge tests add, on purpose, the inputs where accepted solutions are most likely to slip:
equal stamps (they never form a pair, and counting them on the cheaper side changes the answer), values at +-10^9 (a Fenwick
tree indexed by the raw value needs coordinate compression), sorted / "inside-out" orders whose answer is 0, the "outside-in"
order where every new stamp is a median of the earlier ones (the largest possible answer floor((n - 1)^2 / 4)), and an answer
just above 2^31 - 1 (32-bit overflow).

`_outside_in(vals)`: sorted distinct vals taken alternately from the top and from the bottom: the k-th stamp (0-based) costs
floor(k / 2), so the answer is floor((n - 1)^2 / 4). `_inside_out(vals)` is the same order reversed: every stamp is a new
minimum or maximum, so the answer is 0 although the list is not sorted.
"""
import random

MAX_N = 200_000
BIG = 10**9


def _uniform(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def _distinct(rng: random.Random, n: int, lo: int = -BIG, hi: int = BIG) -> list[int]:
    return rng.sample(range(lo, hi + 1), n)


def _outside_in(vals: list[int]) -> list[int]:
    vals = sorted(vals)
    lo, hi = 0, len(vals) - 1
    out = []
    top = True
    while lo <= hi:
        if top:
            out.append(vals[hi])
            hi -= 1
        else:
            out.append(vals[lo])
            lo += 1
        top = not top
    return out


def _inside_out(vals: list[int]) -> list[int]:
    return _outside_in(vals)[::-1]


def _pool(rng: random.Random, n: int, k: int) -> list[int]:
    """n stamps drawn from k distinct values spread over the full range (many duplicates of large magnitude)."""
    pool = _distinct(rng, k)
    return [rng.choice(pool) for _ in range(n)]


def _runs(rng: random.Random, n_runs: int, pool: list[int]) -> list[int]:
    out = []
    for _ in range(n_runs):
        out += [rng.choice(pool)] * rng.randint(2, 6)
    return out


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(1, 8)
        tests.append({"inputs": [_uniform(rng, n, -4, 4)], "covers": "random small, values -4..4"})
    tests.append({"inputs": [_distinct(rng, 8)], "covers": "n=8, distinct values over the full range"})
    tests.append({"inputs": [_uniform(rng, 12, -2, 2)], "covers": "n=12, values -2..2 (many ties)"})
    tests.append({"inputs": [_uniform(rng, 60, -20, 20)], "covers": "random n=60, values -20..20"})
    tests.append({"inputs": [_distinct(rng, 500)], "covers": "random n=500, distinct values over the full range"})
    tests.append({"inputs": [_uniform(rng, 4000, -50, 50)], "covers": "random n=4000, values -50..50"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    asc = sorted(_distinct(rng, 10, -1000, 1000))
    median_vals = _distinct(rng, 11, -100, 100)
    overflow_n = 92_683  # floor((n - 1)^2 / 4) = 2 147 488 281 > 2^31 - 1, and n - 1 is the smallest such size
    return [
        {"inputs": [[-BIG]], "covers": "n=1 (minimum), stamp -10^9 (minimum value): answer 0"},
        {"inputs": [[BIG, -BIG]], "covers": "n=2, extreme values 10^9 then -10^9: answer 0"},
        {"inputs": [[BIG] * 9], "covers": "all stamps equal (10^9): equal stamps never form a pair, answer 0"},
        {"inputs": [asc], "covers": "sorted ascending, distinct: answer 0"},
        {"inputs": [asc[::-1]], "covers": "sorted descending, distinct: answer 0 (every clip to the beginning)"},
        {"inputs": [_outside_in(median_vals)], "covers": "outside-in n=11: every stamp is a median of the earlier ones, maximum answer 25"},
        {"inputs": [_inside_out(median_vals)], "covers": "inside-out n=11: every stamp is a new minimum or maximum, answer 0 (not sorted)"},
        {"inputs": [[5, 5, 5, 5, 1, 9, 9, 5, 5, 1]], "covers": "ties: cheaper side is 'smaller'; counting equal stamps as smaller changes the answer"},
        {"inputs": [[5, 5, 5, 5, 9, 1, 1, 5, 5, 9]], "covers": "ties: cheaper side is 'larger'; counting equal stamps as larger changes the answer"},
        {"inputs": [[-BIG, BIG] * 6], "covers": "only two distinct extreme values, alternating (n=12)"},
        {"inputs": [[10, 0, 20, 5, 15, 5, 12, -3]], "covers": "comparing a clip only with the current first / last clip is not optimal"},
        {"inputs": [[0, -1, 1, 0, 0, -1, 1, 0]], "covers": "zero, negative and positive stamps with ties around 0"},
        {"inputs": [_runs(rng, 10, [-BIG, -1, 0, BIG - 1, BIG])], "covers": "runs of equal stamps, extreme values (duplicates)"},
        {"inputs": [_outside_in(_distinct(rng, overflow_n, -10**6, 10**6))], "covers": "outside-in n=92683: answer 2147488281 just above 2^31 - 1 (32-bit overflow)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [_distinct(rng, MAX_N)], "covers": "n=2*10^5, distinct random values over the full range (answer about n^2/8 > 2^31)"},
        {"inputs": [_outside_in(_distinct(rng, MAX_N, -300_000, 300_000))], "covers": "n=2*10^5, outside-in: maximum answer floor((n-1)^2/4) ~ 10^10"},
        {"inputs": [_uniform(rng, MAX_N, -3, 3)], "covers": "n=2*10^5, values -3..3 (huge number of ties)"},
        {"inputs": [sorted(_pool(rng, MAX_N, 1000), reverse=True)], "covers": "n=2*10^5, non-increasing, 1000 distinct values of large magnitude (duplicates + compression; answer 0; worst case for inserting into a sorted list)"},
    ]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    n = rng.randint(1, 8)
    kind = rng.randrange(5)
    if kind == 0:
        stamps = _uniform(rng, n, -3, 3)
    elif kind == 1:
        stamps = [rng.choice((-BIG, 0, BIG)) for _ in range(n)]
    elif kind == 2:
        stamps = _distinct(rng, n)
    elif kind == 3:
        stamps = _outside_in(_uniform(rng, n, -5, 5)) if rng.random() < 0.5 else _inside_out(_uniform(rng, n, -5, 5))
    else:
        stamps = _uniform(rng, n, -1, 1)
    return [stamps]


def stress_large(rng: random.Random) -> list:
    # n below the maximum: a targeted test built from one of these inputs must still fit next to the 4 large tests and the
    # n=92683 edge test in the judge's capacity (12 MiB / 3 000 000 JSON values for the whole test set)
    n = rng.randint(100_000, 150_000)
    kind = rng.randrange(4)
    if kind == 0:
        stamps = _distinct(rng, n)
    elif kind == 1:
        k = rng.randint(1, 1000)
        stamps = _uniform(rng, n, -k, k)
    elif kind == 2:
        stamps = _pool(rng, n, rng.randint(2, 50))
    else:  # outside-in over distinct values, then a few random swaps
        stamps = _outside_in(_distinct(rng, n))
        for _ in range(rng.randint(0, 100)):
            i, j = rng.randrange(n), rng.randrange(n)
            stamps[i], stamps[j] = stamps[j], stamps[i]
    return [stamps]
