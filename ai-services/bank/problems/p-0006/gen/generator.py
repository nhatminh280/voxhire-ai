"""Generator of p-0006: inputs = [runs], 1 <= n = len(runs) <= 1000, 1 <= runs[i] <= 10^9.

runs[0], runs[2], ... are push runs, runs[1], runs[3], ... are pop runs. Edge tests target: a single run (no pop at all),
the smallest window, answers equal to a run length of 10^9 (expanding the actions is impossible), answers above 2^31 and
2^32, a pop run that sinks below the start (windows on both sides must not be joined), repeated pieces at the same level
(concatenations), deep levels above 2^32, a trailing push run, and monotone runs. Large tests are all at n = 1000.
"""
import random

MAX_N = 1000
MAX_C = 10**9


def _rand(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def _clamp(x: int) -> int:
    return max(1, min(MAX_C, x))


def _hover(rng: random.Random, n: int, lo: int, hi: int, noise: int) -> list[int]:
    """Push runs drawn from [lo, hi]; each pop run equals the push run before it +- noise: the stack height hovers."""
    out = []
    for i in range(n):
        out.append(rng.randint(lo, hi) if i % 2 == 0 else _clamp(out[-1] + rng.randint(-noise, noise)))
    return out


def _exact_returns(rng: random.Random, n: int, lo: int, hi: int) -> list[int]:
    """Every pop run removes exactly what the push run before it added: the height returns to 0 after each pair."""
    out = []
    for i in range(n):
        out.append(rng.randint(lo, hi) if i % 2 == 0 else out[-1])
    return out


def _mountain(rng: random.Random, n: int) -> list[int]:
    """Climb with (big push, small pop) pairs, then descend with (small push, big pop) pairs: heights far above 2^32."""
    pairs = n // 2
    up = pairs // 2
    out = []
    for k in range(pairs):
        if k < up:
            out += [rng.randint(MAX_C - 1000, MAX_C), rng.randint(1, 3)]
        else:
            out += [rng.randint(1, 3), rng.randint(MAX_C - 1000, MAX_C)]
    if n % 2:
        out.append(rng.randint(1, MAX_C))
    return out


def _basic(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [_rand(rng, rng.randint(1, 6), 1, 3)], "covers": "random tiny, runs 1..3"},
        {"inputs": [_rand(rng, rng.randint(6, 12), 1, 4)], "covers": "random small, runs 1..4"},
        {"inputs": [_rand(rng, rng.randint(10, 20), 1, 5)], "covers": "random small, runs 1..5"},
        {"inputs": [_rand(rng, 30, 1, 10)], "covers": "random n=30, runs 1..10"},
        {"inputs": [_rand(rng, 51, 1, 100)], "covers": "random n=51 (ends with a push run), runs 1..100"},
        {"inputs": [_rand(rng, 100, 1, MAX_C)], "covers": "random n=100, runs up to 10^9"},
        {"inputs": [_hover(rng, 200, 1, 20, 2)], "covers": "n=200, each pop run close to the push run before it (height hovers)"},
        {"inputs": [_rand(rng, 300, 1, 3)], "covers": "random n=300, runs 1..3 (many matches)"},
        {"inputs": [_rand(rng, 500, 1, 10**6)], "covers": "random n=500, runs up to 10^6"},
    ]


