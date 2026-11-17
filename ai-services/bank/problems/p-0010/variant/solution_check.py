from collections import deque


def solution(left, right):
    rows = (left, right)
    n = len(left)
    if rows[0][0] != '0' or rows[1][n - 1] != '0':
        return False
    seen = [[False] * n for _ in range(2)]
    seen[0][0] = True
    dq = deque([(0, 0)])
    while dq:
        r, i = dq.popleft()
        if r == 1 and i == n - 1:
            return True
        for nr in (0, 1):
            for j in (i - 1, i, i + 1):
                if 0 <= j < n and (nr, j) != (r, i) and not seen[nr][j] and rows[nr][j] == '0':
                    seen[nr][j] = True
                    dq.append((nr, j))
    return False
