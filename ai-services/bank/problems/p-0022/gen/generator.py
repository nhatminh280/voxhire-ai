"""Generator of p-0022: inputs = [loads], 1 <= n = len(loads) <= 2*10^5, 1 <= loads[i] <= 10^9.

The answer equals the number of strict "records" met when reading the loads from the end (excluding the last load
itself), so the interesting knob is how many records a train has: `_staircase` builds a train with a chosen density of
records (a filler is never above the current maximum to its right and is sometimes equal to it, so >= vs > matters).
Running the passes one by one costs O(n) per pass, i.e. O(n * answer): the large tests put n at the limit with an answer
of the order of n.

Capacity: an at-limit test with 10-digit loads is ~2.4 MB of JSON, so only two large tests use the full value range;
the others use 6-digit loads. Two `export-size` tests stay under the team format caps (stdin <= 1 MiB: 2*10^5 loads of
at most 4 digits, or 9*10^4 loads of 9 digits; the output is a single integer).
"""
import random

MAX_N = 200_000
MAX_V = 10**9


def _uniform(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def _staircase(rng: random.Random, n: int, p: float, lo: int, hi: int, p_equal: float = 0.15) -> list[int]:
    """Read from the end, each position is a new strict maximum with probability p (the last position always starts the
    scan); otherwise it is a filler <= the current maximum to its right (equal to it with probability p_equal).
    Record values are distinct and increasing from the end; the answer is (number of records) - 1."""
    is_rec = [rng.random() < p for _ in range(n)]
    is_rec[-1] = True
    r = min(sum(is_rec), hi - lo + 1)
    vals = sorted(rng.sample(range(lo, hi + 1), r))
    out = [0] * n
    k = 0
    cur = lo
    for i in range(n - 1, -1, -1):
        if is_rec[i] and k < r:
            cur = vals[k]
            k += 1
            out[i] = cur
        elif rng.random() < p_equal:
            out[i] = cur
        else:
            out[i] = rng.randint(lo, cur)
    return out


def _desc_blocks(rng: random.Random, n: int, top: int, max_run: int, max_gap: int) -> list[int]:
    """Non-increasing train made of runs of equal loads (run length 1..max_run, value gap 1..max_gap between runs)."""
    out = []
    v = top
    while len(out) < n:
        out += [v] * min(rng.randint(1, max_run), n - len(out))
        v = max(1, v - rng.randint(1, max_gap))
    return out


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(1, 10)
        tests.append({"inputs": [_uniform(rng, n, 1, rng.randint(3, 12))], "covers": "random small train, loads 1..12"})
    tests.append({"inputs": [_uniform(rng, 20, 1, 5)], "covers": "random n=20, loads 1..5 (many equal loads)"})
    tests.append({"inputs": [_staircase(rng, 100, 0.3, 1, MAX_V)], "covers": "n=100, a record read from the end at ~30% of the positions, full value range"})
    tests.append({"inputs": [_uniform(rng, 1000, 1, MAX_V)], "covers": "random n=1000, full value range (few records)"})
    tests.append({"inputs": [_staircase(rng, 3000, 0.3, 1, 10**6, 0.3)], "covers": "n=3000, records at ~30% of the positions, many fillers equal to the running maximum"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    front_max = [MAX_V] + _uniform(rng, 29, 1, 1000)
    alternating = []
    for i in range(10):
        alternating += [MAX_V - i, 1]
    return [
        {"inputs": [[1]], "covers": "n=1 (minimum), minimum load: answer 0"},
        {"inputs": [[MAX_V]], "covers": "n=1, maximum load 10^9: answer 0"},
        {"inputs": [[7, 3]], "covers": "n=2, heavier wagon in front: one pass"},
        {"inputs": [[3, 7]], "covers": "n=2, heaviest wagon already last: answer 0"},
        {"inputs": [[4] * 12], "covers": "all loads equal: answer 0"},
        {"inputs": [list(range(1, 51))], "covers": "sorted ascending: answer 0"},
        {"inputs": [list(range(50, 0, -1))], "covers": "sorted descending, all distinct: answer n - 1"},
        {"inputs": [[MAX_V - i for i in range(40)]], "covers": "strictly decreasing near the maximum load 10^9: answer n - 1"},
        {"inputs": [[8, 3, 8, 2, 8]], "covers": "duplicates: the last load is the maximum, which also appears earlier with lighter wagons between: answer 0"},
        {"inputs": [[3, 6, 3, 6, 3]], "covers": "duplicates: a load equal to the running maximum is not a new record (> not >=): answer 1"},
        {"inputs": [[9, 9, 7, 7, 5, 5, 3, 3]], "covers": "duplicates: descending runs of equal loads: answer = distinct loads - 1"},
        {"inputs": [[6, 1, 5, 2, 9, 3]], "covers": "zigzag: 3 descents between neighbours but only 1 record from the end"},
        {"inputs": [front_max], "covers": "maximum load 10^9 only at the front, small loads behind it"},
        {"inputs": [alternating], "covers": "alternating extremes 10^9 - i and 1, ending with 1"},
        {"inputs": [[1] * MAX_N], "covers": "n = 2*10^5 (maximum), all loads 1: answer 0"},
    ]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [list(range(MAX_N, 0, -1))], "covers": "n = 2*10^5 strictly decreasing: answer n - 1 = 199999 passes"},
        {"inputs": [_uniform(rng, MAX_N, 1, MAX_V)], "covers": "n = 2*10^5, random loads over the full range 1..10^9 (few records)"},
        {"inputs": [_staircase(rng, MAX_N, 0.5, 1, MAX_V)], "covers": "n = 2*10^5, about 10^5 records from the end, full value range"},
        {"inputs": [_desc_blocks(rng, MAX_N, MAX_N, 4, 3)], "covers": "n = 2*10^5, non-increasing runs of equal loads (about 8*10^4 distinct loads)"},
        # export-size: stdin <= 1 MiB in the team format (loads of at most 4 digits: <= 5 bytes each), the answer stays in
        # the thousands so running the passes one by one is still ~10^9 steps
        {"inputs": [_staircase(rng, MAX_N, 0.04, 1, 9999)],
         "covers": "export-size: n = 2*10^5, loads 1..9999, about 8000 records from the end"},
        # export-size: 9-digit loads (10 bytes each) -> 9*10^4 wagons, about 5*10^4 records
        {"inputs": [_staircase(rng, 90_000, 0.6, 10**8, MAX_V - 1)],
         "covers": "export-size: n = 9*10^4, 9-digit loads, about 5.4*10^4 records from the end"},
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
    kind = rng.randrange(4)
    if kind == 0:
        loads = _uniform(rng, n, 1, 3)
    elif kind == 1:
        loads = _uniform(rng, n, 1, n)
    elif kind == 2:
        loads = _uniform(rng, n, 1, MAX_V)
    else:
        loads = _staircase(rng, n, rng.choice((0.3, 0.6, 0.9)), 1, 20, 0.3)
    return [loads]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(150_000, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:
        loads = _uniform(rng, n, 1, MAX_V)
    elif kind == 1:
        loads = _staircase(rng, n, rng.uniform(0.01, 0.9), 1, MAX_V, rng.uniform(0.0, 0.4))
    elif kind == 2:
        loads = _desc_blocks(rng, n, MAX_V, rng.randint(1, 6), rng.randint(1, 5000))
    else:  # small value range: many equal loads, few records
        loads = _uniform(rng, n, 1, rng.randint(2, 1000))
    return [loads]