def _edge(rng: random.Random) -> list[dict]:
    asc = list(range(1, 21))
    return [
        {"inputs": [[1]], "covers": "n=1 (minimum), runs[0]=1 (minimum): only pushes, answer 0"},
        {"inputs": [[MAX_C]], "covers": "n=1, runs[0]=10^9 (maximum): only pushes, answer 0"},
        {"inputs": [[1, 1]], "covers": "n=2, smallest self-contained window: answer 1"},
        {"inputs": [[MAX_C, MAX_C]], "covers": "n=2, both runs 10^9: answer 10^9 (2*10^9 actions, cannot expand)"},
        {"inputs": [[MAX_C] * 4], "covers": "all runs 10^9, n=4: answer 2*10^9+1 exceeds 32-bit signed"},
        {"inputs": [[MAX_C] * 10], "covers": "all runs 10^9, n=10: answer above 2^32"},
        {"inputs": [[1, MAX_C, 1, 1, 1, 1]], "covers": "first pop run sinks 10^9 - 1 below the start; later windows counted afresh"},
        {"inputs": [[1, 1, 1, 2, 1, 1]], "covers": "pop run dips one below the start: pieces before and after the dip must not be joined"},
        {"inputs": [[3, 1, 1, 1, 1, 1, 1, 3]], "covers": "repeated pieces at a nonzero level inside one big window (concatenations)"},
        {"inputs": [[2, 2, 2, 2, 2, 2]], "covers": "height returns exactly to 0 after every pop run (duplicates, concatenations at level 0)"},
        {"inputs": [[4, 2, 3, 3, 2, 4]], "covers": "pop run returns exactly to an earlier pop-run level after a higher excursion"},
        {"inputs": [[2, 1, 2, 1, 5]], "covers": "odd n: trailing push run contributes nothing"},
        {"inputs": [[1, 5, 2, 7, 3, 9]], "covers": "every pop run is longer than everything pushed before (repeated resets)"},
        {"inputs": [[5, 1] * 4], "covers": "pop runs much shorter than push runs: height only climbs, no joining across levels"},
        {"inputs": [[1] * 20], "covers": "all runs 1 (identical pieces): answer 10*11/2 = 55"},
        {"inputs": [[7] * 12], "covers": "all runs equal 7 (duplicates)"},
        {"inputs": [asc], "covers": "runs sorted ascending 1..20"},
        {"inputs": [asc[::-1]], "covers": "runs sorted descending 20..1"},
        {"inputs": [[MAX_C, 1] * 10 + [1, MAX_C] * 10], "covers": "height climbs to ~10^10 (above 2^32) and comes back: 64-bit levels"},
        {"inputs": [_hover(rng, 40, MAX_C - 5, MAX_C, 3)], "covers": "runs near 10^9, pop runs within +-3 of the push run before (height hovers)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [_rand(rng, MAX_N, 1, MAX_C)], "covers": "n=1000, runs uniform in [1, 10^9]"},
        {"inputs": [[MAX_C] * MAX_N], "covers": "n=1000, every run 10^9"},
        {"inputs": [[1] * MAX_N], "covers": "n=1000, every run 1: answer 500*501/2 = 125250"},
        {"inputs": [_rand(rng, MAX_N, 1, 3)], "covers": "n=1000, runs 1..3 (many matches and concatenations)"},
        {"inputs": [_exact_returns(rng, MAX_N, 1, MAX_C)], "covers": "n=1000, runs up to 10^9, each pop run returns the height exactly to 0"},
        {"inputs": [_mountain(rng, MAX_N)], "covers": "n=1000, height climbs to ~2.5*10^11 and comes back down"},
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
    n = rng.randint(1, 10)
    hi = rng.choice((1, 2, 3, 3, 4, 5))
    if rng.random() < 0.3:
        return [_hover(rng, n, 1, hi, 1)]
    return [_rand(rng, n, 1, hi)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 100, MAX_N)
    kind = rng.randrange(6)
    if kind == 0:
        runs = _rand(rng, n, 1, MAX_C)
    elif kind == 1:
        runs = _rand(rng, n, 1, rng.choice((2, 3, 10)))
    elif kind == 2:
        runs = _hover(rng, n, MAX_C // 2, MAX_C, rng.choice((1, 3, 1000)))
    elif kind == 3:
        runs = _exact_returns(rng, n, 1, MAX_C)
    elif kind == 4:
        runs = [rng.choice((1, MAX_C)) for _ in range(n)]
    else:
        runs = _mountain(rng, n)
    return [runs]
