# kind: slow
def solution(north: list[int], south: list[int]) -> int:
    # Correct but O(m^2): for every crossing planter k of the harvester, the fruit left on each side is summed again from
    # scratch (no prefix sums / running totals).
    m = len(north)
    best = None
    for k in range(m):
        left_north = 0  # north planters east of k
        for j in range(k + 1, m):
            left_north += north[j]
        left_south = 0  # south planters west of k
        for j in range(k):
            left_south += south[j]
        gleaner = max(left_north, left_south)
        if best is None or gleaner < best:
            best = gleaner
    return best
