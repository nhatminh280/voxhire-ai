"""Generator of p-0020: inputs = [arrivals, manifest], two strings of lowercase letters,
1 <= len(arrivals) <= 10^5, 1 <= len(manifest) <= 10^5.

A "reachable" manifest is produced by actually playing random moves (load / recall) on the arrivals, so the answer is
true by construction; a "changed" manifest is a reachable one with one code replaced (usually false, the expected value
always comes from ref_a). Edge tests target: minimum lengths, a recall on an empty truck, an odd tail after the last kept
crate, a manifest longer than the arrivals, a subsequence whose gap has odd length, an even gap cancelled by a
load + recall pair, the parity of the first kept crate (the first equal crate from the front is the wrong one),
uniform codes, alternating codes at the wrong parity, equal strings, a junk prefix and the two extreme length pairs.
Large tests keep len(arrivals) = 10^5 (the maximum) with long manifests, so an O(n * m) solution cannot finish.
Every test fits the team stdin / stdout format (stdin = the two strings, <= 200 004 bytes; stdout = one word).
"""
import random

MAX_LEN = 100_000
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def _word(rng: random.Random, n: int, alphabet: str) -> str:
    return "".join(rng.choices(alphabet, k=n))


def _simulate(rng: random.Random, arrivals: str, p_load: float) -> str:
    """Play one random move per arriving crate: load with probability p_load, otherwise recall."""
    truck: list[str] = []
    for c in arrivals:
        if rng.random() < p_load:
            truck.append(c)
        elif truck:
            truck.pop()
    return "".join(truck)


def _reachable(rng: random.Random, arrivals: str, p_load: float) -> str:
    """A non-empty manifest that the moves can produce (fallback: recall everything, load only the last crate)."""
    for _ in range(30):
        manifest = _simulate(rng, arrivals, p_load)
        if manifest:
            return manifest
    return arrivals[-1]


def _change(rng: random.Random, word: str, alphabet: str, lo: float = 0.0, hi: float = 1.0) -> str:
    """Replace the code at one position (chosen in the fraction [lo, hi) of the word) by a different letter."""
    n = len(word)
    i = min(n - 1, int(n * lo) + rng.randrange(max(1, int(n * (hi - lo)))))
    choices = [c for c in alphabet if c != word[i]] or [c for c in LETTERS if c != word[i]]
    return word[:i] + rng.choice(choices) + word[i + 1:]


