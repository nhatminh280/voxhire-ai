# converted from solutions/correct/008.py
def solution(loads: list[int]) -> int:
    # walk from the end of the train towards the locomotive, keeping the largest load seen so far;
    # every strictly larger load is one more pass that changes the train
    n = len(loads)
    best = loads[-1]
    ans = 0
    for i in range(n - 2, -1, -1):
        if loads[i] > best:
            ans += 1
            best = loads[i]
    return ans
