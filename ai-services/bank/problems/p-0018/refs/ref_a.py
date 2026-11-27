# converted from solutions/correct/038.py
from collections import deque


def solution(layout: list[str]) -> list[str]:
    n = len(layout)
    m = len(layout[0])
    a = [list(row) for row in layout]

    def chk(x, y):
        # a free tile next to a tile already known to be safe is safe iff at most one of its
        # free neighbours is still unresolved (veto that one; every other exit leads somewhere safe)
        if a[x][y] != '.':
            return False
        dg = 0
        if x + 1 < n and a[x + 1][y] == '.':
            dg += 1
        if x - 1 >= 0 and a[x - 1][y] == '.':
            dg += 1
        if y + 1 < m and a[x][y + 1] == '.':
            dg += 1
        if y - 1 >= 0 and a[x][y - 1] == '.':
            dg += 1
        if dg < 2:
            a[x][y] = '*'
        return dg < 2

    stk = deque()
    for i in range(n):
        j = layout[i].find('C')
        if j >= 0:
            stk.append((i, j))
            break
    while stk:
        x, y = stk.popleft()
        if x + 1 < n and chk(x + 1, y):
            stk.append((x + 1, y))
        if x - 1 >= 0 and chk(x - 1, y):
            stk.append((x - 1, y))
        if y + 1 < m and chk(x, y + 1):
            stk.append((x, y + 1))
        if y - 1 >= 0 and chk(x, y - 1):
            stk.append((x, y - 1))
    return [''.join(row) for row in a]
