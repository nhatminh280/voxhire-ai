# kind: slow
from itertools import combinations


def _tidy(row: list[str]) -> bool:
    return all(row[i] <= row[i + 1] for i in range(len(row) - 1))


def solution(crates: str) -> int:
    # correct but exponential: for k = 0, 1, 2, ... try every set of k slots; the picked crates can only make the row tidy
    # when they go back in alphabetical order (left to right over the picked slots), so that is the one arrangement to test
    n = len(crates)
    for k in range(n + 1):
        for slots in combinations(range(n), k):
            row = list(crates)
            for slot, code in zip(slots, sorted(crates[i] for i in slots)):
                row[slot] = code
            if _tidy(row):
                return k
    return n
