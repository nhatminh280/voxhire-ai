# brute: enumerate all 3^n colorings (none/red/green), keep those with distinct letters per color and equal counts, return max red count
from itertools import product


def solution(flowers: str) -> int:
    n = len(flowers)
    best = 0
    for colors in product((0, 1, 2), repeat=n):  # 0 = unpainted, 1 = red, 2 = green
        red = [flowers[i] for i in range(n) if colors[i] == 1]
        green = [flowers[i] for i in range(n) if colors[i] == 2]
        if len(set(red)) != len(red):
            continue
        if len(set(green)) != len(green):
            continue
        if len(red) != len(green):
            continue
        best = max(best, len(red))
    return best
