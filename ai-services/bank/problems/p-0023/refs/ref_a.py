# converted from solutions/correct/018.py
def solution(panel: list[str], min_arm: int) -> bool:
    # Same algorithm as the human solution: for every lit cell taken as a tip, count the levels c (tip included) on which
    # both diagonal cells are lit; if the arm length c - 1 is at least min_arm, mark every cell of that maximal chevron.
    # The panel is achievable iff every lit cell ends up marked.
    b = panel
    n = len(b)
    m = len(b[0])
    k = min_arm
    vis = [[False] * m for _ in range(n)]
    for i in range(n):
        for j in range(m):
            if b[i][j] == "#":
                c = 0
                while (i - c) >= 0 and (j - c) >= 0 and (j + c) < m:
                    if b[i - c][j - c] == "#" and b[i - c][j + c] == "#":
                        c += 1
                    else:
                        break
                if c >= k + 1:
                    c = 0
                    while (i - c) >= 0 and (j - c) >= 0 and (j + c) < m:
                        if b[i - c][j - c] == "#" and b[i - c][j + c] == "#":
                            vis[i - c][j - c] = True
                            vis[i - c][j + c] = True
                            c += 1
                        else:
                            break
    for i in range(n):
        for j in range(m):
            if not vis[i][j] and b[i][j] == "#":
                return False
    return True
