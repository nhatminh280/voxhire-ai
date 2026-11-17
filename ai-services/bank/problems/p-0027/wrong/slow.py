# kind: slow
def solution(rooms: list[int], slots: list[int]) -> int:
    # correct, but finds how many sessions share the room / the slot of each session with a full scan: O(n^2)
    n = len(rooms)
    bad = 0
    for i in range(n):
        bad += (rooms.count(rooms[i]) - 1) * (slots.count(slots[i]) - 1)
    return n * (n - 1) * (n - 2) // 6 - bad
