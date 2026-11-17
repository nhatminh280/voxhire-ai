# converted from solutions/correct/011.py
def solution(days: list[int], kinds: str) -> bool:
    # blue = 'L' episodes (original 'B', may only move down), red = 'E' episodes (original 'R', may only move up)
    blue = []
    red = []
    for i in range(len(days)):
        if kinds[i] == "L":
            blue.append(days[i])
        else:
            red.append(days[i])

    blue.sort()
    red.sort()

    ok = True
    k = 1
    for i in blue:
        if i < k:
            ok = False
        k += 1

    for i in red:
        if i > k:
            ok = False
        k += 1

    return ok
