def solution(log):
    m = {}
    get = m.get
    out = []
    for i in range(len(log) - 1, -1, -1):
        e = log[i]
        if e[0] == 1:
            x = e[1]
            out.append(get(x, x))
        else:
            x = e[1]
            y = e[2]
            if x != y:
                m[x] = get(y, y)
    out.reverse()
    return out
