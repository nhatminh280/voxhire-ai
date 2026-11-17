def solution(shelves, scans):
    n = len(shelves)
    m = len(scans)
    rev = shelves[::-1]
    for i in range(n):
        if shelves[i] != scans[0]:
            continue
        # right part: shelves[i..j], length a = j - i + 1, must equal scans[:a]
        max_a = min(m, n - i)
        for a in range(1, max_a + 1):
            if shelves[i + a - 1] != scans[a - 1]:
                break
            j = i + a - 1
            b = m - a  # number of left hops
            if b > j:
                continue
            # left part: shelves[j-1], ..., shelves[j-b]  == rev[n-j : n-j+b]
            if rev[n - j:n - j + b] == scans[a:]:
                return True
    return False
