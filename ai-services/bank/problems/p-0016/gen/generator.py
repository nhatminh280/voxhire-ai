"""Generator of p-0016: inputs = [lanterns], a string of 1..10^5 lowercase letters.

Mixes plain random strings (mostly impossible unless the alphabet is tiny) with strings built from a hidden symmetric
row plus extra copies of one letter inserted at random places (always fixable). Edge tests target: n = 1 / 2, already
symmetric rows, rows where every occurrence of the only workable letter must go, rows where keeping some occurrences is
strictly better than removing all of them, the workable letter not being the most frequent one, the chosen letter also
forming pairs that already match (they must be kept), and impossible rows whose only defect is at the very centre.
"""
import random
import string

MAX_N = 100_000
ALPHA = string.ascii_lowercase


def _rand(rng: random.Random, n: int, letters: str) -> str:
    return "".join(rng.choices(letters, k=n))


def _pal(rng: random.Random, m: int, letters: str) -> str:
    """Random symmetric string of length m over `letters`."""
    half = _rand(rng, m // 2, letters)
    mid = rng.choice(letters) if m % 2 else ""
    return half + mid + half[::-1]


def _insert(rng: random.Random, base: str, ch: str, k: int) -> str:
    """`base` with k extra copies of `ch` inserted at uniformly random places."""
    total = len(base) + k
    spots = set(rng.sample(range(total), k))
    out = []
    it = iter(base)
    for i in range(total):
        out.append(ch if i in spots else next(it))
    return "".join(out)


def _subset(rng: random.Random, k: int) -> str:
    return "".join(sorted(rng.sample(ALPHA, k)))


def _fixable(rng: random.Random, m: int, k: int, letters: str, extra: "str | None" = None) -> str:
    """Hidden symmetric row of length m over `letters`, plus k inserted copies of `extra` (default: a letter of `letters`)."""
    ch = extra if extra is not None else rng.choice(letters)
    return _insert(rng, _pal(rng, m, letters), ch, k)


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(2):
        tests.append({"inputs": [_rand(rng, rng.randint(3, 10), "ab")], "covers": "random small, two letters (always fixable)"})
    tests.append({"inputs": [_rand(rng, rng.randint(5, 12), "abc")], "covers": "random small, three letters"})
    for _ in range(2):
        letters = _subset(rng, rng.randint(3, 4))
        tests.append({"inputs": [_fixable(rng, rng.randint(4, 10), rng.randint(1, 4), letters)],
                      "covers": "small symmetric row plus a few extra copies of one of its letters"})
    letters = _subset(rng, 4)
    outsider = rng.choice([c for c in ALPHA if c not in letters])
    tests.append({"inputs": [_fixable(rng, rng.randint(6, 12), rng.randint(1, 3), letters, outsider)],
                  "covers": "small symmetric row plus copies of a letter that is not in the row"})
    tests.append({"inputs": [_fixable(rng, 180, 20, "abcde", "e")], "covers": "n=200, symmetric row over a..e plus 20 extra 'e'"})
    tests.append({"inputs": [_fixable(rng, 1800, 200, ALPHA)], "covers": "n=2000, symmetric row over all 26 letters plus 200 copies of one letter"})
    tests.append({"inputs": [_rand(rng, 1000, "xyz")], "covers": "n=1000, random over three letters x, y, z"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    full = ALPHA + ALPHA[::-1]
    y = _rand(rng, 1000, ALPHA)
    return [
        {"inputs": ["q"], "covers": "n=1 (minimum): already symmetric, answer 0"},
        {"inputs": ["zy"], "covers": "n=2, two different letters: answer 1"},
        {"inputs": ["mm"], "covers": "n=2, equal letters: answer 0"},
        {"inputs": ["abc"], "covers": "n=3, three different letters: impossible, answer -1"},
        {"inputs": ["a" * 20 + "b"], "covers": "one odd letter at the right end: answer 1"},
        {"inputs": ["kkkkk" + "pqp"], "covers": "the only workable letter must be removed entirely (answer 5)"},
        {"inputs": ["aacbca"], "covers": "keeping some copies is better than removing all (answer 1, removing every 'a' costs 3)"},
        {"inputs": ["aaabaxaaaa"], "covers": "the workable letter 'b' is the least frequent; the most frequent 'a' fails"},
        {"inputs": [full], "covers": "already symmetric over all 26 letters (even length 52): answer 0"},
        {"inputs": [ALPHA + ALPHA[-2::-1]], "covers": "already symmetric over all 26 letters (odd length 51): answer 0"},
        {"inputs": ["z" * 1000], "covers": "duplicates: one letter repeated 1000 times: answer 0"},
        {"inputs": ["aaabbb"], "covers": "sorted ascending, two blocks: answer 3"},
        {"inputs": ["zzzyyyxxx"], "covers": "sorted descending, three blocks: impossible, answer -1"},
        {"inputs": ["abcxdcba"], "covers": "the only mismatch is the central pair (x, d): answer 1"},
        {"inputs": [y + "pqr" + y[::-1]], "covers": "long symmetric part, impossible centre 'pqr': answer -1"},
        {"inputs": ["c" * 999 + "xyx"], "covers": "answer close to n: all 999 copies of 'c' must go"},
        {"inputs": ["babcba"], "covers": "the chosen letter 'b' also forms pairs that already match: keep them (answer 1; removing every 'b' met costs 3)"},
    ]


def _deep_block(rng: random.Random) -> str:
    """X + 'a'*k + 'bcb' + reverse(X), n = 10^5: every 'a' of the block must go, after a long symmetric prefix."""
    xlen = 35_000
    x = _rand(rng, xlen, ALPHA)
    k = MAX_N - 2 * xlen - 3
    return x + "a" * k + "bcb" + x[::-1]


def _large(rng: random.Random) -> list[dict]:
    y = _rand(rng, (MAX_N - 4) // 2, ALPHA)
    missing = rng.choice(ALPHA)
    others = ALPHA.replace(missing, "")
    return [
        {"inputs": [_pal(rng, MAX_N, ALPHA)], "covers": "n=10^5, symmetric row over all 26 letters: answer 0"},
        {"inputs": [_fixable(rng, 66_000, MAX_N - 66_000, others, missing)],
         "covers": "n=10^5, symmetric row over 25 letters plus 34000 copies of the 26th inserted at random places"},
        {"inputs": [_deep_block(rng)], "covers": "n=10^5, long symmetric prefix, then 29997 copies of 'a' that must all go"},
        {"inputs": [_rand(rng, MAX_N, "ab")], "covers": "n=10^5, random over two letters (always fixable)"},
        {"inputs": [y + "pqrs" + y[::-1]], "covers": "n=10^5, symmetric except an impossible centre 'pqrs': answer -1"},
        {"inputs": ["z" * MAX_N], "covers": "n=10^5, one letter repeated: answer 0"},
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
    kind = rng.randrange(3)
    letters = _subset(rng, rng.choice((1, 2, 2, 3, 3, 4)))
    if kind == 0:
        return [_rand(rng, rng.randint(1, 8), letters)]
    m = rng.randint(1, 6)
    k = rng.randint(1, 8 - m)
    extra = rng.choice(letters) if kind == 1 else rng.choice(ALPHA)
    return [_fixable(rng, m, k, letters, extra)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 10_000, MAX_N)
    kind = rng.randrange(6)
    if kind == 0:
        s = _pal(rng, n, ALPHA)
    elif kind == 1:
        k = rng.randint(1, n // 2)
        s = _fixable(rng, n - k, k, _subset(rng, rng.randint(1, 26)))
    elif kind == 2:
        s = _rand(rng, n, _subset(rng, rng.choice((1, 2, 2, 3))))
    elif kind == 3:
        xlen = rng.randint(1, (n - 3) // 2)
        x = _rand(rng, xlen, ALPHA)
        c = rng.choice(ALPHA)
        rest = ALPHA.replace(c, "")
        b, d = rng.sample(rest, 2)
        s = x + c * (n - 2 * xlen - 3) + b + d + b + x[::-1]
    elif kind == 4:
        half = _rand(rng, (n - 3) // 2, ALPHA)
        mid = "".join(rng.sample(ALPHA, 3))
        s = half + mid + half[::-1]
    else:
        s = rng.choice(ALPHA) * n
    return [s]
