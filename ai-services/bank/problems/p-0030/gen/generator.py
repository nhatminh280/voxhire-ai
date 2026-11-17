"""Generator of p-0030: inputs = [log].

1 <= q = len(log) <= 5*10^5; every entry is [1, x] (a parcel with code x arrives) or [2, x, y] (every parcel holding
code x now holds y), 1 <= x, y <= 5*10^5; at least one entry of type 1.

Capacity: every entry costs ~4 JSON values in the exam request (its list, its commas and, for an arrival, one output
value), and the whole test set must stay <= 3*10^6 values and <= 12 MiB, so only large/001 has q at the limit
(5*10^5, codes kept short to save bytes); the other large tests are smaller but still far too big for an O(q * k)
simulation. large/003 and large/004 are the "export-size" tests (team stdin <= 1 MiB and stdout <= 60 000 bytes).
"""
import random

MAX_Q = 500_000
MAX_V = 500_000


def _palette(rng: random.Random, k: int, lo: int = 1, hi: int = MAX_V, extremes: bool = True) -> list[int]:
    """k distinct codes from [lo, hi]; with `extremes` (k >= 2, lo = 1, hi = 5*10^5) two of them are 1 and 5*10^5."""
    if extremes:
        return [1] + rng.sample(range(2, MAX_V), k - 2) + [MAX_V]
    return rng.sample(range(lo, hi + 1), k)


def _mixed(rng: random.Random, q: int, p_add: float, code, p_hit: float = 0.7, p_old_target: float = 0.2) -> list[list[int]]:
    """q random entries. An arrival takes code(); a re-route moves a code that is probably on the belt (with
    probability p_hit: a code seen earlier) to a fresh code() or to another code seen earlier."""
    log: list[list[int]] = []
    seen: list[int] = []
    for _ in range(q):
        if rng.random() < p_add:
            x = code()
            log.append([1, x])
            seen.append(x)
        else:
            x = rng.choice(seen) if seen and rng.random() < p_hit else code()
            y = rng.choice(seen) if seen and rng.random() < p_old_target else code()
            log.append([2, x, y])
            seen.append(y)
    if not any(e[0] == 1 for e in log):
        log[rng.randrange(q)] = [1, code()]
    return log


def _bounce(rng: random.Random, arrivals: int, reroutes: int, codes: list[int], p_arrive: float = 0.01) -> list[list[int]]:
    """`arrivals` parcels with codes from `codes`, then `reroutes` entries that keep moving codes between members of
    `codes` (a large group bounces back and forth), with a few late arrivals mixed in."""
    log = [[1, rng.choice(codes)] for _ in range(arrivals)]
    for _ in range(reroutes):
        if rng.random() < p_arrive:
            log.append([1, rng.choice(codes)])
        else:
            x, y = rng.sample(codes, 2)
            log.append([2, x, y])
    return log


