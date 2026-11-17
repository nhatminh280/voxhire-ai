"""Generator of p-0014: inputs = [days, kinds], 1 <= n = len(days) <= 2*10^5, -10^9 <= days[i] <= 10^9, kinds over {'E', 'L'}.

Episode i must get a day d in 1..n, all days distinct, with d <= days[i] when kinds[i] == 'L' and d >= days[i] when 'E'.
Random values almost always give NO, so most tests are built from a hidden schedule (a random permutation of 1..n):
an 'L' episode gets a reference day >= its hidden day, an 'E' one <= its hidden day (a YES instance), and a few of them
are then pushed past their hidden day ("broken", usually a NO). Edge tests add the classic slips on purpose: values just
outside 1..n (0 and n + 1), harmless values far outside 1..n (up to +-10^9, sums overflow 32-bit integers), ties between
an 'E' and an 'L' reference day, duplicates, a single kind only, and greedy choices that give an 'L' its latest day.
"""
import random

MAX_N = 200_000
BIG = 10**9


def _clamp(x: int) -> int:
    return max(-BIG, min(BIG, x))


def _offset(rng: random.Random, spread: int) -> int:
    """0 with probability 1/3 (or when spread <= 0), else uniform in 1..spread."""
    if spread <= 0 or rng.random() < 1 / 3:
        return 0
    return rng.randint(1, spread)


def _feasible(rng: random.Random, n: int, p_late: float, spread: int) -> "tuple[list[int], str]":
    """A YES instance: hidden schedule = random permutation of 1..n; 'L' (probability p_late) gets hidden day + offset,
    'E' gets hidden day - offset."""
    hidden = list(range(1, n + 1))
    rng.shuffle(hidden)
    days, kinds = [], []
    for d in hidden:
        if rng.random() < p_late:
            kinds.append("L")
            days.append(_clamp(d + _offset(rng, spread)))
        else:
            kinds.append("E")
            days.append(_clamp(d - _offset(rng, spread)))
    return days, "".join(kinds)


def _broken(rng: random.Random, days: list[int], kinds: str, k: int, step: int) -> list[int]:
    """Moves k random reference days the wrong way by 1..step ('L' earlier, 'E' later): usually a NO."""
    days = days[:]
    for _ in range(k):
        i = rng.randrange(len(days))
        delta = rng.randint(1, step)
        days[i] = _clamp(days[i] - delta if kinds[i] == "L" else days[i] + delta)
    return days


def _uniform(rng: random.Random, n: int, lo: int, hi: int, p_late: float = 0.5) -> "tuple[list[int], str]":
    days = [rng.randint(lo, hi) for _ in range(n)]
    kinds = "".join("L" if rng.random() < p_late else "E" for _ in range(n))
    return days, kinds


def _shuffled(rng: random.Random, pairs: "list[tuple[int, str]]") -> "tuple[list[int], str]":
    pairs = pairs[:]
    rng.shuffle(pairs)
    return [d for d, _ in pairs], "".join(k for _, k in pairs)


def _tight(n: int, m: int) -> "list[tuple[int, str]]":
    """m 'L' episodes with reference days exactly 1..m and n - m 'E' episodes with exactly m + 1..n (shuffled later)."""
    return [(d, "L") for d in range(1, m + 1)] + [(d, "E") for d in range(m + 1, n + 1)]


