def solution(a: list[int]) -> int:
    M = 998244353
    n = len(a)
    # dp0[m]: picks whose picked set is exactly {0..m-1} (mex m); dp0[0] = 1 is the empty pick.
    # dp1[m]: picks whose picked set is {0..m-1} plus value m+1 (mex stuck at m).
    dp0 = [0] * (n + 3)
    dp1 = [0] * (n + 3)
    dp0[0] = 1
    for v in a:
        d0v = dp0[v]
        dp0[v + 1] = (2 * dp0[v + 1] + d0v) % M
        dp1[v + 1] = (2 * dp1[v + 1]) % M
        if v:
            dp1[v - 1] = (2 * dp1[v - 1] + dp0[v - 1]) % M
    return (sum(dp0) + sum(dp1) - 1) % M
