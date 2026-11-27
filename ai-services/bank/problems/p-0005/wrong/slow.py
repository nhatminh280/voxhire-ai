# kind: slow
def solution(shelves: str, scans: str) -> bool:
    # Correct but O(n^2 * m): for every launch shelf and every turning shelf, build the whole log of that flight letter by
    # letter (right part, then as many left moves as the log length needs) and compare it with `scans`.
    n, m = len(shelves), len(scans)
    for start in range(n):
        for turn in range(start, n):
            log = ""
            for p in range(start, turn + 1):
                log += shelves[p]
            p = turn - 1
            while len(log) < m and p >= 0:
                log += shelves[p]
                p -= 1
            if log == scans:
                return True
    return False
