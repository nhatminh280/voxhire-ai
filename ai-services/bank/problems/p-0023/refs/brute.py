# brute: enumerate every in-field tick (any center, any size d>=k) and every subset of the all-black ones; YES iff some subset's union equals the black set
from itertools import combinations


def solution(panel: list[str], min_arm: int) -> bool:
    n = len(panel)
    m = len(panel[0]) if n else 0
    black = {(r, c) for r in range(n) for c in range(m) if panel[r][c] == '#'}

    # All ticks that fit inside the field: center (i, j), size d >= k,
    # cells (i - h, j - h) and (i - h, j + h) for h = 0..d.
    candidates = []
    for i in range(n):
        for j in range(m):
            for d in range(min_arm, n + m + 1):
                cells = set()
                inside = True
                for h in range(d + 1):
                    for cc in (j - h, j + h):
                        if not (0 <= i - h < n and 0 <= cc < m):
                            inside = False
                        else:
                            cells.add((i - h, cc))
                if not inside:
                    continue
                # A tick that paints a white cell can never be part of a valid drawing.
                if cells <= black:
                    candidates.append(frozenset(cells))

    # Try every subset (zero ticks allowed); for larger candidate lists the union of all
    # candidates is the maximal subset (painting is monotone), so checking it is equivalent.
    if len(candidates) <= 16:
        for size in range(len(candidates) + 1):
            for combo in combinations(candidates, size):
                painted = set()
                for t in combo:
                    painted |= t
                if painted == black:
                    return True
        return False
    painted = set()
    for t in candidates:
        painted |= t
    return painted == black
