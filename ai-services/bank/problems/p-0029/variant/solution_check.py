def solution(setpoints, cap):
    n = len(setpoints)
    total = sum(setpoints)
    if total <= cap:
        return 0
    a = sorted(setpoints, reverse=True)
    m = a[-1]
    best = total - cap  # y = 0: only lower the minimum
    gain = 0
    for y in range(1, n):
        gain += a[y - 1] - m
        need = total - gain - cap
        if need <= 0:
            if y < best:
                best = y
            break
        x = -(-need // (y + 1))
        if x + y < best:
            best = x + y
    return best
