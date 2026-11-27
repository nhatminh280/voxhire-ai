"""Generator of p-0026: inputs = [ribbon, orders].

1 <= n = len(ribbon) <= 2*10^5, every character in 'a', 'b', 'c'; 1 <= m = len(orders) <= 2*10^5; every order is
[l, r] with 1 <= l <= r <= n (1-based, inclusive).

Capacity: the exam request is serialised with the default json.dumps, where one order "[l, r], " costs ~18 bytes and
its answer ~8 bytes, so a test with n = m = 2*10^5 is ~5.4 MB. Only large/001 has both n and m at the limit; the
other large tests keep n at the limit with fewer orders. large/004 and large/005 are the "export-size" tests (team
stdin <= 1 MiB and stdout <= 60 000 bytes) that are still far too big for an O(n * m) solution.
"""
import random

MAX_N = 200_000
MAX_M = 200_000
TYPES = ("abc", "acb", "bac", "bca", "cab", "cba")


def _rand_str(rng: random.Random, n: int, alphabet: str = "abc") -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def _periodic(ty: str, start: int, length: int) -> str:
    """`length` stripes of the period-3 ordering `ty`, aligned so that absolute position i (0-based) gets ty[i % 3]."""
    return "".join(ty[i % 3] for i in range(start, start + length))


def _corrupt(rng: random.Random, s: str, k: int) -> str:
    """Re-dye k distinct random stripes to a different dye."""
    chars = list(s)
    for i in rng.sample(range(len(chars)), min(k, len(chars))):
        chars[i] = rng.choice([c for c in "abc" if c != chars[i]])
    return "".join(chars)


def _runs(rng: random.Random, n: int, lo: int, hi: int) -> str:
    """Runs of equal stripes with random lengths in [lo, hi], consecutive runs of different dyes."""
    parts = []
    total = 0
    prev = ""
    while total < n:
        c = rng.choice([x for x in "abc" if x != prev])
        k = min(rng.randint(lo, hi), n - total)
        parts.append(c * k)
        total += k
        prev = c
    return "".join(parts)


def _order(rng: random.Random, n: int) -> list[int]:
    a, b = rng.randint(1, n), rng.randint(1, n)
    return [a, b] if a <= b else [b, a]


def _short(rng: random.Random, n: int, max_len: int) -> list[int]:
    length = rng.randint(1, min(max_len, n))
    l = rng.randint(1, n - length + 1)
    return [l, l + length - 1]


def _long(rng: random.Random, n: int, margin: int) -> list[int]:
    """An order that starts within the first `margin` stripes and ends within the last `margin` stripes."""
    margin = max(1, min(margin, n))
    l = rng.randint(1, margin)
    r = rng.randint(max(l, n - margin + 1), n)
    return [l, r]


