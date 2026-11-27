from itertools import accumulate, permutations


def solution(ribbon, orders):
    # A string with no palindromic substring of length >= 2 has all windows of
    # three consecutive letters distinct, i.e. it is a periodic repetition of a
    # permutation of "abc". Cost = min mismatches over the 6 permutations.
    n = len(ribbon)
    prefs = []
    for perm in permutations("abc"):
        mism = [1 if ribbon[i] != perm[i % 3] else 0 for i in range(n)]
        prefs.append([0] + list(accumulate(mism)))
    res = []
    for l, r in orders:
        lo = l - 1
        best = n + 1
        for p in prefs:
            v = p[r] - p[lo]
            if v < best:
                best = v
        res.append(best)
    return res
