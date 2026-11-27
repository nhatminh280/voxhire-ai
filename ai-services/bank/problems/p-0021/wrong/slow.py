# kind: slow
def solution(scores: list[list[int]]) -> int:
    # correct, but tries every candidate answer one by one (ascending) instead of binary searching:
    # O(D * m * n) with D distinct values, i.e. up to O((m*n)^2)
    n = len(scores[0])

    def feasible(x: int) -> bool:
        covered = [False] * n
        double = False
        for row in scores:
            cnt = 0
            for j in range(n):
                if row[j] >= x:
                    covered[j] = True
                    cnt += 1
            if cnt >= 2:
                double = True
        return double and all(covered)

    values = sorted({v for row in scores for v in row})
    best = values[0]
    for x in values:
        if feasible(x):
            best = x
        else:
            break
    return best
