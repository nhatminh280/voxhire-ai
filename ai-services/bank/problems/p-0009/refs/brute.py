# brute: enumerate every final array b with a_i <= b_i <= n+1 (cap is WLOG: n+1 is never in 0..n), record min sum(b_i-a_i) per resulting MEX
from itertools import product


def solution(camps: list[int]) -> list[int]:
    n = len(camps)
    cap = n + 1  # any value > n+1 can be lowered to n+1 without changing which of 0..n are present
    best = [-1] * (n + 1)
    ranges = [range(v, max(v, cap) + 1) for v in camps]
    for b in product(*ranges):
        present = set(b)
        mex = 0
        while mex in present:
            mex += 1
        if mex > n:
            continue
        cost = sum(bi - ai for bi, ai in zip(b, camps))
        if best[mex] == -1 or cost < best[mex]:
            best[mex] = cost
    return best
