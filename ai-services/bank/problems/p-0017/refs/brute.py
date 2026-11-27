# brute: keep the edge set; per query copy it and literally simulate rounds of simultaneous removal of vulnerable nodes
def solution(n: int, links: list[list[int]], events: list[list[int]]) -> list[int]:
    edges = set()
    for a, b in links:
        edges.add(frozenset((a, b)))
    out = []
    for ev in events:
        if ev[0] == 1:
            edges.add(frozenset((ev[1], ev[2])))
        elif ev[0] == 2:
            edges.discard(frozenset((ev[1], ev[2])))
        else:
            alive = set(range(1, n + 1))
            cur = set(edges)
            while True:
                vulnerable = []
                for x in alive:
                    nbrs = [y for e in cur if x in e for y in e if y != x]
                    if len(nbrs) >= 1 and all(y > x for y in nbrs):
                        vulnerable.append(x)
                if not vulnerable:
                    break
                for x in vulnerable:
                    alive.discard(x)
                cur = {e for e in cur if all(v in alive for v in e)}
            out.append(len(alive))
    return out
