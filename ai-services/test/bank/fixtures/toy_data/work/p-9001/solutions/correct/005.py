import sys
from itertools import accumulate

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    ends_here = list(accumulate(a[1:], lambda cur, x: max(x, cur + x), initial=a[0]))
    print(max(ends_here))
