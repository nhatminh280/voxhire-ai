def solution(loads):
    cur = loads[-1]
    count = 0
    for i in range(len(loads) - 2, -1, -1):
        v = loads[i]
        if v > cur:
            cur = v
            count += 1
    return count
