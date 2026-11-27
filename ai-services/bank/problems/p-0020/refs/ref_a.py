# converted from solutions/correct/020.py
def solution(arrivals: str, manifest: str) -> bool:
    s = arrivals
    t = manifest
    n, m = len(s), len(t)
    i, j = n - 1, m - 1
    while i >= 0 and j >= 0:
        if s[i] == t[j]:
            i = i - 1
            j = j - 1
        else:
            i = i - 2
    return j < 0
