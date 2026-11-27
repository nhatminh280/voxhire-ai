# brute: try every split into k contiguous pieces and every order of the pieces (DFS over orders), check concatenation == sorted
from itertools import combinations


def solution(clips: list[int], segments: int) -> bool:
    n = len(clips)
    k = segments
    target = sorted(clips)
    # choose k-1 cut positions among the n-1 gaps
    for cuts in combinations(range(1, n), k - 1):
        bounds = [0] + list(cuts) + [n]
        pieces = [clips[bounds[i]:bounds[i + 1]] for i in range(k)]
        # enumerate orders of the pieces: stack of (merged_so_far, used_mask)
        stack = [([], 0)]
        full = (1 << k) - 1
        while stack:
            merged, used = stack.pop()
            if used == full:
                if merged == target:
                    return True
                continue
            for i in range(k):
                if not used & (1 << i):
                    nxt = merged + pieces[i]
                    # keep only orders whose merged prefix can still equal the sorted array
                    if nxt == target[:len(nxt)]:
                        stack.append((nxt, used | (1 << i)))
    return False
