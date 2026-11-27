"""Generator of p-0013: inputs = [events, need]; 1 <= n = len(events) <= 100, 1 <= events[i] <= 10^9 strictly increasing,
1 <= need <= 10^18.

lit(d) = sum of min(gap, d) over consecutive detections + d is strictly increasing in d, so `need = _lit(events, d)` (or
`_lit(events, d - 1) + 1`) makes the answer exactly d. Edge tests use this to land the answer on a gap value, one past a gap
value, beyond every gap, or at the top of the range (answer = need = 10^18 when n = 1). Large tests keep n = 100 and need
close to 10^18 (or an answer around 10^7..10^9), so trying every d one by one cannot finish.
"""
import random

MAX_N = 100
MAX_T = 10**9
MAX_NEED = 10**18


def _events(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    """n distinct sorted minutes from [lo, hi]."""
    return sorted(rng.sample(range(lo, hi + 1), n))


def _lit(events: list[int], d: int) -> int:
    return d + sum(min(b - a, d) for a, b in zip(events, events[1:]))


def _gaps(events: list[int]) -> list[int]:
    return [b - a for a, b in zip(events, events[1:])]


def _need_for_answer(rng: random.Random, events: list[int], d: int) -> int:
    """A need whose answer is exactly d (either end of the interval (lit(d-1), lit(d)])."""
    return _lit(events, d) if d == 1 or rng.random() < 0.5 else _lit(events, d - 1) + 1


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(1, 8)
        ev = _events(rng, n, 1, 40)
        if rng.random() < 0.5:
            need = rng.randint(1, 100)
            covers = "random small: n <= 8, minutes <= 40, need <= 100"
        else:
            need = _need_for_answer(rng, ev, rng.randint(1, 30))
            covers = "random small: n <= 8, minutes <= 40, answer <= 30"
        tests.append({"inputs": [ev, need], "covers": covers})
    ev = _events(rng, 20, 1, 300)
    tests.append({"inputs": [ev, rng.randint(1, 600)], "covers": "random n=20, minutes <= 300, need <= 600"})
    ev = _events(rng, 10, 1, 100)
    tests.append({"inputs": [ev, rng.randint(200, 5000)], "covers": "random n=10, need larger than the whole span (answer beyond every gap)"})
    ev = _events(rng, 50, 1, 3000)
    tests.append({"inputs": [ev, _need_for_answer(rng, ev, rng.choice(_gaps(ev)))], "covers": "random n=50, answer equal to one of the gaps"})
    ev = _events(rng, 100, 1, 10**6)
    tests.append({"inputs": [ev, rng.randint(1, 10**8)], "covers": "random n=100, minutes <= 10^6, need <= 10^8"})
    ev = _events(rng, 100, 1, MAX_T)
    tests.append({"inputs": [ev, rng.randint(1, 10**12)], "covers": "random n=100 over the full minute range, need <= 10^12"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [[rng.randint(1, MAX_T)], 1], "covers": "n=1 (minimum) and need=1 (minimum): answer 1"})
    tests.append({"inputs": [[MAX_T], MAX_NEED], "covers": "n=1, detection at 10^9 (maximum), need=10^18 (maximum): answer = need = 10^18 (top of the search range, 64-bit)"})
    tests.append({"inputs": [[1, 2], MAX_NEED], "covers": "two adjacent minutes 1, 2 and need=10^18: answer 10^18 - 1"})
    tests.append({"inputs": [[1, MAX_T], MAX_NEED], "covers": "first detection at 1 (minimum), last at 10^9 (maximum), need=10^18"})
    ev = _events(rng, MAX_N, 1, MAX_T)
    tests.append({"inputs": [ev, MAX_N], "covers": "n=100 (maximum), need = n: d = 1 already suffices"})
    ev = _events(rng, MAX_N, 1, MAX_T)
    tests.append({"inputs": [ev, 1], "covers": "n=100, need=1: answer 1"})
    ev = sorted(rng.sample(range(1, 500), 50))
    ev = [2 * x for x in ev]  # every gap >= 2
    tests.append({"inputs": [ev, len(ev) + 1], "covers": "need = n + 1 with every gap >= 2: answer 2 (one step above d = 1)"})
    tests.append({"inputs": [list(range(1, 101)), 1000], "covers": "sorted consecutive minutes 1..100 (all gaps 1): lit(d) = 99 + d, answer 901"})
    ev = [7 * i for i in range(1, 31)]
    tests.append({"inputs": [ev, 30 * 6 + 1], "covers": "all gaps equal (7, duplicates), need = lit(6) + 1: answer equals the common gap"})
    ev = _events(rng, 12, 1, 200)
    tests.append({"inputs": [ev, _lit(ev, max(_gaps(ev)))], "covers": "need = lit(largest gap): answer exactly the largest gap (boundary of min(gap, d))"})
    ev = _events(rng, 15, 1, 300)
    g = sorted(_gaps(ev))[len(ev) // 2]
    tests.append({"inputs": [ev, _lit(ev, g) + 1], "covers": "need = lit(g) + 1 for a middle gap g: answer g + 1 (off-by-one at a gap value)"})
    ev = sorted(rng.sample(range(1, 100), 20))
    ev = [x * 10**7 for x in ev]  # every gap >= 10^7
    tests.append({"inputs": [ev, 20 * 12345 + 1], "covers": "every gap larger than the answer: answer = ceil(need / n) = 12346"})
    tests.append({"inputs": [[1, MAX_T], 5 * 10**9], "covers": "need and answer beyond 2^31 (32-bit overflow): answer 4000000001"})
    tests.append({"inputs": [list(range(1, 100)) + [MAX_T], MAX_T], "covers": "99 consecutive minutes then one far detection: one huge gap among tiny ones, answer inside the huge gap"})
    tests.append({"inputs": [list(range(MAX_T - 99, MAX_T + 1)), MAX_NEED], "covers": "n=100 consecutive minutes at the top of the range (10^9 - 99 .. 10^9), need=10^18"})
    tests.append({"inputs": [[1, 3, 6, 10, 15], 15], "covers": "small, gaps 2, 3, 4, 5 (increasing), need=15: answer 4"})
    tests.append({"inputs": [[1, 6, 10, 13, 15], 15], "covers": "small, gaps 5, 4, 3, 2 (decreasing), need=15: answer 4"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    ev = _events(rng, MAX_N, 1, MAX_T)
    tests.append({"inputs": [ev, MAX_NEED], "covers": "n=100, random minutes over the full range, need=10^18 (maximum)"})
    ev = _events(rng, MAX_N, 1, MAX_T)
    tests.append({"inputs": [ev, rng.randint(10**17, MAX_NEED)], "covers": "n=100, random minutes, random need in [10^17, 10^18]"})
    ev = _events(rng, MAX_N, 1, MAX_T)
    d = sorted(_gaps(ev))[60]
    tests.append({"inputs": [ev, _need_for_answer(rng, ev, d)], "covers": "n=100, random minutes, answer equal to a middle gap (about 10^7)"})
    tests.append({"inputs": [list(range(1, 101)), MAX_NEED - rng.randint(0, 10**9)], "covers": "n=100 consecutive minutes (all gaps 1), need close to 10^18"})
    ev = _events(rng, 90, 1, 1000) + _events(rng, 10, 10**8, MAX_T)  # disjoint ranges: 100 distinct sorted minutes
    tests.append({"inputs": [ev, rng.randint(10**17, MAX_NEED)], "covers": "n=100, 90 dense minutes then 10 far ones (tiny and huge gaps mixed), need >= 10^17"})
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
    # tiny on purpose: a brute force that tries every d and lights minutes one by one must finish in well under a second
    n = rng.randint(1, 6)
    ev = _events(rng, n, 1, 25)
    kind = rng.randrange(4)
    if kind == 0:
        need = rng.randint(1, n)  # answer 1
    elif kind == 1:
        need = rng.randint(1, 50)
    elif kind == 2:
        need = _lit(ev, rng.randint(1, 20))
    else:
        need = _lit(ev, rng.randint(0, 19)) + 1
    return [ev, need]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(80, MAX_N)
    shape = rng.randrange(3)
    if shape == 0:
        ev = _events(rng, n, 1, MAX_T)
    elif shape == 1:
        start = rng.randint(1, MAX_T - 1000)
        ev = _events(rng, n, start, start + 1000)  # dense: small gaps
    else:
        ev = _events(rng, n // 2, 1, 10**4) + _events(rng, n - n // 2, 10**8, MAX_T)  # tiny and huge gaps mixed
    kind = rng.randrange(3)
    if kind == 0:
        need = rng.choice((MAX_NEED, rng.randint(10**17, MAX_NEED)))
    elif kind == 1:
        need = rng.randint(1, 10 ** rng.randint(1, 18))
    else:
        need = _need_for_answer(rng, ev, rng.randint(1, MAX_T))
    return [ev, need]
