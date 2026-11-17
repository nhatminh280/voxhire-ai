# converted from solutions/correct/033.py
from collections import Counter


def solution(rooms: list[int], slots: list[int]) -> int:
    n = len(rooms)
    A = list(zip(rooms, slots))

    C1 = Counter()
    C2 = Counter()

    for x, y in A:
        C1[x] += 1
        C2[y] += 1

    ANS = 0

    for a, b in A:
        ANS += (C1[a] - 1) * (C2[b] - 1)

    return n * (n - 1) * (n - 2) // 6 - ANS
