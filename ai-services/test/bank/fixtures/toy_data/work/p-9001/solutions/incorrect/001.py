import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    best = cur = 0
    for x in a:
        cur = max(0, cur + x)
        best = max(best, cur)
    print(best)
