# kind: overflow
def solution(a: list[int]) -> int:
    best = cur = a[0]
    for x in a[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    return ((best + 2**31) % 2**32) - 2**31
