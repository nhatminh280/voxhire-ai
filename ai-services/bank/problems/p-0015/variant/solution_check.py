def solution(n, broken_claims, healthy_claims):
    # x[i] = 1 if sensor i is broken.
    # "a says b broken"  -> x[b] != x[a]; "a says b healthy" -> x[b] == x[a].
    parent = list(range(n + 1))
    par = [0] * (n + 1)  # parity of node relative to its parent
    size = [1] * (n + 1)

    def find(v):
        path = []
        while parent[v] != v:
            path.append(v)
            v = parent[v]
        root = v
        # compress: accumulate parity from the top of the path down
        acc = 0
        for u in reversed(path):
            acc ^= par[u]
            par[u] = acc
            parent[u] = root
        return root

    for claims, d in ((broken_claims, 1), (healthy_claims, 0)):
        for a, b in claims:
            ra = find(a)
            rb = find(b)
            pa = par[a] if a != ra else 0
            pb = par[b] if b != rb else 0
            if ra == rb:
                if (pa ^ pb) != d:
                    return -1
            else:
                if size[ra] < size[rb]:
                    ra, rb = rb, ra
                    pa, pb = pb, pa
                parent[rb] = ra
                par[rb] = pa ^ pb ^ d
                size[ra] += size[rb]

    ones = [0] * (n + 1)
    for v in range(1, n + 1):
        r = find(v)
        if v != r and par[v]:
            ones[r] += 1
    total = 0
    for v in range(1, n + 1):
        if parent[v] == v:
            total += max(ones[v], size[v] - ones[v])
    return total
