def solution(aisle, picks):
    pos = {c: i for i, c in enumerate(aisle)}
    total = 0
    for i in range(1, len(picks)):
        total += abs(pos[picks[i]] - pos[picks[i - 1]])
    return total
