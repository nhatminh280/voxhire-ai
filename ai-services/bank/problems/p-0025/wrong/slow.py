# kind: slow
from itertools import product


def _round_length(outcome: tuple) -> int:
    # play the 10 questions of one fully known outcome and return when the host stops
    red = blue = 0
    for i in range(10):
        if i % 2 == 0:
            red += int(outcome[i])
        else:
            blue += int(outcome[i])
        red_left = sum(1 for j in range(i + 1, 10) if j % 2 == 0)  # questions Red still has to answer
        blue_left = sum(1 for j in range(i + 1, 10) if j % 2 == 1)
        if red > blue + blue_left or blue > red + red_left:
            return i + 1
    return 10


def solution(forecasts: list[str]) -> list[int]:
    # correct but brute force: try all 2^10 possible results of the round, keep the ones the forecast allows
    out = []
    for s in forecasts:
        best = 10
        for outcome in product("01", repeat=10):
            if all(f == "?" or f == o for f, o in zip(s, outcome)):
                best = min(best, _round_length(outcome))
        out.append(best)
    return out
