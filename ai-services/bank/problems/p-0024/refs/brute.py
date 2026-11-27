# brute: build the street graph (all line crossings + probe points, edges between consecutive nodes on each line), Dijkstra from every probe, count pairs with dist > Manhattan
import heapq


def solution(v_traces: list[int], h_traces: list[int], probes: list[list[int]]) -> int:
    vset = set(v_traces)
    hset = set(h_traces)
    nodes = set()
    for x in v_traces:
        for y in h_traces:
            nodes.add((x, y))
    for x, y in probes:
        nodes.add((x, y))

    # group nodes by the lines they lie on
    on_v = {x: [] for x in v_traces}
    on_h = {y: [] for y in h_traces}
    for (x, y) in nodes:
        if x in vset:
            on_v[x].append((x, y))
        if y in hset:
            on_h[y].append((x, y))

    adj = {p: [] for p in nodes}
    for x, pts in on_v.items():
        pts.sort(key=lambda p: p[1])
        for a, b in zip(pts, pts[1:]):
            w = b[1] - a[1]
            adj[a].append((b, w))
            adj[b].append((a, w))
    for y, pts in on_h.items():
        pts.sort(key=lambda p: p[0])
        for a, b in zip(pts, pts[1:]):
            w = b[0] - a[0]
            adj[a].append((b, w))
            adj[b].append((a, w))

    def dijkstra(src):
        dist = {src: 0}
        pq = [(0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u]:
                continue
            for v, w in adj[u]:
                nd = d + w
                if v not in dist or nd < dist[v]:
                    dist[v] = nd
                    heapq.heappush(pq, (nd, v))
        return dist

    pts = [tuple(p) for p in probes]
    count = 0
    for i in range(len(pts)):
        dist = dijkstra(pts[i])
        for j in range(i + 1, len(pts)):
            a, b = pts[i], pts[j]
            manh = abs(a[0] - b[0]) + abs(a[1] - b[1])
            if dist[b] > manh:
                count += 1
    return count
