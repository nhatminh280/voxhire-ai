"""Generator of p-0009: inputs = [camps], 1 <= n = len(camps) <= 2*10^5, 0 <= camps[i] <= n.

Distributions are left natural. Edge tests add, on purpose, the inputs where accepted solutions are most likely to slip:
no climber at camp 0, values equal to n (they can never help), the reach n itself (n climbers on n distinct camps),
reach that stops in the middle, many climbers on the target camp (the "+ cnt[k]" term), the choice between a near
and a far spare climber (a FIFO queue instead of a stack is wrong for the intermediate k), and answers above 2^31 - 1.

Small tests stay at n <= 7 when possible so that the brute (an enumeration straight from the definition) can check them.
"""
import random

MAX_N = 200_000


def _uniform(rng: random.Random, n: int, hi: int) -> list[int]:
    hi = min(hi, n)
    return [rng.randint(0, hi) for _ in range(n)]


def _staircase(rng: random.Random, n: int, p_down: float) -> list[int]:
    """0..n-1 where each value is pushed down to a random lower camp with probability p_down, then shuffled.
    Every prefix 0..i keeps at least i + 1 values, so every reach 0..n is possible; spares travel long distances."""
    out = [rng.randint(0, i) if rng.random() < p_down else i for i in range(n)]
    rng.shuffle(out)
    return out


def _perm_bumps(rng: random.Random, n: int, bumps: int) -> list[int]:
    """Shuffled 0..n-1 where `bumps` values i are replaced by i - 1: each bump leaves a gap at i filled from i - 1 at cost 1,
    so every reach 0..n is possible and every answer stays a single digit (<= bumps + 2)."""
    out = list(range(n))
    for i in rng.sample(range(1, n), bumps):
        out[i] = i - 1
    rng.shuffle(out)
    return out


def _reach_then_wall(rng: random.Random, n: int, reach: int) -> list[int]:
    """Shuffled 0..reach-1 plus n - reach values in reach+1..n (they can never help): answers 1, ..., 1, 0, then -1 from reach+1."""
    out = list(range(reach)) + [rng.randint(reach + 1, n) for _ in range(n - reach)]
    rng.shuffle(out)
    return out


