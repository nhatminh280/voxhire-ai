# brute: binary search on start power; feasibility = try every cave order (permutations) and simulate every fight literally
from itertools import permutations


def _survives(books, order, power):
    for i in order:
        for armor in books[i]:
            if power > armor:
                power += 1
            else:
                return False
    return True


def _feasible(books, power):
    for order in permutations(range(len(books))):
        if _survives(books, order, power):
            return True
    return False


def solution(books: list[list[int]]) -> int:
    # More starting power never hurts (every comparison only gets easier), so feasibility is monotone.
    lo = 1
    hi = max(max(c) for c in books) + 1  # always feasible: beats every monster from the start
    while lo < hi:
        mid = (lo + hi) // 2
        if _feasible(books, mid):
            hi = mid
        else:
            lo = mid + 1
    return lo
