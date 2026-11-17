# converted from solutions/correct/018.py
def solution(clips: list[int], segments: int) -> bool:
    # rank of every value in sorted order; a new piece starts wherever the next clip is not the next rank
    n = len(clips)
    s = sorted(clips)
    indexes = {s[i]: i for i in range(n)}
    prev = -2
    ans = 0
    for i in range(n):
        cur = indexes[clips[i]]
        if cur != prev + 1:
            ans += 1
        prev = cur
    return ans <= segments
