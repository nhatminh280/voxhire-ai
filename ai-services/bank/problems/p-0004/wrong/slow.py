# kind: slow
def solution(flowers: str) -> int:
    # correct but exponential: try every way to put each flower in bouquet 1, bouquet 2 or nowhere
    # (skipping a bouquet that already holds that species), keep the best split with equal sizes.
    # With len <= 50 no polynomial solution is slow enough to time out, so the slow baseline is this exhaustive search.
    n = len(flowers)
    best = 0

    def go(i: int, one: int, two: int, c1: int, c2: int) -> None:
        nonlocal best
        if i == n:
            if c1 == c2 and c1 > best:
                best = c1
            return
        bit = 1 << (ord(flowers[i]) - 97)
        go(i + 1, one, two, c1, c2)
        if not one & bit:
            go(i + 1, one | bit, two, c1 + 1, c2)
        if not two & bit:
            go(i + 1, one, two | bit, c1, c2 + 1)

    go(0, 0, 0, 0, 0)
    return best
