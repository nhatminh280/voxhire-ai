# brute: expand the run-length encoding into the full bracket string, then test every substring [l, r] for regularity
def solution(runs: list[int]) -> int:
    s = []
    for i, c in enumerate(runs):
        s.append(("(" if i % 2 == 0 else ")") * c)
    s = "".join(s)

    def is_regular(t: str) -> bool:
        bal = 0
        for ch in t:
            bal += 1 if ch == "(" else -1
            if bal < 0:
                return False
        return bal == 0

    n = len(s)
    count = 0
    for l in range(n):
        for r in range(l, n):
            if is_regular(s[l:r + 1]):
                count += 1
    return count
