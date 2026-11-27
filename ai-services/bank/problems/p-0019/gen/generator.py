"""Generator of p-0019: inputs = [clips, segments], 1 <= segments <= n = len(clips) <= 10^5, |clips[i]| <= 10^9, distinct.

The answer is True iff the strip can be cut into exactly `segments` pieces that, rearranged, give an increasing strip.
Uniformly random strips need almost n pieces, so most tests are built from a sorted run of distinct values cut into
m blocks that are then shuffled ("block shuffle"); `segments` is then chosen around the number of pieces really needed
(computed here by `_needed`): exactly that many (tight YES), one fewer (tight NO), or more (YES with extra cuts).
Edge tests add the classic slips on purpose: n = 1, value 0, values +-10^9, values with gaps (not consecutive integers),
one descent but many pieces (counting descents instead of rank breaks), the smallest value first (an off-by-one start),
segments = n, sorted and reverse-sorted strips. Values are always distinct (the constraint forbids duplicates).
"""
import random

MAX_N = 100_000
BIG = 10**9


def _needed(a: list[int]) -> int:
    """Number of pieces in the best cut: 1 + positions where the next clip is not the next value in sorted order."""
    rank = {v: i for i, v in enumerate(sorted(a))}
    return 1 + sum(1 for i in range(1, len(a)) if rank[a[i]] != rank[a[i - 1]] + 1)


def _values(rng: random.Random, n: int, lo: int = -BIG, hi: int = BIG) -> list[int]:
    """n distinct values in lo..hi, sorted ascending."""
    return sorted(rng.sample(range(lo, hi + 1), n))


def _with_extremes(rng: random.Random, n: int) -> list[int]:
    """n >= 2 distinct values in -10^9..10^9 that include both -10^9 and 10^9, sorted ascending."""
    return [-BIG] + _values(rng, n - 2, -BIG + 1, BIG - 1) + [BIG]


def _block_shuffle(rng: random.Random, vals: list[int], m: int) -> list[int]:
    """Cuts the sorted list `vals` into m non-empty blocks at random places and shuffles the blocks."""
    n = len(vals)
    m = max(1, min(m, n))
    cuts = sorted(rng.sample(range(1, n), m - 1)) if m > 1 else []
    bounds = [0] + cuts + [n]
    blocks = [vals[bounds[i] : bounds[i + 1]] for i in range(m)]
    rng.shuffle(blocks)
    return [x for b in blocks for x in b]


def _strip(rng: random.Random, vals: list[int], m: int, min_need: int = 2) -> list[int]:
    """A block shuffle of `vals` into m blocks that really needs at least `min_need` pieces (re-shuffled otherwise:
    shuffled blocks can land back in order and merge)."""
    while True:
        a = _block_shuffle(rng, vals, m)
        if _needed(a) >= min_need:
            return a


