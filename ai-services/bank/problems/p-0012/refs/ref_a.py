# converted from solutions/correct/022.py
def solution(stamps: list[int]) -> int:
    # Same algorithm as the source: compress the values to ranks 1..m, walk the clips in order and keep a Fenwick tree of the
    # ranks seen so far; each clip costs min(earlier strictly smaller, earlier strictly larger). Only change (speed): the second
    # prefix query of the source (`ttl - query(idx)`) is replaced by a per-rank counter `same`, since query(idx) = query(idx - 1)
    # + same[idx], and the Fenwick loops are inlined.
    values = sorted(set(stamps))
    rank = dict(zip(values, range(1, len(values) + 1)))
    m = len(values)
    bit = [0] * (m + 1)
    same = [0] * (m + 1)
    res = 0
    ttl = 0
    for idx in list(map(rank.__getitem__, stamps)):
        smaller = 0
        i = idx - 1
        while i:
            smaller += bit[i]
            i &= i - 1
        larger = ttl - smaller - same[idx]
        res += smaller if smaller < larger else larger
        same[idx] += 1
        ttl += 1
        while idx <= m:
            bit[idx] += 1
            idx += idx & -idx
    return res
