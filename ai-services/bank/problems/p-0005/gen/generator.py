"""Generator of p-0005: inputs = [shelves, scans], 1 <= n = len(shelves) <= 500, 1 <= len(scans) <= 2n - 1, letters a-z.

A flight is (start, turn, end) with end <= turn >= start; its log is shelves[start..turn] + shelves[turn-1], ..., shelves[end]
(length (turn - start + 1) + (turn - end) <= 2n - 1). `_flight` builds a real log (answer YES); `_mutate` changes one letter of a
log (answer usually NO); random logs are almost always NO. The answers are computed by ref_a, never assumed here.

Distributions are left natural. Edge tests add, on purpose, the inputs where accepted-looking solutions slip: no move to the
right / no move to the left, a log of the maximum length 2n - 1, the turning shelf written twice, a flight that would need to go
below shelf 0 (Python's negative index wraps to the last shelf), greedy choices (keep going right while the letter matches /
turn as soon as possible / only try the first shelf whose letter is scans[0]), and runs of equal letters.
"""
import random
import string

MAX_N = 500
LETTERS = string.ascii_lowercase


def _word(rng: random.Random, n: int, alphabet: int) -> str:
    return "".join(rng.choice(LETTERS[:alphabet]) for _ in range(n))


def _log(shelves: str, start: int, turn: int, end: int) -> str:
    return shelves[start : turn + 1] + shelves[end:turn][::-1]


def _flight(rng: random.Random, shelves: str, min_len: int = 1) -> str:
    """Log of a random flight with at least `min_len` scans (min_len <= 2n - 1)."""
    n = len(shelves)
    while True:
        start = rng.randrange(n)
        turn = rng.randint(start, n - 1)
        end = rng.randint(0, turn)
        log = _log(shelves, start, turn, end)
        if len(log) >= min_len:
            return log


def _mutate(rng: random.Random, log: str, alphabet: int) -> str:
    i = rng.randrange(len(log))
    other = rng.choice([c for c in LETTERS[:alphabet] if c != log[i]] or [LETTERS[(LETTERS.index(log[i]) + 1) % 26]])
    return log[:i] + other + log[i + 1 :]