def _k_around(rng: random.Random, a: list[int], mode: str) -> int:
    """segments for strip a: 'tight' = exactly the pieces needed, 'short' = one fewer (clamped to 1),
    'extra' = needed + something (clamped to n), 'any' = uniform in 1..n."""
    n = len(a)
    need = _needed(a)
    if mode == "tight":
        return need
    if mode == "short":
        return max(1, need - 1)
    if mode == "extra":
        return min(n, need + rng.randint(1, max(1, n // 3)))
    return rng.randint(1, n)


def _t(clips: list[int], segments: int, covers: str) -> dict:
    return {"inputs": [clips, segments], "covers": covers}


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for mode in ("tight", "short", "extra"):
        n = rng.randint(4, 10)
        a = _strip(rng, _values(rng, n, -30, 30), rng.randint(2, max(2, n // 2)))
        tests.append(_t(a, _k_around(rng, a, mode), f"random small block shuffle, segments {mode}"))
    for _ in range(2):
        n = rng.randint(3, 9)
        a = _values(rng, n, -20, 20)
        rng.shuffle(a)
        tests.append(_t(a, rng.randint(1, n), "random small permutation, random segments"))
    a = _strip(rng, _values(rng, 50, -1000, 1000), 8)
    tests.append(_t(a, _k_around(rng, a, "tight"), "n=50 block shuffle (8 blocks), segments tight"))
    a = _strip(rng, _values(rng, 50, -1000, 1000), 8)
    tests.append(_t(a, _k_around(rng, a, "short"), "n=50 block shuffle (8 blocks), segments one fewer than needed"))
    a = _block_shuffle(rng, _values(rng, 200), 40)
    tests.append(_t(a, _k_around(rng, a, "any"), "n=200 block shuffle (40 blocks), values up to +-10^9, random segments"))
    a = _block_shuffle(rng, _values(rng, 2000), 300)
    tests.append(_t(a, _k_around(rng, a, "tight"), "n=2000 block shuffle (300 blocks), segments tight"))
    a = _block_shuffle(rng, _values(rng, 2000), 300)
    tests.append(_t(a, _k_around(rng, a, "short"), "n=2000 block shuffle (300 blocks), segments one fewer than needed"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    gaps = _block_shuffle(rng, [v * 17 - 50 for v in range(10)], 3)  # values with gaps of 17, not consecutive integers
    neg = _strip(rng, _values(rng, 15, -BIG, -1), 5)
    perm = _values(rng, 15, -100, 100)
    rng.shuffle(perm)
    mid = _strip(rng, _values(rng, 30, -500, 500), 9)
    return [
        _t([rng.randint(-BIG, BIG)], 1, "n=1 (minimum), segments=1: YES"),
        _t([0], 1, "n=1, value 0 (a 0 used as a 'missing' sentinel breaks): YES"),
        _t([-4, 6], 1, "n=2 already increasing, segments=1: YES"),
        _t([6, -4], 1, "n=2 decreasing, segments=1: NO"),
        _t([0, -1], 2, "n=2 decreasing with 0, segments=n=2: YES"),
        _t([-BIG, BIG], 1, "extreme values -10^9, 10^9 in order: YES"),
        _t([BIG, -BIG, 0], 2, "extreme values 10^9, -10^9 then 0: needs 2 pieces, segments=2: YES"),
        _t([BIG, 0, -BIG], 2, "extreme values in decreasing order: needs 3 pieces, segments=2: NO"),
        _t([v * 13 - 70 for v in range(12)], 1, "sorted ascending with gaps of 13 (not consecutive integers), segments=1: YES"),
        _t(gaps, _needed(gaps), "block shuffle of values with gaps (checking value + 1 instead of rank fails): segments tight YES"),
        _t(list(range(12, 0, -1)), 12, "sorted descending, segments=n: YES"),
        _t(list(range(12, 0, -1)), 11, "sorted descending, segments=n-1: NO"),
        _t([1, 4, 2, 5, 3, 6], 3, "only 2 descents but every clip starts a new piece (counting descents fails): NO"),
        _t([1, 2, 7, 8, 3, 4], 2, "blocks [1,2] [7,8] [3,4]: one descent, needs 3 pieces: NO"),
        _t([1, 3, 2], 2, "smallest value first, needs 3 = segments+1 (a start rank of -1 hides the first piece): NO"),
        _t(neg, _needed(neg) - 1, "all values negative, block shuffle, segments one fewer than needed: NO"),
        _t(perm, 15, "random permutation, segments=n (always possible): YES"),
        _t(mid, _needed(mid), "n=30 block shuffle, segments exactly the pieces needed: YES"),
        _t(mid, _needed(mid) - 1, "same strip, segments one fewer than needed: NO"),
    ]


def _large(rng: random.Random) -> list[dict]:
    n = MAX_N
    perm = _values(rng, n)
    rng.shuffle(perm)
    blocks = _strip(rng, _with_extremes(rng, n), 1000)
    ascending = _with_extremes(rng, n)
    descending = sorted(_values(rng, n), reverse=True)
    small1 = _block_shuffle(rng, _values(rng, n, -400_000, 400_000), 300)
    small2 = _values(rng, n, -400_000, 400_000)
    rng.shuffle(small2)
    return [
        _t(perm, _needed(perm), "n=10^5, random permutation of values up to +-10^9 (almost every clip a piece), segments tight: YES"),
        _t(blocks, _needed(blocks) - 1, "n=10^5, block shuffle (1000 blocks) incl. -10^9 and 10^9, segments one fewer than needed: NO"),
        _t(ascending, 1, "n=10^5, sorted ascending incl. -10^9 and 10^9, segments=1: YES"),
        _t(descending, n - 1, "n=10^5, sorted descending, segments=n-1: NO"),
        _t(small1, _needed(small1), "export-size: n=10^5, values in +-4*10^5 (stdin < 1 MiB), block shuffle (300 blocks), segments tight: YES"),
        _t(small2, _needed(small2) - 1, "export-size: n=10^5, values in +-4*10^5 (stdin < 1 MiB), random permutation, segments one fewer: NO"),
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
    n = rng.randint(1, 7)  # brute enumerates every cut and every order of the pieces: keep n tiny
    kind = rng.randrange(4)
    if kind == 0:
        a = _values(rng, n, -8, 8)
        rng.shuffle(a)
    elif kind == 3:  # small values mixed with the extremes
        a = sorted({rng.choice((rng.randint(-5, 5), BIG, -BIG, 0)) for _ in range(n)})
        rng.shuffle(a)
    else:
        a = _block_shuffle(rng, _values(rng, n, -8, 8), rng.randint(1, n))
    mode = rng.choice(("tight", "short", "short", "extra", "any"))
    return [a, _k_around(rng, a, mode)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(50_000, MAX_N)
    kind = rng.randrange(3)
    if kind == 0:
        a = _values(rng, n)
        rng.shuffle(a)
    elif kind == 1:
        a = _block_shuffle(rng, _values(rng, n), rng.choice((1, 2, 50, 5000, n // 2)))
    else:
        a = _block_shuffle(rng, _with_extremes(rng, n), rng.randint(2, 200))
    mode = rng.choice(("tight", "short", "extra", "any"))
    return [a, _k_around(rng, a, mode)]
