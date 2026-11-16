# kind: slow
def solution(a: list[int]) -> int:
    n = len(a)
    return max(sum(a[i:j]) for i in range(n) for j in range(i + 1, n + 1))
