# kind: slow
def solution(lanterns: str) -> int:
    # correct but O(n^2): for every colour, after each removal restart the symmetry check from both ends
    # (find the outermost mismatched pair again with a fresh scan) and rebuild the list
    best = -1
    for c in sorted(set(lanterns)):
        cur = list(lanterns)
        removed = 0
        while True:
            i, j = 0, len(cur) - 1
            while i < j and cur[i] == cur[j]:
                i += 1
                j -= 1
            if i >= j:
                break
            if cur[i] == c:
                cur = cur[:i] + cur[i + 1:]
            elif cur[j] == c:
                cur = cur[:j] + cur[j + 1:]
            else:
                removed = -1
                break
            removed += 1
        if removed >= 0 and (best < 0 or removed < best):
            best = removed
    return best
