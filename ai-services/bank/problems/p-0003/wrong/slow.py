# kind: slow
def solution(a: list[int]) -> int:
    # Correct but O(n * max(a)): for every element, every MEX state is visited (no use of the fact that only the states
    # m = x - 1, x, x + 1 can change).
    # A[m]: smooth sequences with MEX m whose elements are exactly 0..m-1 (A[0] = 1 is the empty sequence).
    # B[m]: smooth sequences with MEX m that also contain m + 1 (their elements are 0..m-1 and m + 1).
    MOD = 998244353
    size = max(a) + 3
    A = [0] * size
    B = [0] * size
    A[0] = 1
    for x in a:
        nA = A[:]  # sequences that do not take this element
        nB = B[:]
        for m in range(size - 1):
            ca = A[m]
            cb = B[m]
            if ca:
                if x == m:  # MEX m -> m + 1, |x - (m + 1)| = 1
                    nA[m + 1] = (nA[m + 1] + ca) % MOD
                elif x == m - 1:  # MEX stays m, |x - m| = 1
                    nA[m] = (nA[m] + ca) % MOD
                elif x == m + 1:  # MEX stays m, m + 1 is now present
                    nB[m] = (nB[m] + ca) % MOD
            if cb:
                if x == m - 1 or x == m + 1:  # MEX stays m (x == m would jump the MEX to m + 2)
                    nB[m] = (nB[m] + cb) % MOD
        A, B = nA, nB
    return (sum(A) + sum(B) - 1) % MOD
