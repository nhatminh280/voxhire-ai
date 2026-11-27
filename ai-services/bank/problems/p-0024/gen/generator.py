import random

SIDE = 1_000_000
MAX_TRACES = 200_000
MAX_PROBES = 300_000


# ---------------------------------------------------------------- building blocks

def _traces(rng: random.Random, cnt: int, pools: "list[tuple[int, int]]") -> list[int]:
    """0, SIDE and cnt - 2 distinct inner coordinates drawn from the inclusive ranges `pools` (inside [1, SIDE - 1]), sorted."""
    sizes = [b - a + 1 for a, b in pools]
    picks = sorted(rng.sample(range(sum(sizes)), cnt - 2))
    out = [0]
    base, r = 0, 0
    for p in picks:
        while p >= base + sizes[r]:
            base += sizes[r]
            r += 1
        out.append(pools[r][0] + p - base)
    out.append(SIDE)
    return out


def _gaps(*windows: "tuple[int, int]") -> "list[tuple[int, int]]":
    """[1, SIDE - 1] minus the given open windows (lo, hi): traces avoid them, so each window becomes one wide strip."""
    pools, lo = [], 1
    for a, b in sorted(windows):
        if a >= lo:
            pools.append((lo, a))
        lo = b
    pools.append((lo, SIDE - 1))
    return pools


class _Board:
    def __init__(self, rng: random.Random, v: list[int], h: list[int]):
        self.rng, self.v, self.h = rng, v, h
        self.vset, self.hset = set(v), set(h)
        self.seen: set[int] = set()
        self.probes: list[list[int]] = []

    def _put(self, x: int, y: int) -> bool:
        key = x * (SIDE + 1) + y
        if key in self.seen:
            return False
        self.seen.add(key)
        self.probes.append([x, y])
        return True

    def v_only(self, count: int, xs: "list[int] | None" = None, ylo: int = 0, yhi: int = SIDE) -> None:
        """`count` probes on a vertical trace (from `xs`, default all) with y in [ylo, yhi] not on a horizontal trace."""
        xs = xs or self.v
        rng, hset, tries, cap = self.rng, self.hset, 0, 60 * count + 10_000
        while count:
            tries += 1
            if tries > cap:
                raise RuntimeError("v_only: no room left")
            y = rng.randint(ylo, yhi)
            if y in hset:
                continue
            if self._put(rng.choice(xs), y):
                count -= 1

    def h_only(self, count: int, ys: "list[int] | None" = None, xlo: int = 0, xhi: int = SIDE) -> None:
        ys = ys or self.h
        rng, vset, tries, cap = self.rng, self.vset, 0, 60 * count + 10_000
        while count:
            tries += 1
            if tries > cap:
                raise RuntimeError("h_only: no room left")
            x = rng.randint(xlo, xhi)
            if x in vset:
                continue
            if self._put(x, rng.choice(ys)):
                count -= 1

    def cross(self, count: int) -> None:
        rng, tries, cap = self.rng, 0, 60 * count + 10_000
        while count:
            tries += 1
            if tries > cap:
                raise RuntimeError("cross: no room left")
            if self._put(rng.choice(self.v), rng.choice(self.h)):
                count -= 1

    def case(self, shuffle: bool = True) -> list:
        if shuffle:
            self.rng.shuffle(self.probes)
        return [self.v, self.h, self.probes]


def _mix(b: _Board, k: int, wv: int, wh: int, wc: int, span: int = SIDE, wide: float = 0.0) -> None:
    """k probes: kinds in proportion wv : wh : wc (vertical only / horizontal only / crossing); the free coordinate is drawn from
    [0, span], or from [0, SIDE] with probability `wide`."""
    rng = b.rng
    counts = [0, 0, 0]
    for _ in range(k):
        counts[rng.choices((0, 1, 2), weights=(wv, wh, wc))[0]] += 1
    nv, nh, nc = counts
    nc = min(nc, len(b.v) * len(b.h))
    nfar_v = sum(1 for _ in range(nv) if rng.random() < wide)
    nfar_h = sum(1 for _ in range(nh) if rng.random() < wide)
    b.v_only(nv - nfar_v, yhi=span)
    b.v_only(nfar_v)
    b.h_only(nh - nfar_h, xhi=span)
    b.h_only(nfar_h)
    b.cross(nc)


