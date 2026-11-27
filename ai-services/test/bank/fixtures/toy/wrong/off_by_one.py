# kind: off_by_one
def solution(a: list[int]) -> int:
    xs = a[:-1] if len(a) > 1 else a
    best = cur = xs[0]
    for x in xs[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    return best
