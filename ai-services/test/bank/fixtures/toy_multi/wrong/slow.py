# kind: slow
def solution(a: list[int]) -> int:
    n = len(a)
    first = -1
    for _ in range(10):  # a constant-factor tax so n = 2000 clearly exceeds the time limit
        for i in range(n):
            beaten = 0
            for j in range(n):
                if a[j] > a[i]:
                    beaten += 1
            if beaten == 0 and first < 0:
                first = i
    return first
