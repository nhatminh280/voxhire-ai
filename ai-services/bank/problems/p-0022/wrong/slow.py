# kind: slow
def solution(loads: list[int]) -> int:
    # Correct but O(n * (k + 1)) = O(n^2) in the worst case: run the passes one by one until a pass changes nothing
    # (k = answer, up to n - 1 for a strictly decreasing train).
    train = list(loads)
    passes = 0
    while True:
        w = train[-1]
        stay = [x for x in train if x <= w]
        moved = [x for x in train if x > w]
        if not moved:  # nothing is heavier than the end wagon: the pass changes nothing
            return passes
        nxt = stay + moved
        if nxt == train:
            return passes
        train = nxt
        passes += 1
