# brute: try k = 1, 2, 3, ... and for each k simulate the battle second by second (attack resets poison end), return first k with damage >= need
def solution(events: list[int], need: int) -> int:
    attacks = set(events)
    k = 1
    while True:
        damage = 0
        poison_end = -1  # last second (inclusive) the current poison deals damage
        last_second = events[-1] + k - 1  # last attack's effect runs to completion
        for s in range(events[0], last_second + 1):
            if s in attacks:
                poison_end = s + k - 1  # cancel current effect, apply a fresh one
            if s <= poison_end:
                damage += 1
        if damage >= need:
            return k
        k += 1
