# converted from solutions/correct/018.py
# (same algorithm; two speed-ups: set lookup to classify a probe, and the (strip, trace) tuple packed into one int key)
from bisect import bisect_left

SHIFT = 1 << 21  # > 10^6, so key = strip * SHIFT + trace sorts exactly like the tuple (strip, trace)


def _count(keys: list, strips: int) -> int:
    # keys = sorted (strip, trace) of probes lying on ONE kind of trace only;
    # every pair inside a strip that sits on different traces needs a detour
    ans = 0
    j = 0
    total = len(keys)
    for i in range(1, strips + 1):
        if j == total:
            break
        count = 0
        temp = []
        curr_bar = -1
        hi = (i + 1) * SHIFT
        while j < total and keys[j] < hi:
            bar = keys[j]
            count += 1
            j += 1
            if bar == curr_bar:
                temp[-1] += 1
            else:
                curr_bar = bar
                temp.append(1)
        ans += count * (count - 1) // 2
        for x in temp:
            ans -= x * (x - 1) // 2
    return ans


def solution(v_traces: list[int], h_traces: list[int], probes: list[list[int]]) -> int:
    n, m = len(v_traces), len(h_traces)
    vset, hset = set(v_traces), set(h_traces)
    verti = []  # probes on a vertical trace only: (horizontal strip, x)
    hori = []  # probes on a horizontal trace only: (vertical strip, y)
    for x, y in probes:
        if x in vset:
            if y in hset:
                continue  # on a crossing
            verti.append(bisect_left(h_traces, y) * SHIFT + x)
        else:
            hori.append(bisect_left(v_traces, x) * SHIFT + y)
    verti.sort()
    hori.sort()
    return _count(verti, m) + _count(hori, n)
