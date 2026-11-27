# kind: slow
def solution(bundles: list[str]) -> int:
    # correct but O(n^2): for every candidate, order the surpluses with a selection sort
    # (repeatedly scan the remaining words for the largest surplus), then take the longest positive prefix
    n = len(bundles)
    best = 0
    for ch in "abcde":
        vals = [2 * w.count(ch) - len(w) for w in bundles]
        for i in range(n):
            j = i
            for k in range(i + 1, n):
                if vals[k] > vals[j]:
                    j = k
            vals[i], vals[j] = vals[j], vals[i]
        total = 0
        taken = 0
        for v in vals:
            if total + v <= 0:
                break
            total += v
            taken += 1
        best = max(best, taken)
    return best
