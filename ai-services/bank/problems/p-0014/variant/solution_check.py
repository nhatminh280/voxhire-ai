def solution(days, kinds):
    # 'L' episodes live in prefixes [1, d], 'E' episodes in suffixes [d, n].
    # EDF: all L jobs are released at day 1, so they take days 1..k in order of
    # deadline; E jobs (deadline n) fill days k+1..n in order of release.
    ls = sorted(d for d, c in zip(days, kinds) if c == 'L')
    es = sorted(d for d, c in zip(days, kinds) if c != 'L')
    k = len(ls)
    for j, d in enumerate(ls, 1):
        if d < j:
            return False
    for j, d in enumerate(es, 1):
        if d > k + j:
            return False
    return True
