# kind: slow
def solution(left: str, right: str) -> bool:
    # correct but exponential: depth-first enumeration of every forward route (one position per step,
    # either row), with an explicit stack and WITHOUT remembering planks that were already explored.
    # Correct because a route only ever needs to move forward; exponential when a fully rotten
    # position sits behind many positions where both planks are sound.
    rows = (left, right)
    n = len(left)
    stack = [(0, 0)]
    while stack:
        r, i = stack.pop()
        if r == 1 and i == n - 1:
            return True
        if i + 1 < n:
            for nr in (1, 0):
                if rows[nr][i + 1] == "0":
                    stack.append((nr, i + 1))
    return False
