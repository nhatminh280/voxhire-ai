"""Generator of p-0008: inputs = [north, south], 1 <= m = len(north) = len(south) <= 10^5, 1 <= north[j], south[j] <= 10^4.

Distributions are left natural. Edge tests add, on purpose, the inputs where accepted solutions are most likely to slip:
m = 1 and m = 2 (nothing / one planter left), the best crossing at the first or the last planter, the corner planters
north[0] and south[m-1] (always emptied by the harvester) holding most of the fruit, the crossing planter itself holding a
lot (it must not be counted as left over), a route that maximises the harvester's own pick but is not the best plan,
ties between crossings, and (large group) the biggest answers, about 5 * 10^8 (an "infinity" that is too small fails;
the total of both beds is at most 2 * 10^9, still below 2^31, so 32-bit sums do not overflow here).
"""
import random

MAX_M = 100_000
MAX_V = 10_000


def _rows(rng: random.Random, m: int, lo: int = 1, hi: int = MAX_V) -> list:
    return [[rng.randint(lo, hi) for _ in range(m)], [rng.randint(lo, hi) for _ in range(m)]]


def _skewed(rng: random.Random, m: int, north_lo: int, north_hi: int, south_lo: int, south_hi: int) -> list:
    return [[rng.randint(north_lo, north_hi) for _ in range(m)], [rng.randint(south_lo, south_hi) for _ in range(m)]]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        m = rng.randint(1, 10)
        tests.append({"inputs": _rows(rng, m, 1, 20), "covers": "random small, values 1..20"})
    tests.append({"inputs": _rows(rng, 30, 1, 100), "covers": "random m=30, values 1..100"})
    tests.append({"inputs": _rows(rng, 200), "covers": "random m=200, values over the full range 1..10^4"})
    tests.append({"inputs": _rows(rng, 1000, 1, 50), "covers": "random m=1000, values 1..50"})
    tests.append({"inputs": _rows(rng, 1500), "covers": "random m=1500, values over the full range"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    asc = _rows(rng, 20)
    desc = _rows(rng, 20)
    sym = [rng.randint(1, MAX_V) for _ in range(40)]
    corners = [[MAX_V] + [rng.randint(1, 5) for _ in range(29)], [rng.randint(1, 5) for _ in range(29)] + [MAX_V]]
    middle = [[1] * 21, [1] * 21]
    middle[0][10] = MAX_V
    middle[1][10] = MAX_V
    alt = [[1 if j % 2 else MAX_V for j in range(1000)], [MAX_V if j % 2 else 1 for j in range(1000)]]
    return [
        {"inputs": [[1], [1]], "covers": "m=1 (minimum), values 1: one route only, answer 0"},
        {"inputs": [[MAX_V], [MAX_V]], "covers": "m=1 with the maximum value 10^4: answer 0"},
        {"inputs": [[4, 9], [7, 2]], "covers": "m=2: answer min(north[1], south[0]) = south[0]"},
        {"inputs": [[8, 3], [5, 10_000]], "covers": "m=2: answer min(north[1], south[0]) = north[1]"},
        {"inputs": [[1] * 50, [1] * 50], "covers": "all values at the minimum 1 (all equal, ties between crossings)"},
        {"inputs": [[1] * 100, [MAX_V] * 100], "covers": "north tiny, south at the maximum: best crossing at the first planter (answer m - 1)"},
        {"inputs": [[MAX_V] * 100, [1] * 100], "covers": "north at the maximum, south tiny: best crossing at the last planter (answer m - 1)"},
        {"inputs": [sorted(asc[0]), sorted(asc[1])], "covers": "both beds sorted ascending"},
        {"inputs": [sorted(desc[0], reverse=True), sorted(desc[1], reverse=True)], "covers": "both beds sorted descending"},
        {"inputs": [sym, sym[::-1]], "covers": "south = north reversed (symmetric, ties between mirrored crossings)"},
        {"inputs": corners, "covers": "north[0] and south[m-1] hold 10^4 (always emptied by the harvester, never left over)"},
        {"inputs": middle, "covers": "only the middle planter of each bed is heavy: the crossing planter itself must not count as left over"},
        {"inputs": [[1, 9, 9, 9, 5, 6], [9, 9, 9, 9, 7, 3]], "covers": "the route that maximises the harvester's own pick (crossing at 0) leaves 38; the best plan leaves 20"},
        {"inputs": alt, "covers": "alternating 1 / 10^4 in opposite phase, m=1000"},
    ]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": _rows(rng, MAX_M), "covers": "m=10^5, random values over the full range"},
        {"inputs": [[MAX_V] * MAX_M, [MAX_V] * MAX_M], "covers": "m=10^5, all values 10^4: the largest answers (5*10^8); total of both beds 2*10^9, still < 2^31"},
        {"inputs": _skewed(rng, MAX_M, 1, 100, 9_000, MAX_V), "covers": "m=10^5, light north and heavy south: best crossing near the west end"},
        {"inputs": _skewed(rng, MAX_M, 9_000, MAX_V, 1, 100), "covers": "m=10^5, heavy north and light south: best crossing near the east end"},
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
    m = rng.randint(1, 8)
    kind = rng.randrange(4)
    if kind == 0:
        return _rows(rng, m, 1, 5)
    if kind == 1:
        return _rows(rng, m)
    if kind == 2:  # extremes only
        return [[rng.choice((1, MAX_V)) for _ in range(m)], [rng.choice((1, MAX_V)) for _ in range(m)]]
    return _rows(rng, m, 1, rng.randint(1, 30))


def stress_large(rng: random.Random) -> list:
    # m slightly below the maximum: a targeted test built from one of these inputs must still fit next to the large tests
    # in the judge's capacity (3 000 000 JSON values / 12 MiB for the whole test set)
    m = rng.randint(80_000, 95_000)
    kind = rng.randrange(4)
    if kind == 0:
        return _rows(rng, m)
    if kind == 1:
        return _rows(rng, m, 1, rng.randint(1, 10))
    if kind == 2:  # extremes mixed with random values
        return [[rng.choice((1, MAX_V, rng.randint(1, MAX_V))) for _ in range(m)], [rng.choice((1, MAX_V, rng.randint(1, MAX_V))) for _ in range(m)]]
    if rng.random() < 0.5:
        return _skewed(rng, m, 1, 100, 9_000, MAX_V)
    return _skewed(rng, m, 9_000, MAX_V, 1, 100)
