def solution(scores):
    n = len(scores[0])
    colmax = list(scores[0])
    best_second = 0
    for row in scores:
        first = second = 0
        for j, v in enumerate(row):
            if v > colmax[j]:
                colmax[j] = v
            if v > first:
                second = first
                first = v
            elif v > second:
                second = v
        if second > best_second:
            best_second = second
    return min(min(colmax), best_second)
