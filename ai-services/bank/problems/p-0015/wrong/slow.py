# kind: slow
def solution(n: int, broken_claims: list[list[int]], healthy_claims: list[list[int]]) -> int:
    # Correct but O(n^2 + m): "quick-find" grouping with parity. label[x] names the group of sensor x and side[x] is its
    # state relative to the group; every merge relabels the second group by scanning ALL n sensors.
    label = list(range(n + 1))
    side = [0] * (n + 1)
    claims = [(a, b, 1) for a, b in broken_claims] + [(a, b, 0) for a, b in healthy_claims]
    for a, b, d in claims:
        la, lb = label[a], label[b]
        if la == lb:
            if side[a] ^ side[b] != d:
                return -1
            continue
        flip = side[a] ^ side[b] ^ d  # after the flip, side[a] ^ side[b] == d
        for x in range(1, n + 1):
            if label[x] == lb:
                label[x] = la
                side[x] ^= flip
    count = {}
    for x in range(1, n + 1):
        c = count.setdefault(label[x], [0, 0])
        c[side[x]] += 1
    return sum(max(c) for c in count.values())
