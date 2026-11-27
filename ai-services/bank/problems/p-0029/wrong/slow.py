# kind: slow
# Correct but O(n^2): same greedy as the reference (lower the smallest setpoint, then copy it onto the largest ones),
# but for every number of copies the sum of the untouched setpoints is recomputed from scratch (no prefix sums).
def solution(setpoints: list[int], cap: int) -> int:
    b = sorted(setpoints)
    n = len(b)
    low = b[0]
    best = None
    for copies in range(n):
        kept = 0
        for j in range(1, n - copies):
            kept += b[j]
        group = copies + 1  # the minimum itself plus the overwritten rooms
        x = (cap - kept) // group
        cost = copies + (low - x if x < low else 0)
        if best is None or cost < best:
            best = cost
    return best
