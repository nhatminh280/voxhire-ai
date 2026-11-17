def solution(rooms: list[int], slots: list[int]) -> int:
    n = len(rooms)
    rc = [0] * (n + 1)
    sc = [0] * (n + 1)
    for r in rooms:
        rc[r] += 1
    for s in slots:
        sc[s] += 1
    # Triples failing both conditions are exactly "L" shapes:
    # a corner session, one other in the same room, one other in the same slot.
    bad = 0
    for r, s in zip(rooms, slots):
        bad += (rc[r] - 1) * (sc[s] - 1)
    return n * (n - 1) * (n - 2) // 6 - bad
