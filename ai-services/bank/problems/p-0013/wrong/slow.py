# kind: slow
def solution(events: list[int], need: int) -> int:
    # Correct but O(n * answer): tries every timer length d = 1, 2, 3, ... and recomputes the lit time each time
    # (linear scan instead of a binary search over d). The answer can be close to 10^18.
    n = len(events)
    d = 0
    while True:
        d += 1
        lit = d  # the last detection keeps the lamp on for the full d minutes
        for i in range(n - 1):
            lit += min(events[i + 1] - events[i], d)
        if lit >= need:
            return d
