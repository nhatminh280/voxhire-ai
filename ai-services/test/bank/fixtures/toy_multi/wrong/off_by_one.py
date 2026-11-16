# kind: off_by_one
def solution(a: list[int]) -> int:
    return a.index(max(a)) + 1
