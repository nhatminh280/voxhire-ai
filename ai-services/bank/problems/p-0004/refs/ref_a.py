# converted from solutions/correct/030.py
def solution(flowers: str) -> int:
    l = [0] * 26
    for i in range(len(flowers)):
        k = ord(flowers[i]) - ord("a")
        l[k] += 1
    ans = 0
    for i in range(len(l)):
        ans = ans + min(l[i], 2)
    ans = ans // 2
    return ans
