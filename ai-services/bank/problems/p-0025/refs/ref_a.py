# converted from solutions/correct/005.py
def _shortest(s: str) -> int:
    # a / b: sure points of Red (odd questions) / Blue (even questions); ca / cb: their '?' questions so far;
    # ra / rb: questions each team still has to answer after the current one
    a = 0
    b = 0
    ra = 5
    rb = 5
    ca = 0
    cb = 0
    ans = 10
    for i in range(10):
        if i % 2 == 0:
            ra = ra - 1
            if s[i] == "1":
                a = a + 1
            elif s[i] == "?":
                ca = ca + 1
        else:
            rb = rb - 1
            if s[i] == "1":
                b = b + 1
            elif s[i] == "?":
                cb = cb + 1
        if cb + b - a > ra or ca + a - b > rb:
            ans = i + 1
            break
    return ans


def solution(forecasts: list[str]) -> list[int]:
    return [_shortest(s) for s in forecasts]
