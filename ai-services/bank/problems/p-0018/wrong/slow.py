# kind: slow
def solution(layout: list[str]) -> list[str]:
    # fixed-point iteration: sweep the whole floor again and again, marking every free tile that touches a safe tile
    # and has at most one unresolved free neighbour, until a sweep changes nothing. O((n*m)^2) on long chains.
    n = len(layout)
    m = len(layout[0])
    a = [list(row) for row in layout]
    changed = True
    while changed:
        changed = False
        for i in range(n):
            for j in range(m):
                if a[i][j] != '.':
                    continue
                free = safe = 0
                for x, y in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                    if 0 <= x < n and 0 <= y < m:
                        ch = a[x][y]
                        if ch == '.':
                            free += 1
                        elif ch != '#':
                            safe += 1
                if safe and free <= 1:
                    a[i][j] = '*'
                    changed = True
    return [''.join(row) for row in a]
