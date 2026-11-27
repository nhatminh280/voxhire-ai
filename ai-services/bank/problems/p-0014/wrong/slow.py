# kind: slow
def solution(days: list[int], kinds: str) -> bool:
    # Correct but O(n^2): fills day 1, 2, ..., n in order without sorting. For every day it scans all episodes that
    # are still unplaced: the 'L' episode with the smallest reference day goes first (while any 'L' is left), then the
    # 'E' episode with the smallest reference day.
    n = len(days)
    used = [False] * n
    for day in range(1, n + 1):
        best_l = -1
        best_e = -1
        for i in range(n):
            if used[i]:
                continue
            if kinds[i] == "L":
                if best_l == -1 or days[i] < days[best_l]:
                    best_l = i
            elif best_e == -1 or days[i] < days[best_e]:
                best_e = i
        if best_l != -1:
            if days[best_l] < day:  # this 'L' episode can never be placed any more
                return False
            used[best_l] = True
        else:
            if days[best_e] > day:  # no unplaced episode may use this day
                return False
            used[best_e] = True
    return True
