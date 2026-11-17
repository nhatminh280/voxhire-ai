# converted from solutions/correct/033.py
def solution(scores: list[list[int]]) -> int:
    n = len(scores[0])
    fvals = [0] * n  # best score of each column over all rows
    seconds = 0  # largest "second best value of a row"
    for row in scores:
        for i in range(n):
            fvals[i] = max(row[i], fvals[i])
        srt = sorted(row)  # the original sorts its own copy in place; never mutate the caller's list
        seconds = max(seconds, srt[-2])
    return min(seconds, min(fvals))
