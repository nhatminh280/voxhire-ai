"""Generator of p-0002: inputs = [bundles], 1 <= n <= 2*10^5, words over 'a'..'e', total length <= 4*10^5.

Distributions are left natural. Edge tests target the strict-majority boundary (a selection whose surplus is exactly 0
is not decisive), zero-surplus words, the best candidate not being the globally most frequent letter, ordering negative
words by ratio instead of by surplus, and a single word of maximum length 4*10^5.
"""
import random

MAX_N = 200_000
MAX_TOTAL = 400_000
LETTERS = "abcde"


def _word(rng: random.Random, length: int, letters: str = LETTERS, weights: "list[float] | None" = None) -> str:
    return "".join(rng.choices(letters, weights=weights, k=length))


def _shuffled(rng: random.Random, s: str) -> str:
    chars = list(s)
    rng.shuffle(chars)
    return "".join(chars)


def _lengths(rng: random.Random, n: int, total: int) -> list[int]:
    """n positive lengths summing to exactly `total` (n <= total)."""
    lens = [1] * n
    for _ in range(total - n):
        lens[rng.randrange(n)] += 1
    return lens


def _random_words(rng: random.Random, n: int, total: int, letters: str = LETTERS, weights: "list[float] | None" = None) -> list[str]:
    """n words of total length exactly `total`, letters drawn independently (optionally weighted)."""
    lens = _lengths(rng, n, total)
    chars = rng.choices(letters, weights=weights, k=total)
    out = []
    pos = 0
    for ln in lens:
        out.append("".join(chars[pos : pos + ln]))
        pos += ln
    return out


def _small(rng: random.Random, n: int, max_len: int, letters: str = LETTERS) -> list[str]:
    return [_word(rng, rng.randint(1, max_len), letters) for _ in range(n)]


