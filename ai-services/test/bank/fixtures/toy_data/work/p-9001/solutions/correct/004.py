import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
    dp = [0] * n
    dp[0] = a[0]
    for i in range(1, n):
        dp[i] = max(a[i], dp[i - 1] + a[i])
    print(max(dp))
