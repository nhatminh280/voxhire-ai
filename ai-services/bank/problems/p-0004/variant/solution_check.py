from collections import Counter


def solution(flowers):
    # Each variety can supply at most one flower to each bouquet -> min(count, 2) usable flowers.
    usable = sum(min(c, 2) for c in Counter(flowers).values())
    return usable // 2
