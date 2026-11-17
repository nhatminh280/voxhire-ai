"""Generator of p-0007: inputs = [aisle, picks]; aisle = a permutation of 'a'..'z', 1 <= len(picks) <= 50, picks over 'a'..'z'.

The constraints are tiny (26 bins, at most 50 stops), so "large" means len(picks) = 50 with long moves. Edge tests target
the free initial placement (a single stop far from the door), repeated stops, letters that are neighbours in the alphabet
but far apart in the aisle (alphabetical or circular distance instead of the position in `aisle`), the first / last move
being the only non-zero one (loop bounds), order of revisits, and the maximum answer 49 * 25 = 1225.
"""
import random

ALPHABET = "abcdefghijklmnopqrstuvwxyz"
MAX_LEN = 50
SHIFT1 = ALPHABET[1:] + ALPHABET[0]  # "bcd...za": 'a' and 'b' at the two ends of the aisle


def _layout(rng: random.Random) -> str:
    letters = list(ALPHABET)
    rng.shuffle(letters)
    return "".join(letters)


def _word(rng: random.Random, n: int, letters: str = ALPHABET) -> str:
    return "".join(rng.choice(letters) for _ in range(n))


def _alternate(a: str, b: str, n: int) -> str:
    return "".join(a if i % 2 == 0 else b for i in range(n))


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        aisle = _layout(rng)
        tests.append({"inputs": [aisle, _word(rng, rng.randint(1, 12))], "covers": "random aisle, random short order"})
    aisle = _layout(rng)
    tests.append({"inputs": [aisle, _word(rng, rng.randint(20, 40), "".join(rng.sample(ALPHABET, 4)))], "covers": "random aisle, order over 4 bins (many revisits)"})
    aisle = _layout(rng)
    tests.append({"inputs": [aisle, _word(rng, rng.randint(25, 35))], "covers": "random aisle, medium order over all bins"})
    tests.append({"inputs": [ALPHABET, _word(rng, rng.randint(8, 15))], "covers": "aisle in alphabetical order"})
    rev = ALPHABET[::-1]
    tests.append({"inputs": [rev, _word(rng, rng.randint(8, 15))], "covers": "aisle in reverse alphabetical order"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    a = _layout(rng)
    tests.append({"inputs": [a, a[0]], "covers": "len(picks)=1 (minimum), bin next to the door: answer 0"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[25]], "covers": "len(picks)=1, farthest bin: the initial placement is free (answer 0, not 25)"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[rng.randrange(26)] * MAX_LEN], "covers": "len(picks)=50 (maximum), one bin repeated: answer 0"})
    a = _layout(rng)
    tests.append({"inputs": [a, _alternate(a[0], a[25], MAX_LEN)], "covers": "both ends alternately, len 50: maximum answer 49*25 = 1225"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[25] + a[0]], "covers": "two stops at the two ends: answer 25"})
    a = _layout(rng)
    i = rng.randrange(25)
    tests.append({"inputs": [a, a[i] + a[i + 1]], "covers": "two neighbouring bins: answer 1"})
    a = _layout(rng)
    tests.append({"inputs": [a, a], "covers": "every bin once in aisle order (positions ascending): answer 25"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[::-1]], "covers": "every bin once in reverse aisle order (positions descending): answer 25"})
    tests.append({"inputs": [SHIFT1, _alternate("a", "b", MAX_LEN)], "covers": "'a' and 'b' (alphabet neighbours) at opposite ends, no wrap-around: answer 1225"})
    a = _layout(rng)
    tests.append({"inputs": [a, ALPHABET], "covers": "picks = the alphabet on a random aisle (alphabetical distance would give 25)"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[3] * 49 + a[22]], "covers": "only the last move is non-zero: answer 19 (loop that skips the last pair)"})
    a = _layout(rng)
    tests.append({"inputs": [a, a[24] + a[1] * 49], "covers": "only the first move is non-zero: answer 23 (loop that skips the first pair)"})
    a = _layout(rng)
    x, y, z = rng.sample(a, 3)
    tests.append({"inputs": [a, x * 3 + y * 4 + x * 2 + z * 5 + y], "covers": "runs of consecutive duplicate stops"})
    a = _layout(rng)
    x, y, z = rng.sample(a, 3)
    tests.append({"inputs": [a, (x + y + z) * 16 + x + y], "covers": "non-consecutive revisits, len 50: order matters (not a set of bins)"})
    a = _layout(rng)
    tests.append({"inputs": [a, a + a[24:0:-1]], "covers": "sweep to the far end and back, len 50: answer 49"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    a = _layout(rng)
    tests.append({"inputs": [a, _word(rng, MAX_LEN)], "covers": "len 50, random aisle, uniform random stops"})
    a = _layout(rng)
    tests.append({"inputs": [a, _alternate(a[0], a[25], MAX_LEN)], "covers": "len 50, both ends alternately: answer 1225 (maximum)"})
    a = _layout(rng)
    near, far = a[:3], a[23:]
    tests.append({"inputs": [a, "".join(rng.choice(near) if i % 2 == 0 else rng.choice(far) for i in range(MAX_LEN))], "covers": "len 50, alternating between the 3 bins at each end (every move >= 20)"})
    a = _layout(rng)
    zig = "".join(a[i] + a[25 - i] for i in range(13)) + "".join(a[25 - i] + a[i] for i in range(12))
    tests.append({"inputs": [a, zig], "covers": "len 50, zigzag from both ends inward and back out (long moves of every length)"})
    a = _layout(rng)
    walk = [rng.randrange(26)]
    while len(walk) < MAX_LEN:
        nxt = rng.randrange(26)
        if abs(nxt - walk[-1]) >= 13:
            walk.append(nxt)
    tests.append({"inputs": [a, "".join(a[p] for p in walk)], "covers": "len 50, random stops with every move >= 13 bins"})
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
    kind = rng.randrange(4)
    if kind == 0:
        aisle = ALPHABET
    elif kind == 1:
        aisle = ALPHABET[::-1]
    else:
        aisle = _layout(rng)
    letters = "".join(rng.sample(ALPHABET, rng.randint(1, 6)))
    return [aisle, _word(rng, rng.randint(1, 8), letters)]


def stress_large(rng: random.Random) -> list:
    aisle = _layout(rng)
    n = rng.randint(MAX_LEN - 5, MAX_LEN)
    kind = rng.randrange(4)
    if kind == 0:
        picks = _word(rng, n)
    elif kind == 1:
        picks = _alternate(aisle[0], aisle[25], n)
    elif kind == 2:
        ends = aisle[:2] + aisle[24:]
        picks = _word(rng, n, ends)
    else:
        picks = "".join(rng.choice(aisle) * rng.randint(1, 5) for _ in range(n))[:n]
    return [aisle, picks]
