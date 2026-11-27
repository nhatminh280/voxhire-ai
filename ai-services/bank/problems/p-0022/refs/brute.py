# brute: simulate the eversion literally (stable split by last element) until the array stops changing, counting steps
def solution(loads: list[int]) -> int:
    def eversion(arr):
        x = arr[-1]
        left = [v for v in arr if v <= x]
        right = [v for v in arr if v > x]
        return left + right

    cur = list(loads)
    k = 0
    while True:
        nxt = eversion(cur)
        if nxt == cur:
            return k
        cur = nxt
        k += 1