def _t(days: list[int], kinds: str, covers: str) -> dict:
    return {"inputs": [days, kinds], "covers": covers}


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(2):
        n = rng.randint(2, 8)
        days, kinds = _feasible(rng, n, 0.5, 2)
        tests.append(_t(days, kinds, "random small YES instance (hidden schedule, small slack)"))
    for _ in range(3):
        n = rng.randint(3, 8)
        days, kinds = _feasible(rng, n, 0.5, 0)
        tests.append(_t(_broken(rng, days, kinds, 1, 2), kinds, "random small tight instance with one reference day pushed the wrong way"))
    days, kinds = _uniform(rng, 10, -1, 12)
    tests.append(_t(days, kinds, "random n=10, reference days uniform in -1..12"))
    days, kinds = _uniform(rng, 40, -3, 45)
    tests.append(_t(days, kinds, "random n=40, reference days uniform in -3..45"))
    days, kinds = _feasible(rng, 60, 0.4, 6)
    tests.append(_t(days, kinds, "random YES instance n=60, slack up to 6"))
    days, kinds = _feasible(rng, 60, 0.6, 1)
    tests.append(_t(_broken(rng, days, kinds, 3, 3), kinds, "random n=60, slack up to 1, three reference days pushed the wrong way"))
    days, kinds = _feasible(rng, 300, 0.5, 300)
    tests.append(_t(days, kinds, "random YES instance n=300, large slack (many values outside 1..n)"))
    days, kinds = _shuffled(rng, _tight(1000, 400))
    tests.append(_t(_broken(rng, days, kinds, 1, 1), kinds, "tight n=1000 (reference days exactly 1..n) with one day moved by 1"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tight = _shuffled(rng, _tight(20, 9))
    top = list(tight[0])
    top[top.index(20)] = 21  # the 'E' episode whose reference day is n -> n + 1
    bottom = list(tight[0])
    bottom[bottom.index(1)] = 0  # the 'L' episode whose reference day is 1 -> 0
    far = _shuffled(rng, [(rng.randint(31, BIG), "L") for _ in range(15)] + [(rng.randint(-BIG, 0), "E") for _ in range(15)])
    extremes = _shuffled(rng, [(BIG, "L")] * 500 + [(-BIG, "E")] * 500)
    return [
        _t([1], "L", "n=1 (minimum), 'L' with reference day exactly 1: YES"),
        _t([1], "E", "n=1, 'E' with reference day exactly 1 = n: YES"),
        _t([0], "L", "n=1, 'L' with reference day 0 (no day <= 0 exists): NO"),
        _t([2], "E", "n=1, 'E' with reference day 2 = n + 1: NO"),
        _t([BIG, -BIG], "LE", "extreme values 10^9 / -10^9 on the harmless side: YES"),
        _t([-BIG, BIG], "LE", "extreme values 10^9 / -10^9 on the wrong side: NO"),
        _t(list(range(12, 0, -1)), "L" * 12, "only 'L' episodes (no 'E'), reference days sorted descending n..1: YES"),
        _t(list(range(1, 13)), "E" * 12, "only 'E' episodes (no 'L'), reference days sorted ascending 1..n: YES"),
        _t([9] * 9, "L" * 9, "duplicates: every episode 'L' with reference day n: YES"),
        _t([1] * 6, "L" * 6, "duplicates: every episode 'L' with reference day 1: NO"),
        _t([1] * 7, "E" * 7, "duplicates: every episode 'E' with reference day 1: YES"),
        _t([3, 3, 3, 4, 4, 4], "EEELLL", "ties between 'E' and 'L' days (3, 4): sorting all episodes together by day fails: YES"),
        _t([1, 3, 3], "LEL", "giving each 'L' its latest allowed day leaves no room for the 'E': YES"),
        _t(tight[0], tight[1], "tight n=20: 'L' days exactly 1..9, 'E' days exactly 10..20 (shuffled): YES"),
        _t(top, tight[1], "tight n=20 but the 'E' with reference day n moved to n + 1 (off by one at the top): NO"),
        _t(bottom, tight[1], "tight n=20 but the 'L' with reference day 1 moved to 0 (off by one at the bottom): NO"),
        _t(far[0], far[1], "every reference day outside 1..n on the harmless side ('L' > n, 'E' < 1): YES"),
        _t(extremes[0], extremes[1], "n=1000, all values +-10^9 (their sum overflows 32-bit integers): YES"),
    ]


def _large(rng: random.Random) -> list[dict]:
    n = MAX_N
    days1, kinds1 = _feasible(rng, n, 0.5, 40)
    m = 120_000  # 'L' days 1..m-1 plus a second m-1: day m has no 'L' left that may use it
    l_days = list(range(1, m)) + [m - 1]
    e_days = [_clamp(d - _offset(rng, 30)) for d in range(m + 1, n + 1)]
    days2, kinds2 = _shuffled(rng, [(d, "L") for d in l_days] + [(d, "E") for d in e_days])
    days3, kinds3 = _shuffled(rng, [(BIG, "L")] * (n // 2) + [(-BIG, "E")] * (n - n // 2))
    tests = [
        _t(days1, kinds1, "n=2*10^5, random YES instance (hidden schedule, slack up to 40, kinds mixed)"),
        _t(days2, kinds2, "n=2*10^5, NO: 'L' days 1..m-1 plus a duplicate m-1 (m = 120000), fails only at day m"),
        _t(days3, kinds3, "n=2*10^5, values +-10^9 on the harmless side, kinds mixed: YES"),
        _t(list(range(n, 0, -1)), "L" * n, "n=2*10^5, only 'L', reference days sorted descending n..1: YES"),
    ]
    # export-size (bản bổ sung mục 11): below the team format caps (stdin <= 1 MiB, stdout <= 60 000 bytes) but still far too big
    # for an O(n^2) solution at a 1000 ms limit. Generated after the tests above so that they stay unchanged.
    days5, kinds5 = _feasible(rng, 100_000, 0.5, 40)
    tests.append(_t(days5, kinds5, "export-size: n=10^5, random YES instance (hidden schedule, slack up to 40, kinds mixed)"))
    n6, m6 = 80_000, 60_000
    l6 = list(range(1, m6)) + [m6 - 1]
    e6 = [_clamp(d - _offset(rng, 30)) for d in range(m6 + 1, n6 + 1)]
    days6, kinds6 = _shuffled(rng, [(d, "L") for d in l6] + [(d, "E") for d in e6])
    tests.append(_t(days6, kinds6, "export-size: n=8*10^4, NO: 'L' days 1..m-1 plus a duplicate m-1 (m = 60000), fails only at day m"))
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
    n = rng.randint(1, 6)  # brute enumerates assignments: keep n tiny
    kind = rng.randrange(5)
    p_late = rng.choice((0.0, 0.3, 0.5, 0.7, 1.0))
    if kind == 0:
        days, kinds = _feasible(rng, n, p_late, rng.randint(0, 3))
    elif kind in (1, 2):
        days, kinds = _feasible(rng, n, p_late, rng.randint(0, 2))
        days = _broken(rng, days, kinds, rng.randint(1, 2), 2)
    elif kind == 3:
        days, kinds = _uniform(rng, n, -1, n + 2, p_late)
    else:  # small values mixed with +-10^9
        days, kinds = _uniform(rng, n, 0, n + 1, p_late)
        days = [rng.choice((x, x, BIG, -BIG)) for x in days]
    return [days, kinds]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(100_000, MAX_N)
    kind = rng.randrange(4)
    p_late = rng.uniform(0.1, 0.9)
    if kind == 0:
        days, kinds = _feasible(rng, n, p_late, rng.choice((0, 5, 1000, BIG)))
    elif kind == 1:
        days, kinds = _feasible(rng, n, p_late, rng.randint(0, 3))
        days = _broken(rng, days, kinds, rng.randint(1, 3), 2)
    elif kind == 2:
        days, kinds = _uniform(rng, n, -n, 2 * n, p_late)
    else:  # extremes with a few values near the borders 0, 1, n, n + 1
        days, kinds = _uniform(rng, n, -BIG, BIG, p_late)
        days = [BIG if k == "L" else -BIG for k in kinds]
        for _ in range(rng.randint(1, 5)):
            days[rng.randrange(n)] = rng.choice((0, 1, n, n + 1))
    return [days, kinds]
