def solution(arrivals: str, manifest: str) -> bool:
    n = len(arrivals)
    k = len(manifest)
    if k > n:
        return False
    # p_j (position of manifest[j]) must have parity (n - k + j) % 2:
    # gaps between kept crates and after the last one must be balanced (even length).
    base = (n - k) & 1
    j = 0
    for i in range(n):
        if j < k and arrivals[i] == manifest[j] and ((i - base - j) & 1) == 0:
            j += 1
            if j == k:
                break
    return j == k
