def solution(layout):
    n = len(layout)
    m = len(layout[0])
    W = m + 1  # one sentinel column shared as left/right padding
    pad = '#' * W
    # row i starts at W + i*W; every row is followed by a '#'
    flat = pad + '#'.join(layout) + '#' + pad
    L = len(flat)
    p = bytearray([0 if c == '#' else 1 for c in flat])
    NEG = -1000000000
    cnt = [NEG] * L
    lo = W
    hi = L - W
    seg = zip(p[lo:hi], p[lo - 1:hi - 1], p[lo + 1:hi + 1], p[0:hi - W], p[2 * W:L])
    cnt[lo:hi] = [(b + c + d + e) if a else NEG for a, b, c, d, e in seg]
    cpos = flat.index('C')
    cnt[cpos] = NEG
    queue = [cpos]
    # A tile is brought home iff, once at most one passable neighbour is not
    # yet winning, it can veto that one (needs another neighbour to go to).
    for w in queue:
        v = w - 1
        c = cnt[v] - 1
        cnt[v] = c
        if 0 <= c <= 1:
            cnt[v] = NEG
            queue.append(v)
        v = w + 1
        c = cnt[v] - 1
        cnt[v] = c
        if 0 <= c <= 1:
            cnt[v] = NEG
            queue.append(v)
        v = w - W
        c = cnt[v] - 1
        cnt[v] = c
        if 0 <= c <= 1:
            cnt[v] = NEG
            queue.append(v)
        v = w + W
        c = cnt[v] - 1
        cnt[v] = c
        if 0 <= c <= 1:
            cnt[v] = NEG
            queue.append(v)
    out = bytearray(flat, 'latin-1')
    star = 42
    for i in queue:
        if out[i] == 46:
            out[i] = star
    return [out[W + i * W: W + i * W + m].decode('latin-1') for i in range(n)]
