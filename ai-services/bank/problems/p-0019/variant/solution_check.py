def solution(clips: list[int], segments: int) -> bool:
    n = len(clips)
    order = sorted(range(n), key=clips.__getitem__)
    rank = [0] * n
    for r, i in enumerate(order):
        rank[i] = r
    breaks = 0
    for i in range(n - 1):
        if rank[i + 1] != rank[i] + 1:
            breaks += 1
    return segments >= breaks + 1
