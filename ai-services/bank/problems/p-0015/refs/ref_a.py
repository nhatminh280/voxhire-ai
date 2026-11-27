# converted from solutions/correct/013.py
def solution(n: int, broken_claims: list[list[int]], healthy_claims: list[list[int]]) -> int:
    # Same algorithm as the human solution: every comment "u v c" is an undirected edge of weight w (1 = "imposter",
    # 0 = "crewmate"); an iterative BFS gives each vertex val[v] = val[u] ^ w, counts both sides of the component and
    # stops with -1 on the first conflicting edge. The comment word becomes the list the pair is in.
    g = [[] for _ in range(n + 1)]
    for u, v in healthy_claims:
        g[u].append((v, 0))
        g[v].append((u, 0))
    for u, v in broken_claims:
        g[u].append((v, 1))
        g[v].append((u, 1))
    val = [None] * (n + 1)
    r = 0
    for i in range(1, n + 1):
        if val[i] is None:
            q = [i]
            val[i] = 0
            k = 0
            c = [1, 0]
            while k < len(q):
                u = q[k]
                k += 1
                for v, w in g[u]:
                    if val[v] is None:
                        val[v] = val[u] ^ w
                        c[val[v]] += 1
                        q.append(v)
                    elif val[v] != val[u] ^ w:
                        return -1
            r += max(c)
    return r
