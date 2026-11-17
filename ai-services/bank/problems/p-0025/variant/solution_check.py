def solution(forecasts):
    cache = {}

    def solve(s):
        states = {(0, 0)}
        for k in range(1, 11):
            red = (k % 2 == 1)
            opts = ('1', '0') if s[k - 1] == '?' else (s[k - 1],)
            new = set()
            for r, b in states:
                for o in opts:
                    p = 1 if o == '1' else 0
                    new.add((r + p, b) if red else (r, b + p))
            states = new
            rem_r = 5 - (k + 1) // 2   # Red questions left after k
            rem_b = 5 - k // 2         # Blue questions left after k
            for r, b in states:
                if r > b + rem_b or b > r + rem_r:
                    return k
        return 10

    out = []
    for f in forecasts:
        if f not in cache:
            cache[f] = solve(f)
        out.append(cache[f])
    return out
