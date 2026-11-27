# kind: slow
def solution(clips: list[int], segments: int) -> bool:
    # Correct but O(n^2): the rank of every clip is found by counting, over the whole list, the clips with a smaller
    # timestamp (no sorting, no hash map). A new piece starts wherever the rank does not go up by exactly one.
    n = len(clips)
    rank = [0] * n
    for i in range(n):
        x = clips[i]
        r = 0
        for y in clips:
            if y < x:
                r += 1
        rank[i] = r
    pieces = 1
    for i in range(1, n):
        if rank[i] != rank[i - 1] + 1:
            pieces += 1
    return pieces <= segments
