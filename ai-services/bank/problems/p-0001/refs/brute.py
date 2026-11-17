# Brute force, direct from the definition: try every pair of positions i < j,
# actually delete them, and compare the mean of the remaining n-2 elements with
# the mean of all n elements using exact rationals (fractions.Fraction), so no
# rounding or algebraic rearrangement is involved. O(n^3) time.
from fractions import Fraction


def solution(weights: list[int]) -> int:
    n = len(weights)
    k = Fraction(sum(weights), n)
    count = 0
    for i in range(n):
        for j in range(i + 1, n):
            rest = [weights[p] for p in range(n) if p != i and p != j]
            if Fraction(sum(rest), len(rest)) == k:
                count += 1
    return count
