def solution(camps):
    n = len(camps)
    cnt = [0] * (n + 2)
    for c in camps:
        cnt[c] += 1
    ans = [-1] * (n + 1)
    sv = []  # values of spare climbers (stack), with counts
    sc = []
    prefix = 0  # min cost to occupy camps 0..k-1 using climbers below k
    for k in range(n + 1):
        ans[k] = prefix + cnt[k]  # climbers sitting on k must each move up once
        if cnt[k] > 0:
            if cnt[k] > 1:
                sv.append(k)
                sc.append(cnt[k] - 1)
        else:
            if not sv:
                break  # camp k can never be filled -> larger reaches impossible
            v = sv[-1]
            prefix += k - v
            sc[-1] -= 1
            if sc[-1] == 0:
                sv.pop()
                sc.pop()
    return ans
