# kind: slow
# Correct but O(k^2): classify every probe once, then test every pair of probes.
from bisect import bisect_left


def solution(v_traces: list[int], h_traces: list[int], probes: list[list[int]]) -> int:
    kinds = []  # (kind, strip, trace): kind 1 = vertical trace only, 2 = horizontal trace only, 0 = crossing
    for x, y in probes:
        i = bisect_left(v_traces, x)
        j = bisect_left(h_traces, y)
        on_v = v_traces[i] == x
        on_h = h_traces[j] == y
        if on_v and on_h:
            kinds.append((0, 0, 0))
        elif on_v:
            kinds.append((1, j, x))
        else:
            kinds.append((2, i, y))
    ans = 0
    k = len(kinds)
    for a in range(k):
        ka, sa, ta = kinds[a]
        if ka == 0:
            continue
        for b in range(a + 1, k):
            kb, sb, tb = kinds[b]
            if kb == ka and sb == sa and tb != ta:
                ans += 1
    return ans
