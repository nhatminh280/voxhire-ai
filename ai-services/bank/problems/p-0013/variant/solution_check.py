def solution(events: list[int], need: int) -> int:
    gaps = [events[i + 1] - events[i] for i in range(len(events) - 1)]

    def lit(d):
        return d + sum(g if g < d else d for g in gaps)

    lo, hi = 1, need
    while lo < hi:
        mid = (lo + hi) // 2
        if lit(mid) >= need:
            hi = mid
        else:
            lo = mid + 1
    return lo
