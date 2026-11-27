# brute: enumerate position subsets by increasing size k; a subset works iff some rearrangement of its chars (tried literally for small k) makes the whole string non-decreasing
from collections import Counter
from itertools import combinations, permutations


def _is_sorted(chars):
    return all(chars[i] <= chars[i + 1] for i in range(len(chars) - 1))


def _subset_works(s, pos):
    chosen = [s[p] for p in pos]
    if len(pos) <= 7:
        # literal: try every arrangement of the chosen characters into the chosen slots
        for perm in set(permutations(chosen)):
            t = list(s)
            for p, c in zip(pos, perm):
                t[p] = c
            if _is_sorted(t):
                return True
        return False
    # larger k: the only non-decreasing arrangement of s's multiset is sorted(s);
    # fixed slots must already match it, and chosen slots must hold the same multiset
    target = sorted(s)
    chosen_set = set(pos)
    for i in range(len(s)):
        if i not in chosen_set and s[i] != target[i]:
            return False
    return Counter(chosen) == Counter(target[p] for p in pos)


def solution(crates: str) -> int:
    s = crates
    n = len(s)
    for k in range(n + 1):
        for pos in combinations(range(n), k):
            if _subset_works(s, pos):
                return k
    return n