def _random_case(rng: random.Random, n: int, alphabet: int) -> list:
    shelves = _word(rng, n, alphabet)
    kind = rng.randrange(3)
    if kind == 0:
        scans = _flight(rng, shelves)
    elif kind == 1:
        scans = _mutate(rng, _flight(rng, shelves), alphabet)
    else:
        scans = _word(rng, rng.randint(1, 2 * n - 1), alphabet)
    return [shelves, scans]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(3):
        n = rng.randint(2, 6)
        shelves = _word(rng, n, 3)
        tests.append({"inputs": [shelves, _flight(rng, shelves)], "covers": "random small, a real flight log (3 letters)"})
    for _ in range(2):
        n = rng.randint(3, 8)
        shelves = _word(rng, n, 3)
        tests.append({"inputs": [shelves, _mutate(rng, _flight(rng, shelves, 2), 3)], "covers": "random small, a flight log with one letter changed"})
    n = rng.randint(5, 10)
    tests.append({"inputs": [_word(rng, n, 2), _word(rng, rng.randint(1, 2 * n - 1), 2)], "covers": "random small, random log (2 letters)"})
    shelves = _word(rng, 30, 26)
    tests.append({"inputs": [shelves, _flight(rng, shelves, 10)], "covers": "n=30, 26 letters, a real flight log"})
    shelves = _word(rng, 60, 2)
    tests.append({"inputs": [shelves, _flight(rng, shelves, 40)], "covers": "n=60, 2 letters, a real flight log of length >= 40"})
    shelves = _word(rng, 100, 3)
    tests.append({"inputs": [shelves, _mutate(rng, _flight(rng, shelves, 60), 3)], "covers": "n=100, 3 letters, a long log with one letter changed"})
    tests.append({"inputs": _random_case(rng, 200, 2), "covers": "n=200, 2 letters, random kind of log"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    alphabet = LETTERS
    return [
        {"inputs": ["q", "q"], "covers": "n=1 (minimum), log = the only shelf: YES"},
        {"inputs": ["q", "z"], "covers": "n=1, letter not on the shelf: NO"},
        {"inputs": [alphabet, alphabet], "covers": "right moves only over the whole aisle (no left move), 26 distinct letters"},
        {"inputs": [alphabet, alphabet[::-1]], "covers": "left moves only from the last shelf to shelf 0 (no right move)"},
        {"inputs": ["pqrst", "tsr"], "covers": "launched at the last shelf n-1, left moves only, stops in the middle"},
        {"inputs": ["xyz", "yzy"], "covers": "turns exactly at the last shelf n-1"},
        {"inputs": ["planet", "planetenalp"], "covers": "log of maximum length 2n-1 (whole aisle there and back): YES"},
        {"inputs": ["planet", "planetanalp"], "covers": "log of maximum length 2n-1 with one letter wrong: NO"},
        {"inputs": ["abcd", "abccba"], "covers": "turning shelf written twice (a move always changes the shelf): NO"},
        {"inputs": ["abbc", "bbcb"], "covers": "equal neighbouring letters allow a doubled letter in the log: YES"},
        {"inputs": ["bac", "acabc"], "covers": "would need a move left of shelf 0 (index -1 wraps to the last shelf in Python): NO"},
        {"inputs": ["kiwi", "wik"], "covers": "greedy 'keep going right while the letter matches' fails, left moves only work: YES"},
        {"inputs": ["radar", "adad"], "covers": "greedy 'turn as soon as the left letter matches' fails from every launch shelf: YES"},
        {"inputs": ["abcabd", "abdba"], "covers": "the first shelf with letter scans[0] is not the launch shelf: YES"},
        {"inputs": ["a" * 10, "a" * 19], "covers": "all shelves equal, log of maximum length 2n-1: YES"},
        {"inputs": ["a" * 9 + "b", "a" * 19], "covers": "maximum length 2n-1 forces the full flight through the 'b' shelf: NO"},
        {"inputs": ["ab", "bab"], "covers": "n=2, maximum length 3, needs a move left of shelf 0 (wraps with index -1): NO"},
        {"inputs": ["abcba", "bcbabc"], "covers": "palindromic aisle, the right part runs past the middle before turning: YES"},
    ]


def _large(rng: random.Random) -> list[dict]:
    n = MAX_N
    ab = "ab" * (n // 2)
    full_ab = _log(ab, 0, n - 1, 0)
    rnd2 = _word(rng, n, 2)
    rnd26 = _word(rng, n, 26)
    return [
        {"inputs": ["a" * n, "a" * (2 * n - 2) + "b"], "covers": "n=500, all 'a', log of length 2n-1 ending with 'b': NO (every flight matches a long prefix; a search that recurses once per scan goes ~2n deep)"},
        {"inputs": ["a" * n, "a" * (2 * n - 1)], "covers": "n=500, all 'a', log of maximum length 2n-1: YES (only the full flight)"},
        {"inputs": [ab, full_ab[:-1] + ("a" if full_ab[-1] == "b" else "b")], "covers": "n=500, 'abab...', full-length log with the last letter wrong: NO"},
        {"inputs": [rnd2, _flight(rng, rnd2, 700)], "covers": "n=500, random 2 letters, a real flight log of length >= 700"},
        {"inputs": [rnd26, _mutate(rng, _flight(rng, rnd26, 600), 26)], "covers": "n=500, random 26 letters, a long log with one letter changed"},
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
    return _random_case(rng, rng.randint(1, 6), rng.randint(1, 3))


def stress_large(rng: random.Random) -> list:
    n = rng.randint(400, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:  # one letter only, a long log that is usually impossible at its very end
        return ["a" * n, "a" * rng.randint(n, 2 * n - 2) + rng.choice("ab")]
    alphabet = rng.choice((2, 3, 26))
    shelves = _word(rng, n, alphabet)
    if kind == 1:
        return [shelves, _flight(rng, shelves, n)]
    if kind == 2:
        return [shelves, _mutate(rng, _flight(rng, shelves, n), alphabet)]
    return [shelves, _word(rng, rng.randint(1, 2 * n - 1), alphabet)]