def _t(arrivals: str, manifest: str, covers: str) -> dict:
    return {"inputs": [arrivals, manifest], "covers": covers}


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for p in (0.5, 0.65, 0.8):
        s = _word(rng, rng.randint(6, 14), rng.choice(("ab", "abc")))
        tests.append(_t(s, _reachable(rng, s, p), f"random small, manifest produced by real moves (load p = {p})"))
    for _ in range(2):
        s = _word(rng, rng.randint(6, 10), "abc")
        tests.append(_t(s, _word(rng, rng.randint(3, 7), "abc"), "random small, arbitrary manifest"))
    for _ in range(2):
        s = _word(rng, rng.randint(8, 14), "ab")
        tests.append(_t(s, _change(rng, _reachable(rng, s, 0.7), "ab"), "random small, one code of a reachable manifest changed"))
    s = _word(rng, rng.randint(300, 500), "abcd")
    tests.append(_t(s, _reachable(rng, s, 0.7), "random medium (n <= 500), reachable manifest"))
    s = _word(rng, rng.randint(300, 500), "abcd")
    tests.append(_t(s, _change(rng, _reachable(rng, s, 0.85), "abcd"), "random medium (n <= 500), one code of a reachable manifest changed"))
    s = _word(rng, 2000, LETTERS)
    tests.append(_t(s, _reachable(rng, s, 0.85), "random n = 2000 over all 26 codes, reachable manifest"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    same = _word(rng, 3000, LETTERS)
    manifest = _word(rng, 500, "abcdef")
    big = _word(rng, MAX_LEN, "ab")
    return [
        _t("a", "a", "minimum lengths, equal (load the only crate)"),
        _t("a", "b", "minimum lengths, different codes"),
        _t("ab", "b", "first crate recalled while the truck is empty (removes nothing)"),
        _t("ba", "b", "one crate after the only matching one: an odd tail cannot be cancelled"),
        _t("qrs", "qrsq", "manifest longer than the arrivals"),
        _t("kmn", "kn", "manifest is a subsequence but the gap between kept crates is odd"),
        _t("kmpn", "kn", "even gap between kept crates cancelled by a load + recall pair"),
        _t("ppq", "pq", "first equal crate from the front has the wrong parity; the second one works"),
        _t("a" * 9, "a" * 4, "uniform codes, shorter manifest (always possible)"),
        _t("z" * 12, "z" * 13, "uniform codes, manifest one crate longer"),
        _t("ab" * 20, "ba" * 5, "alternating codes: every matching crate sits at the wrong parity"),
        _t(same, same, "manifest equals the arrivals (n = 3000): load everything"),
        _t(same, _change(rng, same, LETTERS, 0.4, 0.6), "equal lengths (n = 3000), one code differs in the middle"),
        _t("lmnopq", "lmnop", "manifest followed by exactly one extra crate (odd tail)"),
        _t("lmnopqr", "lmnop", "manifest followed by two extra crates (even tail)"),
        _t(_word(rng, 999, LETTERS) + manifest, manifest, "junk prefix of odd length (999) recalled away before the manifest"),
        _t(big, "b", "maximum arrivals (10^5, codes a/b), one-crate manifest"),
        _t("q", "q" * MAX_LEN, "single arrival, maximum manifest length (10^5)"),
    ]


def _large(rng: random.Random) -> list[dict]:
    s1 = _word(rng, MAX_LEN, "ab")
    s2 = _word(rng, MAX_LEN, LETTERS)
    s3 = _word(rng, MAX_LEN, LETTERS)
    return [
        _t(s1, _reachable(rng, s1, 0.75), "export-size: n = 10^5 over codes a/b, reachable manifest (~5*10^4 crates)"),
        _t(s2, _change(rng, _reachable(rng, s2, 0.8), LETTERS, 0.0, 0.05), "export-size: n = 10^5 over 26 codes, reachable manifest (~6*10^4) with one code changed near the cab end"),
        _t(s3, s3, "export-size: both strings at the maximum length 10^5, manifest equals the arrivals"),
        _t("a" * MAX_LEN, "a" * (MAX_LEN // 2 - 1) + "b", "export-size: uniform arrivals 10^5, manifest of 5*10^4 ends with a code that never arrives"),
        _t(_word(rng, MAX_LEN, LETTERS[:13]), _word(rng, MAX_LEN, LETTERS[13:]), "export-size: both at 10^5, disjoint code sets (a-m vs n-z)"),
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
    alphabet = rng.choice(("ab", "ab", "abc"))
    s = _word(rng, rng.randint(1, 8), alphabet)
    mode = rng.random()
    if mode < 0.5:
        return [s, _reachable(rng, s, rng.choice((0.4, 0.6, 0.8)))]
    if mode < 0.8:
        return [s, _word(rng, rng.randint(1, 5), alphabet)]
    return [s, _change(rng, _reachable(rng, s, 0.6), alphabet)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_LEN - 100, MAX_LEN)
    alphabet = rng.choice(("ab", "abc", LETTERS))
    s = _word(rng, n, alphabet)
    mode = rng.random()
    if mode < 0.4:
        return [s, _reachable(rng, s, rng.choice((0.6, 0.75, 0.9)))]
    if mode < 0.75:
        return [s, _change(rng, _reachable(rng, s, rng.choice((0.6, 0.75, 0.9))), alphabet)]
    if mode < 0.9:
        return [s, s]
    return [s, _word(rng, rng.randint(1, MAX_LEN), alphabet)]
