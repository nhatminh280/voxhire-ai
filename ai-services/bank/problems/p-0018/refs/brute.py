# brute: attractor fixpoint over cells - repeat: a cell wins if some command makes every possible robot outcome a winning cell
def solution(layout: list[str]) -> list[str]:
    n = len(layout)
    m = len(layout[0]) if n else 0
    dirs = [(0, 1), (1, 0), (0, -1), (-1, 0)]

    def free(i, j):
        return 0 <= i < n and 0 <= j < m and layout[i][j] != '#'

    win = set()
    for i in range(n):
        for j in range(m):
            if layout[i][j] == 'C':
                win.add((i, j))

    changed = True
    while changed:
        changed = False
        for i in range(n):
            for j in range(m):
                if layout[i][j] != '.' or (i, j) in win:
                    continue
                for cmd in range(4):
                    # all outcomes the robot may choose under command `cmd`
                    outcomes = []
                    for d in range(4):
                        if d == cmd:
                            continue
                        ni, nj = i + dirs[d][0], j + dirs[d][1]
                        if free(ni, nj):
                            outcomes.append((ni, nj))
                    if not outcomes:
                        outcomes = [(i, j)]  # robot stays put
                    if all(o in win for o in outcomes):
                        win.add((i, j))
                        changed = True
                        break

    res = []
    for i in range(n):
        row = []
        for j in range(m):
            ch = layout[i][j]
            if ch == '.' and (i, j) in win:
                row.append('*')
            else:
                row.append(ch)
        res.append(''.join(row))
    return res
