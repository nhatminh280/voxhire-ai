# brute: try every assignment of distinct targets 1..n (all permutations) and check d <= a for 'L' (blue), d >= a for 'E' (red)
from itertools import permutations


def solution(days: list[int], kinds: str) -> bool:
    n = len(days)
    for perm in permutations(range(1, n + 1)):
        ok = True
        for i in range(n):
            d = perm[i]
            if kinds[i] == 'L':
                if d > days[i]:
                    ok = False
                    break
            else:
                if d < days[i]:
                    ok = False
                    break
        if ok:
            return True
    return False
