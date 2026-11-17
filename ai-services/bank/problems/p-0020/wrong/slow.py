# kind: slow
def solution(arrivals: str, manifest: str) -> bool:
    # correct but O(n * m): dynamic programming over (manifest prefix, position of its last kept crate).
    # The crates that stay in the truck are positions p1 < ... < pm with arrivals[pk] == manifest[k];
    # everything between two kept crates, and everything after the last one, must cancel out exactly
    # (load / recall pairs), so those gaps must have even length; anything before p1 can be recalled away.
    s, t = arrivals, manifest
    n, m = len(s), len(t)
    prev = [s[i] == t[0] for i in range(n)]  # prev[i]: manifest[:1] kept with its last crate at i
    for k in range(1, m):
        c = t[k]
        cur = [False] * n
        seen = [False, False]  # seen[p]: some earlier i' with prev[i'] and i' % 2 == p
        for i in range(n):
            if s[i] == c and seen[(i - 1) % 2]:
                cur[i] = True
            if prev[i]:
                seen[i % 2] = True
        prev = cur
    for i in range(n):
        if prev[i] and (n - 1 - i) % 2 == 0:
            return True
    return False
