# brute: for each consecutive pair of letters, find both key positions by linear scan of the keyboard and sum |pos difference|
def solution(aisle: str, picks: str) -> int:
    def position(letter):
        for i in range(len(aisle)):
            if aisle[i] == letter:
                return i + 1  # 1-based numbering as in the statement
        raise ValueError("letter not on keyboard")

    total = 0
    for j in range(1, len(picks)):
        total += abs(position(picks[j]) - position(picks[j - 1]))
    return total
