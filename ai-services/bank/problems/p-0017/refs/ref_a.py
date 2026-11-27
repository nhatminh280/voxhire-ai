# converted from solutions/correct/006.py
def solution(n: int, links: list[list[int]], events: list[list[int]]) -> list[int]:
    # ar[u] = number of current links from tower u to a tower with a larger label;
    # ans = number of towers u with ar[u] == 0
    ar = [0] * (n + 1)
    ans = n
    for a, b in links:
        u = min(a, b)
        if ar[u] == 0:
            ans -= 1
        ar[u] += 1
    out = []
    for ev in events:
        kind = ev[0]
        if kind == 1:
            u = min(ev[1], ev[2])
            if ar[u] == 0:
                ans -= 1
            ar[u] += 1
        elif kind == 2:
            u = min(ev[1], ev[2])
            ar[u] -= 1
            if ar[u] == 0:
                ans += 1
        else:
            out.append(ans)
    return out