def _surplus(w: str, ch: str) -> int:
    return 2 * w.count(ch) - len(w)


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        tests.append({"inputs": [_small(rng, rng.randint(1, 10), 4)], "covers": "random small, all five letters"})
    tests.append({"inputs": [_small(rng, rng.randint(8, 15), 5, "ab")], "covers": "random small, only letters a and b (many near-ties)"})
    tests.append({"inputs": [[_word(rng, rng.randint(1, 4), weights=[1, 1, 3, 1, 1]) for _ in range(12)]], "covers": "random small, letter c more frequent"})
    tests.append({"inputs": [_random_words(rng, 200, 600)], "covers": "random n=200, total length 600"})
    tests.append({"inputs": [_random_words(rng, 2000, 4000, weights=[2, 1, 1, 1, 1])], "covers": "random n=2000, total length 4000, letter a slightly favoured"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    long_tie = _shuffled(rng, "e" * 200_000 + _word(rng, 200_000, "abcd"))
    long_plus_one = _shuffled(rng, "a" * 200_000 + "b" * 199_999)
    not_global = _shuffled(rng, "b" * 20 + "c" * 20 + "d")
    worst_first = sorted([_word(rng, rng.randint(1, 4), weights=[4, 1, 1, 1, 1]) for _ in range(30)], key=lambda w: _surplus(w, "a"))
    best_first = sorted(_small(rng, 30, 5, "abc"), key=lambda w: _surplus(w, "b"), reverse=True)
    distinct = ["aab", "cde", "e"]
    dups = [rng.choice(distinct) for _ in range(60)]
    return [
        {"inputs": [["a"]], "covers": "n=1 (minimum), single one-letter word: answer 1"},
        {"inputs": [["ab"]], "covers": "n=1, word with a tie between two letters: answer 0"},
        {"inputs": [[long_tie]], "covers": "n=1, one word of maximum length 4*10^5 with exactly half the letters 'e' (tie): answer 0"},
        {"inputs": [[long_plus_one, "b"]], "covers": "total length 4*10^5 in a word of length 399999 with a one-ballot majority; adding the other word ties it"},
        {"inputs": [["c", "cd", "ec", "ca", "bc", "d"]], "covers": "zero-surplus words are taken freely; the next word would make the surplus exactly 0"},
        {"inputs": [["aaa", "bcd", "bcd"]], "covers": "adding a word makes the surplus exactly 0 (a tie is not a majority)"},
        {"inputs": [["aaaaaaaaaa", "b", "c", "d", "e", "b", "c", "d", "e"]], "covers": "answer n: one strong word carries many negative words"},
        {"inputs": [["e" * 1000] + ["a"] * 999 + ["b"]], "covers": "long word carries 999 one-letter words; the last one would tie: answer n-1 = 1000"},
        {"inputs": [[not_global, "a", "a", "a", "a", "a"]], "covers": "the winning letter (a) is the least frequent overall; the most frequent letters (b, c) give 0"},
        {"inputs": [["a", "a", "aaaaaaaabcdebcdebc", "abc"]], "covers": "negative words must be ordered by surplus, not by ratio count/length"},
        {"inputs": [["e", "ae", "eb", "ec", "d"]], "covers": "only the last letter 'e' reaches the answer"},
        {"inputs": [["a", "b", "c", "d", "e"]], "covers": "five one-letter words, all different: answer 1"},
        {"inputs": [worst_first], "covers": "words sorted by surplus ascending (worst first)"},
        {"inputs": [best_first], "covers": "words already sorted by surplus descending"},
        {"inputs": [dups], "covers": "many duplicates of three distinct words"},
    ]


def _deep_cut(rng: random.Random) -> list[str]:
    """20 000 words of length 10 with 8 'e' (surplus +6), 160 000 one-letter and 20 000 two-letter words without 'e'.
    n = 2*10^5, total length 4*10^5; for 'e' the cut falls deep inside the negative words (answer 139 999)."""
    out = [_shuffled(rng, "ee" + "eeeeee" + _word(rng, 2, "abcd")) for _ in range(20_000)]
    out += [_word(rng, 1, "abcd") for _ in range(160_000)]
    out += [_word(rng, 2, "abcd") for _ in range(20_000)]
    rng.shuffle(out)
    return out


def _exact_tie_all(rng: random.Random) -> list[str]:
    """50 000 words "aaa" (+3) and 150 000 one-letter words without 'a' (-1): all words together tie exactly."""
    out = ["aaa"] * 50_000 + [_word(rng, 1, "bcde") for _ in range(150_000)]
    rng.shuffle(out)
    return out


def _no_majority(rng: random.Random) -> list[str]:
    """2*10^5 words of two different letters: every word has surplus <= 0 for every letter (answer 0)."""
    pairs = [x + y for x in LETTERS for y in LETTERS if x != y]
    return [rng.choice(pairs) for _ in range(MAX_N)]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [_random_words(rng, MAX_N, MAX_TOTAL)], "covers": "n=2*10^5, total length 4*10^5, uniform random letters"},
        {"inputs": [_random_words(rng, MAX_N, MAX_N, weights=[13, 13, 13, 28, 13])], "covers": "n=2*10^5 one-letter words, letter d favoured"},
        {"inputs": [_deep_cut(rng)], "covers": "n=2*10^5, total 4*10^5, the cut falls deep inside the negative words"},
        {"inputs": [_exact_tie_all(rng)], "covers": "n=2*10^5, all words together tie exactly: answer n-1"},
        {"inputs": [_no_majority(rng)], "covers": "n=2*10^5, total 4*10^5, no word has a majority: answer 0"},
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
    k = rng.choice((1, 2, 2, 3, 3, 5))
    letters = "".join(rng.sample(LETTERS, k))
    return [_small(rng, n, rng.choice((1, 2, 4)), letters)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 50_000, MAX_N)
    kind = rng.randrange(5)
    if kind == 0:
        words = _random_words(rng, n, rng.randint(n, MAX_TOTAL))
    elif kind == 1:
        w = [rng.random() for _ in LETTERS]
        w[rng.randrange(5)] += 1.0
        words = _random_words(rng, n, n, weights=w)
    elif kind == 2:  # one very long word plus many one-letter words
        long_len = MAX_TOTAL - (n - 1)
        ch = rng.choice(LETTERS)
        others = LETTERS.replace(ch, "")
        heavy = long_len // 2 + rng.randint(-2, 2)
        heavy = max(0, min(long_len, heavy))
        words = [_shuffled(rng, ch * heavy + _word(rng, long_len - heavy, others))]
        words += [_word(rng, 1) for _ in range(n - 1)]
        rng.shuffle(words)
    elif kind == 3:  # strong words of one letter mixed with one-letter words of the others, near an exact tie
        ch = rng.choice(LETTERS)
        others = LETTERS.replace(ch, "")
        strong = n // 4 + rng.randint(-3, 3)
        words = [ch * 3] * strong + [_word(rng, 1, others) for _ in range(n - strong)]
        rng.shuffle(words)
    else:  # every word has exactly two different letters, sometimes with a few one-letter words
        pairs = [x + y for x in LETTERS for y in LETTERS if x != y]
        extra = rng.randint(0, 5)
        words = [rng.choice(pairs) for _ in range(n - extra)] + [rng.choice(LETTERS) for _ in range(extra)]
        rng.shuffle(words)
    return [words]
