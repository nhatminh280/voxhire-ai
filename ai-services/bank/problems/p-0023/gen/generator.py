"""Generator of p-0023: inputs = [panel, min_arm]; 1 <= min_arm <= n = len(panel) <= 10, 1 <= m = len(panel[0]) <= 19,
cells '.' (dark) or '#' (lit).

A chevron with tip (r, c) and arm d lights (r, c) and (r - h, c - h), (r - h, c + h) for h = 1..d; it fits iff
d <= r, c - d >= 0 and c + d <= m - 1. Most panels are unions of random chevrons (answer YES when every arm is >= min_arm),
then optionally mutated: one stray lit cell, one lit cell switched off, or a few chevrons one cell too short. `_ok` (the
rule of the statement) is used ONLY to steer those mutations towards an impossible panel; expected answers come from ref_a.

Edge tests add, on purpose, the inputs where accepted solutions are most likely to slip: arm exactly min_arm / min_arm - 1,
a chevron much longer than min_arm (marking only min_arm levels misses its top), unequal arms (arm = the SHORTER side),
a dark gap on an arm, lit cells covered only by somebody else's chevron, chevrons touching the borders, the Python negative
index wrap-around (row and column), one row / one column, min_arm = n, and tall / wide panels (rows vs columns).

All panels are tiny (at most 10 x 19 = 190 cells), so every large test is far below the export caps (stdin <= 1 MiB,
stdout <= 60 000 bytes); the "export-size" ones are additionally impossible panels with many candidate chevrons, where an
exhaustive search over subsets of chevrons cannot finish.
"""
import random

MAX_N = 10
MAX_M = 19


def _blank(n: int, m: int) -> list[list[str]]:
    return [["."] * m for _ in range(n)]


def _rows(g: list[list[str]]) -> list[str]:
    return ["".join(row) for row in g]


def _t(g, k: int, covers: str) -> dict:
    panel = g if isinstance(g[0], str) else _rows(g)
    return {"inputs": [panel, k], "covers": covers}


def _stamp(g: list[list[str]], r: int, c: int, d: int) -> None:
    g[r][c] = "#"
    for h in range(1, d + 1):
        g[r - h][c - h] = "#"
        g[r - h][c + h] = "#"


