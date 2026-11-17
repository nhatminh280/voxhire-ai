"""Generator of p-0028: inputs = [crates], 1 <= n = len(crates) <= 40, every character a lowercase letter 'a'..'z'.

One call = one case of the original (n <= 40). Distributions are left natural (random letters, random swaps / rotations).
Edge tests target: n = 1 and n = 40, rows that are already tidy (answer 0, with and without duplicates), strictly
decreasing rows of even and odd length (the middle crate of an odd one already stands right), a tidy row rotated by one
(where "n - longest tidy subsequence" says 1), the largest code in front of a tidy row, a single far swap, duplicates that
leave some crates in place, and the maximum answer n = 40.
Large tests all use n = 40 (the maximum). Team stdin is 41 bytes (the string and a newline) and stdout at most 3 bytes,
far under the export caps (stdin <= 1 MiB, stdout <= 60 000 bytes); two of them are marked "export-size". Every large test
has an answer of at least 10, so trying every set of k slots for k = 0, 1, 2, ... has more than C(40, 9) > 2.7 * 10^8
candidates to go through.
"""
import random
import string

MAX_N = 40
LETTERS = string.ascii_lowercase


def _word(rng: random.Random, n: int, alphabet: str = LETTERS) -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def _alphabet(rng: random.Random, k: int) -> str:
    """k distinct random letters."""
    return "".join(rng.sample(LETTERS, k))


def _tidy(rng: random.Random, n: int, alphabet: str = LETTERS) -> str:
    return "".join(sorted(_word(rng, n, alphabet)))


def _swapped(rng: random.Random, s: str, swaps: int) -> str:
    row = list(s)
    for _ in range(swaps):
        i, j = rng.sample(range(len(row)), 2)
        row[i], row[j] = row[j], row[i]
    return "".join(row)


def _rotated(s: str, by: int) -> str:
    return s[by:] + s[:by]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        tests.append({"inputs": [_word(rng, rng.randint(1, 12))], "covers": "random small row, codes from all 26 letters"})
    for _ in range(2):
        tests.append({"inputs": [_word(rng, rng.randint(6, 12), _alphabet(rng, rng.randint(2, 3)))],
                      "covers": "random small row, 2-3 distinct codes (many duplicates)"})
    tests.append({"inputs": [_swapped(rng, _tidy(rng, 10), 1)], "covers": "tidy row of 10 with one random swap"})
    tests.append({"inputs": [_word(rng, rng.randint(20, 30))], "covers": "random medium row (n 20..30), all 26 letters"})
    tests.append({"inputs": [_swapped(rng, _tidy(rng, 30), 2)], "covers": "tidy row of 30 with two random swaps"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    eight = "".join(sorted(rng.sample(LETTERS, 8)))
    nine = "".join(sorted(rng.sample(LETTERS, 9)))
    pair = sorted(rng.sample(LETTERS, 2))
    lo, hi = pair[0], pair[1]
    return [
        {"inputs": [rng.choice(LETTERS)], "covers": "n=1 (minimum): a single crate is always tidy (0)"},
        {"inputs": [hi + lo], "covers": "n=2, the two codes in the wrong order: both crates must be picked (2, not 1)"},
        {"inputs": [rng.choice(LETTERS) * 7], "covers": "all codes equal: already tidy (0)"},
        {"inputs": [_tidy(rng, 12, _alphabet(rng, 4))], "covers": "already tidy with duplicates: answer 0 (picking no crate is allowed)"},
        {"inputs": [eight[::-1]], "covers": "strictly decreasing, even length 8: every crate moves (8)"},
        {"inputs": [nine[::-1]], "covers": "strictly decreasing, odd length 9: the middle crate already stands right (8, not 9)"},
        {"inputs": [_rotated(eight, 1)], "covers": "tidy row rotated by one (smallest code at the end): all 8 move, not n - longest tidy subsequence = 1"},
        {"inputs": [eight[-1] + eight[:-1]], "covers": "largest code in front of a tidy row: all 8 move (only one adjacent descent)"},
        {"inputs": [eight[-1] + eight[1:-1] + eight[0]], "covers": "tidy row with its first and last crates swapped: 2"},
        {"inputs": [hi * 4 + lo * 4], "covers": "duplicates: two blocks of equal codes in the wrong order: all 8 move"},
        {"inputs": [(lo + hi) * 4], "covers": "duplicates: alternating two codes, 4 of the 8 crates already stand right"},
        {"inputs": [hi * 2 + lo + hi * 2], "covers": "duplicates: one lower code among equal ones: only 2 crates move"},
        {"inputs": [rng.choice(LETTERS) * MAX_N], "covers": "n=40 (maximum), all codes equal: 0"},
        {"inputs": [_tidy(rng, MAX_N)], "covers": "n=40 (maximum), already tidy with duplicates: 0"},
        {"inputs": ["".join(sorted(_word(rng, MAX_N), reverse=True))], "covers": "n=40 (maximum), non-increasing with duplicates"},
        {"inputs": ["z" * 20 + "a" * 20], "covers": "n=40, twenty 'z' then twenty 'a': all 40 crates move (the largest possible answer)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    full = "".join(rng.sample(LETTERS, 26))
    return [
        {"inputs": [_word(rng, MAX_N)], "covers": "n=40 (maximum), random codes from all 26 letters"},
        {"inputs": [_word(rng, MAX_N, _alphabet(rng, 4))], "covers": "n=40, random codes from 4 letters (many duplicates)"},
        {"inputs": [_word(rng, MAX_N, _alphabet(rng, 2))], "covers": "n=40, random codes from 2 letters"},
        {"inputs": [_swapped(rng, _tidy(rng, MAX_N), 12)], "covers": "n=40, tidy row with 12 random swaps"},
        {"inputs": [_rotated(_tidy(rng, MAX_N), rng.randint(8, 32))],
         "covers": "export-size: n=40, tidy row rotated by 8..32 slots (41 bytes of team stdin, at most 3 bytes of stdout)"},
        {"inputs": [full + _word(rng, MAX_N - 26)],
         "covers": "export-size: n=40, the 26 letters in random order, then 14 random codes (41 bytes of team stdin, at most 3 bytes of stdout)"},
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
    n = rng.randint(1, 7)
    alphabet = _alphabet(rng, rng.randint(1, 4))
    if rng.random() < 0.25:
        return [_swapped(rng, _tidy(rng, n, alphabet), rng.randint(0, 2)) if n >= 2 else _word(rng, n, alphabet)]
    return [_word(rng, n, alphabet)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 4, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:
        return [_word(rng, n)]
    if kind == 1:
        return [_word(rng, n, _alphabet(rng, rng.randint(2, 5)))]
    if kind == 2:
        return [_swapped(rng, _tidy(rng, n), rng.randint(1, 15))]
    return ["".join(sorted(_word(rng, n), reverse=True))]
