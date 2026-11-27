import random

MAX_N = 2000
BIG = 10**9


def _small(rng: random.Random, n: int, lo: int = -20, hi: int = 20) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return [{"inputs": [_small(rng, rng.randint(1, 12))], "covers": "random small"} for _ in range(10)]
    if group == "edge":
        return [
            {"inputs": [[rng.randint(1, 50)]], "covers": "n=1 positive"},
            {"inputs": [[-rng.randint(1, 50)]], "covers": "n=1 negative"},
            {"inputs": [[0]], "covers": "n=1 zero"},
            {"inputs": [[-rng.randint(1, 9) for _ in range(10)]], "covers": "all negative"},
            {"inputs": [[0] * 8], "covers": "all zeros"},
            {"inputs": [[7] * 9], "covers": "all equal positive"},
            {"inputs": [[BIG, -BIG] * 5], "covers": "alternating extremes"},
            {"inputs": [[BIG] * 50], "covers": "max values (sum overflows int32)"},
            {"inputs": [[-BIG] * 50], "covers": "min values"},
            {"inputs": [sorted(_small(rng, 10))], "covers": "sorted ascending"},
            {"inputs": [sorted(_small(rng, 10), reverse=True)], "covers": "sorted descending"},
            {"inputs": [[3, 3, 3, -1, 3, 3, -9, 3]], "covers": "duplicates"},
        ]
    if group == "large":
        return [
            {"inputs": [[rng.randint(-BIG, BIG) for _ in range(MAX_N)]], "covers": "random full range"},
            {"inputs": [[BIG] * MAX_N], "covers": "all max"},
            {"inputs": [[BIG, -BIG] * (MAX_N // 2)], "covers": "alternating extremes"},
            {"inputs": [[-BIG] * MAX_N], "covers": "all min"},
            {"inputs": [[-1] * 1000 + [BIG] + [-1] * 999], "covers": "single peak"},
        ]
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    return [_small(rng, rng.randint(1, 8), -10, 10)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 100, MAX_N)
    return [[rng.choice((-BIG, BIG, rng.randint(-BIG, BIG))) for _ in range(n)]]
