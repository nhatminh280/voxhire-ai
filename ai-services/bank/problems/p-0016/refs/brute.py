# brute: for every letter c and every subset of c's positions, erase them and test palindrome; take min erased count
from itertools import combinations


def solution(lanterns: str) -> int:
    s = lanterns
    n = len(s)
    best = None
    for c in "abcdefghijklmnopqrstuvwxyz":
        positions = [i for i in range(n) if s[i] == c]
        for k in range(len(positions) + 1):
            for erased in combinations(positions, k):
                erased_set = set(erased)
                rest = "".join(s[i] for i in range(n) if i not in erased_set)
                if rest == rest[::-1]:
                    if best is None or k < best:
                        best = k
    return -1 if best is None else best
