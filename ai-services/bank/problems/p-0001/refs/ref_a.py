# converted from solutions/correct/019.py
from collections import Counter


def solution(weights: list[int]) -> int:
    n = len(weights)
    s = sum(weights)
    if s * 2 % n != 0:
        return 0
    ave = s * 2 // n
    d = dict(Counter(weights))
    ans = 0
    for key in d:
        if d.get(ave - key) is None:
            continue
        if ave - key == key:
            ans += d[key] * (d[key] - 1)
        else:
            ans += d[key] * d[ave - key]
    return ans // 2
