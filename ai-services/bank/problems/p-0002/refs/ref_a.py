# converted from solutions/correct/022.py
def _f(a: list[str], ch: str) -> int:
    vals = []
    for i in a:
        x = 0
        for j in i:
            if j == ch:
                x += 1
        vals.append(2 * x - len(i))
    ans = 0
    p = 0
    for i in sorted(vals, reverse=True):
        p += i
        if p <= 0:
            break
        ans += 1
    return ans


def solution(bundles: list[str]) -> int:
    m = 0
    for i in ["a", "b", "c", "d", "e"]:
        m = max(m, _f(bundles, i))
    return m