def _staircase(m: int) -> list[list[int]]:
    """[1, i], [2, i, i+1] for i = 1..m: every re-route catches every earlier parcel, so all end with code m+1."""
    log = []
    for i in range(1, m + 1):
        log.append([1, i])
        log.append([2, i, i + 1])
    return log


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        q = rng.randint(5, 12)
        tests.append({"inputs": [_mixed(rng, q, 0.55, lambda: rng.randint(1, 6))], "covers": "random small log, codes 1..6"})
    tests.append({"inputs": [_mixed(rng, 30, 0.35, lambda: rng.randint(1, 9))], "covers": "q=30, mostly re-routes, codes 1..9"})
    tests.append({"inputs": [_mixed(rng, 60, 0.5, lambda: rng.randint(1, 3), p_hit=0.5)], "covers": "q=60, only codes 1..3 (many collisions)"})
    tests.append({"inputs": [_mixed(rng, 300, 0.5, lambda: rng.randint(1, 30))], "covers": "q=300, codes 1..30"})
    tests.append({"inputs": [_mixed(rng, 2000, 0.5, lambda: rng.randint(1, 200))], "covers": "q=2000, codes 1..200"})
    pal = _palette(rng, 40)
    tests.append({"inputs": [_mixed(rng, 2000, 0.5, lambda: rng.choice(pal))], "covers": "q=2000, 40 codes spread over [1, 5*10^5] incl. 1 and 5*10^5"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [[[1, 1]]], "covers": "q=1 (minimum): one arrival, minimum code"})
    tests.append({"inputs": [[[1, MAX_V]]], "covers": "q=1: one arrival, maximum code 5*10^5"})
    tests.append({"inputs": [[[1, rng.randint(1, MAX_V)] for _ in range(12)]], "covers": "arrivals only, no re-route: output = codes as they arrived"})
    tests.append({"inputs": [[[1, 4], [2, 4, 9], [2, 9, 1], [2, 2, 3], [2, 1, MAX_V], [2, MAX_V, 6]]],
                  "covers": "single parcel followed by a chain of re-routes (incl. a re-route of a code not on the belt)"})
    tests.append({"inputs": [[[2, 1, 2], [2, 2, 3], [2, 3, 1], [1, 1], [1, 2], [1, 3]]],
                  "covers": "re-routes on an empty belt, arrivals only at the end: nothing changes"})
    tests.append({"inputs": [[[1, 5], [2, 5, 6], [1, 5], [2, 6, 7], [1, 6], [2, 5, 8]]],
                  "covers": "a parcel arriving after its code was re-routed keeps the old code (forward union-find trap)"})
    tests.append({"inputs": [[[1, 3], [2, 3, 3], [1, 3], [2, 3, 4], [2, 4, 4], [1, 4], [2, 4, 4]]],
                  "covers": "re-route of a code to itself (x = y) is a no-op"})
    tests.append({"inputs": [[[1, 1], [1, 2], [1, 1], [2, 1, 2], [2, 2, 1], [1, 2]]],
                  "covers": "two merged codes cannot be split again (an attempted swap)"})
    bounce = [[1, 1], [1, 2]]
    for k in range(60):
        bounce += [[2, 1, 2], [2, 2, 1]]
        if k % 7 == 3:
            bounce.append([1, 2])
        if k % 11 == 5:
            bounce.append([1, 1])
    tests.append({"inputs": [bounce], "covers": "codes bounced 1 -> 2 -> 1 many times (cycle in a forward pointer map), late arrivals"})
    tests.append({"inputs": [_staircase(1000)],
                  "covers": "staircase [1, i], [2, i, i+1]: each re-route catches every earlier parcel (long chain, needs composition)"})
    m = 300
    desc = [[1, i] for i in range(1, m + 1)] + [[2, i, i + 1] for i in range(m - 1, 0, -1)]
    tests.append({"inputs": [desc], "covers": "chain re-routed in descending order: every parcel moves exactly one step"})
    tests.append({"inputs": [[[1, MAX_V], [1, 1], [2, MAX_V, 1], [1, MAX_V], [2, 1, MAX_V], [1, 1]]],
                  "covers": "codes at both extremes 1 and 5*10^5 re-routed into each other"})
    dup = [[1, 42]] * 600 + [[2, 42, 7]] + [[1, 42]] * 399
    tests.append({"inputs": [[list(e) for e in dup]], "covers": "duplicates: 1000 parcels share one code, one re-route moves 600 of them"})
    tests.append({"inputs": [[[1, 2], [1, 3], [1, 2], [2, 3, 2], [2, 2, 9]]],
                  "covers": "the first entry's parcel is changed by the last entry (first and last entries both matter)"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    short = _palette(rng, 600, 1, 999, extremes=False) + [1, 999]
    high = list(range(MAX_V - 999, MAX_V + 1))

    def l1_code() -> int:
        return rng.choice(high) if rng.random() < 0.05 else rng.choice(short)

    tests.append({"inputs": [_mixed(rng, MAX_Q, 0.5, l1_code)],
                  "covers": "q = 5*10^5 (maximum), half arrivals / half re-routes, ~600 short codes plus codes near 5*10^5"})
    tests.append({"inputs": [_bounce(rng, 40_000, 40_000, [1, 2, 3])],
                  "covers": "q = 8*10^4: 4*10^4 parcels, then 4*10^4 re-routes bouncing one big group between codes 1, 2, 3"})
    pal = _palette(rng, 1999, 100_000, MAX_V - 1, extremes=False) + [MAX_V]
    log = [[1, rng.choice(pal)] for _ in range(8000)]
    seen = sorted({e[1] for e in log})
    for _ in range(42_000):
        x = rng.choice(seen) if rng.random() < 0.8 else rng.choice(pal)
        y = rng.choice(pal)
        log.append([2, x, y])
    tests.append({"inputs": [log],
                  "covers": "export-size: 8000 parcels with 6-digit codes, then 42000 re-routes (team stdin < 1 MiB, stdout < 60 000 B)"})
    tests.append({"inputs": [_bounce(rng, 15_000, 45_000, list(range(1, 10)), p_arrive=0.02)],
                  "covers": "export-size: 15000 parcels with codes 1..9, then 45000 entries re-routing among 1..9 "
                            "(team stdin < 1 MiB, stdout < 60 000 B)"})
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
    q = rng.randint(1, 8)
    codes = rng.choice(([1, 2], [1, 2, 3], [1, 2, 3, 4], [1, 2, MAX_V]))
    return [_mixed(rng, q, rng.choice((0.3, 0.5, 0.7)), lambda: rng.choice(codes), p_hit=0.6)]


def stress_large(rng: random.Random) -> list:
    q = rng.randint(MAX_Q - 50_000, MAX_Q)
    kind = rng.randrange(4)
    if kind == 0:
        log = _mixed(rng, q, rng.uniform(0.5, 0.8), lambda: rng.randint(1, MAX_V))
    elif kind == 1:
        pal = _palette(rng, rng.randint(2, 50))
        log = _mixed(rng, q, rng.uniform(0.3, 0.7), lambda: rng.choice(pal))
    elif kind == 2:
        arrivals = rng.randint(q // 4, q // 2)
        log = _bounce(rng, arrivals, q - arrivals, _palette(rng, rng.randint(2, 6)))
    else:
        m = q // 2
        log = _staircase(m)
        log[-1] = [1, MAX_V]
    return [log]
