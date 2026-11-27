# kind: slow
def solution(runs: list[int]) -> int:
    # Correct but O(n^3): for every pair (push run i, pop run j > i) the runs strictly between them are scanned again
    # from scratch to get their net change and their lowest prefix height (an O(n^2) solution would carry both along).
    # A window that starts with the last x pushes of run i and ends with the first y pops of run j is self-contained
    # iff x + lowest >= 0 and x + net - y == 0, with 1 <= x <= runs[i] and 1 <= y <= runs[j].
    n = len(runs)
    total = 0
    for i in range(0, n, 2):
        for j in range(i + 1, n, 2):
            net = 0
            lowest = 0
            for k in range(i + 1, j):
                if k % 2 == 0:
                    net += runs[k]
                else:
                    net -= runs[k]
                    if net < lowest:
                        lowest = net
            lo = max(1, 1 - net, -lowest)
            hi = min(runs[i], runs[j] - net)
            if hi >= lo:
                total += hi - lo + 1
    return total
