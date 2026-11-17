"""Generator of p-0004: inputs = [flowers], 1 <= len(flowers) <= 50, lowercase letters 'a'..'z'.

Distributions are left natural. Edge tests target: the minimum length, a species with 3 or more flowers (only two of
them are usable; summing count // 2 or treating an odd count as a leftover single flower is wrong), an odd number of
usable flowers (the answer is rounded down), answers that are not min(n // 2, number of species), letters at both ends
of the alphabet, the maximum answer 25, and sorted / reverse-sorted / grouped orders (order-dependent greedy fills).
"""
import random
import string

MAX_LEN = 50
LETTERS = string.ascii_lowercase


def _shuffled(rng: random.Random, s: str) -> str:
    chars = list(s)
    rng.shuffle(chars)
    return "".join(chars)


def _word(rng: random.Random, length: int, letters: str = LETTERS) -> str:
    return "".join(rng.choice(letters) for _ in range(length))


def _alphabet(rng: random.Random, k: int) -> str:
    return "".join(rng.sample(LETTERS, k))


def _from_counts(rng: random.Random, counts: "dict[str, int]") -> str:
    return _shuffled(rng, "".join(ch * c for ch, c in counts.items()))


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        n = rng.randint(1, 12)
        tests.append({"inputs": [_word(rng, n, _alphabet(rng, rng.randint(2, 6)))], "covers": "random small, few species"})
    tests.append({"inputs": [_word(rng, rng.randint(20, 40))], "covers": "random medium length, all 26 species possible"})
    tests.append({"inputs": [_word(rng, MAX_LEN, _alphabet(rng, 5))], "covers": "random n=50 over 5 species (many repeats)"})
    weights = [rng.random() ** 3 for _ in LETTERS]
    tests.append({"inputs": ["".join(rng.choices(LETTERS, weights=weights, k=30))], "covers": "random n=30, skewed species frequencies"})
    tests.append({"inputs": [_word(rng, rng.randint(13, 18), _alphabet(rng, 12))], "covers": "random, mostly distinct species"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    alpha = LETTERS
    pairs25 = _from_counts(rng, {ch: 2 for ch in rng.sample(LETTERS, 25)})
    grouped = "".join(ch * c for ch, c in zip("bdfhjlnprtv", (1, 2, 3, 4, 5, 6, 7, 8, 9, 3, 2)))  # sorted, runs of mixed length
    every_plus_dups = _shuffled(rng, alpha + "m" * 24)
    return [
        {"inputs": ["a"], "covers": "n=1 (minimum length), letter 'a': answer 0"},
        {"inputs": ["zz"], "covers": "n=2, two flowers of the same species (letter 'z'): answer 1"},
        {"inputs": ["az"], "covers": "n=2, two different species at both ends of the alphabet: answer 1"},
        {"inputs": ["wxy"], "covers": "three distinct species: odd number of usable flowers, rounded down: answer 1"},
        {"inputs": ["q" * MAX_LEN], "covers": "n=50 (maximum length), all flowers of one species: answer 1"},
        {"inputs": ["qqqq"], "covers": "one species with 4 flowers: only 2 usable (sum of count//2 gives 2): answer 1"},
        {"inputs": ["kkkm"], "covers": "a species with 3 flowers is not a leftover single (count % 2 trap): answer 1"},
        {"inputs": ["ttttu"], "covers": "one species dominates: answer is not min(n//2, species): answer 1"},
        {"inputs": ["gggsssooo"], "covers": "three species with 3 flowers each (odd counts >= 3): answer 3"},
        {"inputs": [alpha], "covers": "26 distinct species, sorted ascending: answer 13"},
        {"inputs": [alpha[::-1][:25]], "covers": "25 distinct species, sorted descending (odd count of singles): answer 12"},
        {"inputs": [pairs25], "covers": "n=50, 25 species with exactly 2 flowers each: maximum answer 25"},
        {"inputs": [grouped], "covers": "grouped (sorted) runs of mixed lengths 1..9: answer 10"},
        {"inputs": [every_plus_dups], "covers": "n=50, every species once plus 24 duplicates of one species: answer 13"},
        {"inputs": ["a" * 25 + "z" * 25], "covers": "only the two alphabet-end species, 25 each, grouped: answer 2"},
        {"inputs": ["aabbccd"], "covers": "three pairs plus one single: answer 3"},
    ]


def _large(rng: random.Random) -> list[dict]:
    pairs_and_singles = _from_counts(rng, {ch: (2 if k < 24 else 1) for k, ch in enumerate(rng.sample(LETTERS, 26))})
    every_once = _shuffled(rng, LETTERS + _word(rng, MAX_LEN - 26))
    threes = _from_counts(rng, {ch: (3 if k < 16 else 2) for k, ch in enumerate(rng.sample(LETTERS, 17))})
    return [
        {"inputs": [_word(rng, MAX_LEN)], "covers": "n=50, uniform random over all 26 species"},
        {"inputs": [pairs_and_singles], "covers": "n=50, all 26 species: 24 with 2 flowers and 2 single flowers: answer 25"},
        {"inputs": [every_once], "covers": "n=50, every species at least once, 24 random extra flowers"},
        {"inputs": [threes], "covers": "n=50, 16 species with 3 flowers and one with 2: answer 17"},
        {"inputs": [_shuffled(rng, _word(rng, MAX_LEN, _alphabet(rng, 13)))], "covers": "n=50 over 13 random species"},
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
    n = rng.randint(1, 8)
    k = rng.choice((1, 2, 2, 3, 3, 4, 5, 8))
    return [_word(rng, n, _alphabet(rng, k))]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_LEN - 5, MAX_LEN)
    kind = rng.randrange(5)
    if kind == 0:  # uniform over the whole alphabet
        s = _word(rng, n)
    elif kind == 1:  # few species, many repeats
        s = _word(rng, n, _alphabet(rng, rng.randint(1, 4)))
    elif kind == 2:  # every species present (n >= 45 > 26) plus random extras
        s = _shuffled(rng, LETTERS + _word(rng, n - 26))
    elif kind == 3:  # species with exactly 2 flowers plus singles
        m = rng.randint(n // 2 - 4, n // 2)
        m = min(m, 25)
        chosen = rng.sample(LETTERS, 26)
        s = "".join(ch * 2 for ch in chosen[:m])
        rest = chosen[m:]
        s += "".join(rng.choice(rest) for _ in range(n - 2 * m)) if rest else ""
        s = _shuffled(rng, s[:n])
    else:  # skewed frequencies, sorted (grouped) order
        weights = [rng.random() ** 4 for _ in LETTERS]
        s = "".join(sorted(rng.choices(LETTERS, weights=weights, k=n)))
    return [s]
