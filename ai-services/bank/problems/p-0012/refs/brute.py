# brute: try all 2^n front/back push choices, build the deque, count strict inversions by O(n^2) pairs, take the min
from collections import deque
from itertools import product


def solution(stamps: list[int]) -> int:
    n = len(stamps)
    best = None
    for choice in product((0, 1), repeat=n):
        d = deque()
        for x, c in zip(stamps, choice):
            if c == 0:
                d.appendleft(x)
            else:
                d.append(x)
        seq = list(d)
        inv = 0
        for i in range(n):
            for j in range(i + 1, n):
                if seq[i] > seq[j]:
                    inv += 1
        if best is None or inv < best:
            best = inv
    return best
