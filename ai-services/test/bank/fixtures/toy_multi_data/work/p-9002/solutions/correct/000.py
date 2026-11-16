import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    best = 0
    for i in range(1, n):
        if a[i] > a[best]:
            best = i
    print(best)
