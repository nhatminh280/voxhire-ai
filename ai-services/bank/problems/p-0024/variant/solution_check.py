from bisect import bisect_left


def solution(v_traces, h_traces, probes):
    vs = set(v_traces)
    hs = set(h_traces)
    M = 1000001
    # vertical-only probes: x in V, y not in H -> band by y among H, key by x
    vband = {}
    vkey = {}
    # horizontal-only probes: y in H, x not in V -> band by x among V, key by y
    hband = {}
    hkey = {}
    for x, y in probes:
        inv = x in vs
        inh = y in hs
        if inv and not inh:
            b = bisect_left(h_traces, y)
            vband[b] = vband.get(b, 0) + 1
            k = b * M + x
            vkey[k] = vkey.get(k, 0) + 1
        elif inh and not inv:
            b = bisect_left(v_traces, x)
            hband[b] = hband.get(b, 0) + 1
            k = b * M + y
            hkey[k] = hkey.get(k, 0) + 1
    total = 0
    for c in vband.values():
        total += c * (c - 1) // 2
    for c in vkey.values():
        total -= c * (c - 1) // 2
    for c in hband.values():
        total += c * (c - 1) // 2
    for c in hkey.values():
        total -= c * (c - 1) // 2
    return total
