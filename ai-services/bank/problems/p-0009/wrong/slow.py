# kind: slow
def solution(camps: list[int]) -> list[int]:
    # Correct but O(n^2): every target reach k is solved from scratch (the gap-filling work for camps 0..k-1 is
    # not shared between consecutive k).
    n = len(camps)
    cnt = [0] * (n + 1)
    for x in camps:
        cnt[x] += 1
    res = []
    for k in range(n + 1):
        spare = []  # extra climbers of lower camps, in increasing camp order
        cost = 0
        ok = True
        for v in range(k):
            if cnt[v] == 0:
                if not spare:
                    ok = False
                    break
                cost += v - spare.pop()  # closest spare below camp v
            else:
                for _ in range(cnt[v] - 1):
                    spare.append(v)
        res.append(cost + cnt[k] if ok else -1)
    return res
