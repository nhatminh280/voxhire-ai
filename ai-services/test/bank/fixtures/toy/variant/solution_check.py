def solution(a: list[int]) -> int:
    best = a[0]
    prefix = 0
    lowest = 0
    for x in a:
        prefix += x
        best = max(best, prefix - lowest)
        lowest = min(lowest, prefix)
    return best