def _random_case(rng: random.Random, n: int, m: int, k: int, span: int, mix=(4, 4, 2), wide: float = 0.15) -> list:
    """Inner traces in [1, span - 1] (span = SIDE: anywhere), probes mostly inside [0, span]."""
    hi = min(span, SIDE) - 1
    b = _Board(rng, _traces(rng, n, [(1, hi)]), _traces(rng, m, [(1, hi)]))
    _mix(b, k, *mix, span=span, wide=wide)
    return b.case()


# ---------------------------------------------------------------- groups

def _basic(rng: random.Random) -> list[dict]:
    return [
        {"inputs": _random_case(rng, 3, 3, 6, 10), "covers": "random tiny board, traces in [0, 10]"},
        {"inputs": _random_case(rng, 4, 2, 8, 12), "covers": "random tiny board, a single horizontal strip"},
        {"inputs": _random_case(rng, 2, 4, 8, 12), "covers": "random tiny board, a single vertical strip"},
        {"inputs": _random_case(rng, 5, 5, 12, 30), "covers": "random small board, traces in [0, 30]"},
        {"inputs": _random_case(rng, 6, 4, 15, SIDE, wide=0.0), "covers": "random small board, coordinates anywhere in [0, 10^6]"},
        {"inputs": _random_case(rng, 10, 10, 40, 100), "covers": "random board 10 x 10 traces, 40 probes"},
        {"inputs": _random_case(rng, 30, 30, 200, SIDE, wide=0.0), "covers": "random board 30 x 30 traces, 200 probes anywhere"},
        {"inputs": _random_case(rng, 50, 50, 500, 1000, mix=(5, 5, 1)), "covers": "dense probes: 50 x 50 traces in [0, 1000], 500 probes"},
        {"inputs": _random_case(rng, 300, 200, 2000, SIDE, wide=0.0), "covers": "medium random board: 300 x 200 traces, 2000 probes"},
        {"inputs": _wide_strips(rng, 1000, 1000, 3000), "covers": "medium board with two wide strips each way: 1000 x 1000 traces, 3000 probes"},
    ]


def _wide_strips(rng: random.Random, n: int, m: int, k: int) -> list:
    v = _traces(rng, n, _gaps((200_000, 260_000), (800_000, 801_000)))
    h = _traces(rng, m, _gaps((420_000, 500_000), (50_000, 50_500)))
    b = _Board(rng, v, h)
    q = k // 10
    b.v_only(2 * q, ylo=420_001, yhi=499_999)
    b.h_only(2 * q, xlo=200_001, xhi=259_999)
    b.v_only(2 * q)
    b.h_only(2 * q)
    b.cross(k - 8 * q)
    return b.case()


