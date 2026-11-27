def solution(n, links, events):
    # A tower survives the drill iff it has no higher-ranked neighbour
    # (processing towers in increasing rank: a tower with any remaining link is removed;
    # its remaining links are exactly those to higher towers).
    cnt = [0] * (n + 1)   # number of higher-ranked neighbours
    with_higher = 0
    for a, b in links:
        lo = a if a < b else b
        if cnt[lo] == 0:
            with_higher += 1
        cnt[lo] += 1
    res = []
    for e in events:
        t = e[0]
        if t == 3:
            res.append(n - with_higher)
        else:
            a, b = e[1], e[2]
            lo = a if a < b else b
            if t == 1:
                if cnt[lo] == 0:
                    with_higher += 1
                cnt[lo] += 1
            else:
                cnt[lo] -= 1
                if cnt[lo] == 0:
                    with_higher -= 1
    return res
