# converted from solutions/correct/011.py
from itertools import accumulate
from operator import ne


def solution(ribbon: str, orders: list[list[int]]) -> list[int]:
    # Same algorithm as the source: for each of the 6 orderings of "abc", repeated with period 3 and aligned to
    # position 0 of the whole ribbon, dp[c][i] = number of mismatches among the first i stripes. The cost of an
    # order [l, r] is the minimum over the 6 orderings of dp[c][r] - dp[c][l - 1].
    n = len(ribbon)
    dp = []
    for ty in ("abc", "acb", "bac", "bca", "cab", "cba"):
        pattern = ty * (n // 3 + 1)
        dp.append(list(accumulate(map(ne, ribbon, pattern), initial=0)))
    d0, d1, d2, d3, d4, d5 = dp
    return [
        min(d0[r] - d0[l - 1], d1[r] - d1[l - 1], d2[r] - d2[l - 1], d3[r] - d3[l - 1], d4[r] - d4[l - 1], d5[r] - d5[l - 1])
        for l, r in orders
    ]