def _edge(rng: random.Random) -> list[dict]:
    S = SIDE
    out = []
    y1, y2 = rng.sample(range(1, S), 2)
    out.append({"inputs": [[0, S], [0, S], [[0, y1], [S, y2]]],
                "covers": "minimum sizes (only the board edges, n = m = 2, k = 2): probes on opposite edges -> 1"})
    out.append({"inputs": [[0, S], [0, S], [[0, y1], [0, y2]]],
                "covers": "minimum sizes: both probes on the same edge trace -> 0"})
    out.append({"inputs": [[0, S], [0, S], [[0, 0], [S, S]]],
                "covers": "k = 2, both probes on crossings (opposite corners) -> 0"})
    out.append({"inputs": [[0, 437, S], [0, 12, S], [[437, 5], [999_999, 12]]],
                "covers": "k = 2: one vertical-only and one horizontal-only probe (different kinds) -> 0"})

    v, h = [0, 3, 8, 20, S], [0, 4, 9, S]
    out.append({"inputs": [v, h, [[x, y] for x in v for y in h]],
                "covers": "every probe on a crossing (all 20 crossings of a 5 x 4 board) -> 0"})

    b = _Board(rng, _traces(rng, 6, [(1, S - 1)]), _traces(rng, 9, [(1, S - 1)]))
    b.v_only(40, xs=[b.v[2]])
    out.append({"inputs": b.case(), "covers": "every probe on the same vertical trace (spread over many strips) -> 0"})

    v, h = [0, 10, 20, 30, S], [0, 50, 100, S]
    probes = [[x, y] for x in (10, 20, 30) for y in (49, 50, 51, 99, 100, 101)]
    probes += [[x, y] for y in (50, 100) for x in (9, 11, 19, 21)]
    rng.shuffle(probes)
    out.append({"inputs": [v, h, probes],
                "covers": "strip boundaries: probes one unit below / above a trace (adjacent strips) and on the trace itself (crossings)"})

    v = list(range(0, 41)) + [S]
    h = list(range(0, 41)) + [S]
    b = _Board(rng, v, h)
    b.cross(60)
    b.v_only(25, ylo=41, yhi=S - 1)
    b.h_only(25, xlo=41, xhi=S - 1)
    out.append({"inputs": b.case(),
                "covers": "unit-width strips (traces at consecutive integers 0..40): only crossings fit there; the rest in the one wide strip"})

    b = _Board(rng, _traces(rng, 7, [(1, S - 1)]), _traces(rng, 12, [(1, S - 1)]))
    b.h_only(120)
    out.append({"inputs": b.case(), "covers": "only horizontal-trace probes (mirror orientation)"})

    b = _Board(rng, _traces(rng, 5, [(1, S - 1)]), _traces(rng, 5, [(1, S - 1)]))
    b.v_only(12, xs=[0])
    b.v_only(12, xs=[S])
    b.h_only(12, ys=[0])
    b.h_only(12, ys=[S])
    b._put(0, 0), b._put(0, S), b._put(S, 0), b._put(S, S)
    out.append({"inputs": b.case(), "covers": "probes on the four board edges (coordinates 0 and 10^6), corners included"})

    probes = [[0, y] for y in rng.sample(range(1, S), 7)] + [[500_000, y] for y in rng.sample(range(1, S), 5)]
    rng.shuffle(probes)
    out.append({"inputs": [[0, 500_000, S], [0, S], probes],
                "covers": "many probes per trace in one strip: 7 on one trace, 5 on another -> 7 * 5 = 35 (same-trace pairs do not count)"})

    v, h = [0, 100, S], [0, 100, S]
    probes = [[0, 30], [0, 60], [100, 45], [100, 70], [40, 0], [75, 0], [55, 100], [100, 100], [0, 100]]
    out.append({"inputs": [v, h, probes],
                "covers": "vertical-only and horizontal-only probes in the same cell: only same-kind pairs count"})

    b = _Board(rng, _traces(rng, 40, [(1, S - 1)]), _traces(rng, 40, [(1, S - 1)]))
    _mix(b, 300, 4, 4, 2)
    b.probes.sort(reverse=True)
    out.append({"inputs": b.case(shuffle=False), "covers": "probes listed in decreasing coordinate order"})

    b = _Board(rng, _traces(rng, 200, [(1, S - 1)]), [0, S])
    weights = [rng.randint(1, 12) for _ in b.v]
    for x, w in zip(b.v, weights):
        b.v_only(w, xs=[x], ylo=1, yhi=S - 1)
    out.append({"inputs": b.case(), "covers": "a single horizontal strip (m = 2): 200 traces with 1..12 probes each"})

    b = _Board(rng, [0, S], _traces(rng, 2000, [(1, S - 1)]))
    b.v_only(1500)
    out.append({"inputs": b.case(), "covers": "only the two edge vertical traces (n = 2), 2000 horizontal traces, 1500 probes"})
    return out


