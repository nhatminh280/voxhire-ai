# kind: slow
def solution(weights: list[int]) -> int:
    # correct but O(n^2): checks every pair of positions
    n = len(weights)
    s = sum(weights)
    if 2 * s % n != 0:
        return 0
    target = 2 * s // n
    count = 0
    for i in range(n):
        need = target - weights[i]
        for j in range(i + 1, n):
            if weights[j] == need:
                count += 1
    return count
