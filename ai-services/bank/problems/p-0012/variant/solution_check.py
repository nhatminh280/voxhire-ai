def solution(stamps):
    # Each clip j (j >= 1) is placed independently: front costs #earlier clips strictly smaller,
    # back costs #earlier clips strictly larger; the total is the sum of the per-clip minima.
    n = len(stamps)
    vals = sorted(set(stamps))
    rank = {v: i + 1 for i, v in enumerate(vals)}
    m = len(vals)
    tree = [0] * (m + 1)
    eq = [0] * (m + 1)
    total = 0
    for i, x in enumerate(stamps):
        r = rank[x]
        k = r - 1
        less = 0
        while k:
            less += tree[k]
            k &= k - 1
        greater = i - less - eq[r]
        total += less if less < greater else greater
        eq[r] += 1
        k = r
        while k <= m:
            tree[k] += 1
            k += k & -k
    return total