def _large(rng: random.Random) -> list[dict]:
    S = SIDE
    out = []

    # full limits: n = m = 2*10^5, k = 3*10^5; one 60 000-wide strip each way collects many probes (answer > 2^31)
    v = _traces(rng, MAX_TRACES, _gaps((300_000, 360_000), (700_001, 702_000)))
    h = _traces(rng, MAX_TRACES, _gaps((550_000, 610_000), (100_000, 101_500)))
    b = _Board(rng, v, h)
    b.v_only(52_500, ylo=550_001, yhi=609_999)
    b.h_only(52_500, xlo=300_001, xhi=359_999)
    b.v_only(52_500)
    b.h_only(52_500)
    b.cross(MAX_PROBES - 4 * 52_500)
    out.append({"inputs": b.case(),
                "covers": "full limits n = m = 2*10^5, k = 3*10^5: mixed kinds, a wide strip each way (answer > 2^31 - 1)"})

    # export-size tests: team stdin <= 1 MiB, stdout one integer
    b = _Board(rng, list(range(100)) + [S], [0, 999_000, S])
    b.v_only(69_000, ylo=1, yhi=998_999)
    b.v_only(1_000, ylo=999_001, yhi=S)
    out.append({"inputs": b.case(),
                "covers": "export-size: 70 000 probes on 101 vertical traces, almost all in one strip (answer > 2^31 - 1)"})

    v = _traces(rng, 3000, _gaps((610_000, 650_000)))
    h = _traces(rng, 3000, _gaps((90_000, 140_000)))
    b = _Board(rng, v, h)
    b.v_only(6_000, ylo=90_001, yhi=139_999)
    b.h_only(6_000, xlo=610_001, xhi=649_999)
    _mix(b, 28_000, 4, 4, 2)
    out.append({"inputs": b.case(), "covers": "export-size: 3000 x 3000 traces, 40 000 probes of all kinds, a wide strip each way"})

    v = _traces(rng, 22, [(1, S - 1)])
    h = _traces(rng, 20_000, [(1, S - 1)])
    b = _Board(rng, v, h)
    b.h_only(36_000)
    b.cross(4_000)
    out.append({"inputs": b.case(), "covers": "export-size: 22 vertical x 20 000 horizontal traces, 40 000 probes mostly on horizontal traces"})
    return out


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    n, m = rng.randint(2, 4), rng.randint(2, 4)
    span = 10 if rng.random() < 0.75 else SIDE
    k = rng.randint(2, 7)
    hi = min(span, SIDE) - 1
    b = _Board(rng, _traces(rng, n, [(1, hi)]), _traces(rng, m, [(1, hi)]))
    crossings = 0
    while len(b.probes) < k:
        kind = rng.random()
        if kind < 0.4:
            b.v_only(1, yhi=span if rng.random() < 0.85 else SIDE)
        elif kind < 0.8:
            b.h_only(1, xhi=span if rng.random() < 0.85 else SIDE)
        elif crossings < n * m:
            b.cross(1)
            crossings += 1
    return b.case()


def stress_large(rng: random.Random) -> list:
    S = SIDE
    mode = rng.random()
    if mode < 0.4:  # many probes, few traces with wide windows: big answers
        n, m = rng.randint(2, 3000), rng.randint(2, 3000)
        k = rng.randint(240_000, MAX_PROBES)
        wa, wb = rng.randint(1, S // 2), rng.randint(1, S // 2)
        v = _traces(rng, n, _gaps((wa, wa + 50_000)))
        h = _traces(rng, m, _gaps((wb, wb + 50_000)))
        b = _Board(rng, v, h)
        _mix(b, k, rng.randint(1, 5), rng.randint(1, 5), rng.randint(0, 2))
        return b.case()
    if mode < 0.7:  # traces at (almost) the limit
        n, m = rng.randint(150_000, MAX_TRACES), rng.randint(150_000, MAX_TRACES)
        k = rng.randint(50_000, 100_000)
        b = _Board(rng, _traces(rng, n, [(1, S - 1)]), _traces(rng, m, [(1, S - 1)]))
        _mix(b, k, 4, 4, 2)
        return b.case()
    # extreme answer: one strip, up to 2*10^5 traces at small x, probes spread over them (answer up to ~3*10^10)
    n = rng.randint(100_000, MAX_TRACES)
    k = rng.randint(200_000, 250_000)
    b = _Board(rng, list(range(n - 1)) + [S], [0, S])
    b.v_only(k, ylo=1, yhi=S - 1)
    return b.case()
