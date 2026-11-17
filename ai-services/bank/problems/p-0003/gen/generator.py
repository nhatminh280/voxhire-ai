"""Generator of p-0003: inputs = [a], 1 <= n = len(a) <= 5*10^5, 0 <= a[i] <= n.

Distributions are left natural. Edge tests add, on purpose, the inputs where accepted solutions are most likely to slip:
values equal to n (dp indices n + 1 / n + 2), answers that are exactly p - 1 (so "total - 1" must be reduced modulo p
without going negative) or exactly 0 modulo p, all-zero arrays whose answer 2^n - 1 wraps many times (overflow of
2 * dp + dp in 32-bit integers), an array without any 0, and the "jump" sequences that contain MEX + 1.

Values only from {0, 2}: a subsequence is smooth iff it starts with a 0, so the answer is the binary number whose bit
(n - 1 - i) is set iff a[i] == 0. `_binary_02` uses this to build arrays with a chosen answer modulo p.
"""
import random

MAX_N = 500_000
MOD = 998_244_353


def _uniform(rng: random.Random, n: int, hi: int) -> list[int]:
    hi = min(hi, n)
    return [rng.randint(0, hi) for _ in range(n)]


def _walk(rng: random.Random, n: int, p_up: float, steps: tuple = (-1, 0, 0, 1)) -> list[int]:
    """Random staircase: a level that rises by 1 with probability p_up at every position; each value is level + a small step."""
    out = []
    level = 0
    for _ in range(n):
        if rng.random() < p_up:
            level += 1
        out.append(max(0, min(n, level + rng.choice(steps))))
    return out


def _binary_02(bits: str) -> list[int]:
    """a[i] = 0 if bits[i] == '1' else 2: the answer equals int(bits, 2) (before reduction modulo p)."""
    return [0 if b == "1" else 2 for b in bits]


def _with_answer(rng: random.Random, n: int, residue: int) -> list[int]:
    """Values in {0, 2}, n >= 31: random high bits, low 30 bits chosen so that the answer is `residue` modulo p."""
    high = rng.getrandbits(n - 30) | (1 << (n - 31))
    low = (residue - high * (1 << 30)) % MOD  # < p < 2^30
    return _binary_02(format(high, f"0{n - 30}b") + format(low, "030b"))


def _blocks(rng: random.Random, n_blocks: int, hi: int) -> list[int]:
    out = []
    for _ in range(n_blocks):
        out += [rng.randint(0, hi)] * rng.randint(2, 6)
    return out


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(1, 10)
        tests.append({"inputs": [_uniform(rng, n, rng.randint(1, 4))], "covers": "random small, values 0..4"})
    tests.append({"inputs": [_uniform(rng, 20, 3)], "covers": "random n=20, values 0..3"})
    tests.append({"inputs": [_walk(rng, 100, 0.15)], "covers": "random staircase n=100 (values follow a slowly rising level)"})
    tests.append({"inputs": [_uniform(rng, 300, 300)], "covers": "random n=300, values over the full range 0..n"})
    tests.append({"inputs": [_walk(rng, 2000, 0.05)], "covers": "random staircase n=2000"})
    tests.append({"inputs": [_uniform(rng, 3000, 10)], "covers": "random n=3000, values 0..10 (answer wraps modulo p)"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    jumps = []
    for k in range(1, 11):
        jumps += [k - 1, k + 1, k - 1, k + 1, k]
    no_zero = [1, 3, 1, 2, 1, 7, 1]
    mixed_max = [rng.choice((0, 0, 1, 1, 2, 40, 40, 39)) for _ in range(40)]
    return [
        {"inputs": [[0]], "covers": "n=1 (minimum), a=[0]: answer 1"},
        {"inputs": [[1]], "covers": "n=1, a[0]=1=n (maximum value): [1] has MEX 0, answer 1"},
        {"inputs": [[2, 2]], "covers": "every a[i]=n: no smooth subsequence, answer 0"},
        {"inputs": [no_zero], "covers": "no zero in the array: only the subsequences made of 1s count (2^4 - 1 = 15)"},
        {"inputs": [[0] * 60], "covers": "all zeros: answer 2^60 - 1 reduced modulo p (overflow of 2*dp + dp in 32 bits)"},
        {"inputs": [list(range(1000))], "covers": "sorted ascending 0..n-1, all distinct: the MEX reaches n"},
        {"inputs": [list(range(999, -1, -1))], "covers": "sorted descending n-1..0"},
        {"inputs": [[0, 1, 2, 3, 4, 5, 6, 8]], "covers": "0..n-2 then a[i]=n: a MEX n-1 sequence that also contains n (index n+1)"},
        {"inputs": [_binary_02(format(MOD - 1, "030b"))], "covers": "values {0,2}, n=30: answer exactly p - 1 (total - 1 must not go negative)"},
        {"inputs": [_binary_02(format(MOD, "030b"))], "covers": "values {0,2}, n=30: answer is 0 modulo p although p subsequences are smooth"},
        {"inputs": [_with_answer(rng, 2000, MOD - 1)], "covers": "values {0,2}, n=2000: answer p - 1 after many wraps"},
        {"inputs": [mixed_max], "covers": "values n and n-1 mixed with 0, 1, 2 (n=40): array bounds at a[i]=n"},
        {"inputs": [_blocks(rng, 12, 4)], "covers": "many duplicates: runs of equal values 0..4"},
        {"inputs": [jumps], "covers": "sequences that jump to MEX + 1 then return to MEX - 1; an element equal to the MEX ends them"},
    ]


def _sprinkle_max(rng: random.Random, n: int) -> list[int]:
    """Mostly values 0..3, with about 2 % of the values in {n-2, n-1, n}."""
    return [rng.randint(n - 2, n) if rng.random() < 0.02 else rng.randint(0, 3) for _ in range(n)]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [_uniform(rng, MAX_N, 9)], "covers": "n=5*10^5, random values 0..9"},
        {"inputs": [_walk(rng, MAX_N, 0.02)], "covers": "n=5*10^5, random staircase reaching a level of about 10^4 (many MEX states)"},
        {"inputs": [_sprinkle_max(rng, MAX_N)], "covers": "n=5*10^5, values 0..3 with about 2 % of the values in {n-2, n-1, n}"},
        {"inputs": [[0] * MAX_N], "covers": "n=5*10^5, all zeros: answer 2^n - 1 modulo p"},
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
    n = rng.randint(1, 10)
    kind = rng.randrange(4)
    if kind == 0:
        a = _uniform(rng, n, rng.randint(1, 3))
    elif kind == 1:
        a = _uniform(rng, n, n)
    elif kind == 2:
        a = _walk(rng, n, rng.choice((0.3, 0.5, 0.7)))
    else:  # small values mixed with the maximum value n
        a = [min(n, rng.choice((0, 1, 2, n))) for _ in range(n)]
    return [a]


def stress_large(rng: random.Random) -> list:
    # n slightly below the maximum: a targeted test built from one of these inputs must still fit next to the 4 large tests
    # in the judge's capacity (3 000 000 JSON values / 12 MiB for the whole test set)
    n = rng.randint(400_000, 490_000)
    kind = rng.randrange(4)
    if kind == 0:
        a = _uniform(rng, n, rng.randint(1, 20))
    elif kind == 1:
        a = _walk(rng, n, rng.uniform(0.005, 0.03))
    elif kind == 2:
        a = _sprinkle_max(rng, n)
    else:  # zeros and ones (sometimes twos): long runs of wrapping counts
        a = [rng.choice((0, 0, 1, rng.choice((1, 2)))) for _ in range(n)]
    return [a]
