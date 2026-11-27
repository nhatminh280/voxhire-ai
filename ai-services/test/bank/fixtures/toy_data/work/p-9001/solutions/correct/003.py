import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = list(map(int, data[pos + 1 : pos + 1 + n]))
    pos += 1 + n
    print(max(sum(a[i:j]) for i in range(n) for j in range(i + 1, n + 1)))
