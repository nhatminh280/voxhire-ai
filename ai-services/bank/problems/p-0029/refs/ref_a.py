# converted from solutions/correct/023.py
def solution(setpoints: list[int], cap: int) -> int:
    # Sort; keep the smallest value m apart. After sorting, l[i] = sum of the sorted values 1..i (index 0 excluded).
    # Option i: values 1..i stay untouched, the minimum is lowered to some x and copied onto the n-1-i largest
    # values, so the sum is l[i] + (n - i) * x; the largest feasible x is floor((cap - l[i]) / (n - i)).
    l = sorted(setpoints)
    n = len(l)
    m = l[0]
    l[0] = 0
    for i in range(1, n):
        l[i] += l[i - 1]
    ans = None
    for i in range(n):
        a = (cap - l[i]) // (n - i)  # floor division (rounds toward -infinity, also for negative numerators)
        if a >= m:
            cost = n - i - 1
        else:
            cost = m - a + n - i - 1
        if ans is None or cost < ans:
            ans = cost
    return ans