def _orders(rng: random.Random, n: int, m: int, short_max: int = 6) -> list[list[int]]:
    """A mix of uniform, short and long orders (plus the whole ribbon)."""
    out = []
    for _ in range(m):
        x = rng.random()
        if x < 0.45:
            out.append(_order(rng, n))
        elif x < 0.8:
            out.append(_short(rng, n, short_max))
        elif x < 0.95:
            out.append(_long(rng, n, max(1, n // 10)))
        else:
            out.append([1, n])
    return out


def _all_orders(n: int) -> list[list[int]]:
    return [[l, r] for l in range(1, n + 1) for r in range(l, n + 1)]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        n = rng.randint(3, 9)
        tests.append({"inputs": [_rand_str(rng, n), _orders(rng, n, rng.randint(1, 6))], "covers": "random small ribbon, random orders"})
    tests.append({"inputs": [_rand_str(rng, 8), _all_orders(8)], "covers": "n=8: every possible order [l, r]"})
    tests.append({"inputs": [_rand_str(rng, 9, "ab"), _orders(rng, 9, 8)], "covers": "only two dyes used ('a', 'b')"})
    tests.append({"inputs": [_rand_str(rng, 40), _orders(rng, 40, 40)], "covers": "random n=40, 40 orders"})
    ty = rng.choice(TYPES)
    tests.append({"inputs": [_corrupt(rng, _periodic(ty, 0, 300), 25), _orders(rng, 300, 200)],
                  "covers": "n=300, a mirror-free ribbon with 25 stripes re-dyed, 200 orders"})
    tests.append({"inputs": [_rand_str(rng, 2000), _orders(rng, 2000, 2000, 50)], "covers": "random n=2000, 2000 orders"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": ["c", [[1, 1]]], "covers": "n=1 (minimum), m=1: a single stripe costs 0"})
    tests.append({"inputs": ["bb", [[1, 2], [1, 1], [2, 2]]], "covers": "n=2, two equal stripes (cost 1) and both single-stripe orders"})
    tests.append({"inputs": ["ca", [[1, 2], [2, 2]]], "covers": "n=2, two different stripes: cost 0"})
    tests.append({"inputs": ["aba", [[1, 3], [1, 2], [2, 3]]],
                  "covers": "mirrored section of length 3 without two equal neighbours ('aba'): cost 1"})
    rev = _periodic("cba", 0, 21)
    tests.append({"inputs": [rev, [[l, min(21, l + k)] for l in range(1, 22, 2) for k in (1, 2, 5)] + [[1, 21]]],
                  "covers": "already mirror-free, ordering of the reversed family (cba/bac/acb) at every offset: all 0 "
                            "(rejects solutions that try only the rotations of 'abc')"})
    fwd = _periodic("bca", 0, 20)
    tests.append({"inputs": [fwd, [[l, min(20, l + 4)] for l in range(1, 21)] + [[1, 20]]],
                  "covers": "already mirror-free, ordering of the 'abc' rotation family at every offset: all 0"})
    tests.append({"inputs": ["a" * 12, [[1, k] for k in range(1, 13)]],
                  "covers": "all stripes equal: every prefix order (cost k - ceil(k/3))"})
    tests.append({"inputs": ["ab" * 7 + "a", [[1, 15], [2, 4], [3, 9], [1, 3], [6, 7], [14, 15], [10, 15]]],
                  "covers": "period-2 alternation 'abab...': every window of 3 is mirrored"})
    tests.append({"inputs": ["aabbccaabbccaa", [[1, 14], [1, 2], [2, 3], [3, 8], [5, 10], [9, 14]]],
                  "covers": "pairs of equal stripes 'aabbcc...'"})
    tests.append({"inputs": ["bcacbacb", [[2, 6] for _ in range(6)] + [[1, 8], [2, 6], [1, 8]]],
                  "covers": "duplicate orders (the same [l, r] many times)"})
    s = _rand_str(rng, 16)
    tests.append({"inputs": [s, [[i, 17 - i] for i in range(1, 9)]],
                  "covers": "nested orders shrinking from both ends, ending with a length-2 piece (descending r)"})
    tests.append({"inputs": [_rand_str(rng, 10), [[i, i] for i in range(10, 0, -1)]],
                  "covers": "every single-stripe order l = r, in descending order"})
    half = _periodic("abc", 0, 15) + _periodic("cba", 15, 15)
    tests.append({"inputs": [half, [[1, 15], [16, 30], [10, 20], [13, 18], [14, 16], [1, 30], [12, 17]]],
                  "covers": "two mirror-free halves with different orderings (abc then cba): orders across the seam"})
    six = []
    blocks = []
    pos = 0
    for k, ty in enumerate(rng.sample(TYPES, 6)):
        length = 7 + k % 3
        six.append(_periodic(ty, pos, length))
        blocks.append([pos + 1, pos + length])
        pos += length
    ribbon6 = "".join(six)
    tests.append({"inputs": [ribbon6, blocks + [[blocks[i][0] + 2, blocks[i + 1][0] + 2] for i in range(5)]],
                  "covers": "six blocks, one per ordering of 'abc': each ordering is the unique optimum (cost 0) for one order"})
    tests.append({"inputs": ["c" * MAX_N, [[1, MAX_N], [1, 1], [MAX_N, MAX_N], [2, MAX_N], [1, MAX_N - 1], [MAX_N - 1, MAX_N]]],
                  "covers": "n = 2*10^5 (maximum), all stripes equal: whole ribbon (cost 133333) and extreme endpoints"})
    mid = MAX_N // 2
    base = _periodic("acb", 0, MAX_N)
    one = base[: mid - 1] + ("a" if base[mid - 1] != "a" else "b") + base[mid:]
    tests.append({"inputs": [one, [[1, MAX_N], [1, mid - 1], [mid + 1, MAX_N], [mid - 2, mid + 2], [mid, mid]]],
                  "covers": "n = 2*10^5, a mirror-free ribbon with exactly one stripe re-dyed in the middle"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [_rand_str(rng, MAX_N), [_order(rng, MAX_N) for _ in range(MAX_M)]],
                  "covers": "n = m = 2*10^5 (maximum), random ribbon, uniformly random orders"})
    ty = rng.choice(TYPES)
    near = _corrupt(rng, _periodic(ty, 0, MAX_N), MAX_N // 100)
    tests.append({"inputs": [near, [_long(rng, MAX_N, 2000) for _ in range(50_000)]],
                  "covers": "n = 2*10^5, mirror-free ribbon with 1% stripes re-dyed, 5*10^4 long orders"})
    tests.append({"inputs": [_runs(rng, MAX_N, 1, 40), [[1, MAX_N] for _ in range(1000)] + [_long(rng, MAX_N, 50_000) for _ in range(49_000)]],
                  "covers": "n = 2*10^5, runs of equal stripes (length 1..40), 5*10^4 orders mostly near the whole ribbon"})
    tests.append({"inputs": [_rand_str(rng, MAX_N), [_long(rng, MAX_N, 60_000) for _ in range(7000)]],
                  "covers": "export-size: n = 2*10^5 random ribbon, 7000 long orders (team stdin < 1 MiB, stdout < 60 000 B)"})
    ty = rng.choice(TYPES)
    noisy = _corrupt(rng, _periodic(ty, 0, MAX_N), MAX_N // 10)
    tests.append({"inputs": [noisy, [_long(rng, MAX_N, 40_000) for _ in range(8000)]],
                  "covers": "export-size: n = 2*10^5, mirror-free ribbon with 10% stripes re-dyed, 8000 long orders "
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
    n = rng.randint(1, 7)
    alphabet = rng.choice(("abc", "abc", "ab", "a"))
    s = _rand_str(rng, n, alphabet)
    m = rng.randint(1, 4)
    return [s, [_order(rng, n) for _ in range(m)]]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 10_000, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:
        s = _rand_str(rng, n)
    elif kind == 1:
        s = _corrupt(rng, _periodic(rng.choice(TYPES), 0, n), rng.randint(1, n // 20))
    elif kind == 2:
        s = _runs(rng, n, 1, rng.randint(2, 60))
    else:
        s = rng.choice("abc") * n
    m = rng.randint(MAX_M // 2, MAX_M)
    if rng.random() < 0.5:
        orders = [_order(rng, n) for _ in range(m)]
    else:
        orders = [_long(rng, n, rng.randint(1, n // 4)) if rng.random() < 0.8 else _short(rng, n, 5) for _ in range(m)]
    return [s, orders]
