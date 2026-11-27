# kind: slow
def solution(ribbon: str, orders: list[list[int]]) -> list[int]:
    # correct but O(m * n): no prefix sums; for every order, compare the piece stripe by stripe with each of the
    # 6 period-3 orderings of "abc" and keep the smallest number of mismatches
    types = ("abc", "acb", "bac", "bca", "cab", "cba")
    out = []
    for l, r in orders:
        best = r - l + 1
        for ty in types:
            cnt = 0
            for i in range(l - 1, r):
                if ribbon[i] != ty[i % 3]:
                    cnt += 1
            if cnt < best:
                best = cnt
        out.append(best)
    return out
