def solution(books):
    items = []
    for b in books:
        need = max(d - j + 1 for j, d in enumerate(b))
        items.append((need, len(b)))
    items.sort()
    ans = -10**18
    gained = 0
    for need, g in items:
        ans = max(ans, need - gained)
        gained += g
    return ans
