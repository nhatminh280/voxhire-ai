# kind: duplicates
def solution(a: list[int]) -> int:
    values = set(a)
    positives = sum(x for x in values if x > 0)
    return positives if positives else max(values)
