import sys
from functools import reduce

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    best, _cur = reduce(lambda s, x: (max(s[0], max(x, s[1] + x)), max(x, s[1] + x)), a[1:], (a[0], a[0]))
    print(best)
