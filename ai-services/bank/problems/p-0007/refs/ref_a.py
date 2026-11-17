# converted from solutions/correct/012.py
def solution(aisle: str, picks: str) -> int:
    d = {}
    for i in range(26):
        d[aisle[i]] = i
    ans = 0
    for i in range(len(picks) - 1):
        ans += abs(d[picks[i + 1]] - d[picks[i]])
    return ans
