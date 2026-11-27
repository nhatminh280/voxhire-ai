from collections import Counter


def solution(weights: list[int]) -> int:
    n = len(weights)
    total = sum(weights)
    # Removing i, j keeps the average k = total/n  <=>  w_i + w_j = 2*total/n.
    if (2 * total) % n:
        return 0
    target = 2 * total // n
    cnt = Counter(weights)
    result = 0
    for v, c in cnt.items():
        u = target - v
        if u < v:
            continue
        if u == v:
            result += c * (c - 1) // 2
        else:
            result += c * cnt.get(u, 0)
    return result
