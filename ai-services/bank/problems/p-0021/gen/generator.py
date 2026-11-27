"""Generator of p-0021: inputs = [scores], a table of m rows (agencies) x n columns (languages).

Constraints: m >= 1, n >= 2, 2 <= m*n <= 10^5, 1 <= scores[i][j] <= 10^9, every row has n values.

Capacity: a table at the cell limit with 10-digit values is ~1.2 MB of JSON and ~1.1 MB of stdin, so the large group
keeps five tests at the limit and adds two "export-size" tests (still 10^5 cells, values below 10^9 so that the team
stdin stays under 1 MiB; the stdout is a single integer).
"""
import random

MAX_CELLS = 100_000
MAX_V = 10**9


def _grid(rng: random.Random, m: int, n: int, lo: int = 1, hi: int = MAX_V) -> list[list[int]]:
    return [[rng.randint(lo, hi) for _ in range(n)] for _ in range(m)]


def _specialists(rng: random.Random, m: int, n: int, high: tuple[int, int], low: tuple[int, int]) -> list[list[int]]:
    """Every agency is strong (value in `high`) at exactly one language and weak (value in `low`) elsewhere.
    The strong languages cycle through 0..n-1 (shuffled), so when m >= n every language has a strong agency and the
    best score of every language sits at a different agency: the "at most n - 1 agencies" limit binds."""
    order = list(range(n))
    rng.shuffle(order)
    rows = []
    for i in range(m):
        row = [rng.randint(*low) for _ in range(n)]
        row[order[i % n]] = rng.randint(*high)
        rows.append(row)
    rng.shuffle(rows)
    return rows


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        m = rng.randint(1, 6)
        n = rng.randint(2, 6)
        tests.append({"inputs": [_grid(rng, m, n, 1, 20)], "covers": f"random small table {m}x{n}, scores 1..20 (ties likely)"})
    tests.append({"inputs": [_grid(rng, 5, 4)], "covers": "random 5x4 table, scores over the full range 1..10^9"})
    tests.append({"inputs": [_grid(rng, 30, 40, 1, 1000)], "covers": "random 30x40 table (m < n), scores 1..1000"})
    tests.append({"inputs": [_specialists(rng, 60, 12, (500, 1000), (1, 600))],
                  "covers": "60x12 specialists (each agency strong at one language): the agency limit binds"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [[[rng.randint(1, 50), rng.randint(1, 50)]]], "covers": "m*n = 2 (minimum): one agency, two languages"})
    tests.append({"inputs": [_grid(rng, 1, 7, 1, 100)], "covers": "m = 1: the only agency takes every language, answer = row minimum"})
    tests.append({"inputs": [[[95, 3], [2, 90], [40, 41], [7, 80], [60, 12], [33, 39]]],
                  "covers": "n = 2: exactly one agency may be hired; specialists lose to a balanced agency"})
    tests.append({"inputs": [[[9, 1, 1, 7, 2, 1, 8], [1, 9, 3, 1, 9, 2, 1], [2, 2, 9, 1, 1, 9, 3]]],
                  "covers": "m < n - 1: the limit never binds, every language takes its best agency (best agencies spread over all 3)"})
    tests.append({"inputs": [_specialists(rng, 4, 5, (70, 99), (1, 60))],
                  "covers": "m = n - 1 (boundary): every agency may be hired even though each is best at different languages"})
    perm = list(range(5))
    rng.shuffle(perm)
    diag = [[rng.randint(1, 50) for _ in range(5)] for _ in range(5)]
    for i in range(5):
        diag[i][perm[i]] = rng.randint(80, 100)
    tests.append({"inputs": [diag], "covers": "m = n, every language's best score is at a different agency: the limit binds"})
    tests.append({"inputs": [[[50, 48, 1, 1], [1, 1, 30, 1], [1, 1, 1, 30], [1, 5, 1, 1], [2, 2, 2, 2], [3, 1, 3, 1]]],
                  "covers": "m >= n but one agency already holds the best score of two languages: the limit does not bind"})
    tests.append({"inputs": [[[100, 1, 1, 1], [1, 100, 1, 1], [1, 1, 100, 1], [1, 1, 1, 100], [60, 60, 60, 60]]],
                  "covers": "the agency that takes two languages is the best at none of them (balanced agency)"})
    tests.append({"inputs": [[[7, 7, 1], [9, 2, 2], [1, 3, 8], [6, 1, 6]]],
                  "covers": "duplicate top scores inside a row (second largest = largest, not the second distinct value)"})
    tests.append({"inputs": [[[5, 9, 2, 9], [9, 1, 9, 3], [9, 9, 4, 1], [2, 4, 9, 9], [1, 9, 1, 1]]],
                  "covers": "several agencies tie for the best score of every language"})
    tests.append({"inputs": [[[MAX_V] * 5 for _ in range(3)]], "covers": "every score = 10^9 (maximum): answer 10^9"})
    tests.append({"inputs": [[[1] * 3 for _ in range(5)]], "covers": "every score = 1 (minimum): answer 1"})
    tests.append({"inputs": [[[MAX_V, MAX_V, 5], [1, 1, MAX_V], [3, 4, 5]]],
                  "covers": "answer 10^9 reached only through one agency taking two languages (binary-search upper bound)"})
    tests.append({"inputs": [[[1 + i * 5 + j for j in range(5)] for i in range(6)]],
                  "covers": "strictly increasing along rows and columns (sorted table): the last agency takes everything"})
    tests.append({"inputs": [[[30 - i * 5 - j for j in range(5)] for i in range(6)]],
                  "covers": "strictly decreasing along rows and columns (reverse-sorted table)"})
    tests.append({"inputs": [_grid(rng, 1000, 2)], "covers": "tall table n = 2, m = 1000, full range: only one agency, answer = best row minimum"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [_grid(rng, 316, 316)], "covers": "316x316 (99856 cells, at the limit), random scores over the full range"})
    tests.append({"inputs": [_grid(rng, 50_000, 2)], "covers": "m = 5*10^4, n = 2 (10^5 cells): exactly one agency, full range"})
    tests.append({"inputs": [_grid(rng, 1, 100_000)], "covers": "m = 1, n = 10^5 (maximum n): the single agency takes every language"})
    tests.append({"inputs": [_grid(rng, 10, 10_000)], "covers": "m = 10 < n = 10^4 (10^5 cells): the limit never binds, full range"})
    tests.append({"inputs": [_specialists(rng, 10_000, 10, (900_000_000, MAX_V), (1, 500_000_000))],
                  "covers": "m = 10^4, n = 10 specialists (10^5 cells, values up to 10^9): the agency limit binds"})
    # export-size: 10^5 cells with values below 10^9 (at most 9 digits) keep the stdin under 1 MiB; the quadratic scan of
    # candidate answers still has ~10^5 candidates x 10^5 cells
    tests.append({"inputs": [_grid(rng, 400, 250, 1, MAX_V - 1)],
                  "covers": "export-size: 400x250 (10^5 cells), random scores 1..999999999 (stdin < 1 MiB)"})
    tests.append({"inputs": [_specialists(rng, 25_000, 4, (60_000_000, 99_999_999), (1, 50_000_000))],
                  "covers": "export-size: 25000x4 specialists (10^5 cells, scores < 10^8): the agency limit binds"})
    return tests


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    m = rng.randint(1, 5)
    n = rng.randint(2, 5)
    if m >= 2 and rng.random() < 0.3:
        return [_specialists(rng, m, n, (6, 9), (1, 6))]
    hi = rng.choice((2, 4, 8, 20))
    return [_grid(rng, m, n, 1, hi)]


def stress_large(rng: random.Random) -> list:
    n = rng.choice((2, 3, 5, 10, 50, 316, 2000, 50_000, 100_000))
    m = max(1, MAX_CELLS // n - rng.randint(0, MAX_CELLS // n // 10))
    kind = rng.randrange(4)
    if kind == 0:
        return [_grid(rng, m, n)]
    if kind == 1:
        return [_specialists(rng, m, n, (MAX_V - 1000, MAX_V), (1, MAX_V - 1001))]
    if kind == 2:
        return [[[rng.choice((1, MAX_V, MAX_V - 1)) for _ in range(n)] for _ in range(m)]]
    return [_grid(rng, m, n, 1, 100)]
