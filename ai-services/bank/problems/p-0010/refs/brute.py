# brute: iterative BFS over all safe cells of the 2 x n grid with 8-neighbour moves from (0,0); answer = goal (1,n-1) reached
from collections import deque


def solution(left: str, right: str) -> bool:
    grid = [left, right]
    n = len(left)
    if grid[0][0] != '0':
        return False
    seen = {(0, 0)}
    q = deque([(0, 0)])
    while q:
        r, c = q.popleft()
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = r + dr, c + dc
                if 0 <= nr < 2 and 0 <= nc < n and grid[nr][nc] == '0' and (nr, nc) not in seen:
                    seen.add((nr, nc))
                    q.append((nr, nc))
    return (1, n - 1) in seen
