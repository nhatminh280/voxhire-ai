import sys

it = iter(sys.stdin.read().split())
for _ in range(int(next(it))):
    n = int(next(it))
    prefix = 0
    lowest = 0
    best = None
    for _ in range(n):
        prefix += int(next(it))
        cand = prefix - lowest
        best = cand if best is None else max(best, cand)
        lowest = min(lowest, prefix)
    print(best)
