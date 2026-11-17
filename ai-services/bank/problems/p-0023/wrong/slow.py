# kind: slow
def solution(panel: list[str], min_arm: int) -> bool:
    # Correct but exponential: list every chevron (tip, arm length >= min_arm) that fits on the panel and lies only on lit
    # cells, then try every subset of them in increasing bitmask order (empty set first) and check whether their union is
    # exactly the set of lit cells. Cells are bits of one integer (cell (r, c) -> bit r * m + c).
    n, m = len(panel), len(panel[0])
    target = 0
    for r in range(n):
        for c in range(m):
            if panel[r][c] == "#":
                target |= 1 << (r * m + c)
    chevrons = []
    for r in range(n):
        for c in range(m):
            for d in range(min_arm, min(r, c, m - 1 - c) + 1):
                mask = 1 << (r * m + c)
                for h in range(1, d + 1):
                    mask |= 1 << ((r - h) * m + c - h)
                    mask |= 1 << ((r - h) * m + c + h)
                if mask & ~target == 0:
                    chevrons.append(mask)
    total = len(chevrons)
    subset = 0
    while subset < (1 << total):
        union = 0
        for t in range(total):
            if subset >> t & 1:
                union |= chevrons[t]
        if union == target:
            return True
        subset += 1
    return False
