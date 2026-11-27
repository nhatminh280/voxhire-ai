# kind: edge
def solution(a: list[int]) -> int:
    best = 1 if len(a) > 1 else 0
    for i in range(1, len(a)):
        if a[i] > a[best]:
            best = i
    return best
