# kind: slow
def solution(stamps: list[int]) -> int:
    # Correct but O(n^2): same greedy (each clip goes to the cheaper end), but the earlier clips that are strictly smaller /
    # strictly larger are counted by scanning the whole prefix for every clip instead of using a Fenwick tree.
    res = 0
    for i, x in enumerate(stamps):
        smaller = larger = 0
        for j in range(i):
            y = stamps[j]
            if y < x:
                smaller += 1
            elif y > x:
                larger += 1
        res += min(smaller, larger)
    return res
