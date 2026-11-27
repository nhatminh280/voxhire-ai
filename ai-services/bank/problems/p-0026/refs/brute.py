# brute: for each query, enumerate all 3^len strings over 'abc', keep those with no palindromic substring of length >= 2, take min Hamming distance
from itertools import product


def _is_good(u):
    k = len(u)
    for i in range(k):
        for j in range(i + 2, k + 1):
            sub = u[i:j]
            if sub == sub[::-1]:
                return False
    return True


def _cost(t):
    best = None
    for cand in product("abc", repeat=len(t)):
        if not _is_good(cand):
            continue
        d = sum(1 for x, y in zip(t, cand) if x != y)
        if best is None or d < best:
            best = d
    return best


def solution(ribbon: str, orders: list[list[int]]) -> list[int]:
    res = []
    for l, r in orders:
        t = ribbon[l - 1:r]
        res.append(_cost(tuple(t)))
    return res
