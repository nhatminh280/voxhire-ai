# converted from solutions/correct/009.py
def solution(a: list[int]) -> int:
    mod2 = 998244353
    n = len(a)
    # dp1[m]: smooth sequences with MEX m whose elements are exactly 0..m-1 (dp1[0] = 1 is the empty sequence)
    # dp2[m]: smooth sequences with MEX m that also contain m + 1
    dp1, dp2 = [0] * (n + 2), [0] * (n + 2)
    dp1[0] = 1
    for i in a:
        dp1[i + 1] = (dp1[i + 1] * 2 + dp1[i]) % mod2
        if i > 0:
            dp2[i - 1] = (dp2[i - 1] * 2 + dp1[i - 1]) % mod2
        dp2[i + 1] = (dp2[i + 1] * 2) % mod2
    s = sum(dp1 + dp2) % mod2
    return (s - 1) % mod2
