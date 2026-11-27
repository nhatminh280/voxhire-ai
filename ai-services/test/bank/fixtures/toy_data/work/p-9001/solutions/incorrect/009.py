import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    if n == 1:
        print(a[0])
    else:
        cur = best = a[0] + a[1]
        for j in range(2, n):
            cur = max(a[j - 1] + a[j], cur + a[j])
            best = max(best, cur)
        print(best)
