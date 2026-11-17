# converted from solutions/correct/001.py
def solution(camps: list[int]) -> list[int]:
    # fre[v]: climbers at camp v. For a target reach k: camps 0..k-1 must be occupied and camp k empty, so
    # answer[k] = (cost to fill every gap below k) + fre[k] (each climber at camp k climbs one camp).
    # Gaps are filled left to right with a spare climber (a second, third, ... climber of a lower camp);
    # the stack keeps spares in increasing camp order, so its top is the closest spare below the gap.
    n = len(camps)
    fre = [0] * (n + 1)
    for x in camps:
        fre[x] += 1
    ans = [-1] * (n + 1)
    stk = []
    cost = 0
    for i in range(n + 1):
        ans[i] = cost + fre[i]
        if fre[i]:
            for _ in range(1, fre[i]):
                stk.append(i)
        else:
            if not stk:
                break  # camp i can never be filled: every larger reach is impossible too
            cost += i - stk.pop()
    return ans
