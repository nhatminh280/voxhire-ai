"""Generator of p-0010: inputs = [left, right], two strings of '0'/'1' of equal length n, 3 <= n <= 100,
left[0] == '0' (start plank) and right[n-1] == '0' (goal plank).

A position i is "blocked" when left[i] == right[i] == '1'. Edge tests target: the minimum n = 3, a forced diagonal
step at the start / at the goal / in the middle, a block right after the start and right before the goal, one rotten
plank in every position (most traps without a block), rotten planks that touch only diagonally (not a wall), several
blocks, and long rotten stretches that do / do not overlap. Large tests sit at n = 100; two of them hide a single
block behind many fully sound positions, which makes an explorer that does not remember visited planks blow up.
"""
import random

MIN_N = 3
MAX_N = 100


def _fix_ends(left: list[str], right: list[str]) -> None:
    left[0] = "0"
    right[-1] = "0"


def _random_grid(rng: random.Random, n: int, p: float) -> list[str]:
    """Every plank rotten independently with probability p (start and goal forced sound)."""
    left = ["1" if rng.random() < p else "0" for _ in range(n)]
    right = ["1" if rng.random() < p else "0" for _ in range(n)]
    _fix_ends(left, right)
    return ["".join(left), "".join(right)]


def _open_grid(rng: random.Random, n: int, p: float) -> list[str]:
    """No blocked position: each position independently gets one rotten plank (top or bottom) with probability p."""
    left = ["0"] * n
    right = ["0"] * n
    for i in range(n):
        if rng.random() < p:
            if rng.random() < 0.5:
                left[i] = "1"
            else:
                right[i] = "1"
    _fix_ends(left, right)
    return ["".join(left), "".join(right)]


def _one_per_position(rng: random.Random, n: int) -> list[str]:
    """Exactly one rotten plank in every position (except where the start / goal must stay sound)."""
    left = ["0"] * n
    right = ["0"] * n
    for i in range(n):
        if rng.random() < 0.5:
            left[i] = "1"
        else:
            right[i] = "1"
    _fix_ends(left, right)
    if left[0] == "0" and right[0] == "0":
        right[0] = "1"
    if left[-1] == "0" and right[-1] == "0":
        left[-1] = "1"
    return ["".join(left), "".join(right)]


def _block(grid: list[str], positions: "list[int]") -> list[str]:
    """Make every position in `positions` (each in 1..n-2) rotten in both rows."""
    left, right = list(grid[0]), list(grid[1])
    for i in positions:
        left[i] = "1"
        right[i] = "1"
    return ["".join(left), "".join(right)]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(3, 12)
        tests.append({"inputs": _random_grid(rng, n, rng.choice((0.2, 0.35, 0.5))), "covers": "random small, independent rotten planks"})
    for _ in range(2):
        n = rng.randint(5, 15)
        tests.append({"inputs": _open_grid(rng, n, 0.6), "covers": "random small, no blocked position (reachable)"})
    for _ in range(2):
        n = rng.randint(5, 15)
        tests.append({"inputs": _block(_open_grid(rng, n, 0.5), [rng.randint(1, n - 2)]), "covers": "random small, exactly one blocked position (unreachable)"})
    n = rng.randint(30, 60)
    tests.append({"inputs": _random_grid(rng, n, 0.15), "covers": "random medium n, sparse rotten planks"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    n = MAX_N
    mid = rng.randint(20, 80)
    return [
        {"inputs": ["000", "000"], "covers": "minimum n = 3, no rotten plank"},
        {"inputs": ["011", "100"], "covers": "minimum n, the only way out of the start is a diagonal step"},
        {"inputs": ["001", "110"], "covers": "minimum n, the goal is entered by a final diagonal step"},
        {"inputs": ["010", "010"], "covers": "minimum n, the only middle position is blocked"},
        {"inputs": ["011", "110"], "covers": "minimum n, every plank rotten except start and goal (blocked)"},
        {"inputs": ["0" * n, "0" * n], "covers": "maximum n = 100, no rotten plank"},
        {"inputs": _block(["0" * n, "0" * n], [1]), "covers": "maximum n, blocked right after the start"},
        {"inputs": _block(["0" * n, "0" * n], [n - 2]), "covers": "maximum n, blocked right before the goal"},
        {"inputs": ["01" * (n // 2), "10" * (n // 2)], "covers": "maximum n, alternating rows: every step must be diagonal"},
        {"inputs": ["0" + "1" * (n - 1), "1" + "0" * (n - 1)], "covers": "maximum n, left row rotten except the start"},
        {"inputs": ["0" * (n - 1) + "1", "1" * (n - 1) + "0"], "covers": "maximum n, right row rotten except the goal"},
        {"inputs": _one_per_position(rng, n - 1), "covers": "n = 99, exactly one rotten plank in every position (most traps, still reachable)"},
        {"inputs": _block(_one_per_position(rng, n), [mid]), "covers": "maximum n, one rotten plank per position plus one blocked position"},
        {"inputs": [("0100" + "0010") * 6 + "00", ("0010" + "0100") * 6 + "00"], "covers": "rotten pairs touching only diagonally, both orientations (not a wall)"},
        {"inputs": ["0" * 50 + "1" * 50, "1" * 50 + "0" * 50], "covers": "long rotten stretches meeting without overlap: one diagonal switch needed"},
        {"inputs": ["0" * 50 + "1" * 50, "1" * 51 + "0" * 49], "covers": "long rotten stretches overlapping in exactly one position (blocked)"},
        {"inputs": _block(_open_grid(rng, 60, 0.3), sorted(rng.sample(range(1, 59), 4))), "covers": "several blocked positions (duplicates of the obstacle)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    n = MAX_N
    return [
        {"inputs": _block(["0" * n, "0" * n], [n - 2]), "covers": "n = 100, all sound except a block just before the goal (2^97 forward routes to rule out)"},
        {"inputs": _block(_open_grid(rng, n, 0.1), [rng.randint(85, n - 2)]), "covers": "n = 100, sparse single rotten planks, one block near the end"},
        {"inputs": _open_grid(rng, n, 0.1), "covers": "n = 100, sparse rotten planks, reachable"},
        {"inputs": _one_per_position(rng, n), "covers": "n = 100, one rotten plank per position, reachable"},
        {"inputs": _random_grid(rng, n, 0.3), "covers": "n = 100, independent rotten planks p = 0.3"},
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
    n = rng.randint(MIN_N, 8)
    mode = rng.random()
    if mode < 0.5:
        return _random_grid(rng, n, rng.choice((0.2, 0.4, 0.6)))
    if mode < 0.75:
        return _open_grid(rng, n, rng.choice((0.3, 0.7, 1.0)))
    return _block(_open_grid(rng, n, rng.choice((0.3, 0.7))), [rng.randint(1, n - 2)])


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 5, MAX_N)
    mode = rng.random()
    if mode < 0.4:
        return _open_grid(rng, n, rng.choice((0.1, 0.5, 1.0)))
    if mode < 0.7:
        return _block(_open_grid(rng, n, rng.choice((0.1, 0.5, 1.0))), [rng.randint(1, n - 2)])
    return _random_grid(rng, n, rng.choice((0.1, 0.3, 0.5)))
