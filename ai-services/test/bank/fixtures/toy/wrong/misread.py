# kind: misread
def solution(a: list[int]) -> int:
    if len(a) == 1:
        return a[0]
    cur = best = a[0] + a[1]
    for j in range(2, len(a)):
        cur = max(a[j - 1] + a[j], cur + a[j])
        best = max(best, cur)
    return best
