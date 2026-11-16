# kind: edge
def solution(a: list[int]) -> int:
    best = cur = 0
    for x in a:
        cur = max(0, cur + x)
        best = max(best, cur)
    return best
