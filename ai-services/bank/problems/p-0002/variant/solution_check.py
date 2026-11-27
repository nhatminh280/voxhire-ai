def solution(bundles):
    best = 0
    for ch in "abcde":
        vals = sorted((2 * s.count(ch) - len(s) for s in bundles), reverse=True)
        total = 0
        k = 0
        for v in vals:
            total += v
            if total <= 0:
                break
            k += 1
        if k > best:
            best = k
    return best
