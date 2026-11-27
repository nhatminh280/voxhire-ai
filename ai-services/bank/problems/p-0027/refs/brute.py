# brute: enumerate all index triples i<j<k and count those with all-distinct rooms or all-distinct slots
from itertools import combinations


def solution(rooms: list[int], slots: list[int]) -> int:
    n = len(rooms)
    count = 0
    for i, j, k in combinations(range(n), 3):
        rooms_distinct = len({rooms[i], rooms[j], rooms[k]}) == 3
        slots_distinct = len({slots[i], slots[j], slots[k]}) == 3
        if rooms_distinct or slots_distinct:
            count += 1
    return count
