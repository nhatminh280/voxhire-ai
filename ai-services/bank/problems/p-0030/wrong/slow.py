# kind: slow
def solution(log: list[list[int]]) -> list[int]:
    # Direct simulation: every re-route scans the whole belt. O(q * k).
    belt = []
    for entry in log:
        if entry[0] == 1:
            belt.append(entry[1])
        else:
            x, y = entry[1], entry[2]
            for i in range(len(belt)):
                if belt[i] == x:
                    belt[i] = y
    return belt
