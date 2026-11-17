# brute: enumerate every assignment of a row to each column (m^n), keep those using <= n-1 distinct rows, maximize the min value
from itertools import product


def solution(scores: list[list[int]]) -> int:
    m = len(scores)
    n = len(scores[0])
    best = None
    for rows in product(range(m), repeat=n):
        if len(set(rows)) > n - 1:
            continue
        value = min(scores[rows[j]][j] for j in range(n))
        if best is None or value > best:
            best = value
    return int(best)
