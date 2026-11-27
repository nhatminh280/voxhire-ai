def solution(lanterns: str) -> int:
    s = lanterns
    n = len(s)
    # first mismatch between mirrored positions
    k = 0
    while k < n - 1 - k and s[k] == s[n - 1 - k]:
        k += 1
    if k >= n - 1 - k:
        return 0
    # the colour to take down must be one of the two mismatching letters
    best = -1
    for c in {s[k], s[n - 1 - k]}:
        i, j = k, n - 1 - k
        cnt = 0
        ok = True
        while i < j:
            a, b = s[i], s[j]
            if a == b:
                i += 1
                j -= 1
            elif a == c:
                i += 1
                cnt += 1
            elif b == c:
                j -= 1
                cnt += 1
            else:
                ok = False
                break
        if ok and (best == -1 or cnt < best):
            best = cnt
    return best
