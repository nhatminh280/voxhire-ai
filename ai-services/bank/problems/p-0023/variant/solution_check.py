def solution(panel, min_arm):
    n = len(panel)
    m = len(panel[0]) if n else 0
    covered = [[False] * m for _ in range(n)]
    for r in range(n):
        for c in range(m):
            if panel[r][c] != '#':
                continue
            d = 0
            h = 1
            while (r - h >= 0 and c - h >= 0 and c + h < m
                   and panel[r - h][c - h] == '#' and panel[r - h][c + h] == '#'):
                d = h
                h += 1
            if d >= min_arm:
                covered[r][c] = True
                for h in range(1, d + 1):
                    covered[r - h][c - h] = True
                    covered[r - h][c + h] = True
    for r in range(n):
        for c in range(m):
            if panel[r][c] == '#' and not covered[r][c]:
                return False
    return True
