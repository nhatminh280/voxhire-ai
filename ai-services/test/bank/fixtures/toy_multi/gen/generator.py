import random

MAX_N = 2000
BIG = 10**9


def _small(rng: random.Random, n: int, lo: int = -5, hi: int = 5) -> list[int]:
    return [rng.randint(lo, hi) for _ in range(n)]  # khoảng hẹp: giá trị lớn nhất hay trùng


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return [{"inputs": [_small(rng, rng.randint(1, 10))], "covers": "random small (ties likely)"} for _ in range(8)]
    if group == "edge":
        return [
            {"inputs": [[rng.randint(-9, 9)]], "covers": "n=1"},
            {"inputs": [[4, 4]], "covers": "n=2 tie"},
            {"inputs": [[6] * 7], "covers": "all equal"},
            {"inputs": [[9, 1, 2, 3, 4]], "covers": "unique max first"},
            {"inputs": [[1, 2, 3, 4, 9]], "covers": "unique max last"},
            {"inputs": [[1, 9, 3, 9, 2]], "covers": "tie, max in the middle"},
            {"inputs": [[9, 2, 3, 4, 9]], "covers": "tie at both ends"},
            {"inputs": [[-5, -2, -2, -7]], "covers": "all negative with a tie"},
            {"inputs": [[BIG, -BIG, BIG]], "covers": "extreme values tie"},
            {"inputs": [sorted(_small(rng, 9))], "covers": "sorted ascending"},
        ]
    if group == "large":
        return [
            {"inputs": [[rng.randint(-BIG, BIG) for _ in range(MAX_N)]], "covers": "random full range"},
            {"inputs": [[7] * MAX_N], "covers": "all equal (2000 maxima)"},
            {"inputs": [list(range(MAX_N))], "covers": "ascending, max last"},
            {"inputs": [[BIG] + [0] * (MAX_N - 2) + [BIG]], "covers": "tie at both ends"},
        ]
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    return [_small(rng, rng.randint(1, 8), -3, 3)]


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 100, MAX_N)
    return [[rng.randint(-3, 3) for _ in range(n)]]
