# kind: slow
def solution(aisle: str, picks: str) -> int:
    # correct but exponential: for every move, look for the shortest drive by trying every sequence of one-bin steps
    # (left / right) of length 0, 1, 2, ... (iterative deepening, no memo) until one ends on the target bin.
    # About 2^d step sequences for a move of d bins; the direct formula would be |pos(b) - pos(a)|.
    # (Leaving the aisle during the search never yields a shorter route on a straight line, so it stays correct.)
    def reaches(pos: int, target: int, steps: int) -> bool:
        if steps == 0:
            return pos == target
        return reaches(pos - 1, target, steps - 1) or reaches(pos + 1, target, steps - 1)

    total = 0
    for i in range(1, len(picks)):
        start = aisle.index(picks[i - 1])
        target = aisle.index(picks[i])
        steps = 0
        while not reaches(start, target, steps):
            steps += 1
        total += steps
    return total
