# converted from solutions/correct/025.py
def solution(log: list[list[int]]) -> list[int]:
    # Walk the log backwards. d[v] = the final code of a parcel that holds code v at this point of the log
    # (codes missing from d map to themselves). A re-route [2, x, y] seen backwards makes x end where y ends;
    # an arrival [1, x] seen backwards gets its final code d[x].
    a = []
    d = {}
    get = d.get
    for vals in reversed(log):
        if vals[0] == 1:
            a.append(get(vals[1], vals[1]))
        else:
            d[vals[1]] = get(vals[2], vals[2])
    a.reverse()
    return a
