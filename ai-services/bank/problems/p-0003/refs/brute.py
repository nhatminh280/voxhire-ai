# Brute force: enumerate every non-empty index set (bitmask over positions, taken in
# increasing index order), build the subsequence, and check the definition literally:
# for each prefix x_1..x_i compute MEX from scratch and require |x_i - MEX| <= 1.
# Distinct index sets are counted separately; modulus applied only to the final count.


def _mex(values):
    s = set(values)
    m = 0
    while m in s:
        m += 1
    return m


def _is_mex_correct(seq):
    for i in range(len(seq)):
        if abs(seq[i] - _mex(seq[: i + 1])) > 1:
            return False
    return True


def solution(a: list[int]) -> int:
    n = len(a)
    count = 0
    for mask in range(1, 1 << n):
        seq = [a[i] for i in range(n) if (mask >> i) & 1]
        if _is_mex_correct(seq):
            count += 1
    return count % 998244353
