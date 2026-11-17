# brute: BFS over array states (as sorted multisets, since both moves are index-symmetric) applying every decrease / copy move until sum <= k
from collections import deque


def solution(setpoints: list[int], cap: int) -> int:
    start = tuple(sorted(setpoints))
    if sum(start) <= cap:
        return 0
    seen = {start}
    queue = deque([(start, 0)])
    while queue:
        state, dist = queue.popleft()
        n = len(state)
        nxt = []
        values = set(state)
        for i in range(n):
            # move (a): decrease a_i by one
            arr = list(state)
            arr[i] -= 1
            nxt.append(tuple(sorted(arr)))
            # move (b): set a_i = a_j for every j
            for v in values:
                if v != state[i]:
                    arr = list(state)
                    arr[i] = v
                    nxt.append(tuple(sorted(arr)))
        for s in nxt:
            if s in seen:
                continue
            if sum(s) <= cap:
                return dist + 1
            seen.add(s)
            queue.append((s, dist + 1))
    return -1  # unreachable: decreasing alone always reaches sum <= cap
