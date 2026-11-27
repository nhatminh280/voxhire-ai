# kind: slow
def solution(n: int, links: list[list[int]], events: list[list[int]]) -> list[int]:
    # correct but O(q * (n + m)): keep the full adjacency and, at every drill, rescan every tower
    # to count the towers none of whose current neighbours has a larger label
    adj = [set() for _ in range(n + 1)]
    for a, b in links:
        adj[a].add(b)
        adj[b].add(a)
    out = []
    for ev in events:
        if ev[0] == 1:
            adj[ev[1]].add(ev[2])
            adj[ev[2]].add(ev[1])
        elif ev[0] == 2:
            adj[ev[1]].discard(ev[2])
            adj[ev[2]].discard(ev[1])
        else:
            alive = 0
            for u in range(1, n + 1):
                safe = True
                for v in adj[u]:
                    if v > u:
                        safe = False
                        break
                if safe:
                    alive += 1
            out.append(alive)
    return out
