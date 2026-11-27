# brute: enumerate every resolution of the '?' kicks, simulate kick by kick with the referee's stop rule, take the minimum length
from itertools import product


def _length(outcome):
    # outcome: list of 10 ints (1 = scored, 0 = missed); kick j (1-based) odd -> team 1, even -> team 2
    for j in range(1, 11):
        goals1 = sum(outcome[k - 1] for k in range(1, j + 1) if k % 2 == 1)
        goals2 = sum(outcome[k - 1] for k in range(1, j + 1) if k % 2 == 0)
        rem1 = sum(1 for k in range(j + 1, 11) if k % 2 == 1)
        rem2 = sum(1 for k in range(j + 1, 11) if k % 2 == 0)
        if goals1 > goals2 + rem2 or goals2 > goals1 + rem1:
            return j
    return 10


def solution(forecasts: list[str]) -> list[int]:
    result = []
    for s in forecasts:
        best = None
        for bits in product((0, 1), repeat=10):
            if any(s[i] != '?' and int(s[i]) != bits[i] for i in range(10)):
                continue
            length = _length(list(bits))
            if best is None or length < best:
                best = length
        result.append(best)
    return result
