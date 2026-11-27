# converted from solutions/correct/002.py
INF = float("inf")


def solution(events: list[int], need: int) -> int:
    # Binary search on the timer length d over (ng, ok]: d = need always suffices, d = 0 never does.
    # lit(d) = sum over consecutive detections of min(gap, d), plus d for the last detection (sentinel INF).
    n = len(events)
    a = events + [INF]
    ng, ok = 0, need
    while ok - ng > 1:
        mid = (ok + ng) >> 1
        s = 0
        for i in range(n):
            if a[i + 1] - a[i] > mid:
                s += mid
            else:
                s += a[i + 1] - a[i]
        if s >= need:
            ok = mid
        else:
            ng = mid
    return ok