def _max_arm(n: int, m: int) -> int:
    return min(n - 1, (m - 1) // 2)


def _chevron(rng: random.Random, n: int, m: int, lo: int, hi: int):
    """A random chevron (r, c, d) with lo <= d <= hi that fits on an n x m panel, or None if none fits."""
    hi = min(hi, _max_arm(n, m))
    lo = max(lo, 1)
    if lo > hi:
        return None
    d = rng.randint(lo, hi)
    return rng.randint(d, n - 1), rng.randint(d, m - 1 - d), d


def _union(rng: random.Random, n: int, m: int, lo: int, count: int, hi: int = MAX_N) -> list[list[str]]:
    g = _blank(n, m)
    for _ in range(count):
        ch = _chevron(rng, n, m, lo, hi)
        if ch is None:
            break
        _stamp(g, *ch)
    return g


def _ok(g: list[list[str]], k: int) -> bool:
    """The rule of the statement (steering only): every lit cell lies on a maximal all-lit chevron of arm >= k."""
    n, m = len(g), len(g[0])
    seen = [[False] * m for _ in range(n)]
    for r in range(n):
        for c in range(m):
            if g[r][c] != "#":
                continue
            d = 0
            while d + 1 <= r and c - d - 1 >= 0 and c + d + 1 < m and g[r - d - 1][c - d - 1] == "#" and g[r - d - 1][c + d + 1] == "#":
                d += 1
            if d >= k:
                for h in range(d + 1):
                    seen[r - h][c - h] = seen[r - h][c + h] = True
    return all(seen[r][c] or g[r][c] != "#" for r in range(n) for c in range(m))


def _add_stray(rng: random.Random, g: list[list[str]], k: int) -> list[list[str]]:
    """Light one dark cell so that the panel becomes impossible (first such cell in a random order; unchanged if none)."""
    cells = [(r, c) for r in range(len(g)) for c in range(len(g[0])) if g[r][c] == "."]
    rng.shuffle(cells)
    for r, c in cells:
        g[r][c] = "#"
        if not _ok(g, k):
            return g
        g[r][c] = "."
    return g


def _drop_one(rng: random.Random, g: list[list[str]], k: int) -> list[list[str]]:
    """Switch off one lit cell so that the panel becomes impossible (unchanged if none)."""
    cells = [(r, c) for r in range(len(g)) for c in range(len(g[0])) if g[r][c] == "#"]
    rng.shuffle(cells)
    for r, c in cells:
        g[r][c] = "."
        if not _ok(g, k):
            return g
        g[r][c] = "#"
    return g


def _with_short(rng: random.Random, n: int, m: int, k: int, count: int, short: int, hi: int = MAX_N) -> list[list[str]]:
    """`count` chevrons with arm >= k plus `short` chevrons of arm exactly k - 1 (k >= 2), retried until impossible."""
    g = _union(rng, n, m, k, count, hi)
    for _ in range(50):
        h = [row[:] for row in g]
        for _ in range(short):
            ch = _chevron(rng, n, m, k - 1, k - 1)
            if ch is not None:
                _stamp(h, *ch)
        if not _ok(h, k):
            return h
    return h


def _noise(rng: random.Random, n: int, m: int, p: float) -> list[list[str]]:
    return [["#" if rng.random() < p else "." for _ in range(m)] for _ in range(n)]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    n, m = rng.randint(3, 5), rng.randint(5, 9)
    tests.append(_t(_union(rng, n, m, 1, rng.randint(2, 3)), 1, f"{n}x{m}, union of 2-3 random chevrons, min_arm=1"))
    n, m = rng.randint(5, 7), rng.randint(7, 11)
    tests.append(_t(_union(rng, n, m, 2, rng.randint(2, 4)), 2, f"{n}x{m}, union of 2-4 random chevrons with arm >= 2, min_arm=2"))
    n, m = rng.randint(4, 6), rng.randint(6, 10)
    tests.append(_t(_add_stray(rng, _union(rng, n, m, 1, 3), 1), 1, f"{n}x{m}, union of 3 chevrons plus one stray lit cell, min_arm=1"))
    n, m = rng.randint(5, 7), rng.randint(7, 11)
    tests.append(_t(_drop_one(rng, _union(rng, n, m, 2, 3), 2), 2, f"{n}x{m}, union of 3 chevrons with one lit cell switched off, min_arm=2"))
    n, m = rng.randint(3, 5), rng.randint(3, 7)
    tests.append(_t(_noise(rng, n, m, 0.5), 1, f"{n}x{m}, random cells (density 0.5), min_arm=1"))
    tests.append(_t(_union(rng, 4, 9, 1, 4), 1, "4x9, union of 4 random chevrons, min_arm=1"))
    tests.append(_t(_union(rng, 7, 13, 3, 5), 3, "7x13, union of 5 chevrons with arm >= 3, min_arm=3"))
    tests.append(_t(_add_stray(rng, _union(rng, 8, 15, 1, 8), 1), 1, "8x15, union of 8 chevrons plus one stray lit cell, min_arm=1"))
    tests.append(_t(_with_short(rng, 6, 11, 2, 3, 1), 2, "6x11, 3 chevrons with arm >= 2 plus one of arm 1, min_arm=2"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    exact = _blank(5, 9)
    _stamp(exact, 3, 4, 3)
    short = _blank(5, 9)
    _stamp(short, 3, 4, 3)
    longest = _blank(6, 11)
    _stamp(longest, 5, 5, 5)
    overlap = _blank(5, 9)
    for r, c, d in ((4, 4, 3), (3, 3, 2), (4, 6, 2)):
        _stamp(overlap, r, c, d)
    full = _blank(5, 9)
    _stamp(full, 4, 4, 4)
    too_short = _blank(6, 13)
    _stamp(too_short, 5, 6, 5)
    tall = _blank(10, 3)
    for r in range(1, 10):
        _stamp(tall, r, 1, 1)
    wide = _blank(2, 19)
    for c in range(1, 19, 2):
        _stamp(wide, 1, c, 1)
    return [
        _t(["."], 1, "n=1, m=1 (minimum), one dark cell: zero chevrons -> YES"),
        _t(["#"], 1, "n=1, m=1 (minimum), one lit cell: a single cell is not a chevron -> NO"),
        _t(["#" * MAX_M], 1, "n=1, m=19 (maximum m), whole row lit, min_arm=1=n: no chevron fits in one row"),
        _t(["#"] * MAX_N, 1, "n=10 (maximum n), m=1, whole column lit: no chevron fits in one column"),
        _t(_blank(MAX_N, MAX_M), 7, "n=10, m=19 (maximum), all dark, min_arm=7: zero chevrons -> YES"),
        _t(exact, 3, "single chevron with arm exactly min_arm=3 (d >= k, not d > k) -> YES"),
        _t(short, 4, "single chevron with arm 3 = min_arm - 1 -> NO"),
        _t(longest, 1, "single chevron with arm 5 >> min_arm=1: lighting only min_arm levels per tip misses its top -> YES"),
        _t([".#.......", "..#......", "...#...#.", "....#.#..", ".....#..."], 2,
           "unequal arms (left 4, right 2) at tip (4, 5): arm = the SHORTER side, the extra left cells stay uncovered -> NO"),
        _t(overlap, 2, "three overlapping chevrons (cells lit twice), min_arm=2; several lit cells are no arm-2 tip themselves -> YES"),
        _t(full, 4, "chevron touching the top row and both side borders (c-d=0, c+d=m-1), min_arm=4 -> YES"),
        _t(["...#..", "..#...", ".#....", "#....."], 1, "half chevron leaning on the left border (its left arm would leave the panel) -> NO"),
        _t([".#..#", "#...."], 1, "Python wrap-around trap (column): tip (1, 0) has no left arm; index -1 would read the last column -> NO"),
        _t([".#.", "...", "#.#"], 1, "Python wrap-around trap (row): (0, 1) is on the top row; row index -1 would read the bottom row -> NO"),
        _t(too_short, 6, "min_arm = n = 6: even the largest chevron that fits (arm 5) is too short -> NO"),
        _t([".........", ".#.....#.", "......#..", "...#.#...", "....#...."], 1,
           "dark gap on the left arm (level 2) of tip (4, 4) cuts the chevron to arm 1: cells above the gap cannot be covered -> NO"),
        _t(tall, 1, "tall narrow panel n=10, m=3: nine stacked arm-1 chevrons (rows vs columns) -> YES"),
        _t(wide, 1, "wide panel n=2, m=19: nine arm-1 chevrons side by side sharing top cells -> YES"),
        _t(["#####"] * 4, 1, "4x5 panel with every cell lit: the bottom corners can only be tips without arms -> NO"),
    ]


def _large(rng: random.Random) -> list[dict]:
    n, m = MAX_N, MAX_M
    return [
        _t(["#" * m] * n, 1, "n=10, m=19 (maximum), every cell lit, min_arm=1: bottom corners cannot be covered -> NO; most candidate chevrons"),
        _t(_union(rng, n, m, 1, 30), 1, "n=10, m=19, union of 30 random chevrons (arm 1..9), min_arm=1"),
        _t(_union(rng, n, m, 3, 14), 3, "n=10, m=19, union of 14 random chevrons (arm 3..9), min_arm=3"),
        _t(_t_largest(), 9, "n=10, m=19, min_arm=9: the only arm-9 chevron that fits (tip (9, 9)) -> YES"),
        _t(_add_stray(rng, _union(rng, n, m, 2, 25), 2), 2,
           "export-size: n=10, m=19, union of 25 chevrons (arm >= 2) plus one stray lit cell, min_arm=2: impossible, many candidate chevrons"),
        _t(_drop_one(rng, _union(rng, n, m, 1, 20), 1), 1,
           "export-size: n=10, m=19, union of 20 chevrons with one lit cell switched off, min_arm=1: impossible, many candidate chevrons"),
        _t(_with_short(rng, n, m, 4, 12, 2), 4,
           "export-size: n=10, m=19, 12 chevrons with arm >= 4 plus 2 of arm 3, min_arm=4: impossible, many candidate chevrons"),
    ]


def _t_largest() -> list[list[str]]:
    g = _blank(MAX_N, MAX_M)
    _stamp(g, 9, 9, 9)
    return g


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def _random_panel(rng: random.Random, n: int, m: int, k: int, many: int) -> list[list[str]]:
    kind = rng.randrange(6)
    if kind == 0:
        return _union(rng, n, m, k, rng.randint(0, many))
    if kind == 1:  # union, then one random cell flipped
        g = _union(rng, n, m, k, rng.randint(1, many))
        r, c = rng.randrange(n), rng.randrange(m)
        g[r][c] = "." if g[r][c] == "#" else "#"
        return g
    if kind == 2:
        return _noise(rng, n, m, rng.choice((0.3, 0.5, 0.8)))
    if kind == 3:  # every cell lit, or every cell dark
        return _noise(rng, n, m, 1.0 if rng.random() < 0.5 else 0.0)
    if kind == 4:  # some chevrons one cell too short
        g = _union(rng, n, m, k, rng.randint(0, many))
        for _ in range(rng.randint(1, 2)):
            ch = _chevron(rng, n, m, k - 1, k - 1)
            if ch is not None:
                _stamp(g, *ch)
        return g
    return _union(rng, n, m, 1, rng.randint(1, many))  # arms of any length, min_arm drawn independently


def stress_small(rng: random.Random) -> list:
    # at most 4 x 6 cells: at most 16 chevrons fit (min_arm=1), so a subset-enumerating brute stays fast
    n = rng.randint(1, 4)
    m = rng.randint(1, 6)
    k = rng.randint(1, n)
    return [_rows(_random_panel(rng, n, m, k, 3)), k]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(8, MAX_N)
    m = rng.randint(15, MAX_M)
    k = rng.choice((1, 1, 2, 2, 3, rng.randint(1, n)))
    return [_rows(_random_panel(rng, n, m, k, rng.randint(5, 30))), k]