def _blocks(rng: random.Random, n_blocks: int, hi: int) -> list[int]:
    out = []
    for _ in range(n_blocks):
        out += [rng.randint(0, hi)] * rng.randint(2, 5)
    rng.shuffle(out)
    return out


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(3):
        n = rng.randint(1, 6)
        tests.append({"inputs": [_uniform(rng, n, n)], "covers": "random small, values 0..n"})
    for _ in range(2):
        n = rng.randint(4, 7)
        tests.append({"inputs": [_uniform(rng, n, 2)], "covers": "random small, values 0..2 (many duplicates, long reach)"})
    tests.append({"inputs": [_uniform(rng, 60, 20)], "covers": "random n=60, values 0..20"})
    tests.append({"inputs": [_uniform(rng, 400, 400)], "covers": "random n=400, values over the full range 0..n"})
    tests.append({"inputs": [_staircase(rng, 1000, 0.3)], "covers": "random staircase n=1000: every reach 0..n possible"})
    tests.append({"inputs": [_uniform(rng, 2000, 15)], "covers": "random n=2000, values 0..15 (reach n, large costs)"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    perm = list(range(6))
    rng.shuffle(perm)
    overflow_n = 66_000
    return [
        {"inputs": [[0]], "covers": "n=1 (minimum), camps=[0]: answer [1, 0]"},
        {"inputs": [[1]], "covers": "n=1, camps=[1]=n (maximum value), no climber at camp 0: answer [0, -1]"},
        {"inputs": [[3, 1, 2, 5, 5]], "covers": "no climber at camp 0: every k >= 1 is impossible"},
        {"inputs": [[4, 4, 4, 4]], "covers": "every value equals n: answer [0, -1, ..., -1]"},
        {"inputs": [[0, 2]], "covers": "value n next to a gap: reach 2 impossible although a climber is above"},
        {"inputs": [[0] * 6], "covers": "all zeros (n=6): reach n possible, answer[k] = k(k-1)/2 for k >= 1"},
        {"inputs": [list(range(6))], "covers": "sorted ascending 0..n-1, all distinct: reach n with cost 0"},
        {"inputs": [list(range(5, -1, -1))], "covers": "sorted descending n-1..0"},
        {"inputs": [perm], "covers": "shuffled permutation of 0..n-1"},
        {"inputs": [[2, 0, 1, 0, 2, 1]], "covers": "pairs 0,0,1,1,2,2: spares fill camps 3..5, reach exactly n"},
        {"inputs": [[0, 0, 1, 1, 3]], "covers": "two spares for one gap: the nearest spare must be used (a FIFO queue is wrong for k=3)"},
        {"inputs": [[0, 1, 2, 2, 2, 2, 2]], "covers": "many climbers on camp k: answer[2] = 5 (all of them climb one camp)"},
        {"inputs": [[0, 0, 0, 7, 7, 8, 8, 8]], "covers": "reach stops in the middle: camps 1, 2 fillable, camp 3 not (answers -1 from k=4)"},
        {"inputs": [_blocks(rng, 3, 3)], "covers": "runs of duplicates on camps 0..3"},
        {"inputs": [[0] * overflow_n], "covers": "all zeros n=66000: answer[n] = n(n-1)/2 > 2^31 - 1 (32-bit overflow)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    # Only 3 tests at the limit: every answer list has n + 1 values of up to 11 digits, so one such test is about 3 MB of
    # JSON and the whole test set must stay under the judge's 12 MiB request body.
    tests = [
        {"inputs": [[0] * MAX_N], "covers": "n=2*10^5, all zeros: reach n, answers up to n(n-1)/2 ~ 2*10^10"},
        {"inputs": [_uniform(rng, MAX_N, 9)], "covers": "n=2*10^5, random values 0..9: deep stack of spares, reach n"},
        {"inputs": [_staircase(rng, MAX_N, 0.3)], "covers": "n=2*10^5, random staircase: every reach possible, spares move far"},
    ]
    # export-size (bản bổ sung mục 11): the team stdin/stdout format keeps a test only with stdin <= 1 MiB and stdout
    # <= 60 000 bytes. The n + 1 answers are printed on one line, so they must be single digits ("d " = 2 bytes) or -1
    # (3 bytes): n = 29 000 single digits -> 58 002 bytes; 18 000 ones + 6 000 "-1" -> 54 002 bytes. stdin ~ 0.16 MB.
    # Still Theta(n^2) work for a from-scratch-per-k solution (about n^2 / 2 = 4*10^8 steps).
    tests.append({"inputs": [_perm_bumps(rng, 29_000, 6)],
                  "covers": "export-size: n=29000, shuffled 0..n-1 with 6 values lowered by 1 (reach n, answers <= 8)"})
    tests.append({"inputs": [_reach_then_wall(rng, 24_000, 18_000)],
                  "covers": "export-size: n=24000, shuffled 0..17999 plus 6000 values in 18001..n (answers -1 from k=18001)"})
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
    # n <= 6 and values <= n: the brute enumerates at most (n + 2)^n final positions
    n = rng.randint(1, 6)
    kind = rng.randrange(4)
    if kind == 0:
        camps = _uniform(rng, n, n)
    elif kind == 1:
        camps = _uniform(rng, n, rng.randint(0, 2))
    elif kind == 2:
        camps = _staircase(rng, n, rng.choice((0.3, 0.6)))
    else:  # small values mixed with the maximum value n
        camps = [min(n, rng.choice((0, 0, 1, 2, n))) for _ in range(n)]
    return [camps]


def stress_large(rng: random.Random) -> list:
    # n well below the maximum: a targeted test built from one of these inputs (input + n + 1 answers, up to ~1.6 MB of
    # JSON) must still fit next to the 3 large tests in the judge's capacity (12 MiB / 3 000 000 JSON values in all)
    n = rng.randint(50_000, 100_000)
    kind = rng.randrange(4)
    if kind == 0:
        camps = _uniform(rng, n, rng.randint(1, 30))
    elif kind == 1:
        camps = _staircase(rng, n, rng.uniform(0.05, 0.6))
    elif kind == 2:
        camps = _uniform(rng, n, n)
    else:  # zeros with a sprinkle of the maximum value n
        camps = [n if rng.random() < 0.01 else 0 for _ in range(n)]
    return [camps]
